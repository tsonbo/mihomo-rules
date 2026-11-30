#!/usr/bin/env bash
# 安装 mihomo（仅用于 convert-ruleset 生成/回读 .mrs）
#   MIHOMO_VERSION=latest        → 解析 releases/latest
#   MIHOMO_VERSION=v1.19.31      → 固定版本（与加载端内核一致时最稳）
set -euo pipefail

VER="${MIHOMO_VERSION:-latest}"
DEST="${1:-.bin}"
mkdir -p "$DEST"

if [ "$VER" = "latest" ]; then
  VER="$(curl -fsSL -o /dev/null -w '%{url_effective}' \
    https://github.com/MetaCubeX/mihomo/releases/latest | sed 's#.*/tag/##')"
  echo "latest → ${VER}"
fi
case "$VER" in
  v*) : ;;
  *) VER="v${VER}" ;;
esac

ARCH="$(uname -m)"
case "$ARCH" in
  x86_64 | amd64) ASSET="mihomo-linux-amd64-compatible-${VER}.gz" ;;
  aarch64 | arm64) ASSET="mihomo-linux-arm64-${VER}.gz" ;;
  *)
    echo "不支持的架构：$ARCH" >&2
    exit 1
    ;;
esac

URL="https://github.com/MetaCubeX/mihomo/releases/download/${VER}/${ASSET}"
echo "下载 ${URL}"
curl -fsSL --retry 3 --retry-delay 2 -o "$DEST/mihomo.gz" "$URL"
gunzip -f "$DEST/mihomo.gz"
chmod +x "$DEST/mihomo"
"$DEST/mihomo" -v
