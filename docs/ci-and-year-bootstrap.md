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
| `anifin-meta` | `Metadata collaboration` (`collaboration.yml`) | Every two hours; manual | Runs metadata synchronization. After a successful scheduled or manual sync, runs the next-year bootstrap. |
| `anifin-meta` | `Airing metadata refresh` (`airing-refresh.yml`) | Twice hourly; manual | Refreshes airing metadata across annual repositories. |
| `anifin-meta` | `Build metadata image` (`meta-image.yml`) | Push to `master`; manual | Builds and publishes the metadata container image. |
| `anifin-meta-2027` | `Metadata CI` (`.github/workflows/metadata-ci.yml`) | Push/PR; daily schedule; manual | Downloads the shared checker from the root repository and checks this annual repository. New annual repositories use `tools/templates/yearly-metadata-ci.yml`. |
| `anifin-media-YYYY` | No standalone workflow currently | — | Its referenced commit is checked from root Metadata CI; its assets are covered by the metadata reference warnings. |

## CI failure reporting

When a metadata CI job fails or emits an `::error::` annotation, its reporting
job uses `META_SYNC_TOKEN` to create or update an issue in
`zccrs/anifin-meta` with the `ci-failure` label. The issue title identifies the
source repository/year, and its body includes the failed Actions run link and
an error-log summary truncated to 8 KB. There is one open issue per source
repository; later failures add a comment to that issue. Successful runs leave
the issue open so it remains visible to the repair queue.

**CI failures are reported through GitHub Issues (`label=ci-failure`); Alma's
10-minute poll reads them and dispatches repairs.**

`META_SYNC_TOKEN` must be available to the root and annual metadata workflows
and have Issues read/write access on `zccrs/anifin-meta`. The reporting job has
`issues: write` (and `actions: read` to retrieve the run log artifact); the
metadata check job only needs `contents: read`. If the secret is unavailable,
the workflow emits a warning and preserves the CI result.

The currently checked-out annual repositories before 2027 do not yet have
standalone workflows. Root Metadata CI checks their contents when their
submodules are checked out. The workflow template is present in 2027 and is
copied into newly created annual metadata repositories.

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
  season/episode, `default_index: 0`, a non-empty `sources` array, and object
  entries. Any supplied source URL must use HTTP(S) or the magnet scheme.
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
on scheduled and manually dispatched runs. It uses `META_SYNC_TOKEN` through
the GitHub CLI (`GH_TOKEN`) and `tools/bootstrap_year.py`.

The script:

1. Infers the GitHub owner from the root repository's `origin` URL and selects
   the next UTC calendar year (`current year + 1`).
2. Checks for `anifin-media-YYYY` and `anifin-meta-YYYY`; missing public
   repositories are created with `gh repo create`.
3. Seeds the media repository with a README. Seeds the metadata repository with
   an empty valid `catalog.json.gz`, `.gitignore`, README, and the annual CI
   workflow copied from `tools/templates/yearly-metadata-ci.yml`. It adds `media` as a
   real git submodule and sets its update mode to `none`.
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

## CI failure reporting

CI failures are reported through GitHub Issues in `zccrs/anifin-meta` with the
`ci-failure` label. Alma's 10-minute poll reads these issues and dispatches
repairs. Root and annual `metadata-ci.yml` workflows run an always-on reporting
job after the check job. It creates one open issue per source repository and
adds a comment with the latest run link and a truncated error summary on later
failures from that repository. Successful runs leave the issue open for the
poller to process; the poller owns repair dispatch and issue lifecycle.

The reporting job needs `issues: write` and `actions: read` permissions. It
uses `META_SYNC_TOKEN` in the root repository and each annual repository; the
token must be authorized to create and comment on issues in
`zccrs/anifin-meta` (a classic token needs the `repo` scope). Fork pull requests
do not receive repository secrets, so their reporting step can only emit a
warning when the token is unavailable.
