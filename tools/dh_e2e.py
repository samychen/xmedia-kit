#!/usr/bin/env python3
"""数字人（SadTalker + Piper）端到端验证：上传照片 → 本地 TTS → 口型推理 → mp4。

用法: python3 tools/dh_e2e.py          （需先完成 tools/dh_setup.sh 部署）
"""
import base64
import json
import os
import subprocess

TOOLS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools")
sys_path = os.path.dirname(TOOLS)
import sys  # noqa: E402

sys.path.insert(0, TOOLS)
import hf_digital_human as dh  # noqa: E402

SOURCE_IMG = os.path.expanduser(
    os.environ.get("XMEDIA_SADTALKER_HOME", "~/.xmedia/engines/SadTalker")
    + "/examples/source_image/full3.png")

tmp = "/tmp/dh-e2e-fixed"
os.makedirs(tmp, exist_ok=True)
with open(SOURCE_IMG, "rb") as fh:
    img = fh.read()
data_url = "data:image/png;base64," + base64.b64encode(img).decode("ascii")
dh.save_avatar(tmp, "样例人物", data_url)
avatar_id = dh.list_avatars(tmp)[-1]["id"]  # 上传的照片排在内置卡之后
assert avatar_id.startswith("local-"), "上传人物未落盘"
print("avatar:", avatar_id, flush=True)

opts = {"provider": "sadtalker", "avatar_id": avatar_id,
        "script": "你好，欢迎了解我们的产品。接下来，我会用一分钟为你介绍它的核心功能。",
        "voice": "zh_CN-huayan-medium", "shape": "9:16", "model": "sadtalker-256"}


def progress(p, s):
    print(f"[{p:3d}%] {s}", flush=True)


normalized, rel, duration, cached = dh.generate(opts, tmp, progress)
out = os.path.join(tmp, rel)
print("output:", out, "| duration:", round(duration, 2), "s | cached:", cached,
      flush=True)
probe = subprocess.run(
    ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", out],
    check=True, capture_output=True, text=True, timeout=30,
    env=dh._ff_env())
info = json.loads(probe.stdout)
video = next(s for s in info["streams"] if s["codec_type"] == "video")
audio = next(s for s in info["streams"] if s["codec_type"] == "audio")
print("video:", video["codec_name"], f"{video['width']}x{video['height']}",
      video.get("avg_frame_rate"), "| audio:", audio["codec_name"],
      audio.get("sample_rate"), flush=True)
assert audio and duration > 1, "音轨缺失或时长异常"
print("E2E SAMPLE OK:", out)
