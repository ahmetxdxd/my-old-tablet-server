package com.mytabletserver.panel;

import java.security.MessageDigest;

/** One parsed bridge line: "token command argument". Plain Java, no Android classes. */
final class BridgeRequest {
    final String token;
    final String command;
    final String argument;

    private BridgeRequest(String token, String command, String argument) {
        this.token = token;
        this.command = command;
        this.argument = argument;
    }

    /** Returns null when the line has no token and command. The argument keeps its inner spaces. */
    static BridgeRequest parse(String line) {
        if (line == null) return null;
        String[] parts = line.replace("\r", "").split(" ", 3);
        if (parts.length < 2 || parts[0].isEmpty() || parts[1].isEmpty()) return null;
        String argument = parts.length > 2 ? parts[2].trim() : "";
        return new BridgeRequest(parts[0], parts[1], argument);
    }

    /** Constant-time comparison: a loopback port is reachable by every app on the device. */
    boolean authorized(String expectedToken) {
        if (expectedToken == null || expectedToken.isEmpty()) return false;
        return MessageDigest.isEqual(utf8(token), utf8(expectedToken));
    }

    private static byte[] utf8(String text) {
        try {
            return text.getBytes("UTF-8");
        } catch (java.io.UnsupportedEncodingException e) {
            throw new IllegalStateException(e);
        }
    }
}
