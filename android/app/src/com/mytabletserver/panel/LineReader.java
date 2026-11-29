package com.mytabletserver.panel;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;

/** Reads one text line byte by byte, so nothing behind it (such as raw PCM) is consumed. No Android classes. */
final class LineReader {
    private LineReader() {
    }

    /**
     * Returns the line without its line ending, decoded as UTF-8. Null on EOF before any byte or when
     * the line is longer than maxBytes. A read timeout surfaces as the IOException the stream throws.
     */
    static String read(InputStream in, int maxBytes) throws IOException {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        while (bytes.size() <= maxBytes) {
            int b = in.read();
            if (b < 0) return bytes.size() == 0 ? null : bytes.toString("UTF-8");
            if (b == '\n') return bytes.toString("UTF-8");
            if (b != '\r') bytes.write(b);
        }
        return null;
    }
}
