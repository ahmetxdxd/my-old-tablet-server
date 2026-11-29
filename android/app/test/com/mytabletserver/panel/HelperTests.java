package com.mytabletserver.panel;

import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.util.Arrays;
import java.util.List;

/** Desktop tests for the helpers that need no Android classes. Run with test/run-tests.sh. */
public class HelperTests {
    private static int checks;
    private static int failures;

    public static void main(String[] args) throws Exception {
        bridgeRequest();
        bridgeArgs();
        lineReader();
        chime();
        backoff();
        pcmGate();
        cctvQuota();
        panelKeys();
        System.out.println(checks + " checks, " + failures + " failures");
        if (failures > 0) System.exit(1);
    }

    private static void check(boolean condition, String what) {
        checks++;
        if (!condition) {
            failures++;
            System.out.println("FAIL: " + what);
        }
    }

    private static void eq(Object expected, Object actual, String what) {
        check(expected == null ? actual == null : expected.equals(actual),
                what + " (expected <" + expected + ">, got <" + actual + ">)");
    }

    private static void bridgeRequest() {
        BridgeRequest r = BridgeRequest.parse("tok play /sdcard/My Music/a b.mp3\r");
        eq("tok", r.token, "token");
        eq("play", r.command, "command");
        eq("/sdcard/My Music/a b.mp3", r.argument, "argument keeps spaces, CR dropped");
        eq("", BridgeRequest.parse("tok panel").argument, "no argument");
        check(BridgeRequest.parse("tok") == null, "token only is malformed");
        check(BridgeRequest.parse("") == null, "empty line is malformed");
        check(BridgeRequest.parse(null) == null, "null line is malformed");
        check(r.authorized("tok"), "right token");
        check(!r.authorized("tok2"), "wrong token");
        check(!r.authorized(""), "empty expected token never matches");
        check(BridgeRequest.parse(" panel") == null, "empty token is malformed");
    }

    private static void bridgeArgs() {
        check(BridgeArgs.isHttpUrl("https://a.b/c.mp3"), "https url");
        check(BridgeArgs.isHttpUrl("HTTP://a"), "http url, upper case");
        check(!BridgeArgs.isHttpUrl("http://"), "bare scheme");
        check(!BridgeArgs.isHttpUrl("file:///x"), "file scheme");
        check(BridgeArgs.isAbsolutePath("/sdcard/x.mp4"), "absolute path");
        String[] view = BridgeArgs.viewTarget("com.iiordanov.freebVNC/com.iiordanov.bVNC.RemoteCanvasActivity "
                + "vnc://10.0.0.2:5900?VncPassword=abc");
        check(view != null && view[1].startsWith("vnc://10.0.0.2"), "view target parses");
        check(BridgeArgs.viewTarget("com.x/.Main vnc://h") != null, "short component name");
        check(BridgeArgs.viewTarget("com.x/Main") == null, "view needs an address");
        check(BridgeArgs.viewTarget("notacomponent vnc://h") == null, "view needs a component");
        check(BridgeArgs.viewTarget("com.x/Main file") == null, "view needs a scheme");
        check(BridgeArgs.viewTarget("com.x/Main vnc://h extra") == null, "view takes two words");
        check(!BridgeArgs.isAbsolutePath("x.mp4"), "relative path");
        eq(Boolean.TRUE, BridgeArgs.onOff("on"), "on");
        eq(Boolean.FALSE, BridgeArgs.onOff("off"), "off");
        eq(null, BridgeArgs.onOff("1"), "other");
        check(Arrays.equals(new int[] {5, 10}, BridgeArgs.cctvStart(new String[] {"start"})), "cctv defaults");
        check(Arrays.equals(new int[] {2, 5}, BridgeArgs.cctvStart(new String[] {"start", "2", "5"})), "cctv 2 5");
        check(BridgeArgs.cctvStart(new String[] {"start", "0", "5"}) == null, "cctv 0 GB rejected");
        check(BridgeArgs.cctvStart(new String[] {"start", "x"}) == null, "cctv non-number rejected");
        check(BridgeArgs.cctvStart(new String[] {"start", "1", "1", "1"}) == null, "cctv extra word rejected");
        check(BridgeArgs.cctvStart(new String[] {"stop"}) == null, "cctv stop is not start");
        eq(2, BridgeArgs.words("  clock   on ").length, "words splits on runs of spaces");
        eq(0, BridgeArgs.words("  ").length, "no words");
        eq("off", BridgeArgs.screensaverState(null, true, true, true), "state off");
        eq("on /sdcard/a.mp4 clock=1 battery=0 date=1",
                BridgeArgs.screensaverState("/sdcard/a.mp4", true, false, true), "state on");
        eq("192.168.1.20", BridgeArgs.ipv4(0x1401A8C0), "ipv4 little-endian");
        eq("", BridgeArgs.ipv4(0), "no ip");
        check(BridgeArgs.isPackageName("org.videolan.vlc"), "package name");
        check(!BridgeArgs.isPackageName("a; rm -rf /"), "package name with shell text");
        check(!BridgeArgs.isPackageName("nodots"), "package name needs a dot");
    }

    private static void lineReader() throws IOException {
        ByteArrayInputStream in = new ByteArrayInputStream("KEY abc\r\nPCMDATA".getBytes("UTF-8"));
        eq("KEY abc", LineReader.read(in, 64), "line read");
        eq(7, in.available(), "bytes after the line are left unread");
        check(LineReader.read(new ByteArrayInputStream(new byte[0]), 8) == null, "EOF gives null");
        check(LineReader.read(new ByteArrayInputStream("0123456789\n".getBytes("UTF-8")), 4) == null,
                "over-long line gives null");
        eq("ça", LineReader.read(new ByteArrayInputStream("ça\n".getBytes("UTF-8")), 16), "utf-8");
    }

    private static void chime() {
        byte[] pcm = Chime.pcm();
        int frames = (int) (44100 * 0.15);
        eq(frames * 4 * 4 * 5, pcm.length, "length: 4 notes x 5 rounds x 0.15 s, 16-bit stereo");
        check(Math.abs(left(pcm, 0)) < 2000, "starts near zero");
        check(left(pcm, 100) == right(pcm, 100), "channels identical");
        int peak = 0;
        for (int i = 0; i < frames; i++) peak = Math.max(peak, Math.abs(left(pcm, i)));
        check(peak > 27000 && peak <= 28000, "first note peaks near 28000, was " + peak);
        check(Math.abs(zeroCrossings(pcm, 0, frames) / 2 - 132) <= 1, "first note is 880 Hz (132 periods in 0.15 s)");
        int fourth = 3 * frames;
        check(Math.abs(zeroCrossings(pcm, fourth, fourth + frames) / 2 - 264) <= 1, "fourth note is 1760 Hz");
    }

    private static int left(byte[] pcm, int frame) {
        int at = frame * 4;
        return (short) ((pcm[at] & 255) | (pcm[at + 1] << 8));
    }

    private static int right(byte[] pcm, int frame) {
        int at = frame * 4 + 2;
        return (short) ((pcm[at] & 255) | (pcm[at + 1] << 8));
    }

    private static int zeroCrossings(byte[] pcm, int from, int to) {
        int crossings = 0;
        for (int i = from + 1; i < to; i++) {
            if ((left(pcm, i - 1) < 0) != (left(pcm, i) < 0)) crossings++;
        }
        return crossings;
    }

    private static void backoff() {
        eq(2000L, RetryBackoff.delayMs(1), "first delay");
        eq(4000L, RetryBackoff.delayMs(2), "second delay");
        eq(60000L, RetryBackoff.delayMs(10), "capped");
        eq(60000L, RetryBackoff.delayMs(RetryBackoff.MAX_ATTEMPTS), "capped at the last attempt");
        eq(-1L, RetryBackoff.delayMs(RetryBackoff.MAX_ATTEMPTS + 1), "gives up");
        eq(-1L, RetryBackoff.delayMs(0), "attempt 0 invalid");
    }

    private static void pcmGate() throws IOException {
        PcmGate gate = new PcmGate();
        check(gate.admit(true, null), "loopback needs no handshake");
        check(!gate.admit(false, "KEY whatever"), "LAN refused while closed");
        String key = gate.open();
        eq(32, key.length(), "key is 16 bytes of hex");
        check(gate.isOpen(), "open");
        check(gate.admit(false, "KEY " + key), "LAN with right key");
        check(gate.admit(false, "KEY " + key + "\r"), "trailing CR tolerated");
        check(!gate.admit(false, "KEY wrong"), "wrong key");
        check(!gate.admit(false, key), "key without KEY prefix");
        check(!gate.admit(false, null), "no first line");
        check(!gate.open().equals(key), "every open makes a new key");
        check(!gate.admit(false, "KEY " + key), "old key dead after reopen");
        gate.close();
        check(!gate.isOpen(), "closed");
        check(gate.admit(true, null), "loopback still fine when closed");
        check(!gate.admit(false, "KEY " + key), "LAN refused after close");
        eq("KEY k", PcmGate.readLine(new ByteArrayInputStream("KEY k\n".getBytes("UTF-8"))), "handshake line");
    }

    private static File segment(File dir, String name, int kb, long modified) throws IOException {
        File file = new File(dir, name);
        FileOutputStream out = new FileOutputStream(file);
        out.write(new byte[kb * 1024]);
        out.close();
        file.setLastModified(modified);
        return file;
    }

    private static void cctvQuota() throws IOException {
        File dir = java.nio.file.Files.createTempDirectory("cctv-test").toFile();
        long t = 1700000000000L;
        segment(dir, "cctv_c.mp4", 400, t + 2000);
        segment(dir, "cctv_a.mp4", 400, t);
        segment(dir, "cctv_b.mp4", 400, t + 1000);
        segment(dir, "cctv.log", 50, t - 5000);
        eq("[cctv_a.mp4, cctv_b.mp4, cctv_c.mp4]", names(CctvQuota.segments(dir)), "oldest first, log excluded");
        eq("3 1", CctvQuota.summary(dir), "summary: files and whole MB (1200 KB)");
        eq(0, CctvQuota.prune(dir, 2000L * 1024, null).size(), "under quota: nothing removed");
        List<String> removed = CctvQuota.prune(dir, 900L * 1024, null);
        eq("[cctv_a.mp4]", removed.toString(), "oldest removed first");
        check(!new File(dir, "cctv_a.mp4").exists() && new File(dir, "cctv_b.mp4").exists(), "files on disk");
        check(new File(dir, "cctv.log").exists(), "log never pruned");
        File current = new File(dir, "cctv_b.mp4");
        removed = CctvQuota.prune(dir, 100L * 1024, current);
        eq("[cctv_c.mp4]", removed.toString(), "the segment being written survives, others go");
        check(current.exists(), "kept file still there");
        eq("1 0", CctvQuota.summary(dir), "summary after prune");
        eq("0 0", CctvQuota.summary(new File(dir, "missing")), "missing folder");
        for (File f : dir.listFiles()) f.delete();
        dir.delete();
    }

    private static void panelKeys() {
        check(PanelKeys.wantsVolumeKeys("Tablet panel [vk]"), "title with the mark");
        check(!PanelKeys.wantsVolumeKeys("Tablet panel"), "title without the mark");
        check(!PanelKeys.wantsVolumeKeys(null), "no title yet");
        eq("up", PanelKeys.direction(24), "volume up");
        eq("down", PanelKeys.direction(25), "volume down");
        check(PanelKeys.direction(4) == null, "back key is not ours");
        eq("javascript:window.Panel&&Panel.key&&Panel.key('up');void 0", PanelKeys.script("up"), "script up");
        eq("javascript:window.Panel&&Panel.key&&Panel.key('down');void 0", PanelKeys.script("x'); alert(1); ('"), "script never echoes input");
    }

    private static String names(List<File> files) {
        StringBuilder out = new StringBuilder("[");
        for (int i = 0; i < files.size(); i++) out.append(i > 0 ? ", " : "").append(files.get(i).getName());
        return out.append("]").toString();
    }
}
