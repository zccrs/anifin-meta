#!/usr/bin/env python3
"""Backfill Bilibili candidates into existing per-episode `.sources.json` files.

Only adds `source=bilibili` candidates and never removes existing sources; the
default_index stays 0 and merged candidates follow the documented score order.
Works with sidecars (including currently empty ones) in a year metadata repo.
"""
import argparse
import concurrent.futures
import gzip
import json
import os
import sys
import time
from pathlib import Path

import meta_core as MC
import video_sources as V

LOCK = os.environ.get("ANIFIN_BILI_LOCK") or "/tmp/anifin-backfill-bilibili.lock"


def candidate_identity(cand):
    bili = cand.get("bili_ep") if isinstance(cand.get("bili_ep"), dict) else {}
    return (str(cand.get("source") or ""),
            str(cand.get("release_title") or cand.get("title") or ""),
            str(cand.get("page_url") or bili.get("bvid") or bili.get("ep_id") or ""))


def merge_sources(old, new):
    """Keep existing candidates in order and append new Bilibili candidates."""
    seen = set()
    merged = []
    for cand in old or []:
        if not isinstance(cand, dict):
            continue
        ident = candidate_identity(cand)
        if ident in seen:
            continue
        seen.add(ident)
        merged.append(cand)
    fresh = [c for c in new or [] if isinstance(c, dict)]
    fresh.sort(key=lambda c: (-int(c.get("score") or 0),
                              -(c.get("bili_ep") or {}).get("play", 0),
                              str(c.get("release_title") or "")))
    for cand in fresh:
        ident = candidate_identity(cand)
        if ident in seen:
            continue
        seen.add(ident)
        merged.append(cand)
    return merged


def backfill_one(root, work, files, dry_run=False, cookies=None):
    path = str(work.get("path") or "")
    targets = {}
    for (fpath, sn, ep), paths in files.items():
        if fpath == path and len(paths) == 1:
            targets[(sn, ep)] = paths[0]
    if not targets:
        return {"id": work.get("id"), "title": work.get("title"),
                "added": 0, "files": 0, "skipped": True}
    missing = {key: key for key in targets}
    try:
        found, errors = V.collect_work(
            root, work, missing, sites=["bilibili"], bili_cookies=cookies)
    except Exception as exc:                          # noqa: BLE001
        found, errors = {}, [f"bilibili: {exc}"][:1]
    writes = {}
    added_total = 0
    changed = 0
    for key, rel in targets.items():
        fp = Path(root) / rel
        old = []
        default_index = 0
        if fp.is_file():
            try:
                obj = json.loads(fp.read_text(encoding="utf-8"))
                old = obj.get("sources") or []
                default_index = int(obj.get("default_index") or 0)
            except (OSError, ValueError):
                old = []
        new = found.get(key) or []
        merged = merge_sources(old, new)
        added = len(merged) - len(old)
        if added <= 0:
            continue
        added_total += added
        changed += 1
        if not dry_run:
            doc = None
            if fp.is_file():
                try:
                    doc = json.loads(fp.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    doc = None
            if not isinstance(doc, dict):
                doc = V.source_document(work, key[0], key[1], merged)
                doc["default_index"] = default_index
            else:
                doc = dict(doc)
                doc["sources"] = merged
                doc["default_index"] = default_index
                prov = doc.get("provenance")
                if isinstance(prov, dict):
                    sites = set(prov.get("sites") or [])
                    sites.add("bilibili")
                    prov = dict(prov)
                    prov["sites"] = sorted(sites)
                    doc["provenance"] = prov
            writes[rel] = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode()
    if writes and not dry_run:
        MC.apply_writes(root, writes)
    return {"id": work.get("id"), "title": work.get("title"),
            "added": added_total, "files": changed, "errors": errors}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="builtin_meta")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--year-min", type=int, default=0)
    ap.add_argument("--skip-ids", default="")
    ap.add_argument("--path-contains", default="")
    ap.add_argument("--skip-covered", action="store_true",
                    help="skip works that already have any source=bilibili candidate")
    ap.add_argument("--bilibili-cookies", default=None,
                    help="optional login cookies; env ANIFIN_BILI_COOKIES/BILIBILI_COOKIES")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    root = Path(args.root).resolve()
    lockf = open(LOCK, "w") if args.apply else None
    if lockf:
        import fcntl
        try:
            fcntl.flock(lockf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("LOCKED: backfill process is running", flush=True)
            return 2
    catalog = json.loads(gzip.decompress((root / "catalog.json.gz").read_bytes()))
    files, _existing = V.episode_files(root)
    active_paths = {path for path, _sn, _ep in files}
    works = []
    for w in catalog.get("works") or []:
        try:
            if args.year_min and int(str(w.get("year") or "0")[:4]) < args.year_min:
                continue
        except ValueError:
            pass
        path = str(w.get("path") or "")
        if path not in active_paths or not (root / path).is_dir():
            continue
        if args.path_contains and args.path_contains not in path:
            continue
        works.append(w)
    skip_ids = {x.strip() for x in str(args.skip_ids or "").split(",") if x.strip()}
    if skip_ids:
        works = [w for w in works if str(w.get("id")) not in skip_ids]
    works.sort(key=lambda w: V._recency_key(w), reverse=True)
    if args.skip_covered:
        covered = set()
        for (fpath, _sn, _ep), paths in files.items():
            if fpath in covered:
                continue
            for rel in paths:
                fp = root / rel
                if not fp.is_file():
                    continue
                try:
                    obj = json.loads(fp.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if any(isinstance(s, dict) and s.get("source") == "bilibili"
                       for s in (obj.get("sources") or [])):
                    covered.add(fpath)
                    break
        works = [w for w in works if str(w.get("path") or "") not in covered]
    if args.limit:
        works = works[:args.limit]
    cookies = args.bilibili_cookies
    print(f"bilibili backfill works={len(works)} workers={args.workers} apply={args.apply}",
          flush=True)
    done = added = changed = errors_total = 0
    t0 = time.time()
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = {pool.submit(backfill_one, root, w, files, not args.apply, cookies): w
                for w in works}
        for fut in concurrent.futures.as_completed(futs):
            done += 1
            try:
                r = fut.result()
            except Exception as exc:                  # noqa: BLE001
                print(f"ERR {futs[fut].get('id')}: {type(exc).__name__}: {str(exc)[:120]}",
                      flush=True)
                continue
            added += int(r.get("added") or 0)
            changed += int(r.get("files") or 0)
            errors = [str(x) for x in (r.get("errors") or [])]
            if errors:
                errors_total += len(errors)
                print(f"WARN {r.get('id')}: {'; '.join(errors[:3])}", flush=True)
            if r.get("files"):
                print(f"[{done}/{len(works)}] {r.get('title')} +{r.get('added')} "
                      f"({r.get('files')} files) total_added={added} "
                      f"elapsed={int(time.time() - t0)}s", flush=True)
            elif done % 20 == 0 or done == len(works):
                print(f"[{done}/{len(works)}] progress total_added={added} "
                      f"changed_files={changed} elapsed={int(time.time() - t0)}s", flush=True)
    print(f"DONE works={done} added_candidates={added} changed_files={changed} "
          f"errors={errors_total} apply={args.apply} elapsed={int(time.time() - t0)}s", flush=True)
    # Per-work risk-control/network warnings must not discard candidates already
    # added for other works.  Only a dry run reports warnings through exit status.
    return 2 if errors_total and not args.apply else 0


if __name__ == "__main__":
    raise SystemExit(main())
