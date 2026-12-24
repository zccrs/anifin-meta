#!/usr/bin/env python3
"""Refresh the app's local metadata layer with the same collectors as CI.

The GitHub Actions workflow runs ``sync_bangumi.py`` / ``video_sources.py`` /
``sync_danmaku.py`` / ``sync_platforms.py`` / ``sync_cast.py`` against a Git
checkout.  The app cannot write to the read-only built-in layer, so local
refresh calls the *same* functions here and returns writes for the local update
layer (``ANIFIN_META_LOCAL_ROOT``).  Nothing outside ``write_root`` is modified.
"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from pathlib import Path

import meta_core as MC

STATE = "automation/local-extras-state.json"
_EP_RE = re.compile(r"Season (\d+)/.+?S(\d+)E(\d+)(?:[^/]*)?\.strm$", re.I)


def _load_state(root, writes=None):
    if writes and STATE in writes:
        try:
            data = json.loads(writes[STATE].decode("utf-8"))
            if isinstance(data, dict):
                return data
        except (ValueError, UnicodeDecodeError):
            pass
    data = MC.load_json(Path(root) / STATE)
    return data if isinstance(data, dict) else {"works": {}}


def _save_state(writes, state):
    writes[STATE] = (json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def _entry(state, section, wid):
    return ((state.get("works") or {}).get(str(wid)) or {}).get(section) or {}


def _set_entry(state, section, wid, value):
    state.setdefault("works", {}).setdefault(str(wid), {})[section] = value


def episode_rel_paths(read_root, write_root, work):
    """Map ``(season, episode)`` to the relative path stem (without extension)."""
    rel = str(work.get("path") or "").strip("/")
    out = {}
    if not rel:
        return out
    for base in (read_root, write_root):
        if not base:
            continue
        base = Path(base)
        folder = base / rel
        if not folder.is_dir():
            continue
        try:
            files = sorted(folder.glob("Season */*.strm"))
        except OSError:
            continue
        for p in files:
            child = p.relative_to(base).as_posix()
            m = _EP_RE.search(child)
            if not m or int(m.group(1)) != int(m.group(2)):
                continue
            stem = child[:-len(".strm")]
            out.setdefault((int(m.group(2)), int(m.group(3))), stem)
    return out


def _retry_ok(entry, now):
    try:
        return now >= int(entry.get("retry_after") or 0)
    except (TypeError, ValueError):
        return True


def _retry_delay(errors):
    return 6 * 3600 if errors else 7 * 86400


def refresh_sources(write_root, read_root, works, now, limit=4, state=None,
                    search_fn=None):
    """Fill missing `.sources.json` files into the local layer."""
    import video_sources as VS
    if state is None:
        state = {"works": {}}
    writes, prov = {}, []
    if limit <= 0:
        return writes, {"attempted": 0, "found": 0}
    search_fn = search_fn or VS.search
    site_health = VS.SiteHealth()
    attempted = 0
    for work in works or []:
        if attempted >= limit:
            break
        wid = str(work.get("id") or "")
        if not wid or not _retry_ok(_entry(state, "sources", wid), now):
            continue
        stems = episode_rel_paths(read_root, write_root, work)
        missing = {}
        for (sn, ep), stem in stems.items():
            side = stem + ".sources.json"
            if (Path(read_root) / side).exists() or (Path(write_root) / side).exists():
                continue
            missing[(sn, ep)] = side
        if not missing:
            continue
        attempted += 1
        read = Path(read_root) if (Path(read_root) / str(work.get("path") or "")).is_dir() else Path(write_root)
        try:
            found, errors = VS.collect_work(read, work, missing, search_fn,
                                            site_health=site_health)
        except Exception as exc:                       # noqa: BLE001
            found, errors = {}, [type(exc).__name__]
        for (sn, ep), sources in found.items():
            path = missing[(sn, ep)]
            obj = VS.source_document(work, sn, ep, sources)
            writes[path] = (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode()
            prov.append({
                "path": path, "work_id": wid, "season": int(sn), "episode": int(ep),
                "sources": len(sources),
                "sites": sorted({str(s.get("source") or "") for s in sources
                                 if isinstance(s, dict)} - {""}),
                "source": "public-rss", "license": MC.attribution("public-rss")["license"],
            })
        delay = _retry_delay(errors) if (errors or not found) else 0
        if delay:
            _set_entry(state, "sources", wid,
                       {"last_attempt": now, "retry_after": now + delay,
                        "missing": sorted([list(k) for k in (set(missing) - set(found))])})
    if prov:
        MC.merge_provenance(write_root, writes, "episode_sources", prov,
                            key_fields=("path",), source="public-rss",
                            license=MC.attribution("public-rss")["license"],
                            existing_root=read_root)
    return writes, {"attempted": attempted, "found": len(prov)}


def _default_chars(sid):
    import sync_cast as SC
    return SC._get(f"{SC.API}/v0/subjects/{sid}/characters")


def _default_img(url):
    import sync_cast as SC
    return SC._get(url, binary=True)


def refresh_cast(write_root, read_root, works, now, limit=4, state=None,
                 chars_fn=None, img_fn=None, state_roots=()):
    """Fill missing `cast.json` + avatars into the local layer."""
    import sync_cast as SC
    import sync_danmaku as DM
    if state is None:
        state = {"works": {}}
    writes, prov = {}, []
    if limit <= 0:
        return writes, {"attempted": 0, "found": 0}
    catalog = {"works": list(works or [])}
    roots = [Path(x) for x in [read_root, *[r for r in state_roots if r]]]
    try:
        ids = DM.subject_ids(Path(write_root), catalog, fallback_roots=roots)
    except (OSError, ValueError):
        return writes, {"attempted": 0, "found": 0, "error": "no-subject-state"}
    chars_fn = chars_fn or _default_chars
    img_fn = img_fn or _default_img
    attempted = 0
    for work in works or []:
        if attempted >= limit:
            break
        wid = str(work.get("id") or "")
        rel = str(work.get("path") or "")
        sid = ids.get(wid)
        if not wid or not sid or not rel:
            continue
        out_rel = rel + "/cast.json"
        if (Path(read_root) / out_rel).exists() or (Path(write_root) / out_rel).exists():
            continue
        if not _retry_ok(_entry(state, "cast", wid), now):
            continue
        attempted += 1
        try:
            obj, imgs = SC.build_cast(Path(write_root), sid, chars_fn, img_fn)
        except Exception as exc:                       # noqa: BLE001
            print(f"Local cast {wid}: {type(exc).__name__}")
            _set_entry(state, "cast", wid,
                       {"last_attempt": now, "retry_after": now + 6 * 3600})
            continue
        if not obj:
            _set_entry(state, "cast", wid,
                       {"last_attempt": now, "retry_after": now + 7 * 86400,
                        "cast_count": 0})
            continue
        writes.update(imgs)
        writes[out_rel] = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        prov.append({
            "path": out_rel, "work_id": wid, "subject_id": int(sid),
            "actors": len(obj["actors"]),
            "with_image": sum(1 for a in obj["actors"] if a.get("image")),
            "source": "bangumi", "license": MC.attribution("bangumi")["license"],
        })
        _set_entry(state, "cast", wid,
                   {"last_attempt": now, "retry_after": now + 7 * 86400,
                    "cast_count": len(obj["actors"])})
    if prov:
        MC.merge_provenance(write_root, writes, "bangumi_cast", prov,
                            key_fields=("path",), source="bangumi",
                            license=MC.attribution("bangumi")["license"],
                            existing_root=read_root)
    return writes, {"attempted": attempted, "found": len(prov)}


def refresh_danmaku(write_root, read_root, works, now, limit=2, state=None,
                    index_fn=None, season_fn=None, xml_fn=None, media_fn=None):
    """Fill missing Bilibili XML danmaku sidecars into the local layer."""
    import sync_danmaku as DM
    if state is None:
        state = {"works": {}}
    writes, prov = {}, []
    if limit <= 0:
        return writes, {"attempted": 0, "found": 0}
    pending = []
    for work in works or []:
        wid = str(work.get("id") or "")
        stems = episode_rel_paths(read_root, write_root, work)
        missing = {}
        for (sn, ep), stem in stems.items():
            side = stem + ".danmaku.json"
            if (Path(read_root) / side).exists() or (Path(write_root) / side).exists():
                continue
            missing[(sn, ep)] = side
        if missing and _retry_ok(_entry(state, "danmaku", wid), now):
            pending.append((work, missing))
    if not pending:
        return writes, {"attempted": 0, "found": 0}
    index_fn = index_fn or DM._bili_index
    season_fn = season_fn or DM._bili_season
    xml_fn = xml_fn or DM._bili_xml
    media_fn = media_fn or DM._bili_media_season
    try:
        rows = index_fn()
    except Exception as exc:                           # noqa: BLE001
        print(f"Local danmaku index failed: {type(exc).__name__}")
        return writes, {"attempted": 0, "found": 0, "error": "index"}
    attempted = 0
    prov_entries = []
    for work, missing in pending:
        if attempted >= limit:
            break
        wid = str(work.get("id") or "")
        seasons = [s for s in (work.get("seasons") or []) if isinstance(s, dict)]
        if not seasons:
            continue
        attempted += 1
        err = False
        try:
            smap = DM._match_bili_season(work, seasons, rows)
            if not smap:
                refs = DM._platform_bili_refs(Path(read_root), wid)
                smap = DM._match_platform_season(seasons, refs, season_fn, media_fn)
            if not smap:
                raise ValueError("no bilibili season match")
            wrote = 0
            for sn, sid in smap.items():
                season = season_fn(sid)
                eps = season.get("episodes") or []
                ep_map = {}
                for ep in eps:
                    cid = ep.get("cid")
                    number = DM._bili_ep_no(ep)
                    if not cid or number is None:
                        continue
                    ep_map[number] = cid if number not in ep_map else None
                for (psn, pn), path in list(missing.items()):
                    if psn != sn:
                        continue
                    cid = ep_map.get(pn)
                    if not cid:
                        continue
                    xml = xml_fn(cid)
                    if not xml:
                        continue
                    source = {"name": "哔哩哔哩",
                              "url": "https://www.bilibili.com/bangumi/play/ss%s" % sid,
                              "cid": int(cid), "license": "哔哩哔哩弹幕网用户使用协议"}
                    obj = DM.danmaku_document(wid, "", psn, pn, source, xml)
                    writes[path] = DM.encode(obj)
                    prov_entries.append({
                        "path": path, "work_id": wid, "season": psn, "episode": pn,
                        "cid": int(cid), "source": "bilibili",
                        "license": source["license"],
                    })
                    wrote += 1
            if wrote:
                _set_entry(state, "danmaku", wid,
                           {"last_attempt": now, "retry_after": now + 7 * 86400})
            else:
                err = True
                _set_entry(state, "danmaku", wid,
                           {"last_attempt": now, "retry_after": now + 6 * 3600})
        except Exception as exc:                       # noqa: BLE001
            print(f"Local danmaku {wid}: {type(exc).__name__}")
            err = True
            _set_entry(state, "danmaku", wid,
                       {"last_attempt": now, "retry_after": now + 6 * 3600})
    if prov_entries:
        MC.merge_provenance(write_root, writes, "danmaku_bilibili", prov_entries,
                            key_fields=("path",), source="bilibili",
                            license=MC.attribution("bilibili_danmaku")["license"],
                            existing_root=read_root)
    return writes, {"attempted": attempted, "found": len(prov_entries)}


def refresh_platforms(write_root, read_root, works, now, fetch_fn=None, ttl=7 * 86400):
    """Refresh the global `platforms.json` into the local layer when stale."""
    import sync_platforms as SP
    existing = None
    for base in (read_root, write_root):
        if not base:
            continue
        candidate = Path(base) / "platforms.json"
        if candidate.is_file():
            try:
                mtime = candidate.stat().st_mtime
            except OSError:
                mtime = 0
            if mtime and now - mtime < ttl:
                return {}, {"skipped": "fresh"}
            if existing is None:
                existing = MC.load_json(candidate, {})
    if fetch_fn is None:
        def fetch_fn():
            with urllib.request.urlopen(SP.DEFAULT_URL, timeout=60) as response:
                raw = response.read(SP.MAX_BYTES + 1)
            if len(raw) > SP.MAX_BYTES:
                raise ValueError("feed too large")
            return raw
    try:
        raw = fetch_fn()
        data = json.loads(raw if isinstance(raw, (bytes, str)) else json.dumps(raw))
        rejected = set()
        catalog = {"works": list(works or [])}
        result = SP.build(catalog, data, rejected)
        if not result:
            return {}, {"skipped": "no-match"}
        if isinstance(existing, dict) and existing:
            SP.retain_unmatched(result, existing, catalog, rejected)
        content = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()
        # Avoid rewriting identical content.
        for base in (read_root, write_root):
            if not base:
                continue
            p = Path(base) / "platforms.json"
            try:
                if p.is_file() and p.read_bytes() == content:
                    return {}, {"unchanged": True}
            except OSError:
                pass
        return {"platforms.json": content}, {"works": len(result)}
    except Exception as exc:                           # noqa: BLE001
        print(f"Local platforms refresh failed: {type(exc).__name__}")
        return {}, {"error": type(exc).__name__}


def refresh_local(write_root, read_root, works, all_works=None, builtin_root=None,
                  now=None, limits=None, multi_season=False,
                  search_fn=None, chars_fn=None, img_fn=None,
                  index_fn=None, season_fn=None, xml_fn=None, media_fn=None,
                  fetch_platforms=None):
    """Run local extras collectors and return ``(writes, stats)``.

    ``write_root`` is the local update layer; ``read_root`` is the merged view
    used for reading existing metadata.  ``works`` should be the airing subset;
    ``all_works`` is used for the global platforms index.
    """
    now = int(now if now is not None else time.time())
    limits = {"sources": 4, "cast": 4, "danmaku": 2, **(limits or {})}
    write_root = str(write_root)
    read_root = str(read_root or write_root)
    state = _load_state(write_root)
    writes = {}
    stats = {}
    section_writers = (
        ("sources", lambda: refresh_sources(write_root, read_root, works, now,
                                            limits.get("sources", 4), state, search_fn)),
        ("cast", lambda: refresh_cast(write_root, read_root, works, now,
                                      limits.get("cast", 4), state, chars_fn, img_fn,
                                      [r for r in (builtin_root, read_root) if r])),
        ("danmaku", lambda: refresh_danmaku(write_root, read_root, works, now,
                                            limits.get("danmaku", 2), state,
                                            index_fn, season_fn, xml_fn, media_fn)),
    )
    for name, fn in section_writers:
        w, st = fn()
        writes.update(w)
        stats[name] = st
    platforms_works = all_works if all_works is not None else works
    w, st = refresh_platforms(write_root, read_root, platforms_works, now,
                              fetch_fn=fetch_platforms)
    writes.update(w)
    stats["platforms"] = st
    if writes:
        # Persist state only when a collector actually attempted something.
        if any(stats.get(k, {}).get("attempted") for k in ("sources", "cast", "danmaku")):
            _save_state(writes, state)
    stats["files"] = len([p for p in writes
                          if not str(p).startswith(("automation/", "provenance/"))])
    return writes, stats
