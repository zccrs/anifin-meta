import contextlib
import gzip
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch

import verify_sync as V
from sync_bangumi import BASE, CAT

WORK_PATH = "动漫/2026年-春季番/示例番 (2026)"
WORK_ID = "work1"
EP1 = {"ep": 1, "name": "第一集", "plot": "简介", "rating": "", "aired": "2026-04-01"}
EP2 = {"ep": 2, "name": "第二集", "plot": "", "rating": "", "aired": "2026-04-08"}


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout


def work(wid=WORK_ID, path=WORK_PATH, episodes=None, **extra):
    episodes = [dict(EP1)] if episodes is None else episodes
    obj = {"id": wid, "title": "示例番", "year": "2026", "path": path, "rating": "",
           "plot": "简介", "tmdb": "", "imdb": "", "episodes": 1, "library": "动漫",
           "groups": [], "quality": [], "genres": [], "quarters": ["2026年-春季番"],
           "seasons": [{"season": 1, "episodes": episodes}]}
    obj.update(extra)
    return obj


def catalog_bytes(works):
    return gzip.compress(json.dumps({"count": len(works), "works": works},
                                    ensure_ascii=False).encode())


def strm(wid=WORK_ID, sn=1, n=1):
    return f"{BASE}/v/placeholder/{wid}/S{sn:02d}E{n:02d}\n"


def ep_nfo(n=1):
    return f"<episodedetails><title>第 {n} 集</title></episodedetails>"


def sources_obj(sn=1, n=1, sources=None, **over):
    obj = {"schema": 1, "work_id": WORK_ID, "title": "示例番", "year": "2026", "tmdb": "",
           "path": WORK_PATH, "season": sn, "episode": n, "default_index": 0,
           "sources": sources if sources is not None else [
               {"source": "mikan_cn", "season": sn, "release_title": f"示例番 - {n:02d} [1080p]",
                "magnet": "magnet:?xt=urn:btih:" + "0" * 40, "infohash": "0" * 40,
                "torrent_url": "", "size": 100, "pub": "", "score": 570, "quality": {}},
           ]}
    obj.update(over)
    return obj


def danmaku_bili(sn=1, n=1, wid=WORK_ID, **over):
    obj = {"schema": 1, "work_id": wid, "bangumi_id": "123", "season": sn, "episode": n,
           "source": {"name": "哔哩哔哩", "url": "https://www.bilibili.com/bangumi/play/ss999",
                      "cid": 77, "license": "哔哩哔哩弹幕网用户使用协议"},
           "format": "xml", "revision": "1700000000",
           "data": '<i><d p="1.0,1,25,16777215,1700000000,0,hash,1">测试弹幕</d></i>'}
    obj.update(over)
    return obj


def danmaku_feed(sn=1, n=1, wid=WORK_ID, **over):
    obj = {"schema": 1, "work_id": wid, "bangumi_id": "123",
           "source": {"name": "Test", "url": "https://example.org", "license": "test permission"},
           "episode": {"season": sn, "episode": n, "format": "json",
                       "data": {"comments": [{"p": "1.2,1,16777215,42", "m": "hi"}]}, "revision": "1"}}
    obj.update(over)
    return obj


WEBP_BYTES = b"RIFF" + (200).to_bytes(4, "little") + b"WEBP" + b"\0" * 200


def cast_obj(subject_id=123, actors=None, **over):
    obj = {"source": "bangumi", "subject_id": subject_id,
           "actors": actors if actors is not None else [
               {"name": "声优A", "role": "角色A", "image": "/api/img?path=cast%2F9.webp"},
               {"name": "声优B", "role": "角色B", "image": ""},
           ]}
    obj.update(over)
    return obj


def episode_files(sn=1, n=1, prefix="示例番", wid=WORK_ID, sources=None, danmaku=None):
    stem = f"{WORK_PATH}/Season {sn:02d}/{prefix} - S{sn:02d}E{n:02d}"
    return {
        stem + ".strm": strm(wid, sn, n).encode(),
        stem + ".nfo": ep_nfo(n).encode(),
        stem + ".sources.json": json.dumps(
            sources if sources is not None else sources_obj(sn, n), ensure_ascii=False).encode(),
        stem + ".danmaku.json": json.dumps(
            danmaku if danmaku is not None else danmaku_bili(sn, n, wid), ensure_ascii=False).encode(),
    }


class Repo:
    def __init__(self):
        self.temp = tempfile.TemporaryDirectory()
        self.out = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "repo"
        self.root.mkdir()
        self.paths_file = Path(self.out.name) / "paths"
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        git(self.root, "config", "user.email", "verify@example.org")
        git(self.root, "config", "user.name", "Verify Test")
        base = self.root / WORK_PATH
        (base / "Season 01").mkdir(parents=True)
        (base / "tvshow.nfo").write_text(
            "<tvshow><title>示例番</title><bangumiid>123</bangumiid></tvshow>", encoding="utf-8")
        (base / "Season 01" / "示例番 - S01E01.strm").write_text(strm(), encoding="utf-8")
        (base / "Season 01" / "示例番 - S01E01.nfo").write_text(ep_nfo(), encoding="utf-8")
        (base / "Season 01" / "示例番 - S01E01.sources.json").write_text(
            json.dumps(sources_obj(), ensure_ascii=False), encoding="utf-8")
        (self.root / CAT).write_bytes(catalog_bytes([work()]))
        git(self.root, "add", "-A")
        git(self.root, "commit", "-qm", "initial")

    def close(self):
        self.temp.cleanup()
        self.out.cleanup()

    def write(self, files):
        for name, data in files.items():
            dest = self.root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data if isinstance(data, bytes) else data.encode())

    def stage(self, *names):
        git(self.root, "add", "--", *names)


def run_verify(repo, paths):
    repo.paths_file.write_bytes(b"".join(p.encode() + b"\0" for p in sorted(paths)))
    old = os.getcwd()
    os.chdir(repo.root)
    buf = io.StringIO()
    try:
        with patch.object(sys, "argv", ["verify_sync.py", "--paths-file", str(repo.paths_file)]), \
                contextlib.redirect_stdout(buf):
            V.main()
    finally:
        os.chdir(old)
    return buf.getvalue()


class VerifySyncTests(unittest.TestCase):
    def make_repo(self):
        repo = Repo()
        self.addCleanup(repo.close)
        return repo

    def assertVerifyFails(self, repo, paths, pattern):
        with self.assertRaisesRegex(ValueError, pattern):
            run_verify(repo, paths)

    # --- happy paths -------------------------------------------------------
    def test_valid_staged_episode_and_assets_pass(self):
        repo = self.make_repo()
        sources = sources_obj(1, 2, sources=[
            {"source": "mikan_cn", "release_title": "A", "magnet": "magnet:?xt=urn:btih:" + "a" * 40,
             "torrent_url": ""},
            {"source": "dmhy", "release_title": "B", "magnet": "",
             "torrent_url": "http://example.org/b.torrent"},
        ])
        files = episode_files(1, 2, sources=sources)
        files[WORK_PATH + "/cast.json"] = json.dumps(
            {"source": "bangumi", "subject_id": 123, "actors": []}).encode()
        files["cast/9.webp"] = WEBP_BYTES
        repo.write(files)
        repo.stage(*files)
        out = run_verify(repo, files.keys())
        self.assertIn(f"Verified {len(files)} staged files", out)
        self.assertIn("catalog preservation checks passed", out)

    def test_legacy_feed_danmaku_sidecar_passes(self):
        repo = self.make_repo()
        files = episode_files(1, 2, danmaku=danmaku_feed(1, 2))
        repo.write(files)
        repo.stage(*files)
        out = run_verify(repo, files.keys())
        self.assertIn("catalog preservation checks passed", out)

    # --- staged path / content invariants ---------------------------------
    def test_missing_staged_path_in_paths_file_fails(self):
        repo = self.make_repo()
        files = episode_files(1, 2)
        repo.write(files)
        repo.stage(*files)
        self.assertVerifyFails(repo, list(files)[:-1], r"staged path mismatch: missing=0 extra=1")

    def test_extra_path_in_paths_file_fails(self):
        repo = self.make_repo()
        files = episode_files(1, 2)
        repo.write(files)
        repo.stage(*files)
        self.assertVerifyFails(repo, list(files) + ["not-staged.txt"],
                               r"staged path mismatch: missing=1 extra=0")

    def test_untracked_file_in_paths_file_fails(self):
        repo = self.make_repo()
        repo.write({"new.txt": "x"})
        self.assertVerifyFails(repo, ["new.txt"], r"staged path mismatch")

    def test_worktree_edit_after_staging_fails_content_check(self):
        repo = self.make_repo()
        files = episode_files(1, 2)
        repo.write(files)
        repo.stage(*files)
        name = next(n for n in files if n.endswith(".nfo"))
        (repo.root / name).write_text("<episodedetails><title>改</title></episodedetails>")
        self.assertVerifyFails(repo, files.keys(), "staged content mismatch")

    def test_symlink_sidecar_is_rejected(self):
        repo = self.make_repo()
        files = episode_files(1, 2)
        name = f"{WORK_PATH}/Season 01/示例番 - S01E02.sources.json"
        target = repo.root / "real-sources.json"
        target.write_bytes(files.pop(name))
        dest = repo.root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.symlink_to(target)
        repo.stage(name)
        self.assertVerifyFails(repo, [name], "staged content mismatch")

    # --- deletions and curated sources ------------------------------------
    def test_deleting_tracked_file_is_forbidden(self):
        repo = self.make_repo()
        name = f"{WORK_PATH}/Season 01/示例番 - S01E01.sources.json"
        git(repo.root, "rm", "-q", "--", name)
        self.assertVerifyFails(repo, [name], "automatic deletion is forbidden")

    def test_modifying_curated_sources_is_forbidden(self):
        repo = self.make_repo()
        name = f"{WORK_PATH}/Season 01/示例番 - S01E01.sources.json"
        obj = sources_obj()
        obj["sources"][0]["release_title"] = "人工修订"
        (repo.root / name).write_text(json.dumps(obj, ensure_ascii=False))
        repo.stage(name)
        self.assertVerifyFails(repo, [name], "automatic replacement of curated sources is forbidden")

    def test_renaming_curated_sources_is_forbidden(self):
        repo = self.make_repo()
        old = f"{WORK_PATH}/Season 01/示例番 - S01E01.sources.json"
        new = f"{WORK_PATH}/Season 01/示例番 改名 - S01E01.sources.json"
        git(repo.root, "mv", old, new)
        self.assertVerifyFails(repo, [old, new], "automatic deletion is forbidden")

    # --- danmaku sidecar format ------------------------------------------
    def test_invalid_bilibili_danmaku_sidecars_are_rejected(self):
        def variant(mutator):
            obj = json.loads(json.dumps(danmaku_bili(1, 2)))
            mutator(obj)
            return obj

        cases = [
            ("wrong schema", variant(lambda o: o.update(schema=2))),
            ("missing work id", variant(lambda o: o.pop("work_id"))),
            ("wrong season field", variant(lambda o: o.update(season=2))),
            ("wrong episode field", variant(lambda o: o.update(episode=3))),
            ("string season", variant(lambda o: o.update(season="1"))),
            ("xml data not string", variant(lambda o: o.update(data={"comments": []}))),
            ("unknown format", variant(lambda o: o.update(format="srt"))),
            ("missing license", variant(lambda o: o["source"].update(license=""))),
            ("missing source", variant(lambda o: o.pop("source"))),
            ("non-object sidecar", [1, 2, 3]),
        ]
        for label, bad in cases:
            with self.subTest(label=label):
                repo = self.make_repo()
                files = episode_files(1, 2, danmaku=bad)
                repo.write(files)
                repo.stage(*files)
                self.assertVerifyFails(repo, files.keys(), "danmaku")

    def test_invalid_legacy_feed_danmaku_is_rejected(self):
        cases = [
            ("episode season mismatch", {"episode": {"season": 2, "episode": 2, "format": "json",
                                                     "data": []}}),
            ("json payload not container", {"episode": {"season": 1, "episode": 2, "format": "json",
                                                        "data": "text"}}),
            ("missing episode", {"episode": {"season": 1, "episode": 2, "format": "json",
                                             "data": []}, "work_id": ""}),
        ]
        for label, override in cases:
            with self.subTest(label=label):
                repo = self.make_repo()
                bad = danmaku_feed(1, 2)
                bad.update(override)
                files = episode_files(1, 2, danmaku=bad)
                repo.write(files)
                repo.stage(*files)
                self.assertVerifyFails(repo, files.keys(), "danmaku")

    def test_malformed_danmaku_xml_is_rejected(self):
        repo = self.make_repo()
        files = episode_files(1, 2, danmaku=danmaku_bili(1, 2, data="<i><d>oops"))
        repo.write(files)
        repo.stage(*files)
        with self.assertRaises(ET.ParseError):
            run_verify(repo, files.keys())

    def test_danmaku_filename_season_mismatch_is_rejected(self):
        repo = self.make_repo()
        files = episode_files(1, 2)
        old = f"{WORK_PATH}/Season 01/示例番 - S01E02.danmaku.json"
        new = f"{WORK_PATH}/Season 01/示例番 - S02E02.danmaku.json"
        files[new] = files.pop(old)
        repo.write(files)
        repo.stage(*files)
        self.assertVerifyFails(repo, files.keys(), "invalid danmaku sidecar")

    # --- sources sidecar format ------------------------------------------
    def test_invalid_sources_sidecars_are_rejected(self):
        one = sources_obj()["sources"][0]
        cases = [
            ("wrong schema", {"schema": 2}, "invalid episode sources"),
            ("wrong season", {"season": 3}, "invalid episode sources"),
            ("wrong episode", {"episode": 5}, "invalid episode sources"),
            ("default index not zero", {"default_index": 1}, "invalid episode sources"),
            ("empty sources", {"sources": []}, "invalid episode sources"),
            ("too many sources", {"sources": [one, one, one, one]}, "invalid episode sources"),
            ("sources not list", {"sources": "ab"}, "invalid episode sources"),
            ("source not object", {"sources": ["magnet:?xt=urn:btih:" + "b" * 40]},
             "invalid episode sources"),
            ("missing url", {"sources": [{"source": "mikan_cn", "release_title": "t"}]},
             "invalid source URL"),
            ("bad url", {"sources": [{"magnet": "ftp://example.org/a"}]}, "invalid source URL"),
            ("non-object sidecar", None, "invalid episode sources"),
        ]
        for label, override, pattern in cases:
            with self.subTest(label=label):
                repo = self.make_repo()
                if override is None:
                    bad = [{"schema": 1}]
                else:
                    bad = sources_obj(1, 2)
                    bad.update(override)
                files = episode_files(1, 2, sources=bad)
                repo.write(files)
                repo.stage(*files)
                self.assertVerifyFails(repo, files.keys(), pattern)

    def test_sources_filename_season_mismatch_is_rejected(self):
        repo = self.make_repo()
        files = episode_files(1, 2)
        old = f"{WORK_PATH}/Season 01/示例番 - S01E02.sources.json"
        new = f"{WORK_PATH}/Season 01/示例番 - S02E02.sources.json"
        files[new] = files.pop(old)
        repo.write(files)
        repo.stage(*files)
        self.assertVerifyFails(repo, files.keys(), "invalid episode sources")

    # --- stream and nfo payloads -----------------------------------------
    def test_invalid_stream_url_is_rejected(self):
        repo = self.make_repo()
        files = episode_files(1, 2)
        files[f"{WORK_PATH}/Season 01/示例番 - S01E02.strm"] = b"http://example.org/not-placeholder\n"
        repo.write(files)
        repo.stage(*files)
        self.assertVerifyFails(repo, files.keys(), "invalid stream")

    def test_malformed_episode_nfo_is_rejected(self):
        repo = self.make_repo()
        files = episode_files(1, 2)
        files[f"{WORK_PATH}/Season 01/示例番 - S01E02.nfo"] = b"<episodedetails><title>oops"
        repo.write(files)
        repo.stage(*files)
        with self.assertRaises(ET.ParseError):
            run_verify(repo, files.keys())

    # --- cast sidecar and images -----------------------------------------
    def test_cast_sidecar_with_existing_image_passes(self):
        repo = self.make_repo()
        repo.write({"cast/9.webp": WEBP_BYTES})
        repo.stage("cast/9.webp")
        git(repo.root, "commit", "-qm", "cast image")
        files = {WORK_PATH + "/cast.json": json.dumps(cast_obj(), ensure_ascii=False).encode()}
        repo.write(files)
        repo.stage(*files)
        out = run_verify(repo, files.keys())
        self.assertIn("catalog preservation checks passed", out)

    def test_cast_sidecar_with_new_image_passes(self):
        repo = self.make_repo()
        files = {WORK_PATH + "/cast.json": json.dumps(cast_obj(), ensure_ascii=False).encode(),
                 "cast/9.webp": WEBP_BYTES}
        repo.write(files)
        repo.stage(*files)
        out = run_verify(repo, files.keys())
        self.assertIn("catalog preservation checks passed", out)

    def test_invalid_cast_sidecars_are_rejected(self):
        cases = [
            ("non-object", [1, 2], "invalid cast sidecar"),
            ("wrong source", cast_obj(source="tmdb"), "invalid cast sidecar"),
            ("missing actors", {"source": "bangumi", "subject_id": 123}, "invalid cast sidecar"),
            ("string subject id", cast_obj(subject_id="123"), "invalid cast sidecar"),
            ("actor not object", cast_obj(actors=["声优A"]), "invalid cast actor"),
            ("empty actor name", cast_obj(actors=[{"name": " ", "role": "r", "image": ""}]),
             "invalid cast actor"),
            ("actor role not string", cast_obj(actors=[{"name": "A", "role": 1, "image": ""}]),
             "invalid cast actor"),
            ("actor image not string", cast_obj(actors=[{"name": "A", "role": "r", "image": None}]),
             "invalid cast actor"),
            ("bad image url", cast_obj(actors=[{"name": "A", "role": "r",
                                               "image": "https://example.org/a.jpg"}]),
             "invalid cast image reference"),
            ("image url without webp", cast_obj(actors=[{"name": "A", "role": "r",
                                                         "image": "/api/img?path=cast%2F9.jpg"}]),
             "invalid cast image reference"),
        ]
        for label, bad, pattern in cases:
            with self.subTest(label=label):
                repo = self.make_repo()
                files = {WORK_PATH + "/cast.json": json.dumps(bad, ensure_ascii=False).encode()}
                repo.write(files)
                repo.stage(*files)
                self.assertVerifyFails(repo, files.keys(), pattern)

    def test_cast_sidecar_referencing_missing_image_is_rejected(self):
        repo = self.make_repo()
        files = {WORK_PATH + "/cast.json": json.dumps(cast_obj(), ensure_ascii=False).encode()}
        repo.write(files)
        repo.stage(*files)
        self.assertVerifyFails(repo, files.keys(), r"missing cast image: cast/9\.webp")

    def test_cast_sidecar_referencing_unstaged_image_is_rejected(self):
        repo = self.make_repo()
        repo.write({"cast/9.webp": WEBP_BYTES})
        files = {WORK_PATH + "/cast.json": json.dumps(cast_obj(), ensure_ascii=False).encode()}
        repo.write(files)
        repo.stage(*files)
        self.assertVerifyFails(repo, files.keys(), r"missing cast image: cast/9\.webp")

    def test_invalid_cast_images_are_rejected(self):
        cases = [
            ("not riff", b"\xff\xd8\xff\xe0" + b"\0" * 200),
            ("riff but not webp", b"RIFF" + (200).to_bytes(4, "little") + b"WAVE" + b"\0" * 200),
        ]
        for label, bad in cases:
            with self.subTest(label=label):
                repo = self.make_repo()
                files = {"cast/9.webp": bad}
                repo.write(files)
                repo.stage(*files)
                self.assertVerifyFails(repo, files.keys(), "invalid cast image")

    # --- catalog preservation --------------------------------------------
    def test_catalog_new_episode_with_files_passes(self):
        repo = self.make_repo()
        files = episode_files(1, 2)
        files[CAT] = catalog_bytes([work(episodes=[dict(EP1), dict(EP2)])])
        repo.write(files)
        repo.stage(*files)
        out = run_verify(repo, files.keys())
        self.assertIn("catalog preservation checks passed", out)

    def test_catalog_new_work_with_tvshow_nfo_passes(self):
        repo = self.make_repo()
        new_path = "动漫/2026年-春季番/新番 (2026)"
        new_work = work(wid="work2", path=new_path, episodes=[])
        files = {CAT: catalog_bytes([work(), new_work]),
                 new_path + "/tvshow.nfo": "<tvshow><title>新番</title></tvshow>"}
        repo.write(files)
        repo.stage(*files)
        out = run_verify(repo, files.keys())
        self.assertIn("catalog preservation checks passed", out)

    def test_catalog_curated_work_field_change_is_rejected(self):
        repo = self.make_repo()
        changed = work()
        changed["title"] = "被篡改的标题"
        repo.write({CAT: catalog_bytes([changed])})
        repo.stage(CAT)
        self.assertVerifyFails(repo, [CAT], "changed curated work field")

    def test_catalog_removed_work_is_rejected(self):
        repo = self.make_repo()
        repo.write({CAT: catalog_bytes([])})
        repo.stage(CAT)
        self.assertVerifyFails(repo, [CAT], "removed work")

    def test_catalog_changed_or_removed_curated_episode_is_rejected(self):
        cases = [
            ("changed episode", [{"ep": 1, "name": "被篡改", "plot": "简介", "rating": "",
                                  "aired": "2026-04-01"}]),
            ("removed episode", []),
        ]
        for label, episodes in cases:
            with self.subTest(label=label):
                repo = self.make_repo()
                repo.write({CAT: catalog_bytes([work(episodes=episodes)])})
                repo.stage(CAT)
                self.assertVerifyFails(repo, [CAT], "changed curated episode")

    def test_catalog_new_episode_without_files_is_rejected(self):
        repo = self.make_repo()
        repo.write({CAT: catalog_bytes([work(episodes=[dict(EP1), dict(EP2)])])})
        repo.stage(CAT)
        self.assertVerifyFails(repo, [CAT], "missing or ambiguous episode files")

    def test_catalog_new_episode_missing_nfo_is_rejected(self):
        repo = self.make_repo()
        files = {CAT: catalog_bytes([work(episodes=[dict(EP1), dict(EP2)])]),
                 f"{WORK_PATH}/Season 01/示例番 - S01E02.strm": strm(1, 2).encode()}
        repo.write(files)
        repo.stage(*files)
        self.assertVerifyFails(repo, files.keys(), "missing or ambiguous episode files")

    def test_catalog_ambiguous_streams_are_rejected(self):
        repo = self.make_repo()
        files = {CAT: catalog_bytes([work(episodes=[dict(EP1), dict(EP2)])]),
                 f"{WORK_PATH}/Season 01/示例番 - S01E02.strm": strm(1, 2).encode(),
                 f"{WORK_PATH}/Season 01/示例番 二版 - S01E02.strm": strm(1, 2).encode(),
                 f"{WORK_PATH}/Season 01/示例番 - S01E02.nfo": ep_nfo(2).encode()}
        repo.write(files)
        repo.stage(*files)
        self.assertVerifyFails(repo, files.keys(), "missing or ambiguous episode files")

    def test_catalog_new_work_without_tvshow_nfo_is_rejected(self):
        repo = self.make_repo()
        new_work = work(wid="work2", path="动漫/2026年-春季番/新番 (2026)", episodes=[])
        repo.write({CAT: catalog_bytes([work(), new_work])})
        repo.stage(CAT)
        self.assertVerifyFails(repo, [CAT], "missing show NFO")

    def test_catalog_validator_rejects_inconsistent_catalogs(self):
        base = json.loads(gzip.decompress(catalog_bytes([work()])))
        with self.assertRaisesRegex(ValueError, "catalog count mismatch"):
            V.catalog(gzip.compress(json.dumps(dict(base, count=2)).encode()))
        dup_id = dict(base, count=2, works=[work(), work(path="动漫/另一部 (2026)")])
        with self.assertRaisesRegex(ValueError, "duplicate work ID or path"):
            V.catalog(gzip.compress(json.dumps(dup_id).encode()))
        dup_path = dict(base, count=2, works=[work(), work(wid="work2")])
        with self.assertRaisesRegex(ValueError, "duplicate work ID or path"):
            V.catalog(gzip.compress(json.dumps(dup_path).encode()))
        dup_ep = dict(base, count=1, works=[work(episodes=[{"ep": 1}, {"ep": 1}])])
        with self.assertRaisesRegex(ValueError, "duplicate episode"):
            V.catalog(gzip.compress(json.dumps(dup_ep).encode()))


if __name__ == "__main__":
    unittest.main()
