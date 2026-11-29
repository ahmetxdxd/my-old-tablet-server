package com.mytabletserver.panel;

/** Delay before the next stream reconnect: 2 s, 4 s, 8 s ... capped at 60 s; gives up after 20 tries. */
final class RetryBackoff {
    static final int MAX_ATTEMPTS = 20;
    private static final long FIRST_MS = 2000;
    private static final long CAP_MS = 60000;

    private RetryBackoff() {
    }

    /** attempt starts at 1. Returns -1 once the attempts are used up. */
    static long delayMs(int attempt) {
        if (attempt < 1 || attempt > MAX_ATTEMPTS) return -1;
        long delay = FIRST_MS;
        for (int i = 1; i < attempt && delay < CAP_MS; i++) delay *= 2;
        return Math.min(delay, CAP_MS);
    }
}
