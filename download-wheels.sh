#!/usr/bin/env bash
# v5：解析最新 cp312/py3-none wheel → 下载（续传+sha）→ unzip -o 手工安装（无删除）
set -u
SP=~/.xmedia/engines/sadtalker-venv/lib/python3.12/site-packages
WHEELS=~/.xmedia/engines/wheels
LOG=~/.xmedia/engines/wheels-install.log
mkdir -p "$WHEELS"
INDEX="https://mirrors.aliyun.com/pypi/simple"
UA="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
pkgs=(future lmdb yapf opencv-python-headless gfpgan facexlib imageio-ffmpeg piper-tts piper-phonemize onnxruntime)
fetch() {
  local url=$1 out=$2 sha=$3
  local i size
  for i in $(seq 1 20); do
    curl -sS --fail -A "$UA" -C - --max-time 240 -o "$out" "$url" 2>>"$LOG"
    size=$(stat -c %s "$out" 2>/dev/null || echo 0)
    if [ "$size" -gt 0 ] && sha256sum "$out" 2>/dev/null | grep -q "$sha"; then return 0; fi
    if [ "$size" -lt 10000 ]; then : > "$out"; fi
    sleep 10
  done
  return 1
}
: > "$LOG"
for pkg in "${pkgs[@]}"; do
  und=$(echo "$pkg" | tr '-' '_')
  page=""
  for try in 1 2 3 4 5 6; do
    page=$(curl -sS --fail -A "$UA" --max-time 25 "$INDEX/$pkg/" 2>>"$LOG") && break
    sleep 10
  done
  [ -n "$page" ] || { echo "SKIP(index): $pkg"; continue; }
  line=$(echo "$page" | grep -oE "href=\"[^\"]*${und//./\\.}-[0-9][^\"]*whl#sha256=[0-9a-f]+\"" \
    | grep -E 'cp312-cp312|py3-none' \
    | grep -E '_x86_64\.whl|none-any\.whl' \
    | grep -vE 'musllinux|aarch64|win_|rc[0-9]' | tail -1)
  [ -n "$line" ] || { echo "SKIP(no-wheel): $pkg"; continue; }
  href=$(echo "$line" | sed 's/^href="//;s/"$//')
  sha=$(echo "$href" | sed 's/.*#sha256=//')
  raw=$(echo "$href" | cut -d'#' -f1)
  url=$("$BOX_AGENT_PYTHON" -c "import urllib.parse,sys; print(urllib.parse.urljoin(sys.argv[1]+'/', sys.argv[2]))" "$INDEX/$pkg/" "$raw")
  fname=$(basename "$raw")
  if [ -f "$WHEELS/$fname" ] && sha256sum "$WHEELS/$fname" | grep -q "$sha"; then
    echo "HAVE: $fname"
  elif fetch "$url" "$WHEELS/$fname" "$sha"; then
    echo "DL: $fname"
  else
    echo "FAIL(dl): $pkg"; continue
  fi
  unzip -oq "$WHEELS/$fname" -d "$SP" && echo "INSTALL: $pkg ($(echo "$fname" | grep -oE "${und//./\\.}-[0-9][^-]*" | head -1))"
done
echo "=== 汇总 ==="
