"""Menu labels and exposure sheets for the full-body animation cels."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from itertools import accumulate

# The rig samples this clock. An exposure is the number of ticks for which
# one drawing stays visible, independent of the platform's repaint interval.
FPS = 48
CHEEK_FPS = 30
CHEEK_ACTIONS = frozenset(('dodge', 'counter'))


@dataclass(frozen=True)
class Sequence:
    name: str
    ends: tuple[int, ...]
    toward: bool = False
    clock: int = FPS

    @property
    def duration(self):
        return self.ends[-1] / self.clock

    @property
    def count(self):
        return len(self.ends)

    def sample(self, t, left):
        tick = max(0, int(t * self.clock + 1e-7))
        index = min(bisect_right(self.ends, tick), self.count - 1)
        if self.name in CHEEK_ACTIONS:
            # The hand facing the pointer changes. Her bow stays on screen right.
            folder = 'illustrated/left/' if left else 'illustrated/'
            return folder + self.name, index, False
        return 'illustrated/' + self.name, index, self.toward and left


# The twelve original items are listed once, alongside related additions.
GROUPS = {
    '自己玩': {
        'daze': '发呆回神', 'fidget': '玩手指', 'sneeze': '打喷嚏',
        'belly': '揉肚子',
        'scratch': '挠痒痒',
        'bubbles': '吹泡泡',
        'count': '数手指',
        'sway': '东倒西歪',
        'mirror': '照镜子',
        'tidy': '整理自己',
    },
    '想找你': {
        'peek': '偷偷看你', 'aloof': '假装没看你', 'request': '求摸摸', 'nuzzle': '开心蹭蹭',
        'dodge': '躲手',
        'counter': '戳回来',
        'hug': '求抱抱',
        'after_drop': '放下后理裙子',
        'stay': '舍不得',
    },
    '小馋猫': {
        'stash': '偷藏零食和护食', 'guilty': '心虚',
        'stuffed': '嘴里塞满',
        'lick': '舔嘴',
        'full': '吃撑了',
        'meal': '等饭',
        'offer': '分你一口',
    },
    '小心思': {
        'pout': '鼓脸生闷气', 'proud': '得意',
        'happy': '开心',
        'joy': '狂喜',
        'hurt': '委屈',
        'dislike': '嫌弃',
        'puzzled': '疑惑',
        'aha': '恍然大悟',
        'eager': '期待',
        'blush': '害羞',
        'shock': '震惊',
        'speechless': '无语',
        'giggle': '憋笑',
        'lost': '失落',
        'defiant': '不服气',
    },
    '发现与成长': {
        'video': '看视频',
        'exciting': '看到精彩处',
        'bored': '看得无聊',
        'favorite': '发现喜欢的东西',
        'listen': '听音乐',
        'study': '认真学习',
        'stuck': '遇到难题',
        'mastered': '学会新本领',
        'failed': '练习失败',
        'recall': '回忆',
        'invite': '想分享',
        'ignored': '分享没人回应',
    },
    '睡前和醒来': {
        'nod': '小鸡啄米',
        'yawn': '打哈欠',
        'rub': '揉眼睛',
        'resist': '强撑不睡',
        'plush': '抱玩具睡',
        'dream': '做美梦',
        'turn': '翻身',
        'grumpy': '起床气',
    },
}
MENU = {group: {label: key for key, label in items.items()} for group, items in GROUPS.items()}

# The two cheek actions have their own exact 30 Hz exposure sheets. The
# remaining sequences use three or four ticks per drawing on a 48 Hz clock.
def _sequence(name, settle=0):
    if name in CHEEK_ACTIONS:
        return Sequence(name, tuple(range(1, 3 * CHEEK_FPS + 1)), True, CHEEK_FPS)
    exposures = (3,) * (48 - settle) + (4,) * settle
    ends = tuple(accumulate(exposures))
    return Sequence(name, ends, name == 'stay')


TAKES = {seq.name: seq for seq in (
    _sequence('belly'),
    _sequence('scratch'),
    _sequence('bubbles', 12),
    _sequence('count', 12),
    _sequence('sway'),
    _sequence('mirror', 9),
    _sequence('tidy', 4),
    _sequence('dodge'),
    _sequence('counter'),
    _sequence('hug', 31),
    _sequence('after_drop'),
    _sequence('stay', 9),
    _sequence('stuffed'),
    _sequence('lick'),
    _sequence('full', 6),
    _sequence('meal'),
    _sequence('offer', 33),
    _sequence('happy'),
    _sequence('joy'),
    _sequence('hurt', 9),
    _sequence('dislike'),
    _sequence('puzzled', 9),
    _sequence('aha'),
    _sequence('eager', 8),
    _sequence('blush', 8),
    _sequence('shock'),
    _sequence('speechless', 13),
    _sequence('giggle'),
    _sequence('lost', 16),
    _sequence('defiant'),
    _sequence('video', 23),
    _sequence('exciting'),
    _sequence('bored', 7),
    _sequence('favorite', 7),
    _sequence('listen', 13),
    _sequence('study', 24),
    _sequence('stuck'),
    _sequence('mastered'),
    _sequence('failed', 9),
    _sequence('recall', 15),
    _sequence('invite'),
    _sequence('ignored', 19),
    _sequence('yawn', 10),
    _sequence('rub', 4),
    _sequence('resist'),
    _sequence('plush', 37),
    _sequence('dream', 35),
    _sequence('turn', 31),
    _sequence('grumpy'),
)}


# (first click on left, second click on left) -> (last dodge, first poke).
# Match the reopened eyes and hands at chest level after the peek.
# The two hands settle at different times on each side. Zero-based.
_CHEEK_CUTS = {
    (True, True): (65, 18),
    (True, False): (67, 26),
    (False, True): (68, 17),
    (False, False): (66, 25),
}


def cheek_route(name, left, visible):
    """Return a contact-specific exposure sheet, or () for a standalone take.

    The cheek recognizer accepts the second tap during the first 1.5 s.
    Continue from the actual pose on screen, even if a timer ran late.
    """
    if not visible:
        return ()
    clip, index, _ = visible
    target = TAKES[name].sample(0, left)[0]
    lead = []
    start = 0
    if name == 'counter' and clip in ('illustrated/dodge', 'illustrated/left/dodge'):
        was_left = clip == 'illustrated/left/dodge'
        exit_at, start = _CHEEK_CUTS[was_left, left]
        if index > exit_at:
            # A delayed release must not send her back to an earlier pose.
            exit_at = TAKES['dodge'].count - 1
            start = 0
        lead.extend((clip, i, False) for i in range(index + 1, exit_at + 1))
    elif clip == 'idle':
        # Use the existing turn-back drawings for an off-centre idle gaze.
        # Don't snap from a profile to the first front-facing action pose.
        # 36–58 is the original blink. Finish reopening the eyes if the tap
        # lands there. The second blink (120) also faces the viewer.
        blink = (36, 42, 49, 53, 56, 58, 60, 63)
        if 8 <= index < 33:
            poses = [i for i in (29, 26, 23, 19, 15, 10, 6) if i < index]
        elif 33 <= index < 62:
            poses = [i for i in blink if i > index]
        elif 67 <= index < 110:
            poses = [i for i in (103, 99, 95, 90, 86, 82, 78, 75, 72, 69, 66, 64) if i < index]
        elif 110 <= index < 158:
            turn = (151, 146, 142, 138, 135, 132, 130, 128, 126, 124, 123, 122, 120)
            poses = ([i for i in turn if i < index] if index > 120
                     else [i for i in (112, 114, 116, 118, 119, 120) if i > index])
            poses.extend(blink[1:])
        elif 158 <= index < 231:
            turn = (165, 173, 177, 180, 183, 186, 189, 192, 195, 198, 201,
                    204, 207, 210, 213, 216, 219, 222, 224)
            poses = [i for i in turn if i > index] + [61, 63]
        elif index >= 231:
            poses = [52, 55, 57, 59, 61, 63]
        else:
            return ()
        lead.extend(('idle', i, False) for i in poses)
        if not lead:
            return ()
    else:
        return ()
    lead.extend((target, i, False) for i in range(start, TAKES[name].count))
    return tuple(lead)
