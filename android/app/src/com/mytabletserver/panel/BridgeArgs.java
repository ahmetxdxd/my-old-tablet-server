package com.mytabletserver.panel;

/** Argument parsing for the bridge commands. Plain Java, no Android classes. */
final class BridgeArgs {
    static final int CCTV_MAX_GB = 1000;
    static final int CCTV_MAX_SEGMENT_MIN = 240;

    private BridgeArgs() {
    }

    static boolean isHttpUrl(String text) {
        String lower = text.toLowerCase(java.util.Locale.ROOT);
        return (lower.startsWith("http://") && lower.length() > 7)
                || (lower.startsWith("https://") && lower.length() > 8);
    }

    /** "pkg/Class" or "pkg/.Class": an Android component name. */
    static boolean isComponent(String text) {
        return text.matches("[A-Za-z][A-Za-z0-9_]*(\\.[A-Za-z0-9_]+)+/\\.?[A-Za-z0-9_$]+(\\.[A-Za-z0-9_$]+)*");
    }

    /** Any "scheme://rest" address without whitespace (http, https, vnc ...). */
    static boolean isUri(String text) {
        return text.matches("[A-Za-z][A-Za-z0-9+.-]*://\\S+");
    }

    /** "view" argument "<component> <uri>" -> {component, uri}; null if invalid. */
    static String[] viewTarget(String argument) {
        String[] words = words(argument);
        if (words.length != 2 || !isComponent(words[0]) || !isUri(words[1])) return null;
        return words;
    }

    static boolean isAbsolutePath(String text) {
        return text.startsWith("/") && text.indexOf('\0') < 0;
    }

    /** "on" -> TRUE, "off" -> FALSE, anything else -> null. */
    static Boolean onOff(String text) {
        if (text.equals("on")) return Boolean.TRUE;
        if (text.equals("off")) return Boolean.FALSE;
        return null;
    }

    /** "start 5 10" or "start" (defaults 5 GB, 10 min) -> {maxGb, segmentMinutes}; null if invalid. */
    static int[] cctvStart(String[] words) {
        if (words.length == 0 || !words[0].equals("start") || words.length > 3) return null;
        int maxGb = 5;
        int segMin = 10;
        try {
            if (words.length > 1) maxGb = Integer.parseInt(words[1]);
            if (words.length > 2) segMin = Integer.parseInt(words[2]);
        } catch (NumberFormatException e) {
            return null;
        }
        if (maxGb < 1 || maxGb > CCTV_MAX_GB || segMin < 1 || segMin > CCTV_MAX_SEGMENT_MIN) return null;
        return new int[] {maxGb, segMin};
    }

    static String[] words(String argument) {
        String trimmed = argument.trim();
        return trimmed.isEmpty() ? new String[0] : trimmed.split("\\s+");
    }

    /** The reply text after "OK " for screensaver-state. */
    static String screensaverState(String path, boolean clock, boolean battery, boolean date) {
        if (path == null) return "off";
        return "on " + path + " clock=" + (clock ? 1 : 0) + " battery=" + (battery ? 1 : 0)
                + " date=" + (date ? 1 : 0);
    }

    /** Dotted form of WifiInfo.getIpAddress(), which is little-endian; empty for 0 (not connected). */
    static String ipv4(int address) {
        if (address == 0) return "";
        return (address & 255) + "." + (address >> 8 & 255) + "." + (address >> 16 & 255) + "."
                + (address >> 24 & 255);
    }

    /** Android package names only: letters, digits, underscore and dots. */
    static boolean isPackageName(String text) {
        return text.matches("[A-Za-z][A-Za-z0-9_]*(\\.[A-Za-z0-9_]+)+");
    }
}
