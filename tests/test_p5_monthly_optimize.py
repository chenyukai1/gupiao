# -*- coding: utf-8 -*-
import unittest

from ashare_quant.research.p5_monthly_optimize import (
    build_candidates,
    monthly_returns,
    score_candidate,
)


class MonthlyReturnsTest(unittest.TestCase):
    def test_monthly_returns_uses_prior_month_end_as_next_month_start(self):
        rows = monthly_returns(
            [
                ("2026-01-02", 10000.0),
                ("2026-01-30", 11000.0),
                ("2026-02-02", 10800.0),
                ("2026-02-27", 12100.0),
            ],
            10000.0,
        )

        self.assertEqual([r["month"] for r in rows], ["2026-01", "2026-02"])
        self.assertAlmostEqual(rows[0]["return_pct"], 10.0)
        self.assertAlmostEqual(rows[1]["return_pct"], 10.0)


class CandidateScoreTest(unittest.TestCase):
    def test_score_prefers_more_target_months_under_drawdown_limit(self):
        better = score_candidate([11.0, 10.5, -2.0], -14.0, 10.0, 15.0)
        weaker = score_candidate([12.0, 9.0, 8.0], -10.0, 10.0, 15.0)

        self.assertTrue(better["eligible"])
        self.assertGreater(better["sort_key"], weaker["sort_key"])

    def test_score_rejects_candidate_beyond_drawdown_limit(self):
        score = score_candidate([15.0, 12.0, 11.0], -15.01, 10.0, 15.0)

        self.assertFalse(score["eligible"])


class CandidateGridTest(unittest.TestCase):
    def test_grid_has_72_unique_candidates(self):
        candidates = build_candidates()

        self.assertEqual(len(candidates), 72)
        keys = {
            (
                c["max_positions"],
                c["position_fraction"],
                c["market_exit"],
                c["market_ma_window"],
                c["adaptive_rebalance_max_weeks"],
            )
            for c in candidates
        }
        self.assertEqual(len(keys), 72)


if __name__ == "__main__":
    unittest.main()
