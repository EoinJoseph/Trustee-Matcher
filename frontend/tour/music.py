"""
Background music for the tour video (27 Nov 2026), generated in code so
there's nothing to license.

Modelled on the bed Eoin liked in another tour: a light, upbeat explainer
loop at 100 BPM on the I-V-vi-IV progression in C (C, G, Am, F, one bar
each), with a plucked arpeggio, a soft pad, a round sub bass, a gentle
kick on every beat, a finger-snap on 2 and 4 and a quiet shaker. Drums
come in after the first two bars and drop out for the last two.

    python tour/music.py 30          # writes build/music_preview.wav (30 s)
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

SR = 48000
BPM = 100
BEAT = 60 / BPM
BAR = 4 * BEAT

# (root, third, fifth) as MIDI notes, one chord per bar: C, G, Am, F.
CHORDS = [(48, 52, 55), (43, 47, 50), (45, 48, 52), (41, 45, 48)]


def hz(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def _add(out: np.ndarray, start: float, sound: np.ndarray) -> None:
    i = int(start * SR)
    if i >= len(out):
        return
    j = min(len(out), i + len(sound))
    out[i:j] += sound[: j - i]


def pluck(f: float, dur: float = 0.9) -> np.ndarray:
    """Soft mallet-like pluck: decaying harmonics, the top ones fading fastest."""
    t = np.arange(int(dur * SR)) / SR
    s = np.zeros_like(t)
    for k in range(1, 9):
        s += (1 / k ** 1.05) * np.sin(2 * np.pi * f * k * t) * np.exp(-t * (3.0 + 1.6 * k))
    attack = np.clip(t / 0.004, 0, 1)
    return (s * attack).astype(np.float32)


def pad(freqs, dur: float) -> np.ndarray:
    t = np.arange(int(dur * SR)) / SR
    s = np.zeros_like(t)
    for f in freqs:
        for cents in (-6, 0, 6):
            s += np.sin(2 * np.pi * f * 2 ** (cents / 1200) * t)
    env = np.clip(t / 0.35, 0, 1) * np.clip((dur - t) / 0.35, 0, 1)
    return (s * env / (3 * len(freqs))).astype(np.float32)


def bass(f: float, dur: float) -> np.ndarray:
    t = np.arange(int(dur * SR)) / SR
    s = np.sin(2 * np.pi * f * t) + 0.25 * np.sin(4 * np.pi * f * t)
    env = np.clip(t / 0.01, 0, 1) * np.exp(-t * 2.2) * np.clip((dur - t) / 0.04, 0, 1)
    return (s * env).astype(np.float32)


def kick() -> np.ndarray:
    t = np.arange(int(0.32 * SR)) / SR
    f = 45 + 75 * np.exp(-t * 28)
    phase = 2 * np.pi * np.cumsum(f) / SR
    return (np.sin(phase) * np.exp(-t * 11)).astype(np.float32)


_rng = np.random.default_rng(7)


def _noise(dur: float) -> np.ndarray:
    return _rng.standard_normal(int(dur * SR)).astype(np.float32)


def _highpass(x: np.ndarray, cutoff: float) -> np.ndarray:
    a = np.exp(-2 * np.pi * cutoff / SR)
    y = np.empty_like(x)
    prev_x = prev_y = 0.0
    for i, v in enumerate(x):  # short sounds only, so a plain loop is fine
        prev_y = a * (prev_y + v - prev_x)
        prev_x = v
        y[i] = prev_y
    return y


SNAP = None
SHAKER = None


def snap() -> np.ndarray:
    global SNAP
    if SNAP is None:
        t = np.arange(int(0.12 * SR)) / SR
        SNAP = _highpass(_noise(0.12), 1800) * np.exp(-t * 38)
    return SNAP


def shaker() -> np.ndarray:
    global SHAKER
    if SHAKER is None:
        t = np.arange(int(0.05 * SR)) / SR
        SHAKER = _highpass(_noise(0.05), 6500) * np.clip(t / 0.006, 0, 1) * np.exp(-t * 70)
    return SHAKER


# Arpeggio over a bar in eighths: chord tones climbing and settling.
ARP = [0, 2, 1 + 12, 0 + 12, 2 + 12, 1 + 12, 0 + 24, 2 + 12]


def make_music(seconds: float, sr: int = SR) -> np.ndarray:
    assert sr == SR, "music is generated at 48 kHz"
    n_bars = int(np.ceil(seconds / BAR)) + 1
    out_len = int(seconds * SR)
    mel, harm, low, drums = (np.zeros(out_len + SR, np.float32) for _ in range(4))
    for b in range(n_bars):
        start = b * BAR
        root, third, fifth = CHORDS[b % 4]
        tones = [root, third, fifth]
        _add(harm, start, pad([hz(x + 12) for x in tones], BAR + 0.3))
        for i, step in enumerate(ARP):
            idx, octave = step % 12, (step // 12) * 12
            note = tones[idx if idx < 3 else 0] + 24 + octave
            vel = 0.9 if i % 2 == 0 else 0.65
            _add(mel, start + i * BEAT / 2, vel * pluck(hz(note)))
        # Bass on beats 1, 2.5 and 3 (a little push), drums after bar 2.
        for off, length in ((0, 1.4 * BEAT), (1.5 * BEAT, 0.5 * BEAT), (2 * BEAT, 1.8 * BEAT)):
            _add(low, start + off, bass(hz(root - 12), length))
        drums_on = 2 <= b < n_bars - 3
        if drums_on:
            for beat in range(4):
                _add(drums, start + beat * BEAT, 1.0 * kick())
                if beat in (1, 3):
                    _add(drums, start + beat * BEAT, 0.9 * snap())
            for s in range(16):
                _add(drums, start + s * BEAT / 4, (0.45 if s % 2 else 0.28) * shaker())
    mix = 0.36 * mel + 0.16 * harm + 0.36 * low + 0.95 * drums
    mix = mix[:out_len]
    t = np.arange(out_len) / SR
    mix *= np.clip(t / 1.0, 0, 1) * np.clip((seconds - t) / 3.0, 0, 1)
    return (mix / (np.abs(mix).max() + 1e-9) * 0.5).astype(np.float32)


if __name__ == "__main__":
    import soundfile as sf

    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 30
    out = Path(__file__).resolve().parent / "build" / "music_preview.wav"
    sf.write(out, make_music(secs), SR)
    print("wrote", out)
