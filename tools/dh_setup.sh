#!/usr/bin/env bash
# =====================================================================
# xmedia-kit 数字人（SadTalker + Piper）一键部署
#
# 用法:
#   bash tools/dh_setup.sh              # 默认: CPU 版 torch（全平台通用）
#   bash tools/dh_setup.sh --with-cuda  # Linux + NVIDIA: 安装 CUDA 版 torch
#
# 幂等: 每个阶段检测已完成项并跳过，可反复运行、断网续跑。
# 环境变量:
#   XMEDIA_DH_MIRROR=auto|aliyun|tuna|direct   PyPI 镜像（默认 auto 探测）
#   XMEDIA_DH_HF=https://hf-mirror.com         HuggingFace 镜像
#   XMEDIA_DH_ENGINES=~/.xmedia/engines        引擎根目录
# =====================================================================
set -uo pipefail

ENGINES="${XMEDIA_DH_ENGINES:-$HOME/.xmedia/engines}"
ST="$ENGINES/SadTalker"
VENV="$ENGINES/sadtalker-venv"
WHEELS="$ENGINES/wheels"
VOICES="$ENGINES/piper-voices"
HF="${XMEDIA_DH_HF:-https://hf-mirror.com}"
UA="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
LOG="$ENGINES/dh_setup.log"
OS_NAME="$(uname -s)"
CUDA=0
[ "${1:-}" = "--with-cuda" ] && CUDA=1

mkdir -p "$ENGINES" "$WHEELS" "$VOICES"
: > "$LOG"

step() { echo "[$(date +%H:%M:%S)] $*"; }
die()  { echo "✗ $*"; exit 1; }

# ---------- 平台兼容助手（macOS BSD 工具链） ----------
file_size() { stat -c %s "$1" 2>/dev/null || stat -f %z "$1" 2>/dev/null || echo 0; }
sha_of() {  # sha_of <file> → hex（GNU sha256sum / BSD shasum 均可）
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  else
    shasum -a 256 "$1" | awk '{print $1}'
  fi
}

# ---------- 通用下载: 续传 + 每轮 sha 校验 + 失败重试 ----------
dl() { # dl <url> <out> [sha256]
  local url=$1 out=$2 sha=${3:-} i size
  for i in $(seq 1 12); do
    curl -sSL --fail -A "$UA" -C - --max-time 300 -o "$out" "$url" 2>>"$LOG"
    size=$(file_size "$out")
    if [ "$size" -gt 0 ] && { [ -z "$sha" ] || [ "$(sha_of "$out")" = "$sha" ]; }; then
      return 0
    fi
    [ "$size" -lt 10000 ] && : > "$out"   # 错误页截断；大文件保留续传
    sleep 8
  done
  return 1
}

# 可选资源（可回退/可跳过）：少重试，失败不阻塞部署
dl_opt() { # dl_opt <url> <out> [min_bytes]
  local url=$1 out=$2 min=${3:-10000} i
  for i in 1 2 3; do
    curl -sSL --fail -A "$UA" -C - --max-time 180 -o "$out" "$url" 2>>"$LOG"
    [ "$(file_size "$out")" -ge "$min" ] && return 0
    : > "$out"
    sleep 3
  done
  return 1
}

# ---------- PyPI 镜像选择 ----------
MIRROR="${XMEDIA_DH_MIRROR:-auto}"
pick_mirror() {
  case "$MIRROR" in
    aliyun|tuna|direct) ;;
    *) # auto: 探测最快可用
      MIRROR=direct
      for c in "https://pypi.tuna.tsinghua.edu.cn/simple" \
               "https://mirrors.aliyun.com/pypi/simple" ; do
        curl -sS --fail -A "$UA" -o /dev/null --max-time 8 "$c/pip/" 2>/dev/null \
          && { MIRROR="$c"; break; }
      done ;;
  esac
  case "$MIRROR" in
    aliyun) PIP_INDEX="https://mirrors.aliyun.com/pypi/simple" ;;
    tuna)   PIP_INDEX="https://pypi.tuna.tsinghua.edu.cn/simple" ;;
    *)      PIP_INDEX="" ;;
  esac
  [ -n "$PIP_INDEX" ] && PIP_FLAG="-i $PIP_INDEX" || PIP_FLAG=""
}
pick_mirror

# ============================================================
echo "===[1/7] SadTalker 引擎 ==="
# git clone 优先；失败（本机 url.insteadOf 改写、代理不通、GitHub 直连超时）
# 时回退到 tarball 多镜像 —— 实测 macOS 上 clone 常直接失败。
fetch_sadtalker() {
  local u
  local urls=(
    "https://gh-proxy.com/https://github.com/OpenTalker/SadTalker/archive/refs/heads/main.tar.gz"
    "https://ghfast.top/https://github.com/OpenTalker/SadTalker/archive/refs/heads/main.tar.gz"
    "https://codeload.github.com/OpenTalker/SadTalker/tar.gz/refs/heads/main"
  )
  if git clone --depth 1 https://github.com/OpenTalker/SadTalker.git "$ST" 2>>"$LOG"; then
    return 0
  fi
  rm -rf "$ST"; mkdir -p "$ST"
  for u in "${urls[@]}"; do
    step "git 不可用，改用 tarball: ${u%%/tar.gz*}"
    if curl -sSL --fail -A "$UA" --max-time 300 -o /tmp/sadtalker-dh.tar.gz "$u" 2>>"$LOG" \
       && tar xzf /tmp/sadtalker-dh.tar.gz -C "$ST" --strip-components=1 2>>"$LOG" \
       && [ -f "$ST/inference.py" ]; then
      return 0
    fi
    sleep 3
  done
  return 1
}
if [ -f "$ST/inference.py" ]; then
  step "已有 $(basename "$ST")，跳过克隆"
else
  fetch_sadtalker || die "获取 SadTalker 源码失败（git 与三个 tarball 镜像均不可用，见 $LOG）"
fi

echo "===[2/7] Python 虚拟环境 ==="
PY="$VENV/bin/python3"
VP="$VENV/bin/pip3"
if [ ! -x "$PY" ]; then
  python3 -m venv "$VENV" 2>/dev/null || python3 -m venv --without-pip "$VENV"
fi
if [ ! -x "$VP" ]; then
  "$PY" -m ensurepip --upgrade >/dev/null 2>&1 || {
    curl -sS --fail -o "$WHEELS/get-pip.py" https://bootstrap.pypa.io/get-pip.py \
      && "$PY" "$WHEELS/get-pip.py" -q
  }
fi
"$PY" -c "import sys; assert sys.version_info[:2] >= (3, 9)" || die "需要 Python ≥ 3.9"
step "venv 就绪（$(python3 --version 2>/dev/null || $PY --version 2>&1)）"

echo "===[3/7] 依赖安装（torch + 推理栈）==="
"$PY" -c "import torch" 2>/dev/null || {
  if [ "$OS_NAME" = "Linux" ] && [ "$CUDA" = "0" ]; then
    # CPU 通用版: 小体积、无 nvidia 依赖；CUDA 用 --with-cuda
    dl "https://download.pytorch.org/whl/cpu/torch-2.5.1%2Bcpu-cp312-cp312-linux_x86_64.whl" \
       "$WHEELS/torch-2.5.1+cpu-cp312-cp312-linux_x86_64.whl" \
       "4856f9d6925121d13c2df07aa7580b767f449dfe71ae5acde9c27535d5da4840" \
      && $VP install --no-deps "$WHEELS/torch-2.5.1+cpu-cp312-cp312-linux_x86_64.whl"
  fi
  "$PY" -c "import torch" 2>/dev/null || {
    if [ "$OS_NAME" = "Linux" ] && [ "$CUDA" = "0" ]; then
      $VP install --timeout 30 --retries 20 --no-deps torch torchvision \
        --index-url https://download.pytorch.org/whl/cpu
    else
      $VP install --timeout 30 --retries 20 torch torchvision numpy $PIP_FLAG
    fi
  }
  $VP install --timeout 30 --retries 20 "sympy==1.13.1" networkx jinja2 \
    filelock fsspec typing-extensions mpmath markupsafe numpy $PIP_FLAG 2>>"$LOG" || true
}
$VP install --timeout 30 --retries 20 scipy librosa face-alignment imageio \
  imageio-ffmpeg resampy pydub kornia yacs pyyaml joblib scikit-image numba \
  tqdm av safetensors opencv-python-headless addict future lmdb yapf \
  $PIP_FLAG 2>>"$LOG" || true
# 引擎三包无依赖安装（避免 pip 在 numpy 版本冲突下回溯到旧版源码构建）
$VP install --timeout 30 --retries 20 --no-deps gfpgan facexlib basicsr \
  $PIP_FLAG 2>>"$LOG" || true
# Piper: Linux 用独立二进制（见 [6/7]），其余平台装 pip 包
if [ "$OS_NAME" != "Linux" ]; then
  $VP install --timeout 30 --retries 20 piper-tts $PIP_FLAG 2>>"$LOG" || true
fi

echo "===[4/7] numpy2 / torchvision / imageio 兼容补丁 ==="
SP=$(ls -d "$VENV/lib/python3"*/site-packages 2>/dev/null | head -1)
[ -n "$SP" ] || die "找不到 site-packages"
# 全部用 Python 打补丁：BSD sed 不支持 \b 词边界，且 `sed -i` 在 macOS 上会把
# 脚本参数当备份后缀吞掉 —— 实测补丁静默不生效，推理阶段才炸 np.float。
"$PY" - "$ST" "$SP" <<'PYEOF_PATCH'
import pathlib, re, sys

st, sp = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
changed = []

def patch(path, fn, label):
    try:
        if not path.is_file():
            return
        src = path.read_text(encoding="utf-8", errors="ignore")
        out = fn(src)
        if out != src:
            path.write_text(out, encoding="utf-8")
            changed.append(label)
    except Exception as exc:  # 单文件失败不阻塞其它补丁
        print(f"  ! {label}: {exc}")

# face3d 预处理：numpy 弃用告警 + 标量解包
def p_face3d(s):
    s = s.replace('warnings.filterwarnings("ignore", category=np.VisibleDeprecationWarning)',
                  'warnings.filterwarnings("ignore")')
    s = s.replace('float((t[0] - w0/2)*s)', 'float(np.ravel((t[0] - w0/2)*s)[0])')
    s = s.replace('float((h0/2 - t[1])*s)', 'float(np.ravel((h0/2 - t[1])*s)[0])')
    return re.sub(r'^(\s*)return t, s$', r'\1return np.ravel(t), s', s, flags=re.M)
patch(st / 'src/face3d/util/preprocess.py', p_face3d, 'face3d/preprocess')

def p_utils(s):
    return re.sub(
        r'trans_params = np\.array\(\[float\(item\) for item in np\.hsplit\(trans_params, 5\)\]\)\.astype\(np\.float32\)',
        'trans_params = np.ravel(trans_params).astype(np.float32)', s)
patch(st / 'src/utils/preprocess.py', p_utils, 'utils/preprocess')

# numpy 2.x 移除的别名（SadTalker 源码 + facexlib 引擎包）
alias = re.compile(r'np\.(float|int|bool|object|str)\b(?![\w])')
repl = {'float': 'float', 'int': 'np.int64', 'bool': 'bool',
        'object': 'object', 'str': 'str'}
def p_alias(s):
    return alias.sub(lambda m: repl[m.group(1)], s)
for f in sorted((st / 'src').rglob('*.py')):
    patch(f, p_alias, str(f.relative_to(st)))
for f in sorted(sp.glob('facexlib/**/*.py')):
    patch(f, p_alias, 'site-packages/' + str(f.relative_to(sp)))

# imageio>=2.37 走 pyav 后端后 mimsave 无默认编码器（None -> TypeError）
def p_animate(s):
    return s.replace('fps=float(25))', 'fps=float(25), codec="libx264")')
patch(st / 'src/facerender/animate.py', p_animate, 'facerender/animate (codec)')

# torchvision>=0.17 移走 functional_tensor
def p_basicsr(s):
    return s.replace('from torchvision.transforms.functional_tensor import rgb_to_grayscale',
                     'from torchvision.transforms.functional import rgb_to_grayscale')
patch(sp / 'basicsr/data/degradations.py', p_basicsr, 'basicsr/degradations')

print('  补丁:', ', '.join(changed) if changed else '均已是最新，无需改动')
PYEOF_PATCH
step "源码补丁完成"

echo "===[5/7] 权重下载（GitHub 主源 + HF 镜像备源）==="
CK="$ST/checkpoints"; GW="$ST/gfpgan/weights"
mkdir -p "$CK" "$GW"
have_size() { [ -f "$1" ] && [ "$(stat -c %s "$1" 2>/dev/null || stat -f %z "$1" 2>/dev/null || echo 0)" -gt "${2:-1000000}" ]; }
# safetensors（HF 镜像最快; sha 已在会话中验证过源）
for f in SadTalker_V0.0.2_256.safetensors SadTalker_V0.0.2_512.safetensors; do
  have_size "$CK/$f" 500000000 && { step "HAVE $f"; continue; }
  dl "$HF/camenduru/SadTalker/resolve/main/new/checkpoints/$f" "$CK/$f" \
    || die "下载 $f 失败"
  step "OK $f ($(du -h "$CK/$f" | cut -f1))"
done
# mappings（HF vinthony 官方仓）
for f in mapping_00109-model.pth.tar mapping_00229-model.pth.tar; do
  have_size "$CK/$f" 100000000 && { step "HAVE $f"; continue; }
  : > "$CK/$f"
  dl "$HF/vinthony/SadTalker/resolve/main/$f" "$CK/$f" || die "下载 $f 失败"
  step "OK $f"
done
# GFPGAN 人脸增强 + facexlib 检测
have_size "$GW/GFPGANv1.4.pth" 300000000 || \
  dl "$HF/nlightcho/gfpgan_v14/resolve/main/GFPGANv1.4.pth" "$GW/GFPGANv1.4.pth" || die "GFPGANv1.4 失败"
have_size "$GW/detection_Resnet50_Final.pth" 90000000 || \
  dl "$HF/camenduru/facexlib/resolve/main/detection_Resnet50_Final.pth" "$GW/detection_Resnet50_Final.pth" || die "detection 失败"
# alignment 是推理必需（缺了 torch.load 报 unexpected EOF）。GitHub releases
# 直连实测会被截断/超时，逐镜像重试并做体积校验。
if ! have_size "$GW/alignment_WFLW_4HG.pth" 100000000; then
  for u in \
    "https://ghfast.top/https://github.com/xinntao/facexlib/releases/download/v0.1.0/alignment_WFLW_4HG.pth" \
    "https://gh-proxy.com/https://github.com/xinntao/facexlib/releases/download/v0.1.0/alignment_WFLW_4HG.pth" \
    "https://github.com/xinntao/facexlib/releases/download/v0.1.0/alignment_WFLW_4HG.pth" ; do
    rm -f "$GW/alignment_WFLW_4HG.pth"
    dl_opt "$u" "$GW/alignment_WFLW_4HG.pth" 100000000 \
      && have_size "$GW/alignment_WFLW_4HG.pth" 100000000 \
      && { step "OK alignment_WFLW_4HG.pth"; break; }
  done
  have_size "$GW/alignment_WFLW_4HG.pth" 100000000 \
    || die "alignment 权重下载失败（三个镜像均不可用）——数字人推理必需"
fi

echo "===[6/7] Piper TTS（独立二进制 + 中文音色）==="
PIPER_BIN="$ENGINES/piper/piper"
if [ "$OS_NAME" = "Linux" ]; then
  PIPER_URL="https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_x86_64.tar.gz"
else
  # macOS/Windows：直接用 [3/7] 装好的 piper-tts（原生 wheel，Apple Silicon
  # 下比 x86 二进制走 Rosetta 更快；GitHub releases 也常被代理规则拖死）
  PIPER_URL=""
fi
if [ -n "$PIPER_URL" ]; then
  # 独立二进制是首选（Linux 未装 pip 包）；下载被墙时回退 pip 版 piper-tts。
  if [ ! -x "$PIPER_BIN" ]; then
    if dl_opt "$PIPER_URL" /tmp/piper-dh.tar.gz 1000000 \
       && tar xzf /tmp/piper-dh.tar.gz -C "$ENGINES/" 2>>"$LOG" && [ -x "$PIPER_BIN" ]; then
      step "Piper 二进制 ✓"
    else
      step "⚠️ Piper 二进制不可用，回退 pip 包 piper-tts"
      $VP install --timeout 30 --retries 20 piper-tts $PIP_FLAG 2>>"$LOG" || true
    fi
  fi
  [ -x "$PIPER_BIN" ] && ln -sf "$PIPER_BIN" "$VENV/bin/piper" 2>/dev/null
else
  PIPER_BIN=""   # macOS/Windows: digital_human 回退 python -m piper
fi
VOICE_F="$VOICES/zh_CN-huayan-medium.onnx"
have_size "$VOICE_F" 50000000 || dl "$HF/rhasspy/piper-voices/resolve/main/zh/zh_CN/huayan/medium/zh_CN-huayan-medium.onnx" "$VOICE_F" || die "音色下载失败"
have_size "$VOICES/zh_CN-huayan-medium.onnx.json" 1000 || \
  dl "$HF/rhasspy/piper-voices/resolve/main/zh/zh_CN/huayan/medium/zh_CN-huayan-medium.onnx.json" "$VOICES/zh_CN-huayan-medium.onnx.json" || true
step "音色: $(ls "$VOICES" 2>/dev/null | grep -c onnx || echo 0) 个"

echo "===[7/7] 验证 ==="
"$PY" -c "
import torch, librosa, safetensors, numpy
from safetensors import safe_open
with safe_open('$CK/SadTalker_V0.0.2_256.safetensors', framework='pt') as sf:
    assert len(sf.keys()) > 1000
print('torch', torch.__version__, '| 权重/依赖导入 OK')" || die "验证失败（见 $LOG）"
"$PY" -c "
import torch
for f in ['mapping_00109-model.pth.tar', 'mapping_00229-model.pth.tar']:
    d = torch.load('$CK/' + f, map_location='cpu', weights_only=True)
    assert len(d) == 5
print('mapping torch.load OK')" || die "mapping 校验失败"
"$PY" -c "
import torch
d = torch.load('$GW/alignment_WFLW_4HG.pth', map_location='cpu', weights_only=True)
assert len(d) > 0
print('alignment torch.load OK')" || die "alignment 权重损坏（重跑本脚本会按镜像重下）"
# Piper 冒烟：优先独立二进制，缺失则回退 venv 的 python -m piper
PIPER_RUN=()
if [ -n "${PIPER_BIN:-}" ] && [ -x "$PIPER_BIN" ]; then
  PIPER_RUN=("$PIPER_BIN")
  SYSLIB="/usr/lib/x86_64-linux-gnu/libstdc++.so.6"
  [ "$OS_NAME" = "Linux" ] && [ -f "$SYSLIB" ] && export LD_PRELOAD="$SYSLIB"
else
  PIPER_RUN=("$PY" -m piper)
fi
echo "部署验证" | "${PIPER_RUN[@]}" -m "$VOICE_F" -f /tmp/dh-tts-check.wav >/dev/null 2>&1 \
  && [ -s /tmp/dh-tts-check.wav ] && step "Piper TTS 冒烟 ✓" || step "⚠️ Piper 冒烟未过（检查 $LOG）"

cat <<SUMMARY

=====================================================
✅ 数字人部署完成
  引擎:   $ST
  环境:   ${VENV}（SadTalker 专用）
  音色:   $VOICES
  启动:   python3 tools/studio.py --serve --home --port 8120
  验证:   python3 tools/dh_e2e.py   （生成一条真实样片）
说明: Studio 无需额外环境变量；默认音色 zh_CN-huayan-medium 已就位。
SUMMARY
