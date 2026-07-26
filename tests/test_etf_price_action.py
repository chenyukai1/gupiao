# -*- coding: utf-8 -*-
import unittest

from ashare_quant.strategies import etf_price_action as pa


def trend_bar(count=80, direction=1):
    closes = [100 + direction * i for i in range(count)]
    opens = [c - 0.6 * direction for c in closes]
    highs = [max(o, c) + 0.2 for o, c in zip(opens, closes)]
    lows = [min(o, c) - 0.2 for o, c in zip(opens, closes)]
    return {
        "opens": opens,
        "highs": highs,
        "lows": lows,
        "closes": closes,
    }


class PriceActionTest(unittest.TestCase):
    def test_uptrend_passes_strict_entry(self):
        bar = trend_bar(direction=1)
        result = pa.analyze(bar, len(bar["closes"]) - 1)
        self.assertEqual(result["direction"], "bullish")
        self.assertEqual(result["always_in"], "long")
        self.assertEqual(result["bar_type"], "trend_bull")
        self.assertTrue(pa.entry_ok(result, "strict"))

    def test_downtrend_is_rejected(self):
        bar = trend_bar(direction=-1)
        result = pa.analyze(bar, len(bar["closes"]) - 1)
        self.assertEqual(result["direction"], "bearish")
        self.assertIn(result["always_in"], ("short", "weak_short"))
        self.assertFalse(pa.entry_ok(result, "direction"))

    def test_future_bars_do_not_change_historical_result(self):
        full = trend_bar(count=80, direction=1)
        prefix = {key: values[:60] for key, values in full.items()}
        before = pa.analyze(prefix, 59)
        after = pa.analyze(full, 59)
        self.assertEqual(before, after)

    def test_insufficient_history_returns_none(self):
        bar = trend_bar(count=30, direction=1)
        self.assertIsNone(pa.analyze(bar, 29))


if __name__ == "__main__":
    unittest.main()
