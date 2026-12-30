"""Menu labels and exposure sheets for the full-body animation cels."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from itertools import accumulate

# The rig samples this clock. An exposure is the number of ticks for which
# one drawing stays visible, independent of the platform's repaint interval.
FPS = 48


@dataclass(frozen=True)
class Sequence:
    name: str
    ends: tuple[int, ...]
    toward: bool = False

    @property
    def duration(self):
        return self.ends[-1] / FPS

    @property
    def count(self):
        return len(self.ends)

    def sample(self, t, left):
        tick = max(0, int(t * FPS + 1e-7))
        index = min(bisect_right(self.ends, tick), self.count - 1)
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

# Ticks per drawing. Keep fast movements on threes/fours, then give the
# shoulders, hands and hair time to settle on the way back to neutral.
_QUICK = (5, 4, 4, 3, 3, 3,  3, 3, 3, 4, 4, 4,  4, 4, 4, 4, 4, 4,  4, 4, 5, 5, 6, 7)
_PLAY = (5, 5, 5, 4, 4, 4,  4, 4, 4, 4, 4, 4,  4, 4, 4, 4, 4, 4,  4, 5, 5, 6, 6, 8)
_SOFT = (6, 6, 5, 5, 5, 5,  5, 5, 5, 5, 5, 5,  5, 5, 5, 5, 5, 5,  5, 5, 6, 6, 7, 9)
_REST = (7, 6, 6, 6, 6, 6,  6, 6, 6, 6, 6, 6,  6, 6, 6, 6, 6, 6,  6, 6, 6, 7, 8, 9)


def _sequence(name, exposures, *beats):
    """Extend only the specified acting beats (zero-based cel, extra ticks)."""
    times = list(exposures)
    for index, extra in beats:
        times[index] += extra
    return Sequence(name, tuple(accumulate(times)), name in {'dodge', 'counter', 'stay'})


# Keep all drawings in order. E.g. the offer lingers with the plate extended,
# the hug leaves time to respond before she folds her arms, and the turn
# settles on the new side instead of holding in the middle of the roll.
TAKES = {seq.name: seq for seq in (
    _sequence('belly', _SOFT, (7, 4), (13, 6), (17, 4)),
    _sequence('scratch', _PLAY, (4, 4), (8, 4), (13, 5), (17, 6)),
    _sequence('bubbles', _SOFT, (6, 4), (10, 4), (14, 6), (16, 6), (18, 6)),
    _sequence('count', _SOFT, (5, 4), (8, 5), (11, 5), (14, 5), (17, 7)),
    _sequence('sway', _PLAY, (5, 3), (6, 4), (11, 3), (16, 4), (17, 4)),
    _sequence('mirror', _SOFT, (5, 5), (8, 6), (12, 5), (16, 7)),
    _sequence('tidy', _SOFT, (5, 5), (10, 4), (14, 4), (18, 5)),
    _sequence('dodge', _QUICK, (4, 3), (9, 5), (12, 6), (15, 3)),
    _sequence('counter', _QUICK, (4, 5), (9, 5), (10, 6), (14, 3)),
    _sequence('hug', _SOFT, (7, 5), (8, 8), (9, 10), (10, 9), (11, 7), (15, 6)),
    _sequence('after_drop', _PLAY, (5, 4), (7, 3), (13, 4), (17, 5)),
    _sequence('stay', _SOFT, (6, 4), (9, 6), (13, 7), (17, 6)),
    _sequence('stuffed', _PLAY, (5, 4), (9, 5), (11, 6), (14, 4), (17, 6)),
    _sequence('lick', _PLAY, (6, 4), (10, 6), (13, 4), (17, 6)),
    _sequence('full', _SOFT, (5, 4), (9, 6), (13, 6), (16, 4)),
    _sequence('meal', _PLAY, (6, 5), (9, 5), (12, 5), (15, 6), (17, 4)),
    _sequence('offer', _SOFT, (7, 4), (9, 6), (10, 8), (11, 10), (12, 9), (13, 6), (16, 4)),
    _sequence('happy', _PLAY, (6, 4), (9, 4), (12, 4), (15, 5), (18, 4)),
    _sequence('joy', _QUICK, (3, 4), (9, 4), (10, 4), (11, 5), (12, 4), (16, 3)),
    _sequence('hurt', _SOFT, (5, 5), (9, 6), (13, 5), (16, 7)),
    _sequence('dislike', _PLAY, (4, 4), (8, 4), (12, 6), (15, 5)),
    _sequence('puzzled', _SOFT, (6, 7), (9, 4), (14, 7), (16, 5)),
    _sequence('aha', _QUICK, (4, 6), (7, 4), (10, 7), (12, 6), (14, 3)),
    _sequence('eager', _SOFT, (7, 5), (9, 6), (12, 6), (14, 5)),
    _sequence('blush', _SOFT, (6, 4), (9, 7), (13, 6), (16, 5)),
    _sequence('shock', _QUICK, (4, 3), (6, 6), (7, 8), (8, 7), (12, 3)),
    _sequence('speechless', _SOFT, (5, 7), (9, 7), (12, 8), (15, 5)),
    _sequence('giggle', _PLAY, (5, 4), (8, 5), (12, 4), (15, 5)),
    _sequence('lost', _SOFT, (8, 5), (10, 7), (11, 8), (12, 6), (16, 4)),
    _sequence('defiant', _PLAY, (5, 5), (9, 6), (13, 7), (15, 6)),
    _sequence('video', _SOFT, (5, 5), (8, 6), (11, 7), (15, 7), (16, 6), (17, 6)),
    _sequence('exciting', _PLAY, (6, 5), (8, 5), (10, 6), (12, 4)),
    _sequence('bored', _SOFT, (6, 4), (10, 6), (12, 7), (15, 4)),
    _sequence('favorite', _SOFT, (7, 4), (10, 6), (12, 7), (14, 4)),
    _sequence('listen', _SOFT, (7, 5), (9, 5), (12, 6), (15, 6), (17, 5)),
    _sequence('study', _SOFT, (6, 7), (8, 5), (11, 7), (14, 6), (16, 7), (18, 6)),
    _sequence('stuck', _PLAY, (4, 5), (8, 6), (12, 6), (16, 6), (18, 4)),
    _sequence('mastered', _PLAY, (5, 5), (11, 4), (13, 7), (15, 7), (17, 4)),
    _sequence('failed', _SOFT, (5, 4), (9, 6), (12, 7), (15, 6)),
    _sequence('recall', _SOFT, (5, 5), (8, 5), (10, 6), (14, 7), (16, 6)),
    _sequence('invite', _PLAY, (6, 5), (9, 5), (11, 6), (14, 6), (16, 5)),
    _sequence('ignored', _SOFT, (5, 6), (8, 6), (10, 8), (14, 7), (17, 6)),
    _sequence('yawn', _SOFT, (5, 4), (8, 5), (10, 6), (12, 5), (17, 4)),
    _sequence('rub', _SOFT, (6, 5), (9, 4), (13, 5), (15, 4)),
    _sequence('resist', _PLAY, (4, 6), (8, 6), (12, 5), (15, 6), (18, 5)),
    _sequence('plush', _REST, (8, 5), (11, 8), (13, 8), (16, 6), (19, 3)),
    _sequence('dream', _REST, (6, 5), (9, 6), (12, 7), (15, 6), (18, 4)),
    _sequence('turn', _REST, (3, 3), (5, 5), (11, 3), (18, 5), (20, 4), (22, 4)),
    _sequence('grumpy', _PLAY, (4, 5), (8, 6), (13, 6), (16, 5)),
)}
