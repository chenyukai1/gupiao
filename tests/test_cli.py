import importlib
import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from ashare_quant.__main__ import COMMANDS, NO_ARGUMENT_COMMANDS, main


class UnifiedCliTest(unittest.TestCase):
    def test_supported_commands_are_registered(self):
        expected = {
            "web",
            "update-db",
            "fetch-all",
            "fetch-fundamentals",
            "update-etf",
            "backfill",
            "screen",
            "backtest",
            "p5-backtest",
            "personal-backtest",
            "etf-backtest",
            "sector-backtest",
            "momentum-backtest",
            "theme-backtest",
            "p5-loss-analysis",
            "p5-monthly-check",
            "p5-monthly-optimize",
            "p5-small-capital",
            "p6-research",
        }

        self.assertEqual(set(COMMANDS), expected)

    def test_all_declared_commands_expose_main(self):
        for command, (module_name, _) in COMMANDS.items():
            with self.subTest(command=command):
                module = importlib.import_module(module_name)
                self.assertTrue(callable(getattr(module, "main", None)))

    def test_no_argument_command_help_has_no_startup_side_effect(self):
        for command in NO_ARGUMENT_COMMANDS:
            with self.subTest(command=command):
                output = io.StringIO()
                with patch("ashare_quant.__main__.importlib.import_module") as import_module:
                    with redirect_stdout(output):
                        code = main([command, "--help"])

                self.assertEqual(code, 0)
                self.assertIn(f"python -m ashare_quant {command}", output.getvalue())
                import_module.assert_not_called()


if __name__ == "__main__":
    unittest.main()
