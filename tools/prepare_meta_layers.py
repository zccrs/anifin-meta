#!/usr/bin/env python3
"""Split anifin-meta year repositories into Docker COPY layers.

New layout (root repository):
  manifest.json
  meta/<year>/...          git submodule -> anifin-meta-<year>
  meta/common/...          git submodule -> anifin-meta-common

Output:
  build_meta/base/         manifest, global indexes, merged catalog,
                           common stats (cast/*.anifin-stat)
  build_meta/<year>/static  everything except *.sources.json / *.danmaku.json
                            (including *.anifin-stat sidecars)
  build_meta/<year>/sources *.sources.json
  build_meta/<year>/danmaku *.danmaku.json

Only file names are inspected for .anifin-stat; sidecar contents are never read.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import shutil
import subprocess
from pathlib import Path

ROOT_FILES = [
    "manifest.json", "platforms.json", "airing.json", "tmdb_ids.json",
    "bangumi_tmdb.json", "tmdb_pages.jsonl", "translation_cache.json",
    "bili_matches.json", "xiaoya_matches.json", "fribb_map.json",
    "external_sources.json", "download_sources_format.md", "NOTICE.md",
    "README.md", "REUSE.toml",
]
ROOT_DIRS = ["LICENSES", "provenance"]


def place(src: Path, dst: Path):
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def root_submodule_years(root: Path):
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "ls-tree", "HEAD", "meta/"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    except OSError:
        return []
    if proc.returncode != 0:
        return []
    years = []
    for line in proc.stdout.splitlines():
        parts = line.split(None, 3)
        if len(parts) != 4:
            continue
        mode, _typ, _sha, path = parts
        if mode != "160000" or not path.startswith("meta/"):
            continue
        key = path[len("meta/"):]
        if key and "/" not in key and key != "common":
            years.append(key)
    return sorted(set(years), key=lambda x: int(x) if x.isdigit() else str(x))


def load_years(root: Path):
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    years = root_submodule_years(root)
    if not years:
        years = sorted((manifest.get("years") or {}).keys(),
                       key=lambda x: int(x) if str(x).isdigit() else str(x))
    return manifest, years


def merge_catalog(root: Path, years):
    works = []
    for y in years:
        cat = root / "meta" / y / "catalog.json.gz"
        if not cat.is_file():
            continue
        data = json.loads(gzip.decompress(cat.read_bytes()))
        works.extend(data.get("works") or [])
    return {"count": len(works), "works": works}


def build_layers(root: Path, out: Path) -> dict:
    root = root.resolve()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    _, years = load_years(root)
    counts = {"base": 0, "static": 0, "sources": 0, "danmaku": 0}

    base = out / "base"
    base.mkdir(parents=True)
    for name in ROOT_FILES:
        p = root / name
        if p.is_file():
            place(p, base / name)
            counts["base"] += 1
    for name in ROOT_DIRS:
        p = root / name
        if p.is_dir():
            for f in p.rglob("*"):
                if f.is_file():
                    rel = f.relative_to(root)
                    place(f, base / rel)
                    counts["base"] += 1

    # merged catalog for the existing app layout
    merged = merge_catalog(root, years)
    (base / "catalog.json.gz").write_bytes(gzip.compress(
        json.dumps(merged, ensure_ascii=False, separators=(",", ":")).encode(), mtime=0))
    counts["base"] += 1

    # common stats (cast avatars) go into base, without touching sidecar contents
    common = root / "meta" / "common"
    if common.is_dir():
        for f in common.rglob("*"):
            if not f.is_file():
                continue
            rel = f.relative_to(common)
            place(f, base / rel)
            counts["base"] += 1

    for y in years:
        src = root / "meta" / y
        if not src.is_dir():
            raise SystemExit(f"missing meta/{y}; initialize submodules first")
        static, sources, danmaku = (out / y / x for x in ("static", "sources", "danmaku"))
        for d in (static, sources, danmaku):
            d.mkdir(parents=True, exist_ok=True)
        for f in src.rglob("*"):
            if not f.is_file():
                continue
            rel = f.relative_to(src)
            if (rel.as_posix() in ("catalog.json.gz", ".git", ".gitmodules") or
                    rel.parts[:1] == ("media",)):
                continue
            if f.name.endswith(".sources.json"):
                place(f, sources / rel); counts["sources"] += 1
            elif f.name.endswith(".danmaku.json"):
                place(f, danmaku / rel); counts["danmaku"] += 1
            else:
                place(f, static / rel); counts["static"] += 1
    return counts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=".")
    ap.add_argument("--out", default="build_meta")
    args = ap.parse_args()
    root = Path(args.src)
    out = Path(args.out)
    counts = build_layers(root, out)
    print(f"meta layers: base={counts['base']} static={counts['static']} "
          f"sources={counts['sources']} danmaku={counts['danmaku']} -> {out}")


if __name__ == "__main__":
    main()
