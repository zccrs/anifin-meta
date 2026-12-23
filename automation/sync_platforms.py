#!/usr/bin/env python3
"""Build attributed official-platform links from bangumi-data (CC BY 4.0)."""
import argparse
import gzip
import json
import os
from pathlib import Path
import re
import unicodedata
import urllib.parse
import urllib.request

import meta_core as MC

DEFAULT_URL = "https://unpkg.com/bangumi-data@0.3/dist/data.json"
MAX_BYTES = 32 * 1024 * 1024


def norm(s):
    return re.sub(r"[\s\W_]+", "", unicodedata.normalize("NFKC", s or "").casefold())


def platforms_for(item, meta):
    out, seen = [], set()
    for site in item.get("sites") or []:
        sid = str(site.get("site") or "")
        info = meta.get(sid) or {}
        template, ident = info.get("urlTemplate") or "", str(site.get("id") or "")
        if info.get("type") != "onair" or not ident or "{{id}}" not in template:
            continue
        url = template.replace("{{id}}", urllib.parse.quote(ident, safe=""))
        try:
            parsed = urllib.parse.urlsplit(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
                continue
        except ValueError:
            continue
        if url in seen:
            continue
        seen.add(url)
        out.append({"site": sid, "name": info.get("title") or sid, "url": url,
                    "regions": info.get("regions") or [], "type": "onair"})
    return out


def build(catalog, data, rejected=None):
    items, meta = data.get("items"), data.get("siteMeta")
    if not isinstance(items, list) or not items or not isinstance(meta, dict) or not meta:
        raise ValueError("invalid bangumi-data feed")
    by_tmdb, by_title, item_tmdb = {}, {}, {}
    for i, item in enumerate(items):
        for site in item.get("sites") or []:
            if site.get("site") == "tmdb":
                match = re.fullmatch(r"(tv|movie)/(\d+)", str(site.get("id") or ""))
                if match:
                    by_tmdb.setdefault(match.groups(), set()).add(i)
                    item_tmdb.setdefault(i, set()).add(match.groups())
        names = [item.get("title") or ""]
        for values in (item.get("titleTranslate") or {}).values():
            if isinstance(values, list):
                names.extend(values)
        for name in names:
            if isinstance(name, str) and norm(name):
                by_title.setdefault(norm(name), set()).add(i)
    result = {}
    for work in catalog["works"]:
        kind = "movie" if work.get("library") == "电影" else "tv"
        tmdb = str(work.get("tmdb") or "")
        matches = by_tmdb.get((kind, tmdb), set()) if tmdb else set()
        if not matches:
            matches = by_title.get(norm(work.get("title")), set())
            if len(matches) != 1:
                continue
            # A matching title cannot override a conflicting provider ID
            # or a movie/TV type mismatch.
            compatible = {i for i in matches if not item_tmdb.get(i) or
                          any(t == kind and (not tmdb or ident == tmdb)
                              for t, ident in item_tmdb[i])}
            if not compatible and rejected is not None:
                rejected.add(str(work["id"]))
            matches = compatible
        if len(matches) != 1:
            continue
        item = items[next(iter(matches))]
        platforms = platforms_for(item, meta)
        if platforms:
            info = MC.attribution("bangumi-data")
            result[str(work["id"])] = {"source": "bangumi-data", "license": "CC BY 4.0",
                                      "source_url": info["url"],
                                      "title": item.get("title") or "", "platforms": platforms}
    return result


def retain_unmatched(result, previous, catalog, rejected=()):
    """Preserve attributed links when a work cannot be matched unambiguously."""
    valid_ids = {str(w["id"]) for w in catalog["works"]}
    for wid, record in previous.items():
        if (wid in valid_ids and wid not in result and isinstance(record, dict)
                and record.get("source") == "bangumi-data" and record.get("license") == "CC BY 4.0"
                and record.get("platforms")):
            result[wid] = dict(record, needs_review=True) if wid in rejected else record
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--meta-root", type=Path, default=Path("builtin_meta"))
    parser.add_argument("--bangumi-data", type=Path)
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--paths-file", type=Path)
    args = parser.parse_args()
    if args.bangumi_data:
        raw = args.bangumi_data.read_bytes()
    else:
        if urllib.parse.urlsplit(args.url).scheme != "https":
            raise ValueError("HTTPS feed required")
        with urllib.request.urlopen(args.url, timeout=60) as response:
            raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("feed too large")
    catalog = MC.load_catalog(args.meta_root)
    rejected = set()
    result = build(catalog, json.loads(raw), rejected)
    print(f"Official platform matches: {len(result)} / {len(catalog['works'])}")
    if not result:
        raise ValueError("no matches, refusing to overwrite")
    dest = args.meta_root / "platforms.json"
    if dest.exists():
        previous = json.loads(dest.read_text(encoding="utf-8"))
        if not isinstance(previous, dict):
            raise ValueError("invalid existing platform data")
        retain_unmatched(result, previous, catalog, rejected)
    content = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()
    if args.apply:
        changed = not dest.exists() or dest.read_bytes() != content
        if changed:
            tmp = dest.with_suffix(".tmp")
            tmp.write_bytes(content)
            os.replace(tmp, dest)
        if args.paths_file:
            args.paths_file.write_bytes(b"platforms.json\0" if changed else b"")
        print("Updated" if changed else "Unchanged")


if __name__ == "__main__":
    main()
