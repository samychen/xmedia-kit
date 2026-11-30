#!/usr/bin/env python3
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"
FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
NODE = shutil.which("node")


def run(args):
    proc = subprocess.run(args, capture_output=True, text=True, timeout=180)
    if proc.returncode:
        raise AssertionError(
            f"command failed ({proc.returncode}): {' '.join(map(str, args))}\n"
            f"{proc.stdout[-1000:]}\n{proc.stderr[-2000:]}")
    return proc


def frame_stats(video, time_sec):
    raw = subprocess.run([
        FFPROBE, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height", "-of", "json", str(video),
    ], check=True, capture_output=True, text=True)
    stream = json.loads(raw.stdout)["streams"][0]
    proc = subprocess.run([
        FFMPEG, "-v", "error", "-ss", str(time_sec), "-i", str(video),
        "-frames:v", "1", "-vf", "scale=64:36", "-pix_fmt", "rgb24",
        "-f", "rawvideo", "-",
    ], check=True, capture_output=True, timeout=30)
    return list(proc.stdout)


def main():
    if not (FFMPEG and FFPROBE and NODE):
        print("hf_pw_bake_smoke: skipped (ffmpeg/ffprobe/node required)")
        return
    if not (TOOLS / "web/node_modules/playwright-core/index.js").exists():
        print("hf_pw_bake_smoke: skipped (playwright-core required)")
        return

    with tempfile.TemporaryDirectory(prefix="hf_pw_bake_") as tmp_name:
        tmp = Path(tmp_name)
        clip = tmp / "clip.mp4"
        run([
            FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i",
            "testsrc=duration=1.2:size=320x180:rate=10",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1.2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-shortest", str(clip),
        ])
        spec = {
            "composition": {"id": "pw-fallback", "width": 320, "height": 180,
                            "fps": 10},
            "sfx": {"enabled": False},
            "scenes": [
                {"type": "title", "title": "First", "bg": "#e03030",
                 "duration": 1.2, "animation": "none", "transition": "none"},
                {"type": "html", "html": "", "css": "", "bg": "#000000",
                 "duration": 1.2, "animation": "none", "transition": "none",
                 "video": "clip.mp4", "video_from": 0.1},
            ],
        }
        spec_path = tmp / "spec.json"
        contract = tmp / "contract.html"
        output = tmp / "output.mp4"
        spec_path.write_text(json.dumps(spec), encoding="utf-8")
        run([sys.executable, str(TOOLS / "hf_compose.py"), str(spec_path),
             "-o", str(contract)])
        run([
            NODE, str(TOOLS / "hf_pw_bake.mjs"), "--url", contract.as_uri(),
            "--out", str(output), "--seconds", "2.4", "--fps", "10",
            "--width", "320", "--height", "180",
        ])

        probe = json.loads(run([
            FFPROBE, "-v", "error", "-show_streams", "-show_format",
            "-of", "json", str(output),
        ]).stdout)
        streams = probe["streams"]
        failures = []
        audio = next((s for s in streams if s["codec_type"] == "audio"), None)
        if audio is None:
            failures.append("导出缺少视频源音轨")
        else:
            volume = run([
                FFMPEG, "-hide_banner", "-i", str(output), "-vn",
                "-af", "volumedetect", "-f", "null", "-",
            ]).stderr
            mean = next((line.strip() for line in volume.splitlines()
                         if "mean_volume:" in line), "")
            if "mean_volume: -inf dB" in mean or not mean:
                failures.append("导出音轨为静音或无法检测音量")

        first = frame_stats(output, 0.6)
        second = frame_stats(output, 1.8)
        mean_diff = sum(abs(a - b) for a, b in zip(first, second)) / len(first)
        second_mean = sum(second) / len(second)
        if second_mean < 8:
            failures.append(f"视频场景为全黑画面（均值 {second_mean:.2f}）")
        if mean_diff < 10:
            failures.append(f"场景未切换或画面相同（帧差 {mean_diff:.2f}）")

        html_sha = hashlib.sha256(contract.read_bytes()).hexdigest()
        comment = probe["format"].get("tags", {}).get("comment", "")
        if html_sha not in comment:
            failures.append("导出缺少契约 HTML SHA256 来源元数据")
        if failures:
            raise AssertionError("；".join(failures))
        print("hf_pw_bake_smoke: ALL PASS")


if __name__ == "__main__":
    main()
