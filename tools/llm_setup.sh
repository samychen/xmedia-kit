#!/usr/bin/env bash
# =====================================================================
# Studio AI 环境配置（DeepSeek）：交互式写入 ~/.xmedia/env
#
# 用法:
#   bash tools/llm_setup.sh           # 交互式配置（Key 输入不回显）
#   bash tools/llm_setup.sh --check   # 无 Key 验证：检查端点连通性
#
# 说明:
#   - Key 只写入本机 ~/.xmedia/env（权限 600），Studio 启动时自动加载
#   - 该文件含密钥，勿提交仓库、勿外传
# =====================================================================
set -euo pipefail
ENVF="$HOME/.xmedia/env"
ENDPOINT="https://api.deepseek.com/chat/completions"
MODEL="deepseek-chat"

mkdir -p "$HOME/.xmedia"

if [ "${1:-}" = "--check" ]; then
  if [ -f "$ENVF" ]; then
    # shellcheck disable=SC1090
    . "$ENVF"
    code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 15 \
      -X POST "$ENDPOINT" -H "Content-Type: application/json" \
      -H "Authorization: Bearer ${XMEDIA_LLM_API_KEY:-}" \
      -d '{"model":"'"$MODEL"'","messages":[{"role":"user","content":"ping"}],"max_tokens":4}')
    case "$code" in
      200) echo "✓ DeepSeek 连通且鉴权通过（HTTP 200）" ;;
      401) echo "✗ 鉴权失败（HTTP 401）——Key 不正确" ;;
      402) echo "✗ 余额不足（HTTP 402）" ;;
      *)   echo "? HTTP $code" ;;
    esac
  else
    echo "尚未配置：先运行 bash tools/llm_setup.sh"
  fi
  exit 0
fi

echo "== Studio AI 环境配置（DeepSeek）=="
read -rs -p "粘贴 DeepSeek API Key（输入不回显）: " KEY
echo
[ -n "$KEY" ] || { echo "未输入 Key，取消"; exit 1; }

umask 077
cat > "$ENVF" <<EOF
# Studio AI 模型配置（由 tools/llm_setup.sh 生成；含密钥，勿入库勿外传）
export XMEDIA_LLM_ENDPOINT="$ENDPOINT"
export XMEDIA_LLM_MODEL="$MODEL"
export XMEDIA_LLM_API_KEY="$KEY"
EOF
chmod 600 "$ENVF"

echo "✓ 已写入 $ENVF（权限 600）"
echo "下一步: 重启 Studio 生效；验证运行 bash tools/llm_setup.sh --check"
