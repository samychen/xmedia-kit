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

# ---------- 通用下载: 续传 + 每轮 sha 校验 + 失败重试 ----------
dl() { # dl <url> <out> [sha256]
  local url=$1 out=$2 sha=${3:-} i size
  for i in $(seq 1 12); do
    curl -sSL --fail -A "$UA" -C - --max-time 300 -o "$out" "$url" 2>>"$LOG"
    size=$(stat -c %s "$out" 2>/dev/null || stat -f %z "$out" 2>/dev/null || echo 0)
    if [ "$size" -gt 0 ] && { [ -z "$sha" ] || echo "$sha" | sha256sum -c >/dev/null 2>&1 \
      || sha256sum "$out" 2>/dev/null | grep -q "$sha"; }; then
      return 0
    fi
    [ "$size" -lt 10000 ] && : > "$out"   # 错误页截断；大文件保留续传
    sleep 8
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
if [ -f "$ST/inference.py" ]; then
  step "已有 $(basename "$ST")，跳过克隆"
else
  git clone --depth 1 https://github.com/OpenTalker/SadTalker.git "$ST" \
    || die "克隆 SadTalker 失败"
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

echo "===[4/7] numpy2 / torchvision 兼容补丁 ==="
SP=$(ls -d "$VENV/lib/python3"*/site-packages 2>/dev/null | head -1)
[ -n "$SP" ] || die "找不到 site-packages"
P1="$ST/src/face3d/util/preprocess.py"
if [ -f "$P1" ] && grep -q "VisibleDeprecationWarning" "$P1"; then
  sed -i 's/warnings.filterwarnings("ignore", category=np.VisibleDeprecationWarning)/warnings.filterwarnings("ignore")/' "$P1"
fi
if [ -f "$P1" ] && ! grep -q "np.ravel((t\[0\]" "$P1"; then
  sed -i 's/float((t\[0\] - w0\/2)\*s)/float(np.ravel((t[0] - w0\/2)*s)[0])/; s/float((h0\/2 - t\[1\])\*s)/float(np.ravel((h0\/2 - t[1])*s)[0])/' "$P1"
  sed -i 's/^    return t, s$/    return np.ravel(t), s/' "$P1"
fi
P2="$ST/src/utils/preprocess.py"
if [ -f "$P2" ] && grep -q "np.hsplit(trans_params, 5)" "$P2"; then
  sed -i 's|trans_params = np.array(\[float(item) for item in np.hsplit(trans_params, 5)\]).astype(np.float32)|trans_params = np.ravel(trans_params).astype(np.float32)|' "$P2"
fi
grep -rlE 'np\.(float|int|bool|object|str)\b[^0-9a-zA-Z_]' "$ST/src" 2>/dev/null | while read -r f; do
  sed -i -E 's/np\.float\b([^0-9a-zA-Z_])/float\1/g; s/np\.int\b([^0-9a-zA-Z_])/np.int64\1/g; s/np\.bool\b([^0-9a-zA-Z_])/bool\1/g; s/np\.object\b([^0-9a-zA-Z_])/object\1/g; s/np\.str\b([^0-9a-zA-Z_])/str\1/g' "$f"
done
BASICSR_DEG="$SP/basicsr/data/degradations.py"
if [ -f "$BASICSR_DEG" ] && grep -q functional_tensor "$BASICSR_DEG"; then
  sed -i 's/from torchvision.transforms.functional_tensor import rgb_to_grayscale/from torchvision.transforms.functional import rgb_to_grayscale/' "$BASICSR_DEG"
  step "basicsr degradations 补丁 ✓"
fi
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
have_size "$GW/alignment_WFLW_4HG.pth" 100000000 || \
  dl "https://github.com/xinntao/facexlib/releases/download/v0.1.0/alignment_WFLW_4HG.pth" "$GW/alignment_WFLW_4HG.pth" \
  || step "⚠️ alignment 未下成（仅影响部分路径，可后补）"

echo "===[6/7] Piper TTS（独立二进制 + 中文音色）==="
PIPER_BIN="$ENGINES/piper/piper"
if [ "$OS_NAME" = "Linux" ]; then
  PIPER_URL="https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_linux_x86_64.tar.gz"
elif [ "$OS_NAME" = "Darwin" ]; then
  PIPER_URL="https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_macos_x86_64.tar.gz"
else
  PIPER_URL=""   # Windows: 用 pip 安装的 piper-tts
fi
if [ -n "$PIPER_URL" ]; then
  if [ ! -x "$PIPER_BIN" ]; then
    dl "$PIPER_URL" /tmp/piper-dh.tar.gz && tar xzf /tmp/piper-dh.tar.gz -C "$ENGINES/" \
      && step "Piper 二进制 ✓"
  fi
  [ -x "$PIPER_BIN" ] || ln -sf "$ENGINES/piper/piper" "$VENV/bin/piper" 2>/dev/null
else
  PIPER_BIN=""   # Windows: hf_digital_human 会回退 python -m piper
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
if [ -n "$PIPER_BIN" ] && [ -x "$PIPER_BIN" ]; then
  SYSLIB="/usr/lib/x86_64-linux-gnu/libstdc++.so.6"
  [ "$OS_NAME" = "Linux" ] && [ -f "$SYSLIB" ] && export LD_PRELOAD="$SYSLIB"
  echo "部署验证" | "$PIPER_BIN" -m "$VOICE_F" -f /tmp/dh-tts-check.wav >/dev/null 2>&1 \
    && [ -s /tmp/dh-tts-check.wav ] && step "Piper TTS 冒烟 ✓" || step "⚠️ Piper 冒烟未过（检查 $LOG）"
fi

cat <<SUMMARY

=====================================================
✅ 数字人部署完成
  引擎:   $ST
  环境:   $VENV（SadTalker 专用）
  音色:   $VOICES
  启动:   python3 tools/hf_studio.py --serve --home --port 8120
  验证:   python3 tools/dh_e2e.py   （生成一条真实样片）
说明: Studio 无需额外环境变量；默认音色 zh_CN-huayan-medium 已就位。
SUMMARY
