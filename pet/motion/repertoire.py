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

# Each sequence has 48 individual drawings. On a 48 Hz clock a drawing
# gets three ticks (16 fps) or four (12 fps). The slower passage, if
# present, is continuous so there is no isolated pause on an accent.
# Keep the seven originally brisk gestures on threes throughout.
def _sequence(name, settle=0):
    exposures = (3,) * (48 - settle) + (4,) * settle
    ends = tuple(accumulate(exposures))
    return Sequence(name, ends, name in {'dodge', 'counter', 'stay'})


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
