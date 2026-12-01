#!/usr/bin/env python3
"""Studio digital-human providers, avatar library and reproducible job metadata."""

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
MAX_SCRIPT_CHARS = 1200
MAX_AVATAR_BYTES = 8 * 1024 * 1024
AVATAR_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
VOICES = ["zh-CN-XiaoxiaoNeural", "zh-CN-YunxiNeural",
          "zh-CN-XiaoyiNeural", "en-US-AriaNeural"]
SHAPES = ["16:9", "9:16", "1:1", "portrait", "circle", "wide"]
UI_SHAPES = ["16:9", "9:16", "1:1"]
MODELS = {"mock": ["mock-v1"], "livetalking": ["wav2lip", "musetalk"],
          "sadtalker": ["sadtalker-256", "sadtalker-512"]}
SADTALKER_DEFAULT_HOME = "~/.xmedia/engines/SadTalker"
SADTALKER_DEFAULT_PYTHON = "~/.xmedia/engines/sadtalker-venv/bin/python"
PIPER_DEFAULT_VOICES_DIR = "~/.xmedia/engines/piper-voices"
BUILTIN_AVATARS = [
    {"id": "presenter-01", "name": "主讲人 01", "color": "#6d8bff"},
    {"id": "presenter-02", "name": "主讲人 02", "color": "#3ecf8e"},
    {"id": "presenter-03", "name": "主讲人 03", "color": "#ff8fab"},
]


def mock_allowed():
    return os.environ.get("XMEDIA_DIGITAL_HUMAN_ALLOW_MOCK", "").strip().lower() in {
        "1", "true", "yes", "on"}


def catalog(project_root):
    providers = ["sadtalker"]
    # LiveTalking 仅在真实配置时显示，避免不可用的死选项（需要外部
    # GPU 服务 + WebRTC + Playwright 浏览器内核，属可选实时能力）。
    if livetalking_url():
        providers.append("livetalking")
    if mock_allowed():
        providers.append("mock")
    livetalking_ids = sorted(livetalking_avatar_map())
    real_avatar_ids = set(livetalking_ids if livetalking_url() else [])
    avatar_ids = None if mock_allowed() else real_avatar_ids
    sadtalker_voices = piper_voices()
    return {"providers": providers, "voices": VOICES,
            "provider_voices": {"livetalking": VOICES, "mock": VOICES,
                                "sadtalker": sadtalker_voices},
            "allow_mock": mock_allowed(),
            "shapes": UI_SHAPES, "models": MODELS,
            "sadtalker_configured": sadtalker_ready(),
            "sadtalker_voices": sadtalker_voices,
            "livetalking_configured": bool(livetalking_url()),
            "livetalking_avatar_configured": bool(livetalking_ids),
            "livetalking_avatar_ids": livetalking_ids,
            "avatars": list_avatars(project_root, avatar_ids)}


def sadtalker_home():
    return os.path.expanduser(os.environ.get(
        "XMEDIA_SADTALKER_HOME", SADTALKER_DEFAULT_HOME))


def sadtalker_python():
    return os.path.expanduser(os.environ.get(
        "XMEDIA_SADTALKER_PYTHON", SADTALKER_DEFAULT_PYTHON))


def sadtalker_ready():
    return (os.path.isfile(os.path.join(sadtalker_home(), "inference.py"))
            and os.path.isfile(sadtalker_python()))


def piper_bin():
    default = os.path.join(os.path.dirname(sadtalker_python()), "piper")
    return os.path.expanduser(os.environ.get("XMEDIA_PIPER_BIN", default))


def piper_voices_dir():
    return os.path.expanduser(os.environ.get(
        "XMEDIA_PIPER_VOICES_DIR", PIPER_DEFAULT_VOICES_DIR))


def piper_voices():
    vdir = piper_voices_dir()
    if not os.path.isdir(vdir):
        return []
    return sorted(f[:-len(".onnx")] for f in os.listdir(vdir)
                  if f.endswith(".onnx"))


def livetalking_url():
    return os.environ.get("XMEDIA_LIVETALKING_URL", "").strip().rstrip("/")


def livetalking_avatar_map():
    raw = os.environ.get("XMEDIA_LIVETALKING_AVATARS", "").strip()
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError("XMEDIA_LIVETALKING_AVATARS 必须是 JSON 对象") from exc
    if not isinstance(value, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and v.strip()
            for k, v in value.items()):
        raise ValueError("XMEDIA_LIVETALKING_AVATARS 必须是 Studio ID → LiveTalking ID 映射")
    return {k: v.strip() for k, v in value.items()}


def avatar_dir(project_root):
    return os.path.join(project_root, "assets", "digital-human", "avatars")


def list_avatars(project_root, allowed_ids=None):
    avatars = [dict(a) for a in BUILTIN_AVATARS
               if allowed_ids is None or a["id"] in allowed_ids]
    root = avatar_dir(project_root)
    if os.path.isdir(root):
        for name in sorted(os.listdir(root)):
            stem, ext = os.path.splitext(name)
            aid = "local-" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:12]
            if ext.lower() not in AVATAR_EXTS:
                continue
            if allowed_ids is not None and aid not in allowed_ids:
                continue
            if any(a["id"] == aid for a in avatars):
                continue
            avatars.append({"id": aid, "name": stem, "color": "#8b9bb4",
                            "file": name})
    return avatars


def avatar_file(project_root, avatar_id):
    if not re.fullmatch(r"local-[0-9a-f]{12}", avatar_id or ""):
        raise ValueError("未知人物素材")
    root = os.path.realpath(avatar_dir(project_root))
    for avatar in list_avatars(project_root):
        if avatar["id"] != avatar_id:
            continue
        full = os.path.realpath(os.path.join(root, avatar["file"]))
        if full.startswith(root + os.sep) and os.path.isfile(full):
            return full
    raise ValueError("人物素材不存在")


def save_avatar(project_root, name, data_url):
    match = re.fullmatch(r"data:(image/(?:png|jpeg|webp));base64,(.+)",
                         str(data_url or ""), re.S)
    if not match:
        raise ValueError("人物图片须为 PNG / JPG / WebP")
    try:
        data = base64.b64decode(match.group(2), validate=True)
    except ValueError as exc:
        raise ValueError("人物图片编码无效") from exc
    if not data or len(data) > MAX_AVATAR_BYTES:
        raise ValueError("人物图片须小于 8MB")
    ext = {"image/png": ".png", "image/jpeg": ".jpg",
           "image/webp": ".webp"}[match.group(1)]
    safe = re.sub(r"[^\w.-]+", "-", str(name or "avatar")).strip(".-")[:48]
    safe = safe or "avatar"
    directory = avatar_dir(project_root)
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, safe + ext)
    with open(path, "wb") as fh:
        fh.write(data)
    avatars = list_avatars(project_root)
    avatar_id = "local-" + hashlib.sha256(os.path.basename(path).encode("utf-8")).hexdigest()[:12]
    uploaded = next(avatar for avatar in avatars if avatar["id"] == avatar_id)
    return {"avatars": avatars, "uploaded": uploaded}


def normalize_options(opts, project_root):
    opts = opts if isinstance(opts, dict) else {}
    script = str(opts.get("script") or "").strip()
    if not script:
        raise ValueError("请填写数字人台词 Script")
    if len(script) > MAX_SCRIPT_CHARS:
        raise ValueError(f"台词不能超过 {MAX_SCRIPT_CHARS} 字")
    provider = str(opts.get("provider") or "").strip()
    if not provider:
        raise ValueError("请选择数字人 Provider")
    if provider not in MODELS:
        raise ValueError("不支持的数字人 Provider")
    if provider == "mock" and not mock_allowed():
        raise ValueError("Mock 仅用于自动化测试，不能作为真实数字人生成")
    avatar_id = str(opts.get("avatar_id") or BUILTIN_AVATARS[0]["id"])
    if avatar_id.startswith("local-"):
        avatar_file(project_root, avatar_id)
    elif avatar_id not in {a["id"] for a in BUILTIN_AVATARS}:
        raise ValueError("未知人物 Avatar")
    if provider == "sadtalker":
        if not avatar_id.startswith("local-"):
            raise ValueError("SadTalker 需要上传一张正面清晰的人物照片"
                             "（内置卡片是色块占位，无人脸）")
        voices = piper_voices()
        voice = str(opts.get("voice") or (voices[0] if voices else ""))
        if voice not in voices:
            raise ValueError("未找到 Piper 本地音色「" + (voice or "空") +
                             "」。已安装音色：" + ("、".join(voices) or "（无）"))
    else:
        voice = str(opts.get("voice") or VOICES[0])
        if voice not in VOICES:
            raise ValueError("不支持的声音 Voice")
    shape = str(opts.get("shape") or "16:9")
    if shape not in SHAPES:
        raise ValueError("不支持的人物形状 Shape")
    model = str(opts.get("model") or MODELS[provider][0])
    if model not in MODELS[provider]:
        raise ValueError("人物模型 Model 与 Provider 不匹配")
    dimensions = {"16:9": (1920, 1080), "wide": (1920, 1080),
                  "9:16": (1080, 1920), "portrait": (1080, 1920),
                  "1:1": (1080, 1080), "circle": (1080, 1080)}
    width, height = dimensions[shape]
    normalized = {"provider": provider, "avatar_id": avatar_id, "script": script,
                  "voice": voice, "shape": shape, "model": model,
                  "width": width, "height": height}
    if provider == "livetalking":
        avatar = livetalking_avatar_map().get(avatar_id)
        if not avatar:
            raise ValueError("请配置 XMEDIA_LIVETALKING_AVATARS，将 Studio 人物映射到 "
                             "LiveTalking data/avatars 下的目录 ID")
        normalized["livetalking_avatar"] = avatar
    return normalized


def cache_key(opts):
    payload = json.dumps(opts, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:20]


def probe_duration(path):
    try:
        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nokey=1:noprint_wrappers=1", path],
            capture_output=True, text=True, timeout=30, env=_ff_env())
        duration = float(proc.stdout.strip() or 0)
        if duration > 0:
            return round(duration, 3)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    raise RuntimeError("数字人产物时长无效")


def _ff_env():
    env = os.environ.copy()
    env.pop("LD_LIBRARY_PATH", None)
    return env


def _piper_env():
    """Piper 二进制依赖 GLIBCXX_3.4.26；托管运行时自带的 libstdc++ 过旧，
    预加载系统 libstdc++ 修复（Ubuntu 22.04 默认满足）。"""
    env = _ff_env()
    syslib = "/usr/lib/x86_64-linux-gnu/libstdc++.so.6"
    if os.path.isfile(syslib):
        env["LD_PRELOAD"] = syslib
    return env


def _fit_video_aspect(video, width, height, progress):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("数字人画幅适配需要 ffmpeg，请先运行 xmedia doctor")
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "json", video],
        capture_output=True, text=True, timeout=30, env=_ff_env())
    try:
        stream = json.loads(probe.stdout)["streams"][0]
        source_w, source_h = int(stream["width"]), int(stream["height"])
    except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError):
        raise RuntimeError("数字人产物画面尺寸无效") from None
    if abs(source_w / source_h - width / height) < 0.001:
        return
    progress(90, "适配目标画幅并保留完整人物")
    fd, fitted = tempfile.mkstemp(prefix=".hf-human-", suffix=".fit.mp4",
                                  dir=os.path.dirname(video))
    os.close(fd)
    filters = (f"scale={width}:{height}:force_original_aspect_ratio=decrease:"
               f"force_divisible_by=2,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:"
               "color=black,setsar=1")
    proc = subprocess.run(
        [ffmpeg, "-v", "error", "-y", "-i", video, "-vf", filters,
         "-map", "0:v:0", "-map", "0:a?", "-c:v", "libx264", "-preset",
         "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "copy",
         "-movflags", "+faststart", fitted],
        capture_output=True, text=True, timeout=180, env=_ff_env())
    if proc.returncode != 0:
        if os.path.exists(fitted):
            os.unlink(fitted)
        raise RuntimeError("数字人画幅适配失败：" + proc.stderr.strip()[-400:])
    os.replace(fitted, video)


def generate_mock(opts, project_root, progress):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("Mock 数字人需要 ffmpeg，请先安装或运行 xmedia doctor")
    duration = max(2.0, min(30.0, len(opts["script"]) / 5.0 + 0.8))
    duration = round(duration, 3)
    out_dir = os.path.join(project_root, "assets", "digital-human")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, cache_key(opts) + ".mp4")
    w, h = opts["width"], opts["height"]
    unit = min(w, h)
    head = max(80, int(unit * 0.22))
    cx = w // 2
    progress(12, "准备数字人画面")
    filters = [
        f"color=c=0x101827:s={w}x{h}:r=30:d={duration}",
        f"drawbox=x=0:y=0:w={w}:h={h}:color=0x18253c:t=fill",
        f"drawbox=x={cx-head//2}:y={int(h*.18)}:w={head}:h={head}:"
        "color=0x6d8bff:t=fill",
        f"drawbox=x={int(w*.22)}:y={int(h*.48)}:w={int(w*.56)}:"
        f"h={int(h*.42)}:color=0x3ecf8e:t=fill",
    ]
    font = "/System/Library/Fonts/PingFang.ttc"
    text_path = None
    try:
        if os.path.isfile(font):
            fd, text_path = tempfile.mkstemp(prefix="hf-human-", suffix=".txt")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(opts["script"])
            filters.append(
                f"drawtext=fontfile='{font}':textfile='{text_path}':"
                f"fontsize={max(24, int(unit*.038))}:fontcolor=white:"
                f"x=(w-text_w)/2:y=h*0.94-text_h:line_spacing=10")
        filters.append("format=yuv420p")
        proc = subprocess.run(
            [ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
             ",".join(filters), "-t", str(duration), "-c:v", "libx264",
             "-preset", "veryfast", "-crf", "23", "-movflags", "+faststart",
             "-an", out], capture_output=True, text=True, timeout=180,
            env=_ff_env())
    finally:
        if text_path and os.path.exists(text_path):
            os.unlink(text_path)
    if proc.returncode != 0:
        raise RuntimeError("Mock 数字人合成失败：" + proc.stderr.strip()[-400:])
    return out, probe_duration(out)


def generate_livetalking(opts, project_root, progress):
    endpoint = livetalking_url()
    if not endpoint:
        raise RuntimeError("未配置 LiveTalking：请设置 XMEDIA_LIVETALKING_URL")
    node = shutil.which("node")
    helper = os.path.join(TOOLS_DIR, "hf_livetalking_session.mjs")
    if not node or not os.path.isfile(helper):
        raise RuntimeError("LiveTalking 适配需要 node 与 Playwright 浏览器")
    out_dir = os.path.join(project_root, "assets", "digital-human")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, cache_key(opts) + ".mp4")
    progress(8, "连接 LiveTalking 并建立 WebRTC 会话")
    cmd = [node, helper, "--endpoint", endpoint, "--out", out,
           "--script", opts["script"], "--voice", opts["voice"],
           "--avatar", opts["livetalking_avatar"]]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900,
                          env=_ff_env())
    if proc.returncode != 0 or not os.path.isfile(out):
        raise RuntimeError("LiveTalking 生成失败：" +
                           (proc.stderr or proc.stdout).strip()[-500:])
    return out, probe_duration(out)


def generate_sadtalker(opts, project_root, progress):
    home = sadtalker_home()
    engine_py = sadtalker_python()
    if not (os.path.isfile(os.path.join(home, "inference.py"))
            and os.path.isfile(engine_py)):
        raise RuntimeError(
            "未部署 SadTalker：请将仓库克隆到 ~/.xmedia/engines/SadTalker，"
            "并创建 sadtalker-venv 虚拟环境（torch + requirements）")
    voice_path = os.path.join(piper_voices_dir(), opts["voice"] + ".onnx")
    if not os.path.isfile(voice_path):
        raise RuntimeError("未找到 Piper 音色文件：" + opts["voice"])
    out_dir = os.path.join(project_root, "assets", "digital-human")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, cache_key(opts) + ".mp4")
    avatar_path = avatar_file(project_root, opts["avatar_id"])
    with tempfile.TemporaryDirectory(prefix="sadtalker-") as tmp:
        wav = os.path.join(tmp, "speech.wav")
        progress(10, "Piper 本地合成语音")
        tts = subprocess.run(
            [piper_bin(), "--model", voice_path, "--output_file", wav],
            input=opts["script"].encode("utf-8"), capture_output=True,
            timeout=300, env=_piper_env())
        if tts.returncode != 0 or not os.path.isfile(wav):
            detail = (tts.stderr or tts.stdout or b"").decode("utf-8", "replace")
            raise RuntimeError("Piper 语音合成失败：" + detail.strip()[-500:])
        progress(30, "SadTalker 单图口型生成（离线推理，需数分钟）")
        size = 512 if str(opts.get("model", "")).endswith("512") else 256
        rdir = os.path.join(tmp, "results")
        cmd = [engine_py, os.path.join(home, "inference.py"),
               "--driven_audio", wav, "--source_image", avatar_path,
               "--checkpoint_dir", os.path.join(home, "checkpoints"),
               "--result_dir", rdir, "--size", str(size),
               "--enhancer", "gfpgan", "--preprocess", "crop"]
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=3600, cwd=home, env=_ff_env())
        latest, got = 0.0, None
        if os.path.isdir(rdir):
            for name in os.listdir(rdir):
                if name.endswith(".mp4"):
                    path = os.path.join(rdir, name)
                    if os.path.getmtime(path) > latest:
                        latest, got = os.path.getmtime(path), path
        if not got:
            raise RuntimeError("SadTalker 生成失败："
                               + (proc.stderr or proc.stdout or "").strip()[-500:])
        shutil.move(got, out)
    progress(90, "口型视频已生成")
    return out, probe_duration(out)


def generate(opts, project_root, progress=lambda _p, _s: None):
    opts = normalize_options(opts, project_root)
    out_dir = os.path.join(project_root, "assets", "digital-human")
    cached = os.path.join(out_dir, cache_key(opts) + ".mp4")
    if os.path.isfile(cached) and os.path.getsize(cached) > 0:
        _fit_video_aspect(cached, opts["width"], opts["height"], progress)
        progress(100, "已命中本地生成缓存")
        return opts, cached, probe_duration(cached), True
    progress(5, "初始化数字人任务")
    if opts["provider"] == "mock":
        out, duration = generate_mock(opts, project_root, progress)
    elif opts["provider"] == "sadtalker":
        out, duration = generate_sadtalker(opts, project_root, progress)
    else:
        out, duration = generate_livetalking(opts, project_root, progress)
    _fit_video_aspect(out, opts["width"], opts["height"], progress)
    duration = probe_duration(out)
    progress(100, "数字人视频已生成")
    rel = os.path.relpath(out, project_root).replace(os.sep, "/")
    return opts, rel, duration, False
