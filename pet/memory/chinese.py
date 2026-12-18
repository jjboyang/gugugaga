"""Sparse Chinese concept vectors for local candidate retrieval. No network or model load."""
from collections import Counter
import math
import re

from pet.family.family_recall import COMMON_TOPICS, normalized, plain, terms

GROUPS = """
海边 海岸 海滩 沙滩 海滨 海畔 看海 大海 海景 海水
日落 夕阳 落日 晚霞 黄昏 太阳下山 傍晚的太阳
日出 朝阳 朝霞 破晓 黎明
潮水 波浪 浪花 海浪 浪潮 海潮
下雨 雨天 雨声 雨点 雨滴 淋雨 阴雨
下雪 雪花 飘雪 雪景 积雪
童年 小时候 儿时 小时候的回忆
怀旧 怀念 过去的时光 从前的时光 回忆杀
开心 高兴 快乐 愉快 喜悦 乐呵
伤心 难过 悲伤 伤感 难受 低落 沮丧
放松 舒缓 轻柔 平静 安静 治愈 宁静 舒服
激昂 燃起来 热血 振奋 激动人心
想念 思念 惦记 挂念 想起你
美食 好吃的 吃的东西 好吃 饭菜 吃饭
旅行 旅游 出游 出去玩 出门玩 游玩
散步 溜达 走走 闲逛
小猫 猫咪 喵星人 猫猫
小狗 狗狗 汪星人 小犬
动漫 动画 卡通 番剧 动画片
主题曲 片头曲 开场曲 片头音乐
片尾曲 结束曲 片尾音乐
原唱 原版 原曲
翻唱 重新演绎 翻唱版 cover
歌曲 歌名 音乐 乐曲 唱的歌 曲子
钢琴 琴键 piano
吉他 六弦琴 guitar
节奏 拍子 鼓点 律动
日文 日语 日本语
英文 英语 english
韩文 韩语 朝鲜语
教过 教会 学会 学过 学到 弄懂 搞懂 读懂
绘画 画画 画图 作画
拍照 摄影 照相
电影 影片 电影片段
白米饭 米饭 大米饭
第一次 首次 头一回 第一回
一起听 一块听 一起放过 一起播 陪你听 一同听 咱俩听
陪伴 陪你 陪我 作伴 待在身边
休息 睡觉 打盹 歇会 趴一会
"""
CONCEPTS = {word: line.split()[0] for line in GROUPS.splitlines() for word in line.split()}
COMMON = COMMON_TOPICS | set("之前 上次 记得 我们 爸爸 一起 你说 提到 什么 说过 以前 现在 一下 那首 这首 最近 有个 怎么 还有 我想 我说".split())
NAMED = re.compile(r"《([^《》\n]{2,60})》")
HISTORY = re.compile(r"小时候|过去|原来|从前|以前|曾经|那时|当时|儿时|之前|变化|后来|那会儿")
QUESTION = re.compile(r"[?？]|(?:吗|么|嘛|呢|是不是|对不对)[呀啊。！! ]*$|谁|什么|哪[部个首些]|如果|假如")
PREFERENCE = re.compile(
    r"^(?:请你记住|记住|记下|其实|对了|更正一下|纠正一下)?"
    r"(?P<who>(?:小时候|以前|从前|过去|当时|曾经|最近|如今|现在|后来|目前|已经|平时|我|爸爸)*)"
    r"(?:一直|真的|最|很|也|特别|比较|更|挺|超级|有点|好|非常|再也|已经)*"
    r"(?P<att>不再喜欢|不喜欢|不怎么喜欢|不太喜欢|不想听|不爱听|不爱看|讨厌|别再推荐|"
    r"不要再推荐|别再给我推荐|不想再听|喜欢|爱听|爱看|爱吃|想去|想看|想听)"
    r"(?:看|听|吃|玩|去|的是)?(?P<obj>.+)$")
BRIDGE = re.compile(r"《([^《》\n]{2,60})》\s*(?:是|作为|唱的是|出自|来自|收录于|又名|也叫|的|里的|中的)"
                    r"(?:动画片?|电影|动漫|日剧|游戏)?\s*(?:的)?(?:片头曲|片尾曲|主题曲|插曲|配乐)?\s*《([^《》\n]{2,60})》")
FORGET = re.compile(r"^(?:鲸鲸[，, ]*)?(?:请|帮我|麻烦你)?(?:你)?(?:忘掉|忘记|删除记忆|清除记忆|删掉关于)"
                    r"(.+?)(?:的记忆|这件事|这件事情|吧|。|！)*$")
TOGETHER = re.compile(r"(?:一起|一块|一同|陪我|陪你|咱俩)(?:听|放|播)|共同听")
LEARNED = re.compile(r"学会|学过|学到|教过|教会|读懂|弄懂|学了|教你|学的|歌词.*意思|字幕.*意思")
TASTE = re.compile(r"我(?:最近|以前|现在|小时候|还|最|曾经|当时|是不是)*"
                   r"(?:喜欢|爱听|爱看|爱吃|不喜欢)|我的(?:喜好|口味|偏好)")


def key(text):
    return "".join(re.findall(r"\w+", normalized(plain(text))))[:80]


def preferences(message):
    if QUESTION.search(message):
        return
    for clause in re.split(r"[,，。！!；;\n]", plain(message)):
        match = PREFERENCE.fullmatch(clause.strip(" ～呀啊哦"))
        if not match:
            continue
        negative = re.search(r"不|讨厌|别", match["att"])
        if not match["who"] and not negative:
            continue
        obj = match["obj"].strip(" 。！!了呀啊哦")
        if quoted := NAMED.match(obj):
            obj = quoted[1]
        if not 2 <= len(key(obj)) <= 40 or obj in COMMON or obj.startswith(("什么", "哪", "这个", "那个", "这首")):
            continue
        stance = "past" if HISTORY.search(match["who"]) else "avoid" if negative else "wish" if "想" in match["att"] else "like"
        yield obj, stance, clause


def vector(text):
    text = normalized(plain(text))[:1200]
    values = Counter({"w:" + t: 1 for t in terms(text) if t not in COMMON})
    for word, concept in CONCEPTS.items():
        if word in text:
            values["c:" + concept] = 2.6
    for name in NAMED.findall(text):
        values["n:" + key(name)] = 5
    norm = math.sqrt(sum(x*x for x in values.values()))
    return {k: v/norm for k, v in values.items()}
