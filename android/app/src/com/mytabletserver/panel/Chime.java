package com.mytabletserver.panel;

/** The wake-up chime as raw s16le 44.1 kHz stereo: 880/1046/1318/1760 Hz, 0.15 s each, 5 rounds. */
final class Chime {
    static final int SAMPLE_RATE = 44100;
    static final int[] FREQUENCIES = {880, 1046, 1318, 1760};
    static final int ROUNDS = 5;
    static final double NOTE_SECONDS = 0.15;
    private static final int AMPLITUDE = 28000;
    private static final int BYTES_PER_FRAME = 4;

    private Chime() {
    }

    static int noteFrames() {
        return (int) (SAMPLE_RATE * NOTE_SECONDS);
    }

    static byte[] pcm() {
        int frames = noteFrames();
        byte[] out = new byte[frames * BYTES_PER_FRAME * FREQUENCIES.length * ROUNDS];
        int pos = 0;
        for (int round = 0; round < ROUNDS; round++) {
            for (int freq : FREQUENCIES) {
                for (int i = 0; i < frames; i++) {
                    int value = (int) (Math.sin(2 * Math.PI * freq * ((double) i / SAMPLE_RATE)) * AMPLITUDE);
                    byte low = (byte) value;
                    byte high = (byte) (value >> 8);
                    for (int channel = 0; channel < 2; channel++) {
                        out[pos++] = low;
                        out[pos++] = high;
                    }
                }
            }
        }
        return out;
    }
}
