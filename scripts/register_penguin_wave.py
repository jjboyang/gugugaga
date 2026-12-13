"""Measure whole-cel registration offsets. Run python -m scripts.register_penguin_wave
after changing wave.png. Only the authoring step needs numpy and opencv-python-headless.
"""
import cv2
import numpy as np
from pet.motion.penguin import ROOT, WAVE_ORIGINS, WAVE_GRID


def measure(reference, frame):
    # Track a regular lattice, not separate body parts. Limit the correction
    # to drawing drift. The moving wing and closing eyelids are deliberate.
    points = np.array([(x, y) for y in WAVE_GRID for x in WAVE_GRID], np.float32)
    found, status, error = cv2.calcOpticalFlowPyrLK(
        reference, frame, points, None, winSize=(23, 23), maxLevel=1,
        criteria=(cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 25, .01))
    delta = found - points
    x, y = points.T
    valid = (status[:, 0] == 1) & (error[:, 0] < 18) & (np.linalg.norm(delta, axis=1) < 4)
    moving = ((x >= 210) | ((x >= 181) & (y > 130))) & (y > 88) & (y < 251)
    valid &= ~moving
    n = len(WAVE_GRID)
    offsets = np.where(valid[:, None], delta, 0).reshape(n, n, 2)
    # Interpolate low-texture gaps with neighboring measurements.
    def smooth(a):
        return cv2.GaussianBlur(a, (5, 5), .60)
    weights = smooth(valid.reshape(n, n).astype(np.float32))
    field = smooth(offsets) / np.maximum(weights[:, :, None], .15)
    field.reshape(-1, 2)[moving] = 0
    return np.rint(field * 16).astype('i1')


if __name__ == '__main__':
    atlas = cv2.imread(str(ROOT / 'wave.png'), cv2.IMREAD_UNCHANGED)
    alpha = atlas[:, :, 3].astype(np.float32) / 255
    gray = cv2.cvtColor(atlas, cv2.COLOR_BGRA2GRAY)
    gray = np.rint(gray*alpha + 240*(1-alpha)).astype('uint8')
    frames = [gray[y:y+313, x:x+313] for y in WAVE_ORIGINS for x in WAVE_ORIGINS]
    fields = [measure(frames[0], frame) for frame in frames]
    (ROOT / 'wave.offsets').write_bytes(np.stack(fields).tobytes())
