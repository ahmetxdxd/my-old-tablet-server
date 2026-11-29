package com.mytabletserver.panel;

import android.app.Notification;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.os.IBinder;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;

/**
 * Streams the microphone (16 kHz mono PCM) to the panel server on 127.0.0.1:5058, where the wake
 * word is recognized. The audio never leaves the device from here. Only the panel server starts
 * or stops this service, and the permanent notification shows that the microphone is live.
 */
public class MicService extends Service {
    private static final int RATE = 16000;
    private static final int PORT = 5058;
    private volatile boolean running;
    private Thread worker;

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (worker == null) {
            startForeground(1, buildNotification());
            running = true;
            worker = new Thread(new Runnable() {
                @Override public void run() {
                    stream();
                }
            }, "mic-stream");
            worker.start();
        }
        return START_STICKY;
    }

    private Notification buildNotification() {
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, PanelActivity.class), 0);
        return new Notification.Builder(this)
                .setContentTitle("Jarvis is listening")
                .setContentText("Microphone on. Turn it off in Tablet Panel > Jarvis.")
                .setSmallIcon(R.mipmap.ic_launcher)
                .setContentIntent(open)
                .setOngoing(true)
                .build();
    }

    private void stream() {
        int minimum = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
        byte[] buffer = new byte[3200];
        while (running) {
            AudioRecord recorder = null;
            Socket socket = null;
            try {
                socket = new Socket();
                socket.connect(new InetSocketAddress("127.0.0.1", PORT), 2000);
                OutputStream out = socket.getOutputStream();
                recorder = new AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE,
                        AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, Math.max(minimum, 16000));
                recorder.startRecording();
                while (running) {
                    int count = recorder.read(buffer, 0, buffer.length);
                    if (count > 0) out.write(buffer, 0, count);
                    else if (count < 0) break;
                }
            } catch (IOException e) {
                pause();   // panel server not up yet, or restarting
            } catch (IllegalStateException e) {
                pause();   // another app holds the microphone
            } finally {
                if (recorder != null) recorder.release();
                if (socket != null) {
                    try { socket.close(); } catch (IOException ignored) { }
                }
            }
        }
    }

    private void pause() {
        try {
            Thread.sleep(3000);
        } catch (InterruptedException ignored) {
            running = false;
        }
    }

    @Override public void onDestroy() {
        running = false;
        if (worker != null) worker.interrupt();
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) {
        return null;
    }
}
