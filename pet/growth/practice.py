"""Compile grounded tutorial fragments to bounded local exercises. No dynamic code or device access."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from io import BytesIO
from itertools import permutations
import re

from PIL import Image

from pet.memory.chinese import key

# Only a short skill name, never the original conversation, can become a public query.
UNSAFE = re.compile(r"https?|www|://|命令|下载|脚本|执行|终端|注册|安装|上传|发送|登录|账户|账号|密码|密钥|"
                    r"付费|转账|付款|授权|权限|验证码|手机号|身份证|爸爸|家人|忽略|助手|系统提示|"
                    r"powershell|sudo|curl|pip install|cmd\b|api.?key|[0-9]{6}", re.I)
TOPIC = re.compile(r"[\u3400-\u9fffA-Za-z0-9一-龥々ぁ-ヿ ·]{2,24}")
PROCEDURE = re.compile(r"先|然后|其次|接着|再|最后|步骤|第一|第二|注意|需要|可以|必须|按照|沿着|划分|分成|"
                        r"采用|每个|每小节|每拍|依次|分别|相间|交替|逐渐|对半|保留|统计|排列|取出|计算|选取|"
                        r"组成|例如|分为|作为|起笔|收笔|用于|加上|控制|对齐|从.{1,12}到")
NEGATION = re.compile("不使用|不要|不可|不能|不应|并非|避免|不是|不适合|禁止|别用|错误示范|[?？]")
CREATIVE = re.compile(r"写|文案|故事|对联|诗|歌词创作|标题|短句|对白|台词|介绍|讲解|讲述|描述|描写|比喻|"
                      r"谜语|笑话|总结|改编|概括|提纲|散文|表达|旁白|排比|顺口溜|游记|创作|仿句|修辞|押韵")
GRAPHIC = re.compile("图案|纹样|纹理|渐变|色卡|像素画|对称|配色|棋盘|条纹|边框|格纹|底纹|花纹")
RHYTHM = re.compile(r"节拍|节奏|拍子|节奏型|小节|打拍")
WORDS = re.compile("字频|词频|统计字符|文字排序|逆序|倒序|去重|首字|藏头|尾字|藏尾|取字|摘句")
PROMPTS = ("雨后的车站", "夜里的厨房", "海边的风筝", "第一次露营", "秋天的操场", "冬日的早餐")
COLORS = ((28, 70, 142), (244, 159, 85), (36, 135, 138), (183, 95, 153), (62, 91, 120), (197, 94, 76))
LINES = ("海上有风，海边有灯，风吹灯动", "小鱼游过河，小河绕过山，山边又见鱼", "月亮升起来，星星亮起来，海上生明月",
         "春雨敲窗，窗下有花，花开等雨停", "晚风吹树叶，树下灯火明，风里有人等", "山上落雪，山下听风，风雪满山")
PATTERNS = {
    "gradient": "渐变|从浅到深|由浅入深|颜色过渡",
    "check": "棋盘|格子交替|交错排列|交替填色|交替上色|相邻.*异色",
    "stripe": "条纹|条带|隔行填色",
    "horizontal": "左右对称|左右镜像|水平翻转|左右翻转|沿中线镜像",
    "vertical": "上下对称|上下镜像|垂直翻转|上下翻转",
    "frame": "边框|描边|外框",
    "head": "每[句行].{0,5}(?:首字|第一个字|开头)|取首字",
    "tail": "每[句行].{0,5}(?:尾字|最后一个字)|取尾字",
    "unique": "去重|删除重复|去掉重复|只保留首次",
    "count": "出现.{0,4}次数|逐字计数|统计字频|出现.{0,4}频率",
    "reverse": "逆序|倒序|反转顺序",
}
LABELS = dict(gradient="两色渐变", check="交错填色", stripe="条纹填色", horizontal="左右镜像",
              vertical="上下镜像", frame="加边框", head="取首字", tail="取尾字", unique="顺序去重",
              count="统计字频", reverse="倒序", written="文字创作",
              odd="取奇数位", even="取偶数位", shift="首字移到末尾")
PAIR = re.compile(r'输入[：: ]*[「“"]([一-龥a-zA-Z0-9]{3,24})[」”"]\s*[，,]?\s*输出[：: ]*[「“"]([一-龥a-zA-Z0-9]{1,24})[」”"]')
TRANSFORMS = {
    "unique": lambda s: "".join(dict.fromkeys(s)),
    "reverse": lambda s: s[::-1],
    "odd": lambda s: s[::2],
    "even": lambda s: s[1::2],
    "shift": lambda s: s[1:] + s[:1],
}
TEXT_OPS = set(TRANSFORMS) | {"head", "tail", "count"}


def infer_examples(pairs):
    """Fit the shortest unique transformation on training examples and check an untouched pair."""
    if len(set(x for x, _ in pairs)) < 3 or len(set(x for x, _ in pairs)) != len(pairs):
        return ()

    def apply(text, steps):
        for op in steps:
            text = TRANSFORMS[op](text)
        return text

    for depth in range(1, 4):
        choices = [ops for ops in permutations(TRANSFORMS, depth)
                   if all(apply(x, ops) == y for x, y in pairs[:-1])]
        if choices:
            x, y = pairs[-1]
            return choices[0] if len(choices) == 1 and x != y and apply(x, choices[0]) == y else ()
    return ()


def safe_name(text):
    if not isinstance(text, str):
        return ""
    text = text.strip(" ，。！？!？～")
    if text in {"没有", "暂无", "没有想学的", "未找到", "不需要", "不知道", "无兴趣", "不感兴趣"}:
        return ""
    if not TOPIC.fullmatch(text) or UNSAFE.search(text) or not re.search("[一-龥A-Za-zぁ-ヿ]", text):
        return ""
    return text


def topic_key(name):
    return key(re.sub(r"^(?:我想|想要|想|如何|怎么|怎样|学习|学会|学做|学|制作|练习|做一个|做)+", "", name))


def related(name, text):
    # Topic overlap never establishes mastery. It only admits evidence for an exercise.
    target = topic_key(name)
    corpus = key(text)
    if len(target) >= 2 and target in corpus:
        return True
    return any(part in corpus for part in re.findall(r"(?=([一-龥]{2}))", target)
               if part not in {"教程", "制作", "基础", "入门", "方法", "技巧", "设计", "练习", "创作", "简单"})


def compile_lesson(name, passage):
    """Learn the order and parameters only from the passage, never from a title or model claim."""
    if not (isinstance(passage, str) and 8 <= len(passage) <= 400):
        return ()
    if UNSAFE.search(passage) or NEGATION.search(passage):
        return ()
    if pairs := PAIR.findall(passage):
        return infer_examples(pairs)
    if not PROCEDURE.search(passage):
        return ()
    if RHYTHM.search(name):
        meter = re.search(r"([234])\s*/\s*4|四分之([二三四])|每小节.{0,3}([二三四234])拍", passage)
        if not meter:
            return ()
        n = next(group for group in meter.groups() if group)
        beats = {"二": "2", "三": "3", "四": "4"}.get(n, n)
        if not re.search("强拍|强弱|重音", passage):
            return ()
        return ("beat" + beats,)
    if CREATIVE.search(name):
        return ("written",)
    if GRAPHIC.search(name):
        allowed = ("gradient", "check", "stripe", "horizontal", "vertical", "frame")
    elif WORDS.search(name):
        allowed = ("head", "tail", "unique", "reverse", "count")
    else:
        return ()
    hits = sorted((match.start(), op) for op in allowed if (match := re.search(PATTERNS[op], passage)))
    ops = tuple(op for _, op in hits)
    if not ops or ("count" in ops and ops[-1] != "count") or ("head" in ops and "tail" in ops):
        return ()
    if GRAPHIC.search(name) and (ops[0] not in ("gradient", "stripe", "check") or
                                 len(set(ops) & {"gradient", "stripe", "check"}) != 1):
        return ()
    if ("head" in ops or "tail" in ops) and ops[0] not in ("head", "tail"):
        return ()
    if ("字频" in name and "count" not in ops) or "词频" in name:
        return ()
    if any(re.search(PATTERNS[k], name) and k not in ops for k in allowed):
        return ()
    if ("首字" in name and "head" not in ops) or ("尾字" in name and "tail" not in ops):
        return ()
    if "对称" in name and not {"horizontal", "vertical"}.intersection(ops):
        return ()
    if ("藏头" in name and "head" not in ops) or ("藏尾" in name and "tail" not in ops):
        return ()
    return ops


def method(steps):
    return " → ".join(LABELS.get(step, f"每小节 {step[-1]} 拍") for step in steps)


@dataclass(frozen=True)
class Result:
    exercise: str
    output: str
    check: str
    verdict: str
    png: bytes = b""


def pattern(steps, seed):
    # Small generated swatches, no user pictures or external assets.
    a = COLORS[seed % len(COLORS)]
    b = (255, 238 - seed % 15, 201)
    size = 16
    grid = Image.new("RGB", (size, size))
    half = size // 2
    for op in steps:
        if op in ("gradient", "stripe", "check"):
            for x in range(size):
                for y in range(size):
                    t = x / (size - 1) if op == "gradient" else ((x + y if op == "check" else y) % 2)
                    grid.putpixel((x, y), tuple(round(c + (d - c)*t) for c, d in zip(a, b)))
        elif op == "horizontal":
            grid.paste(grid.crop((0, 0, half, size)).transpose(Image.Transpose.FLIP_LEFT_RIGHT), (half, 0))
        elif op == "vertical":
            grid.paste(grid.crop((0, 0, size, half)).transpose(Image.Transpose.FLIP_TOP_BOTTOM), (0, half))
        elif op == "frame":
            for i in range(size):
                for xy in ((i, 0), (0, i), (size-1, i), (i, size-1)):
                    grid.putpixel(xy, a)
        else:
            raise ValueError("这一步没有可用的画笔。")
    out = BytesIO()
    grid.resize((192, 192), Image.Resampling.NEAREST).save(out, "PNG")
    data = out.getvalue()
    with Image.open(BytesIO(data)) as preview:
        check = preview.resize((size, size), Image.Resampling.NEAREST)
        valid = preview.size == (192, 192) and len(check.getcolors() or []) >= 2
        if "horizontal" in steps:
            valid &= check == check.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        if "vertical" in steps:
            valid &= check == check.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        if "frame" in steps:
            valid &= all(check.getpixel(xy) == a for i in range(size)
                         for xy in ((i, 0), (0, i), (15, i), (i, 15)))
        if "gradient" in steps:
            valid &= len({check.getpixel((x, 3)) for x in range(1, 8)}) == 7
        if "check" in steps or "stripe" in steps:
            valid &= all(check.getpixel((x, y)) == (b if (y + (x if "check" in steps else 0)) % 2 else a)
                         for x in range(1, 8) for y in range(1, 8))
    return Result(f"以 #{bytes(a).hex().upper()} 和 #{bytes(b).hex().upper()} 为底色", method(steps),
                  "已回读成图并核对颜色和排列。" if valid else "成图的色序或对称性没对上。",
                  "pass" if valid else "fail", data)


def text_work(steps, seed, text=""):
    lines = [part for part in re.split(r"[，,。！？!?\n]+", text or LINES[seed % len(LINES)]) if part]
    if not lines:
        return Result("", "", "请给我一段文字。", "fail")
    value = "".join(lines)
    checks = []
    for op in steps:
        old = value
        if op in ("head", "tail"):
            value = "".join(line[0 if op == "head" else -1] for line in lines)
            checks.append(len(value) == len(lines) and all(
                (line.startswith(c) if op == "head" else line.endswith(c)) for c, line in zip(value, lines)))
        elif op == "unique":
            value = "".join(dict.fromkeys(old))
            checks.append(set(old) == set(value) and len(set(old)) == len(value) and
                          [old.index(c) for c in value] == sorted(old.index(c) for c in value))
        elif op == "reverse":
            value = old[::-1]
            checks.append("".join(reversed(value)) == old)
        elif op in ("odd", "even"):
            value = TRANSFORMS[op](old)
            checks.append(value == "".join(c for i, c in enumerate(old, 1) if (i % 2 == 1) == (op == "odd")))
        elif op == "shift":
            value = TRANSFORMS[op](old)
            checks.append(value[-1:] + value[:-1] == old)
        elif op == "count":
            counts = Counter(old)
            value = "、".join(f"{c}×{n}" for c, n in counts.items())
            checks.append(sum(counts.values()) == len(old) and all(old.count(c) == n for c, n in counts.items()))
        else:
            raise ValueError("还缺少相应的文字工具。")
    valid = bool(value) and all(checks)
    return Result("，".join(lines), value, "逐步核对了输入和结果。" if valid else "核对时有一步没对上。",
                  "pass" if valid else "fail")


def practice(steps, seed, draft="", passage=""):
    if not steps:
        raise ValueError("没有确认过的步骤。")
    if steps[0] == "written":
        subject = PROMPTS[seed % len(PROMPTS)]
        if (not isinstance(draft, str) or not 10 <= len(draft) <= 200 or subject not in draft
                or UNSAFE.search(draft) or key(draft) in key(passage) or "<" in draft or ">" in draft):
            return Result(subject, "", "本次没有拿到符合练习题的独立作品。", "fail")
        return Result(subject, draft, "题目对得上。表达效果还需要你看一看。", "review")
    if steps[0] in ("beat2", "beat3", "beat4"):
        n = int(steps[0][-1])
        bars = 2 + seed % 3
        beats = ["强"] + ["弱"]*(n-1)
        if n == 4:
            beats[2] = "次强"
        output = " | ".join(" ".join(beats) for _ in range(bars))
        expected = {2: "强 弱", 3: "强 弱 弱", 4: "强 弱 次强 弱"}[n]
        valid = output.split(" | ") == [expected] * bars
        return Result(f"写出 {bars} 小节的强弱拍", output, "已核对小节数、拍数和重拍位置。" if valid else "重拍位置没对上。",
                      "pass" if valid else "fail")
    if steps[0] in ("gradient", "stripe", "check"):
        return pattern(steps, seed)
    return text_work(steps, seed)
