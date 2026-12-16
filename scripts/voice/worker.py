"""Isolated Mandarin GPT-SoVITS v2 process. One UTF-8 line in, one encoded WAV out."""
import base64
import io
import os
import sys
import wave
from pathlib import Path


def load(home):
    upstream = home / "runtime"
    os.chdir(upstream)
    sys.path[:0] = [str(upstream), str(upstream / "GPT_SoVITS")]
    weights = upstream / "GPT_SoVITS/pretrained_models"
    bert = weights / "chinese-roberta-wwm-ext-large"
    base = weights / "gsv-v2final-pretrained"
    threads = min(6, max(1, (os.cpu_count() or 2) - 1))
    os.environ.update(bert_path=str(bert), TRANSFORMERS_OFFLINE="1", HF_HUB_OFFLINE="1",
                      OMP_NUM_THREADS=str(threads), MKL_NUM_THREADS=str(threads), OPENBLAS_NUM_THREADS="2")
    # The pure Python implementation avoids compiling jieba_fast on Windows and macOS.
    import jieba.posseg
    sys.modules["jieba_fast"] = jieba
    sys.modules["jieba_fast.posseg"] = jieba.posseg
    import torch
    from text import chinese2
    from TTS_infer_pack.TTS import TTS, TTS_Config

    torch.set_num_threads(threads)
    torch.set_num_interop_threads(1)
    original = chinese2.g2p

    def pronounce_name(text):
        phones, counts = original(text)
        for index in range(1, len(text)):
            if text[index-1:index+1] == "鲸鲸":
                last = sum(counts[:index+1]) - 1
                if phones[last] == "ing5":
                    phones[last] = "ing1"
        return phones, counts

    chinese2.g2p = pronounce_name
    return TTS(TTS_Config({"custom": {
        "device": "cpu", "is_half": False, "version": "v2",
        "cnhuhbert_base_path": str(weights / "chinese-hubert-base"), "bert_base_path": str(bert),
        "t2s_weights_path": str(base / "s1bert25hz-5kh-longer-epoch=12-step=369668.ckpt"),
        "vits_weights_path": str(base / "s2G2333k.pth"),
    }}))


def render(engine, home, text):
    import numpy as np
    rate, signal = next(engine.run({
        "text": text, "text_lang": "all_zh", "ref_audio_path": str(home / "reference.wav"),
        "prompt_text": "嗨 你想和他拍照留个念吗我可以帮你哦", "prompt_lang": "all_zh",
        "text_split_method": "cut0", "top_k": 5, "top_p": 0.9, "temperature": 0.62,
        "seed": 3231, "speed_factor": 1.0, "batch_size": 1, "parallel_infer": False,
    }))
    signal = np.asarray(signal, dtype=float)
    if rate != 32000 or not 0.4 <= len(signal) / rate <= 24 or (abs(signal) > 360).sum() < 0.2 * rate:
        raise ValueError("Unusable speech")
    signal *= min(2.43, 26000 / abs(signal).max())
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", ""))
        wav.writeframes(signal.astype("<i2").tobytes())
    return output.getvalue()


if __name__ == "__main__":
    channel = sys.stdout.buffer
    sys.stdout = sys.stderr
    home = Path(sys.argv[1]).resolve()
    engine = load(home)
    for line in sys.stdin.buffer:
        text = line.decode("utf-8").strip()
        if not 1 <= len(text) <= 64:
            raise ValueError("Expected a short sentence")
        channel.write(base64.b64encode(render(engine, home, text)) + b"\n")
        channel.flush()
