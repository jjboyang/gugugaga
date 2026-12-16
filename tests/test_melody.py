"""Use generated notes to check grounded musical observations and humming."""
from io import BytesIO
from types import SimpleNamespace
import unittest
import wave

import numpy as np

from pet.family.melody import analyze, hum


def wave_data(x, rate=16000):
    buf = BytesIO()
    with wave.open(buf, 'wb') as stream:
        stream.setparams((1, 2, rate, 0, 'NONE', ''))
        stream.writeframes((x * 12000).astype('<i2').tobytes())
    return buf.getvalue()


def phrase_sample(pitches=(60, 62, 64, 67, 65, 64, 62, 60), levels=(.6, .8, .8, .9, .75, .55, .5, .35),
                  durations=(360, 300, 280, 600, 400, 350, 370, 820), start=32000):
    samples = []
    for pitch, level, duration in zip(pitches, levels, durations):
        t = np.arange(duration * 16) / 16000
        phase = 440 * 2 ** ((pitch - 69) / 12) * t * 2 * np.pi
        samples.append(level * (np.sin(phase) + .4 * np.sin(2*phase) + .2 * np.sin(3*phase))
                       * np.minimum(1, t/.018) * np.minimum(1, t[::-1]/.025))
    x = np.concatenate(samples)
    return SimpleNamespace(wav=wave_data(x), start_ms=start, end_ms=start + len(x)//16)


def synthetic_voice():
    t = np.arange(32000) / 32000
    return wave_data(np.sin(2*np.pi*330*t) + .3*np.sin(2*np.pi*660*t), 32000)


class MelodyTests(unittest.TestCase):
    def test_arc_with_soft_held_ending_and_a_different_reading_for_a_loud_ending(self):
        phrase = analyze(phrase_sample(), 33000)
        self.assertEqual([round(n[2]) for n in phrase["notes"]], [60, 62, 64, 67, 65, 64, 62, 60])
        self.assertEqual(phrase["start_ms"], 32000)
        self.assertAlmostEqual(phrase["end_ms"], 35480, delta=80)
        self.assertIn("先扬起来", phrase["observation"])
        self.assertIn("轻了", phrase["observation"])
        self.assertIn("长长的", phrase["observation"])
        self.assertIn("舍不得", phrase["impression"])
        loud = analyze(phrase_sample(levels=(.4, .5, .6, .7, .7, .8, .9, .9), durations=[400]*8))
        self.assertNotEqual(loud["impression"], phrase["impression"])
        self.assertIn("更响", loud["observation"])
        self.assertIsNone(analyze(phrase_sample(), 43000))

    def test_same_notes_feel_different_when_played_briskly_and_louder(self):
        rising = analyze(phrase_sample(levels=(.4, .5, .6, .7, .7, .8, .9, .9), durations=[240]*8))
        self.assertIn("挨得很紧", rising["observation"])
        self.assertIn("雀跃", rising["impression"])

    def test_skip_silence_single_tone_noise_clicks_and_competing_pitches(self):
        t = np.arange(64000) / 16000
        for x in (0*t, np.sin(2*np.pi*330*t), np.random.default_rng(71).normal(0, .24, len(t)),
                  (t % .5 < .1).astype(float), np.sin(2*np.pi*330*t) + np.sin(2*np.pi*480*t)):
            self.assertIsNone(analyze(SimpleNamespace(wav=wave_data(x), start_ms=0)))

    def test_hum_preserves_relative_intervals_and_dynamics(self):
        phrase = analyze(phrase_sample())
        wav = hum(phrase, synthetic_voice())
        with wave.open(BytesIO(wav), 'rb') as stream:
            self.assertEqual(stream.getframerate(), 32000)
            pcm = np.frombuffer(stream.readframes(stream.getnframes()), dtype='<i2').astype(float)
        self.assertEqual(len(pcm), phrase["notes"][-1][1] * 32)
        pitches, levels = [], []
        for start, end, _, _ in phrase["notes"]:
            clip = pcm[(start+100)*32:(end-40)*32]
            levels.append(np.std(clip))
            pitches.append(np.argmax(abs(np.fft.rfft(clip * np.hanning(len(clip)), 16384))))
        relative = 12 * np.log2(np.array(pitches)/pitches[0])
        np.testing.assert_allclose(relative, [0, 2, 4, 7, 5, 4, 2, 0], atol=.45)
        self.assertLess(levels[-1], levels[3])
