# Metadata CI and annual repository bootstrap

This document describes the checks in `tools/ci_checks.py` and the workflows
that run them. The root repository owns cross-year orchestration; each annual
metadata repository owns its catalog and NFO files. The yearly `media`
repository stores image assets and is referenced by a gitlink from its metadata
repository.

## Workflows and responsibilities

| Repository | Workflow | Trigger | Responsibility |
| --- | --- | --- | --- |
| `anifin-meta` | `Metadata CI` (`.github/workflows/metadata-ci.yml`) | Push/PR affecting workflow, checker, or `meta/**`; daily schedule; manual | Runs the reusable checker against every checked out year and checks annual/media gitlinks. |
| `anifin-meta` | `Metadata collaboration` (`collaboration.yml`) | Every two hours; manual | Runs metadata synchronization, commits root global files, and publishes per-repository fast-forward bundles to the `sync-outbox` branch. After a successful scheduled or manual sync, verifies the next-year repositories exist. |
| `anifin-meta` | `Airing metadata refresh` (`airing-refresh.yml`) | Twice hourly; manual | Refreshes airing metadata and publishes the resulting per-repository bundles to `sync-outbox`. |
| `anifin-meta` | `Full source backfill` (`source-backfill.yml`) | Every two hours (offset); manual (default dry-run small batch) | Rescans a bounded batch of catalog works, appends missing `.sources.json` candidates, persists cycle/coverage/retry state in the root repo and publishes annual bundles through the merged `sync-outbox` publisher. Design: `docs/full-source-backfill.md`. |
| `anifin-meta` | `Align metadata gitlinks` (`align-gitlinks.yml`) | Every two hours (offset); manual | Advances root `meta/YYYY` gitlinks to each annual repository's remote `main` tip after bundles are applied. |
| `anifin-meta` | `Build metadata image` (`meta-image.yml`) | Push to `master`; manual | Builds and publishes the metadata container image. |
| `anifin-meta-2010`–`anifin-meta-2027` | `Metadata CI` (`.github/workflows/metadata-ci.yml`) | Push/PR; daily schedule; manual | Downloads the shared checker from the root repository and checks that annual repository. Workflows use `tools/templates/yearly-metadata-ci.yml`. |
| `anifin-meta-2010`–`anifin-meta-2027` | `Apply metadata outbox` (`.github/workflows/apply-outbox.yml`) | Every two hours (offset); manual | Fetches its pending bundle from the root `sync-outbox` branch and fast-forwards its own `main` using its own `GITHUB_TOKEN`. Workflows use `tools/templates/yearly-apply-outbox.yml`. |
| `anifin-media-2010`–`anifin-media-2027` | `Apply metadata outbox` (`.github/workflows/apply-outbox.yml`) | Every two hours (offset); manual | Same outbox consumer for media assets (`anifin-media-2010`–`anifin-media-2027`), using its own `GITHUB_TOKEN`. |

## Tokens and cross-repository writes

No personal access token is stored in GitHub Actions secrets. All workflows use
the built-in `GITHUB_TOKEN` with minimal permissions:

- Root `Metadata CI` / annual `Metadata CI`: `contents: read`.
- `Metadata collaboration`, `Airing metadata refresh`, `Full source backfill`,
  `Align metadata gitlinks`, and the annual/media `Apply metadata outbox`
  workflows: `contents: write` (write only to the repository running the
  workflow).
- `Build metadata image`: `contents: read`, `packages: write`.

`GITHUB_TOKEN` is scoped to a single repository, so root workflows cannot push
to annual or media repositories. Cross-repository updates use an outbox:

1. Root sync workflows compute changes as usual and create fast-forward git
   bundles (base = current remote `main`, tip = new commit) for each target
   `anifin-meta-YYYY` / `anifin-media-YYYY` repository under `outbox/`.
2. Those bundles are committed to the root repository's `sync-outbox` branch
   with the root `GITHUB_TOKEN` (`tools/outbox.py`). Stale bundles are replaced
   on each sync.
3. Each target repository's `Apply metadata outbox` workflow polls the public
   raw file for its bundle, verifies the fast-forward, and pushes it to its own
   `main` with its own `GITHUB_TOKEN` (`tools/apply_outbox.py`).  The workflow
   checks out with `fetch-depth: 0` because incremental bundles require their
   prerequisite base commits to exist locally; `tools/apply_outbox.py` also
   unshallows a shallow checkout if an older workflow still requests a shallow
   fetch.  Bundles whose target is already contained in `main` are a no-op,
   while a bundle that diverged from `main` fails instead of force-pushing.
4. Root `Align metadata gitlinks` advances `meta/YYYY` gitlinks to the annual
   `main` tips once applied, keeping root `Metadata CI` green.

The root `collaboration.yml` backfill inputs (`backfill_year`,
`backfill_bilibili_year`) also publish their result as an outbox bundle instead
of pushing cross-repository directly.

`AI_API_KEY` remains a repository secret in `zccrs/anifin-meta` for the
translation calls in `Metadata collaboration` (`automation/sync_bangumi.py`,
`tools/backfill_untranslated.py`). It is an LLM API key, not a GitHub personal
token; if it should also be removed from Actions, move translation to a local
run and feed the results into the outbox. Optional `AI_FALLBACK_MODELS` (same
endpoint) and `AI_FALLBACK_API_BASE`/`AI_FALLBACK_API_KEY`/`AI_FALLBACK_MODEL`
(second endpoint) provide alternate translation channels. When the primary
upstream returns HTTP 429 with a long `Retry-After`, `Full source backfill`
records the cooldown in `automation/translation-state.json` and skips that
endpoint on later runs until it expires; if no alternate backend or local `agy`
is available, pending `untranslated` markers remain for
`tools/run_local_translation.py --apply` (local `agy` cheap model) to drain on
a schedule. See `automation/README.md`.

## CI failure detection (Alma poller)

Workflows do not create or update GitHub issues on failure. Every check job
simply fails (non-zero exit after `::error::` annotations), and the result is
visible on the Actions run page.

Alma's scheduled poller (every 10 minutes, `Anifin 任务轮询`) inspects
`gh run list` for `zccrs/anifin-meta`, `zccrs/anifin-meta-YYYY`, and related
repositories. When it finds a recent failed/timed-out run that is not already
tracked, it opens a board card and dispatches an agent chat with the workflow,
job, failing step, error summary, and run URL to reproduce, fix, and push. The
poller also still checks any open `ci-failure` issues for compatibility, but
new failures are detected from Actions runs directly.

Root Metadata CI also checks each checked-out annual gitlink and compares it
with that repository's remote `main`. Annual metadata repositories from 2010
through 2027 each have their own Metadata CI and Apply metadata outbox
workflows; media repositories have the Apply metadata outbox workflow.

## Check policy

`python tools/ci_checks.py root --changed-only` walks each checked out `meta/YYYY`
repository and is the gate run by root `Metadata CI`. `python tools/ci_checks.py
meta` checks a single annual repository and must be run from that repository's
checkout (`anifin-meta-YYYY`, where `catalog.json.gz` sits at the repository
root); the annual `Metadata CI` runs it with `--changed-only`. Running `meta`
from the root `anifin-meta` checkout scans the whole root tree (including all
annual submodules, without a root `catalog.json.gz`) and reports pre-existing
cross-year structural errors such as series_id conflicts; it is not the root CI
gate and is not a metadata health-check regression. Likewise, `root` without
`--changed-only` includes pre-existing historical structural errors; use
`root --changed-only` for the root gate and
`root --changed-only --health-report` to inspect health findings.
`--changed-only` in an annual repository checkout deepens a shallow clone by
one commit so the changed set is the real `HEAD^..HEAD` diff, not the whole
tree; annual workflows check out with `fetch-depth: 0`, and if deepen fails or
times out the checker emits a warning instead of silently skipping changed-only
checks. Root-baseline-backed metadata quality checks
(`provenance/metadata-quality-baseline.json`) are root-only: root mode grades
all NFOs against that baseline, while annual `meta`/`media` mode runs
structural checks only (including `missing required <episode>` for changed
episode NFOs). If an annual checkout contains a local quality baseline file,
it is loaded and `meta/YYYY/`-prefixed keys resolve against year-relative
paths.
Checks deliberately separate deterministic structural failures from review
signals:

### Failing checks

- `catalog.json.gz` must decompress to JSON with a `works` array.
- Each catalog work must have `id`, `path`, `title`, and `year`; work IDs and
  paths must be unique, and each catalog path must name an existing directory.
- Catalog season/episode entries must have the expected object shape and no
  duplicate episode numbers within a season.
- Every NFO must be well-formed XML. A `<title>` element that is present but
  empty is an error. `movie.nfo` and `tvshow.nfo` also require `year`, and a
  `<plot>` element that is present but empty is an error. When the matching
  catalog work has a TMDB ID, its NFO must include `tmdbid`; numeric IDs and
  years are checked when present.
- Every `*.sources.json` must be valid JSON with schema version 1, integer
  season/episode, `default_index: 0`, a `sources` array, and object entries.
  The array may be empty when collection found no candidates; otherwise index 0
  must exist. Any supplied source URL must use HTTP(S) or the magnet scheme.
- Every `*.anifin-stat` must be valid JSON with a string `path` field.
- The split root repository must not contain legacy top-level `动漫/`, `电影/`,
  or `电视剧/` directories. Those belong to annual repositories; a leftover
  directory makes the split root (and the app repo's `builtin_meta` submodule)
  look like an empty library and fails root CI.
- Root metadata health gaps not covered by the checked-in baseline fail CI unless
  the work is still airing/upcoming or explicitly allowlisted with a reason
  (see "Metadata health checks" below).

### Warnings (`::warning::`, non-blocking)

- NFO files without a `<title>` element, and `movie.nfo`/`tvshow.nfo` without a
  `<plot>` element at all (no metadata source available yet), produce a warning
  instead of an error.
- For added or modified NFO files, `title` values that contain Japanese kana,
  or contain Latin letters without Chinese characters, are errors unless the
  exact title is baselined in the root quality baseline; matching `plot` values
  produce one warning per field with the NFO path. Episode NFO files are
  included.
- Missing poster, thumbnail, fanart, or stat-referenced assets produce warnings
  when the media submodule is checked out. If it is unavailable, CI emits one
  warning per annual repository and skips per-file existence conclusions.
- Work directory names that do not end in `(<year>)` or
  `(<year>) {tmdb-id}`, and season files that do not follow the
  `作品名 - SxxExx.*` pattern, produce warnings.
- A year gitlink that differs from the remote `main` tip, an unavailable
  gitlink target, or a missing media gitlink produces a warning.
- Series whose catalog episode totals are below the TMDB reference produce one
  `::warning::` per series (never an error; never blocks CI). This check runs in
  the root repository, where `tmdb_pages.jsonl` and `tmdb_ids.json` are
  available; annual repositories without those files skip it. Rules and output
  are described below.
- Metadata health gaps that are still airing/upcoming or explicitly allowlisted
  produce one warning per work/season with the year, work path, missing item,
  and reason instead of an error.

### Metadata health checks (`metadata_health_checks`)

The root checker walks every `meta/YYYY/catalog.json.gz` and its checked-out
work directories to actively detect missing download sources and movie episode
covers (previously only structural validity of files that already existed was
checked):

- **Movies / theatrical entries** (`library == "电影"` or paths under `电影/`):
  missing non-empty video sources (`*.sources.json` absent, invalid, or
  `sources: []`) and missing episode cover (`-thumb.*`, for example
  `*-thumb.webp.anifin-stat`).
- **TV works**: expected episodes are the union of catalog season episodes and
  episode files found in `Season NN/` (`.strm`, `.nfo`, `.sources.json`), so a
  season with only `.nfo` files or only catalog episodes still counts. Every
  expected episode must have a sibling `.sources.json` with a non-empty
  `sources` array. A season with no usable sources is reported as
  `整季无来源 Season NN（N/N 集…）`; a season with only some episodes missing is
  reported as `缺来源 Season NN: SxxEyy…`. Episode labels come from the
  `EPISODE_SEASON` `SxxEyy` capture groups, not from a bare `E<digits>` search.
- **Low-source outliers**: per TV season, episodes whose non-empty `sources`
  count is far below the season's own median. Seasons need at least 4 sourced
  standard `SxxEyy` episodes and a median of at least 5 sources (so single-source
  design works and tiny seasons are skipped). An episode is flagged when its
  source count is `<= max(1, floor(median × 20%))`; the finding lists the year,
  work, season/episodes with counts, season median, and threshold basis.
- **Severity.** Findings not in the baseline are `::error::` (fail CI) with
  `meta/<year>/<work>: <missing>`; findings for works listed in `airing.json` or
  whose catalog episodes aired within the last 45 days (including future
  releases; ISO and Chinese `YYYY 年 MM 月 DD 日` dates are parsed) are
  downgraded to `::warning::` (`在播/未完结，暂不计为 error`). Works confirmed to
  have no sources are registered in
  `provenance/metadata-health-allowlist.json` with a non-empty reason and also
  downgrade to a warning; blank reasons are ignored.
- **Baseline.** `provenance/metadata-health-baseline.json` records the
  pre-existing gaps (per movie missing source/cover flags, the full sorted
  missing-episode list per TV season, and `low_source_seasons` low-source
  episode maps per TV season) so the current backlog keeps CI green
  without flooding annotations. A season is suppressed only when its current
  missing or low-source episode set is a subset of the baseline set; swapped or
  grown sets fail CI, and a known low-source episode whose source count drops
  below the baseline count is an error, so the baseline only converges and
  new/worsened gaps are errors. Airing/upcoming entries are marked `"airing"`
  (movies) or listed in
  `airing_seasons` / `low_source_airing_seasons` (TV), so they stop being
  suppressed once the work leaves the airing window; allowlisted works are not
  written into the baseline. The run prints per-year/per-kind baseline counts.
  `--write-health-baseline` writes
  the baseline and grades the result against it (so a successful refresh exits
  0; pair it with `--changed-only` on the full repository); use
  `python tools/ci_checks.py root --health-report` (or the manual
  workflow `health` input) to print the full `meta/<year>/<work>: <missing>`
  list as `metadata health finding:` lines plus machine-readable
  `metadata health issue: {json}` records (`status`, `kind`, `year`, `path`,
  `title`, `season`, episode/source counts, median, threshold, basis). Findings
  are sorted whole-season gaps first, then episode gaps, low-source outliers,
  movie sources and movie covers. Every run prints `metadata health top:` lines
  for the highest-priority findings (errors, warnings, then known low-source
  outliers) plus `metadata health: backlog ...` category totals, per-year
  whole-season counts, and the newest 20 whole-season gaps; the workflow step
  summary keeps `metadata health:` summary lines capped at 120 and prints up
  to 20 `metadata health top:` findings.
- **Root-only.** The health inventory relies on root files (`catalog.json.gz`
  per year, `airing.json`, provenance baseline/allowlist) and runs in root mode
  regardless of `--changed-only`. Annual repositories keep running the
  structural checks only. `Metadata CI` path filters include the baseline,
  allowlist, `airing.json`, `tests/**`, and `automation/test_workflows.py` so
  changes to the check inputs or tests trigger the workflow.

Why the earlier GitHub Action missed these: `ci_checks.py` validated the schema
of existing `*.sources.json` files and explicitly allowed an empty `sources`
array; it never required a sidecar to exist per movie or episode, and movie
NFOs do not reference `-thumb.*` files, so the media-reference warning never
fired either. The coverage checks compared episode counts against TMDB and
emitted warnings only, with no source/cover inventory per work.

### Season/episode coverage rules (`season_coverage_warnings`)

The check reads every `meta/YYYY/catalog.json.gz`, aggregates works by TMDB
series, and compares them with the local TMDB reference:

- **Series key and season count.** A work belongs to `tmdb:<id>` from its
  `series_id` first. Works without a `tmdb:` series ID fall back to a numeric
  catalog `tmdb` field, then to `tmdb_ids.json[work.id].tmdb` when the mapping
  source is verified (sources `search`, `search_orig`, `tmdb-search`, and
  `fail` are not trusted). Missing or non-positive `season_number` counts as
  Season 1; episode totals use the catalog work's `episodes` value.
- **TMDB reference.** `tmdb_pages.jsonl` rows (`tid|sn` → `eps`) provide the
  per-season counts. Episodes dated after the CI run date are excluded so
  future/ongoing episodes do not create false gaps. Episodes whose titles are
  recaps/specials (matching `总集篇`, `総集編`, `总集`, `番外`, `特别篇`,
  `特別編`, or `recap`) are excluded. When a TMDB page row has an empty `eps`
  list, its count falls back to the maximum rule `end` in
  `bangumi_tmdb.json` for that `(tmdbId, season)` (this fills known empty pages
  such as `94664|1` = 23); the fallback is never used for seasons that are
  absent from `tmdb_pages.jsonl`.
- **Series-total comparison instead of hard per-season comparison.** The
  catalog-side total is the sum of works in the TMDB series group plus other
  catalog works whose normalized title shares a prefix of at least three
  characters with a mapped work title/series title, or whose `series_title`
  matches exactly. This normalizes split-cour/part records (`12+12` vs TMDB
  Season 1 `24`), part splits sharing one season number, duplicate season
  records, and sequel seasons that TMDB folds into a cumulative Season 1 page
  (for example a single Season 1 page of 63 episodes). A series is only warned
  when its effective total is below the sum of TMDB season counts by more than
  the one-episode tolerance (covers ±1 specials/recaps/off-by-one differences).
  Over-counts are never warned.
- **Ambiguous single-season pages.** When TMDB has only one non-empty season
  page (usually a cumulative Season 1 total), only the series total is
  compared; no per-season or missing-season detail is reported. Per-season
  detail (`Season S 只有 N 集，TMDB M 集`) and whole-season warnings
  (`缺少 Season S（TMDB M 集）`, TMDB count > 1) are emitted only when TMDB has
  at least two non-empty season pages and the series-total deficit exceeds the
  tolerance.
- **Long-running exemption.** Series whose TMDB total is 100 episodes or more
  (e.g. 哆啦A梦, 名侦探柯南, 吉伊卡哇) are skipped because catalog records cover
  only a subset/yearly window and TMDB often keeps one cumulative page.
- **Warnings only.** Output is a GitHub `::warning::` annotation per series
  (for example `series 无职转生 (tmdb 94664): Season 1 只有 11 集，TMDB 23 集；
  总集数 50 vs TMDB 61；疑似缺作品或集数不完整`). Missing seasons/episodes
  never become `::error::` annotations and never fail the job.

Translation detection is a heuristic. Mixed Chinese and Latin text is allowed;
the check is intended to flag obvious untranslated titles and plots for review,
not to judge translation quality.

## New-year bootstrap

The `bootstrap-next-year` job in `collaboration.yml` runs after the `sync` job
on scheduled and manually dispatched runs. It uses the built-in `GITHUB_TOKEN`
through the GitHub CLI (`GH_TOKEN`) and `tools/bootstrap_year.py`. Because
`GITHUB_TOKEN` is scoped to `zccrs/anifin-meta`, it only verifies existing
annual repositories in Actions and emits a warning if a new year's repositories
must be created locally with `gh auth`.

When run locally with `gh auth`, the script:

1. Infers the GitHub owner from the root repository's `origin` URL and selects
   the next UTC calendar year (`current year + 1`).
2. Checks for `anifin-media-YYYY` and `anifin-meta-YYYY`; missing public
   repositories are created with `gh repo create`.
3. Seeds the media repository with a README and the outbox consumer workflow.
   Seeds the metadata repository with an empty valid `catalog.json.gz`,
   `.gitignore`, README, the annual CI workflow
   (`tools/templates/yearly-metadata-ci.yml`), and the outbox consumer workflow
   (`tools/templates/yearly-apply-outbox.yml`). It adds `media` as a real git
   submodule and sets its update mode to `none`.
4. Adds `meta/YYYY` to the root repository with `git submodule add`, records the
   `main` branch in root `.gitmodules`, then commits and pushes the root change.

The root Dockerfile already gathers every numeric year directory from the
prepared metadata layer, so no per-year Dockerfile edit is needed. Bootstrap is
idempotent for existing repositories and gitlinks. The token must be allowed to
create public repositories and push to the root repository. Set
`BOOTSTRAP_YEAR` to override the default year when running the script manually.

The bootstrap pre-creates the next calendar year; it does not infer new years
from catalog contents. This makes the repository available before that year's
metadata sync begins.

## Rolling out workflow template updates

Existing `anifin-meta-YYYY` and `anifin-media-YYYY` repositories do not pick up
changes to `tools/templates/yearly-apply-outbox.yml` automatically. After
editing the template, roll it out locally with `gh` authentication (`repo` and
`workflow` scopes):

```bash
python tools/rollout_apply_outbox.py --dry-run
python tools/rollout_apply_outbox.py
```

The rollout script discovers years from the root `.gitmodules`, updates
`.github/workflows/apply-outbox.yml` on each repository's `main` branch, and
skips files that already match the template. It never merges the root pull
request; it only deploys the approved workflow content to the annual and media
repositories.

