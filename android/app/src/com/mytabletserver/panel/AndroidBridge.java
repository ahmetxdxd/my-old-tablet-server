package com.mytabletserver.panel;

import android.app.ActivityManager;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.media.AudioManager;
import android.net.Uri;
import android.net.wifi.WifiInfo;
import android.net.wifi.WifiManager;
import android.os.BatteryManager;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import java.io.File;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;

/**
 * What the Python server cannot do from inside an app sandbox, done through Android's own APIs.
 * Loopback only, and every request must carry the token given to the server at startup, since any
 * app on the device can reach a loopback port. One request per connection: "token command args".
 * Each call runs on its own worker thread, so anything touching the UI is handed to an activity that
 * posts it to the main thread itself.
 */
class AndroidBridge extends Thread {
    static final int PORT = 5059;

    private static final int REQUEST_TIMEOUT_MS = 5000;
    private static final int REQUEST_MAX_BYTES = 8192;
    private static final String VLC = "org.videolan.vlc";
    private static final String LIGHTNING = "acr.browser.lightning";
    private static final long VLC_KILL_DELAY_MS = 1000;

    private final Context context;
    private final String token;
    private final Handler main = new Handler(Looper.getMainLooper());
    private ServerSocket listener;
    private volatile boolean vlcStarted;

    AndroidBridge(Context context, String token) {
        super("android-bridge");
        this.context = context.getApplicationContext();
        this.token = token;
    }

    @Override public void run() {
        try {
            listener = new ServerSocket(PORT, 8, InetAddress.getByName("127.0.0.1"));
            while (true) {
                final Socket client = listener.accept();
                new Thread(new Runnable() {
                    @Override public void run() {
                        serve(client);
                    }
                }, "bridge-call").start();
            }
        } catch (IOException e) {
            // closed by shutdown()
        }
    }

    void shutdown() {
        try {
            if (listener != null) listener.close();
        } catch (IOException ignored) {
            // already closed
        }
    }

    private void serve(Socket client) {
        try {
            client.setSoTimeout(REQUEST_TIMEOUT_MS);
            BridgeRequest request = BridgeRequest.parse(LineReader.read(client.getInputStream(), REQUEST_MAX_BYTES));
            client.setSoTimeout(0);
            String reply;
            if (request == null || !request.authorized(token)) {
                reply = "ERR unauthorized";
            } else {
                reply = safeHandle(request.command, request.argument);
            }
            OutputStream out = client.getOutputStream();
            out.write((reply + "\n").getBytes("UTF-8"));
            out.flush();
        } catch (Exception e) {
            // a failed call only concerns its caller
        } finally {
            try {
                client.close();
            } catch (IOException ignored) {
                // nothing to do
            }
        }
    }

    private String safeHandle(String command, String arg) {
        try {
            return handle(command, arg);
        } catch (Exception e) {
            return "ERR " + e.getClass().getSimpleName() + (e.getMessage() == null ? "" : ": " + e.getMessage());
        }
    }

    private String handle(String command, String arg) throws Exception {
        switch (command) {
            case "volume": return volume(arg);
            case "brightness": return brightness(arg);
            case "get-brightness":
                return "OK " + Settings.System.getInt(context.getContentResolver(), Settings.System.SCREEN_BRIGHTNESS);
            case "launch": return launch(arg);
            case "panel": return startActivity(new Intent(context, PanelActivity.class), "OK Opened");
            case "mic": return mic(arg);
            case "play": return reply(audio().playFile(arg, true));
            case "stop": audio().stopFile(); return "OK";
            case "play-url": return reply(audio().playStream(arg));
            case "stop-audio": audio().stopAll(); return "OK";
            case "tone": audio().tone(); return "OK";
            case "audio-state": return "OK " + audio().state();
            case "speakers": return speakers(arg);
            case "packages": return packages();
            case "install": return install(arg);
            case "uninstall": return uninstall(arg);
            case "trim": return trim();
            case "battery": return battery();
            case "model": return "OK " + android.os.Build.MANUFACTURER + " " + android.os.Build.MODEL;
            case "screensaver": return screensaver(arg);
            case "screensaver-opt": return screensaverOption(arg);
            case "screensaver-state": return "OK " + ScreensaverActivity.state(context);
            case "video": return video(arg);
            case "open-url": return openUrl(arg);
            case "view": return view(arg);
            case "cctv": return cctv(arg);
            case "screen-off": return "ERR needs root";   // no device-admin or system permission in a plain app
            case "wifi-ip": return wifiIp();
            case "home": return startActivity(HomeScreen.intent(), "OK");
            case "home-app": return HomeScreen.handle(context, arg.trim());
            case "apps": return HomeScreen.apps(context);
            case "android-settings": return startActivity(new Intent(Settings.ACTION_SETTINGS), "OK Opened");
            case "kill": return kill(arg);
            default: return "ERR unknown command";
        }
    }

    // ---- small helpers -------------------------------------------------------------------------
    private AudioEngine audio() {
        AudioEngine engine = AudioEngine.get(context);
        engine.start();   // no-op when AudioService already did
        return engine;
    }

    /** null means success. */
    private static String reply(String error) {
        return error == null ? "OK" : "ERR " + error;
    }

    private String startActivity(Intent intent, String ok) {
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        context.startActivity(intent);
        return ok;
    }

    private boolean isInstalled(String packageName) {
        try {
            context.getPackageManager().getPackageInfo(packageName, 0);
            return true;
        } catch (PackageManager.NameNotFoundException e) {
            return false;
        }
    }

    private static int intInRange(String text, int min, int max, String what) {
        int value = Integer.parseInt(text.trim());
        if (value < min || value > max) throw new IllegalArgumentException(what + " must be " + min + ".." + max);
        return value;
    }

    // ---- system settings -----------------------------------------------------------------------
    private String volume(String arg) {
        int percent = intInRange(arg, 0, 100, "volume");
        AudioManager audio = (AudioManager) context.getSystemService(Context.AUDIO_SERVICE);
        int max = audio.getStreamMaxVolume(AudioManager.STREAM_MUSIC);
        audio.setStreamVolume(AudioManager.STREAM_MUSIC, percent * max / 100, 0);
        return "OK Volume " + percent + "%";
    }

    private String brightness(String arg) {
        int level = intInRange(arg, 0, 255, "brightness");
        Settings.System.putInt(context.getContentResolver(), Settings.System.SCREEN_BRIGHTNESS_MODE,
                Settings.System.SCREEN_BRIGHTNESS_MODE_MANUAL);
        Settings.System.putInt(context.getContentResolver(), Settings.System.SCREEN_BRIGHTNESS, level);
        return "OK Brightness " + level;
    }

    private String battery() {
        Intent state = context.registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        if (state == null) return "ERR battery state unavailable";
        int level = state.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
        int scale = state.getIntExtra(BatteryManager.EXTRA_SCALE, 100);
        int temp = state.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, -1);
        int status = state.getIntExtra(BatteryManager.EXTRA_STATUS, 0);
        return "OK " + (level * 100 / Math.max(scale, 1)) + " " + temp + " " + status;
    }

    private String wifiIp() {
        WifiManager wifi = (WifiManager) context.getSystemService(Context.WIFI_SERVICE);
        WifiInfo info = wifi == null ? null : wifi.getConnectionInfo();
        return "OK " + (info == null ? "" : BridgeArgs.ipv4(info.getIpAddress()));
    }

    // ---- apps ----------------------------------------------------------------------------------
    private String launch(String packageName) {
        Intent intent = context.getPackageManager().getLaunchIntentForPackage(packageName);
        if (intent == null) return "ERR " + packageName + " is not installed";
        return startActivity(intent, "OK Opened");
    }

    private String kill(String packageName) {
        if (!BridgeArgs.isPackageName(packageName)) return "ERR not a package name";
        killPackage(packageName);
        return "OK";
    }

    private void killPackage(String packageName) {
        ActivityManager manager = (ActivityManager) context.getSystemService(Context.ACTIVITY_SERVICE);
        manager.killBackgroundProcesses(packageName);
    }

    private String packages() {
        StringBuilder names = new StringBuilder("OK");
        for (PackageInfo info : context.getPackageManager().getInstalledPackages(0)) {
            names.append(' ').append(info.packageName);
        }
        return names.toString();
    }

    private String install(String path) {
        // Android asks the user to confirm: an app without root cannot install silently.
        File apk = new File(path);
        if (!apk.exists()) return "ERR file not found";
        Intent intent = new Intent(Intent.ACTION_VIEW);
        intent.setDataAndType(Uri.fromFile(apk), "application/vnd.android.package-archive");
        return startActivity(intent, "OK Confirm the install on the screen.");
    }

    /** Stops apps that only sit in the background (cached), like Android's own memory cleaner. */
    private String trim() {
        ActivityManager manager = (ActivityManager) context.getSystemService(Context.ACTIVITY_SERVICE);
        ActivityManager.MemoryInfo before = new ActivityManager.MemoryInfo();
        manager.getMemoryInfo(before);
        java.util.Set<String> stopped = new java.util.HashSet<String>();
        java.util.List<ActivityManager.RunningAppProcessInfo> running = manager.getRunningAppProcesses();
        if (running != null) {
            for (ActivityManager.RunningAppProcessInfo info : running) {
                if (info.importance < ActivityManager.RunningAppProcessInfo.IMPORTANCE_BACKGROUND || info.pkgList == null) continue;
                for (String pkg : info.pkgList) {
                    if (pkg.equals(context.getPackageName()) || !stopped.add(pkg)) continue;
                    manager.killBackgroundProcesses(pkg);
                }
            }
        }
        ActivityManager.MemoryInfo after = new ActivityManager.MemoryInfo();
        manager.getMemoryInfo(after);
        long freed = Math.max(0, (after.availMem - before.availMem) / 1048576);
        return "OK Stopped " + stopped.size() + " background apps" + (freed > 0 ? "; " + freed + " MB more free memory." : ".");
    }

    private String uninstall(String packageName) {
        // Android asks the user to confirm, as for installs
        if (!BridgeArgs.isPackageName(packageName)) return "ERR not a package name";
        if (!isInstalled(packageName)) return "ERR " + packageName + " is not installed";
        Intent intent = new Intent(Intent.ACTION_DELETE, Uri.parse("package:" + packageName));
        return startActivity(intent, "OK Confirm the removal on the screen.");
    }

    private String openUrl(String url) {
        if (!BridgeArgs.isHttpUrl(url)) return "ERR not an http(s) URL";
        Intent intent = new Intent(Intent.ACTION_VIEW, Uri.parse(url));
        if (isInstalled(LIGHTNING)) {
            Intent preferred = new Intent(intent).setPackage(LIGHTNING);
            if (context.getPackageManager().resolveActivity(preferred, 0) != null) intent = preferred;
        }
        return startActivity(intent, "OK");
    }

    /** `view <package/Class> <uri>`: open one exact activity on an address (the bVNC second screen). */
    private String view(String arg) {
        String[] target = BridgeArgs.viewTarget(arg);
        if (target == null) return "ERR usage: view <package/Class> <uri>";
        Intent intent = new Intent(Intent.ACTION_VIEW, Uri.parse(target[1]));
        intent.setComponent(ComponentName.unflattenFromString(target[0]));
        intent.addFlags(Intent.FLAG_ACTIVITY_CLEAR_TASK);   // a fresh viewer, not the last session's
        return startActivity(intent, "OK");
    }

    // ---- audio ---------------------------------------------------------------------------------
    private String mic(String arg) {
        Intent service = new Intent(context, MicService.class);
        if (arg.equals("on")) context.startService(service);
        else context.stopService(service);
        return "OK";
    }

    private String speakers(String arg) {
        if (arg.equals("open")) return "OK " + audio().openSpeakers();
        if (arg.equals("close")) {
            audio().closeSpeakers();
            return "OK";
        }
        return "ERR usage: speakers open|close";
    }

    // ---- screensaver and video -------------------------------------------------------------------
    private String screensaver(String arg) {
        if (arg.equals("stop")) {
            ScreensaverActivity.close();
            return "OK";
        }
        if (!BridgeArgs.isAbsolutePath(arg) || !new File(arg).isFile()) return "ERR video file not found";
        ScreensaverActivity.open(context, arg);
        return "OK";
    }

    private String screensaverOption(String arg) {
        String[] words = BridgeArgs.words(arg);
        Boolean on = words.length == 2 ? BridgeArgs.onOff(words[1]) : null;
        boolean known = words.length == 2 && (words[0].equals(ScreensaverActivity.OPT_CLOCK)
                || words[0].equals(ScreensaverActivity.OPT_BATTERY) || words[0].equals(ScreensaverActivity.OPT_DATE));
        if (!known || on == null) return "ERR usage: screensaver-opt clock|date|battery on|off";
        ScreensaverActivity.setOption(context, words[0], on.booleanValue());
        return "OK";
    }

    private String video(String arg) {
        if (arg.equals("stop")) return stopVideo();
        boolean url = BridgeArgs.isHttpUrl(arg);
        if (!url && !(BridgeArgs.isAbsolutePath(arg) && new File(arg).isFile())) {
            return "ERR not an http(s) URL or an existing file";
        }
        if (isInstalled(VLC)) {
            Intent intent = new Intent(Intent.ACTION_VIEW);
            intent.setDataAndType(VideoActivity.toUri(arg), "video/*");
            intent.setPackage(VLC);
            vlcStarted = true;
            return startActivity(intent, "OK");
        }
        VideoActivity.open(context, arg);
        return "OK";
    }

    private String stopVideo() {
        VideoActivity.close();
        if (vlcStarted) {
            vlcStarted = false;
            // VLC is only killable once it is no longer the foreground app: show our panel first.
            startActivity(new Intent(context, PanelActivity.class), "");
            main.postDelayed(new Runnable() {
                @Override public void run() {
                    killPackage(VLC);
                }
            }, VLC_KILL_DELAY_MS);
        }
        return "OK";
    }

    // ---- camera --------------------------------------------------------------------------------
    private String cctv(String arg) {
        String[] words = BridgeArgs.words(arg);
        String action = words.length == 0 ? "" : words[0];
        if (action.equals("status")) return "OK " + CctvService.status();
        if (action.equals("stop")) {
            CctvService.stop(context);
            return "OK";
        }
        int[] settings = BridgeArgs.cctvStart(words);
        if (settings == null) return "ERR usage: cctv start <maxGb> <segMinutes> | stop | status";
        if (!context.getPackageManager().hasSystemFeature(PackageManager.FEATURE_CAMERA)) return "ERR no camera";
        CctvService.start(context, settings[0], settings[1]);
        return "OK";
    }
}
