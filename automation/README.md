# Metadata collaboration

> 拆分仓库版本：默认分支的 `Metadata collaboration` 和 `Airing metadata refresh` 通过 `tools/run_metadata_sync.py` 在临时合并工作区运行旧同步脚本，并把各年度仓/媒体仓的变更以 fast-forward bundle 发布到根仓 `sync-outbox` 分支；各年度仓和媒体仓的 `Apply metadata outbox` workflow 用自己的 `GITHUB_TOKEN` 拉取并推进本仓 `main`。Actions 中不再存放个人 PAT（`META_SYNC_TOKEN` 已撤销），只使用最小权限的内置 `GITHUB_TOKEN`；根仓 `Align metadata gitlinks` 定期把 `meta/<year>` gitlink 对齐到年度仓 `main`。新年度仓创建由本地 `gh auth` 执行（`tools/bootstrap_year.py`）。元数据镜像由 `Build metadata image` workflow 构建。旧的根目录布局工作流保留在 `legacy-full` 分支。

The **Metadata collaboration** workflow runs every two hours on the default
branch. It queries Bangumi for the previous, current and next anime quarters,
updates missing aired episodes for matched works, and discovers new TV/WEB
works in the current and next quarters. Existing curated metadata is preserved.
Ambiguous matches and multi-season/cross-quarter matches are skipped and logged.
The source collector scans the entire catalog for missing per-episode
`.sources.json` files. It searches Mikan, DMHY, ACG.RIP, Nyaa RSS, AnimeGarden,
AniBT and Bilibili; official Bilibili seasons contribute episode lists and UP
videos contribute single-episode/4K remaster candidates (`source: "bilibili"`,
`direct: true`, `bili_ep`). It never replaces existing source files and does
not download video files. Ambiguous titles, wrong season numbers, compilations
and clips without a clear episode number are skipped. Searches also try the
original-language title taken from episode file names (romaji names that the
catalog title and `tvshow.nfo` often lack), and a site that fails to connect is
not retried for the remaining aliases.

Bilibili search works anonymously with visitor `buvid3`/`buvid4` cookies
obtained automatically from the fingerprint endpoint; login cookies are optional
and can be supplied with the `BILIBILI_COOKIES` (or `ANIFIN_BILI_COOKIES`) secret
when risk control (`v_voucher`) appears. `automation/backfill_bilibili_sources.py`
merges Bilibili candidates into existing year-repo sidecars without removing or
reordering old entries (`--root <year repo> [--workers N] [--limit N] [--apply]`).

Each run processes at most 30 works with missing sources, using three workers.
New missing episodes are eligible immediately. Unsuccessful searches are retried
after six hours when a site failed, or seven days when no candidates were found.
Progress and retry times are stored in `video-source-state.json`. Site blocking,
changed RSS formats and unavailable releases can leave episodes without sources.

## Full source backfill (查漏补缺)

`source-backfill.yml` is a separate scheduled workflow for historical/catalog
coverage. It does not replace the Airing refresh. Each bounded run selects a
bounded batch of works (scheduled default 100 with a 90-minute soft deadline,
manual dispatch default dry-run with 10) and rescans all of their `.strm`
episode targets, appending only new candidates to existing `.sources.json`
files (existing order, `default_index`, `batch`/`bili_ep` and unknown fields
are preserved; nothing is deleted). The queue prioritises whole-season
zero-source gaps, then episode gaps, then complete works, and interleaves
years inside each tier so legacy and recent gaps both advance;
`--only-work-id` can target specific works.
See [docs/full-source-backfill.md](../docs/full-source-backfill.md) for the
full design.

- State/cursor: `automation/source-backfill/state.json` in the root repo;
  report: `automation/source-backfill/latest-report.json` plus the Actions
  artifact and step summary. State is the single source of truth for the
  cycle, per-work status/attempts/next retry and source cooldowns.
- Coverage: every catalog work is classified as covered (`ok`), exempt
  (`no_episodes`/`no_strm`/`ambiguous_strm`), pending or blocked.
  `python3 tools/run_source_backfill.py --verify-coverage` fails unless
  `pending == 0 && blocked == 0` and prints per-year counts and missing IDs.
- Pacing: `automation/source_limits.py` enforces one in-flight request per
  source with a minimum interval (mikan/dmhy/nyaa/anibt/bilibili 2s,
  anime_garden 1.5s), exponential backoff/Retry-After on 429/5xx, and
  per-source cooldowns persisted across runs. `acg_rip` is an opt-in source
  (`--sources ...` or workflow input) and is not enabled in Airing sync.
- Publishing: annual sidecars go through the merged `sync-outbox` publisher
  first; the root state/report commit happens only after a successful outbox
  publish. Years with an unconsumed outbox bundle are deferred to a later run.

## Danmaku

The workflow matches works against the Bilibili season index and stores
per-episode XML sidecars by default. It handles up to 10 works per run with
retry tracking. Review the provider's terms and redistribution rights before
publishing collected data.
Optionally, `DANMAKU_FEED_URL` can point to an authorized licensed feed instead;
the feed format is described below.

Set the Actions secret `DANMAKU_FEED_URL` to an HTTPS URL template containing
`{bangumi_id}`, for example `https://your-feed.example/works/{bangumi_id}`.
Optionally set `DANMAKU_FEED_TOKEN` for a bearer credential. The endpoint must
return JSON in this format (the values below are illustrative):

```json
{
  "bangumi_id": 123,
  "source": {
    "name": "Authorized feed",
    "url": "https://your-feed.example/",
    "license": "License permitting public redistribution"
  },
  "episodes": [{
    "season": 1,
    "episode": 1,
    "format": "json",
    "revision": "1",
    "data": {"comments": [{"p": "1.20,1,16777215,42", "m": "Example"}]}
  }]
}
```

Use `format: "xml"` with the complete XML document as a string to preserve XML
attributes and structure. Additional episode, source and payload fields are
retained. Map seasons and episode numbers to the catalog. Responses exceeding
32 MiB are rejected without truncation. The job checks up to 10 mapped works per
run, retries failures after six hours and rechecks successful works after seven
days. It only updates its own unchanged files and preserves manual edits.
Works without an unambiguous Bangumi ID are skipped. Anifin exposes supported
sidecars through the episode detail download endpoint.

The [Dandanplay usage terms](https://doc.dandanplay.com/open) prohibit bulk
danmaku downloads and database harvesting. Do not point this scheduled importer
at that API without explicit permission for the intended bulk use and public
redistribution. Its recommended `withRelated=true` option does not grant those
rights. See the provider's terms and each payload's license before publishing.

## Cast and subject mapping

`sync_cast.py` imports Bangumi character/voice-actor data into per-work
`cast.json` sidecars and `cast/*.webp` avatars in bounded batches (30 works per
run, 7-day refresh). Works are matched to a Bangumi subject from the curated
`automation/bangumi-state.json` / `tvshow.nfo` ids first. Only when neither
provides an id does it fall back to the local `bangumi_tmdb.json` /
`tmdb_ids.json` cross-site indexes: the TMDB id must resolve to exactly one
Bangumi subject, the work must be single-season, and the subject's target
season (if declared) must match. Ambiguous or conflicting mappings are skipped
and left untouched.

## Configuration

In the repository's **Settings → Secrets and variables → Actions**:

| Name | Location | Purpose |
| --- | --- | --- |
| `AI_API_KEY` | Secret | Optional OpenAI-compatible API key |
| `AI_API_BASE` | Variable | API base URL, e.g. `https://api.openai.com/v1` (default) |
| `AI_MODEL` | Variable | Model name, required when a key is set |
| `AI_FALLBACK_MODELS` | Variable | Optional comma-separated fallback models on the same API base/key |
| `AI_FALLBACK_API_BASE` | Variable | Optional second OpenAI-compatible API base for translation fallback |
| `AI_FALLBACK_API_KEY` | Secret | Optional API key for `AI_FALLBACK_API_BASE` |
| `AI_FALLBACK_MODEL` | Variable | Model for `AI_FALLBACK_API_BASE` |
| `BILIBILI_COOKIES` | Secret | Optional Bilibili login cookies for source collection (anonymous buvid works by default) |
| `TMDB_API_KEY` | Secret | Optional TMDB key; without it the scheduled image batch still fills Bangumi posters and skips episode stills |

When configured, the translator calls `POST /chat/completions` for new text
that does not appear to be Chinese. Without a key, source text is retained.
When the translation endpoint is rate limited or unavailable, the run preserves the original text, records the skipped translation, and skips further translation calls for that run so metadata collection can still commit. Malformed translation responses still fail the run before any commit. Configure a trusted endpoint
because source text is sent to it. No API key is written to the repository.

Inside `Full source backfill`, a translation HTTP 429 with a long `Retry-After`
(for example OpenCode's one-hour free-tier `FreeUsageLimitError`) is not
retried inside the batch. The run records the provider error and
`retry_after`, persists `automation/translation-state.json` with a cooldown,
and exits translation quickly; runs inside the cooldown window (for example
manual dispatches or local runs) skip the exhausted endpoint, while the next
scheduled run after expiry retries it. The run also tries `AI_FALLBACK_MODELS` and a
separately configured `AI_FALLBACK_API_BASE`/`AI_FALLBACK_API_KEY`/
`AI_FALLBACK_MODEL` before falling back to local `agy`. When neither an
alternate backend nor local `agy` is available, pending fields keep their
`untranslated` markers and do not block image or source publication. Free
models on the same OpenCode account share the free usage limit; a paid model
needs OpenCode balance or a Go subscription, and a different provider needs
its own fallback variables.

Use **Actions → Metadata collaboration → Run workflow** for a manual run.
Dry-run is enabled by default. Disable it to write and push changes.
Dry-runs still contact Bangumi, source sites and the configured AI endpoint,
which may incur API charges.

The `Full source backfill` schedule also handles a small media and translation
batch in the same outbox transaction: at most five works, at most twenty
episode stills per work, and two translated works per run. Requests have a
timeout and a minimum one-second gap. Failed image works are recorded in
`automation/image-backfill-state.json` and retried after 24 hours. The report
is uploaded as the `metadata-image-backfill-report` artifact. A successful
image commit is verified against its annual media file by the matching
`.anifin-stat` SHA-256 and byte size.

Image candidates are selected from the assembled work tree, where image bytes
live in the separate media repositories and only `*.anifin-stat` sidecars are
checked out. A work with either an image file or its stat sidecar is treated as
present, so existing posters are not refetched. Poster gaps that have no
resolvable Bangumi subject id (index mapping, NFO `bangumiid`/`uniqueid`, or the
strict TMDB-id reverse index from NFO) are skipped before the `image-limit`
slice and never get a failed/`retry_after` state entry; stills-only gaps do not
need a Bangumi id and only require a catalog TMDB id plus `TMDB_API_KEY`.
Poster gaps with a Bangumi id are processed before stills-only gaps. A subject
with no valid Bangumi cover is also skipped without counting against the batch
limit or `failed`; its
`skipped_no_cover` state is rechecked after seven days so the batch continues
to real gap work instead of spending a whole round on coverless old subjects.
`TMDB_API_KEY` is required for episode
stills: without it posters still backfill from Bangumi, but stills are skipped.
`TMDB_API_KEY` is a repository secret configured in GitHub Actions by the
maintainer; it is never written into source code.

If the Actions translation endpoint has no key or returns HTTP 429, the run
keeps the original text and leaves the `untranslated` markers so nothing is
lost; image and source updates still publish. When a local `agy` CLI is
available, `tools/run_source_backfill.py` (and `tools/run_local_translation.py`)
falls back to the local cheap `gemini-4-carbon-low` model after the upstream
failure is detected and stops calling the rate-limited upstream for the rest
of the run. A local CLI failure (missing binary, timeout, non-zero exit) also
preserves the original text, keeps the pending marker, and disables further
local calls for that run; an individual non-Chinese output is rejected for that
field and the run continues with the next field. Pending fields are retried on
the next run; successful translations clear the marker and are idempotent.

The Actions runner does not have `agy`; to drain pending translations from a
workstation on a schedule, run the local wrapper from a clean checkout with
initialised submodules. It uses `--translation-backend agy`, so it ignores the
upstream API cooldown and can drain the pending markers while the upstream
endpoint is still rate limited:

```bash
python3 tools/run_local_translation.py --limit-works 5 --report /tmp/translation-report.json --apply
```

Add it to cron (for example every 30 minutes) or a systemd timer:

```cron
*/30 * * * * cd /path/to/anifin-meta && python3 tools/run_local_translation.py --apply >> /tmp/anifin-local-translation.log 2>&1
```

It uses the same merged `sync-outbox` publishing path as Actions, refuses to
mix changes into dirty annual checkouts, and is safe to run repeatedly because
only entries still marked `untranslated` are processed. The model can be
overridden with `--model` or `AGY_TRANSLATION_MODEL`. For a single annual
submodule without the outbox flow, `python3 tools/backfill_untranslated_agy.py
--year YEAR --limit-works 5 --no-episodes --apply` translates that checkout
directly (it refuses dirty annual checkouts too). It defaults to batched JSON
mode (`--batch-size 25 --batch-chars 6000 --timeout 240`, optional
`--max-batches N`), flushing after each batch and normalizing CRLF to LF; invalid
JSON or missing keys fall back to single-field `translate_field()` while CLI or
timeout failures disable further calls and preserve `untranslated` markers.
Pass `--batch-size 1` to use the legacy single-field path (cannot be combined
with `--max-batches`).

The workflow requires `contents: write` permission on the branch. A fork uses
its own repository and token; enable Actions in the fork if needed. Protected
branches may require a different publishing policy.

## Verification and limitations

The importer checks pagination totals and duplicate IDs, validates image
signatures, preserves existing entries, and checks staged file hashes and
NFO/STRM pairs before pushing. It verifies the remote branch commit after
pushing. API failures stop publication. The schedule can be delayed by GitHub.
The importer only adds missing entries and repairs missing sidecars. Existing
manual descriptions, ratings and artwork are not replaced automatically.
Source omissions and ambiguous matches require manual review. Bangumi and
third-party content remain subject to the terms described in `NOTICE.md`.

## Official streaming platforms

The collaboration workflow refreshes `platforms.json` from
[bangumi-data](https://github.com/bangumi-data/bangumi-data) (CC BY 4.0).
It matches typed TMDB IDs or unique normalized titles, preserves attributed
links for unmatched existing works, and rejects invalid URLs.

## Shared core and local refresh

`meta_core.py` holds the logic shared by the GitHub Actions scripts and the
app's local metadata refresh (`app/meta_auto.py`): reading `catalog.json.gz` and
`airing.json`, selecting airing works, atomic safe writes, and
provenance/license attribution. `local_refresh.py` calls the same collectors
(`video_sources.collect_work`, `sync_cast.build_cast`, the Bilibili danmaku
helpers, `sync_platforms.build`) and returns writes for the app's local update
layer only; it never modifies the read-only built-in or official layers.

Generated sidecars include `license`/`provenance` fields and record entries in
`provenance/*.json` (`episode_sources`, `bangumi_cast`, `danmaku_bilibili`,
`danmaku_feed`, `bangumi_sync`). The app triggers refresh passes from episode
events and `video_events` wakeups; `tools/batch_import_metadata.py` batch-runs
the ready-made Bangumi/TMDB/AniList/Fribb/media-index importers and records
dataset-level provenance.
