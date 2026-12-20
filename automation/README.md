# Metadata collaboration

The **Metadata collaboration** workflow runs every two hours on the default
branch. It queries Bangumi for the previous, current and next anime quarters,
updates missing aired episodes for matched works, and discovers new TV/WEB
works in the current and next quarters. Existing curated metadata is preserved.
Ambiguous matches and multi-season/cross-quarter matches are skipped and logged.
Only Bangumi metadata is imported. Download sources and video files are never
invented or downloaded.

## Configuration

In the repository's **Settings → Secrets and variables → Actions**:

| Name | Location | Purpose |
| --- | --- | --- |
| `AI_API_KEY` | Secret | Optional OpenAI-compatible API key |
| `AI_API_BASE` | Variable | API base URL, e.g. `https://api.openai.com/v1` (default) |
| `AI_MODEL` | Variable | Model name, required when a key is set |

When configured, the translator calls `POST /chat/completions` for new text
that does not appear to be Chinese. Without a key, source text is retained.
Translation errors fail the run before any commit. Configure a trusted endpoint
because source text is sent to it. No API key is written to the repository.

Use **Actions → Metadata collaboration → Run workflow** for a manual run.
Dry-run is enabled by default. Disable it to write and push changes.
Dry-runs still contact Bangumi and the configured AI endpoint, which may incur API charges.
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
