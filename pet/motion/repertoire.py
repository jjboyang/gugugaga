"""Menu labels and forward-only full-body animation sequences."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Sequence:
    name: str
    rate: int = 12
    count: int = 24
    toward: bool = False

    @property
    def duration(self):
        return self.count / self.rate

    def sample(self, t, left):
        index = min(self.count - 1, max(0, int(t * self.rate)))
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

# Keep the original linked clips, including head taps at their native cadence.
_ORIGINAL = {'daze', 'fidget', 'sneeze', 'peek', 'aloof', 'request', 'nuzzle',
             'stash', 'guilty', 'pout', 'proud', 'nod'}
_BRISK = {'dodge', 'counter', 'joy', 'shock', 'aha', 'giggle', 'after_drop'}
_DIRECTIONAL = {'dodge', 'counter', 'stay'}
TAKES = {
    key: Sequence(key, rate=16 if key in _BRISK else 12, toward=key in _DIRECTIONAL)
    for items in GROUPS.values() for key in items if key not in _ORIGINAL
}
