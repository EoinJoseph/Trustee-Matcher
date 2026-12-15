"""
Voice-over for the tour video (27 Nov 2026).

    pip install kokoro-onnx soundfile
    # model files (open source, from GitHub), into tour/build/:
    #   https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/kokoro-v1.0.onnx
    #   https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/voices-v1.0.bin
    python tour/narrate.py            # then: node tour/render.js
    python tour/narrate.py --voice af_heart

Reads narration_script.json (what is said per scene, plus an optional
on-screen caption when it should differ, e.g. "25" for "twenty-five")
and voices each line in one pass with Kokoro (82M-parameter open TTS),
using a blend of two British voices for a livelier delivery. Then it works out when each line starts so nothing is cut off,
writes narration.js (scene lengths and caption times read by tour.html)
and build/narration.wav (the full track, placed at those times).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import soundfile as sf

HERE = Path(__file__).resolve().parent
BUILD = HERE / "build"

# Designed caption times and scene lengths in tour.html (seconds). A line
# never starts before its designed time, so the animations it describes
# have happened; tour.html holds the animation until the voice catches up.
DESIGN = {
    "s1": ([0.4], 6), "s2": ([0.4, 3.9], 7.5), "s3": ([0.4], 6.5), "s4": ([0.4, 5.8], 10),
    "s5": ([0.4, 4.8], 9), "s6": ([0.4], 7), "s7": ([0.4, 4.4], 8.5), "s8": ([0.4, 3.7], 8),
    "s9": ([0.4, 5.6], 10.5), "s10": ([0.4, 6.0], 12), "s11": ([0.4], 5.5),
}
LEAD_IN, BETWEEN_LINES, TAIL = 0.5, 0.45, 1.0

# Pronunciation fixes, applied to the phonemes. espeak says "candid-ATE";
# in British English it's "candi-dət".
PRONOUNCE = {
    "kˈandɪdˌeɪt": "kˈandɪdət",
}


def voice_style(kokoro, voice: str):
    """"bf_emma" or a blend like "bf_emma*0.7+bf_alice*0.3"."""
    if "+" not in voice and "*" not in voice:
        return voice
    style = None
    for part in voice.split("+"):
        name, _, weight = part.partition("*")
        s = kokoro.get_voice_style(name.strip()) * float(weight or 1)
        style = s if style is None else style + s
    return style


def speak(kokoro, text: str, voice: str, speed: float) -> tuple[np.ndarray, int]:
    # Each line is voiced in one pass so the intonation flows across its
    # sentences (sentence-by-sentence sounded flat and robotic).
    lang = "en-gb" if voice.startswith("b") else "en-us"
    phonemes = kokoro.tokenizer.phonemize(text, lang)
    for wrong, right in PRONOUNCE.items():
        phonemes = phonemes.replace(wrong, right)
    a, sr = kokoro.create(phonemes, voice=voice_style(kokoro, voice), speed=speed, lang=lang, is_phonemes=True)
    return a.astype(np.float32), sr


def main() -> None:
    ap = argparse.ArgumentParser()
    # Emma with 30% of Alice (both British): about a quarter more pitch
    # movement than Emma alone (measured with librosa pYIN), so it sounds
    # livelier while keeping Emma's voice.
    ap.add_argument("--voice", default="bf_emma*0.7+bf_alice*0.3")
    ap.add_argument("--speed", type=float, default=1.0)
    # Upbeat generated bed (music.py), modelled on one Eoin liked.
    ap.add_argument("--no-music", action="store_true", help="voice only")
    args = ap.parse_args()

    from kokoro_onnx import Kokoro

    kokoro = Kokoro(str(BUILD / "kokoro-v1.0.onnx"), str(BUILD / "voices-v1.0.bin"))
    script = json.loads((HERE / "narration_script.json").read_text(encoding="utf-8"))

    timing, placed, t0, sr = {}, [], 0.0, 24000
    for sid, (design_at, design_dur) in DESIGN.items():
        lines, end = [], 0.0
        for i, (say, caption) in enumerate(script[sid]):
            audio, sr = speak(kokoro, say, args.voice, args.speed)
            at = max(design_at[i] + 0.1, end + BETWEEN_LINES if i else LEAD_IN)
            end = at + len(audio) / sr
            lines.append({"at": round(at, 3), "design": design_at[i], "caption": caption or say})
            placed.append((t0 + at, audio))
        dur = round(max(design_dur, end + TAIL), 3)
        timing[sid] = {"dur": dur, "lines": lines}
        t0 += dur
        print(f"{sid}: {dur:5.2f}s")

    track = np.zeros(int((t0 + 0.5) * sr), np.float32)
    for start, audio in placed:
        i = int(start * sr)
        track[i:i + len(audio)] += audio
    BUILD.mkdir(exist_ok=True)
    sf.write(BUILD / "narration.wav", track, sr)
    if not args.no_music:
        from music import SR as MUSIC_SR
        from music import make_music

        sf.write(BUILD / "music.wav", make_music(len(track) / sr, MUSIC_SR), MUSIC_SR)
    elif (BUILD / "music.wav").exists():
        (BUILD / "music.wav").unlink()
    (HERE / "narration.js").write_text(
        "// Written by narrate.py: scene lengths and caption times that match the voice-over.\n"
        f"window.NARRATION = {json.dumps(timing, indent=1)};\n",
        encoding="utf-8",
    )
    print(f"total {t0:.1f}s, voice {args.voice}")


if __name__ == "__main__":
    main()
