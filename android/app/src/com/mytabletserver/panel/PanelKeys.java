package com.mytabletserver.panel;

/** Plain helpers for the volume keys, kept apart from the Activity so they can be tested without Android. */
final class PanelKeys {
    static final String MARK = "[vk]";
    static final int KEYCODE_VOLUME_UP = 24;      // android.view.KeyEvent values, stable since API 1
    static final int KEYCODE_VOLUME_DOWN = 25;

    private PanelKeys() { }

    static boolean wantsVolumeKeys(String title) {
        return title != null && title.contains(MARK);
    }

    /** "up", "down", or null for any other key. */
    static String direction(int keyCode) {
        if (keyCode == KEYCODE_VOLUME_UP) return "up";
        if (keyCode == KEYCODE_VOLUME_DOWN) return "down";
        return null;
    }

    static String script(String which) {
        return "javascript:window.Panel&&Panel.key&&Panel.key('" + ("up".equals(which) ? "up" : "down") + "');void 0";
    }
}
