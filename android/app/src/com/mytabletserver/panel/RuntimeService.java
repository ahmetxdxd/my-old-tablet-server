package com.mytabletserver.panel;

import android.app.Notification;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.DhcpInfo;
import android.net.wifi.WifiManager;
import android.os.IBinder;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.security.SecureRandom;
import java.util.Map;
import java.util.TimeZone;

/**
 * The tablet's runtime: the panel server, Python and Hermes run here, inside this app's own files, on
 * rooted and stock tablets alike. Alpine's binaries are started through their own loader, so no chroot
 * or /lib is needed. The PC drops bundles in /sdcard/MyTabletServer and asks this service to unpack
 * them; it keeps the server alive and starts again after a reboot (see BootReceiver). It also starts
 * AudioService, which owns the audio ports.
 *
 * Unpacking runs code from shared storage, so it only happens on an explicit request, and the manifest
 * lets only the shell user (adb) make one: any app can write to /sdcard, none of them can get here.
 * The optional rootfs.tar.gz in the drop folder is not touched here: the server installs it itself.
 */
public class RuntimeService extends Service {
    static final String DROP = "/sdcard/MyTabletServer";
    private static final int RESTART_DELAY_MS = 5000;

    static final String EXTRA_UNPACK = "unpack";

    private volatile boolean running;
    private volatile boolean unpackRequested;
    private Thread worker;
    private Process server;
    private AndroidBridge bridge;

    /** True once a Python runtime has been unpacked, i.e. the PC has installed the runtime. */
    static boolean isConfigured(android.content.Context context) {
        return new File(context.getFilesDir(), "rt/usr/bin/python3.14").exists();
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        startService(new Intent(this, AudioService.class));
        if (intent != null && intent.getBooleanExtra(EXTRA_UNPACK, false)) {
            unpackRequested = true;
            if (server != null) server.destroy();   // the loop unpacks, then restarts it
        }
        if (worker == null) {
            startForeground(2, buildNotification());
            running = true;
            worker = new Thread(new Runnable() {
                @Override public void run() {
                    loop();
                }
            }, "panel-runtime");
            worker.start();
        }
        return START_STICKY;
    }

    private Notification buildNotification() {
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, PanelActivity.class), 0);
        return new Notification.Builder(this)
                .setContentTitle("Tablet server is running")
                .setContentText("Panel and Jarvis are active.")
                .setSmallIcon(R.mipmap.ic_launcher)
                .setContentIntent(open)
                .setOngoing(true)
                .build();
    }

    private void loop() {
        File files = getFilesDir();
        String token = newToken();
        bridge = new AndroidBridge(this, token);
        bridge.start();
        while (running) {
            try {
                if (unpackRequested) {
                    unpackRequested = false;
                    unpackDrops(files);
                }
                if (!new File(files, "rt/usr/bin/python3.14").exists()) {
                    sleepQuietly(RESTART_DELAY_MS);
                    continue;
                }
                server = startServer(files, token);
                server.waitFor();
            } catch (IOException e) {
                log(files, "runtime: " + e);
            } catch (InterruptedException e) {
                return;
            }
            sleepQuietly(RESTART_DELAY_MS);
        }
    }

    // ---- bundles from the PC ---------------------------------------------------------------
    private void unpackDrops(File files) throws IOException, InterruptedException {
        File busybox = new File(files, "busybox");
        File droppedBusybox = new File(DROP, "busybox-armv7");
        if (droppedBusybox.exists()) {
            copy(droppedBusybox, busybox);
            busybox.setExecutable(true, true);
            droppedBusybox.delete();
        }
        unpack(files, busybox, "python-armv7.tar.gz", "rt");
        unpack(files, busybox, "numpy-armv7.tar.gz", "rt");
        unpack(files, busybox, "panel.tar.gz", "app");
        File config = new File(DROP, "config.json");
        if (config.exists()) {
            File dest = new File(files, "etc/tablet-panel/config.json");
            dest.getParentFile().mkdirs();
            if (!dest.exists()) copy(config, dest);
            else mergePairing(files, config);
            config.delete();
        }
        writeScript(new File(files, "bin/python3"), "#!/system/bin/sh\n" + pythonEnvLines(files)
                + "exec " + pythonCommand(files) + " \"$@\"\n");
    }

    /** The PC's new pairing wins, but the settings saved on the tablet stay: the server merges. */
    private void mergePairing(File files, File config) throws IOException {
        copy(config, new File(files, "etc/tablet-panel/pairing.json"));
    }

    private void unpack(File files, File busybox, String name, String into) throws IOException, InterruptedException {
        File archive = new File(DROP, name);
        if (!archive.exists()) return;
        File target = new File(files, into);
        target.mkdirs();
        Process tar = new ProcessBuilder(busybox.getPath(), "tar", "-xzf", archive.getPath(), "-C", target.getPath())
                .redirectErrorStream(true).start();
        drain(tar.getInputStream());
        if (tar.waitFor() == 0) archive.delete();
        else log(files, "could not unpack " + name);
    }

    // ---- the panel server ------------------------------------------------------------------
    private String pythonCommand(File files) {
        String rt = new File(files, "rt").getPath();
        return rt + "/lib/ld-musl-armhf.so.1 --library-path " + rt + "/lib:" + rt + "/usr/lib " + rt + "/usr/bin/python3.14";
    }

    private String pythonEnvLines(File files) {
        return "export PYTHONHOME=" + files + "/rt/usr\n"
                + "export HOME=" + files + "/home\n"
                + "export TMPDIR=" + files + "/tmp\n";
    }

    /** Android kills this app's Java process on an update, but not the server it started. */
    private void killOrphanedServer() {
        File[] entries = new File("/proc").listFiles();
        if (entries == null) return;
        int self = android.os.Process.myPid();
        for (File entry : entries) {
            if (!entry.getName().matches("\\d+") || Integer.parseInt(entry.getName()) == self) continue;
            try {
                InputStream in = new FileInputStream(new File(entry, "cmdline"));
                byte[] buffer = new byte[1024];
                int count = in.read(buffer);
                in.close();
                if (count > 0 && new String(buffer, 0, count, "UTF-8").contains("/files/app/server.py")) {
                    android.os.Process.killProcess(Integer.parseInt(entry.getName()));
                }
            } catch (IOException ignored) {
                // gone already, or not ours
            }
        }
    }

    private Process startServer(File files, String token) throws IOException {
        killOrphanedServer();
        for (String dir : new String[] {"home", "tmp", "bin", "etc/tablet-panel"}) new File(files, dir).mkdirs();
        String rt = new File(files, "rt").getPath();
        String app = new File(files, "app").getPath();
        ProcessBuilder builder = new ProcessBuilder(rt + "/lib/ld-musl-armhf.so.1", "--library-path",
                rt + "/lib:" + rt + "/usr/lib", rt + "/usr/bin/python3.14", "-u", app + "/server.py");
        Map<String, String> env = builder.environment();
        env.put("PYTHONHOME", rt + "/usr");
        env.put("PYTHONPATH", app + ":" + app + "/rootless");
        env.put("HOME", files + "/home");
        env.put("TMPDIR", files + "/tmp");
        env.put("PATH", files + "/bin:/system/bin:/system/xbin");
        env.put("SSL_CERT_FILE", rt + "/etc/ssl/cert.pem");
        env.put("TZ", posixZone());
        env.put("TABLET_ZONE", TimeZone.getDefault().getID());
        env.put("TABLET_DNS", dnsServers());
        env.put("TABLET_BRIDGE_TOKEN", token);
        env.put("TABLET_PANEL_CONFIG", files + "/etc/tablet-panel/config.json");
        env.put("TABLET_HERMES_ROOT", files + "/hermes-agent");
        env.put("TABLET_BIN_DIR", files + "/bin");
        env.put("TABLET_PYTHON_WRAPPER", files + "/bin/python3");
        env.put("TABLET_APP_VERSION", appVersion());
        env.put("TABLET_FILES_DIR", files.getPath());
        builder.directory(new File(app));
        builder.redirectErrorStream(true);
        Process process = builder.start();
        final InputStream output = process.getInputStream();
        // On shared storage so `tablet logs` can read it; the server logs no secrets.
        final File logFile = new File(DROP, "panel.log");
        new Thread(new Runnable() {
            @Override public void run() {
                try {
                    logFile.getParentFile().mkdirs();
                    FileOutputStream out = new FileOutputStream(logFile);
                    byte[] buffer = new byte[4096];
                    int count;
                    while ((count = output.read(buffer)) > 0) {
                        out.write(buffer, 0, count);
                        out.flush();
                    }
                    out.close();
                } catch (IOException ignored) {
                    // the server ended
                }
            }
        }, "panel-log").start();
        return process;
    }

    private String appVersion() {
        try {
            return getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
        } catch (PackageManager.NameNotFoundException e) {
            return "";
        }
    }

    /** POSIX form of the current UTC offset: Alpine's Python has no zone database of its own here. */
    private String posixZone() {
        int minutes = TimeZone.getDefault().getOffset(System.currentTimeMillis()) / 60000;
        String sign = minutes >= 0 ? "-" : "+";   // POSIX counts the other way round
        int abs = Math.abs(minutes);
        return String.format("LOC%s%d:%02d", sign, abs / 60, abs % 60);
    }

    private String dnsServers() {
        WifiManager wifi = (WifiManager) getApplicationContext().getSystemService(WIFI_SERVICE);
        DhcpInfo info = wifi == null ? null : wifi.getDhcpInfo();
        if (info == null || info.dns1 == 0) return "";
        int d = info.dns1;
        return (d & 255) + "." + (d >> 8 & 255) + "." + (d >> 16 & 255) + "." + (d >> 24 & 255);
    }

    // ---- small helpers -----------------------------------------------------------------------
    private static String newToken() {
        byte[] raw = new byte[24];
        new SecureRandom().nextBytes(raw);
        StringBuilder hex = new StringBuilder();
        for (byte b : raw) hex.append(String.format("%02x", b));
        return hex.toString();
    }

    private static void copy(File from, File to) throws IOException {
        to.getParentFile().mkdirs();
        InputStream in = new FileInputStream(from);
        OutputStream out = new FileOutputStream(to);
        byte[] buffer = new byte[65536];
        int count;
        while ((count = in.read(buffer)) > 0) out.write(buffer, 0, count);
        in.close();
        out.close();
    }

    private static void writeScript(File file, String body) throws IOException {
        file.getParentFile().mkdirs();
        OutputStream out = new FileOutputStream(file);
        out.write(body.getBytes("UTF-8"));
        out.close();
        file.setExecutable(true, true);
    }

    private static void drain(InputStream stream) throws IOException {
        byte[] buffer = new byte[4096];
        while (stream.read(buffer) > 0) {
            // discard
        }
    }

    private static void log(File files, String text) {
        try {
            OutputStream out = new FileOutputStream(new File(files, "runtime.log"), true);
            out.write((text + "\n").getBytes("UTF-8"));
            out.close();
        } catch (IOException ignored) {
            // nowhere left to report to
        }
    }

    private void sleepQuietly(long millis) {
        try {
            Thread.sleep(millis);
        } catch (InterruptedException e) {
            running = false;
        }
    }

    @Override public void onDestroy() {
        running = false;
        if (worker != null) worker.interrupt();
        if (server != null) server.destroy();
        if (bridge != null) bridge.shutdown();
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) {
        return null;
    }
}
