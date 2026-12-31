#!/usr/bin/env python3
"""Flag relative jumps in the standing cheek reactions. Never edits the art."""
from __future__ import annotations

from pathlib import Path
import sys
from zipfile import ZipFile

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from pet.motion.repertoire import TAKES, cheek_route

ROOT = Path(__file__).resolve().parents[2] / 'pet/characters/dafeiyu/clips'
# Only for the standing 360 px Dafeiyu model. The centres stay between
# her fists. A candidate jump calls for visual review, not auto-alignment.
VIEW = (150, 210, 195, 293)
BOW = (161, 219, 183, 239)
WHALE = (157, 266, 188, 283)
REVIEW_PX = 2


def drawings(name, count):
    with ZipFile(ROOT / (name + '.zip')) as archive:
        for i in range(count):
            with archive.open(str(i)) as entry, Image.open(entry) as image:
                if image.size != (360, 360):
                    raise ValueError(f'{name} {i} 尺寸变化，需重新标定检查区域')
                yield np.asarray(image.crop(VIEW).convert('RGB'), dtype=np.int16)


def vertical_shift(previous, current, region):
    """Find the best *integer* local match without moving any pixels."""
    x, y, right, bottom = (v - start for v, start in zip(region, VIEW[:2] * 2))
    sample = previous[y:bottom, x:right]

    # A small distance penalty resolves ties on the nearly flat areas.
    def score(dx, dy):
        block = current[y + dy:bottom + dy, x + dx:right + dx]
        return np.abs(block - sample).mean() + .1 * (abs(dx) + abs(dy))

    _, shift = min((score(dx, dy), dy) for dy in range(-7, 8) for dx in range(-3, 4))
    return shift


def waist(frame):
    # First bright line under the dark band, sampled clear of the sleeves.
    x0, y0 = VIEW[:2]
    profile = frame[231 - y0:259 - y0, 165 - x0:180 - x0].mean(axis=(1, 2))
    dark = np.flatnonzero(profile < 165)
    if not dark.size or dark[-1] >= len(profile) - 2:
        raise ValueError('腰带中心被遮挡或画面构图改变，需人工复核')
    return int(dark[-1]) + 232


def measure(a, b):
    bow = vertical_shift(a, b, BOW)
    whale = vertical_shift(a, b, WHALE)
    belt = waist(b) - waist(a)
    return bow, belt, whale


def check(label, pairs, *, continuous=False):
    hits = 0
    last = reversals = 0
    print(label)
    for where, a, b in pairs:
        bow, belt, whale = measure(a, b)
        relative = bow - whale
        if continuous and relative * last < 0:
            reversals += 1
        last = relative
        if max(abs(relative), abs(belt - whale)) >= REVIEW_PX:
            print(f'  {where}  领结 {bow:+d}   腰带 {belt:+d}   鲸鱼 {whale:+d}')
            hits += 1
    extra = f'，领结相对围裙连续反向 {reversals} 次' if continuous else ''
    print(f'  相对位移达到 {REVIEW_PX} 像素 {hits} 处{extra}')
    return hits


def main():
    print('单位为源图像素，向下为正。帧号从 0 开始。')
    clips = {}
    flagged = 0
    for action, label in [('idle', '待机对照'), ('dodge', '躲手'), ('counter', '轻戳')]:
        for left in ([False] if action == 'idle' else [True, False]):
            if action == 'idle':
                name, count, side = 'idle', TAKES['dodge'].count, ''
            else:
                take = TAKES[action]
                name, count, side = take.sample(0, left)[0], take.count, '左' if left else '右'
            frames = list(drawings(name, count))
            clips[name] = frames
            pairs = ((f'{i} → {i + 1}', a, b) for i, (a, b) in enumerate(zip(frames, frames[1:])))
            flagged += check(side + label, pairs, continuous=True)

    def joins():
        for left in (True, False):
            start = TAKES['dodge'].sample(0, left)
            for target in (True, False):
                path = (start,) + cheek_route('counter', target, start)
                for (src, i, _), (dst, j, _) in zip(path, path[1:]):
                    if src != dst:
                        yield f'{src}[{i}] → {dst}[{j}]', clips[src][i], clips[dst][j]

    def idle_transitions():
        # Forward-facing idle frames seen immediately before and after the
        # cheek sequences in the reference mouse replay.
        for name, frames in clips.items():
            if name == 'idle':
                continue
            yield f'idle[6] → {name}[0]', clips['idle'][6], frames[0]
            yield f'{name}[{len(frames) - 1}] → idle[3]', frames[-1], clips['idle'][3]

    flagged += check('四种连点接缝', joins())
    flagged += check('正面待机接缝', idle_transitions())
    if flagged:
        print('有疑似错位，逐帧核对领口、腰带、围裙与裙边后再验收。')
    return int(bool(flagged))


if __name__ == '__main__':
    sys.exit(main())
