import unittest
from sync_platforms import build, platforms_for


class PlatformSyncTests(unittest.TestCase):
    def test_title_fallback_rejects_conflicting_provider_id(self):
        data = {"siteMeta": {"p": {"type": "onair", "urlTemplate": "https://example.org/{{id}}"}},
                "items": [{"title": "Same", "sites": [{"site": "tmdb", "id": "tv/8"},
                                                       {"site": "p", "id": "wrong"}]}]}
        rejected = set()
        result = build({"works": [{"id": "a", "title": "Same", "tmdb": "7", "library": "动漫"},
                                  {"id": "b", "title": "Same", "library": "电影"}]}, data, rejected)
        self.assertEqual(result, {})
        self.assertEqual(rejected, {"a", "b"})
        from sync_platforms import retain_unmatched
        old = {"a": {"source": "bangumi-data", "license": "CC BY 4.0", "platforms": [{"url": "https://example.org"}]}}
        self.assertTrue(retain_unmatched({}, old, {"works": [{"id": "a"}]}, rejected)["a"]["needs_review"])

    def test_typed_ids_and_ambiguous_titles(self):
        data = {"siteMeta": {"p": {"type": "onair", "urlTemplate": "https://example.org/{{id}}"}},
                "items": [
                    {"title": "Same", "sites": [{"site": "tmdb", "id": "tv/7"}, {"site": "p", "id": "tv"}]},
                    {"title": "Same", "sites": [{"site": "tmdb", "id": "movie/7"}, {"site": "p", "id": "movie"}]},
                ]}
        works = [{"id": "a", "tmdb": "7", "library": "动漫"},
                 {"id": "b", "tmdb": "7", "library": "电影"},
                 {"id": "c", "title": "Same"}]
        result = build({"works": works}, data)
        self.assertEqual(result["a"]["platforms"][0]["url"], "https://example.org/tv")
        self.assertEqual(result["b"]["platforms"][0]["url"], "https://example.org/movie")
        self.assertNotIn("c", result)

    def test_reject_unsafe_templates_and_deduplicate(self):
        meta = {"bad": {"type": "onair", "urlTemplate": "javascript:{{id}}"},
                "a": {"type": "onair", "urlTemplate": "https://example.org/{{id}}"}}
        item = {"sites": [{"site": "bad", "id": "x"}, {"site": "a", "id": "x"},
                          {"site": "a", "id": "x"}]}
        self.assertEqual(len(platforms_for(item, meta)), 1)
        with self.assertRaises(ValueError):
            build({"works": []}, {"items": [], "siteMeta": {}})

    def test_unmatched_attributed_links_are_preserved(self):
        from sync_platforms import retain_unmatched
        old = {"a": {"source": "bangumi-data", "license": "CC BY 4.0", "platforms": [{"url": "https://example.org"}]},
               "gone": {"source": "bangumi-data", "license": "CC BY 4.0", "platforms": [{"url": "https://example.org"}]}}
        result = retain_unmatched({}, old, {"works": [{"id": "a"}]})
        self.assertEqual(set(result), {"a"})
