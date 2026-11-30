#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""zoo mihomo mrs 规则集生成器（单文件 · 仅标准库）。

流水线：
  1. 镜像 3 份 MetaCubeX 成品 mrs：zoo-cn-domain / zoo-cn-ip / zoo-ads（不加工）
  2. 聚合 gfw 三源 → 归一化 → 去重 → 剔除国内直连白名单 → 文本快照
  3. 用 mihomo convert-ruleset domain text 编译 zoo-gfw-domain.mrs（附带 zoo-private.mrs）
  4. 阈值校验（gfw 条数 / 每个 mrs 体积）→ manifest.json（md5 + 上游 commit）

用法：
    python scripts/build_rules.py --out dist --mihomo .bin/mihomo
    python scripts/build_rules.py --out dist --skip-mrs      # 无 mihomo 时只校验解析
"""
from __future__ import annotations

import argparse
import base64
import binascii
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# =================================================================== 配置
META = "https://raw.githubusercontent.com/MetaCubeX/meta-rules-dat/meta"
LOYAL_CLASH = "https://raw.githubusercontent.com/Loyalsoldier/clash-rules/release"
LOYAL_V2RAY = "https://raw.githubusercontent.com/Loyalsoldier/v2ray-rules-dat/release"
GFWLIST_URL = "https://raw.githubusercontent.com/gfwlist/gfwlist/master/gfwlist.txt"

REPO = os.getenv("GITHUB_REPOSITORY", "tsonbo/mihomo-rules")
PUBLIC_BASE = os.getenv("PUBLIC_BASE", f"https://raw.githubusercontent.com/{REPO}/gh-pages")
BACKUP_BASE = os.getenv("BACKUP_BASE", f"https://cdn.jsdelivr.net/gh/{REPO}@gh-pages")
PREVIOUS_MANIFEST = os.getenv(
    "PREVIOUS_MANIFEST", f"https://raw.githubusercontent.com/{REPO}/gh-pages/manifest.json"
)
USER_AGENT = os.getenv("RULE_UA", f"zoo-mihomo-rules/2.0 (+https://github.com/{REPO})")
HTTP_TIMEOUT = int(os.getenv("RULE_HTTP_TIMEOUT", "60"))
HTTP_RETRIES = int(os.getenv("RULE_HTTP_RETRIES", "3"))

# 直接镜像的 3 份成品：不做任何二次修改
MIRRORS = {
    "zoo-cn-domain.mrs": {
        "url": f"{META}/geo/geosite/cn.mrs",
        "behavior": "domain",
        "repo": "MetaCubeX/meta-rules-dat",
        "branch": "meta",
        "path": "geo/geosite/cn.mrs",
    },
    "zoo-cn-ip.mrs": {
        "url": f"{META}/geo/geoip/cn.mrs",
        "behavior": "ipcidr",
        "repo": "MetaCubeX/meta-rules-dat",
        "branch": "meta",
        "path": "geo/geoip/cn.mrs",
    },
    "zoo-ads.mrs": {
        "url": f"{META}/geo/geosite/category-ads-all.mrs",
        "behavior": "domain",
        "repo": "MetaCubeX/meta-rules-dat",
        "branch": "meta",
        "path": "geo/geosite/category-ads-all.mrs",
    },
}

# 唯一自建桶的来源（合并顺序即优先级，后并入的不会覆盖已有条目）
GFW_SOURCES = [
    {
        "name": "MetaCubeX geosite/gfw.list（打底）",
        "url": f"{META}/geo/geosite/gfw.list",
        "kind": "plain",
        "repo": "MetaCubeX/meta-rules-dat",
        "branch": "meta",
        "path": "geo/geosite/gfw.list",
    },
    {
        "name": "Loyalsoldier v2ray-rules-dat gfw.txt（增量）",
        "url": f"{LOYAL_V2RAY}/gfw.txt",
        "kind": "plain",
        "repo": "Loyalsoldier/v2ray-rules-dat",
        "branch": "release",
        "path": "gfw.txt",
    },
    {
        "name": "gfwlist/gfwlist gfwlist.txt（补漏，base64）",
        "url": GFWLIST_URL,
        "kind": "gfwlist",
        "repo": "gfwlist/gfwlist",
        "branch": "master",
        "path": "gfwlist.txt",
    },
]

# 国内直连白名单基准：命中即从 gfw 中剔除
WHITELIST_SOURCES = [
    {
        "name": "MetaCubeX geosite/cn.list",
        "url": f"{META}/geo/geosite/cn.list",
        "kind": "plain",
        "repo": "MetaCubeX/meta-rules-dat",
        "branch": "meta",
        "path": "geo/geosite/cn.list",
    },
    {
        "name": "Loyalsoldier v2ray-rules-dat direct-list.txt",
        "url": f"{LOYAL_V2RAY}/direct-list.txt",
        "kind": "plain",
        "repo": "Loyalsoldier/v2ray-rules-dat",
        "branch": "release",
        "path": "direct-list.txt",
    },
]

# 规则顺序模板里 private 必须排在 gfw 之前，所以额外产出一份
PRIVATE_SOURCE = {
    "name": "Loyalsoldier clash-rules private.txt",
    "url": f"{LOYAL_CLASH}/private.txt",
    "kind": "yaml",
    "repo": "Loyalsoldier/clash-rules",
    "branch": "release",
    "path": "private.txt",
}
ENABLE_PRIVATE = os.getenv("ENABLE_PRIVATE", "1") == "1"

# ---------------------------------------------------------------- 安全阈值
MIN_GFW_DOMAINS = int(os.getenv("MIN_GFW_DOMAINS", "3000"))
MIN_MRS_BYTES = int(os.getenv("MIN_MRS_BYTES", "10240"))
# 上游自身就很小、且无法加工的镜像：显式豁免并记录在 manifest.thresholds 里
MIN_MRS_BYTES_OVERRIDE = {
    "zoo-ads.mrs": int(os.getenv("MIN_ADS_BYTES", "4096")),
    "zoo-private.mrs": int(os.getenv("MIN_PRIVATE_BYTES", "512")),
}
MAX_SHRINK_RATIO = float(os.getenv("MAX_SHRINK_RATIO", "0.40"))
MAX_SKIP_RATIO = float(os.getenv("MAX_SKIP_RATIO", "0.02"))

TZ8 = dt.timezone(dt.timedelta(hours=8))
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

# =================================================================== 基础工具
def clean(text: str) -> str:
    """去掉 ANSI 色码与解码残字，避免 GBK 控制台写入失败。"""
    return ANSI_RE.sub("", text or "").replace("\ufffd", "?")


def log(msg: str) -> None:
    msg = clean(msg)
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "utf-8"
        print(msg.encode(enc, "replace").decode(enc, "replace"), flush=True)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def hget(headers: dict, name: str):
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def fetch(url: str, retries: int | None = None) -> tuple[bytes, dict]:
    """下载；任何失败重试后仍失败即抛异常（=> 构建失败，绝不发布残缺规则）。"""
    attempts = retries if retries is not None else HTTP_RETRIES
    last: Exception | None = None
    for i in range(attempts):
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "*/*",
                "Cache-Control": "no-cache",
                "Pragma": "no-cache",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                return resp.read(), dict(resp.headers)
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            last = exc
            log(f"    [warn] 第 {i + 1}/{attempts} 次失败：{url} -> {exc}")
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"上游拉取失败（已重试 {attempts} 次）：{url} -> {last}")


def fetch_json(url: str):
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
    }
    token = os.getenv("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def upstream_commit(repo: str, branch: str, path: str) -> dict:
    """上游文件最后一次提交（审计用）；失败不阻塞构建。"""
    api = (
        "https://api.github.com/repos/"
        f"{repo}/commits?sha={urllib.parse.quote(branch)}"
        f"&path={urllib.parse.quote(path)}&per_page=1"
    )
    try:
        data = fetch_json(api)
        if isinstance(data, list) and data:
            item = data[0]
            return {
                "sha": item.get("sha"),
                "date": (item.get("commit", {}).get("committer", {}) or {}).get("date"),
            }
        return {"error": "empty commits"}
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)[:200]}


def run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
    proc.stdout = clean(proc.stdout)
    proc.stderr = clean(proc.stderr)
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"命令失败（{proc.returncode}）：{' '.join(cmd)}\n"
            f"stdout: {proc.stdout[-2000:]}\nstderr: {proc.stderr[-2000:]}"
        )
    return proc


# =================================================================== 解析与归一化
LABEL = r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?"
DOMAIN_RE = re.compile(rf"^(?:\+\.|\*\.|\.)?{LABEL}(?:\.{LABEL})*$")
IPV4_RE = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
CIDR_RE = re.compile(r"^(?:\d{1,3}(?:\.\d{1,3}){3}/\d{1,2}|[0-9a-fA-F:]+/\d{1,3})$")
GFWLIST_DOMAIN_RE = re.compile(r"^\|\|([a-z0-9._-]+)\^?$", re.IGNORECASE)


def decode_text(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def to_pattern(raw: str, default_suffix: bool = True) -> str | None:
    """归一为 mihomo behavior=domain 可接受的模式（小写、无前缀歧义）。"""
    s = (raw or "").strip().strip("'\"").strip()
    if not s or s[0] in "!#[":
        return None
    s = s.split(" #", 1)[0].strip().lower()
    if s.startswith("||"):
        s = s[2:]
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("^"):
        s = s[:-1]
    if s.endswith("."):
        s = s[:-1]
    if not s or len(s) > 253:
        return None
    if any(ch in s for ch in " /\\|@,^$?#=:\t"):
        return None
    prefix = ""
    for p in ("+.", "*.", "."):
        if s.startswith(p):
            prefix, s = p, s[len(p):]
            break
    if not s or s.startswith(".") or s.endswith(".") or "*" in s:
        return None
    if IPV4_RE.match(s):  # 域名桶不收 IP
        return None
    if not DOMAIN_RE.match(s):
        return None
    if not prefix and default_suffix:
        prefix = "+."
    return prefix + s


def bare(pattern: str) -> str:
    for p in ("+.", "*.", "."):
        if pattern.startswith(p):
            return pattern[len(p):]
    return pattern


def normalize_cidr(raw: str) -> str | None:
    s = (raw or "").strip().strip("'\"").lower().split(",", 1)[0].strip()
    if not s or not CIDR_RE.match(s):
        return None
    net, _, plen = s.partition("/")
    try:
        plen_i = int(plen)
    except ValueError:
        return None
    if ":" in net:
        if plen_i > 128:
            return None
    else:
        if plen_i > 32 or any(int(p) > 255 for p in net.split(".")):
            return None
    return f"{net}/{plen_i}"


class Parsed:
    def __init__(self) -> None:
        self.domains: set[str] = set()
        self.cidrs: set[str] = set()
        self.skipped: dict[str, int] = {}
        self.lines = 0

    def skip(self, kind: str) -> None:
        self.skipped[kind] = self.skipped.get(kind, 0) + 1

    def merge(self, other: "Parsed") -> None:
        self.domains |= other.domains
        self.cidrs |= other.cidrs
        self.lines += other.lines
        for key, val in other.skipped.items():
            self.skipped[key] = self.skipped.get(key, 0) + val


def parse_plain(text: str) -> Parsed:
    """gfw.list / v2ray 的 gfw.txt / direct-list.txt：裸域名 = suffix 语义。"""
    res = Parsed()
    for line in text.splitlines():
        res.lines += 1
        s = line.strip()
        if not s or s.startswith("#") or s.startswith("!") or s.startswith("//"):
            continue
        low = s.lower()
        if low.startswith("regexp:"):
            res.skip("regexp")
            continue
        if low.startswith("keyword:"):
            res.skip("keyword")
            continue
        if low.startswith("include:"):
            res.skip("include")
            continue
        if low.startswith("full:"):
            pattern = to_pattern(low[5:], default_suffix=False)
        elif low.startswith("domain:"):
            pattern = to_pattern(low[7:], default_suffix=True)
        elif "/" in low and not low.startswith("|"):
            cidr = normalize_cidr(low)
            if cidr:
                res.cidrs.add(cidr)
            else:
                res.skip("invalid-cidr")
            continue
        else:
            pattern = to_pattern(low, default_suffix=True)
        if pattern:
            res.domains.add(pattern)
        else:
            res.skip("invalid-domain")
    return res


def parse_yaml_payload(text: str) -> Parsed:
    """clash / mihomo rule-provider 的 yaml（如 clash-rules 的 private.txt）。"""
    res = Parsed()
    in_payload = False
    for line in text.splitlines():
        res.lines += 1
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if not in_payload:
            if re.match(r"^(payload|rules)\s*:", s):
                in_payload = True
                continue
            if s.startswith("- "):
                in_payload = True
            else:
                continue
        if re.match(r"^[A-Za-z_][A-Za-z0-9_-]*\s*:", s):
            break
        m = re.match(r"^-\s*(.+)$", s)
        if not m:
            continue
        val = m.group(1).split(" #", 1)[0].strip().strip("'\"").strip()
        if "," in val and re.match(r"^[A-Z][A-Z0-9-]+,", val):
            parts = [p.strip() for p in val.split(",")]
            if parts[0].upper() == "DOMAIN-SUFFIX":
                pattern = to_pattern("+." + parts[1])
            elif parts[0].upper() == "DOMAIN":
                pattern = to_pattern(parts[1], default_suffix=False)
            else:
                res.skip(parts[0].upper())
                continue
        else:
            pattern = to_pattern(val)
        if pattern:
            res.domains.add(pattern)
        else:
            res.skip("invalid-domain")
    return res


def parse_gfwlist(raw: bytes) -> Parsed:
    """AutoProxy：只取 ||domain^，丢弃 @@ / 正则 / 注释 / 通配。"""
    res = Parsed()
    compact = re.sub(rb"[^A-Za-z0-9+/=]", b"", raw)
    try:
        text = base64.b64decode(compact + b"=" * (-len(compact) % 4)).decode("utf-8", "replace")
    except (binascii.Error, ValueError):
        text = decode_text(raw)
    for line in text.splitlines():
        res.lines += 1
        s = line.strip()
        if not s or s.startswith("!") or s.startswith("[") or s.startswith("//"):
            continue
        if s.startswith("@@"):
            res.skip("autoproxy-whitelist")
            continue
        if s.startswith("/") and s.endswith("/"):
            res.skip("regex")
            continue
        if "*" in s:
            res.skip("wildcard")
            continue
        m = GFWLIST_DOMAIN_RE.match(s)
        if not m:
            res.skip("not-domain-rule")
            continue
        pattern = to_pattern("+." + m.group(1))
        if pattern:
            res.domains.add(pattern)
        else:
            res.skip("invalid-domain")
    return res


def parse_bytes(raw: bytes, kind: str) -> Parsed:
    if kind == "gfwlist":
        return parse_gfwlist(raw)
    text = decode_text(raw)
    if kind == "yaml":
        return parse_yaml_payload(text)
    return parse_plain(text)


def collect(sources: list[dict]) -> tuple[Parsed, list[dict]]:
    merged = Parsed()
    records: list[dict] = []
    for src in sources:
        log(f"  - {src['name']}")
        body, headers = fetch(src["url"])
        parsed = parse_bytes(body, src["kind"])
        merged.merge(parsed)
        commit = upstream_commit(src["repo"], src["branch"], src["path"]) if src.get("repo") else {}
        records.append(
            {
                "name": src["name"],
                "url": src["url"],
                "fetch_status": "ok",
                "bytes": len(body),
                "sha256": sha256(body),
                "etag": hget(headers, "ETag"),
                "last_modified": hget(headers, "Last-Modified"),
                "upstream_commit": commit,
                "domains": len(parsed.domains),
                "cidrs": len(parsed.cidrs),
                "skipped": dict(sorted(parsed.skipped.items(), key=lambda kv: -kv[1])[:8]),
            }
        )
    return merged, records


def whitelist_suffixes(parsed: Parsed) -> set[str]:
    return {bare(p) for p in parsed.domains}


def covered(domain: str, suffixes: set[str]) -> bool:
    labels = domain.split(".")
    for i in range(len(labels)):
        if ".".join(labels[i:]) in suffixes:
            return True
    return False


# =================================================================== mrs 工具
def mihomo_version(bin_path: str) -> str:
    proc = run([bin_path, "-v"], check=False)
    text = (proc.stdout or proc.stderr).strip().splitlines()
    return text[0] if text else "unknown"


def convert_text_to_mrs(bin_path: str, behavior: str, src: Path, dst: Path) -> int:
    proc = run([bin_path, "convert-ruleset", behavior, "text", str(src), str(dst)])
    skipped = proc.stderr.count("skip invalid domain") + proc.stderr.count("skip invalid ip")
    if not dst.exists() or dst.stat().st_size == 0:
        raise RuntimeError(f"mihomo 未生成有效文件：{dst}")
    with dst.open("rb") as fh:
        if fh.read(4) != ZSTD_MAGIC:
            raise RuntimeError(f"{dst} 不是 zstd 流，mrs 生成异常")
    return skipped


def dump_mrs(bin_path: str, behavior: str, mrs_path: Path) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="mrschk-") as tmp:
        target = Path(tmp) / "dump.txt"
        run([bin_path, "convert-ruleset", behavior, "mrs", str(mrs_path), str(target)])
        text = target.read_text(encoding="utf-8", errors="replace")
    return [line.strip() for line in text.splitlines() if line.strip()]


def smoke_test(bin_path: str, dist: Path, providers: list[str]) -> str:
    """把 mrs 复制进临时 home，用相对路径跑 mihomo -t（file provider 只允许 home 内路径）。"""
    lines = ["mixed-port: 7890", "mode: rule", "log-level: warning", "rule-providers:"]
    behaviors = {
        "zoo-gfw-domain.mrs": "domain",
        "zoo-cn-domain.mrs": "domain",
        "zoo-cn-ip.mrs": "ipcidr",
        "zoo-ads.mrs": "domain",
        "zoo-private.mrs": "domain",
    }
    names = {
        "zoo-gfw-domain.mrs": "zoo-gfw",
        "zoo-cn-domain.mrs": "zoo-cn",
        "zoo-cn-ip.mrs": "zoo-cnip",
        "zoo-ads.mrs": "zoo-ads",
        "zoo-private.mrs": "zoo-private",
    }
    with tempfile.TemporaryDirectory(prefix="mihomotest-") as tmp:
        tmpdir = Path(tmp)
        for fname in providers:
            shutil.copy2(dist / fname, tmpdir / fname)
            lines += [
                f"  {names[fname]}:",
                "    type: file",
                f"    behavior: {behaviors[fname]}",
                "    format: mrs",
                f"    path: ./{fname}",
            ]
        lines += [
            "rules:",
            "  - RULE-SET,zoo-ads,REJECT",
            "  - RULE-SET,zoo-private,DIRECT",
            "  - RULE-SET,zoo-gfw,DIRECT",
            "  - RULE-SET,zoo-cn,DIRECT",
            "  - RULE-SET,zoo-cnip,DIRECT",
            "  - MATCH,DIRECT",
        ]
        (tmpdir / "config.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
        proc = run([bin_path, "-t", "-d", str(tmpdir), "-f", str(tmpdir / "config.yaml")], check=False)
    if proc.returncode != 0:
        raise RuntimeError("mihomo -t 校验失败：\n" + (proc.stdout + proc.stderr)[-3000:])
    return (proc.stdout + proc.stderr).strip().splitlines()[-1]


# =================================================================== 说明文件
def render_notes(manifest: dict) -> str:
    stats = manifest["stats"]
    lines = [
        f"# rules {manifest['generated_at_beijing']}",
        "",
        f"* mihomo: `{manifest['mihomo_version']}`",
        f"* gfw 候选: {stats['gfw_in']} → 白名单剔除 {stats['removed_by_whitelist']} → 输出 {stats['gfw_out']}",
        f"* gfw/cn 交集: {stats['gfw_cn_overlap']}",
        "",
        "| 文件 | behavior | 条数 | 体积 | md5 |",
        "|---|---|---|---|---|",
    ]
    for name, meta in manifest["files"].items():
        lines.append(
            f"| `{name}` | {meta.get('behavior')} | {meta.get('count', '?')} "
            f"| {meta.get('bytes', 0) / 1024:.1f} KB | `{meta.get('md5', '-')}` |"
        )
    if manifest["warnings"]:
        lines += ["", "## 警告", *[f"* {w}" for w in manifest["warnings"]]]
    return "\n".join(lines) + "\n"


# =================================================================== 主流程
def main() -> int:
    ap = argparse.ArgumentParser(description="生成 mihomo mrs 规则集")
    ap.add_argument("--out", default="dist")
    ap.add_argument("--mihomo", default=os.getenv("MIHOMO_BIN"))
    ap.add_argument("--skip-mrs", action="store_true", help="只跑解析与阈值校验")
    ap.add_argument("--force", action="store_true", help="跳过缩水保护")
    args = ap.parse_args()

    dist = Path(args.out).resolve()
    (dist / "snapshot").mkdir(parents=True, exist_ok=True)

    warnings: list[str] = []
    now = dt.datetime.now(TZ8)
    manifest: dict = {
        "generated_at": now.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generated_at_beijing": now.strftime("%Y-%m-%d %H:%M:%S +08:00"),
        "repository": REPO,
        "mihomo_version": "skipped" if args.skip_mrs else "unknown",
        "files": {},
        "sources": [],
        "whitelist_sources": [],
        "stats": {},
        "thresholds": {
            "min_gfw_domains": MIN_GFW_DOMAINS,
            "min_mrs_bytes": MIN_MRS_BYTES,
            "min_mrs_bytes_override": MIN_MRS_BYTES_OVERRIDE,
            "max_shrink_ratio": MAX_SHRINK_RATIO,
        },
        "warnings": warnings,
    }

    previous: dict = {}
    try:
        body, _ = fetch(PREVIOUS_MANIFEST, retries=1)
        previous = json.loads(body.decode("utf-8"))
        log(f"上次发布：{previous.get('generated_at_beijing', '?')}")
    except Exception as exc:  # noqa: BLE001
        log(f"读取上次 manifest 失败（忽略）：{clean(str(exc))[:120]}")

    # ---------- 1. gfw 自建桶
    log("[1/5] 聚合 gfw 候选源")
    gfw, gfw_records = collect(GFW_SOURCES)
    manifest["sources"] = gfw_records

    log("[2/5] 拉取国内直连白名单")
    wl, wl_records = collect(WHITELIST_SOURCES)
    manifest["whitelist_sources"] = wl_records
    whitelist = whitelist_suffixes(wl)

    gfw_in = len(gfw.domains)
    kept = {p for p in gfw.domains if not covered(bare(p), whitelist)}
    removed = gfw_in - len(kept)
    gfw_lines = sorted(kept, key=lambda p: (bare(p), p))
    log(f"  gfw 候选 {gfw_in} 条 → 白名单剔除 {removed} → 输出 {len(gfw_lines)} 条")

    if len(gfw_lines) < MIN_GFW_DOMAINS:
        raise RuntimeError(
            f"gfw 有效域名仅 {len(gfw_lines)} 条，低于安全阈值 {MIN_GFW_DOMAINS}，"
            "拒绝产出（上游可能异常）"
        )
    prev_gfw = (
        previous.get("files", {}).get("zoo-gfw-domain.mrs", {}).get("count")
    )
    if prev_gfw and len(gfw_lines) < prev_gfw * (1 - MAX_SHRINK_RATIO) and not args.force:
        raise RuntimeError(
            f"gfw 从 {prev_gfw} 缩到 {len(gfw_lines)} 条，超过 {MAX_SHRINK_RATIO:.0%} 缩水阈值；"
            "如确认无误请加 --force"
        )

    snapshot = dist / "snapshot" / "zoo-gfw-domain.txt"
    snapshot.write_text("\n".join(gfw_lines) + "\n", encoding="utf-8")
    manifest["files"]["zoo-gfw-domain.mrs"] = {
        "behavior": "domain",
        "format": "mrs",
        "count": len(gfw_lines),
        "snapshot": "snapshot/zoo-gfw-domain.txt",
    }

    # ---------- 3. private（规则顺序需要）
    if ENABLE_PRIVATE:
        log("[3/5] 生成 zoo-private（内网/本机域名，DIRECT）")
        priv, priv_records = collect([PRIVATE_SOURCE])
        manifest["private_source"] = priv_records
        priv_lines = sorted(priv.domains, key=lambda p: (bare(p), p))
        (dist / "snapshot" / "zoo-private.txt").write_text(
            "\n".join(priv_lines) + "\n", encoding="utf-8"
        )
        manifest["files"]["zoo-private.mrs"] = {
            "behavior": "domain",
            "format": "mrs",
            "count": len(priv_lines),
            "snapshot": "snapshot/zoo-private.txt",
        }
    else:
        log("[3/5] 跳过 zoo-private（ENABLE_PRIVATE=0）")

    # ---------- 4. 镜像成品
    log("[4/5] 镜像 MetaCubeX 成品 mrs")
    for name, spec in MIRRORS.items():
        log(f"  - {name} ← {spec['path']}")
        body, headers = fetch(spec["url"])
        (dist / name).write_bytes(body)
        manifest["files"][name] = {
            "behavior": spec["behavior"],
            "format": "mrs",
            "count": None,
            "bytes": len(body),
            "md5": md5(body),
            "sha256": sha256(body),
            "mirrored": True,
            "upstream": f"{spec['repo']}::{spec['path']}",
            "upstream_url": spec["url"],
            "upstream_commit": upstream_commit(spec["repo"], spec["branch"], spec["path"]),
            "last_modified": hget(headers, "Last-Modified"),
            "etag": hget(headers, "ETag"),
        }

    # ---------- 5. 编译 mrs + 校验
    if args.skip_mrs:
        log("[5/5] 跳过 mrs 编译（--skip-mrs）")
    else:
        if not args.mihomo or not Path(args.mihomo).exists():
            raise RuntimeError("未找到 mihomo 可执行文件；先运行 scripts/install-mihomo.sh，或加 --skip-mrs")
        log(f"[5/5] 编译 mrs（{args.mihomo}）")
        manifest["mihomo_version"] = mihomo_version(args.mihomo)

        for name, txt in (
            ("zoo-gfw-domain.mrs", dist / "snapshot" / "zoo-gfw-domain.txt"),
            ("zoo-private.mrs", dist / "snapshot" / "zoo-private.txt"),
        ):
            if name not in manifest["files"]:
                continue
            out = dist / name
            skipped = convert_text_to_mrs(args.mihomo, "domain", txt, out)
            total = manifest["files"][name]["count"] or 0
            if total and skipped > max(10, int(total * MAX_SKIP_RATIO)):
                raise RuntimeError(
                    f"{name}: mihomo 跳过 {skipped}/{total} 条，超过 {MAX_SKIP_RATIO:.0%}，"
                    "疑似上游格式变化"
                )
            data = out.read_bytes()
            manifest["files"][name].update(
                {"bytes": len(data), "md5": md5(data), "sha256": sha256(data)}
            )

        # 回读校验：能被 mihomo 读回的 mrs 才算合格
        for name, meta in manifest["files"].items():
            if not name.endswith(".mrs"):
                continue
            dumped = dump_mrs(args.mihomo, meta["behavior"], dist / name)
            if not dumped:
                raise RuntimeError(f"{name} 回读为空，文件可能损坏")
            if meta["behavior"] == "ipcidr":
                bad = [d for d in dumped if not normalize_cidr(d)]
            else:
                bad = [d for d in dumped if not to_pattern(d, default_suffix=False)]
            if bad:
                raise RuntimeError(f"{name} 回读出现非法条目 {len(bad)} 个，例：{bad[:3]}")
            meta["count"] = len(dumped)
            log(f"  {name}: {len(dumped)} 条 / {meta['bytes'] / 1024:.1f} KB / 回读 OK")

        # 体积阈值（逐文件，含显式豁免）
        for name, meta in manifest["files"].items():
            if not name.endswith(".mrs"):
                continue
            limit = MIN_MRS_BYTES_OVERRIDE.get(name, MIN_MRS_BYTES)
            if meta["bytes"] < limit:
                raise RuntimeError(
                    f"{name} 只有 {meta['bytes']} 字节，低于阈值 {limit} 字节，拒绝发布"
                )
            meta["min_bytes_threshold"] = limit

        log("  mihomo -t 端到端校验 …")
        tested = [n for n in manifest["files"] if n.endswith(".mrs")]
        log(f"  {smoke_test(args.mihomo, dist, tested)}")

        gfw_set = {bare(p) for p in gfw_lines}
        cn_set = {bare(p) for p in dump_mrs(args.mihomo, "domain", dist / "zoo-cn-domain.mrs")}
        overlap = gfw_set & cn_set
        manifest["stats"]["gfw_cn_overlap"] = len(overlap)
        if overlap:
            warnings.append(f"gfw 与 cn 仍有 {len(overlap)} 条同域名，例：{sorted(overlap)[:5]}")

    manifest["stats"].update(
        {
            "gfw_in": gfw_in,
            "removed_by_whitelist": removed,
            "gfw_out": len(gfw_lines),
            "gfw_skipped": dict(sorted(gfw.skipped.items(), key=lambda kv: -kv[1])[:10]),
            "previous_gfw_count": prev_gfw,
        }
    )
    manifest["stats"].setdefault("gfw_cn_overlap", None)
    manifest["urls"] = {
        "base": PUBLIC_BASE,
        "backup_base": BACKUP_BASE,
        "files": {n: f"{PUBLIC_BASE}/{n}" for n in manifest["files"]},
    }

    (dist / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (dist / ".nojekyll").write_text("", encoding="utf-8")
    notes = render_notes(manifest)
    (dist / "RELEASE_NOTES.md").write_text(notes, encoding="utf-8")
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(notes)

    log("")
    log("完成：")
    for name, meta in manifest["files"].items():
        size = meta.get("bytes")
        size_str = f"{size / 1024:8.1f} KB" if isinstance(size, int) else "     n/a "
        log(
            f"  {name:22s} {str(meta.get('count', '?')):>8} 条 "
            f"{size_str}  {meta.get('behavior')}/mrs"
        )
    for warning in warnings:
        log(f"  ! {warning}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        log(f"\n[FATAL] {clean(str(exc))}")
        sys.exit(1)
