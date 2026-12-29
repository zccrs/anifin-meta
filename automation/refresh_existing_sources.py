#!/usr/bin/env python3
"""Refresh existing per-episode `.sources.json` sidecars with the upgraded collector.

Unlike video_sources.py --all (missing sidecars only), this rescan works that
already have sidecars: collect from Mikan bangumi page / AnimeGarden / AniBT /
DMHY / Nyaa and MERGE new candidates into existing lists (never delete old).
"""
import argparse
import concurrent.futures
import gzip
import json
import os
import re
from pathlib import Path

import meta_core as MC
import video_sources as V

LOCK = os.environ.get("ANIFIN_SOURCES_LOCK") or "/tmp/anifin-refill-video-sources.lock"


def merge_sources(old, new):
    seen = set()
    merged = []
    for s in list(old or []) + list(new or []):
        if not isinstance(s, dict):
            continue
        ident = (str(s.get("source") or ""),
                 s.get("infohash") or s.get("magnet") or s.get("torrent_url")
                 or s.get("release_title"))
        if ident in seen:
            continue
        seen.add(ident)
        merged.append(s)
    # 保留旧默认项在前，其余按质量分/大小排序（旧项顺序稳定）
    old_ids = []
    for s in old or []:
        if isinstance(s, dict):
            old_ids.append((str(s.get("source") or ""),
                            s.get("infohash") or s.get("magnet") or s.get("torrent_url")
                            or s.get("release_title")))
    old_pos = {k: i for i, k in enumerate(old_ids)}
    merged.sort(key=lambda s: (0 if (str(s.get("source") or ""),
                                      s.get("infohash") or s.get("magnet")
                                      or s.get("torrent_url") or s.get("release_title")) in old_pos else 1,
                               -int(s.get("score") or 0), -int(s.get("size") or 0)))
    return merged


def refresh_one(root, work, dry_run=False, site_health=None):
    files, _existing = V.episode_files(root)
    targets = {}
    for (path, sn, ep), paths in files.items():
        if path == work.get("path") and len(paths) == 1:
            targets[(sn, ep)] = paths[0]
    if not targets:
        return {"id": work.get("id"), "title": work.get("title"), "added": 0, "files": 0, "skipped": True}
    all_missing = {k: k for k in targets}
    found, errors = V.collect_work(root, work, all_missing, site_health=site_health)
    writes = {}
    added_total = 0
    changed = 0
    for key, rel in targets.items():
        fp = root / rel
        old = []
        default_index = 0
        if fp.is_file():
            try:
                obj0 = json.loads(fp.read_text(encoding="utf-8"))
                old = obj0.get("sources") or []
                default_index = int(obj0.get("default_index") or 0)
            except Exception:
                old = []
        new = found.get(key) or []
        merged = merge_sources(old, new)
        added = len(merged) - len(old)
        if added <= 0 and len(merged) == len(old):
            continue
        added_total += max(0, added)
        changed += 1
        if not dry_run:
            obj = V.source_document(work, key[0], key[1], merged)
            obj["default_index"] = default_index
            writes[rel] = (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode()
    if writes and not dry_run:
        MC.apply_writes(root, writes)
    return {"id": work.get("id"), "title": work.get("title"), "added": added_total,
            "files": changed, "errors": errors}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="builtin_meta")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--year-min", type=int, default=0)
    ap.add_argument("--skip-ids", default="")
    ap.add_argument("--order", default="newest")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    root = Path(args.root).resolve()
    if args.apply:
        Path(LOCK).parent.mkdir(parents=True, exist_ok=True)
    lockf = open(LOCK, "w") if args.apply else None
    if lockf:
        import fcntl
        try:
            fcntl.flock(lockf.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("LOCKED: refill/fresh process is running", flush=True)
            return 2
    catalog = json.loads(gzip.decompress((root / "catalog.json.gz").read_bytes()).decode("utf-8"))
    works = []
    for w in catalog.get("works") or []:
        try:
            if args.year_min and int(str(w.get("year") or "0")[:4]) < args.year_min:
                continue
        except ValueError:
            pass
        p = root / str(w.get("path") or "")
        if p.is_dir() and any(p.glob("**/*.sources.json")):
            works.append(w)
    skip_ids = {x.strip() for x in str(args.skip_ids or "").split(",") if x.strip()}
    if skip_ids:
        works = [w for w in works if str(w.get("id")) not in skip_ids]
    if args.order == "newest":
        works.sort(key=lambda w: V._recency_key(w), reverse=True)
    elif args.order == "oldest":
        works.sort(key=lambda w: V._recency_key(w))
    if args.limit:
        works = works[:args.limit]
    print(f"refresh existing works={len(works)} workers={args.workers} order={args.order} apply={args.apply}", flush=True)
    done = added = changed = 0
    # 一轮扫描内共享站点健康度：宿主级故障几次后本轮不再逐个等超时
    site_health = V.SiteHealth()
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futs = {pool.submit(refresh_one, root, w, not args.apply, site_health): w for w in works}
        for fut in concurrent.futures.as_completed(futs):
            done += 1
            try:
                r = fut.result()
            except Exception as e:
                print(f"ERR {futs[fut].get('id')}: {type(e).__name__}: {str(e)[:120]}", flush=True)
                continue
            added += int(r.get("added") or 0)
            changed += int(r.get("files") or 0)
            if r.get("files"):
                print(f"[{done}/{len(works)}] {r.get('title')} +{r.get('added')} ({r.get('files')} files) total_added={added}", flush=True)
            elif done % 25 == 0 or done == len(works):
                print(f"[{done}/{len(works)}] progress total_added={added} changed_files={changed}", flush=True)
    dead = ",".join(sorted(site_health.dead))
    print(f"DONE works={done} added_candidates={added} changed_files={changed} apply={args.apply} dead_sites={dead or 'none'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
