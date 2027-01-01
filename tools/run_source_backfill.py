#!/usr/bin/env python3
"""Run one bounded full-source-backfill batch and publish via sync-outbox.

Reuses run_metadata_sync.py's work-tree assembly, change classification,
annual-repo commits and outbox staging.  Unlike the other sync modes, this
workflow publishes the annual-repo outbox *before* committing the root state
report so a published state never claims ``ok`` for sidecars that did not reach
the annual repositories.  See docs/full-source-backfill.md.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "automation"))
import outbox  # noqa: E402
import run_metadata_sync as RMS  # noqa: E402
import source_backfill as SB  # noqa: E402


def _revert_years(work: Path, state_rel: str, report_rel: str,
                  prev_state: dict, conflict_years: set,
                  prev_provenance: dict | None = None):
    state_path = work / state_rel
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    prev_works = prev_state.get("works") or {}
    works = state.get("works") or {}
    for wid in list(works):
        entry = works.get(wid)
        if not isinstance(entry, dict):
            continue
        if str(entry.get("year") or "") in conflict_years:
            old = prev_works.get(wid)
            if old is None:
                works.pop(wid, None)
            else:
                works[wid] = old
    state["updated_at"] = SB._iso(time.time())
    state_path.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True,
                                     indent=2) + "\n", encoding="utf-8")
    # Refresh coverage in the report so it never claims conflicted works ok.
    try:
        report = json.loads((work / report_rel).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    catalog = SB.load_catalog(work)
    # Restore only entries for sidecars that were not published. Removing every
    # entry under a conflicting year erased provenance from earlier runs too.
    conflict_paths = []
    for w in catalog:
        if str(w.get("year") or "") in conflict_years:
            rel = str(w.get("path") or "").strip("/")
            if rel:
                conflict_paths.append(rel + "/")
    prov_path = work / "provenance" / "episode_sources.json"
    if conflict_paths and prov_path.is_file():
        try:
            prov = json.loads(prov_path.read_text(encoding="utf-8"))
            previous = ((prev_provenance or {}).get("entries") or [])
            current = prov.get("entries") or []
            affected = [e for e in current
                        if any(str(e.get("path") or "").startswith(p)
                               for p in conflict_paths)]
            affected_paths = {str(e.get("path") or "") for e in affected}
            entries = [e for e in current if e not in affected]
            entries.extend(e for e in previous
                           if str(e.get("path") or "") in affected_paths)
            # A provenance entry may have been added by this run without being
            # in the old document; it correctly stays removed on conflict.
            entries.sort(key=lambda e: str(e.get("path") or ""))
            prov["entries"] = entries
            prov["count"] = len(entries)
            prov_path.write_text(json.dumps(prov, ensure_ascii=False, sort_keys=True,
                                            indent=2) + "\n", encoding="utf-8")
        except (OSError, ValueError):
            pass
    cov = SB.compute_coverage(catalog, state, root=work)
    totals = cov["totals"]
    report["cycle_coverage"].update({
        "total": totals["total"], "covered": totals["covered"],
        "exempt": totals["exempt"], "inspected": totals["inspected"],
        "pending": totals["pending"], "blocked": totals["blocked"],
        "ratio": totals["ratio"], "missing_count": totals["missing_count"],
        "by_year": cov["by_year"],
    })
    report["retry_queue"] = SB._derive_retry_queue(state, state.get("cycle") or "",
                                                   time.time())
    report["missing_for_coverage"] = cov["missing"][:50]
    deferred = set(report.get("deferred_years") or [])
    deferred.update(str(y) for y in conflict_years)
    report["deferred_years"] = sorted(deferred)
    report["outbox_conflicts"] = sorted(str(y) for y in conflict_years)
    (work / report_rel).write_text(json.dumps(report, ensure_ascii=False,
                                              indent=2) + "\n", encoding="utf-8")


def _validate_meta_changes(meta: dict, media: dict, new_catalogs: dict):
    if media:
        raise RuntimeError(f"unexpected media changes: {sorted(media)}")
    if new_catalogs:
        raise RuntimeError(f"unexpected catalog changes: {sorted(new_catalogs)}")
    for year, changes in meta.items():
        for path, data in changes.items():
            if data is None:
                raise RuntimeError(f"refusing deletion in {year}: {path}")
            if not str(path).endswith(".sources.json"):
                raise RuntimeError(f"unexpected metadata change in {year}: {path}")


def _write_artifact(path, text):
    if not path:
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--max-minutes", type=float, default=90)
    ap.add_argument("--only-year", action="append", default=[])
    ap.add_argument("--only-work-id", action="append", default=[])
    ap.add_argument("--sources", default="")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--state", default=SB.STATE)
    ap.add_argument("--report", default=SB.REPORT)
    ap.add_argument("--bilibili-cookies", default=None)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--verify-coverage", action="store_true")
    ap.add_argument("--no-push-root", action="store_true")
    ap.add_argument("--no-publish-outbox", action="store_true")
    ap.add_argument("--artifact-report", default="")
    ap.add_argument("--now", type=float, default=None)
    args = ap.parse_args(argv)
    root = args.root.resolve()
    work = Path(tempfile.mkdtemp(prefix="anifin-source-backfill-"))
    outbox_dir = Path(tempfile.mkdtemp(prefix="anifin-outbox-"))
    try:
        RMS.assemble_work(root, work)
        if args.verify_coverage:
            ok, cov = SB.verify_coverage(work, args.state, now=args.now)
            text = json.dumps(cov, ensure_ascii=False, indent=2)
            print(text)
            _write_artifact(args.artifact_report, text)
            return 0 if ok else 1

        pending_years = set()
        if not args.no_publish_outbox:
            pending_years = outbox.pending_meta_years(root)
            if pending_years:
                print("pending outbox bundles; deferring years:",
                      ",".join(sorted(pending_years)), flush=True)
        prev_state = SB.load_state(work, args.state)
        prev_provenance_path = work / "provenance" / "episode_sources.json"
        try:
            prev_provenance = json.loads(
                prev_provenance_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            prev_provenance = {"entries": []}
        sources = [x.strip() for x in str(args.sources or "").split(",") if x.strip()]
        report, state = SB.run(
            work, limit=args.limit, max_minutes=args.max_minutes,
            only_years=args.only_year, sources=sources or None,
            workers=args.workers, apply=args.apply, now=args.now,
            defer_years=pending_years, bili_cookies=args.bilibili_cookies,
            state_rel=args.state, report_rel=args.report,
            only_work_ids=args.only_work_id)
        report_text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        _write_artifact(args.artifact_report, report_text)
        totals = report["cycle_coverage"]
        print(f"cycle={report['cycle']} selected={report['run']['selected']} "
              f"attempted={report['run']['attempted']} ok={report['run']['ok']} "
              f"partial={report['run']['partial']} error={report['run']['error']} "
              f"added={report['run']['added_candidates']} "
              f"coverage={totals['inspected']}/{totals['total']} "
              f"pending={totals['pending']} blocked={totals['blocked']} "
              f"apply={args.apply}", flush=True)
        if not args.apply:
            return 0

        RMS.git(work, "add", "-A")
        meta, media, root_changes, new_catalogs = RMS.classify_changes(root, work)
        _validate_meta_changes(meta, media, new_catalogs)
        message = "data: backfill download sources"
        changed_meta = {}
        for key in sorted(meta):
            meta_changes = meta.get(key) or {}
            if not meta_changes:
                continue
            rel = f"meta/{key}"
            base, sha = RMS.update_meta_repo(root, rel, meta_changes, message,
                                             outbox_dir, media_commit=None)
            if sha:
                changed_meta[key] = sha

        conflicts = set()
        if changed_meta:
            if args.no_publish_outbox:
                raise RuntimeError("refusing to apply year changes with --no-publish-outbox")
            res = outbox.publish_outbox_merged(
                root, outbox_dir, "chore: publish source backfill outbox",
                protect_existing=True)
            conflicts = {name.rsplit("-", 1)[-1] for name in res["skipped_conflicts"]
                         if name.startswith("anifin-meta-")}
            if res["skipped_conflicts"]:
                print("outbox conflicts, deferring years:",
                      ",".join(sorted(res["skipped_conflicts"])), flush=True)
            if not res["published"] and not conflicts:
                raise RuntimeError("outbox publish failed; refusing to advance state")
            if conflicts:
                _revert_years(work, args.state, args.report, prev_state, conflicts,
                              prev_provenance)
                RMS.git(work, "add", "-A")
                _meta2, _media2, root_changes, _nc = RMS.classify_changes(root, work)
                if (work / args.report).is_file():
                    _write_artifact(args.artifact_report,
                                    (work / args.report).read_text(encoding="utf-8"))

        for path, data in root_changes.items():
            if data is None:
                p = root / path
                if p.exists():
                    p.unlink()
            else:
                RMS.write_bytes(root / path, data)
        if root_changes:
            RMS.git(root, "add", "-A", "--", *sorted(root_changes))
            staged = subprocess.run(
                ["git", "-C", str(root), "diff", "--cached", "--quiet"]).returncode != 0
            if staged:
                RMS.git(root, "config", "user.name", "anifin-sync")
                RMS.git(root, "config", "user.email", "anifin-sync@users.noreply.github.com")
                RMS.git(root, "commit", "-q", "-m", message)
                root_sha = RMS.git(root, "rev-parse", "HEAD").strip()
                if args.no_push_root:
                    print("root committed (not pushed)", root_sha)
                else:
                    RMS.push_root_commit(root, root_changes, root_sha)
            else:
                print("no root changes")
        else:
            print("no root changes")
        if changed_meta:
            print("meta repos staged:", json.dumps(changed_meta, ensure_ascii=False))
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(outbox_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
