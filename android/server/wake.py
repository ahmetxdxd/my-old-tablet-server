"""
Wake-word detection for the tablet panel: "Hey Jarvis", taught with the owner's own voice.

Nothing leaves the device here. Speech is cut out of the microphone stream with an energy
gate, reduced to MFCC features and compared with the recorded samples using dynamic time
warping (DTW). That needs only numpy, is light enough for a 1.2 GHz ARMv7 tablet (no work at
all during silence), and works in any language. It is speaker dependent by design.
"""

import numpy as np

RATE = 16000
FRAME = 400       # 25 ms
HOP = 160         # 10 ms
FFT = 512
MELS = 26
COEFFS = 13
BLOCK = 320       # 20 ms, the unit the energy gate works in

MIN_SPEECH = 0.3  # seconds; a wake phrase is never shorter than this ...
MAX_SPEECH = 2.0  # ... or longer than this
TAIL_SILENCE = 0.3
MIN_SAMPLES = 3


def _mel_filters():
    def to_mel(hz):
        return 2595.0 * np.log10(1.0 + hz / 700.0)

    def to_hz(mel):
        return 700.0 * (10.0 ** (mel / 2595.0) - 1.0)

    points = to_hz(np.linspace(to_mel(100.0), to_mel(RATE / 2.0), MELS + 2))
    bins = np.floor((FFT + 1) * points / RATE).astype(int)
    filters = np.zeros((MELS, FFT // 2 + 1))
    for i in range(MELS):
        left, center, right = bins[i], bins[i + 1], bins[i + 2]
        if center > left:
            filters[i, left:center] = (np.arange(left, center) - left) / (center - left)
        if right > center:
            filters[i, center:right] = (right - np.arange(center, right)) / (right - center)
    return filters


_FILTERS = _mel_filters()
_WINDOW = np.hamming(FRAME)
_DCT = np.cos(np.pi / MELS * (np.arange(MELS) + 0.5)[None, :] * np.arange(COEFFS)[:, None])


def features(pcm):
    """MFCC matrix (frames x coefficients) of 16-bit mono PCM, with loudness normalized away."""
    signal = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    if signal.size < FRAME:
        return np.zeros((0, COEFFS - 1))
    signal = np.append(signal[0], signal[1:] - 0.97 * signal[:-1])
    count = 1 + (signal.size - FRAME) // HOP
    index = np.arange(FRAME)[None, :] + HOP * np.arange(count)[:, None]
    power = np.abs(np.fft.rfft(signal[index] * _WINDOW, FFT)) ** 2 / FFT
    energy = np.log(np.maximum(power @ _FILTERS.T, 1e-10))
    mfcc = (energy @ _DCT.T)[:, 1:]  # coefficient 0 is overall loudness
    return mfcc - mfcc.mean(axis=0)


def dtw_distance(a, b):
    """Length-normalized DTW distance, within a band that rejects implausible time warps."""
    n, m = len(a), len(b)
    if n == 0 or m == 0:
        return float("inf")
    band = max(abs(n - m), max(n, m) // 4) + 1
    previous = np.full(m + 1, np.inf)
    previous[0] = 0.0
    for i in range(1, n + 1):
        current = np.full(m + 1, np.inf)
        low, high = max(1, i - band), min(m, i + band)
        costs = np.sqrt(((b[low - 1:high] - a[i - 1]) ** 2).sum(axis=1))
        for j in range(low, high + 1):
            current[j] = costs[j - low] + min(previous[j], previous[j - 1], current[j - 1])
        previous = current
    return float(previous[m]) / (n + m)


class Segmenter:
    """Cuts utterances out of a PCM stream using an energy gate that tracks the room's noise floor."""

    def __init__(self, max_seconds=MAX_SPEECH, tail_silence=TAIL_SILENCE):
        self.max_blocks = int(max_seconds * RATE / BLOCK)
        self.tail_blocks = int(tail_silence * RATE / BLOCK)
        self.noise = 200.0
        self.pending = b""
        self.speech = []
        self.quiet = 0
        self.overflowed = False

    def reset(self):
        self.pending = b""
        self.speech = []
        self.quiet = 0
        self.overflowed = False

    def feed(self, data):
        """Returns the utterances that ended inside this chunk of audio."""
        self.pending += data
        done = []
        size = BLOCK * 2
        while len(self.pending) >= size:
            block, self.pending = self.pending[:size], self.pending[size:]
            result = self._block(block)
            if result is not None:
                done.append(result)
        return done

    def _block(self, block):
        level = float(np.abs(np.frombuffer(block, dtype=np.int16).astype(np.float32)).mean())
        loud = level > max(self.noise * 2.5, 120.0)
        if not loud and not self.speech:
            self.noise = 0.98 * self.noise + 0.02 * max(level, 1.0)
        if self.speech or loud:
            self.speech.append(block)
            self.quiet = 0 if loud else self.quiet + 1
        if not self.speech:
            return None
        if self.quiet >= self.tail_blocks:
            voiced = self.speech[:len(self.speech) - self.quiet]
            self.speech, self.quiet = [], 0
            if self.overflowed:  # the end of something too long: not a phrase
                self.overflowed = False
                return None
            return b"".join(voiced)
        if len(self.speech) >= self.max_blocks:
            self.speech, self.quiet = [], 0
            self.overflowed = True
        return None


class WakeModel:
    """Recorded samples of the phrase, with an acceptance threshold derived from how alike they are."""

    def __init__(self, samples=None):
        self.templates = []
        self.threshold = None
        if samples:
            self.fit(samples)

    def fit(self, samples):
        if len(samples) < MIN_SAMPLES:
            raise ValueError(f"at least {MIN_SAMPLES} samples are needed")
        self.templates = [features(s) for s in samples]
        distances = [dtw_distance(a, b) for i, a in enumerate(self.templates) for b in self.templates[i + 1:]]
        # In measurements the same phrase scored within about 0.9 of this spread and other phrases
        # at 3.5 or more, so 1.5 leaves room for a normal voice without letting those through.
        self.threshold = max(distances) * 1.5

    def score(self, pcm):
        seconds = len(pcm) / 2 / RATE
        if not self.templates or not MIN_SPEECH <= seconds <= MAX_SPEECH:
            return float("inf")
        candidate = features(pcm)
        ordered = sorted(dtw_distance(candidate, t) for t in self.templates)
        return sum(ordered[:2]) / len(ordered[:2])  # one lucky match is not enough

    def matches(self, pcm):
        return self.threshold is not None and self.score(pcm) <= self.threshold
