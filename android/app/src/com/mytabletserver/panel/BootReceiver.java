package com.mytabletserver.panel;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** After a reboot: restarts the server (once the runtime is installed), the audio ports and a running CCTV recording. */
public class BootReceiver extends BroadcastReceiver {
    @Override public void onReceive(Context context, Intent intent) {
        if (RuntimeService.isConfigured(context)) {
            context.startService(new Intent(context, RuntimeService.class));
        }
        context.startService(new Intent(context, AudioService.class));
        CctvService.resumeIfActive(context);
    }
}
