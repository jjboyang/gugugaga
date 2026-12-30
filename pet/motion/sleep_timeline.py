"""Select complete sleep cels for both autonomous sleep and menu playback."""
from pet.motion.repertoire import FPS, TAKES

TURN_SIDE_CHANGE = 12  # First drawing on the new side, before the settling motion.
INTRO = 6
PERIOD = 96
SCENES = ((4, 'plush'), (23, 'dream'), (48, 'turn'), (67, 'dream'), (84, 'turn'))
GESTURES = frozenset(name for _, name in SCENES)
SIT_DOWN, SETTLE, GET_UP = 3.5, 1.5, 4.5
PREVIEW_EXTRA = SIT_DOWN + SETTLE + GET_UP


def _breathing(t, gap, flipped):
    # Both ends of the original breathing clip are quiet. The Zs appear in
    # the middle. Fit whole breaths between gestures so no Z is cut in half.
    if gap < 6:
        index = 4 + int(30 * (1 - abs(2*t/gap - 1)))
    else:
        breaths = round(gap / 10)
        phase = (t * breaths / gap) % 1
        index = 4 + int(232 * phase)
    return 'sleep', index, flipped


def sleep_source(age):
    if age < INTRO:
        return 'start', int(age * 240 / INTRO), False
    tick = int((age - INTRO) * FPS + 1e-7) % (PERIOD * FPS)
    flipped = False
    last = 0
    for at, name in SCENES:
        start = at * FPS
        if tick < start:
            return _breathing((tick - last) / FPS, (start - last) / FPS, flipped)
        take = TAKES[name]
        last = start + take.ends[-1]
        if tick < last:
            # A turn is already drawn from left to right. Reflect the entire
            # take from the starting side. Only change sides once it ends.
            clip, index, _ = take.sample((tick - start) / FPS, False)
            return clip, index, flipped
        if name == 'turn':
            flipped = not flipped
    return _breathing((tick - last) / FPS, PERIOD - last / FPS, flipped)


def wake_source(t, duration, flipped):
    index = int(t * 240 / duration)
    # Stay on the sleeping side up to the eyes-closed, front-facing stretch.
    return 'wake', index, flipped and index < 157


def preview_source(name, age):
    # Shorter sit-down for the menu. The engine stays awake and interruptible.
    if age < SIT_DOWN:
        return 'start', int(180 * age / SIT_DOWN), False
    age -= SIT_DOWN
    take = TAKES[name]
    if age < take.duration:
        return take.sample(age, False)
    age -= take.duration
    flipped = name == 'turn'
    if age < SETTLE:
        return _breathing(age, SETTLE, flipped)
    return wake_source(age - SETTLE, GET_UP, flipped)
