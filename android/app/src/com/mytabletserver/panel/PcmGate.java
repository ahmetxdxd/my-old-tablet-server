package com.mytabletserver.panel;

import java.io.IOException;
import java.io.InputStream;
import java.security.MessageDigest;
import java.security.SecureRandom;

/**
 * Decides who may send PCM to port 4711. Loopback clients always may. Other clients only while
 * "speakers open" is active and only with the key from that call, sent as the first line
 * "KEY <key>". Plain Java, no Android classes.
 */
final class PcmGate {
    private static final int MAX_LINE = 128;
    private static final int KEY_BYTES = 16;

    private final SecureRandom random = new SecureRandom();
    private String key;   // null while closed

    /** Opens the port to the LAN and returns the key clients must present. */
    synchronized String open() {
        byte[] raw = new byte[KEY_BYTES];
        random.nextBytes(raw);
        StringBuilder hex = new StringBuilder();
        for (byte b : raw) hex.append(String.format("%02x", b & 255));
        key = hex.toString();
        return key;
    }

    synchronized void close() {
        key = null;
    }

    synchronized boolean isOpen() {
        return key != null;
    }

    /** firstLine is only looked at for non-loopback clients; it may be null. */
    synchronized boolean admit(boolean loopback, String firstLine) {
        if (loopback) return true;
        if (key == null || firstLine == null) return false;
        String expected = "KEY " + key;
        return MessageDigest.isEqual(ascii(firstLine.trim()), ascii(expected));
    }

    /** The handshake line; null when missing or over-long. */
    static String readLine(InputStream in) throws IOException {
        return LineReader.read(in, MAX_LINE);
    }

    private static byte[] ascii(String text) {
        byte[] out = new byte[text.length()];
        for (int i = 0; i < out.length; i++) out[i] = (byte) text.charAt(i);
        return out;
    }
}
