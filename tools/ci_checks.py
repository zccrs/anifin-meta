#!/usr/bin/env python3
"""Structural CI checks for anifin metadata repositories.

Usage: python tools/ci_checks.py [root|meta|media] [--changed-only]
Warnings are emitted as GitHub annotations; certain structural errors fail CI.
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

LATIN = re.compile(r"^[\W\d_]*[A-Za-z][A-Za-z\W\d_]*$", re.UNICODE)
KANA = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
CHINESE = re.compile(r"[\u3400-\u9fff]")
EPISODE = re.compile(r" - S\d{2}E\d{2,3}\.")
EPISODE_SEASON = re.compile(r" - S(\d{2})E\d{2,3}\.")
SEASON_DIR = re.compile(r"^Season (\d{2})$")
WORK_ID = re.compile(r"^[0-9a-f]{12}$", re.IGNORECASE)
PART_OR_SPECIAL = re.compile(r"(?:第\s*[二2]部分|第\s*\d+部分|part\s*\d+|上篇|下篇|上部|下部|NHK|特别篇|特別編|特别篇)", re.IGNORECASE)
SEASON_LABEL_NUMBER = re.compile(r"第\s*([0-9一二三四五六七八九十]+)\s*季")
TITLE_SEASON_HINT = re.compile(r"(?:第\s*[0-9一二三四五六七八九十]+\s*(?:季|期|部分)|\bSeason\s*\d+\b|\bS\d{1,2}\b)", re.IGNORECASE)
SERIES_ID_MISSING_ALLOWLIST = {
    "我爱我": ("TMDB IDs 16941 and 106840 identify separate season-level records; "
                "no shared series-level TMDB/TVDB ID is verified."),
    "猫猫的呢喃": ("TMDB series lookup has no verified series ID (tmdb_ids source=fail); "
                   "Bangumi 707667 is not an allowed series_id namespace under the current policy."),
}


def season_ordinal(value: str) -> int | None:
    match = SEASON_LABEL_NUMBER.search(value or "")
    if not match:
        return None
    token = match.group(1)
    if token.isdigit():
        return int(token)
    chinese = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
               "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    if token in chinese:
        return chinese[token]
    if token == "十":
        return 10
    if "十" in token and len(token) <= 3:
        left, _, right = token.partition("十")
        tens = chinese.get(left, 1) if left else 1
        ones = chinese.get(right, 0) if right else 0
        return tens * 10 + ones
    return None


class Checks:
    def __init__(self, root: Path):
        self.root = root
        self.errors: list[str] = []
        self.warnings: list[str] = []
        self._media_warning_emitted = False
        self._changed_files: set[str] | None = None

    def media_ready(self) -> bool:
        media = self.root / "media"
        return media.is_dir() and ((media / ".git").exists() or any(media.iterdir()))

    def media_unavailable(self, rel: str) -> None:
        if not self._media_warning_emitted:
            self.warn(f"media submodule 未 checkout，跳过逐文件存在性判断: {rel}")
            self._media_warning_emitted = True

    def error(self, message: str) -> None:
        self.errors.append(message)

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def catalog(self):
        p = self.root / "catalog.json.gz"
        if not p.exists():
            return None
        try:
            obj = json.loads(gzip.decompress(p.read_bytes()))
        except Exception as exc:
            self.error(f"{p}: invalid gzip/JSON: {exc}")
            return None
        if not isinstance(obj, dict) or not isinstance(obj.get("works"), list):
            self.error(f"{p}: expected object with works array")
            return None
        ids, paths = set(), set()
        self.catalog_works = []
        for i, work in enumerate(obj["works"]):
            if not isinstance(work, dict):
                self.error(f"{p}: works[{i}] must be an object")
                continue
            for key in ("id", "path", "title", "year"):
                if work.get(key) in (None, ""):
                    self.error(f"{p}: works[{i}] missing {key}")
            if work.get("id") in ids:
                self.error(f"{p}: duplicate work id {work.get('id')}")
            ids.add(work.get("id"))
            rel = str(work.get("path") or "").strip("/")
            if rel in paths:
                self.error(f"{p}: duplicate work path {rel}")
            paths.add(rel)
            self.catalog_works.append(work)
            if rel and not (self.root / rel).is_dir():
                self.error(f"{p}: work path does not exist: {rel}")
            for season in work.get("seasons") or []:
                if not isinstance(season, dict):
                    self.error(f"{p}: invalid season in {rel}")
                    continue
                seen = set()
                for ep in season.get("episodes") or []:
                    if not isinstance(ep, dict) or ep.get("ep") is None:
                        self.error(f"{p}: invalid episode entry in {rel}")
                        continue
                    if ep["ep"] in seen:
                        self.error(f"{p}: duplicate episode {ep['ep']} in {rel}")
                    seen.add(ep["ep"])
        self._catalog_paths = paths
        return obj

    def run(self, mode: str, changed_only: bool) -> int:
        cat = self.catalog() if mode != "media" else None
        series_records = []
        episode_season_checks: list[tuple[Path, str, int, int | None]] = []
        for p in self.root.rglob("*"):
            if not p.is_file() or ".git" in p.parts or "media" in p.relative_to(self.root).parts[:1]:
                continue
            rel = p.relative_to(self.root).as_posix()
            if p.suffix.lower() == ".nfo":
                try:
                    tree = ET.parse(p)
                    fields = {node.tag.lower(): (node.text or "").strip() for node in tree.getroot().iter()}
                except Exception as exc:
                    self.error(f"{rel}: invalid XML: {exc}")
                    continue
                if "title" not in fields:
                    self.warn(f"{rel}: missing <title>")
                elif not fields["title"]:
                    self.error(f"{rel}: empty required <title>")
                if p.name in ("movie.nfo", "tvshow.nfo") and not fields.get("year"):
                    self.error(f"{rel}: missing required <year>")
                if p.name in ("movie.nfo", "tvshow.nfo"):
                    if "plot" not in fields:
                        self.warn(f"{rel}: missing <plot>")
                    elif not fields["plot"]:
                        self.error(f"{rel}: empty required <plot>")
                if p.name in ("movie.nfo", "tvshow.nfo"):
                    nfo_dir = p.parent.relative_to(self.root).as_posix()
                    catalog_work = next((w for w in getattr(self, "catalog_works", [])
                                         if str(w.get("path") or "").strip("/") == nfo_dir), None)
                    if catalog_work and catalog_work.get("tmdb") and not fields.get("tmdbid"):
                        self.error(f"{rel}: catalog has TMDB id but NFO is missing <tmdbid>")
                    if p.name == "tvshow.nfo" and catalog_work:
                        for key in ("season_number", "season_label"):
                            nfo_value = fields.get(key, "")
                            catalog_value = catalog_work.get(key, "")
                            if nfo_value not in (None, "") and catalog_value not in (None, "") and str(nfo_value) != str(catalog_value):
                                self.error(f"{rel}: <{key}> {nfo_value!r} does not match catalog value {catalog_value!r}")
                if p.name == "tvshow.nfo":
                    get = lambda tag: next(((n.text or "").strip() for n in tree.getroot().iter()
                                             if n.tag.lower() == tag), "")
                    series_records.append({"path": rel, "dir": p.parent, "series_id": get("series_id"),
                                           "series_title": get("series_title"),
                                           "season_number": get("season_number"),
                                           "season_label": get("season_label"), "title": get("title")})
                    season_dir = p.parent.name
                    season_match = SEASON_DIR.fullmatch(season_dir)
                    if season_match:
                        sn = get("season_number")
                        if sn and (not sn.isdigit() or int(sn) != int(season_match.group(1))):
                            self.error(f"{rel}: season_number {sn!r} does not match directory {season_dir}")
                else:
                    season_match = SEASON_DIR.fullmatch(p.parent.name)
                    episode_match = EPISODE_SEASON.search(p.name)
                    if season_match and episode_match:
                        nfo_season = fields.get("season", "")
                        episode_season_checks.append((p, rel, int(episode_match.group(1)),
                                                      int(nfo_season) if nfo_season.isdigit() else None))
                if fields.get("tmdbid") and not fields["tmdbid"].isdigit():
                    self.error(f"{rel}: <tmdbid> must be numeric")
                if fields.get("year") and not fields["year"].isdigit():
                    self.error(f"{rel}: <year> must be numeric")
                for node in tree.getroot().iter():
                    if node.tag.lower() not in ("thumb", "poster", "fanart", "thumbnail"):
                        continue
                    ref = (node.text or "").strip()
                    if not ref or ref.startswith(("http://", "https://", "/")):
                        continue
                    candidates = (p.parent / ref, self.root / ref, self.root / "media" / ref)
                    if not any(candidate.exists() for candidate in candidates):
                        if self.media_ready():
                            self.warn(f"媒体引用文件未找到: {rel} -> {ref}")
                        else:
                            self.media_unavailable(rel)
                if changed_only and self._changed(rel):
                    for key in ("title", "plot"):
                        value = fields.get(key, "")
                        if value and (KANA.search(value) or (LATIN.fullmatch(value) and not CHINESE.search(value))):
                            self.warn(f"翻译疑似未完成 ({key}): {rel}")
            elif p.name.endswith(".sources.json"):
                try:
                    obj = json.loads(p.read_text(encoding="utf-8"))
                    if (not isinstance(obj, dict) or obj.get("schema") != 1
                            or not isinstance(obj.get("sources"), list)
                            or obj.get("default_index") != 0
                            or not isinstance(obj.get("season"), int)
                            or not isinstance(obj.get("episode"), int)):
                        raise ValueError("expected schema=1, season, episode, default_index=0, sources[]")
                    if obj["sources"] and obj["default_index"] >= len(obj["sources"]):
                        raise ValueError("default_index must point to an item in non-empty sources[]")
                    for source in obj["sources"]:
                        if not isinstance(source, dict):
                            raise ValueError("each source must be an object")
                        url = source.get("magnet") or source.get("torrent_url") or ""
                        if url and not str(url).startswith(("magnet:?", "https://", "http://")):
                            raise ValueError("source URL must be HTTP(S) or magnet")
                except Exception as exc:
                    self.error(f"{rel}: invalid sources JSON: {exc}")
            elif p.name.endswith(".anifin-stat"):
                try:
                    obj = json.loads(p.read_text(encoding="utf-8"))
                    if not isinstance(obj, dict) or not isinstance(obj.get("path"), str):
                        raise ValueError("expected object with string path")
                    target = self.root / obj["path"]
                    if not target.exists() and not (self.root / "media" / obj["path"]).exists():
                        if self.media_ready():
                            self.warn(f"媒体引用文件未找到: {rel} -> {obj['path']}")
                        else:
                            self.media_unavailable(rel)
                except Exception as exc:
                    self.error(f"{rel}: invalid stat JSON: {exc}")
            elif p.suffix.lower() in (".jpg", ".png", ".webp") and p.name.endswith(".sources.json"):
                pass
            elif p.suffix.lower() in (".strm", ".nfo", ".sources.json", ".danmaku.json") and "Season " in rel:
                if not EPISODE.search(p.name):
                    self.warn(f"分集文件名未匹配 <title> - SxxExx.*: {rel}")
                season_match = SEASON_DIR.fullmatch(p.parent.name)
                episode_match = EPISODE_SEASON.search(p.name)
                if season_match and episode_match:
                    episode_season_checks.append((p, rel, int(episode_match.group(1)), None))

        # A work may contain a single local Season 01 directory while its NFO and
        # episode filenames use the series-wide season number (for example S04).
        season_by_work = {rec["dir"]: int(rec["season_number"]) for rec in series_records
                          if rec["season_number"].isdigit() and int(rec["season_number"]) > 0}
        for p, rel, filename_season, nfo_season in episode_season_checks:
            directory_match = SEASON_DIR.fullmatch(p.parent.name)
            directory_season = int(directory_match.group(1)) if directory_match else None
            show_season = None
            for ancestor in p.parents:
                if ancestor in season_by_work:
                    show_season = season_by_work[ancestor]
                    break
            valid_seasons = {s for s in (directory_season, show_season) if s is not None}
            if valid_seasons and filename_season not in valid_seasons:
                expected = " or ".join(f"{s:02d}" for s in sorted(valid_seasons))
                self.error(f"{rel}: filename season S{filename_season:02d} matches neither directory nor tvshow season ({expected})")
            if nfo_season is not None and nfo_season != filename_season:
                self.error(f"{rel}: NFO season {nfo_season:02d} does not match filename season S{filename_season:02d}")
        self._check_series(series_records)

        # Existing media references can be out-of-tree and some media gitlinks are not initialized.
        if cat:
            for w in cat.get("works", []):
                rel = str(w.get("path") or "")
                if not rel:
                    continue
                name = Path(rel).name
                if not re.search(r" \(\d{4}\)(?: \{tmdb-\d+\})?$", name):
                    self.warn(f"作品目录命名不符合 <title> (<year>) {{tmdb-id}}: {rel}")
        for warning in self.warnings:
            print(f"::warning::{warning}")
        for error in self.errors:
            print(f"::error::{error}")
        print(f"CI metadata checks: {len(self.errors)} error(s), {len(self.warnings)} warning(s)")
        return 1 if self.errors else 0

    def _check_series(self, records: list[dict]) -> None:
        # Catch records that have no grouping fields at all. These legacy records
        # otherwise disappear before the sibling-series checks below can see them.
        for rec in records:
            title = rec.get("title", "")
            hint = TITLE_SEASON_HINT.search(title)
            if not hint:
                continue
            missing = [tag for tag, key in (("series_id", "series_id"),
                                             ("series_title", "series_title"),
                                             ("season_number", "season_number"))
                       if not rec.get(key)]
            if missing:
                self.warn(f"{rec['path']}: title contains season marker {hint.group(0)!r} but missing <{'>, <'.join(missing)}>")
            title_number = season_ordinal(title)
            number = rec.get("season_number", "")
            if title_number and number.isdigit() and int(number) != title_number:
                self.error(f"{rec['path']}: season_number {number} does not match title {title!r}")
        # Group explicitly named series first. The title fallback catches legacy records
        # whose series_id is absent, provided they declare a numbered season.
        groups: dict[str, list[dict]] = {}
        for rec in records:
            sid = rec["series_id"]
            title = rec["series_title"]
            season = rec["season_number"]
            if sid:
                key = "id:" + sid
            elif title and season.isdigit() and int(season) > 0:
                key = "title:" + title
            else:
                continue
            groups.setdefault(key, []).append(rec)
        for key, group in groups.items():
            title_siblings = [r for r in records if r["series_title"] and r["series_title"] == group[0]["series_title"]
                              and r["season_number"].isdigit() and int(r["season_number"]) > 0]
            siblings = title_siblings if len(title_siblings) > 1 else group
            if len(siblings) < 2:
                continue
            ids = {r["series_id"] for r in siblings if r["series_id"]}
            missing = [r["path"] for r in siblings if not r["series_id"]]
            work_ids = [r["path"] for r in siblings if r["series_id"] and WORK_ID.fullmatch(r["series_id"])]
            if missing:
                message = (f"series {group[0]['series_title'] or key}: missing series_id in "
                           f"{', '.join(missing)} (canonical shared ID needs mapping)")
                series_title = group[0]["series_title"] or ""
                if series_title not in SERIES_ID_MISSING_ALLOWLIST:
                    self.error(message)
            if work_ids:
                self.error(f"series {group[0]['series_title'] or key}: series_id looks like work id in {', '.join(work_ids)}")
            if len(ids) > 1:
                details = ", ".join(f"{r['path']}={r['series_id']}" for r in siblings if r["series_id"])
                self.error(f"series {group[0]['series_title'] or key}: inconsistent series_id ({details})")
            missing_seasons = [r["path"] for r in siblings if not r["season_number"].isdigit() or int(r["season_number"]) <= 0]
            if missing_seasons:
                self.error(f"series {group[0]['series_title'] or key}: missing/invalid season_number in {', '.join(missing_seasons)}")
            numbered = [(int(r["season_number"]), r) for r in siblings if r["season_number"].isdigit() and int(r["season_number"]) > 0]
            seen: dict[int, tuple[str, str]] = {}
            for number, rec in numbered:
                title_number = season_ordinal(rec.get("title", ""))
                if title_number and title_number != number:
                    self.error(f"{rec['path']}: season_number {number} does not match title {rec.get('title')!r}")
                label = rec["season_label"]
                label_number = season_ordinal(label)
                if label_number and label_number != number:
                    self.error(f"{rec['path']}: season_number {number} does not match season_label {label!r}")
                previous = seen.get(number)
                if previous and not (PART_OR_SPECIAL.search(rec.get("title", "")) or PART_OR_SPECIAL.search(previous[1])):
                    self.error(f"series {group[0]['series_title'] or key}: duplicate season_number {number}: {previous[0]}, {rec['path']}")
                seen[number] = (rec["path"], rec.get("title", ""))
        for title, reason in SERIES_ID_MISSING_ALLOWLIST.items():
            if any(rec["series_title"] == title and not rec["series_id"] for rec in records):
                self.warn(f"series {title}: series_id allowlisted as unresolved: {reason}")

    def _changed(self, rel: str) -> bool:
        if self._changed_files is not None:
            return rel in self._changed_files
        try:
            base = subprocess.run(["git", "rev-parse", "--verify", "HEAD^"], cwd=self.root,
                                  capture_output=True, text=True, check=False)
            if base.returncode == 0:
                result = subprocess.run(["git", "diff", "--name-only", "HEAD^", "HEAD", "--", rel], cwd=self.root,
                                        capture_output=True, text=True, check=False)
            else:
                result = subprocess.run(["git", "show", "--format=", "--name-only", "HEAD", "--", rel], cwd=self.root,
                                        capture_output=True, text=True, check=False)
            self._changed_files = set(result.stdout.splitlines())
        except OSError:
            self._changed_files = set()
        return rel in self._changed_files


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("root", "meta", "media"), nargs="?", default="root")
    parser.add_argument("--changed-only", action="store_true")
    args = parser.parse_args()
    root = Path.cwd()
    if args.mode == "root":
        candidates = [p for p in (root / "meta").glob("[0-9][0-9][0-9][0-9]") if p.is_dir()]
        failed = False
        for year in candidates:
            failed |= bool(Checks(year).run("meta", args.changed_only))
        return int(failed)
    return Checks(root).run(args.mode, args.changed_only)


if __name__ == "__main__":
    sys.exit(main())
