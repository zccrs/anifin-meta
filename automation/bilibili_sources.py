#!/usr/bin/env python3
"""Collect Bilibili per-episode sources for metadata sidecars.

Anonymous Bilibili search works with visitor ``buvid3``/``buvid4`` cookies
obtained from the public fingerprint endpoint; optional login cookies can be
provided with ``ANIFIN_BILI_COOKIES`` / ``BILIBILI_COOKIES`` or ``--bilibili-cookies``
when risk control kicks in.  Official PGC seasons provide full episode lists;
UP videos supply per-episode and 4K remaster candidates.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/122.0 Safari/537.36")
HDR = {"User-Agent": UA, "Referer": "https://www.bilibili.com/"}
SEARCH = "https://api.bilibili.com/x/web-interface/wbi/search/type"
SEASON = "https://api.bilibili.com/pgc/view/web/season"
NAV = "https://api.bilibili.com/x/web-interface/nav"
SPI = "https://api.bilibili.com/x/frontend/finger/spi"
MIXIN = [46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
         33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40, 61,
         26, 17, 0, 1, 60, 51, 30, 4, 22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36,
         20, 34, 44, 52]
_WBI = {"at": 0, "key": ""}
_BUVID = {"at": 0, "cookies": ""}
_LOCK = threading.Lock()


def configured_cookies(explicit=None):
    if explicit is not None:
        return str(explicit or "")
    return (os.environ.get("ANIFIN_BILI_COOKIES")
            or os.environ.get("BILIBILI_COOKIES") or "")


def _get_json(url, cookies=None, timeout=20):
    h = dict(HDR)
    if cookies:
        h["Cookie"] = cookies
    if url.startswith(SEARCH):
        # 搜索接口对 Referer 敏感：www 页会触发 v_voucher 风控，搜索页可用。
        h["Referer"] = "https://search.bilibili.com/"
    rq = urllib.request.Request(url, headers=h)
    try:
        raw = urllib.request.urlopen(rq, timeout=timeout).read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"B站接口 HTTP {exc.code}") from None
    except Exception as exc:                          # noqa: BLE001
        raise RuntimeError(f"B站接口请求失败：{str(exc)[:100]}") from None
    try:
        return json.loads(raw)
    except Exception:
        raise RuntimeError("B站接口返回不是 JSON（可能触发风控）") from None


def _clean_title(t):
    return html.unescape(re.sub(r"<[^>]+>", "", str(t or ""))).strip()


def _norm_title(t):
    return re.sub(r"\W+", "", _clean_title(t).lower())


def _signed(params, key):
    ps = dict(params)
    ps["wts"] = str(int(time.time()))
    q = "&".join(f"{urllib.parse.quote(str(k))}={urllib.parse.quote(str(v))}"
                 for k, v in sorted(ps.items()))
    return q + "&w_rid=" + hashlib.md5((q + key).encode()).hexdigest()


def anonymous_cookies(force=False):
    """Anonymous visitor buvid cookies required by the search endpoint."""
    with _LOCK:
        if not force and _BUVID["cookies"] and time.time() - _BUVID["at"] < 1800:
            return _BUVID["cookies"]
    try:
        d = _get_json(SPI, "")
        data = d.get("data") or {}
        pairs = []
        if data.get("b_3"):
            pairs.append("buvid3=" + str(data["b_3"]))
        if data.get("b_4"):
            pairs.append("buvid4=" + str(data["b_4"]))
        ck = "; ".join(pairs)
        if ck:
            with _LOCK:
                _BUVID.update(at=time.time(), cookies=ck)
        return ck
    except Exception:
        return ""


def _wbi_key(cookies):
    with _LOCK:
        if _WBI["key"] and time.time() - _WBI["at"] < 1800:
            return _WBI["key"]
    d = _get_json(NAV, cookies)
    img = (((d.get("data") or {}).get("wbi_img") or {}).get("img_url") or "")
    sub = (((d.get("data") or {}).get("wbi_img") or {}).get("sub_url") or "")
    a = img.rsplit("/", 1)[-1].split(".")[0]
    b = sub.rsplit("/", 1)[-1].split(".")[0]
    s = a + b
    key = "".join(s[i] for i in MIXIN if i < len(s))[:32]
    if not key:
        raise RuntimeError("无法获取 B站 wbi 签名密钥")
    with _LOCK:
        _WBI.update(at=time.time(), key=key)
    return key


def _search_result(cookies, search_type, keyword, page=1):
    base_ck = str(cookies or "")
    ck = base_ck or anonymous_cookies()
    last = None
    for attempt in range(3):
        try:
            d = _get_json(SEARCH + "?" + _signed(
                {"search_type": search_type, "keyword": keyword, "page": int(page)},
                _wbi_key(ck)), ck)
        except Exception as exc:                      # noqa: BLE001
            last = exc
            if attempt < 2:
                time.sleep(0.35 * (attempt + 1))
                if not base_ck:
                    ck = anonymous_cookies(force=True)
                continue
            raise
        code = d.get("code")
        if code not in (0, None):
            if code in (-412, -352, -509) and attempt < 2:
                time.sleep(0.45 * (attempt + 1))
                if not base_ck:
                    ck = anonymous_cookies(force=True)
                continue
            raise RuntimeError(d.get("message") or "B站搜索失败")
        data = d.get("data") or {}
        if "result" in data:
            return data.get("result") or []
        if attempt < 2 and (data.get("v_voucher") or not data):
            time.sleep(0.35 * (attempt + 1))
            if not base_ck:
                ck = anonymous_cookies(force=True)
            continue
        if data.get("v_voucher"):
            raise RuntimeError("B站搜索触发风控(v_voucher)，可配置 cookies 后重试")
        return []
    if last is not None:
        raise last
    return []


def search_bangumi(cookies, keyword):
    out = []
    for x in _search_result(cookies, "media_bangumi", keyword):
        try:
            sid = int(x.get("season_id") or 0)
        except (TypeError, ValueError):
            sid = 0
        if sid <= 0:
            continue
        out.append({"season_id": sid, "title": _clean_title(x.get("title")),
                    "index_show": _clean_title(x.get("index_show")),
                    "season_type_name": x.get("season_type_name") or ""})
    return out


def _duration_seconds(value):
    s = str(value or "").strip()
    if not s:
        return 0
    try:
        if ":" in s:
            total = 0
            for part in s.split(":"):
                total = total * 60 + int(part or 0)
            return total
        return int(float(s))
    except (TypeError, ValueError):
        return 0


def search_videos(cookies, keyword, page=1):
    out = []
    for x in _search_result(cookies, "video", keyword, page=page):
        if not x.get("bvid"):
            continue
        out.append({"bvid": str(x.get("bvid")), "title": _clean_title(x.get("title")),
                    "duration": _duration_seconds(x.get("duration")),
                    "author": x.get("author") or "", "play": int(x.get("play") or 0),
                    "desc": _clean_title(x.get("description"))[:200]})
    return out


def season_episodes(cookies, season_id):
    d = _get_json(f"{SEASON}?season_id={int(season_id)}", cookies)
    if d.get("code") != 0:
        raise RuntimeError(d.get("message") or "B站番剧信息失败")
    res = d.get("result") or {}
    out = []
    for e in res.get("episodes") or []:
        title = _clean_title(e.get("title"))
        if not re.fullmatch(r"\d+(?:\.\d+)?", title):
            continue
        ep = int(float(title))
        ep_id = e.get("ep_id") or e.get("id")
        cid = e.get("cid")
        if not ep_id or not cid:
            continue
        out.append({"ep": ep, "ep_id": int(ep_id), "cid": int(cid),
                    "bvid": e.get("bvid") or "", "title": title,
                    "long_title": _clean_title(e.get("long_title")),
                    "duration_ms": int(e.get("duration") or 0),
                    "pub_time": int(e.get("pub_time") or 0)})
    out.sort(key=lambda x: x["ep"])
    return out


def _season_key(title):
    t = _clean_title(title)
    m = re.search(r"第\s*([0-9一二三四五六七八九十]+)\s*[季期]", t)
    sn = None
    if m:
        v = m.group(1)
        if v.isdigit():
            sn = int(v)
        else:
            digits = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
                      "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
            if v == "十":
                sn = 10
            elif "十" in v:
                a, _, b = v.partition("十")
                sn = (digits.get(a, 1) if a else 1) * 10 + (digits.get(b, 0) if b else 0)
            else:
                sn = digits.get(v)
    if sn is None:
        m = re.search(r"\b(?:Season|Part)\s*(\d+)", t, re.I)
        if m:
            sn = int(m.group(1))
        else:
            m = re.search(r"\bS(\d{1,2})\b", t, re.I)
            if m:
                sn = int(m.group(1))
    base = re.sub(r"[～〜~][^～〜~]*[～〜~]", " ", t)
    base = re.sub(r"第\s*[0-9一二三四五六七八九十]+\s*[季期部]", " ", base)
    base = re.sub(r"\b(?:Season|Part|S)\s*\d+\b", " ", base, flags=re.I)
    base = re.sub(r"第\s*\d+\s*部分?", " ", base)
    return _norm_title(base), sn


def _dub_variant(title):
    low = str(title or "").lower()
    return any(x in low for x in ("中配版", "国配", "國語", "普通话", "普通話",
                                  "粤语", "粵語", "台配", "中配"))


def _title_base_matches(title, titles):
    nb = _season_key(title)[0]
    for t in titles:
        tb = _season_key(t)[0] or _norm_title(t)
        if not tb or not nb:
            continue
        if tb == nb:
            return True
        if len(tb) >= 4 and (tb in nb or nb in tb):
            return True
    return False


def _season_ok_for_work(title, work_title, work_seasons):
    vsn = _season_key(title)[1]
    declared = _season_key(work_title)[1]
    if declared is not None:
        if vsn == declared:
            return True
        if vsn is None:
            return declared == 1
        return False
    if vsn is not None:
        return vsn in work_seasons or (vsn == 1 and 1 in work_seasons)
    return len(work_seasons) <= 1 or 1 in work_seasons


def _target_season(title, work_title, work_seasons):
    vsn = _season_key(title)[1]
    declared = _season_key(work_title)[1]
    if vsn is not None and vsn in work_seasons:
        return vsn
    if declared is not None and declared in work_seasons:
        return declared
    if len(work_seasons) == 1:
        return work_seasons[0]
    if 1 in work_seasons:
        return 1
    return None


def _parse_video_episode(title):
    t = _clean_title(title)
    m = re.search(r"\bS\d{1,2}E(\d{1,4})\b", t, re.I)
    if m:
        return int(m.group(1))
    m = re.search(r"第\s*(\d{1,4})\s*[话話集回]", t)
    if m:
        return int(m.group(1))
    m = re.search(r"\b(?:EP?|E)\s*(\d{1,4})\b", t, re.I)
    if m:
        return int(m.group(1))
    m = re.search(r"[\[【](\d{1,3})[\]】]", t)
    if m:
        return int(m.group(1))
    m = re.search(r"(?:^|[\s\-–—_])(\d{1,3})\s*$", t)
    return int(m.group(1)) if m else None


_UGC_REJECT = re.compile(
    r"(?:全集|合集|總集篇|总集篇|全\s*\d+\s*[话話集回]|全[两兩三四五六七八九十\d]+[季集]|"
    r"一口气|一口氣|解说|解說|混剪|切片|reaction|预告|預告|"
    r"(?<![a-z])pv(?![a-z])|(?<![a-z])op(?![a-z])|(?<![a-z])ed(?![a-z])|"
    r"ost|主题曲|主題曲|片头|片頭|片尾|ncop|nced|(?<![a-z])menu(?![a-z])|"
    r"特典|剧场版|劇場版|电影版|电影|電影|(?<![a-z])mad(?![a-z])|"
    r"(?<![a-z])amv(?![a-z])|片段|速看|(?<![a-z])cut(?![a-z])|"
    r"第?\d{1,3}\s*[-~–]\s*\d{1,3}\s*[话話集回])", re.I)


def _default_quality(title):
    low = str(title or "").lower()
    sc, q = 0, {}
    if "4k" in low or "2160p" in low:
        sc += 1000
        q["resolution"] = "2160p"
    elif "1080p" in low or "1080" in low:
        sc += 500
        q["resolution"] = "1080p"
    elif "720p" in low:
        sc += 150
        q["resolution"] = "720p"
    if ("4k" in low or "2160p" in low) and any(
            x in title for x in ("修复", "修復", "重制", "重製", "remaster")):
        sc += 300
    if any(x in title for x in ("中字", "字幕", "简中", "繁中", "双语", "雙語")):
        sc += 70
        q["subtitles"] = "中文"
    return sc, q, []


def _base_query(title):
    return re.sub(
        r"\s*(?:第\s*[0-9一二三四五六七八九十百]+\s*[季部期]|Season\s*\d+|S\d+|Part\s*\d+).*$",
        "", str(title or ""), flags=re.I).strip()


def _iso_from_ts(value):
    try:
        ts = int(value or 0)
    except (TypeError, ValueError):
        return ""
    return time.strftime("%Y-%m-%d", time.gmtime(ts)) if ts > 0 else ""


def collect_for_work(work, aliases=None, wanted=None, cookies=None, quality_fn=None,
                     log=None):
    """Return ``({(season, ep): [candidates]}, errors)`` for one work."""
    work_title = str(work.get("title") or work.get("name") or "")
    work_seasons = []
    allowed = set()
    for s in (work.get("seasons") or []):
        if not isinstance(s, dict):
            continue
        try:
            sn = int(s.get("season") or 1)
        except (TypeError, ValueError):
            continue
        if sn not in work_seasons:
            work_seasons.append(sn)
        for e in s.get("episodes") or []:
            try:
                allowed.add((sn, int(e.get("ep") or 0)))
            except (TypeError, ValueError):
                continue
    if wanted is not None:
        allowed = {(int(sn), int(ep)) for sn, ep in wanted}
    if not work_seasons:
        work_seasons = sorted({s for s, _ in allowed}) or [1]
    if not allowed:
        return {}, []
    qfn = quality_fn or _default_quality
    cookies = configured_cookies(cookies)
    titles = []
    for a in (aliases or [work_title]):
        a = str(a or "").strip()
        if a and a not in titles:
            titles.append(a)
    if work_title and work_title not in titles:
        titles.insert(0, work_title)
    if not titles:
        return {}, []
    queries = []
    base = _base_query(work_title)
    stripped = re.sub(r"[～〜~][^～〜~]*[～〜~]", " ", work_title)
    stripped = re.sub(r"\s+", " ", stripped).strip()
    for q in (work_title, base, stripped) + tuple(titles):
        q = str(q or "").strip()
        if q and q not in queries:
            queries.append(q)
    queries = queries[:3]
    found, errors = {}, []
    official_by_key, official_durations = {}, {}
    official_target = None
    observed = set()

    matched = []
    for q in queries:
        try:
            rows = search_bangumi(cookies, q)
            if log:
                log(f"B站番剧搜索 {q}: {len(rows)} 条")
        except Exception as exc:                      # noqa: BLE001
            errors.append(f"bilibili: {str(exc)[:100]}")
            continue
        for x in rows:
            xt = str(x.get("title") or "")
            sid = int(x.get("season_id") or 0)
            if not sid or sid in observed:
                continue
            if not _season_ok_for_work(xt, work_title, work_seasons):
                continue
            if not _title_base_matches(xt, titles):
                continue
            observed.add(sid)
            target = _target_season(xt, work_title, work_seasons)
            if target is not None:
                matched.append((1 if _dub_variant(xt) else 0, sid, x, target))
        if matched:
            break
    matched.sort(key=lambda row: (row[0], row[1]))
    if matched:
        _, sid, season, target = matched[0]
        official_target = target
        season_title = str(season.get("title") or work_title)
        try:
            eps = season_episodes(cookies, sid)
        except Exception as exc:                      # noqa: BLE001
            errors.append(f"bilibili: {str(exc)[:100]}")
            eps = []
        for e in eps:
            ep = int(e.get("ep") or 0)
            key = (target, ep)
            if key not in allowed:
                continue
            dur = int(e.get("duration_ms") or 0)
            if dur:
                official_durations[ep] = dur
            long_title = str(e.get("long_title") or "").strip()
            title = f"{season_title} 第{ep}话" + (f" {long_title}" if long_title else "")
            q = {"platform": "bilibili", "official": True, "subtitles": "中文"}
            if dur:
                q["duration_ms"] = dur
            official_by_key[key] = {
                "source": "bilibili",
                "season": int(target),
                "release_title": title,
                "magnet": "",
                "infohash": "",
                "torrent_url": "",
                "size": 0,
                "pub": _iso_from_ts(e.get("pub_time")),
                "page_url": f"https://www.bilibili.com/bangumi/play/ep{int(e.get('ep_id') or 0)}",
                "score": 500,
                "quality": q,
                "episode": int(ep),
                "direct": True,
                "remaster": False,
                "bili_ep": {
                    "ep": int(ep),
                    "ep_id": int(e.get("ep_id") or 0),
                    "cid": int(e.get("cid") or 0),
                    "bvid": str(e.get("bvid") or ""),
                    "season_id": int(sid),
                    "title": str(e.get("title") or str(ep)),
                    "long_title": long_title,
                    "duration_ms": dur,
                },
            }

    vids = {}
    for q in queries:
        for page in (1, 2):
            try:
                rows = search_videos(cookies, q, page=page)
                if log:
                    log(f"B站视频搜索 {q} p{page}: {len(rows)} 条")
            except Exception as exc:                  # noqa: BLE001
                errors.append(f"bilibili: {str(exc)[:100]}")
                break
            for v in rows:
                bvid = str(v.get("bvid") or "")
                if bvid and bvid not in vids:
                    vids[bvid] = v
            if not rows:
                break
    remasters, ups = {}, {}
    for bvid, v in vids.items():
        vt = _clean_title(v.get("title"))
        if not vt or _UGC_REJECT.search(vt):
            continue
        if not _season_ok_for_work(vt, work_title, work_seasons):
            continue
        if not _title_base_matches(vt, titles):
            continue
        target = _target_season(vt, work_title, work_seasons)
        if target is None:
            continue
        ep = _parse_video_episode(vt)
        if not ep:
            continue
        key = (target, ep)
        if key not in allowed:
            continue
        try:
            duration = int(v.get("duration") or 0)
        except (TypeError, ValueError):
            duration = 0
        off_ms = official_durations.get(ep) if target == official_target else 0
        if off_ms:
            if not duration or abs(duration * 1000 - off_ms) > max(90000, off_ms * 0.02):
                continue
        else:
            short = any(x in work_title for x in ("迷你", "迷你动画", "短", "ショート"))
            if duration < (30 if short else 60) or duration > 10800:
                continue
        title = vt
        low = title.lower()
        is4k = ("4k" in low or "2160p" in low or "uhd" in low)
        remaster = bool(is4k and off_ms)
        res = qfn(title)
        if isinstance(res, tuple) and len(res) >= 2:
            sc, q = res[0], res[1]
        else:
            sc, q = res, {}
        q = dict(q or {})
        q["platform"] = "bilibili"
        q["up"] = str(v.get("author") or "")
        q["play"] = int(v.get("play") or 0)
        if duration:
            q["duration_ms"] = duration * 1000
        if remaster:
            sc = 20000
            q["resolution"] = "2160p"
            q["remaster"] = True
        cand = {
            "source": "bilibili",
            "season": int(target),
            "release_title": title,
            "magnet": "",
            "infohash": "",
            "torrent_url": "",
            "size": 0,
            "pub": "",
            "page_url": f"https://www.bilibili.com/video/{bvid}",
            "score": int(sc or 0),
            "quality": q,
            "episode": int(ep),
            "direct": True,
            "remaster": bool(remaster),
            "bili_ep": {
                "ep": int(ep),
                "ep_id": 0,
                "cid": 0,
                "bvid": bvid,
                "title": title,
                "long_title": "",
                "duration_ms": duration * 1000,
                "author": str(v.get("author") or ""),
                "play": int(v.get("play") or 0),
            },
        }
        bucket = remasters if remaster else ups
        prev = bucket.get(key)
        if prev is None or (cand["score"], cand["bili_ep"]["play"]) > (
                prev["score"], prev["bili_ep"]["play"]):
            bucket[key] = cand

    for key in set(official_by_key) | set(remasters) | set(ups):
        picked = []
        if key in remasters:
            picked.append(remasters[key])
        if key in official_by_key:
            picked.append(official_by_key[key])
        if key not in remasters and key in ups:
            picked.append(ups[key])
        if picked:
            seen, unique = set(), []
            for cand in picked:
                bili = cand.get("bili_ep") or {}
                ident = (cand.get("release_title"), cand.get("page_url"),
                         bili.get("bvid"), bili.get("ep_id"))
                if ident in seen:
                    continue
                seen.add(ident)
                unique.append(cand)
            found[key] = unique
    return found, sorted(set(errors))
