# 全量视频来源查漏补缺 Action 设计

状态：设计稿（待独立评审）
日期：2026-12-31
范围：`zccrs/anifin-meta`（根仓 workflow + 年度仓 sidecar），不改变应用代码。

## 1. 目标与非目标

目标：新增一个独立的 GitHub Actions 定时 workflow，按周期遍历全库所有作品，
把每部作品的全部已播出分集重新查询一遍公开来源，把现有 `.sources.json`
里缺少的候选**追加**进去，用于查漏补缺。

- 不替代 `Airing metadata refresh`（每 30 分钟，只处理 `airing.json` 在播作品）和
  `Metadata collaboration`（每 2 小时，Bangumi 季度增量）。
- 不求快：以低请求速率换稳定，单次 run 有硬预算，靠多次 run 在一个周期内跑完全库。
- 必须全覆盖：目录里每一部作品在一个周期内都要被实际检查一次，并能用状态文件
  和覆盖率报告证明 `已检查 + 豁免 + 待检查 = 全库`，且待检查为 0。
- 只补缺：不删除、不重排已有候选，不降低已有默认源质量；没有新增候选时不写文件。

非目标：不下载种子/视频，不抓取需要登录或违反站点条款的页面，不修改应用运行时
配置（用户自定义 RSS 源不在元数据侧采集范围）。

## 2. 现状盘点（只读调研结论）

### 2.1 数据规模（2026-12-31 本地 checkout 实测）

- 根仓 `meta/2010`–`meta/2027` 共 18 个年度仓；合并目录约 **6,878 部作品**。
  其中 2011–2017 共约 3,690 部，2021–2026 共约 3,087 部，2027 预建 97 部，
  2010/2018/2019/2020 为 1–2 部占位。任务描述里的“2021–2027、约 7000 部”
  实际覆盖范围必须包含 2011–2017 历史仓，否则历史老剧会漏检。
- 有分集的作品 5,433 部，无分集作品 1,445 部。
- 有 `.strm` 目标（`episode_files()` 可识别的 `Season NN/*SxxExx.strm`）的作品
  **4,330 部**，对应 67,931 个分集目标；其中 1,103 部有目录分集但没有
  `.strm` 文件，无法生成逐集 sidecar。
- 现有 `.sources.json` 共 **19,729 个**，只覆盖 1,580 部目标作品
  （约占目标作品 36%、目标分集 29%）。历史年度尤其稀薄：
  2013 年 3 部作品有 sidecar、2015 年 9 部、2021 年 70 部。
- 现有 sidecar 里已出现 `batch: true` 候选 1,559 个文件、`acg_rip` 2,811 个文件、
  `anime_garden` 2,234 个文件、`bilibili` 5,478 个文件，说明格式和读取端已兼容
  合集候选与多来源。

### 2.2 现有管线

| 位置 | 职责 | 与本次相关的事实 |
| --- | --- | --- |
| `.github/workflows/airing-refresh.yml` | 每 30 分钟刷新在播作品 | `timeout-minutes: 180`；调用 `tools/run_metadata_sync.py --mode airing --apply`；`video_sources.py --limit 8` |
| `.github/workflows/collaboration.yml` | 每 2 小时季度同步 + 来源采集 | `timeout-minutes: 240`；`run_metadata_sync.py --mode collaboration`；`video_sources.py` 默认只补缺失 sidecar、不覆盖已有文件；支持手动 `backfill_bilibili_year` |
| `tools/run_metadata_sync.py` | 临时合并年度仓、运行脚本、按年份分类变更、提交年度仓并发布 `sync-outbox` bundle、提交根仓 | 根仓只能 push 自己；年度仓靠 `Apply metadata outbox` 用各自 token 快进；根仓推送失败会 rebase 重试；根仓状态文件会归到 root changes |
| `automation/video_sources.py` | 元数据侧来源采集器 | 站点：`mikan_cn`（HTML 番剧页 + RSS 补全 + 双镜像）、`dmhy`、`nyaa`、`anime_garden`、`anibt`、`bilibili`；ACG.RIP 只在根仓 `tools/collect_download_sources.py` 与 `app/engine.py`，meta 采集器未接入；`search()` 无全局限速；`collect_work()` 过滤合集候选；`SiteHealth` 仅在本 run 内对宿主级失败做熔断（连续 3 次） |
| `automation/refresh_existing_sources.py` | 已有 sidecar 的重扫合并 | 只合并不删除；但 `workers=8` 时每部作品并发查多个站点、每站最多 6 个别名，没有 per-source 限速；`merge_sources()` 会把整个列表按分数重排并把 `default_index` 固定为 0；无状态、无游标、无覆盖率、无失败重试队列；未接入任何 workflow |
| `automation/backfill_bilibili_sources.py` | 只补 B 站候选 | 保留旧顺序、保留 `default_index`、新候选按分数追加；这是本次合并语义的参考实现；同样无限速/状态 |
| `automation/bilibili_sources.py` | B 站搜索/番剧/UGC | 匿名 `buvid` + wbi 签名；`_search_result` 对 `-412/-352/-509` 和 `v_voucher` 有 3 次、0.35–0.45s 的重试，但没有全局节奏控制；可配 `BILIBILI_COOKIES` |
| `automation/meta_core.py` | 读写/原子写/provenance | `apply_writes()` 原子写；`merge_provenance()` 按 key 合并 `provenance/*.json` |
| `tools/ci_checks.py` | 元数据 CI | 校验 `.sources.json`：`schema=1`、整数 season/episode、`default_index=0`、sources 为对象数组、URL 必须 http(s)/magnet；结构校验允许空 sources，但 `metadata_health_checks` 会把电影/分集缺来源或来源为空计为健康度缺口（基线外为 error） |
| `automation/verify_sync.py` | 旧的全量同步校验 | 禁止自动修改已有 `.sources.json`；当前 workflow 未调用，但合并实现仍应只追加、不删除 |

### 2.3 应用侧“刷新能刷到更多”的原因（供设计对齐）

- 应用 `app/source_refresh.py` 每次刷新会按来源替换该来源的候选（`_persist_rss`
  对 touched 来源先删旧再写新），并支持合集候选（`batch`/`episode_range`）、
  B 站 UGC 展开（`persist_ugc_bili_sources`）和用户自定义 RSS 源。
- 元数据侧 `video_sources.py` 只写单集候选、跳过合集；`collect_work()` 只补缺，
  不会回头重扫已有 sidecar；`refresh_existing_sources.py` 虽然能重扫，但未接入
  workflow 且没有限速与覆盖保证。
- 因此历史老剧“应用里刷得到、元数据里很少”的根因是：**已有 sidecar 从未被
  全量重扫**，且新候选只在缺失文件时写入；不是采集器能力不足。

## 3. 总体设计

### 3.1 新增组件

1. `automation/source_limits.py`：per-source 限流器、退避重试策略、熔断器。
2. `automation/source_backfill.py`：全库查漏补缺主逻辑（清单、周期/状态、
   分片调度、合并写回、覆盖率校验、报告）。
3. `tools/run_source_backfill.py`：复用 `run_metadata_sync.py` 的临时合并工作区、
   变更分类、年度仓 outbox、根仓推送逻辑，跑一次有预算的 backfill。
4. `.github/workflows/source-backfill.yml`：定时 + 手动（默认小批量演练）workflow。
5. `docs/full-source-backfill.md`（本文）、`automation/README.md` 与
   `docs/ci-and-year-bootstrap.md` 的 workflow 表更新。

`video_sources.py` 与 `bilibili_sources.py` 做向后兼容的小改动：给 HTTP 入口
加可选 `gate` 参数（默认 `None` 时行为与现状完全一致，不影响 Airing 刷新）；
把 `acg_rip` 放到独立的 `OPTIONAL_SITES` 表（不加入 `SITES`/`EXTRA_SITES`，
仅显式传入 `sites`/`--sources` 时启用）；并补齐“确定性 0 条 vs 请求失败”的
可观测错误契约（见 §3.4.1）。

### 3.2 全覆盖单元、周期与状态

**覆盖单元是作品（work）**，而不是单个分集：一部作品被选中后，重扫它全部
可映射分集目标（`episode_files()` 里属于该作品的 `.strm` 对应的 sidecar 路径），
这样一次请求组就能覆盖该作品的所有集，避免按集重复查同一批搜索页。

目录清单来自合并后的 `catalog.json.gz`。每部作品在一次周期内落入以下状态之一：

| 状态 | 含义 | 是否计入“已覆盖” |
| --- | --- | --- |
| `ok` | 所有启用来源都给出了确定性响应（有结果或明确 0 条），并完成合并 | 是 |
| `ok_empty` | 该作品没有可映射分集目标（`no_episodes` / `no_strm` / `ambiguous_strm`），只做目录检查、不写 sidecar | 是（豁免，带原因） |
| `partial` | 至少一个启用来源本次不可用（超时/429/403/熔断/风控），作品已查到的部分已写入，但需要重试 | 否，进重试队列 |
| `error` | 作品级异常（解析/写盘失败等） | 否，进重试队列 |

“全覆盖”指**检查动作**覆盖全库：`ok + ok_empty + partial + error` 都表示该作品
被访问过；但验收要求的 100% 覆盖只统计 `ok + ok_empty`，`partial/error` 必须
在后续 run 重试清零，否则覆盖率报告明确给出未覆盖清单，不允许用“查过了但站点
挂了”冒充 100%。

分集目标映射沿用现有 `video_sources.episode_files()` / `refresh_existing_sources.py`
的约束：同一 `(work, season, ep)` 只有在恰好 1 个 `.strm` 对应 1 个 sidecar 路径时
才是可写目标（`len(paths) == 1`）；出现多个 `.strm` 的歧义作品记
`ok_empty/exempt=ambiguous_strm` 并列入报告人工复核，不猜写哪个文件。

**状态文件**：`automation/source-backfill/state.json`，提交在根仓
`zccrs/anifin-meta` 的 `master`（不是年度仓、不是 artifact/cache 作为真相源）。

理由：

- 需要跨年度仓的全局游标与覆盖率；放年度仓会变成 18 份状态合并。
- 根仓 `run_metadata_sync.py` 的 `classify_changes()` 会把 `automation/` 下
  的改动归到 root changes，随本次运行一起提交并 rebase 推送。
- artifact/cache 有保留期（artifact 默认 90 天、cache 7 天未访问即清），只能
  存日志和报告附件，不能作为断点续跑的唯一依据。

状态结构（示意）：

```json
{
  "schema": 1,
  "cycle": "2026-12",
  "cycle_started_at": "2026-12-01T00:00:00Z",
  "catalog_digest": "sha256:...",
  "updated_at": "2026-12-31T04:00:00Z",
  "sources": {
    "mikan_cn": {"enabled": true, "cooldown_until": 0},
    "bilibili": {"enabled": true, "cooldown_until": 1767240000}
  },
  "works": {
    "<work_id>": {
      "cycle": "2026-12",
      "status": "ok|ok_empty|partial|error",
      "exempt": "no_episodes|no_strm|ambiguous_strm",
      "last_checked_at": "2026-12-31T03:40:00Z",
      "attempts": 1,
      "next_retry_at": 0,
      "added": 3,
      "files_written": 2,
      "source_errors": ["nyaa: HTTP 429"]
    }
  }
}
```

- `works` 是唯一真相源：`attempts`、`next_retry_at`、`source_errors` 只存在
  `works[wid]`；报告里的 `retry_queue` 由 `works` 派生，不再双写。
- `catalog_digest` 是排序后的 `work_id` 列表哈希，**仅用于报告/审计记录目录
  变化，不触发周期切换**（否则每 2 小时 collaboration 同步新番就会重置周期）。
- 周期切换：仅当上一周期 `pending == 0 && blocked == 0`，或周期超过 90 天强制
  滚动时，以当前年月作为新 `cycle`（90 天是为 B 站 20s 慢速节奏下的最坏情况收敛
  留出的窗口，见 §3.3）；新周期开始时保留 `works` 但 `cycle` 不匹配即视为待检查，
  无需一次性重建 7000 条队列。
- 新作品：每次 run 重新读取目录，凡 `cycle != 当前周期` 的作品自动进入待检查；
  被目录删除的作品从统计中忽略。
- 断点续跑：每个 run 结束（包括到达 `--max-minutes` 软截止或异常退出）都把
  已完成作品的 `works[wid]` 和 `sources[*].cooldown_until` 写回状态文件；下次
  run 从“未在本周期检查 + 重试到期”的作品继续。
- 重试：`partial/error` 的 `next_retry_at` 退避 2h → 12h → 1d；同一周期每部
  作品最多重试 3 次，仍失败则保留 `partial` 并在报告中列为阻塞项（下个周期
  继续）。站点级熔断导致的 `partial` 不增加作品尝试次数，等站点恢复后优先
  重试。
- 来源冷却跨 run 持久化：B 站 `v_voucher`/`-412`、403/Cloudflare 等写入
  `sources[site].cooldown_until`（B 站风控 30 分钟/1800s、403 30 分钟）；冷却期内
  该来源跳过请求，不 sleep 白耗 Actions 时长；受影响的待检查作品留在
  pending/重试队列，冷却结束后再查。

**覆盖率证明**：`python3 automation/source_backfill.py --root <meta> --verify-coverage`
只读计算并输出：

- `total_works`（目录作品总数）、`covered`（`ok`，所有来源确定性成功）、
  `exempt`（`ok_empty`：`no_episodes`/`no_strm`/`ambiguous_strm`）、`pending`
  （本周期未检查或已到期但尚未完成）、`blocked`（本周期已用尽重试仍
  `partial/error`）；四类互斥且
  `covered + exempt + pending + blocked == total_works`；
- `inspected = covered + exempt`，`coverage_ratio = inspected / total_works`；
- 按年度分组的同口径数字；
- 100% 要求 `pending == 0 && blocked == 0`（此时 `inspected == total_works`）；
- 非 100% 时列出未覆盖 `work_id`/标题/路径/原因，并以非零退出码失败。
报告写入 `automation/source-backfill/latest-report.json`（每次 run 覆盖）并上传
为 Actions artifact（完整日志）。

### 3.3 分片与调度

- **按缺口优先级 + 批次上限**：待检查作品先按 `(retry, gap_rank)` 分层，
  其中 `gap_rank` 为整季无来源（0）、逐集缺
  来源（1）、来源齐全（2）；同一层内按年份轮转交错（每年先取缺口集数最多
  的作品，再按 path/work_id 稳定排序），既不会让历史年份的存量缺口排在
  新番后面，也不会让近期缺口被历史队列饿死。每次 run 取前 `--limit N` 部；
  `--only-year 2021` 可做单年演练，`--only-work-id <id>` 可定向回填指定作品。
  批次上限让单次 run 请求量可控，`--max-minutes` 到点后未开始的作品记入
  `run.not_started` 留给下一轮。
- **默认批量**：手动 `workflow_dispatch` 默认 `dry_run=true`、`limit=10`；
  定时 run 默认 `limit=100`、`--max-minutes 90`（实际请求量由 per-source
  限速与软截止控制）。报告新增 `backlog`：按缺口类别统计**全目录**非豁免
  作品（不受 `--only-year`/`--only-work-id`/deferred 过滤影响），并列出前
  20 个整季无来源/逐集缺口作品，供 CI summary 与人工巡检使用。
- **周期时长估算（按串行实现修正）**：`collect_work()` 对所有来源串行执行，
  B 站单部作品最多约 10 次番剧搜索 + 6 次 season_episodes + 12 次视频搜索
  （≈28–30 次请求，不含缓存命中的 wbi/buvid）。2026-12-31 16:20 口径：B 站
  默认最小间隔 **20s**（保留 0–20% 抖动，实际 20–24s/次）、并发 1，不设
  per-run 请求预算，`--max-minutes 90` 是唯一软截止；90 分钟最多约 270 次
  B 站请求/轮（≈10 部/轮，按最坏 28–30 次/作品估算），慢速刷完全库。
  单部作品会完整跑完（不会被中途截断）；其它来源（Mikan 3–5 次、
  DMHY/Nyaa 各最多 4–6 个别名、AnimeGarden/AniBT 各 1 次）按最小间隔 1.5–2s，
  单部作品约 30–90s，与 B 站并发受限在 90 分钟软截止内。
  **收敛校验**：20s×1.2 抖动下最坏约 225 次/轮，12 run/天 × 90 天周期
  × 225 = 243,000 次（按 270 次/轮算 291,600）> 当前 7,400 部目标作品
  × 30 次 ≈ 222,000 次；且 1,080 run × `limit=100` = 108,000 作品槽 >
  7,400 部，因此 `CYCLE_MAX_AGE=90d` 下单周期可把 `pending` 清零、
  `verify-coverage` 可通过。
  其它来源请求与 B 站并行推进；同一作品仍要等其 B 站请求完成才记 `ok`。
- **不一次跑全量**：单 job 永远有 `--max-minutes` 软截止和 `--limit` 硬上限；
  到截止时间不再领新作品，等当前作品完成后落盘退出。

### 3.4 各来源限流与重试

统一由 `automation/source_limits.py` 提供：

- 每个来源一个进程内令牌桶/最小间隔 + 并发信号量（同一 host 同时只允许 1 个
  在途请求）；所有 worker 共享，跨作品不会叠加放大。
- 每个请求带随机抖动（0–20%），超时 15–20s；非 HTTPError 的宿主级失败沿用
  `SiteHealth` 思路，连续 3 次即在本 run 熔断该来源。
- 429/503：读取 `Retry-After`，否则指数退避 5s → 15s → 45s（带抖动），单 URL
  最多 2–3 次；403/Cloudflare 挑战不重试，直接熔断来源本 run。
- 请求只走现有公开搜索/RSS/API 入口，不下载 `.torrent`，不并发扫页面，不绕过
  登录/验证码；UA 使用现有 `AnifinMetadata/1.0 (+https://github.com/zccrs/anifin-meta)`。
- 一个来源熔断只影响该来源；作品标记 `partial` 并进重试队列，不把该作品算作
  已完成覆盖。
- 熔断/风控冷却写入状态文件的 `sources[site].cooldown_until`，跨 run 生效，
  进程内不 sleep 长等待。
- **不设 per-source 每轮请求预算**（2026-12-31 16:20 口径）：`--max-minutes 90`
  是唯一软截止，一次 Action 能跑多少算多少；因此单作品需要 25–30 次请求也能
  完整跑完，不会因预算截断而永久停在同一步。顶层短路（冷却中/熔断已死）通过
  `gate.note_skip()` 计入统计，报告 `sources.<site>.skipped_cooldown` /
  `skipped_dead`；这些 `skipped_*` 均不触发 `record_fatal`，也不调用
  `record_ok` 清空已有失败计数。

| 来源 | 现有入口/请求形态 | 现状问题 | backfill 策略 |
| --- | --- | --- | --- |
| 蜜柑 `mikan_cn` | `/Home/Search` HTML → `/Home/Bangumi/<id>` HTML → 字幕组行 → 补全搜索；RSS 镜像 `mikanime.tv`/`mikanani.me` | 每部作品 3–5 次请求，无节奏控制，双镜像会重复打 | 最小间隔 2s，并发 1；镜像共用同一令牌桶；HTML 页失败先切镜像再熔断 |
| 动漫花园 `dmhy` | `/topics/rss/rss.xml?keyword=` | 每别名一次请求，workers=8 时瞬时放大 | 最小间隔 2s，并发 1；最多 4 个别名；403/5xx 退避并熔断 |
| ACG.RIP `acg_rip` | `/.xml?term=`（根仓 `engine.acg_rip_search`；meta 采集器未接入） | 历史状态里多次 `URLError`/`skipped_dead_host`；meta 侧缺实现 | 放在独立 `OPTIONAL_SITES`（不加入 `SITES`/`EXTRA_SITES`，不影响 Airing/Collaboration）；**默认 disabled**，仅显式 `--sources` 或工作流输入开启；最小间隔 2s |
| Nyaa `nyaa` | `/?page=rss&q=&c=1_0` | 无节奏控制；Cloudflare 可能 403 | 最小间隔 2s，并发 1；最多 4 个别名；403 立即熔断 |
| AnimeGarden `anime_garden` | `GET /resources?subject=<bgm_id>&pageSize=200&duplicate=false` | 按 Bangumi id 一次请求；无 pacing | 最小间隔 1.5s，并发 1；无 bgm_id 直接跳过并记录 |
| AniBT `anibt` | `GET /api/anime/groups?bgmId=` | 同上 | 最小间隔 2s，并发 1 |
| Bilibili `bilibili` | 搜索/番剧季/UGC 接口，wbi 签名 + 匿名 buvid | 每作品多次接口调用；`-412/-352/-509`/`v_voucher` 风控；实测 2026-12-31 15:25Z 真实 run 仅 3 次请求即 v_voucher，25 部全 partial | 最小间隔 **20s**（0–20% 抖动 → 20–24s/次），并发 1；启用 gate 时关闭 `_search_result` 内部 0.35s 短重试，遇 `v_voucher`/`-412` 立即熔断并写 `cooldown_until=now+1800s`（跨 run 持久化）；**不设 per-run 请求预算**，`--max-minutes 90` 唯一软截止（≈270 次/轮、≈10 部/轮）；`BILIBILI_COOKIES` 可选；同一 run 不并发打 B 站 |

### 3.4.1 错误可观测契约（修改现有采集器，默认行为兼容）

现有 `video_sources.py` 多处 `except Exception` 静默 `return []`，无法区分“站点
明确返回 0 条”和“站点请求失败”，会破坏 `ok`/`partial` 与覆盖率语义。落地时
必须同时修改：

- `_mikan_bangumi_items(aliases, year=None, errors=None, gate=None)`：搜索 HTML、
  番剧页、补全搜索、双镜像的异常都记录到 `errors`（带 HTTP 状态码/异常类型）；
  所有镜像都失败且无结果时不得被当成确定性 0 条；无 `errors` 的旧调用方行为
  保持兼容（返回列表）。
- `_anime_garden_items(bgm_id, errors=None, gate=None)` 与
  `_anibt_items(bgm_id, errors=None, gate=None)`：请求异常记录到 `errors` 并
  返回 `[]`；无 `bgm_id` 视为确定性跳过（记 `skipped_no_id`，不算错误）。
- `collect_work()`：mikan_cn/anime_garden/anibt 也接入 `errors` 与
  `site_health`/gate 的 `record_ok/record_fatal`；dmhy/nyaa 等异常保留 HTTP
  状态码（如 `nyaa: HTTP 429`）；403/429/5xx 与宿主级失败都算 source error 并
  触发熔断（仅查询级 4xx 如 404 不算 fatal）。gate 只把“HTTP 200 且成功解析
  （含 0 条）”计为确定性成功。
- `bilibili_sources.py`：`_search_result()` 在 gate 启用时短路内部 0.35–0.45s
  重试，直接把 `-412/-352/-509`/`v_voucher` 作为可识别错误抛出（由 gate 写
  冷却并统计）；`_season_candidates()` 不再 `except Exception: continue` 吞掉
  `search_bangumi()` 异常，而是把错误加入 `collect_for_work()` 返回的 `errors`。
  无 gate 时保持现有重试/返回语义，既有测试不变。

错峰与并发组：workflow 定时 `23 */2 * * *`（避开 Airing 的 `:11/:41`、
Collaboration 的 `:17`、Align 的 `:53`、Metadata CI 的 `05:37`）。**使用独立的
`concurrency: source-backfill-${{ github.ref }}`（cancel-in-progress: false）**，
不与 Airing/Collaboration 共用并发组——GitHub 同一并发组最多 1 个运行中 + 1 个
排队中，再叠加第三个 workflow 会导致排队中的任务被取消。

outbox 冲突策略（因为独立并发组可能与 Airing/Collaboration 重叠）：

1. `tools/outbox.py` 增加合并发布函数（如 `publish_outbox(..., merge=True)`）：
   发布前 fetch 现有 `origin/sync-outbox`，保留其它年度仓尚未消费的 bundle，
   只覆盖本次涉及的年度仓；用非 force（或基于当前 outbox commit 的快进）推送，
   冲突时重试/放弃本次发布，不丢其它 workflow 的 bundle。
2. `run_source_backfill.py` 启动时读取 `origin/sync-outbox/outbox/` 中仍存在的
   bundle 文件名：若某年度仓有未消费 bundle，本次跳过该年度（报告记
   `deferred_years`，不改其状态）；发布前再检查一次，若期间出现同年度冲突
   bundle，放弃该年度发布并把这些作品保持为未完成（不记 `ok`）。
3. **先发布年度仓 outbox，再提交根仓状态/报告**（与 `run_metadata_sync.py` 现有
   顺序相反，专用于本 workflow）：outbox 发布失败则不提交 `ok` 状态；若根仓
   提交失败但 outbox 已发布，年度仓 sidecar 已更新、状态未推进，下次 run 会
   幂等重扫这些作品（不会产生重复候选），不会出现“状态说 ok 但年度仓没收到”。

### 3.5 GitHub Actions 时长与多 job/多 run

- 单 job 硬上限 `timeout-minutes: 120`（远低于 6h 上限）；脚本 `--max-minutes 90`
  软截止，留出 checkout/提交/推送时间。
- 可续跑靠提交到根仓的状态文件，不依赖同一个 job 或同一个 run 存活；每个 run
  独立完成“检查一批 → 写 sidecar → 合并发布 outbox → 更新根仓状态/报告”。
- **不采用 matrix 并行跑多批**（最小实现）：年度仓变更通过 `sync-outbox` 发布，
  多个 job 并发发布会互相覆盖（即使改为合并发布也会争抢同一分支）；同时全局
  限速预算会被多 job 放大，增加封禁风险。用“多次 run”串行推进更安全。
- 若后续周期太长需要并行：按年度拆 matrix（最多 18 个年度 job），每个 job 只
  处理自己年份并把结果写 artifact，由单独的 merge job 汇总状态、逐个年度生成
  outbox bundle；同时必须把 per-source 速率按 job 数切分。当前默认批量下不需要。
- 工作流步骤：
  1. `actions/checkout@v4`（`submodules: recursive`）；
  2. `actions/setup-python@v5`（3.12）；
  3. 跑新增的 `automation/test_source_backfill.py`（快速单测，不联网）；
  4. 运行 `python3 tools/run_source_backfill.py --apply --limit ... --max-minutes ...`
     （手动默认 dry-run：只统计不写盘、不提交）；
  5. 写 `$GITHUB_STEP_SUMMARY`（本次/周期覆盖率表），上传 report/log artifact；
  6. 先合并发布年度仓 outbox（冲突则跳过/放弃对应年度），成功后再提交根仓
     状态/报告（复用 `run_metadata_sync.py` 的分类与 `push_root_commit()` 的
     rebase 重试）。
- 权限只用 `GITHUB_TOKEN`（`contents: write`），不使用个人 PAT；年度仓仍由各仓
  `Apply metadata outbox` 快进。可选 Secret 仅现有 `BILIBILI_COOKIES`。

### 3.6 幂等与合并规则

复用 `video_sources.collect_work()` 采集，新增只追加的合并函数
`merge_missing_sources(existing_doc, new_candidates)`：

1. 候选去重身份沿用现有实现：
   `(source, release_title, infohash or magnet or torrent_url or page_url)`；
   另外对同来源按规范化 infohash（40 位 hex / base32 归一）去重，避免同一资源
   因标题不同重复追加。
2. 已有 `sources` 的顺序、内容、`default_index` **原样保留**（不重排、不改默认
   源）；`batch`/`episode_range`/`bili_ep` 等已有字段不删不改。
3. 新候选先按 `(-score, -size)` 排序，再追加到列表尾部；`default_index` 保持
   原值（现有文件均为 0，满足 CI `default_index==0` 校验）。
4. 已有 sidecar：保留全部未知字段与 `license`/`provenance`；更新
   `provenance.sites` 为并集。缺失 sidecar：用 `video_sources.source_document()`
   创建（含 license/provenance）。
5. 没有任何新候选时不写文件；同一批重跑第二次应产生 0 个 diff（幂等）。
6. 不删除文件、不删除候选、不改写 `.ugc.sources.json`；只处理 `.strm` 对应的
   `.sources.json`。
7. 每个改动文件同步更新根仓 `provenance/episode_sources.json`（只更新变更路径，
   沿用 `meta_core.merge_provenance`）。
8. 写盘走 `meta_core.apply_writes()` 原子替换；路径经 `ensure_relative()` 校验。

与 `verify_sync.py` 的关系：该脚本禁止“修改已有 `.sources.json`”，当前 workflow
未调用它；本次只做追加不改已有候选，但仍会同步检查 `ci_checks.py` 的结构校验
（schema/default_index/URL）。若后续启用 `verify_sync`，需要为“仅追加”的
sidecar 变更加白名单或改用专门的增量校验。

### 3.7 可审计报告

每次 run 产出（提交 `automation/source-backfill/latest-report.json` + artifact）：

```json
{
  "schema": 1,
  "generated_at": "2026-12-31T09:23:00Z",
  "cycle": "2026-12",
  "catalog_digest": "sha256:...",
  "catalog": {"total_works": 6878, "target_works": 4330, "exempt": 2548},
  "cycle_coverage": {
    "total": 6878, "covered": 0, "exempt": 2548, "inspected": 2548,
    "pending": 4330, "blocked": 0, "ratio": 0.3704, "missing_count": 4330,
    "by_year": {"2021": {"total": 762, "covered": 0, "exempt": 0,
                         "pending": 762, "blocked": 0}},
    "cycle_rolled": false
  },
  "run": {
    "selected": 25, "attempted": 11, "ok": 9, "partial": 1, "error": 1,
    "not_started": 14, "added_candidates": 80, "files_created": 9,
    "files_updated": 20, "works_with_new": 11, "deferred_cooldown": 0
  },
  "sources": {
    "mikan_cn": {"requests": 90, "ok": 88, "empty": 10, "errors": 2, "rate_limited": 0, "disabled": false, "skipped_cooldown": 0, "skipped_dead": 0, "cooldown_until": ""},
    "nyaa": {"requests": 60, "ok": 58, "empty": 5, "errors": 2, "rate_limited": 1, "disabled": false, "skipped_cooldown": 0, "skipped_dead": 0, "cooldown_until": ""},
    "bilibili": {"requests": 263, "ok": 250, "empty": 10, "errors": 3, "rate_limited": 1, "disabled": false, "skipped_cooldown": 0, "skipped_dead": 0, "cooldown_until": "2026-12-31T09:53:00Z"}
  },
  "retry_queue": [
    {"work_id": "...", "title": "...", "path": "...", "attempts": 1,
     "next_retry_at": "2026-12-31T11:23:00Z", "errors": ["nyaa: HTTP 429"]}
  ],
  "deferred_years": ["2021"],
  "missing_for_coverage": ["<work_id> ..."]
}
```
- 字段口径：顶层没有 `run_id/started_at/finished_at/elapsed_seconds`，时间见
  `generated_at`；`run.attempted = ok + partial + error`，`selected = attempted +
  not_started`（`not_started` 是本轮因 `--max-minutes` 到点未开始、留待下一轮的作品）；
  候选与写盘统计平铺在 `run` 内（`added_candidates/files_created/files_updated/
  works_with_new`），没有独立 `added` 对象。

- `$GITHUB_STEP_SUMMARY` 展示本次跑了多少、补了多少、周期还剩多少、失败重试队列
  前 N 条与按年度覆盖表。
- `retry_queue` 由 `state.json` 的 `works` 派生（单一真相源）；`deferred_years`
  记录因未消费 outbox bundle 或发布冲突而本次跳过的年度。
- 覆盖率验收命令 `--verify-coverage` 独立于采集，可在本地或 Actions 里只读运行。
- 报告不记录 cookies/token；`BILIBILI_COOKIES` 仅通过环境变量传入。

## 4. 最小可运行实现计划（设计通过后落地）

1. `automation/source_limits.py`：`RequestGate`（per-source 最小间隔、并发 1、
   抖动、429/Retry-After 退避、连续失败熔断）+ `SourceStats` 统计。
2. `automation/source_backfill.py`：
   - 读取合并 `catalog.json.gz`、`episode_files()`、状态文件；
   - 选批（未检查 + 到期重试，按 year/path/id 排序，`--limit` / `--only-year`）；
   - 调 `video_sources.collect_work(..., gate=gate)` 采集全部目标分集；
   - `merge_missing_sources()` 只追加写回，更新 provenance；
   - 更新状态/重试队列/报告，`--verify-coverage` 只读校验；
   - `--dry-run` 不写任何文件。
3. `automation/video_sources.py` + `automation/bilibili_sources.py`：HTTP 入口
   注入可选 `gate`（默认 `None` 保持现状）；`_mikan_bangumi_items()` /
   `_anime_garden_items()` / `_anibt_items()` / `_season_candidates()` 补错误
   契约；`collect_work()` 保留 HTTP 状态码并按 403/429/5xx/宿主失败触发熔断；
   `bilibili_sources._search_result()` 在 gate 启用时短路短重试。`acg_rip` 放
   独立 `OPTIONAL_SITES`，不加入 `SITES`/`EXTRA_SITES`，仅显式 `sites` 启用。
4. `tools/outbox.py`：增加合并发布（保留其它年度仓未消费 bundle、冲突检测，
   非破坏性推送）。`tools/run_source_backfill.py`：复用 `run_metadata_sync.py`
   的 `assemble_work()`/`classify_changes()`/`update_meta_repo()`/
   `push_root_commit()`；先合并发布 outbox，再提交根仓状态/报告/provenance；
   启动和发布前检查 pending outbox bundle，跳过/放弃冲突年度。只允许新增/追加
   `.sources.json` 与根仓状态/报告/provenance。
5. `.github/workflows/source-backfill.yml`：
   - `schedule: '23 */2 * * *'`，`workflow_dispatch` 默认 `dry_run=true`、
     `limit=10`；
   - 独立 concurrency group `source-backfill-${{ github.ref }}`，不与
     Airing/Collaboration 争抢排队位；
   - `timeout-minutes: 120`，定时 run `--limit 100 --max-minutes 90 --apply`；
   - 上传 report artifact 与 step summary；不引入 PAT。
6. 测试 `automation/test_source_backfill.py`（不联网，mock 搜索/时钟）：
   - 状态/周期/豁免/覆盖率：全库计数、100% 校验、未覆盖清单、断点续跑、
     B 站默认 20s 节奏且无 per-run 请求预算（>20 请求作品/多作品都能完成，
     仅 max-minutes 截止）、`CYCLE_MAX_AGE=90d` 容量收敛、B 站风控冷却
     默认 1800s、
     `catalog_digest` 变化不重置周期、`ambiguous_strm` 豁免、`pending/blocked`
     互斥计数；
   - 合并幂等：旧顺序与 `default_index` 保留、只追加、二次运行 0 写、不删候选；
   - 错误契约：站点静默异常不再算确定性 0 条，HTTP 403/429/5xx 带状态码触发
     熔断与 `partial`，B 站风控写跨 run `cooldown_until` 且不内部短重试；
   - 限流：per-source 串行/最小间隔（B 站默认 20s + jitter）、429 退避、熔断后
     作品 `partial` 进重试；顶层 skip 计入 `sources.*.skipped_cooldown` /
     `skipped_dead` 且端到端出现在报告；`skipped_*` 在通用/special/bilibili
     路径均不触发 `record_fatal`、不清 `record_ok` 已有计数；B 站风控冷却
     默认 1800s；`_get_json` 中途 skip 保留原始 marker；
   - outbox：合并发布保留其它年度 bundle、同年度冲突跳过且不记 `ok`、发布失败
     不推进状态、发布成功但根仓提交失败可幂等重扫；
   - 报告字段（真实 `build_report` 结构，含 `not_started`）与 dry-run 不写盘。
   - 顶层 skip 统计：`skipped_cooldown`/`skipped_dead` 均计入 `sources.*` 且不触发
     `record_fatal`。
   更新 `automation/test_workflows.py` 断言新 workflow 使用 submodule、outbox
   发布、无个人 token、默认 dry-run。
7. 文档：`automation/README.md` 增加新 workflow 说明，`docs/ci-and-year-bootstrap.md`
   workflow 表增加一行。

## 5. 验收口径

- 演练：手动 dry-run `limit=10`，报告显示 10 部作品全部完成、请求数/耗时/
  各来源统计正常、0 风控；随后 apply 小批量，检查 diff 只包含新增 `.sources.json`
  或已有文件追加候选，`default_index` 不变，年度仓只经 outbox 变更。
- 覆盖：跑完一个完整周期后，`--verify-coverage` 输出 `covered + pending + blocked
  + exempt = total` 且 `pending=0, blocked=0`，按年度表与未覆盖清单为空；
  报告同时列出“无任何公开候选”的作品数量供人工复核（这些作品仍算已覆盖）。
- 限流：Actions 日志/报告中每来源请求间隔符合配置（B 站 ≥20s），无 429/403
  爆发；熔断/风控冷却事件在报告、`sources.*.cooldown_until` 与重试队列可见；
  不设 B 站 per-run 请求预算，单轮耗时由 `--max-minutes 90` 软截止（名义
  ≈270 次、含 20% 抖动最坏约 226 次；未开始作品记 `run.not_started`）。
- 周期收敛：默认配置（12 run/天、limit=100、B 站 20s、`CYCLE_MAX_AGE=90d`）
  一个周期内 `pending` 与 `blocked` 可清零，`--verify-coverage` 通过。
- 幂等：同一批作品连续跑两次，第二次 `files_created=0, files_updated=0`。
