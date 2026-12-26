import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"


class WorkflowTests(unittest.TestCase):
    def test_sparse_checkout_includes_provenance(self):
        for name in ("airing-refresh.yml", "collaboration.yml"):
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            self.assertIn("/provenance/", text, name)

    def test_airing_refresh_adds_episode_paths_as_nul(self):
        text = (WORKFLOWS / "airing-refresh.yml").read_text(encoding="utf-8")
        self.assertIn("sync_airing_episodes.py --apply --paths-file", text)
        self.assertIn("--pathspec-file-nul", text)


if __name__ == "__main__":
    unittest.main()
