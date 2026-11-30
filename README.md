# mihomo-rules（GL-MT3600BE 专用 .mrs 规则集）

每天 **北京时间 10:00**（`cron: '0 2 * * *'`）聚合上游规则，生成 **mihomo 原生 `.mrs`**，
强制推送到 `gh-pages` 分支，供路由器上的 OpenClash / mihomo 定时拉取。

> 为什么必须是 `.mrs`：设备 512 MB 内存，`zoo-clash-gc.sh` 在 RSS ≥ 55 MB 时就会重启
> OpenClash。同量级规则用 yaml/text 常驻 4–6 MB，`.mrs` 只要 0.5–1 MB。
> **严禁混用 sing-box 的 `.srs`** —— 两者格式、扩展名、behavior 语义都不通用。

---

## 一、产物（`gh-pages` 分支根目录）

| 文件 | behavior | 内容 | 来源 |
|---|---|---|---|
| `zoo-gfw-domain.mrs` | `domain` | 需要走代理的 GFW 域名（唯一自建桶） | 三源合并（见第三节） |
| `zoo-cn-domain.mrs` | `domain` | 国内直连域名 | 直接镜像 MetaCubeX `geo/geosite/cn.mrs` |
| `zoo-cn-ip.mrs` | `ipcidr` | 国内 IP 段 | 直接镜像 MetaCubeX `geo/geoip/cn.mrs` |
| `zoo-ads.mrs` | `domain` | 广告 / 追踪拦截 | 直接镜像 MetaCubeX `geo/geosite/category-ads-all.mrs` |
| `zoo-private.mrs` | `domain` | 内网/本机域名（供规则顺序里的 `private` 使用） | `Loyalsoldier/clash-rules` → `private.txt` |
| `manifest.json` | — | UTC/北京时间、各文件 md5/sha256/字节数/条数、上游 commit 与拉取状态、阈值与告警 | 生成 |
| `snapshot/*.txt` | — | 纯文本快照，仅用于排查规则变动 diff | 生成 |
| `router/rule-providers.yaml`、`router/rules.yaml` | — | 可直接粘贴的配置片段（附加便利文件） | 生成 |

> ⚠️ `router/` 这两个便利文件目前**未出现在 `gh-pages` 分支上**（裸路 404）。
> `dist/router/` 里是生成成功的，问题在发布环节，详见第九节。实际接入请用手抄的配置片段（第六节）。

下载地址：

```
https://raw.githubusercontent.com/tsonbo/mihomo-rules/gh-pages/zoo-gfw-domain.mrs
https://cdn.jsdelivr.net/gh/tsonbo/mihomo-rules@gh-pages/zoo-gfw-domain.mrs   # 备用
```

---

## 二、数据源分工

| 角色 | 来源 | 取什么 | 不取什么 |
|---|---|---|---|
| 镜像 | `MetaCubeX/meta-rules-dat`（`meta`） | `geo/geosite/cn.mrs`、`geo/geoip/cn.mrs`、`geo/geosite/category-ads-all.mrs` | 不二次加工，保持上游字节原样 |
| GFW 打底 | 同上 | `geo/geosite/gfw.list`（纯文本 `+.domain`） | — |
| GFW 增量 1 | `Loyalsoldier/v2ray-rules-dat`（`release`） | `gfw.txt`（裸域名 = suffix 语义） | **严禁** `geolocation-!cn`（把微软/苹果/Steam 一起送进代理） |
| GFW 增量 2 | `gfwlist/gfwlist` | Base64 解码后仅取 `\|\|domain^` | 丢弃 `@@` 白名单、`/regex/`、`!` 注释、含 `*` 的通配规则 |
| 白名单 | `MetaCubeX` `geo/geosite/cn.list` + `Loyalsoldier/v2ray-rules-dat` `direct-list.txt` | 国内直连基准 | — |
| private | `Loyalsoldier/clash-rules` `private.txt` | 路由管理口/局域网域名 | — |

`Loyalsoldier/clash-rules` 的 `.txt` 其实是 **yaml `payload:`**，`MetaCubeX` 的 `geoip/cn.yaml`
里是**裸 CIDR** —— 解析器对这两种都有专门处理，不要凭扩展名判断格式。

---

## 三、`zoo-gfw-domain.mrs` 的加工链路

```
MetaCubeX gfw.list  ┐
v2ray-rules-dat gfw.txt  ├─► 归一化（小写、+././*./裸域名 → mihomo domain 语法）
gfwlist ||domain^    ┘        → 去重 → 白名单剔除 → 排序 → snapshot/zoo-gfw-domain.txt
                                        └─► mihomo convert-ruleset domain text → zoo-gfw-domain.mrs
白名单 = MetaCubeX cn.list + Loyalsoldier direct-list.txt（后缀包含关系，逐级父域匹配）
```

白名单压制是铁律：命中白名单的域名一律从 GFW 表剔除，防止国内站点被误送代理。
构建最后会统计 `gfw_cn_overlap`（应为 0），非 0 会写进 `manifest.warnings`。

---

## 四、健壮性与防误杀

| 闸门 | 行为 |
|---|---|
| 任一上游下载失败 | 重试 3 次后 `exit 1`，**不推送** |
| `zoo-gfw-domain` 清洗后 < `3000` 条 | `exit 1` |
| 任一 `.mrs` < `10240` 字节 | `exit 1`（`zoo-ads.mrs` 豁免到 4096、`zoo-private.mrs` 豁免到 512，见下） |
| `convert-ruleset` 跳过条目 > 2% | `exit 1`（上游格式漂移告警） |
| mrs 回读（`convert-ruleset <behavior> mrs → text`）出现非法条目 | `exit 1` |
| `mihomo -t` 加载四个 mrs | 失败即 `exit 1` |
| 比上一版缩水 > 40% | `exit 1`（确认无误可 `workflow_dispatch` 勾 `force`） |
| `publish.sh` 二次检查 | 任何 `<512` 字节的 `.mrs` 或空 `manifest.json` 拒绝上线 |

**关于 10 KB 的已知例外**：`zoo-ads.mrs` 是上游成品镜像（909 条 / ≈8 KB），小于 10 KB 属
正常，因此单独豁免到 4096 字节；`zoo-private.mrs` 只有几十条路由域名，豁免到 512 字节。
豁免值写在 `manifest.thresholds.min_mrs_bytes_override` 与每个文件的 `min_bytes_threshold`
里，可审计。其余文件严格执行 10 KB。

**失败时线上会发生什么**：什么都没有发生 —— workflow 红叉，`gh-pages` 仍是昨天的内容，
路由器拉取失败也继续用本地已下载的 `.mrs`。宁可旧表，不可坏表。

---

## 五、部署步骤

```bash
# 1) 新建公开仓库 tsonbo/mihomo-rules，把本目录内容作为仓库根推上去
git init && git add -A && git commit -m "init: mrs pipeline"
git remote add origin git@github.com:tsonbo/mihomo-rules.git
git push -u origin main

# 2) Settings → Actions → General → Workflow permissions 选 "Read and write"
#    （workflow 已声明 permissions: contents: write）

# 3) 手动跑一次验证（gh-pages 分支会自动创建）
gh workflow run build-mrs.yml
gh run watch

# 4) 确认产物
curl -sI https://raw.githubusercontent.com/tsonbo/mihomo-rules/gh-pages/zoo-gfw-domain.mrs | head -n 1
curl -s  https://raw.githubusercontent.com/tsonbo/mihomo-rules/gh-pages/manifest.json | head -n 20
```

之后每天 10:00 自动执行；`dist/` 与 `.bin/` 已在 [`.gitignore`](.gitignore) 中排除，
每次只把产物以**孤儿提交 + force push** 写到 `gh-pages`，仓库体积不会随天数膨胀。

### 内核版本

workflow 里 `MIHOMO_VERSION: v1.19.31`，与加载端 GL-MT3600BE 的 `clash.meta/v1.19.31` 严格对齐。
生成端与加载端同版本，才不会出现「上游改了 mrs 格式 → 构建成功 → 路由器加载报错」这种最难排查的组合。
需要升级内核时，两端一起升。

---

## 六、路由器接入（OpenClash / GL-MT3600BE）

### 6.1 `rule-providers`

```yaml
rule-providers:
  zoo-ads:
    type: http
    behavior: domain
    format: mrs
    url: "https://raw.githubusercontent.com/tsonbo/mihomo-rules/gh-pages/zoo-ads.mrs"
    path: ./ruleset/zoo-ads.mrs
    interval: 86400
    proxy: 主代理            # 必须：raw.githubusercontent 在部分网络下直连拉不到
  zoo-private:
    type: http
    behavior: domain
    format: mrs
    url: "https://raw.githubusercontent.com/tsonbo/mihomo-rules/gh-pages/zoo-private.mrs"
    path: ./ruleset/zoo-private.mrs
    interval: 86400
    proxy: 主代理
  zoo-gfw:
    type: http
    behavior: domain
    format: mrs
    url: "https://raw.githubusercontent.com/tsonbo/mihomo-rules/gh-pages/zoo-gfw-domain.mrs"
    path: ./ruleset/zoo-gfw-domain.mrs
    interval: 86400
    proxy: 主代理
  zoo-cn:
    type: http
    behavior: domain
    format: mrs
    url: "https://raw.githubusercontent.com/tsonbo/mihomo-rules/gh-pages/zoo-cn-domain.mrs"
    path: ./ruleset/zoo-cn-domain.mrs
    interval: 86400
    proxy: 主代理
  zoo-cnip:
    type: http
    behavior: ipcidr
    format: mrs
    url: "https://raw.githubusercontent.com/tsonbo/mihomo-rules/gh-pages/zoo-cn-ip.mrs"
    path: ./ruleset/zoo-cn-ip.mrs
    interval: 86400
    proxy: 主代理
```

要点：`format: mrs` 与 `behavior` 必须和文件内容配对（`domain` 配域名表、`ipcidr` 配 CIDR 表），
配错 mihomo 直接报错；`proxy` 不可省略。

**若要"每周三 04:00 拉取"**，`interval` 做不到（它是配置加载起算的秒级周期，且每天 04:17 的
`zoo-node-refresh.sh` 会重置计时器）。此时改成 `type: file` + cron，注意 `type: file` 时
**不能写 `url` 和 `interval`**：

```yaml
  zoo-gfw:
    type: file
    behavior: domain
    format: mrs
    path: ./ruleset/zoo-gfw-domain.mrs
```

```
0 4 * * 3 /root/zoo-rules-pull.sh >> /root/zoo-rules-pull.log 2>&1
```

拉取脚本要按 `manifest.json` 里**各文件的 md5** 判"是否变化"——不能用 manifest 整体 md5，
它含 `generated_at`，每天必变。

### 6.2 `rules` 顺序（严格优先级）

```yaml
rules:
  - RULE-SET,zoo-ads,REJECT
  - RULE-SET,zoo-private,DIRECT
  - RULE-SET,zoo-gfw,主代理
  - RULE-SET,zoo-cn,DIRECT
  - RULE-SET,zoo-cnip,DIRECT
  - IP-CIDR,192.168.0.0/16,DIRECT,no-resolve
  - IP-CIDR,10.0.0.0/8,DIRECT,no-resolve
  - IP-CIDR,172.16.0.0/12,DIRECT,no-resolve
  - IP-CIDR,127.0.0.0/8,DIRECT,no-resolve
  - MATCH,主代理
```

`zoo-gfw` 必须早于 `zoo-cn` / `zoo-cnip`：被墙域名解析后可能落在国内 CDN 的 IP 上，
若先命中 `cn-ip → DIRECT` 就会直连失败。`zoo-cnip` 放最后，且**不要加 `no-resolve`**
（fake-ip 下要靠它触发真实解析）。

`zoo-private.mrs` 是 domain 型，只含 `+.local` / `+.lan` 这类域名，**不含 `192.168.0.0/16`**，
所以后面那 4 条内网 `IP-CIDR` 必须补上，否则内网 IP 会掉进 `MATCH,主代理`。这 4 条加
`no-resolve` 是对的（目标是已知 IP，不需要解析）。

### 6.3 与 `zoo-node-refresh.sh` 的冲突（必读）

该脚本每天 04:17 用 heredoc **整体重写** OpenClash 的配置模板，
新加的 `rule-providers` / `rules` 若不写进模板，第二天就被抹掉（`router-watchdog-v2-plan.md` 待办第 18 项）。
两种落地方式：

1. 把上面的 provider 与 rules 段写进 `zoo-node-refresh.sh` 生成配置时用的 heredoc（单一来源，推荐）；
2. 单独维护 `router/rule-providers.yaml`，在 `zoo-node-refresh.sh` 生成 `lanfan.yaml` 之后
   合并进去，再 `mihomo -t` 校验、原子替换、重启 OpenClash。

改完必须 `mihomo -t` 通过才重启，避免把路由器搞成无网状态。

---

## 七、本地调试

```bash
# 只解析 + 阈值校验（不需要 mihomo）
python scripts/build_rules.py --out dist --skip-mrs

# 完整链路（Linux / WSL）
bash scripts/install-mihomo.sh .bin
python scripts/build_rules.py --out dist --mihomo .bin/mihomo

# 完整链路（Windows，本地已用 v1.19.31 验证通过）
powershell -Command "Invoke-WebRequest -UseBasicParsing -Uri https://github.com/MetaCubeX/mihomo/releases/download/v1.19.31/mihomo-windows-amd64-compatible-v1.19.31.zip -OutFile mihomo.zip; Expand-Archive mihomo.zip -DestinationPath .bin -Force"
python scripts/build_rules.py --out dist --mihomo .bin/mihomo-windows-amd64-compatible.exe
```

`dist/manifest.json` 可查：各源条数与跳过类型、白名单剔除数、上游 commit、每个文件的
md5/条数/体积/阈值、`gfw_cn_overlap`。

环境变量（都有默认值，一般不用动）：`MIHOMO_VERSION`、`RULE_PROXY_GROUP`、`MIN_GFW_DOMAINS`、
`MIN_MRS_BYTES`、`MIN_ADS_BYTES`、`MIN_PRIVATE_BYTES`、`MAX_SHRINK_RATIO`、`ENABLE_PRIVATE`、
`PUBLIC_BASE`、`BACKUP_BASE`、`PREVIOUS_MANIFEST`。

### 端到端校验（本地与线上都用这一套）

[`脚本/verify_rules.py`](../脚本/verify_rules.py:1) 做四段检查：静态（magic/md5/sha256/回读条数）、
`mihomo -t`、内核加载后的 `ruleCount`、真实规则命中。

```bash
# 验证本地 dist
python 脚本\verify_rules.py

# 验证线上 gh-pages（先拉到 dist-remote）
python 脚本\verify_rules.py --dir mihomo-rules\dist-remote --report mihomo-rules\verify-report-remote.json
```

命中用例固定为 6 个：`google.com`→`zoo-gfw`、`www.baidu.com`→`zoo-cn`、
`doubleclick.net`→`zoo-ads`(REJECT)、`localhost`→`zoo-private`、`223.5.5.5`→`zoo-cnip`、
`1.1.1.1`→`Match`。

---

## 八、注意事项

* **jsDelivr 缓存**：分支文件缓存约 12 小时，`@gh-pages` 更新可能滞后半天；日常用
  `raw.githubusercontent.com`（缓存约 5 分钟）并配 `proxy: 主代理`。
* **回滚**：`gh-pages` 每次都覆盖，所以回滚依赖 Actions artifact（保留 14 天）或
  `manifest.json` 里的 md5 对照。需要长期归档可自行打开 release 步骤。
* **`DOMAIN-KEYWORD` / 正则无法进 `domain` 型 mrs**（trie 只支持精确 / `.x` / `+.x` / `*.x`），
  这类条目会被丢弃并计入 `manifest.stats.gfw_skipped`；`classical` 型 behavior 不能被 mrs 导出，
  所以本仓库不使用它。
* **仓库不含任何节点/订阅信息**，只有公开规则与生成脚本。

---

## 九、已知状态（2026-11-30）

### 已验证

| 项 | 结果 |
|---|---|
| 本地 `dist/` 五个 mrs | magic / md5 / sha256 / 回读条数与 manifest 全等；v1.19.31 加载 5 provider 全 `File`；6/6 命中 PASS |
| 线上 `gh-pages`（commit `3b20a4c`） | 匿名 public 拉取全 200，四段校验全 PASS；RSS 31,660 kB |

### 待处理

1. **`router/rule-providers.yaml` 与 `router/rules.yaml` 未上线**（裸路 404）。
   `dist/router/` 里是有的，`build_rules.py` 也确实会写，问题在发布环节。
   排查方法：打开最近一次成功 run，看「生成 .mrs」步骤末尾的完成清单里有没有 `router/`；
   有则查 [`publish.sh`](scripts/publish.sh:39) 的 `cp -a`，没有则说明那次构建用的代码早于
   加入 router 输出的提交。
2. **构建内核已固定为 `v1.19.31`**（原先 `latest`，线上曾用 v1.19.34 构建）。
   改完需 `workflow_dispatch` 重跑一次，确认新 `manifest.json` 的 `mihomo_version` 变为 v1.19.31。
