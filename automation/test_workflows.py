import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"


class WorkflowTests(unittest.TestCase):
    def test_split_layout_workflows_use_submodules_and_sync_tool(self):
        for name in ("airing-refresh.yml", "collaboration.yml"):
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            self.assertIn("submodules: recursive", text, name)
            self.assertIn("META_SYNC_TOKEN", text, name)
            self.assertIn("tools/run_metadata_sync.py", text, name)

    def test_metadata_image_workflow_exists(self):
        text = (WORKFLOWS / "meta-image.yml").read_text(encoding="utf-8")
        self.assertIn("prepare_meta_layers.py", text)
        self.assertIn("${{ github.repository_owner }}", text)
        self.assertIn("ghcr.io/${{ github.repository_owner }}/anifin-meta:latest", text)


if __name__ == "__main__":
    unittest.main()
