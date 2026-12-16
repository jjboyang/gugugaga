"""Summarize a short decoded audio sample for a text-only chat model."""
from array import array
from io import BytesIO
from math import isfinite, sqrt
from statistics import mean
import sys
import wave


def describe_audio(sample):
    """Report coarse dynamics and a pulse only when two halves agree."""
    with wave.open(BytesIO(sample.wav), "rb") as stream:
        if stream.getsampwidth() != 2 or stream.getnchannels() != 1:
            return ""
        rate = stream.getframerate()
        if rate <= 0 or stream.getnframes() > rate * 36:
            return ""
        pcm = array("h", stream.readframes(stream.getnframes()))
    if sys.byteorder == "big":
        pcm.byteswap()
    window = max(1, rate // 50)
    energy = [sqrt(sum(value * value for value in pcm[start:start + window]) / window)
              for start in range(0, len(pcm) - window + 1, window)]
    if not energy or max(energy) < 24:
        return "片段接近静音，听感信息有限。"
    chunks = [mean(energy[i:i + 50]) for i in range(0, len(energy) - 49, 50)]
    parts = ["片段的音量起伏比较明显。" if chunks and min(chunks) * 2 < max(chunks)
             else "片段整体音量比较平稳。"]
    if len(energy) >= 400:
        onsets = [max(0, current - previous) for previous, current in zip(energy, energy[1:])]
        half = len(onsets) // 2
        first, second = pulse(onsets[:half]), pulse(onsets[half:])
        if first and second and abs(first - second) <= 5:
            parts.append(f"检测到约每分钟 {round((first + second) / 2 / 5) * 5} 拍的重复节奏。")
    return "".join(parts)


def pulse(onsets):
    average = mean(onsets)
    centered = [value - average for value in onsets]
    power = sum(value * value for value in centered)
    if not isfinite(power) or not power:
        return None
    scores = {lag: sum(a * b for a, b in zip(centered, centered[lag:])) / power for lag in range(17, 61)}
    peaks = [lag for lag in range(18, 60) if scores[lag] > scores[lag - 1] and scores[lag] >= scores[lag + 1]]
    best = max(peaks, key=scores.get, default=18)
    return 3000 / best if scores[best] >= 0.45 else None
