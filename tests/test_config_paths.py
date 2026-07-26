import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ashare_quant.config.paths import resolve_paths


class ProjectPathsTest(unittest.TestCase):
    def test_default_paths_are_rooted_at_repository(self):
        paths = resolve_paths({})

        self.assertEqual(paths.project_root, Path(__file__).resolve().parents[1])
        self.assertEqual(paths.database, paths.project_root / "a_stock.db")
        self.assertEqual(paths.reports, paths.project_root / "reports")
        self.assertEqual(paths.p5_settings, paths.project_root / "p5_settings.json")
        self.assertEqual(paths.auth_config, paths.project_root / "auth_config.json")

    def test_environment_can_override_runtime_locations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            env = {
                "ASHARE_QUANT_ROOT": str(root),
                "ASHARE_QUANT_DB": "runtime/market.db",
                "ASHARE_QUANT_REPORTS": "output",
                "ASHARE_QUANT_P5_SETTINGS": "config/p5.json",
                "ASHARE_QUANT_AUTH_CONFIG": "config/auth.json",
            }

            paths = resolve_paths(env)

            self.assertEqual(paths.project_root, root)
            self.assertEqual(paths.database, root / "runtime" / "market.db")
            self.assertEqual(paths.reports, root / "output")
            self.assertEqual(paths.p5_settings, root / "config" / "p5.json")
            self.assertEqual(paths.auth_config, root / "config" / "auth.json")

    def test_absolute_override_is_not_rebased(self):
        absolute = Path(os.environ.get("SystemRoot", "C:/Windows")) / "market.db"

        paths = resolve_paths({"ASHARE_QUANT_DB": str(absolute)})

        self.assertEqual(paths.database, absolute.resolve())


if __name__ == "__main__":
    unittest.main()

