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
EP_FILE = re.compile(r"S(\d{2})E(\d{2,3})\.")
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
            catalog_episodes = {}
            for season in work_data.get("seasons") or []:
                sn = int(season.get("season") or 1)
                for ep in season.get("episodes") or []:
                    en = int(ep.get("ep") or 0)
                    if en:
                        expected.add((sn, en))
                        catalog_episodes[(sn, en)] = ep
            if not expected:
                try:
                    expected = {(1, ep) for ep in range(1, int(work_data.get("episodes") or 0) + 1)}
                except (TypeError, ValueError):
                    expected = set()
            discovered = set()
            nfo_paths = {}
            source_paths = {}
            episode_stems = {}
            for path in files:
                if not path.is_file():
                    continue
                match = EP_FILE.search(path.name)
                if match and path.suffix.lower() in (".strm", ".nfo", ".json"):
                    # Only the canonical sources sidecars qualify as episode markers.
                    if path.suffix.lower() != ".json" or path.name.endswith(".sources.json"):
                        key = (int(match.group(1)), int(match.group(2)))
                        discovered.add(key)
                        if path.name.endswith(".sources.json"):
                            episode_stems[key] = path.name[:-len(".sources.json")]
                        else:
                            episode_stems.setdefault(key, path.stem)
                        if path.suffix.lower() == ".nfo":
                            nfo_paths[key] = path
                        elif path.name.endswith(".sources.json"):
                            source_paths[key] = path
            episode_keys = expected | discovered
            missing_thumbs, missing_nfos, missing_sources, thin_sources = [], [], [], []
            translations = []
            field_diffs = []
            for sn, en in sorted(episode_keys):
                path = nfo_paths.get((sn, en))
                stem = path.stem if path else episode_stems.get((sn, en), f"S{sn:02d}E{en:02d}")
                thumb_dir = path.parent if path else (source_paths[(sn, en)].parent if (sn, en) in source_paths else work / f"Season {sn:02d}")
                if not path and (sn, en) not in episode_stems:
                    template = next((p.stem for p in files if p.is_file() and p.parent == thumb_dir and EP.search(p.name)), "")
                    if template:
                        stem = EP.sub(f"S{sn:02d}E{en:02d}", template, count=1)
                source = source_paths.get((sn, en)) or (path.with_name(path.stem + ".sources.json") if path else thumb_dir / (stem + ".sources.json"))
                thumb_rel = (thumb_dir / (stem + "-thumb.(jpg|jpeg|png|webp)")).relative_to(root).as_posix()
                if not image_present(thumb_dir, stem + "-thumb"):
                    missing_thumbs.append(thumb_rel)
                if not path:
                    missing_nfos.append(f"{rel}/Season {sn:02d}/*S{sn:02d}E{en:02d}.nfo")
                count = source_count(source)
                if count == 0:
                    missing_sources.append(source.relative_to(root).as_posix())
                elif count == 1:
                    thin_sources.append(source.relative_to(root).as_posix())
                if not path:
                    continue
                try:
                    node = ET.parse(path).getroot()
                    ep_title = (node.findtext("title") or "").strip()
                    plot = (node.findtext("plot") or "").strip()
                    if not translated_text(ep_title):
                        translations.append(path.relative_to(root).as_posix() + " [title]")
                    if not translated_text(plot):
                        translations.append(path.relative_to(root).as_posix() + " [plot]")
                    catalog_ep = catalog_episodes.get((sn, en), {})
                    for field, actual in (("title", ep_title), ("plot", plot)):
                        expected_value = str(catalog_ep.get(field) or "").strip()
                        if expected_value and not actual:
                            field_diffs.append(path.relative_to(root).as_posix() + f" [{field}: missing]")
                        elif expected_value and actual != expected_value:
                            field_diffs.append(path.relative_to(root).as_posix() + f" [{field}: differs]")
                except ET.ParseError:
                    add(rows, year, title, f"meta/{year}/{rel}", "无效NFO XML", [path.relative_to(root).as_posix()], 1)
            extra_nfos = sorted(set(nfo_paths) - expected)
            for sn, en in extra_nfos:
                missing_thumbs[:] = [p for p in missing_thumbs if f"S{sn:02d}E{en:02d}-thumb" not in p]
            if extra_nfos:
                add(rows, year, title, f"meta/{year}/{rel}", "多余分集NFO", [nfo_paths[k].relative_to(root).as_posix() for k in extra_nfos], len(extra_nfos))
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
                    add(rows, year, title, f"meta/{year}/{rel}", "无效NFO XML", [show_nfo.relative_to(root).as_posix()], 1)
            movie_nfo = work / "movie.nfo"
            if movie_nfo.is_file():
                try:
                    node = ET.parse(movie_nfo).getroot()
                    for field in ("title", "plot"):
                        if not translated_text(node.findtext(field) or ""):
                            translations.append(movie_nfo.relative_to(root).as_posix() + f" [{field}]")
                except ET.ParseError:
                    add(rows, year, title, f"meta/{year}/{rel}", "无效NFO XML", [movie_nfo.relative_to(root).as_posix()], 1)
            for field in ("title", "plot"):
                expected_value = str(work_data.get(field) or "").strip()
                nfo_path = movie_nfo if is_movie else show_nfo
                if expected_value and nfo_path.is_file():
                    try:
                        actual = (ET.parse(nfo_path).getroot().findtext(field) or "").strip()
                        if not actual:
                            field_diffs.append(nfo_path.relative_to(root).as_posix() + f" [{field}: missing]")
                        elif actual != expected_value:
                            field_diffs.append(nfo_path.relative_to(root).as_posix() + f" [{field}: differs]")
                    except ET.ParseError:
                        pass
            if field_diffs:
                add(rows, year, title, f"meta/{year}/{rel}", "NFO字段与catalog不一致/缺失", field_diffs, len(field_diffs))
            if translations:
                add(rows, year, title, f"meta/{year}/{rel}", "缺翻译（标题/简介）", translations, len(translations))
            if is_movie:
                movie_source = work / "movie.sources.json"
                count = source_count(movie_source)
                if count == 0:
                    missing_sources.append(movie_source.relative_to(root).as_posix())
                elif count == 1:
                    thin_sources.append(movie_source.relative_to(root).as_posix())
            if missing_sources:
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
