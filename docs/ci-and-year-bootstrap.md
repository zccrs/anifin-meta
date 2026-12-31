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
   `main` with its own `GITHUB_TOKEN` (`tools/apply_outbox.py`).
4. Root `Align metadata gitlinks` advances `meta/YYYY` gitlinks to the annual
   `main` tips once applied, keeping root `Metadata CI` green.

The root `collaboration.yml` backfill inputs (`backfill_year`,
`backfill_bilibili_year`) also publish their result as an outbox bundle instead
of pushing cross-repository directly.

`AI_API_KEY` remains a repository secret in `zccrs/anifin-meta` for the
translation calls in `Metadata collaboration` (`automation/sync_bangumi.py`,
`tools/backfill_untranslated.py`). It is an LLM API key, not a GitHub personal
token; if it should also be removed from Actions, move translation to a local
run and feed the results into the outbox.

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
repository. `python tools/ci_checks.py meta` checks the current annual repository.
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

### Warnings (`::warning::`, non-blocking)

- NFO files without a `<title>` element, and `movie.nfo`/`tvshow.nfo` without a
  `<plot>` element at all (no metadata source available yet), produce a warning
  instead of an error.
- For added or modified NFO files, `title` and `plot` values that contain
  Japanese kana, or contain Latin letters without Chinese characters, produce
  one warning per field with the NFO path. Episode NFO files are included.
- Missing poster, thumbnail, fanart, or stat-referenced assets produce warnings
  when the media submodule is checked out. If it is unavailable, CI emits one
  warning per annual repository and skips per-file existence conclusions.
- Work directory names that do not end in `(<year>)` or
  `(<year>) {tmdb-id}`, and season files that do not follow the
  `作品名 - SxxExx.*` pattern, produce warnings.
- A year gitlink that differs from the remote `main` tip, an unavailable
  gitlink target, or a missing media gitlink produces a warning.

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
3. Seeds the media repository with a README. Seeds the metadata repository with
   an empty valid `catalog.json.gz`, `.gitignore`, README, the annual CI workflow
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
