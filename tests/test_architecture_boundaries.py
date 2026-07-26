import ast
import unittest
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = REPOSITORY_ROOT / "src" / "ashare_quant"


def package_imports(path):
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    imports = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module)
    return imports


class ArchitectureBoundaryTest(unittest.TestCase):
    def test_repository_root_contains_no_python_modules(self):
        root_modules = sorted(path.name for path in REPOSITORY_ROOT.glob("*.py"))

        self.assertEqual(root_modules, [])

    def test_core_does_not_depend_on_outer_layers(self):
        forbidden = (
            "ashare_quant.data",
            "ashare_quant.strategies",
            "ashare_quant.backtesting",
            "ashare_quant.portfolios",
            "ashare_quant.research",
            "ashare_quant.web",
        )
        for path in (PACKAGE_ROOT / "core").glob("*.py"):
            with self.subTest(path=path.name):
                imports = package_imports(path)
                self.assertFalse(any(name.startswith(forbidden) for name in imports))

    def test_data_does_not_depend_on_strategy_or_application_layers(self):
        forbidden = (
            "ashare_quant.strategies",
            "ashare_quant.backtesting",
            "ashare_quant.portfolios",
            "ashare_quant.research",
            "ashare_quant.web",
        )
        for path in (PACKAGE_ROOT / "data").glob("*.py"):
            with self.subTest(path=path.name):
                imports = package_imports(path)
                self.assertFalse(any(name.startswith(forbidden) for name in imports))

    def test_strategy_rules_do_not_depend_on_execution_layers(self):
        forbidden = (
            "ashare_quant.data",
            "ashare_quant.backtesting",
            "ashare_quant.portfolios",
            "ashare_quant.research",
            "ashare_quant.reporting",
            "ashare_quant.web",
        )
        for path in (PACKAGE_ROOT / "strategies").glob("*.py"):
            with self.subTest(path=path.name):
                imports = package_imports(path)
                self.assertFalse(any(name.startswith(forbidden) for name in imports))

    def test_production_code_never_imports_research_modules(self):
        for path in PACKAGE_ROOT.rglob("*.py"):
            if "research" in path.parts:
                continue
            with self.subTest(path=str(path.relative_to(PACKAGE_ROOT))):
                imports = package_imports(path)
                self.assertFalse(any(name.startswith("ashare_quant.research") for name in imports))

    def test_package_never_imports_removed_flat_modules(self):
        removed_flat_names = {
            "backtest",
            "p5_backtest",
            "shadow_portfolio",
            "multi_strategy",
            "strategy_p5",
            "strategy_factors",
            "techlib",
            "trading_rules",
            "tickflow_fetch",
        }
        for path in PACKAGE_ROOT.rglob("*.py"):
            with self.subTest(path=str(path.relative_to(PACKAGE_ROOT))):
                imports = package_imports(path)
                self.assertFalse(imports & removed_flat_names)


if __name__ == "__main__":
    unittest.main()
