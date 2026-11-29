package com.mytabletserver.panel;

import java.io.File;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;

/** Segment bookkeeping for the CCTV folder: counting, size and oldest-first pruning. No Android classes. */
final class CctvQuota {
    static final long MB = 1024L * 1024L;
    static final long GB = 1024L * MB;

    private CctvQuota() {
    }

    /** The recorded segments (*.mp4), oldest first. */
    static List<File> segments(File dir) {
        File[] found = dir.listFiles();
        List<File> out = new ArrayList<File>();
        if (found == null) return out;
        for (File file : found) {
            if (file.isFile() && file.getName().toLowerCase(java.util.Locale.ROOT).endsWith(".mp4")) out.add(file);
        }
        java.util.Collections.sort(out, new Comparator<File>() {
            @Override public int compare(File a, File b) {
                long diff = a.lastModified() - b.lastModified();
                if (diff != 0) return diff < 0 ? -1 : 1;
                return a.getName().compareTo(b.getName());
            }
        });
        return out;
    }

    static long usedBytes(File dir) {
        long total = 0;
        for (File file : segments(dir)) total += file.length();
        return total;
    }

    /**
     * Deletes the oldest segments until the folder holds at most maxBytes. The segment that is being
     * written (keep) is never deleted. Returns the names that were removed, oldest first.
     */
    static List<String> prune(File dir, long maxBytes, File keep) {
        List<String> removed = new ArrayList<String>();
        List<File> files = segments(dir);
        long used = 0;
        for (File file : files) used += file.length();
        for (File file : files) {
            if (used <= maxBytes) break;
            if (keep != null && file.equals(keep)) continue;
            long size = file.length();
            if (file.delete()) {
                used -= size;
                removed.add(file.getName());
            }
        }
        return removed;
    }

    /** "<files> <usedMb>", the tail of the bridge's cctv status reply. */
    static String summary(File dir) {
        return segments(dir).size() + " " + (usedBytes(dir) / MB);
    }
}
