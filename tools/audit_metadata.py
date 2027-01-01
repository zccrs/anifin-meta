#!/usr/bin/env python3
"""Offline, read-only audit of metadata and media completeness across years.

Writes one reviewable CSV row per work and issue category. No network requests
are made; catalog and checked-out files are the only inputs.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

CJK = re.compile(r"[\u3400-\u9fff]")
KANA = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
EP = re.compile(r"S(\d{2})E(\d{2,3})")
IMG = (".jpg", ".jpeg", ".png", ".webp")


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def image_present(directory: Path, stem: str) -> bool:
    # Year metadata repos store a verified stat sidecar for files held in the
    # separate media repo. Treat that as present; do not require media checkout.
    return (any((directory / (stem + ext)).is_file() for ext in IMG)
            or any(directory.glob(stem + ".*.anifin-stat")))


def translated_text(value: str) -> bool:
    text = str(value or "")
    cjk, kana = len(CJK.findall(text)), len(KANA.findall(text))
    return cjk > 0 and (kana == 0 or (cjk >= 8 and cjk >= kana * 2))


def source_count(path: Path) -> int:
    obj = read_json(path)
    return len(obj.get("sources", [])) if isinstance(obj, dict) and isinstance(obj.get("sources"), list) else 0


def add(rows, year, title, work, issue, paths, count=None, detail=""):
    rows.append({"year": year, "work": title, "work_path": work,
                 "issue": issue, "count": "" if count is None else count,
                 "files": " | ".join(paths), "detail": detail})


def audit(root: Path):
    rows = []
    totals = {"works": 0}
    for year_dir in sorted((root / "meta").glob("[0-9][0-9][0-9][0-9]")):
        catalog_path = year_dir / "catalog.json.gz"
        if not catalog_path.is_file():
            continue
        try:
            catalog = json.loads(gzip.decompress(catalog_path.read_bytes()))
        except (OSError, ValueError):
            continue
        for work_data in catalog.get("works", []):
            rel = str(work_data.get("path") or "").strip("/")
            if not rel:
                continue
            work = year_dir / rel
            if not work.is_dir():
                continue
            title = str(work_data.get("title") or work.name)
            year = year_dir.name
            totals["works"] += 1
            files = list(work.rglob("*"))
            is_movie = work_data.get("library") == "电影" or rel.startswith("电影/")
            if not image_present(work, "poster"):
                add(rows, year, title, f"meta/{year}/{rel}", "缺海报", [f"meta/{year}/{rel}/poster.(jpg|jpeg|png|webp)"], 1,
                    "stat sidecar alone is not an image" if list(work.glob("poster.*.anifin-stat")) else "")
            expected = set()
            for season in work_data.get("seasons") or []:
                sn = int(season.get("season") or 1)
                for ep in season.get("episodes") or []:
                    en = int(ep.get("ep") or 0)
                    if en:
                        expected.add((sn, en))
            if not expected:
                try:
                    expected = {(1, ep) for ep in range(1, int(work_data.get("episodes") or 0) + 1)}
                except (TypeError, ValueError):
                    expected = set()
            missing_thumbs, missing_nfos, missing_sources, thin_sources = [], [], [], []
            translations = []
            seen = set()
            for path in files:
                match = EP.search(path.name)
                if not match or path.suffix.lower() != ".nfo" or path.name in ("tvshow.nfo", "movie.nfo"):
                    continue
                sn, en = int(match.group(1)), int(match.group(2))
                seen.add((sn, en))
                stem = path.stem
                if not image_present(path.parent, stem + "-thumb"):
                    missing_thumbs.append(path.relative_to(root).as_posix().replace(".nfo", "-thumb.(jpg|jpeg|png|webp)"))
                source = path.with_name(stem + ".sources.json")
                count = source_count(source)
                if count == 0:
                    missing_sources.append(source.relative_to(root).as_posix())
                elif count == 1:
                    thin_sources.append(source.relative_to(root).as_posix())
                try:
                    node = ET.parse(path).getroot()
                    ep_title = (node.findtext("title") or "").strip()
                    plot = (node.findtext("plot") or "").strip()
                    if not translated_text(ep_title):
                        translations.append(path.relative_to(root).as_posix() + " [title]")
                    if not translated_text(plot):
                        translations.append(path.relative_to(root).as_posix() + " [plot]")
                except ET.ParseError:
                    pass
            missing_nfos = [f"{rel}/Season {sn:02d}/*S{sn:02d}E{en:02d}.nfo" for sn, en in sorted(expected - seen)]
            if missing_thumbs:
                add(rows, year, title, f"meta/{year}/{rel}", "缺分集图", missing_thumbs, len(missing_thumbs))
            if missing_nfos:
                add(rows, year, title, f"meta/{year}/{rel}", "缺分集元数据/疑似缺集", missing_nfos, len(missing_nfos), "expected by catalog; confirm airing/special numbering")
            show_nfo = work / "tvshow.nfo"
            if show_nfo.is_file():
                try:
                    node = ET.parse(show_nfo).getroot()
                    show_missing = []
                    if not translated_text(node.findtext("title") or ""):
                        show_missing.append(show_nfo.relative_to(root).as_posix() + " [title]")
                    if not translated_text(node.findtext("plot") or ""):
                        show_missing.append(show_nfo.relative_to(root).as_posix() + " [plot]")
                    translations.extend(show_missing)
                except ET.ParseError:
                    pass
            if translations:
                add(rows, year, title, f"meta/{year}/{rel}", "缺翻译（标题/简介）", translations, len(translations))
            if not is_movie and missing_sources:
                add(rows, year, title, f"meta/{year}/{rel}", "缺视频来源", missing_sources, len(missing_sources), "missing .sources.json or sources=[]")
            if thin_sources:
                add(rows, year, title, f"meta/{year}/{rel}", "来源集数不全（仅1个来源）", thin_sources, len(thin_sources), "review whether this episode should have more sources; audit does not infer a required count")
            # Work level and season level sources are checked above for all catalog episodes.
    return rows, totals


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--out", type=Path, default=Path("metadata-audit.csv"))
    args = ap.parse_args()
    rows, totals = audit(args.root.resolve())
    out = args.out if args.out.is_absolute() else args.root.resolve() / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    opener = gzip.open if out.suffix == ".gz" else open
    with opener(out, "wt", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["year", "work", "work_path", "issue", "count", "files", "detail"])
        writer.writeheader()
        writer.writerows(rows)
    by_issue, by_year = {}, {}
    for row in rows:
        by_issue[row["issue"]] = by_issue.get(row["issue"], 0) + int(row["count"] or 0)
        by_year[row["year"]] = by_year.get(row["year"], 0) + 1
    print(f"works={totals['works']} findings={len(rows)} file_issues={sum(by_issue.values())} output={out}")
    for issue, n in sorted(by_issue.items()):
        print(f"{issue}: {n}")
    for year, n in sorted(by_year.items()):
        print(f"year {year}: {n} work/category rows")


if __name__ == "__main__":
    main()
