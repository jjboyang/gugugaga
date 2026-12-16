"""Local phrase estimates for shared music. No source waveform leaves the reader."""
from __future__ import annotations

from io import BytesIO
from math import log2
from statistics import median
import wave

import numpy as np


def _pitches(pcm, rate):
    """Normalized autocorrelation, with an independent harmonic energy check."""
    width, hop = round(rate * .064), round(rate * .04)
    frames = np.lib.stride_tricks.sliding_window_view(pcm, width)[::hop].astype(float)
    frames -= frames.mean(axis=1, keepdims=True)
    rms = np.sqrt(np.mean(frames ** 2, axis=1))
    threshold = max(50, np.percentile(rms, 90) * .09)
    size = 1 << (2 * width - 1).bit_length()
    lag = np.arange(int(rate / 920), int(rate / 100) + 1)
    taper = np.hanning(width)
    bins = np.fft.rfftfreq(size, 1/rate)
    for offset in range(0, len(frames), 64):
        batch = frames[offset:offset + 64]
        spectrum = np.fft.rfft(batch, size)
        corr = np.fft.irfft(abs(spectrum) ** 2, size)[:, lag]
        power = np.cumsum(batch ** 2, axis=1)
        overlap = power[:, -1:] - power[:, lag - 1] + power[:, width - lag - 1]
        scores = 2 * corr / np.maximum(overlap, 1)
        energies = abs(np.fft.rfft(batch * taper, size)) ** 2
        for index, (score, energy) in enumerate(zip(scores, energies), offset):
            if rms[index] < threshold:
                continue
            peaks = np.flatnonzero((score[1:-1] >= score[:-2]) & (score[1:-1] > score[2:])) + 1
            if not len(peaks):
                continue
            strong = peaks[score[peaks] >= max(.68, score[peaks].max() * .91)]
            if not len(strong):
                continue
            k = strong[0]
            left, mid, right = score[k-1:k+2]
            period = lag[k] + .5 * (right - left) / max(1e-9, 2 * mid - left - right)
            hz = rate / period
            harmonic = np.rint(bins / hz)
            aligned = (harmonic >= 1) & (abs(bins - harmonic * hz) < 30)
            total = energy.sum()
            if energy[aligned].sum() < .69 * total or energy[aligned & (harmonic == 1)].sum() < .08 * total:
                continue
            yield index * 40, 69 + 12 * log2(hz / 440), float(rms[index])


def _notes(frames):
    """Join adjacent stable frames, preserving pauses and the original timing."""
    group = []
    notes = []
    for point in frames:
        if group and (point[0] - group[-1][0] > 80 or abs(point[1] - median(p[1] for p in group[-5:])) > .8):
            if len(group) >= 3:
                notes.append(_note(group))
            group = []
        group.append(point)
    if len(group) >= 3:
        notes.append(_note(group))
    return notes


def _note(group):
    return (group[0][0], group[-1][0] + 40, round(median(p[1] for p in group), 1),
            round(median(p[2] for p in group)))


def _phrase(notes, target):
    best, best_score = None, -1
    for i, (start, _, _, _) in enumerate(notes):
        for j in range(i + 3, min(len(notes), i + 16)):
            part = notes[i:j+1]
            length = part[-1][1] - start
            gaps = [b[0] - a[1] for a, b in zip(part, part[1:])]
            if length > 6000 or max(gaps) > 440:
                break
            if length < 1400 or sum(gaps) > length * .27:
                continue
            if target is not None and not start - 160 <= target <= part[-1][1] + 160:
                continue
            pitches = [note[2] for note in part]
            if not 2.5 <= max(pitches) - min(pitches) <= 17:
                continue
            if max(abs(a-b) for a, b in zip(pitches, pitches[1:])) > 10:
                continue
            score = length - 2 * sum(gaps) + len(part) * 45
            if score > best_score:
                best, best_score = part, score
    return best


def _feeling(notes):
    """Keep observations separate from an optional, subjective interpretation."""
    pitch = [n[2] for n in notes]
    levels = [n[3] for n in notes]
    count = max(1, len(notes) // 3)
    change = median(levels[-count:]) / median(levels[:count])
    spacing = median(b[0]-a[0] for a, b in zip(notes, notes[1:]))
    held = notes[-1][1] - notes[-1][0] >= max(540, spacing * 1.4)
    shape = []
    if max(pitch) >= max(pitch[0], pitch[-1]) + 2:
        shape.append("调子先扬起来又落下去")
        if change < .8 or held:
            mood = "刚才还满心期待，落下来那一下又有点舍不得"
        elif spacing < 340 and change > 1.4:
            mood = "有点雀跃，像蹦了两步又稳稳落地了"
        else:
            mood = "心跟着提了一下，又松了口气"
    elif min(pitch) <= min(pitch[0], pitch[-1]) - 2:
        shape.append("调子往下绕了一圈又抬起来")
        mood = "像是犹豫了一下，又鼓起劲儿了"
    elif pitch[-1] - pitch[0] >= 2:
        shape.append("尾音比开头高了些")
        mood = "有点雀跃，像是等不及要出门了" if change > 1.25 or spacing < 340 else "心里有一点期待"
    elif pitch[0] - pitch[-1] >= 2:
        shape.append("调子到最后低了下来")
        mood = "像轻轻叹了口气，有点舍不得" if change < .8 or held else "有种慢慢安定下来的感觉"
    else:
        shape.append("几个音来回起伏")
        mood = "有点俏皮" if spacing < 340 else "像在慢慢琢磨一件事"
    if change > 1.4:
        shape.append("后面声音更响了")
    elif change < .72:
        shape.append("后面声音也轻了")
    if held:
        shape.append("最后一个音拖得长长的")
    elif spacing < 340:
        shape.append("几个音挨得很紧")
    elif any(b[0]-a[1] >= 240 for a, b in zip(notes, notes[1:])):
        shape.append("中间还停了一小下")
    return "，".join(shape), mood


def analyze(sample, target_ms=None):
    """Choose one short, coherent line. A chord, noise or steady tone can yield nothing."""
    with wave.open(BytesIO(sample.wav), "rb") as source:
        rate = source.getframerate()
        if (source.getnchannels() != 1 or source.getsampwidth() != 2 or rate != 16000
                or not rate * 1.4 <= source.getnframes() <= rate * 36):
            return None
        pcm = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2")
    if len(pcm) < rate * 1.4:
        return None
    target = target_ms - sample.start_ms if target_ms is not None else None
    notes = _phrase(_notes(_pitches(pcm, rate)), target)
    if not notes:
        return None
    start, end = notes[0][0], notes[-1][1]
    observation, impression = _feeling(notes)
    return {
        "start_ms": sample.start_ms + start, "end_ms": sample.start_ms + end,
        "observation": observation, "impression": impression,
        "notes": [[a-start, b-start, p, round(level / max(n[3] for n in notes), 2)] for a, b, p, level in notes],
    }


def _nasal_cycles(pcm, begin, end, period):
    """Align real vocal cycles so the vowel can close into a soft nasal hum."""
    waveforms = []
    center = begin * 32 + np.argmax(pcm[begin*32:begin*32+period])
    while center < end * 32:
        expected = center + period
        following = expected - 12 + np.argmax(pcm[expected-12:expected+13])
        pos = np.linspace(center, following, 129)
        cycle = np.interp(pos, np.arange(center, following+1), pcm[center:following+1])
        cycle -= np.linspace(cycle[0], cycle[-1], len(cycle))
        cycle -= cycle.mean()
        waveforms.append(cycle / max(1, np.std(cycle)))
        center = following
    return np.array(waveforms)


def hum(phrase, voice):
    """Resynthesize a wordless phrase using the local pack's nasal colour."""
    with wave.open(BytesIO(voice), "rb") as source:
        if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, 32000):
            return b""
        pcm = np.frombuffer(source.readframes(32000), dtype="<i2").astype(float)
    if len(pcm) < 30000 or np.std(pcm) < 40:
        return b""
    # Checksum-pinned arrival.wav has three clear /ang/ endings before the one-second mark.
    syllables = [_nasal_cycles(pcm, *bounds) for bounds in ((198, 347, 99), (490, 645, 97), (808, 918, 92))]
    notes = phrase["notes"]
    length = notes[-1][1]
    if not 1200 <= length <= 6000:
        return b""
    # Keep intervals and timing, but move the phrase into Jingjing's register.
    shift = round(12 * log2(330 / 440) + 69 - median(n[2] for n in notes))
    output = np.zeros(length * 32)
    phase = 0
    rng = np.random.default_rng(71)
    breath = rng.normal(size=length * 32)
    # Soft, band-limited breath and small pitch drift rather than repeated grains.
    breath = np.convolve(breath, np.hanning(11) / 5, "same") - np.convolve(breath, np.hanning(45) / 22, "same")
    for index, (start, end, pitch, level) in enumerate(notes):
        size = (end-start) * 32
        t = np.arange(size) / 32000
        freq = 440 * 2 ** ((pitch + shift - 69) / 12)
        if not 155 <= freq <= 690:
            return b""
        joined = index and start - notes[index-1][1] < 90
        slide = (notes[index-1][2] - pitch) * .82 if joined else -.7
        bend = slide * np.exp(-t / .041) + .22 * np.sin(32 * t) * np.clip((t-.12) * 4, 0, 1)
        jitter = rng.normal(0, .07, 2 + size // 1200)
        bend += np.interp(t, np.arange(len(jitter)) * .0375, jitter)
        bend -= .65 * np.exp(-t[::-1] / .061)
        cycles = phase + np.cumsum(freq * 2 ** (bend / 12) / 32000)
        phase = cycles[-1] % 1
        source = syllables[index % len(syllables)]
        # Keep the onset brief, stretch the tail and keep the original cycle-to-cycle variation.
        onset = .16 if index == 0 or not joined else .42
        progress = onset + (1-onset) * (1 - (1 - t/t[-1]) ** 2)
        pos = progress * (len(source)-1.001)
        cur = pos.astype(int)
        sample = (cycles % 1) * 128
        col = sample.astype(int)
        f = sample-col
        first = source[cur, col] * (1-f) + source[cur, col+1] * f
        second = source[cur+1, col] * (1-f) + source[cur+1, col+1] * f
        sound = first + (second-first)*(pos-cur)
        # Smooth the open vowel into a closed-mouth sound.
        sound = np.convolve(sound, np.hanning(21) / 10, "same")
        sound += breath[start*32:end*32] * (.11 + .35*np.exp(-t/.044))
        attack = np.minimum(t / (.032 if joined else .068), 1)
        release = np.minimum(t[::-1] / (.05 if index < len(notes)-1 else .19), 1)
        sound *= attack * release * (.84 + .16 * np.cos(7 * t))
        output[start*32:end*32] = sound * (.26 + .74 * level)
    if abs(output).max() < .1:
        return b""
    data = BytesIO()
    with wave.open(data, "wb") as wav:
        wav.setparams((1, 2, 32000, 0, "NONE", ""))
        wav.writeframes((output * (21000 / abs(output).max())).astype("<i2").tobytes())
    return data.getvalue()
