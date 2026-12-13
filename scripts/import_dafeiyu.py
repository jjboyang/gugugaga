"""Rebuild indexed clips from a local dsh-pet/assets/webm directory."""
import argparse
from io import BytesIO
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile

from PIL import Image

DEST = Path(__file__).resolve().parents[1] / "pet/characters/dafeiyu/clips"
NAMES = {
    "idle": "待机呼吸休闲",
    "drag": "被鼠标拖拽悬空反馈",
    "walk": "螃蟹走路",
    "start": "睡觉-开始",
    "sleep": "睡觉-循环",
    "wake": "睡觉-起来",
    "wave": "点击回应-元气挥手",
    "angry": "点击回应-傲娇生气",
    "tap": "点击回应-挠痒咯咯笑",
    "knock": "原地敲击桌面互动",
    "hop": "超大伸懒腰",
    "rice": "吃白饭",
    "typing": "写代码",
    "scroll": "工作状态-忙碌点按",
    "look": "东张西望",
    "think": "工作状态-思考冒泡",
    "done": "工作状态-雀跃庆祝",
    "read": "轻快记录",
    "snack": "大口吃零食",
    "shy": "点击回应-害羞惊讶"
}


def convert(source, target):
    command = ["ffmpeg", "-loglevel", "error", "-threads", "2", "-c:v", "libvpx-vp9",
               "-i", str(source), "-filter_threads", "1", "-vf", "fps=24,format=rgba",
               "-f", "rawvideo", "-"]
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        output = Path(temp) / target.name
        with subprocess.Popen(command, stdout=subprocess.PIPE) as stream, ZipFile(output, "w") as frames:
            try:
                while data := stream.stdout.read(640 * 360 * 4):
                    image = Image.frombytes("RGBA", (640, 360), data).crop((140, 0, 500, 360))
                    # VP9 decoding can leave a faint rectangular matte over the desktop.
                    image.putalpha(image.getchannel("A").point(lambda v: 0 if v < 6 else v))
                    buffer = BytesIO()
                    image.save(buffer, "WEBP", quality=88, method=2)
                    frames.writestr(str(len(frames.filelist)), buffer.getvalue())
                if stream.wait() or len(frames.filelist) != 241:
                    raise ValueError(f"Expected a 640x360 clip of 241 frames: {source}")
            except BaseException:
                stream.kill()
                raise
        output.replace(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--clip", choices=NAMES)
    args = parser.parse_args()
    DEST.mkdir(exist_ok=True, parents=True)
    for key in ([args.clip] if args.clip else NAMES):
        convert(args.source / (NAMES[key] + ".webm"), DEST / (key + ".zip"))
