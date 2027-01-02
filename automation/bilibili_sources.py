#!/usr/bin/env python3
"""Collect Bilibili per-episode sources for metadata sidecars.

Anonymous Bilibili search works with visitor ``buvid3``/``buvid4`` cookies
obtained from the public fingerprint endpoint; optional login cookies can be
provided with ``ANIFIN_BILI_COOKIES`` / ``BILIBILI_COOKIES`` or ``--bilibili-cookies``
when risk control kicks in.  Official PGC seasons provide full episode lists;
UP videos supply per-episode and 4K remaster candidates.
"""
from __future__ import annotations

import datetime as _dt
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
# Risk-control cooldown after v_voucher / -412 / -352 / -509.
BILI_BLOCKED_COOLDOWN = 1800
_WBI = {"at": 0, "key": ""}
_BUVID = {"at": 0, "cookies": ""}
_LOCK = threading.Lock()
_GATE_LOCAL = threading.local()


def set_gate(gate):
    """Install an optional request gate for the current thread (or None)."""
    _GATE_LOCAL.gate = gate


def get_gate():
    return getattr(_GATE_LOCAL, "gate", None)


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
    gate = get_gate()
    try:
        if gate is not None:
            raw = gate.fetch("bilibili", url, headers=h, timeout=timeout)
        else:
            rq = urllib.request.Request(url, headers=h)
            raw = urllib.request.urlopen(rq, timeout=timeout).read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"B站接口 HTTP {exc.code}") from None
    except Exception as exc:                          # noqa: BLE001
        text = str(exc)
        if text.startswith("bilibili: skipped_"):
            # Preserve skip markers (cooldown/dead) so callers can classify
            # the work as a skip instead of a source error.
            raise RuntimeError(text.split(": ", 1)[1]) from None
        raise RuntimeError(f"B站接口请求失败：{text[:100]}") from None
    try:
        return json.loads(raw)
    except Exception:
        if gate is not None:
            gate.record_error("bilibili")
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
    gate = get_gate()
    if gate is not None:
        # Gate mode: no internal 0.35-0.45s retries.  Risk-control responses
        # immediately set a cross-run cooldown and surface as an error.
        d = _get_json(SEARCH + "?" + _signed(
            {"search_type": search_type, "keyword": keyword, "page": int(page)},
            _wbi_key(ck)), ck)
        code = d.get("code")
        if code not in (0, None):
            if code in (-412, -352, -509):
                gate.note_blocked("bilibili", BILI_BLOCKED_COOLDOWN)
                raise RuntimeError(f"B站搜索风控({code})")
            raise RuntimeError(d.get("message") or "B站搜索失败")
        data = d.get("data") or {}
        if data.get("v_voucher"):
            gate.note_blocked("bilibili", BILI_BLOCKED_COOLDOWN)
            raise RuntimeError("B站搜索触发风控(v_voucher)，可配置 cookies 后重试")
        return data.get("result") or []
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
        if e.get("section_type") not in (None, 0):
            continue
        if "预告" in str(e.get("badge") or ""):
            continue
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
        m = re.search(r"(?<!\d)(\d{1,2})\s*期", t)
        if m:
            sn = int(m.group(1))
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
    base = re.sub(r"(?<!\d)\d{1,2}\s*期", " ", base)
    base = re.sub(r"\b(?:Season|Part|S)\s*\d+\b", " ", base, flags=re.I)
    base = re.sub(r"第\s*\d+\s*部分?", " ", base)
    return _norm_title(base), sn


def _dub_variant(title):
    low = str(title or "").lower()
    return any(x in low for x in ("中配版", "国配", "國語", "普通话", "普通話",
                                  "粤语", "粵語", "台配", "中配"))


_SPINOFF_TOKENS = ("q版", "小剧场", "特别篇", "剧场版", "番外", "迷你",
                   "总集篇", "總集篇", "短片", "电影版", "映画")


def _spinoff_conflict(title, titles):
    low = _clean_title(title).lower()
    joined = " ".join(_clean_title(t).lower() for t in titles if t)
    for token in _SPINOFF_TOKENS:
        if token in low and token not in joined:
            return True
    return False


def _base_match_score(title, titles):
    nb = _season_key(title)[0]
    if not nb:
        return 0
    best = 0
    for t in titles:
        tb = _season_key(t)[0] or _norm_title(t)
        if not tb:
            continue
        if nb == tb:
            best = max(best, 100)
        elif len(tb) >= 4 and (tb in nb or nb in tb):
            best = max(best, 20 + min(len(tb), 10))
    return best


def _title_base_matches(title, titles):
    return _base_match_score(title, titles) > 0


def _work_season_hint(work):
    for key in ("season_number", "seasonNumber", "seasonnumber"):
        raw = work.get(key)
        if raw in (None, ""):
            continue
        try:
            n = int(raw)
        except (TypeError, ValueError):
            n = 0
        if n > 0:
            return n
    for key in ("season_label", "seasonLabel", "seasonlabel"):
        raw = work.get(key)
        if raw:
            n = _season_key(str(raw))[1]
            if n:
                return n
    for key in ("title", "name"):
        raw = work.get(key)
        if raw:
            n = _season_key(str(raw))[1]
            if n:
                return n
    return None


def _cn_num_value(text):
    text = str(text or "").strip()
    if text.isdigit():
        return int(text)
    digits = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9}
    if text == "十":
        return 10
    if "十" in text:
        a, _, b = text.partition("十")
        return digits.get(a, 1) * 10 + digits.get(b, 0)
    return digits.get(text)


def _part_number(title):
    t = _clean_title(title)
    m = re.search(r"第\s*([0-9一二三四五六七八九十]+)\s*部分", t)
    if m:
        return _cn_num_value(m.group(1)) or None
    m = re.search(r"\bPart\s*(One|Two|Three|Four|Five|Six|Seven|Eight|Nine|Ten|\d+)",
                  t, re.I)
    if m:
        v = m.group(1).lower()
        words = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                 "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
        return (words.get(v) or int(v)) if v.isdigit() else words.get(v)
    return None


def _fit_work_part(title, eps, expected_count):
    if not eps or not expected_count or len(eps) == expected_count:
        return eps
    part = _part_number(title)
    if not part or len(eps) < expected_count:
        return eps
    offset = (part - 1) * expected_count
    if offset + expected_count > len(eps):
        return eps
    out = []
    for local_ep, e in enumerate(eps[offset:offset + expected_count], 1):
        item = dict(e)
        item["source_ep"] = e.get("ep")
        item["ep"] = local_ep
        out.append(item)
    return out


def _cn_season(n):
    nums = "零一二三四五六七八九"
    if 0 < n < 10:
        return "第" + nums[n] + "季"
    if n == 10:
        return "第十季"
    if n < 100:
        tens, ones = divmod(n, 10)
        return "第" + (nums[tens] if tens > 1 else "") + "十" + (nums[ones] if ones else "") + "季"
    return f"第{n}季"


def _query_aliases(work):
    raw = []
    for key in ("title", "name", "series_title", "originaltitle",
                "original_title", "sorttitle"):
        value = work.get(key)
        if value:
            raw.append(str(value))
    for value in (work.get("aliases") or work.get("alias") or []):
        if value:
            raw.append(str(value))
    title = str(work.get("title") or work.get("name") or "")
    desc = " ".join(str(work.get(k) or "") for k in ("plot", "genres", "genre"))
    is_mini = bool(
        re.search(r"(?:ミニアニメ|迷你动画|泡面番)", desc, re.I)
        and ("迷你" in title or "小剧场" in title or "小劇場" in title
             or re.search(r"[～〜~][^～〜~]*[～〜~]", title)))
    if is_mini:
        for value in list(raw):
            mini = value + " 迷你动画"
            if mini not in raw:
                raw.append(mini)
    season_no = _work_season_hint(work)
    season_label = ""
    for key in ("season_label", "seasonLabel", "seasonlabel"):
        if work.get(key):
            season_label = str(work.get(key)).strip()
            break
    low = []
    for t in raw:
        if t in low:
            continue
        low.append(t)
        stripped = re.sub(r"[～〜~][^～〜~]*[～〜~]", " ", t)
        stripped = re.sub(r"\s+", " ", stripped).strip()
        if stripped and stripped not in low:
            low.append(stripped)
        base = re.sub(r"\s*(?:第\s*[0-9一二三四五六七八九十]+\s*[季期部]|Season\s*\d+|Part\s*\d+|S\s*\d+).*$",
                      "", stripped, flags=re.I).strip()
        if base and base not in low:
            low.append(base)
    qualified = []
    if season_no:
        labels = []
        for lab in (season_label, _cn_season(season_no), f"第{season_no}季"):
            lab = str(lab or "").strip()
            if lab and lab not in labels:
                labels.append(lab)
        bases = []
        for t in (work.get("title"), work.get("series_title"), raw[0] if raw else ""):
            t = str(t or "").strip()
            if not t or t in bases:
                continue
            base = re.sub(r"\s*(?:第\s*[0-9一二三四五六七八九十]+\s*[季期部]|Season\s*\d+|Part\s*\d+|S\s*\d+).*$",
                          "", t, flags=re.I).strip()
            if base and base not in bases:
                bases.append(base)
        for base in bases:
            for lab in labels:
                q = f"{base} {lab}"
                if q not in qualified:
                    qualified.append(q)
    main_title = str(work.get("title") or work.get("name") or "")
    out = []
    if _season_key(main_title)[1] is None and qualified:
        ordered = qualified + [main_title] + low
    else:
        ordered = low + qualified
    for q in ordered:
        q = str(q or "").strip()
        if q and q not in out:
            out.append(q)
    return out[:10]


def _season_ok_for_work(title, work_title, work_seasons,
                        allow_seasonless_multipage=False):
    vsn = _season_key(title)[1]
    declared = _work_season_hint({"title": work_title})
    if declared is not None:
        if vsn == declared:
            return True
        if vsn is None:
            return declared == 1 or allow_seasonless_multipage
        return False
    if vsn is not None:
        return vsn in work_seasons or (vsn == 1 and 1 in work_seasons)
    return len(work_seasons) <= 1 or 1 in work_seasons


def _target_season(title, work_title, work_seasons, declared=None):
    vsn = _season_key(title)[1]
    if declared is None:
        declared = _work_season_hint({"title": work_title})
    if vsn is not None and vsn in work_seasons:
        return vsn
    if declared is not None and declared in work_seasons:
        return declared
    if len(work_seasons) == 1:
        return work_seasons[0]
    if 1 in work_seasons:
        return 1
    return None


def _season_candidates(cookies, titles, declared, work_seasons=None, errors=None):
    found = {}
    explicit_found = False
    for query in titles:
        if not query:
            continue
        try:
            rows = search_bangumi(cookies, str(query))
        except Exception as exc:                      # noqa: BLE001
            if errors is not None:
                errors.append(f"bilibili: {str(exc)[:100]}")
            gate = get_gate()
            if gate is not None and gate.is_dead("bilibili"):
                break
            continue
        for row in rows:
            xt = str(row.get("title") or "")
            sid = int(row.get("season_id") or 0)
            if not sid:
                continue
            bscore = _base_match_score(xt, titles)
            if bscore <= 0 or _spinoff_conflict(xt, titles):
                continue
            sn = _season_key(xt)[1]
            if declared is not None:
                if sn is not None and sn != declared:
                    continue
                seasonless = sn is None
            else:
                if sn is not None and work_seasons and sn not in work_seasons and sn != 1:
                    continue
                seasonless = sn is None
            if sn is not None:
                explicit_found = True
            rank = (0 if sn is not None else 1,
                    1 if _dub_variant(xt) else 0,
                    -bscore, sid)
            prev = found.get(sid)
            if prev is None or rank < prev[0]:
                found[sid] = (rank, row, seasonless, sn, bscore)
        if explicit_found:
            break
    ordered = sorted(found.values(), key=lambda item: item[0])
    return [(row, seasonless, sn, bscore)
            for _rank, row, seasonless, sn, bscore in ordered]


def _work_episode_dates(work, season_no=None):
    seasons = [s for s in (work.get("seasons") or []) if isinstance(s, dict)]
    if not seasons:
        return {}
    target = None
    if season_no is not None:
        for s in seasons:
            try:
                if int(s.get("season") or 1) == int(season_no):
                    target = s
                    break
            except (TypeError, ValueError):
                continue
    if target is None:
        def _sn(s):
            try:
                return int(s.get("season") or 1)
            except (TypeError, ValueError):
                return 1
        target = max(seasons, key=_sn)
    out = {}
    for e in target.get("episodes") or []:
        if not isinstance(e, dict):
            continue
        try:
            ep = int(e.get("ep") or 0)
        except (TypeError, ValueError):
            continue
        if ep > 0:
            out[ep] = str(e.get("aired") or "")
    return out


def _day_from_text(value):
    m = re.search(r"(20\d{2})[-/](\d{1,2})[-/](\d{1,2})", str(value or ""))
    if not m:
        return None
    try:
        return _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _day_from_ts(value):
    try:
        ts = int(value or 0)
    except (TypeError, ValueError):
        return None
    if ts <= 0:
        return None
    try:
        return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).date()
    except (OverflowError, OSError, ValueError):
        return None


_BILI_EARLY_TOLERANCE_DAYS = 7


def _validate_bili_episodes(eps, expected):
    """Return a match score, or None when the candidate is clearly wrong.

    Late publications (4K remasters, repairs, collections) are always valid;
    only clearly earlier publications are rejected, with a small tolerance
    for timezone differences or early leaks.  Episode count matching is
    unchanged.
    """
    if not eps or not expected:
        return None
    diff_count = abs(len(eps) - len(expected))
    if diff_count > max(1, len(expected) // 5):
        return None
    late_days = []
    for e in eps:
        ep = int(e.get("ep") or 0)
        aired = expected.get(ep)
        if not aired or not e.get("pub_time"):
            continue
        a = _day_from_text(aired)
        p = _day_from_ts(e.get("pub_time"))
        if not a or not p:
            continue
        delta = (p - a).days
        if delta < -_BILI_EARLY_TOLERANCE_DAYS:
            return None
        late_days.append(max(0, delta))
    if late_days:
        late_days.sort()
        return (diff_count, late_days[len(late_days) // 2])
    return (diff_count, 999)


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


def _season_page_window(work, season, fallback_count):
    """Return ``(start_page, episode_count)`` for a season in a compilation."""
    rows = {}
    for row in (work or {}).get("seasons") or []:
        if not isinstance(row, dict):
            continue
        try:
            raw = row.get("season")
            sn = int(raw) if raw is not None else 1
        except (TypeError, ValueError):
            continue
        rows[sn] = len(row.get("episodes") or [])
    try:
        season = int(season)
    except (TypeError, ValueError):
        return 0, 0
    count = rows.get(season) or int(fallback_count or 0)
    if count < 1:
        return 0, 0
    if season <= 1:
        start = 1
    else:
        prior = [rows[sn] for sn in rows if sn < season]
        start = (sum(prior) + 1) if prior else (season - 1) * count + 1
    return start, count


def _page_episode_number(page, season, expected_count, page_count, work=None):
    """Map an absolute UGC page number to a season-local episode number."""
    try:
        page, total = int(page), int(page_count)
    except (TypeError, ValueError):
        return None
    start, count = _season_page_window(work, season, expected_count)
    if page < 1 or count < 1 or total < start + count - 1:
        return None
    return page - start + 1 if start <= page < start + count else None


_MULTIPAGE_HINT = re.compile(r"(?:迷你|小剧场|小劇場|短篇|泡面番)", re.I)
_PAGE_REJECT = re.compile(
    r"(?:切片|解说|解說|混剪|reaction|预告|預告|"
    r"(?<![a-z])pv(?![a-z])|(?<![a-z])mad(?![a-z])|(?<![a-z])amv(?![a-z])|"
    r"(?<![a-z])cut(?![a-z])|片段|速看|ost|主题曲|主題曲|片头|片頭|片尾|"
    r"ncop|nced|(?<![a-z])menu(?![a-z])|剧场版|劇場版|电影版|电影|電影|"
    r"特典|配音后谈|配音後談|后谈|後談|广播|廣播|访谈|訪談|採訪|采访|"
    r"座谈|座談|主创|主創|声优|聲優)", re.I)
MAX_PAGE_VIDEOS = 3


def _page_title_episode(title):
    match = re.search(
        r"第\s*(\d{1,3})\s*[回集话話]|(?<![a-z])(?:ep?|#)\s*(\d{1,3})",
        str(title or ""), re.I)
    if not match:
        return None
    for value in match.groups():
        if value and value.isdigit():
            return int(value)
    return None


def _video_pages(bvid, cookies=None):
    """Return public page metadata for a multi-part UGC video."""
    if not re.fullmatch(r"BV[0-9A-Za-z]{10}", str(bvid or "")):
        return []
    url = "https://api.bilibili.com/x/web-interface/view?bvid=" + urllib.parse.quote(bvid)
    data = _get_json(url, cookies)
    code = data.get("code")
    if code not in (0, None):
        if code in (-412, -352, -509):
            gate = get_gate()
            if gate is not None:
                gate.note_blocked("bilibili", BILI_BLOCKED_COOLDOWN)
            raise RuntimeError(f"B站视频信息风控({code})")
        raise RuntimeError(data.get("message") or "B站视频信息失败")
    return (data.get("data") or {}).get("pages") or []


_UGC_REJECT = re.compile(
    r"(?:全集|合集|總集篇|总集篇|全\s*\d+\s*[话話集回]|全[两兩三四五六七八九十\d]+[季集]|"
    r"一口气|一口氣|解说|解說|混剪|切片|reaction|预告|預告|"
    r"(?<![a-z])pv(?![a-z])|(?<![a-z])op(?![a-z])|(?<![a-z])ed(?![a-z])|"
    r"ost|主题曲|主題曲|片头|片頭|片尾|ncop|nced|(?<![a-z])menu(?![a-z])|"
    r"特典|剧场版|劇場版|电影版|电影|電影|(?<![a-z])mad(?![a-z])|"
    r"(?<![a-z])amv(?![a-z])|片段|速看|(?<![a-z])cut(?![a-z])|"
    r"配音后谈|配音後談|后谈|後談|广播剧|廣播劇|广播第|廣播第|广播回|廣播回|"
    r"访谈|訪談|採訪|采访|座谈|座談|主创|主創|声优|聲優|"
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
                     log=None, gate=None):
    """Return ``({(season, ep): [candidates]}, errors)`` for one work."""
    prev = get_gate()
    if gate is not None:
        set_gate(gate)
    try:
        current = get_gate()
        if current is not None and current.is_dead("bilibili"):
            reason = current.skip_reason("bilibili") or "skipped_dead_host"
            if hasattr(current, "note_skip"):
                current.note_skip("bilibili", reason)
            return {}, [f"bilibili: {reason}"]
        return _collect_for_work(work, aliases=aliases, wanted=wanted, cookies=cookies,
                                 quality_fn=quality_fn, log=log)
    finally:
        if gate is not None:
            set_gate(prev)


def _collect_for_work(work, aliases=None, wanted=None, cookies=None, quality_fn=None,
                      log=None):
    work_title = str(work.get("title") or work.get("name") or "")
    work_seasons = []
    allowed = set()
    for s in (work.get("seasons") or []):
        if not isinstance(s, dict):
            continue
        try:
            raw_sn = s.get("season")
            sn = int(raw_sn) if raw_sn is not None else 1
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
    for a in _query_aliases(work):
        a = str(a or "").strip()
        if a and a not in titles:
            titles.append(a)
    for a in (aliases or []):
        a = str(a or "").strip()
        if a and a not in titles:
            titles.append(a)
    if not titles:
        return {}, []
    queries = titles[:6]
    declared = _work_season_hint(work)
    found, errors = {}, []
    official_by_key, official_durations = {}, {}
    official_target = None
    observed = set()

    candidates = _season_candidates(cookies, titles, declared, work_seasons,
                                    errors=errors)
    best_official = None
    for row, seasonless, _sn, bscore in candidates[:6]:
        sid = int(row.get("season_id") or 0)
        if not sid or sid in observed:
            continue
        target = _target_season(str(row.get("title") or ""), work_title,
                                work_seasons, declared=declared)
        if target is None:
            continue
        expected = _work_episode_dates(work, target)
        try:
            eps = season_episodes(cookies, sid)
        except Exception as exc:                      # noqa: BLE001
            errors.append(f"bilibili: {str(exc)[:100]}")
            gate = get_gate()
            if gate is not None and gate.is_dead("bilibili"):
                break
            continue
        if not eps:
            continue
        if expected:
            eps = _fit_work_part(work_title, eps, len(expected))
            match_score = _validate_bili_episodes(eps, expected)
            if match_score is None:
                continue
        elif seasonless and declared is not None and declared > 1:
            continue
        else:
            match_score = (0, 0)
        observed.add(sid)
        rank = (0 if not seasonless else 1,
                match_score,
                1 if _dub_variant(row.get("title")) else 0,
                -bscore, sid)
        if best_official is None or rank < best_official[0]:
            best_official = (rank, sid, row, target, eps)
    if best_official:
        _rank, sid, season, target, eps = best_official
        official_target = target
        expected_for_part = _work_episode_dates(work, target)
        if expected_for_part:
            eps = _fit_work_part(work_title, eps, len(expected_for_part))
        season_title = str(season.get("title") or work_title)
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
            q = {"platform": "bilibili", "official": True, "subtitles": "中文",
                 "group": "B站"}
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
    stop_videos = False
    for q in queries:
        if stop_videos:
            break
        for page in (1, 2):
            try:
                rows = search_videos(cookies, q, page=page)
                if log:
                    log(f"B站视频搜索 {q} p{page}: {len(rows)} 条")
            except Exception as exc:                  # noqa: BLE001
                errors.append(f"bilibili: {str(exc)[:100]}")
                gate = get_gate()
                if gate is not None and gate.is_dead("bilibili"):
                    stop_videos = True
                break
            for v in rows:
                bvid = str(v.get("bvid") or "")
                if bvid and bvid not in vids:
                    vids[bvid] = v
            if not rows:
                break
    remasters, ups = {}, {}
    expanded = []
    page_videos = 0
    for bvid, v in vids.items():
        vt = _clean_title(v.get("title"))
        if not vt:
            continue
        needs_pages = (bool(_MULTIPAGE_HINT.search(vt))
                       and not bool(_PAGE_REJECT.search(vt))
                       and (_UGC_REJECT.search(vt) is not None
                            or _parse_video_episode(vt) is None))
        if needs_pages:
            # A multi-page upload can be indexed safely when the title matches
            # the work and each page title carries an episode number.  Expand
            # public page metadata; never fetch the video itself.
            if (page_videos >= MAX_PAGE_VIDEOS
                    or _spinoff_conflict(vt, titles)
                    or not _title_base_matches(vt, titles)
                    or not _season_ok_for_work(
                        vt, work_title, work_seasons,
                        allow_seasonless_multipage=True)):
                continue
            page_videos += 1
            try:
                pages = _video_pages(bvid, cookies)
            except Exception as exc:                  # noqa: BLE001
                errors.append(f"bilibili: {str(exc)[:100]}")
                gate = get_gate()
                if gate is not None and gate.is_dead("bilibili"):
                    stop_videos = True
                pages = []
            if len(pages) < 2:
                continue
            for page in pages:
                p = int(page.get("page") or 0)
                part = _clean_title(page.get("part"))
                part_ep = _page_title_episode(part)
                if part_ep is None or _PAGE_REJECT.search(part):
                    continue
                item = dict(v)
                item["_page"] = p
                item["_page_episode"] = part_ep
                item["_page_count"] = len(pages)
                item["_page_title"] = part
                item["duration"] = int(page.get("duration") or 0)
                item["title"] = f"{vt} P{p} {part}"
                expanded.append(item)
        else:
            expanded.append(v)
    mini_desc = bool(re.search(
        r"(?:ミニアニメ|迷你动画|泡面番)",
        " ".join(str(work.get(k) or "") for k in ("plot", "genres", "genre")),
        re.I))
    for v in expanded:
        if stop_videos:
            break
        bvid = str(v.get("bvid") or "")
        vt = _clean_title(v.get("title"))
        if not vt or (_UGC_REJECT.search(vt) and not v.get("_page")):
            continue
        if _spinoff_conflict(vt, titles):
            continue
        if not _season_ok_for_work(
                vt, work_title, work_seasons,
                allow_seasonless_multipage=bool(v.get("_page"))):
            continue
        if not _title_base_matches(vt, titles):
            continue
        target = _target_season(vt, work_title, work_seasons)
        if target is None:
            continue
        ep = _parse_video_episode(vt)
        if v.get("_page"):
            count = sum(1 for sn, _ep in allowed if sn == target)
            # Use the page part's episode marker, not the raw page index: a
            # compilation may start with PV/teaser pages or have page numbers
            # that differ from episode numbers.
            ep = _page_episode_number(v.get("_page_episode"), target, count,
                                      v.get("_page_count"), work=work)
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
            short = mini_desc or any(
                x in work_title for x in ("迷你", "迷你动画", "短", "ショート"))
            if duration < (30 if short else 60) or duration > 10800:
                continue
        title = vt
        if v.get("_page"):
            title = f"{work_title} 第{ep}集（合集 P{v.get('_page')}）"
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
        q["group"] = "B站"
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
            "page_url": (f"https://www.bilibili.com/video/{bvid}"
                         + (f"/?p={int(v['_page'])}" if v.get("_page") else "")),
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
                "page": int(v.get("_page") or 0),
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
