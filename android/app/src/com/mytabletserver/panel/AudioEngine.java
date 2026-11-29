package com.mytabletserver.panel;

import android.content.Context;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioTrack;
import android.media.MediaPlayer;
import android.net.wifi.WifiManager;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.util.Log;
import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.util.ArrayList;
import java.util.List;

/**
 * Everything that makes sound for this app, in one place so that stopAll() really stops it all:
 * the PCM port 4711 (-> AudioTrack), the text command port 4712, the streaming MediaPlayer, the file
 * player and the chime. It replaces the old app_process audio bridge. The instance lives as long as
 * the process; AudioService only starts and stops its ports.
 *
 * Threading: bridge calls arrive on worker threads. All state is guarded by one lock, and MediaPlayer
 * native calls (release, stop) are made outside of it. MediaPlayer callbacks arrive on the main thread.
 */
final class AudioEngine {
    static final int PCM_PORT = 4711;
    static final int CMD_PORT = 4712;

    private static final String TAG = "AudioEngine";
    private static final int PCM_BUFFER_MIN = 16384;
    private static final int PCM_CHUNK = 4096;
    private static final int MAX_PCM_SESSIONS = 8;
    private static final int HANDSHAKE_TIMEOUT_MS = 5000;
    private static final int COMMAND_TIMEOUT_MS = 5000;
    private static final int COMMAND_MAX_BYTES = 4096;
    private static final long STALL_RECREATE_MS = 2000;
    private static final long STALL_SLEEP_MS = 10;
    private static final long BIND_RETRY_MS = 5000;
    private static final long DRAIN_LIMIT_MS = 2000;
    private static final long FILE_WAIT_SLACK_MS = 2000;

    private static AudioEngine instance;

    static synchronized AudioEngine get(Context context) {
        if (instance == null) instance = new AudioEngine(context.getApplicationContext());
        return instance;
    }

    private final Context context;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final Object lock = new Object();
    private final PcmGate gate = new PcmGate();
    private final List<PcmSession> sessions = new ArrayList<PcmSession>();

    private volatile boolean running;
    private volatile ServerSocket pcmServer;
    private volatile ServerSocket commandServer;

    private MediaPlayer stream;
    private String streamSource;      // non-null while a stream is wanted, also while reconnecting
    private int streamGeneration;     // bumped on every start and stop; stale callbacks compare it
    private int streamAttempt;
    private PowerManager.WakeLock wakeLock;
    private WifiManager.WifiLock wifiLock;

    private FileRun fileRun;

    private AudioEngine(Context context) {
        this.context = context;
    }

    // ---- lifecycle ---------------------------------------------------------------------------
    synchronized void start() {
        if (running) return;
        running = true;
        startThread("audio-pcm-port", new Runnable() {
            @Override public void run() {
                acceptPcm();
            }
        });
        startThread("audio-command-port", new Runnable() {
            @Override public void run() {
                acceptCommands();
            }
        });
    }

    synchronized void shutdown() {
        running = false;
        closeQuietly(pcmServer);
        closeQuietly(commandServer);
        stopAll();
        gate.close();
    }

    // ---- what the bridge asks for ------------------------------------------------------------
    /** Starts streaming (async prepare), replacing any stream. Returns an error text or null. */
    String playStream(String source) {
        if (!BridgeArgs.isHttpUrl(source) && !(BridgeArgs.isAbsolutePath(source) && new File(source).isFile())) {
            return "not an http(s) URL or an existing file: " + source;
        }
        MediaPlayer old;
        final int generation;
        synchronized (lock) {
            old = stream;
            stream = null;
            generation = ++streamGeneration;
            streamSource = source;
            streamAttempt = 0;
            acquireStreamLocks();
        }
        release(old);
        openStream(generation);
        return null;
    }

    /** Stops the stream, the file player and every PCM track (including the chime). */
    void stopAll() {
        stopStream();
        stopFile();
        stopPcm(false);
    }

    void stopFile() {
        FileRun run;
        synchronized (lock) {
            run = fileRun;
            fileRun = null;
        }
        if (run != null) run.end();
    }

    /** Plays a local file. Blocks until it ends when wait is set. Returns an error text or null. */
    String playFile(String path, boolean wait) {
        File file = new File(path);
        if (!file.isFile()) return "File not found: " + path;
        final FileRun run = new FileRun();
        MediaPlayer media = new MediaPlayer();
        run.player = media;
        FileInputStream in = null;
        long waitMs = 0;
        try {
            in = new FileInputStream(file);
            media.setDataSource(in.getFD());
            media.setAudioStreamType(AudioManager.STREAM_MUSIC);
            media.setOnCompletionListener(new MediaPlayer.OnCompletionListener() {
                @Override public void onCompletion(MediaPlayer ignored) {
                    finishFile(run);
                }
            });
            media.setOnErrorListener(new MediaPlayer.OnErrorListener() {
                @Override public boolean onError(MediaPlayer ignored, int what, int extra) {
                    finishFile(run);
                    return true;
                }
            });
            FileRun previous;
            synchronized (lock) {
                previous = fileRun;
                fileRun = run;
            }
            if (previous != null) previous.end();
            media.prepare();
            waitMs = media.getDuration() + FILE_WAIT_SLACK_MS;
            media.start();
        } catch (Exception e) {
            boolean stoppedOnPurpose = run.isEnded();
            finishFile(run);
            return stoppedOnPurpose ? null : String.valueOf(e.getMessage());
        } finally {
            closeQuietly(in);
        }
        if (wait) run.await(waitMs);
        return null;
    }

    /** The wake-up chime through its own AudioTrack. Returns at once. */
    void tone() {
        runSession(new PcmSession(null, new ByteArrayInputStream(Chime.pcm()), true));
    }

    /** idle, stream, file or pcm. */
    String state() {
        synchronized (lock) {
            if (streamSource != null) return "stream";
            if (fileRun != null) return "file";
            if (!sessions.isEmpty()) return "pcm";
            return "idle";
        }
    }

    /** Lets LAN clients into the PCM port; returns the key they must send as "KEY <key>". */
    String openSpeakers() {
        return gate.open();
    }

    void closeSpeakers() {
        gate.close();
        stopPcm(true);
    }

    // ---- streaming ---------------------------------------------------------------------------
    private void openStream(final int generation) {
        String source;
        synchronized (lock) {
            if (generation != streamGeneration) return;
            source = streamSource;
        }
        final MediaPlayer media = new MediaPlayer();
        try {
            media.setAudioStreamType(AudioManager.STREAM_MUSIC);
            media.setDataSource(source);
            media.setOnPreparedListener(new MediaPlayer.OnPreparedListener() {
                @Override public void onPrepared(MediaPlayer mp) {
                    onStreamPrepared(generation, mp);
                }
            });
            media.setOnErrorListener(new MediaPlayer.OnErrorListener() {
                @Override public boolean onError(MediaPlayer mp, int what, int extra) {
                    Log.w(TAG, "stream error " + what + "/" + extra);
                    streamFailed(generation, mp);
                    return true;
                }
            });
            media.setOnCompletionListener(new MediaPlayer.OnCompletionListener() {
                @Override public void onCompletion(MediaPlayer mp) {
                    onStreamCompleted(generation, mp);
                }
            });
            synchronized (lock) {
                if (generation != streamGeneration) {
                    release(media);
                    return;
                }
                stream = media;
            }
            media.prepareAsync();
        } catch (Exception e) {
            Log.w(TAG, "stream open failed: " + e);
            streamFailed(generation, media);
        }
    }

    private void onStreamPrepared(int generation, MediaPlayer media) {
        synchronized (lock) {
            if (generation != streamGeneration || stream != media) return;
            streamAttempt = 0;
        }
        try {
            media.start();
        } catch (IllegalStateException e) {
            streamFailed(generation, media);
        }
    }

    /** A stream that ends by itself: a finite file is done, a live stream (no duration) reconnects. */
    private void onStreamCompleted(int generation, MediaPlayer media) {
        int duration;
        try {
            duration = media.getDuration();
        } catch (IllegalStateException e) {
            duration = 0;
        }
        if (duration > 0) {
            synchronized (lock) {
                if (generation != streamGeneration) return;
            }
            stopStream();
        } else {
            streamFailed(generation, media);
        }
    }

    private void streamFailed(final int generation, MediaPlayer failed) {
        long delay;
        boolean stale;
        synchronized (lock) {
            stale = generation != streamGeneration;
            if (stream == failed) stream = null;
            streamAttempt++;
            delay = RetryBackoff.delayMs(streamAttempt);
        }
        release(failed);
        if (stale) return;
        if (delay < 0) {
            Log.w(TAG, "stream given up");
            stopStream();
            return;
        }
        main.postDelayed(new Runnable() {
            @Override public void run() {
                openStream(generation);
            }
        }, delay);
    }

    private void stopStream() {
        MediaPlayer old;
        synchronized (lock) {
            old = stream;
            stream = null;
            streamSource = null;
            streamGeneration++;
            releaseStreamLocks();
        }
        main.removeCallbacksAndMessages(null);
        release(old);
    }

    private void acquireStreamLocks() {
        if (wakeLock == null) {
            PowerManager power = (PowerManager) context.getSystemService(Context.POWER_SERVICE);
            wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "mts-stream");
            wakeLock.setReferenceCounted(false);
            WifiManager wifi = (WifiManager) context.getSystemService(Context.WIFI_SERVICE);
            if (wifi != null) {
                wifiLock = wifi.createWifiLock(WifiManager.WIFI_MODE_FULL, "mts-stream");
                wifiLock.setReferenceCounted(false);
            }
        }
        wakeLock.acquire();
        if (wifiLock != null) wifiLock.acquire();
    }

    private void releaseStreamLocks() {
        if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        if (wifiLock != null && wifiLock.isHeld()) wifiLock.release();
    }

    private static void release(MediaPlayer media) {
        if (media == null) return;
        try {
            media.stop();
        } catch (IllegalStateException ignored) {
            // not started or still preparing
        }
        media.release();
    }

    // ---- file player -------------------------------------------------------------------------
    private void finishFile(FileRun run) {
        synchronized (lock) {
            if (fileRun == run) fileRun = null;
        }
        run.end();
    }

    /** One file playback; end() is safe from any thread and wakes whoever waits for it. */
    private static final class FileRun {
        MediaPlayer player;
        private boolean ended;

        synchronized boolean isEnded() {
            return ended;
        }

        void end() {
            MediaPlayer media;
            synchronized (this) {
                if (ended) return;
                ended = true;
                media = player;
                player = null;
                notifyAll();
            }
            release(media);
        }

        synchronized void await(long maxMs) {
            long deadline = System.currentTimeMillis() + maxMs;
            while (!ended) {
                long left = deadline - System.currentTimeMillis();
                if (left <= 0) break;
                try {
                    wait(left);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    break;
                }
            }
        }
    }

    // ---- PCM ----------------------------------------------------------------------------------
    private void stopPcm(boolean lanOnly) {
        List<PcmSession> copy;
        synchronized (lock) {
            copy = new ArrayList<PcmSession>(sessions);
        }
        for (PcmSession session : copy) {
            if (!lanOnly || !session.loopback) session.abort();
        }
    }

    private void runSession(PcmSession session) {
        synchronized (lock) {
            sessions.add(session);
        }
        startThread("audio-pcm-session", session);
    }

    private static AudioTrack newTrack() throws IOException {
        int min = AudioTrack.getMinBufferSize(Chime.SAMPLE_RATE, AudioFormat.CHANNEL_OUT_STEREO,
                AudioFormat.ENCODING_PCM_16BIT);
        AudioTrack track = new AudioTrack(AudioManager.STREAM_MUSIC, Chime.SAMPLE_RATE,
                AudioFormat.CHANNEL_OUT_STEREO, AudioFormat.ENCODING_PCM_16BIT,
                Math.max(min, PCM_BUFFER_MIN), AudioTrack.MODE_STREAM);
        if (track.getState() != AudioTrack.STATE_INITIALIZED) {
            track.release();
            throw new IOException("AudioTrack did not initialize");
        }
        return track;
    }

    /** Feeds one PCM source (a client socket or the chime) to its own AudioTrack until it ends. */
    private final class PcmSession implements Runnable {
        final boolean loopback;
        private final Socket socket;
        private final InputStream in;
        private volatile boolean stopped;
        private volatile AudioTrack track;

        PcmSession(Socket socket, InputStream in, boolean loopback) {
            this.socket = socket;
            this.in = in;
            this.loopback = loopback;
        }

        void abort() {
            stopped = true;
            closeQuietly(socket);
            AudioTrack current = track;
            if (current != null) {
                try {
                    current.pause();
                    current.flush();   // lets a blocked write() return
                } catch (IllegalStateException ignored) {
                    // already released
                }
            }
        }

        @Override public void run() {
            AudioTrack local = null;
            try {
                local = newTrack();
                track = local;
                local.play();
                long frames = pump(local);
                if (!stopped) drain(local, frames);
            } catch (Exception e) {
                if (!stopped) Log.w(TAG, "pcm session ended: " + e);
            } finally {
                track = null;
                if (local != null) {
                    try {
                        local.stop();
                    } catch (IllegalStateException ignored) {
                        // not playing
                    }
                    local.release();
                }
                closeQuietly(socket);
                synchronized (lock) {
                    sessions.remove(this);
                }
            }
        }

        /** Returns the number of frames written. */
        private long pump(AudioTrack out) throws IOException {
            byte[] buffer = new byte[PCM_CHUNK];
            long total = 0;
            int read;
            AudioTrack current = out;
            while (!stopped && (read = in.read(buffer)) != -1) {
                int written = 0;
                long stallStart = 0;
                while (written < read && !stopped) {
                    int count = current.write(buffer, written, read - written);
                    if (count < 0) return total / 4;
                    if (count == 0) {
                        // Samsung 4.4: write() returns 0 instead of blocking when the buffer is full.
                        // Wait and retry without dropping data; recreate the track if it stays stuck.
                        long now = System.currentTimeMillis();
                        if (stallStart == 0) stallStart = now;
                        if (now - stallStart > STALL_RECREATE_MS) {
                            current = recreate(current);
                            stallStart = 0;
                            continue;
                        }
                        sleepQuietly(STALL_SLEEP_MS);
                        continue;
                    }
                    stallStart = 0;
                    written += count;
                    total += count;
                }
            }
            return total / 4;
        }

        private AudioTrack recreate(AudioTrack stuck) throws IOException {
            try {
                stuck.stop();
            } catch (IllegalStateException ignored) {
                // already stopped
            }
            stuck.release();
            AudioTrack fresh = newTrack();
            track = fresh;
            fresh.play();
            return fresh;
        }

        /** Lets the queued tail play out before the track is released (matters for the chime). */
        private void drain(AudioTrack out, long frames) {
            long start = System.currentTimeMillis();
            while (!stopped && out.getPlaybackHeadPosition() < frames
                    && System.currentTimeMillis() - start < DRAIN_LIMIT_MS) {
                sleepQuietly(STALL_SLEEP_MS);
            }
        }
    }

    // ---- network ports ------------------------------------------------------------------------
    private void acceptPcm() {
        while (running) {
            try {
                ServerSocket server = new ServerSocket();
                server.setReuseAddress(true);
                server.bind(new InetSocketAddress(PCM_PORT), 8);   // all interfaces: the gate decides
                pcmServer = server;
                while (running) {
                    handlePcmClient(server.accept());
                }
            } catch (IOException e) {
                if (running) Log.w(TAG, "pcm port: " + e);
            }
            if (running) sleepQuietly(BIND_RETRY_MS);
        }
    }

    private void handlePcmClient(final Socket client) {
        startThread("audio-pcm-accept", new Runnable() {
            @Override public void run() {
                try {
                    admitPcmClient(client);
                } catch (IOException e) {
                    closeQuietly(client);
                }
            }
        });
    }

    private void admitPcmClient(Socket client) throws IOException {
        boolean loopback = client.getInetAddress().isLoopbackAddress();
        InputStream in = client.getInputStream();
        String firstLine = null;
        if (!loopback) {
            if (!gate.isOpen()) {
                client.close();
                return;
            }
            client.setSoTimeout(HANDSHAKE_TIMEOUT_MS);
            firstLine = PcmGate.readLine(in);
            client.setSoTimeout(0);
        }
        boolean tooMany;
        synchronized (lock) {
            tooMany = sessions.size() >= MAX_PCM_SESSIONS;
        }
        if (tooMany || !gate.admit(loopback, firstLine)) {
            client.close();
            return;
        }
        client.setTcpNoDelay(true);
        runSession(new PcmSession(client, in, loopback));
    }

    private void acceptCommands() {
        while (running) {
            try {
                ServerSocket server = new ServerSocket();
                server.setReuseAddress(true);
                server.bind(new InetSocketAddress(InetAddress.getByName("127.0.0.1"), CMD_PORT), 8);
                commandServer = server;
                while (running) {
                    final Socket client = server.accept();
                    startThread("audio-command", new Runnable() {
                        @Override public void run() {
                            serveCommand(client);
                        }
                    });
                }
            } catch (IOException e) {
                if (running) Log.w(TAG, "command port: " + e);
            }
            if (running) sleepQuietly(BIND_RETRY_MS);
        }
    }

    private void serveCommand(Socket client) {
        try {
            client.setSoTimeout(COMMAND_TIMEOUT_MS);
            String line = LineReader.read(client.getInputStream(), COMMAND_MAX_BYTES);
            String reply = line == null ? "UNKNOWN_COMMAND" : answer(line.trim());
            OutputStream out = client.getOutputStream();
            out.write((reply + "\n").getBytes("UTF-8"));
            out.flush();
        } catch (IOException ignored) {
            // a failed call only concerns its caller
        } finally {
            closeQuietly(client);
        }
    }

    /** PLAY <path> starts the file and answers at once; STOP stops the file player; PING -> PONG. */
    private String answer(String line) {
        if (line.startsWith("PLAY ")) {
            String error = playFile(line.substring(5).trim(), false);
            return error == null ? "OK" : "ERROR: " + error;
        }
        if (line.equals("STOP")) {
            stopFile();
            return "OK";
        }
        if (line.equals("PING")) return "PONG";
        return "UNKNOWN_COMMAND";
    }

    // ---- helpers ------------------------------------------------------------------------------
    private static void startThread(String name, Runnable body) {
        Thread thread = new Thread(body, name);
        thread.setDaemon(true);
        thread.start();
    }

    private static void sleepQuietly(long millis) {
        try {
            Thread.sleep(millis);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    // Socket and ServerSocket only implement Closeable from API 19, hence their own overloads.
    private static void closeQuietly(Socket socket) {
        if (socket == null) return;
        try {
            socket.close();
        } catch (IOException ignored) {
            // nothing to do
        }
    }

    private static void closeQuietly(ServerSocket socket) {
        if (socket == null) return;
        try {
            socket.close();
        } catch (IOException ignored) {
            // nothing to do
        }
    }

    private static void closeQuietly(java.io.Closeable closeable) {
        if (closeable == null) return;
        try {
            closeable.close();
        } catch (IOException ignored) {
            // nothing to do
        }
    }
}
