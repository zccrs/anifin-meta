#!/usr/bin/env python3
"""Structural CI checks for anifin metadata repositories.

Usage: python tools/ci_checks.py [root|meta|media] [--changed-only]
Warnings are emitted as GitHub annotations; certain structural errors fail CI.
"""
from __future__ import annotations

import argparse
import datetime as dt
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


def is_chinese_text(value: str) -> bool:
    text = str(value or "")
    cjk = len(CHINESE.findall(text))
    if not cjk:
        return False
    kana = len(KANA.findall(text))
    return kana == 0 or (cjk >= 8 and cjk >= kana * 2)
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
    "path:meta/2011/动漫/2011年-冬季番/吸血丸 第二期 (2011)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 吸血丸 第二期 (Bangumi 46078); retain warning until a verified series mapping is added.",
    "path:meta/2011/动漫/2011年-冬季番/银河铁道999 超越时空的能量之旅 第2季 (2011)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 银河铁道999 超越时空的能量之旅 第2季 (Bangumi 485622); retain warning until a verified series mapping is added.",
    "path:meta/2011/动漫/2011年-夏季番/好帅好可爱宣言! 第2期 (2011)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 好帅好可爱宣言! 第2期 (Bangumi 20528); retain warning until a verified series mapping is added.",
    "path:meta/2011/动漫/2011年-秋季番/产品用途拟人化剧场 pure skin jelly 滋润的众人 第二季 (2011)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 产品用途拟人化剧场 pure skin jelly 滋润的众人 第二季 (Bangumi 210763); retain warning until a verified series mapping is added.",
    "path:meta/2011/动漫/2011年-秋季番/拖线狂想曲第三季 (2011)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 拖线狂想曲第三季 (Bangumi 111249); retain warning until a verified series mapping is added.",
    "path:meta/2012/动漫/2012年-夏季番/Bad Days Season 1 (2012)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 糟糕日子 第一季 (Bangumi 77084); retain warning until a verified series mapping is added.",
    "path:meta/2013/动漫/2013年-冬季番/Bad Days Season 2 (2013)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 糟糕的一天 第二季 (Bangumi 77085); retain warning until a verified series mapping is added.",
    "path:meta/2013/动漫/2013年-春季番/一千零一夜 第二季 (2013)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 一千零一夜 第二季 (Bangumi 713895); retain warning until a verified series mapping is added.",
    "path:meta/2014/动漫/2014年-夏季番/蛋计划 第一季 (2014)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 蛋计划 第一季 (Bangumi 582445); retain warning until a verified series mapping is added.",
    "path:meta/2014/动漫/2014年-秋季番/大吉成长记 第一季 (2014)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 大吉成长记 第一季 (Bangumi 630315); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-冬季番/WASIMO 第二季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for WASIMO 第二季 (Bangumi 183496); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-冬季番/美食大冒险 第二季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 美食大冒险 第二季 (Bangumi 452017); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-夏季番/5.5频道 第二季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 5.5频道 第二季 (Bangumi 238441); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-夏季番/乐高：生化战士 第二季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 乐高：生化战士 第二季 (Bangumi 559862); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-夏季番/探险活宝 第六季短篇 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 探险活宝 第六季短篇 (Bangumi 200548); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-夏季番/新大头儿子和小头爸爸 第三季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 新大头儿子和小头爸爸 第三季 (Bangumi 566082); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-夏季番/气球狗迪尼 第二期 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 气球狗迪尼 第二期 (Bangumi 132770); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-夏季番/泡芙小姐 第六季 感爱季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 泡芙小姐 第六季 感爱季 (Bangumi 207416); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-夏季番/海底小纵队 第四季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 海底小纵队 第四季 (Bangumi 640917); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-夏季番/爆笑星际 第四季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 爆笑星际 第四季 (Bangumi 230900); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-春季番/反斗小王子 第18季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 反斗小王子 第18季 (Bangumi 416208); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-春季番/土豆侠 第二季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 土豆侠 第二季 (Bangumi 696164); retain warning until a verified series mapping is added.",
    "path:meta/2015/动漫/2015年-春季番/螺丝钉 第三季 (2015)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 螺丝钉 第三季 (Bangumi 658356); retain warning until a verified series mapping is added.",
    "path:meta/2016/动漫/2016年-冬季番/火线小剧场 第一季 (2016)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 火线小剧场 第一季 (Bangumi 205534); retain warning until a verified series mapping is added.",
    "path:meta/2016/动漫/2016年-夏季番/私たち、らくろじ部！ 2期 (2016)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 我们是乐逻部！第2期 (Bangumi 259628); retain warning until a verified series mapping is added.",
    "path:meta/2016/动漫/2016年-春季番/忍者乱太郎 第24季 (2016)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 忍者乱太郎 第24季 (Bangumi 180288); retain warning until a verified series mapping is added.",
    "path:meta/2016/动漫/2016年-春季番/快递侠 第二季 (2016)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 快递侠 第二季 (Bangumi 185211); retain warning until a verified series mapping is added.",
    "path:meta/2016/动漫/2016年-春季番/爆笑星际2 第五季 (2016)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 爆笑星际2 第五季 (Bangumi 230901); retain warning until a verified series mapping is added.",
    "path:meta/2016/动漫/2016年-秋季番/猪迪克之古怪岛大冒险 第1季 (2016)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 猪迪克之古怪岛大冒险 第1季 (Bangumi 248886); retain warning until a verified series mapping is added.",
    "path:meta/2017/动漫/2017年-冬季番/Mickey and the Roadster Racers Season 1 (2017)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 米奇妙妙车队 第一季 (Bangumi 709294); retain warning until a verified series mapping is added.",
    "path:meta/2017/动漫/2017年-冬季番/天降美食 第一季 (2017)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 天降美食 第一季 (Bangumi 530442); retain warning until a verified series mapping is added.",
    "path:meta/2017/动漫/2017年-夏季番/成为英雄吧 第一季 (2017)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 成为英雄吧 第一季 (Bangumi 627297); retain warning until a verified series mapping is added.",
    "path:meta/2017/动漫/2017年-春季番/恶搞柴犬 第二季 (2017)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 恶搞柴犬 第二季 (Bangumi 313063); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-夏季番/Gabby's Dollhouse Season 2 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 盖比的娃娃屋 第二季 (Bangumi 736304); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-夏季番/The Casagrandes Season 3 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 卡萨格兰德一家 第三季 (Bangumi 736237); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-夏季番/吃鸡大作战 第4季 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 吃鸡大作战 第4季 (Bangumi 340940); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-夏季番/派乐萌奇 第三季 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 派乐萌奇 第三季 (Bangumi 656872); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-春季番/Trash Truck Season 2 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 小汉克和垃圾车 第二季 (Bangumi 736329); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-春季番/あはれ！名作くん シーズン6 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 做得很好！名作君 第六季 (Bangumi 663691); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-春季番/动物合唱团 第二季 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 动物合唱团 第二季 (Bangumi 469995); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-春季番/小马宝莉之魔力新世界 第二季 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 小马宝莉之魔力新世界 第二季 (Bangumi 419826); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-春季番/未來宅急便 第一季 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 未來宅急便 第一季 (Bangumi 497258); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-春季番/迷你小洞 第1季 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 迷你小洞 第1季 (Bangumi 490300); retain warning until a verified series mapping is added.",
    "path:meta/2021/动漫/2021年-秋季番/面包理发店第三季 (2021)/tvshow.nfo": "No unique TMDB TV series ID is available from the existing Bangumi mapping for 面包理发店第三季 (Bangumi 544905); retain warning until a verified series mapping is added.",
    "path:meta/2023/动漫/2023年-冬季番/小松鼠的欢乐生活 (2023)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2023/动漫/2023年-冬季番/混世闲喵 试播集 (2023)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2023/动漫/2023年-冬季番/RWBY Chibi Season 4 (2023)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2023/动漫/2023年-春季番/Integra Type S_ Chiaki’s Journey II (2023)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2023/动漫/2023年-春季番/青蛙和蟾蜍 (2023)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2023/动漫/2023年-春季番/你会进入梦境世界吗？ (2023)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-春季番/飞哥与小佛 第五季 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-春季番/熊猫和甘米熊 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-春季番/煤气灯区 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-春季番/蜘蛛侠与他的神奇朋友们 第四季 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-春季番/Wylde Pak (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-春季番/Marvel's Meet Spidey and his Amazing Friends Season 4 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-夏季番/钢铁侠和他超棒的朋友们 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-夏季番/变形金刚：赛博世界 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-夏季番/桂妮维亚骑士团 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-秋季番/微笑朋友 第三季 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
    "path:meta/2025/动漫/2025年-秋季番/低危营地生存秀：汤姆和杰克 第二季 (2025)/tvshow.nfo": "Bangumi 条目无 bangumi_tmdb target，TMDB series ID 未验证；保留 warning。",
}

def is_anime_series_path(path: str) -> bool:
    """Only anime-library paths are valid episodes-thumbnail sources for this metadata repo."""
    value = str(path or "").replace("\\", "/")
    if value.startswith("/media/cat") or "/media/cat/" in value:
        return False
    return "/动漫/" in value


def xiaoya_match_errors(doc) -> list[str]:
    """Return validation errors for xiaoya_matches.json non-anime matches."""
    if not isinstance(doc, dict):
        return ["xiaoya_matches.json: expected object"]
    errors = []
    for wid, rec in doc.items():
        if not isinstance(rec, dict):
            errors.append(f"xiaoya_matches.json: {wid} must be an object")
            continue
        if not rec.get("match"):
            continue
        path = str(rec.get("series_path") or "")
        if not is_anime_series_path(path):
            errors.append(
                f"xiaoya_matches.json: {wid} match points to non-anime path: "
                f"{path or '<empty>'}")
    return errors


WESTERN_ZERO_EPISODE_ALLOWLIST = {
    "path:meta/2023/动漫/2023年-夏季番/乐一通 第六季 (2023)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/英雄联盟：双城之战 第二季 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/假如…？ 第三季 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/守望者 第二章 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/机械之声的传奇第三季 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/珍翠·周与黑社会 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/星际迷航：下层舰员 第五季 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/外星也难民：万圣节特别篇 2 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/恶搞之家 万圣节2024 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/Over The Garden Wall 10th Anniversary Stop Motion Short (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/坏蛋联盟：偷偷来搞鬼 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/龙王子 第七季 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/Hello Neighbor_ Welcome To Raven Brooks Season 2 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/狗桥 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/变形金刚_地球火种 第三季 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/DC Metal Force (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/野兽小子：孤狼 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/The Simpsons O C’mon All Ye Faithful (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/低危营地生存秀 第四季 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2024/动漫/2024年-秋季番/低危营地生存秀 汤姆和杰克 (2024)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2025/动漫/2025年-冬季番/Oh My God, Yes! A Series of Extremely Relatable Circumstances (2025)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2025/动漫/2025年-春季番/阿斯特克斯与奥贝里克斯：首领争夺战 (2025)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2025/动漫/2025年-春季番/Lulu is a rhinoceros (2025)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2025/动漫/2025年-夏季番/Krapopolis Season 3 (2025)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2025/动漫/2025年-夏季番/Women Wearing Shoulder Pads (2025)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
    "path:meta/2025/动漫/2025年-秋季番/变形金刚_地球火种 第四季 (2025)/tvshow.nfo": "Bangumi subject 无分集记录（total=0），无法计数；保留 warning。",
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
        self._changed_only = False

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
        self._changed_only = changed_only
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
                        if value and not is_chinese_text(value) and (KANA.search(value) or LATIN.fullmatch(value)):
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
        if cat:
            self._check_western_anime(cat)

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

    def _meta_path_keys(self, rel: str) -> list[str]:
        keys = ["path:" + rel]
        match = re.search(r"(?:^|/)(\d{4})年-", rel)
        if match:
            keys.append(f"path:meta/{match.group(1)}/{rel}")
        return keys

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
            if missing and self._changed_only and not self._changed(rec["path"]):
                missing = []  # historical gap; enforce this rule when that NFO changes
            if missing:
                path_keys = self._meta_path_keys(rec["path"])
                reason = next((SERIES_ID_MISSING_ALLOWLIST[k] for k in path_keys
                               if k in SERIES_ID_MISSING_ALLOWLIST), None)
                if not reason and rec.get("series_title"):
                    reason = SERIES_ID_MISSING_ALLOWLIST.get(rec["series_title"])
                message = f"{rec['path']}: title contains season marker {hint.group(0)!r} but missing <{'>, <'.join(missing)}>"
                if reason:
                    self.warn(message + f"; allowlisted unresolved: {reason}")
                else:
                    self.error(message)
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
            if title.startswith("path:"):
                continue  # reported with the missing-field annotation above
            if any(rec["series_title"] == title and not rec["series_id"] for rec in records):
                self.warn(f"series {title}: series_id allowlisted as unresolved: {reason}")

    def _check_western_anime(self, cat: dict) -> None:
        """Detect missing/misnumbered western (欧美) works and episodes."""
        current_year = dt.date.today().year
        for work in cat.get("works") or []:
            if not isinstance(work, dict) or "欧美" not in (work.get("genres") or []):
                continue
            rel = str(work.get("path") or "").strip("/")
            if self._changed_only and not self._changed(rel + "/tvshow.nfo"):
                continue
            year = str(work.get("year") or "").strip()
            match = re.search(r"\((\d{4})\)(?: \{tmdb-\d+\})?$", rel)
            if match and year.isdigit() and match.group(1) != year:
                self.error(f"{rel}: 欧美作品 year {year} 与目录年份 {match.group(1)} 不一致")
            elif not match and year.isdigit():
                self.warn(f"{rel}: 欧美作品目录缺少年份标记，无法核对 year {year}")
            try:
                episodes = int(work.get("episodes") or 0)
            except (TypeError, ValueError):
                episodes = 0
            numbers = []
            for season in work.get("seasons") or []:
                if not isinstance(season, dict):
                    continue
                for ep in season.get("episodes") or []:
                    if isinstance(ep, dict) and str(ep.get("ep", "")).isdigit():
                        numbers.append(int(ep["ep"]))
            max_ep = max(numbers, default=0)
            if episodes > 0 and max_ep > episodes:
                self.error(f"{rel}: 欧美作品分集编号 {max_ep} 超过 episodes={episodes}")
            if episodes > 0 and not numbers:
                self.error(f"{rel}: 欧美作品 episodes={episodes} 但 seasons 中没有分集记录")
            if year.isdigit() and int(year) < current_year and episodes <= 0:
                reason = next((WESTERN_ZERO_EPISODE_ALLOWLIST[k] for k in
                               self._meta_path_keys(rel + "/tvshow.nfo")
                               if k in WESTERN_ZERO_EPISODE_ALLOWLIST), None)
                if work.get("source") == "bangumi" and int(year) >= 2022 and not reason:
                    self.error(f"{rel}: 欧美作品已过播映年份但 episodes=0 且未在 zero-episode allowlist")
                else:
                    self.warn(f"{rel}: 欧美作品已过播映年份但 episodes=0（可能漏集或未回填）")
            if episodes > 0 and numbers and len(numbers) != episodes and max_ep == episodes:
                self.warn(f"{rel}: 欧美作品分集记录 {len(numbers)} 条，与 episodes={episodes} 不一致")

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


TMDB_DATE = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
ISO_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
TMDB_SPECIAL_EPISODE = re.compile(
    r"总集篇|総集編|总集|番外|特别篇|特別編|特別篇|recap", re.IGNORECASE)
TMDB_UNTRUSTED_SOURCES = {"search", "search_orig", "tmdb-search", "fail"}
TMDB_LONG_SERIES_EPISODES = 100
TMDB_DEFICIT_TOLERANCE = 1
TMDB_TITLE_PREFIX_MIN = 3


def _parse_tmdb_date(value: str) -> dt.date | None:
    text = str(value or "")
    for pattern in (TMDB_DATE, ISO_DATE):
        match = pattern.search(text)
        if not match:
            continue
        try:
            return dt.date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            return None
    return None


def _tmdb_aired_episode_count(episodes, today: dt.date) -> int:
    count = 0
    for episode in episodes or []:
        if not isinstance(episode, dict):
            count += 1
            continue
        if TMDB_SPECIAL_EPISODE.search(str(episode.get("name") or "")):
            continue
        date = _parse_tmdb_date(episode.get("date") or "")
        if date is not None and date > today:
            continue
        count += 1
    return count


def _bangumi_tmdb_rule_counts(root: Path) -> dict[tuple[str, int], int]:
    """Episode totals from bangumi_tmdb rules, used only to fill empty tmdb_pages rows."""
    path = root / "bangumi_tmdb.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    counts: dict[tuple[str, int], int] = {}
    if not isinstance(data, dict):
        return counts
    for row in data.values():
        if not isinstance(row, dict):
            continue
        for rule in row.get("rules") or []:
            if not isinstance(rule, dict):
                continue
            tid = str(rule.get("tmdbId") or "")
            season = rule.get("season")
            end = rule.get("end")
            if (not tid.isdigit() or not isinstance(season, int)
                    or isinstance(end, bool) or not isinstance(end, int) or end <= 0):
                continue
            key = (tid, season)
            counts[key] = max(counts.get(key, 0), end)
    return counts


def _tmdb_page_counts(root: Path, today: dt.date) -> dict[str, dict[int, int]]:
    path = root / "tmdb_pages.jsonl"
    if not path.is_file():
        return {}
    rule_counts = _bangumi_tmdb_rule_counts(root)
    pages: dict[str, dict[int, int]] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {}
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        key = str(row.get("key") or "")
        tid = str(row.get("tid") or (key.split("|", 1)[0] if "|" in key else ""))
        if not tid.isdigit():
            continue
        season_value = row.get("sn")
        if season_value is None and "|" in key:
            season_value = key.split("|", 1)[1]
        if isinstance(season_value, bool):
            continue
        try:
            season = int(season_value)
        except (TypeError, ValueError):
            continue
        episodes = row.get("eps")
        if not isinstance(episodes, list):
            episodes = []
        count = _tmdb_aired_episode_count(episodes, today)
        if not episodes:
            count = rule_counts.get((tid, season), count)
        pages.setdefault(tid, {})[season] = count
    return pages


def _normalized_title(value: object) -> str:
    return re.sub(r"[\s·・—\-_:：!！?？.。,，()（）\[\]【】「」『』《》~～]+",
                  "", str(value or ""))



def _catalog_works(root: Path) -> list[dict]:
    year_dirs = sorted(p for p in (root / "meta").glob("[0-9][0-9][0-9][0-9]") if p.is_dir())
    if year_dirs:
        sources = [p / "catalog.json.gz" for p in year_dirs]
    else:
        sources = [root / "catalog.json.gz"]
    works: list[dict] = []
    for path in sources:
        if not path.is_file():
            continue
        try:
            data = json.loads(gzip.decompress(path.read_bytes()))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for work in data.get("works") or []:
            if isinstance(work, dict):
                works.append(work)
    return works


def _series_tmdb_id(work: dict, tmdb_map: dict) -> str:
    series_id = str(work.get("series_id") or "").strip()
    if series_id.lower().startswith("tmdb:"):
        value = series_id.split(":", 1)[1].strip()
        if value.isdigit():
            return value
    tmdb = str(work.get("tmdb") or "").strip()
    if tmdb.isdigit():
        return tmdb
    row = tmdb_map.get(str(work.get("id") or ""))
    if isinstance(row, dict):
        tmdb = str(row.get("tmdb") or "").strip()
        source = str(row.get("source") or "").strip()
        if tmdb.isdigit() and source not in TMDB_UNTRUSTED_SOURCES:
            return tmdb
    return ""


def season_coverage_warnings(root: Path, today: dt.date | None = None) -> list[str]:
    """Warn about series whose catalog coverage is short of TMDB totals.

    Compares series-wide episode totals and unambiguous multi-season pages
    against ``tmdb_pages.jsonl`` and ``tmdb_ids.json``; never errors.
    """
    today = today or dt.date.today()
    pages = _tmdb_page_counts(root, today)
    if not pages:
        return []
    works = _catalog_works(root)
    if not works:
        return []
    try:
        loaded = json.loads((root / "tmdb_ids.json").read_text(encoding="utf-8"))
        tmdb_map = loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        tmdb_map = {}

    titles: list[str] = []
    series_titles: list[str] = []
    episodes: list[int] = []
    prefix_index: dict[str, set[int]] = {}
    exact_index: dict[str, set[int]] = {}
    for index, work in enumerate(works):
        title = _normalized_title(work.get("title"))
        series_title = _normalized_title(work.get("series_title"))
        titles.append(title)
        series_titles.append(series_title)
        try:
            episode_count = int(work.get("episodes") or 0)
        except (TypeError, ValueError):
            episode_count = 0
        episodes.append(max(episode_count, 0))
        for normalized in (title, series_title):
            if not normalized:
                continue
            exact_index.setdefault(normalized, set()).add(index)
            if len(normalized) >= TMDB_TITLE_PREFIX_MIN:
                prefix_index.setdefault(normalized[:TMDB_TITLE_PREFIX_MIN], set()).add(index)

    series_works: dict[str, list[tuple[int, int, int]]] = {}
    for index, work in enumerate(works):
        tid = _series_tmdb_id(work, tmdb_map)
        if not tid:
            continue
        season_value = work.get("season_number")
        if isinstance(season_value, bool):
            season_value = 1
        if season_value in (None, ""):
            season_value = 1
        try:
            season = int(season_value)
        except (TypeError, ValueError):
            season = 1
        if season <= 0:
            season = 1
        series_works.setdefault(tid, []).append((season, episodes[index], index))

    warnings: list[str] = []
    for tid in sorted(series_works):
        mapped = series_works[tid]
        page_seasons = pages.get(tid) or {}
        nonempty = {season: count for season, count in page_seasons.items() if count > 0}
        tmdb_total = sum(nonempty.values())
        if tmdb_total <= 0 or tmdb_total >= TMDB_LONG_SERIES_EPISODES:
            continue

        mapped_indices = {index for _, _, index in mapped}
        mapped_norms = set()
        for _, _, index in mapped:
            if titles[index]:
                mapped_norms.add(titles[index])
            if series_titles[index]:
                mapped_norms.add(series_titles[index])

        effective_indices = set(mapped_indices)
        for normalized in mapped_norms:
            effective_indices.update(exact_index.get(normalized, ()))
            if len(normalized) >= TMDB_TITLE_PREFIX_MIN:
                effective_indices.update(prefix_index.get(normalized[:TMDB_TITLE_PREFIX_MIN], ()))
        effective_total = sum(episodes[index] for index in effective_indices)
        deficit = tmdb_total - effective_total
        if deficit <= TMDB_DEFICIT_TOLERANCE:
            continue

        season_counts: dict[int, int] = {}
        for season, count, _ in mapped:
            season_counts[season] = season_counts.get(season, 0) + count
        detail: list[tuple[int, int, int]] = []
        missing: list[tuple[int, int]] = []
        # A single TMDB season page (usually Season 1) is often the series-wide
        # cumulative total, so only compare per-season numbers when TMDB has an
        # unambiguous multi-season breakdown.
        if len(nonempty) >= 2:
            for season, count in sorted(nonempty.items()):
                ours = season_counts.get(season, 0)
                if ours == 0 and count > 1:
                    missing.append((season, count))
                elif ours > 0 and ours < count - TMDB_DEFICIT_TOLERANCE:
                    detail.append((season, ours, count))

        names = [works[index].get("series_title") for _, _, index in mapped
                 if works[index].get("series_title")]
        if names:
            name = max(set(names), key=lambda item: (names.count(item), -names.index(item)))
        else:
            name = str(works[mapped[0][2]].get("title") or tid)

        parts = [f"Season {season} 只有 {ours} 集，TMDB {count} 集"
                 for season, ours, count in detail]
        parts.extend(f"缺少 Season {season}（TMDB {count} 集）"
                     for season, count in missing)
        if parts:
            message = (f"series {name} (tmdb {tid}): {'；'.join(parts)}；"
                       f"总集数 {effective_total} vs TMDB {tmdb_total}；疑似缺作品或集数不完整")
        else:
            message = (f"series {name} (tmdb {tid}): 总集数 {effective_total}，"
                       f"TMDB {tmdb_total}（少 {deficit} 集）；疑似缺集")
        warnings.append(message)
    return warnings


def western_year_gap_warnings(root: Path) -> list[str]:
    """Warn about modern years whose catalog lost all western works."""
    counts = {}
    for year in sorted(p for p in (root / "meta").glob("[0-9][0-9][0-9][0-9]") if p.is_dir()):
        catalog = year / "catalog.json.gz"
        if not catalog.is_file():
            continue
        try:
            data = json.loads(gzip.decompress(catalog.read_bytes()))
        except (OSError, ValueError):
            continue
        works = [w for w in data.get("works") or [] if isinstance(w, dict)]
        counts[year.name] = (len(works),
                             sum("欧美" in (w.get("genres") or []) for w in works))
    warnings = []
    keys = sorted(counts)
    for index, year in enumerate(keys):
        total, western = counts[year]
        if total < 50 or western:
            continue
        neighbors = []
        for pos in (index - 1, index + 1):
            if 0 <= pos < len(keys) and counts[keys[pos]][1] > 0:
                neighbors.append(f"{keys[pos]}={counts[keys[pos]][1]}")
        if neighbors:
            warnings.append(
                f"meta/{year}: catalog 有 {total} 部作品但 genre=欧美 为 0"
                f"（相邻年份有 欧美: {', '.join(neighbors)}），疑似历史同步漏批次")
    return warnings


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
        for warning in western_year_gap_warnings(root):
            print(f"::warning::{warning}")
        for warning in season_coverage_warnings(root):
            print(f"::warning::{warning}")
        xiaoya = root / "xiaoya_matches.json"
        if xiaoya.exists():
            try:
                xiaoya_doc = json.loads(xiaoya.read_text(encoding="utf-8"))
            except Exception as exc:
                print(f"::error::xiaoya_matches.json: invalid JSON: {exc}")
                failed = True
            else:
                for error in xiaoya_match_errors(xiaoya_doc):
                    print(f"::error::{error}")
                    failed = True
        return int(failed)
    return Checks(root).run(args.mode, args.changed_only)


if __name__ == "__main__":
    sys.exit(main())
