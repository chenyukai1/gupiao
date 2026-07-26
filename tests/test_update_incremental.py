"""增量更新辅助逻辑单元测试 (无网络)。"""

import datetime
import unittest

from ashare_quant.data.update_db import incremental_bar_count, mode_last_date
from ashare_quant.data.update_etf_db import next_day_ymd


class TestKlineIncrementalHelpers(unittest.TestCase):
    def test_mode_last_date_picks_majority_not_oldest(self):
        last_map = {f"c{i}": "2026-07-21" for i in range(100)}
        last_map.update({f"old{i}": "2020-01-02" for i in range(5)})
        last_map["ahead"] = "2026-07-22"
        mode, ranked = mode_last_date(last_map)
        self.assertEqual(mode, "2026-07-21")
        self.assertEqual(ranked[0][1], 100)

    def test_mode_empty(self):
        mode, ranked = mode_last_date({})
        self.assertIsNone(mode)
        self.assertEqual(ranked, [])

    def test_incremental_bar_count_short_gap(self):
        # 差 1 个日历日应给小窗口, 远小于全历史 10000
        n = incremental_bar_count("2026-07-21", "2026-07-22")
        self.assertGreaterEqual(n, 15)
        self.assertLessEqual(n, 40)

    def test_incremental_bar_count_month_capped(self):
        n = incremental_bar_count("2026-01-01", "2026-07-22")
        self.assertLessEqual(n, 120)


class TestEtfIncrementalHelpers(unittest.TestCase):
    def test_next_day_ymd_dash(self):
        self.assertEqual(next_day_ymd("2026-07-21"), "20260722")

    def test_next_day_ymd_compact(self):
        self.assertEqual(next_day_ymd("20260721"), "20260722")

    def test_next_day_cross_month(self):
        self.assertEqual(next_day_ymd("2026-06-30"), "20260701")


if __name__ == "__main__":
    unittest.main()
