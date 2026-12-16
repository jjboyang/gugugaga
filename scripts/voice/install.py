"""Install and smoke-test the optional CPU synthesizer in its own local directory."""
from __future__ import annotations

import base64
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path
from urllib.request import urlopen

HERE = Path(__file__).resolve().parent
UPSTREAM = "https://codeload.github.com/RVC-Boss/GPT-SoVITS/tar.gz/6d51ffceafbf240145619af4c92408a6e54b7924"
WEIGHTS = "https://huggingface.co/lj1995/GPT-SoVITS/resolve/main/"
G2PW = "https://huggingface.co/XXXXRT/GPT-SoVITS-Pretrained/resolve/main/G2PWModel.zip"
LANG = "https://dl.fbaipublicfiles.com/fasttext/supervised-models/lid.176.bin"
FILES = {
    "chinese-hubert-base/config.json": "c3e5060a1277e0f078cc6be9da4528a605dba6ece93018981fe2c820e5c7b103",
    "chinese-hubert-base/preprocessor_config.json": "dcd684124d06722947939d41ea6ae58dbf10968c60a11a29f23ddc602c64a29b",
    "chinese-hubert-base/pytorch_model.bin": "24164f129c66499d1346e2aa55f183250c223161ec2770c0da3d3b08cf432d3c",
    "chinese-roberta-wwm-ext-large/config.json": "3d57de2fd7e80d0e5c8ff194f0bbb6baa10df7e43fc262a0cc71298a78b0a3e5",
    "chinese-roberta-wwm-ext-large/tokenizer.json": "173796956820ea27bd14f76bf28162607ff4254807e2948253eb5b46f5bb643b",
    "chinese-roberta-wwm-ext-large/pytorch_model.bin": "e53a693acc59ace251d143d068096ae0d7b79e4b1b503fa84c9dcf576448c1d8",
    "gsv-v2final-pretrained/s1bert25hz-5kh-longer-epoch=12-step=369668.ckpt": "732f94e63b148066e24c7f9d2637f3374083e637635f07fbdb695dee20ddbe1f",
    "gsv-v2final-pretrained/s2G2333k.pth": "924fdccaa3c574bf139c25c9759aa1ed3b3f99e19a7c529ee996c2bc17663695",
    "fast_langdetect/lid.176.bin": "7e69ec5451bc261cc7844e49e4792a85d7f09c06789ec800fc4a44aec362764e",
}


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def download(url, path, expected):
    if path.is_file() and digest(path) == expected:
        return
    print("正在下载 " + path.name, flush=True)
    path.parent.mkdir(exist_ok=True, parents=True)
    part = path.with_name(path.name + ".part")
    for attempt in range(3):
        try:
            with urlopen(url, timeout=90) as response, part.open("wb") as out:
                shutil.copyfileobj(response, out, 1024 * 1024)
            if digest(part) != expected:
                raise OSError("文件校验失败")
            part.replace(path)
            return
        except OSError:
            if attempt == 2:
                raise
        finally:
            part.unlink(missing_ok=True)


def install(home):
    if not (home / "reference.wav").is_file():
        raise ValueError("请先导入鲸鲸音色包。")
    print("正在准备独立的 Python 环境…", flush=True)
    uv = shutil.which("uv")
    with tempfile.TemporaryDirectory(dir=home) as temp:
        if not uv:
            subprocess.run([sys.executable, "-m", "pip", "install", "--target", temp, "uv==0.13.15"],
                           check=True, stdout=sys.stderr)
            binary = "uv.exe" if os.name == "nt" else "uv"
            uv = next(p for p in Path(temp).rglob(binary) if p.is_file())
        env = home / ".venv"
        python = env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if not python.is_file():
            subprocess.run([uv, "venv", "--python", "3.12", env], check=True)
        print("正在安装语音依赖…", flush=True)
        backend = [] if sys.platform == "darwin" else ["--torch-backend", "cpu"]
        subprocess.run([uv, "pip", "install", "--python", python, *backend,
                        "-r", HERE / "requirements.txt"], check=True, stdout=sys.stderr)

    archive = home / "engine.tar.gz"
    download(UPSTREAM, archive, "32c5bf28503d1a79862300fa81f8a439e96d1ae37a52a404e30c517827026af6")
    runtime = home / "runtime"
    with tarfile.open(archive) as code:
        for entry in code:
            if not entry.isfile():
                continue
            target = runtime.joinpath(*Path(entry.name).parts[1:])
            if not target.resolve().is_relative_to(runtime.resolve()):
                raise ValueError("无效的压缩包路径")
            target.parent.mkdir(parents=True, exist_ok=True)
            with code.extractfile(entry) as source, target.open("wb") as out:
                shutil.copyfileobj(source, out)
    model = runtime / "GPT_SoVITS"
    for name, checksum in FILES.items():
        url = LANG if name.startswith("fast_langdetect/") else WEIGHTS + name
        download(url, model / "pretrained_models" / name, checksum)
    pronunciation = home / "G2PWModel.zip"
    download(G2PW, pronunciation, "46292be0374a49308069233cd5c147ae4c41806558e4781a2467a31a4d8099da")
    with zipfile.ZipFile(pronunciation) as files:
        files.extractall(model / "text")
    print("正在用鲸鲸的音色试音…", flush=True)
    audio = subprocess.check_output([python, "-I", "-X", "utf8", "-u", HERE / "worker.py", home],
                                    input="嗨，我在呢！\n".encode(), timeout=240)
    if not base64.b64decode(audio).startswith(b"RIFF"):
        raise ValueError("试音失败")
    (home / "v2.ready").touch()
    pronunciation.unlink()
    archive.unlink()


if __name__ == "__main__":
    install(Path(sys.argv[1]).resolve())
