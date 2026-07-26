# -*- coding: utf-8 -*-
import unittest

from ashare_quant.backtesting.classic import DataLoader
from ashare_quant.backtesting.p5 import P5Backtester
from ashare_quant.research.p6 import build_validation_configs, research_score
from ashare_quant.strategies import p6


def make_ind(**overrides):
    row = {
        "price": 10.0,
        "ma60": 9.0,
        "vol_ma5": 3_000_000.0,
        "ni": 100.0,
        "roe": 15.0,
        "gm": 30.0,
        "ocfps": 1.2,
        "eps": 0.8,
        "np_yoy": 20.0,
        "rev_yoy": 15.0,
        "pe": 20.0,
        "pb": 2.0,
        "momentum_60d": 12.0,
        "volatility_60d": 25.0,
    }
    row.update(overrides)
    return row


class PercentileRankTest(unittest.TestCase):
    def test_rank_direction(self):
        values = {"a": 1.0, "b": 2.0, "c": 3.0}

        high = p6.percentile_ranks(values, higher_better=True)
        low = p6.percentile_ranks(values, higher_better=False)

        self.assertGreater(high["c"], high["a"])
        self.assertGreater(low["a"], low["c"])


class CandidateFilterTest(unittest.TestCase):
    def test_rejects_untradeable_or_financially_weak_stocks(self):
        indicators = {
            "sh.good": make_ind(),
            "sh.down": make_ind(price=8.0, ma60=9.0),
            "sh.cash": make_ind(ocfps=-0.1),
            "sh.illiquid": make_ind(vol_ma5=100_000.0),
            "sh.expensive_lot": make_ind(price=50.0),
            "sh.st": make_ind(),
        }
        names = {
            "sh.good": "好公司",
            "sh.down": "下跌公司",
            "sh.cash": "现金流差",
            "sh.illiquid": "流动性差",
            "sh.expensive_lot": "买不起",
            "sh.st": "*ST样本",
        }

        rows = p6.rank_candidates(
            indicators,
            names,
            {code: "行业A" for code in indicators},
            model="balanced",
            slot_budget=3_000.0,
            min_average_amount=20_000_000.0,
            max_per_industry=2,
        )

        self.assertEqual([row["代码"] for row in rows], ["sh.good"])

    def test_industry_cap_keeps_best_score(self):
        indicators = {
            "sh.a": make_ind(roe=25.0, momentum_60d=25.0, volatility_60d=18.0),
            "sh.b": make_ind(roe=12.0, momentum_60d=8.0, volatility_60d=30.0),
            "sh.c": make_ind(roe=18.0, momentum_60d=15.0, volatility_60d=22.0),
        }
        rows = p6.rank_candidates(
            indicators,
            {code: code for code in indicators},
            {"sh.a": "行业A", "sh.b": "行业A", "sh.c": "行业B"},
            model="balanced",
            max_per_industry=1,
        )

        self.assertEqual([row["代码"] for row in rows], ["sh.a", "sh.c"])


class ModelDefinitionTest(unittest.TestCase):
    def test_models_are_predeclared_and_normalized(self):
        self.assertEqual(
            set(p6.MODELS),
            {"balanced", "defensive", "quality_momentum"},
        )
        for weights in p6.MODELS.values():
            self.assertAlmostEqual(sum(weights.values()), 1.0)


class ResearchInjectionTest(unittest.TestCase):
    def test_custom_signal_provider_is_used(self):
        calls = []

        def provider(ie, dl, date, params):
            calls.append((ie, dl, date, params))
            return ([{"代码": "sh.demo"}], {"sh.demo": (True, "P6")})

        engine = P5Backtester(
            dl="dl",
            ie="ie",
            params={"x": 1},
            signal_provider=provider,
        )

        ranked, trigger = engine._signal_snapshot("2026-01-02")
        self.assertEqual(ranked[0]["代码"], "sh.demo")
        self.assertTrue(trigger["sh.demo"][0])
        self.assertEqual(calls[0][2], "2026-01-02")

    def test_cost_multiplier_scales_all_friction(self):
        normal = P5Backtester(dl=None, ie=None, cost_multiplier=1.0)
        stressed = P5Backtester(dl=None, ie=None, cost_multiplier=2.0)

        self.assertAlmostEqual(stressed.commission_rate, normal.commission_rate * 2)
        self.assertAlmostEqual(stressed.stamp_tax, normal.stamp_tax * 2)
        self.assertAlmostEqual(stressed.slippage, normal.slippage * 2)
        self.assertAlmostEqual(stressed.min_commission, normal.min_commission * 2)


class ResearchGridTest(unittest.TestCase):
    def test_validation_grid_is_predeclared_and_unique(self):
        configs = build_validation_configs("balanced")

        self.assertEqual(len(configs), 108)
        keys = {
            (
                c["model"], c["max_positions"], c["rebalance_weeks"],
                c["market_ma_window"], c["position_fraction"], c["use_stops"],
            )
            for c in configs
        }
        self.assertEqual(len(keys), 108)

    def test_research_score_prefers_cross_year_stability(self):
        stable = research_score(
            total_return=20.0,
            max_drawdown=-10.0,
            sharpe=0.8,
            monthly_rets=[2.0, 11.0, -1.0],
            yearly_rets={"2022": 5.0, "2023": 7.0},
        )
        fragile = research_score(
            total_return=60.0,
            max_drawdown=-10.0,
            sharpe=1.2,
            monthly_rets=[15.0, -5.0, 20.0],
            yearly_rets={"2022": -10.0, "2023": 80.0},
        )

        self.assertGreater(stable["sort_key"], fragile["sort_key"])

    def test_data_loader_accepts_optional_research_end_bound(self):
        loader = DataLoader("db", "2021-01-01", "2021-12-31", "2020-01-01",
                            data_end="2021-12-31")

        self.assertEqual(loader.data_end, "2021-12-31")


if __name__ == "__main__":
    unittest.main()
