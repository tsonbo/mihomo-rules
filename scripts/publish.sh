#!/usr/bin/env bash
# 把 dist/ 以「孤儿提交 + 强制推送」发布到 gh-pages，避免仓库历史膨胀。
set -euo pipefail

DIST_IN="${1:-dist}"
if [ ! -d "$DIST_IN" ]; then
  echo "输出目录不存在：$DIST_IN" >&2
  exit 1
fi
DIST="$(cd "$DIST_IN" && pwd)"

: "${GITHUB_TOKEN:?GITHUB_TOKEN 未设置}"
: "${GITHUB_REPOSITORY:?GITHUB_REPOSITORY 未设置}"

# 发布前的最后一道闸：不允许空文件/超小文件上线
for f in "$DIST"/*.mrs; do
  size=$(wc -c <"$f")
  if [ "$size" -lt 512 ]; then
    echo "拒绝发布：$f 仅 ${size} 字节" >&2
    exit 1
  fi
done
if [ -s "$DIST/manifest.json" ]; then :; else
  echo "拒绝发布：manifest.json 缺失或为空" >&2
  exit 1
fi

[ -f "$DIST/.nojekyll" ] || : >"$DIST/.nojekyll"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

cd "$WORK"
git init -q
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git checkout -q --orphan gh-pages

echo "---- dist 内容 ----"
( cd "$DIST" && find . -path ./.git -prune -o -type f -print | sort )

cp -a "$DIST"/. .
git add -A
git commit -q -m "rules: $(date -u +%Y-%m-%dT%H:%M:%SZ) [skip ci]"

# 诊断：gh-pages 上曾出现 router/ 目录缺失，这里把实际提交清单打出来便于定位
echo "---- 已提交文件 ----"
git ls-tree -r --name-only HEAD

git push -q --force \
  "https://x-access-token:${GITHUB_TOKEN}@github.com/${GITHUB_REPOSITORY}.git" \
  gh-pages

echo "已发布 gh-pages：$(find . -path ./.git -prune -o -type f -print | wc -l) 个文件，$(du -sh --exclude=.git . | cut -f1)"
