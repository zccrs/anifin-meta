#!/usr/bin/env python3
"""Rename romanized episode sidecars to the Chinese catalog title.

Adapted to the split metadata layout: the catalog and work tree are read from
``meta/<year>/`` (and optional image binaries from an ``anifin-media-<year>``
checkout via ``--media-root``).  Dry-run by default; ``--apply`` renames the
episode sidecars, updates ``.anifin-stat`` path fields and catalog episode
thumbnail paths, and rewrites path references in the root ``provenance/*.json``
documents.
"""
from __future__ import annotations

import argparse
import gzip
import json
from collections import Counter
from pathlib import Path
import re

CATALOG = "catalog.json.gz"
PROVENANCE = "provenance"
EPISODE_FILE = re.compile(r"^(.+?) - (S\d+E\d+)(.*)$")
SIDECAR_SUFFIXES = (
    ".nfo", ".strm", ".sources.json", ".danmaku.json", ".anifin-stat",
    ".webp", ".jpg", ".jpeg", ".png",
)
IMAGE_SUFFIXES = (".webp", ".jpg", ".jpeg", ".png")
KINDS = ("nfo", "strm", "sources", "stat", "thumb", "danmaku")
STAT_SUFFIX = ".anifin-stat"


def chinese(value):
    return bool(re.search(r"[\u3400-\u9fff]", str(value or "")))


def sidecar_kind(name):
    if name.endswith(STAT_SUFFIX):
        return "stat"
    if name.endswith(".sources.json"):
        return "sources"
    if name.endswith(".danmaku.json"):
        return "danmaku"
    if name.endswith(".nfo"):
        return "nfo"
    if name.endswith(".strm"):
        return "strm"
    if name.endswith(IMAGE_SUFFIXES):
        return "thumb"
    return ""


def manifest_years(root):
    manifest = root / "manifest.json"
    if manifest.is_file():
        data = json.loads(manifest.read_text(encoding="utf-8"))
        years = data.get("years") if isinstance(data, dict) else None
        if isinstance(years, dict):
            return sorted(years, key=lambda x: int(x) if str(x).isdigit() else str(x))
    meta = root / "meta"
    if not meta.is_dir():
        return []
    return sorted(p.name for p in meta.iterdir()
                  if p.is_dir() and p.name.isdigit())


def collect_renames(base_root, catalog, image_only=False):
    renames = {}
    counts = Counter()
    destinations = set()
    works = 0
    for work in catalog.get("works") or []:
        title = str(work.get("title") or "").strip()
        if not chinese(title):
            continue
        rel_path = str(work.get("path") or "").strip("/")
        if not rel_path:
            continue
        work_dir = base_root / rel_path
        if not work_dir.is_dir():
            continue
        touched = False
        for path in sorted(work_dir.glob("Season */*")):
            if not path.is_file():
                continue
            name = path.name
            if image_only:
                if not name.endswith(IMAGE_SUFFIXES):
                    continue
            elif not name.endswith(SIDECAR_SUFFIXES):
                continue
            match = EPISODE_FILE.match(name)
            if not match:
                continue
            if chinese(match.group(1)):
                continue
            new_name = f"{title} - {match.group(2)}{match.group(3)}"
            if new_name == name:
                continue
            old_rel = path.relative_to(base_root).as_posix()
            new_rel = path.with_name(new_name).relative_to(base_root).as_posix()
            dest = path.with_name(new_name)
            if dest.exists():
                raise ValueError(f"rename collision: {dest}")
            if new_rel in destinations:
                raise ValueError(f"rename destination collision: {base_root / new_rel}")
            destinations.add(new_rel)
            renames[old_rel] = new_rel
            kind = sidecar_kind(name)
            if kind:
                counts[kind] += 1
            touched = True
        if touched:
            works += 1
    return renames, counts, works


def replace_paths(value, renames):
    if isinstance(value, dict):
        return {k: replace_paths(v, renames) for k, v in value.items()}
    if isinstance(value, list):
        return [replace_paths(v, renames) for v in value]
    if isinstance(value, str):
        return renames.get(value, value)
    return value


def catalog_thumb_changes(catalog, renames):
    changes = []
    for work in catalog.get("works") or []:
        rel_path = str(work.get("path") or "").strip("/")
        if not rel_path:
            continue
        for season in work.get("seasons") or []:
            if not isinstance(season, dict):
                continue
            for episode in season.get("episodes") or []:
                if not isinstance(episode, dict):
                    continue
                thumb = episode.get("thumb")
                if not isinstance(thumb, str) or not thumb:
                    continue
                old_full = f"{rel_path}/{thumb.lstrip('/')}"
                new_full = None
                if old_full in renames:
                    new_full = renames[old_full]
                elif old_full + STAT_SUFFIX in renames:
                    new_full = renames[old_full + STAT_SUFFIX]
                    if new_full.endswith(STAT_SUFFIX):
                        new_full = new_full[:-len(STAT_SUFFIX)]
                if new_full is None or not new_full.startswith(rel_path + "/"):
                    continue
                new_thumb = new_full[len(rel_path) + 1:]
                if new_thumb != thumb:
                    changes.append((work, episode, new_thumb))
    return changes


def load_catalog(year_root):
    path = year_root / CATALOG
    return json.loads(gzip.decompress(path.read_bytes()))


def plan_year(root, year, media_root=None):
    year_root = root / "meta" / year
    catalog_path = year_root / CATALOG
    if not catalog_path.is_file():
        raise FileNotFoundError(f"missing year catalog: {catalog_path}")
    catalog = load_catalog(year_root)
    renames, counts, works = collect_renames(year_root, catalog)
    media_renames, media_counts, media_works = {}, Counter(), 0
    if media_root is not None:
        media_root = Path(media_root).resolve()
        media_renames, media_counts, media_works = collect_renames(
            media_root, catalog, image_only=True)
    combined = dict(renames)
    for old, new in media_renames.items():
        if old in combined and combined[old] != new:
            raise ValueError(f"media rename mismatch: {media_root / old}")
        combined[old] = new
    thumbs = catalog_thumb_changes(catalog, combined)
    return {
        "year": year,
        "meta_root": year_root,
        "media_root": media_root,
        "renames": renames,
        "media_renames": media_renames,
        "counts": counts,
        "media_counts": media_counts,
        "works": works,
        "media_works": media_works,
        "catalog_thumb_refs": len(thumbs),
    }


def update_stat_path(path, old_rel, new_rel):
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    old_path = doc.get("path")
    if not isinstance(old_path, str):
        return False
    old_image = old_rel[:-len(STAT_SUFFIX)] if old_rel.endswith(STAT_SUFFIX) else old_rel
    new_image = new_rel[:-len(STAT_SUFFIX)] if new_rel.endswith(STAT_SUFFIX) else new_rel
    if old_path == old_image:
        new_path = new_image
    elif old_path.endswith("/" + old_image):
        new_path = old_path[:-len(old_image)] + new_image
    else:
        return False
    if new_path == old_path:
        return False
    doc["path"] = new_path
    path.write_text(json.dumps(doc, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":")), encoding="utf-8")
    return True


def apply_renames(base_root, renames):
    for old_rel, new_rel in renames.items():
        src = base_root / old_rel
        dst = base_root / new_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            raise ValueError(f"rename collision: {dst}")
        src.rename(dst)


def apply_year(plan):
    meta_root = plan["meta_root"]
    apply_renames(meta_root, plan["renames"])
    media_renamed = 0
    if plan["media_root"] is not None:
        apply_renames(plan["media_root"], plan["media_renames"])
        media_renamed = sum(plan["media_counts"].values())
    stat_updated = 0
    for old_rel, new_rel in plan["renames"].items():
        if old_rel.endswith(STAT_SUFFIX):
            if update_stat_path(meta_root / new_rel, old_rel, new_rel):
                stat_updated += 1
    thumbs_updated = 0
    if plan["catalog_thumb_refs"]:
        catalog_path = meta_root / CATALOG
        catalog = load_catalog(meta_root)
        combined = dict(plan["renames"])
        combined.update(plan["media_renames"])
        changes = catalog_thumb_changes(catalog, combined)
        for _, episode, new_thumb in changes:
            episode["thumb"] = new_thumb
        if changes:
            catalog_path.write_bytes(gzip.compress(
                json.dumps(catalog, ensure_ascii=False, separators=(",", ":")).encode(),
                mtime=0))
            thumbs_updated = len(changes)
    return {
        "renamed": sum(plan["counts"].values()),
        "counts": plan["counts"],
        "stat_paths_updated": stat_updated,
        "catalog_thumbs_updated": thumbs_updated,
        "media_renamed": media_renamed,
    }


def _count_path_changes(value, renames):
    if isinstance(value, dict):
        return sum(_count_path_changes(v, renames) for v in value.values())
    if isinstance(value, list):
        return sum(_count_path_changes(v, renames) for v in value)
    if isinstance(value, str):
        return int(value in renames)
    return 0


def provenance_preview(root, renames, apply=False):
    docs_changed = 0
    paths_changed = 0
    prov_dir = root / PROVENANCE
    if not prov_dir.is_dir() or not renames:
        return 0, 0
    for path in sorted(prov_dir.glob("*.json")):
        try:
            original = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        updated = replace_paths(original, renames)
        if updated == original:
            continue
        docs_changed += 1
        paths_changed += _count_path_changes(original, renames)
        if apply:
            path.write_text(json.dumps(updated, ensure_ascii=False, sort_keys=True,
                                       indent=2) + "\n", encoding="utf-8")
    return docs_changed, paths_changed


def select_years(root, requested):
    if requested:
        years = []
        for year in requested:
            if year not in years:
                years.append(year)
        for year in years:
            catalog_path = root / "meta" / year / CATALOG
            if not catalog_path.is_file():
                raise SystemExit(f"missing year catalog: {catalog_path}")
        return years
    years = [year for year in manifest_years(root)
             if (root / "meta" / year / CATALOG).is_file()]
    if not years:
        raise SystemExit(f"no year catalogs found under {root / 'meta'}")
    return years


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--year", action="append", metavar="YEAR",
                        help="year repository to process; repeatable (default: all initialized years)")
    parser.add_argument("--media-root", type=Path,
                        help="anifin-media-<year> checkout for --year (renames image binaries)")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    years = select_years(root, args.year)
    if args.media_root is not None and len(years) != 1:
        parser.error("--media-root requires a single --year")
    plans = []
    all_renames = {}
    for year in years:
        media_root = args.media_root.resolve() if args.media_root is not None else None
        plan = plan_year(root, year, media_root=media_root)
        plans.append(plan)
        for old_rel, new_rel in plan["renames"].items():
            if old_rel in all_renames:
                raise ValueError(f"duplicate rename source across years: {old_rel}")
            all_renames[old_rel] = new_rel
    total = Counter()
    for plan in plans:
        counts = plan["counts"]
        total.update(counts)
        files = sum(counts.values())
        print(f"year={plan['year']} works={plan['works']} files={files} "
              + " ".join(f"{kind}={counts.get(kind, 0)}" for kind in KINDS)
              + f" catalog_thumbs={plan['catalog_thumb_refs']}")
        if plan["media_root"] is not None:
            print(f"year={plan['year']} media_works={plan['media_works']} "
                  f"media_thumbs={sum(plan['media_counts'].values())}")
        elif any(old.endswith(STAT_SUFFIX) for old in plan["renames"]):
            print(f"note: year={plan['year']} media binaries not checked out; "
                  "pass --media-root to rename anifin-media-<year> thumbnails")
    total_files = sum(total.values())
    docs, refs = provenance_preview(root, all_renames)
    print(f"total works={sum(p['works'] for p in plans)} files={total_files} "
          + " ".join(f"{kind}={total.get(kind, 0)}" for kind in KINDS)
          + f" provenance_documents={docs} provenance_paths={refs}")
    for plan in plans:
        for old_rel, new_rel in list(plan["renames"].items())[:2]:
            print(f"{plan['year']}: {old_rel} -> {new_rel}")
    if not args.apply:
        return 0
    renamed = thumbs = stats = media = 0
    for plan in plans:
        result = apply_year(plan)
        renamed += result["renamed"]
        stats += result["stat_paths_updated"]
        thumbs += result["catalog_thumbs_updated"]
        media += result["media_renamed"]
    docs_updated, _ = provenance_preview(root, all_renames, apply=True)
    print(f"applied: renamed={renamed} stat_paths_updated={stats} "
          f"catalog_thumbs_updated={thumbs} media_thumbs_renamed={media} "
          f"provenance_documents_updated={docs_updated}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
