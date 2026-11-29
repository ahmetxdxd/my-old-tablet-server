package com.mytabletserver.panel;

import android.app.Service;
import android.content.Intent;
import android.os.IBinder;

/**
 * Keeps the audio ports (PCM 4711, commands 4712) open. Started by RuntimeService and at boot; all
 * the work is in AudioEngine, which the bridge also uses directly, so a bridge command never depends
 * on this service having been started first.
 */
public class AudioService extends Service {
    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        AudioEngine.get(this).start();
        return START_STICKY;
    }

    @Override public void onDestroy() {
        AudioEngine.get(this).shutdown();
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) {
        return null;
    }
}
