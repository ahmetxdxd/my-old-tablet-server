package com.mytabletserver.panel;

import android.app.Notification;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.SurfaceTexture;
import android.hardware.Camera;
import android.media.MediaRecorder;
import android.os.IBinder;
import android.os.PowerManager;
import android.view.Surface;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.List;
import java.util.Locale;

/**
 * Security-camera recorder: back camera -> /sdcard/CCTV/cctv_YYYYMMDD_HHMMSS.mp4 segments (640x480,
 * 15 fps, H.264, no audio). The oldest segments are deleted while the folder is over its quota.
 *
 * Preview: the camera needs some preview target to run, and a MediaRecorder on API 16 wants a preview
 * Surface as well. A SurfaceTexture that nobody draws is used for both: it needs no window, no
 * permission and no visible view, and works from API 11. (The alternative, a 1x1 SurfaceView in a
 * WindowManager overlay, would need SYSTEM_ALERT_WINDOW.) If a particular tablet refuses this, the log
 * file shows "segment failed" with the camera or recorder error.
 *
 * Each segment opens and closes the camera, so a stuck camera heals itself at the next segment.
 */
public class CctvService extends Service {
    static final File DIR = new File("/sdcard/CCTV");
    static final File LOG = new File(DIR, "cctv.log");
    static final String EXTRA_MAX_GB = "max_gb";
    static final String EXTRA_SEGMENT_MIN = "segment_min";

    private static final String PREFS = "cctv";
    private static final String PREF_ACTIVE = "active";
    private static final int NOTIFICATION_ID = 3;
    private static final int WIDTH = 640;
    private static final int HEIGHT = 480;
    private static final int FRAME_RATE = 15;
    private static final int BIT_RATE = 800000;
    private static final long RETRY_PAUSE_MS = 10000;
    private static final long JOIN_MS = 8000;
    private static final long LOG_LIMIT_BYTES = 512 * 1024;
    private static final long MINUTE_MS = 60000;

    private static volatile boolean recording;

    private final Object waitLock = new Object();
    private volatile boolean running;
    private volatile boolean recorderFailed;
    private volatile long maxBytes;
    private volatile long segmentMs;
    private Thread worker;
    private PowerManager.WakeLock wakeLock;

    // ---- called from the bridge and the boot receiver ------------------------------------------
    static void start(Context context, int maxGb, int segmentMinutes) {
        prefs(context).edit().putBoolean(PREF_ACTIVE, true).putInt(EXTRA_MAX_GB, maxGb)
                .putInt(EXTRA_SEGMENT_MIN, segmentMinutes).commit();
        Intent intent = new Intent(context, CctvService.class);
        intent.putExtra(EXTRA_MAX_GB, maxGb);
        intent.putExtra(EXTRA_SEGMENT_MIN, segmentMinutes);
        context.startService(intent);
    }

    static void stop(Context context) {
        prefs(context).edit().putBoolean(PREF_ACTIVE, false).commit();
        context.stopService(new Intent(context, CctvService.class));
    }

    /** After a reboot: recording continues if it was on when the tablet went down. */
    static void resumeIfActive(Context context) {
        if (prefs(context).getBoolean(PREF_ACTIVE, false)) {
            context.startService(new Intent(context, CctvService.class));
        }
    }

    /** The reply text after "OK " for cctv status. */
    static String status() {
        return (recording ? "recording " : "stopped ") + CctvQuota.summary(DIR);
    }

    private static SharedPreferences prefs(Context context) {
        return context.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    // ---- service --------------------------------------------------------------------------------
    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        SharedPreferences saved = prefs(this);
        // A restart after the process was killed arrives without an intent: use the saved settings.
        if (intent == null && !saved.getBoolean(PREF_ACTIVE, false)) {
            stopSelf();
            return START_NOT_STICKY;
        }
        int maxGb = intent != null && intent.hasExtra(EXTRA_MAX_GB)
                ? intent.getIntExtra(EXTRA_MAX_GB, 5) : saved.getInt(EXTRA_MAX_GB, 5);
        int minutes = intent != null && intent.hasExtra(EXTRA_SEGMENT_MIN)
                ? intent.getIntExtra(EXTRA_SEGMENT_MIN, 10) : saved.getInt(EXTRA_SEGMENT_MIN, 10);
        maxBytes = maxGb * CctvQuota.GB;      // a second start only changes these two settings
        segmentMs = minutes * MINUTE_MS;
        if (worker == null) {
            startForeground(NOTIFICATION_ID, buildNotification());
            PowerManager power = (PowerManager) getSystemService(POWER_SERVICE);
            wakeLock = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "mts-cctv");
            wakeLock.acquire();
            running = true;
            recording = true;
            worker = new Thread(new Runnable() {
                @Override public void run() {
                    loop();
                }
            }, "cctv-recorder");
            worker.start();
            log("service started, quota " + maxGb + " GB, segments " + minutes + " min");
        }
        return START_STICKY;
    }

    private Notification buildNotification() {
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, PanelActivity.class), 0);
        return new Notification.Builder(this)
                .setContentTitle("Camera is recording")
                .setContentText("Saving to " + DIR.getPath())
                .setSmallIcon(R.mipmap.ic_launcher)
                .setContentIntent(open)
                .setOngoing(true)
                .build();
    }

    private void loop() {
        while (running) {
            if (!DIR.isDirectory() && !DIR.mkdirs()) {
                log("cannot create " + DIR);
                pause(RETRY_PAUSE_MS);
                continue;
            }
            File out = new File(DIR, "cctv_" + new SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(new Date())
                    + ".mp4");
            prune(out);
            try {
                recordSegment(out);
                log("segment " + out.getName() + " " + (out.length() / 1024) + " KB");
            } catch (Exception e) {
                log("segment failed: " + e);
                if (out.exists() && out.length() == 0) out.delete();
                pause(RETRY_PAUSE_MS);
            }
            prune(null);
        }
    }

    private void prune(File keep) {
        for (String name : CctvQuota.prune(DIR, maxBytes, keep)) {
            log("quota reached, deleted " + name);
        }
    }

    private void recordSegment(File out) throws IOException {
        Camera camera = null;
        MediaRecorder recorder = null;
        SurfaceTexture texture = null;
        Surface surface = null;
        boolean started = false;
        recorderFailed = false;
        try {
            camera = Camera.open();
            texture = new SurfaceTexture(0);
            camera.setPreviewTexture(texture);
            configurePreview(camera);
            camera.startPreview();
            camera.unlock();
            surface = new Surface(texture);
            recorder = newRecorder(camera, surface, out);
            recorder.prepare();
            recorder.start();
            started = true;
            waitForSegmentEnd();
        } finally {
            if (recorder != null) {
                boolean valid = finishRecorder(recorder, started);
                if (!valid && out.exists()) out.delete();
            }
            if (camera != null) {
                try {
                    camera.lock();
                    camera.stopPreview();
                } catch (RuntimeException ignored) {
                    // the camera is being released anyway
                }
                camera.release();
            }
            if (surface != null) surface.release();
            if (texture != null) texture.release();
        }
        if (recorderFailed) throw new IOException("recorder reported an error");
    }

    private MediaRecorder newRecorder(Camera camera, Surface surface, File out) {
        MediaRecorder recorder = new MediaRecorder();
        recorder.setCamera(camera);
        recorder.setVideoSource(MediaRecorder.VideoSource.CAMERA);
        recorder.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4);
        recorder.setVideoEncoder(MediaRecorder.VideoEncoder.H264);
        recorder.setVideoSize(WIDTH, HEIGHT);
        recorder.setVideoFrameRate(FRAME_RATE);
        recorder.setVideoEncodingBitRate(BIT_RATE);
        recorder.setOutputFile(out.getPath());
        recorder.setPreviewDisplay(surface);
        recorder.setOnErrorListener(new MediaRecorder.OnErrorListener() {
            @Override public void onError(MediaRecorder mr, int what, int extra) {
                recorderFailed = true;
                wakeWaiter();
            }
        });
        return recorder;
    }

    /** Stops the recorder so the mp4 gets its index. Returns false if the file is not usable. */
    private static boolean finishRecorder(MediaRecorder recorder, boolean started) {
        boolean valid = started;
        if (started) {
            try {
                recorder.stop();
            } catch (RuntimeException e) {
                valid = false;   // stop() throws when no frame was written
            }
        }
        recorder.reset();
        recorder.release();
        return valid;
    }

    private static void configurePreview(Camera camera) {
        try {
            Camera.Parameters parameters = camera.getParameters();
            List<Camera.Size> sizes = parameters.getSupportedPreviewSizes();
            if (sizes != null) {
                for (Camera.Size size : sizes) {
                    if (size.width == WIDTH && size.height == HEIGHT) {
                        parameters.setPreviewSize(WIDTH, HEIGHT);
                        break;
                    }
                }
            }
            parameters.setRecordingHint(true);
            camera.setParameters(parameters);
        } catch (RuntimeException ignored) {
            // keep the camera's defaults
        }
    }

    private void waitForSegmentEnd() {
        long deadline = System.currentTimeMillis() + segmentMs;
        synchronized (waitLock) {
            while (running && !recorderFailed) {
                long left = deadline - System.currentTimeMillis();
                if (left <= 0) break;
                try {
                    waitLock.wait(left);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    return;
                }
            }
        }
    }

    private void wakeWaiter() {
        synchronized (waitLock) {
            waitLock.notifyAll();
        }
    }

    private void pause(long millis) {
        synchronized (waitLock) {
            try {
                if (running) waitLock.wait(millis);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        }
    }

    // ---- log -------------------------------------------------------------------------------------
    private static synchronized void log(String text) {
        try {
            DIR.mkdirs();
            if (LOG.length() > LOG_LIMIT_BYTES) LOG.delete();
            FileOutputStream out = new FileOutputStream(LOG, true);
            String stamp = new SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(new Date());
            out.write((stamp + " " + text + "\n").getBytes("UTF-8"));
            out.close();
        } catch (IOException ignored) {
            // storage not available: nowhere to report to
        }
    }

    @Override public void onDestroy() {
        running = false;
        wakeWaiter();
        if (worker != null) {
            try {
                worker.join(JOIN_MS);   // lets the current segment be closed properly
            } catch (InterruptedException ignored) {
                Thread.currentThread().interrupt();
            }
        }
        recording = false;
        if (wakeLock != null && wakeLock.isHeld()) wakeLock.release();
        log("service stopped");
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) {
        return null;
    }
}
