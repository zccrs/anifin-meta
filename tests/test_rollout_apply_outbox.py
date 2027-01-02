import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import rollout_apply_outbox  # noqa: E402


class RolloutApplyOutboxTests(unittest.TestCase):
    def test_configured_years_reads_gitmodules(self):
        tmp = Path(tempfile.mkdtemp(prefix="rollout-test-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / ".gitmodules").write_text(
            '[submodule "meta/2024"]\n\tpath = meta/2024\n'
            '[submodule "meta/2021"]\n\tpath = meta/2021\n'
            '[submodule "meta/common"]\n\tpath = meta/common\n',
            encoding="utf-8")
        self.assertEqual(rollout_apply_outbox.configured_years(tmp),
                         ["2021", "2024"])


if __name__ == "__main__":
    unittest.main()
