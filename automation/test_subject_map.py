import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import subject_map as SM
import sync_cast as SC
import sync_danmaku as DM


def _work(wid, tmdb=None, seasons=None, path=None):
    work = {"id": wid, "title": wid, "path": path or f"动漫/{wid}",
            "seasons": seasons if seasons is not None else [{"season": 1, "episodes": [{"ep": 1}]}]}
    if tmdb is not None:
        work["tmdb"] = tmdb
    return work


class SubjectMapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "automation").mkdir()
        SM._CACHE.clear()

    def tearDown(self):
        SM._CACHE.clear()
        self.temp.cleanup()

    def write_catalog(self, works):
        (self.root / "catalog.json.gz").write_bytes(gzip.compress(
            json.dumps({"count": len(works), "works": works}, ensure_ascii=False).encode()))

    def write_index(self, index, tmdb_ids=None):
        (self.root / "bangumi_tmdb.json").write_text(json.dumps(index), encoding="utf-8")
        if tmdb_ids is not None:
            (self.root / "tmdb_ids.json").write_text(json.dumps(tmdb_ids), encoding="utf-8")

    def write_state(self, subjects):
        (self.root / "automation" / "bangumi-state.json").write_text(
            json.dumps({"subjects": subjects}))

    def test_unique_mapping_resolves_work_without_curated_id(self):
        works = [_work("w1", tmdb="1001")]
        index = {"500": {"targets": [{"type": "tv", "id": 1001, "season": 1}]}}
        self.write_catalog(works)
        self.write_index(index)
        self.write_state({})
        self.assertEqual(DM.subject_ids(self.root, {"works": works}), {"w1": "500"})

    def test_ambiguous_mapping_is_skipped(self):
        works = [_work("w1", tmdb="1001")]
        index = {"500": {"targets": [{"type": "tv", "id": 1001, "season": 1}]},
                 "501": {"targets": [{"type": "tv", "id": 1001, "season": 2}]}}
        self.write_catalog(works)
        self.write_index(index)
        self.write_state({})
        self.assertEqual(DM.subject_ids(self.root, {"works": works}), {})

    def test_curated_id_is_never_overridden_by_mapping(self):
        works = [_work("w1", tmdb="1001")]
        index = {"500": {"targets": [{"type": "tv", "id": 1001, "season": 1}]}}
        self.write_catalog(works)
        self.write_index(index)
        self.write_state({"777": {"work_id": "w1"}})
        self.assertEqual(DM.subject_ids(self.root, {"works": works}), {"w1": "777"})

    def test_multi_season_and_season_mismatch_are_skipped(self):
        works = [_work("multi", tmdb="1002", seasons=[
                     {"season": 1, "episodes": [{"ep": 1}]},
                     {"season": 2, "episodes": [{"ep": 1}]}]),
                 _work("badseason", tmdb="1003", seasons=[{"season": 2, "episodes": [{"ep": 1}]}])]
        index = {"500": {"targets": [{"type": "tv", "id": 1002, "season": 1}]},
                 "501": {"targets": [{"type": "tv", "id": 1003, "season": 1}]}}
        self.write_catalog(works)
        self.write_index(index)
        self.write_state({})
        self.assertEqual(DM.subject_ids(self.root, {"works": works}), {})

    def test_tmdb_ids_fallback_and_missing_index(self):
        works = [_work("w1")]
        index = {"500": {"targets": [{"type": "movie", "id": 2002}]}}
        self.write_catalog(works)
        self.write_state({})
        self.assertEqual(DM.subject_ids(self.root, {"works": works}), {})
        self.write_index(index, tmdb_ids={"w1": {"tmdb": "2002", "source": "existing"}})
        self.assertEqual(DM.subject_ids(self.root, {"works": works}), {"w1": "500"})

    def test_subject_id_for_tmdb_requires_unique_season_compatible_match(self):
        index = {
            "500": {"targets": [{"type": "tv", "id": 1001, "season": 1}]},
            "501": {"targets": [{"type": "movie", "id": 2002}]},
            "502": {"targets": [{"type": "tv", "id": 3003, "season": 1}]},
            "503": {"targets": [{"type": "tv", "id": 3003, "season": 2}]},
        }
        self.write_index(index)
        self.assertEqual(SM.subject_id_for_tmdb(self.root, "1001", 1), "500")
        self.assertEqual(SM.subject_id_for_tmdb(self.root, "1001", 2), "")
        self.assertEqual(SM.subject_id_for_tmdb(self.root, "2002"), "501")
        self.assertEqual(SM.subject_id_for_tmdb(self.root, "3003", 1), "")
        self.assertEqual(SM.subject_id_for_tmdb(self.root, "9999"), "")

    def test_plan_cast_uses_mapping_fallback(self):
        works = [_work("w1", tmdb="1001", path="动漫/w1")]
        self.write_catalog(works)
        self.write_index({"500": {"targets": [{"type": "tv", "id": 1001, "season": 1}]}})
        self.write_state({})
        fake_image = SimpleNamespace(open=lambda bio: SimpleNamespace(
            convert=lambda *_: SimpleNamespace(
                size=(1, 1), thumbnail=lambda *a: None,
                save=lambda buf, fmt, quality=86: buf.write(b"WEBP"))))
        with patch.dict(sys.modules, {"PIL": SimpleNamespace(Image=fake_image)}):
            writes = SC.plan_cast(
                self.root, 1000, 30,
                chars_fn=lambda sid: [{"type": 1, "name": "角色",
                                       "actors": [{"id": 9, "name": "声优"}]}],
                img_fn=lambda url: b"X" * 500)
        self.assertIn("动漫/w1/cast.json", writes)
        obj = json.loads(writes["动漫/w1/cast.json"])
        self.assertEqual(obj["subject_id"], 500)


if __name__ == "__main__":
    unittest.main()
