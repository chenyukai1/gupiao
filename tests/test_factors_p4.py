import unittest

from ashare_quant.strategies import factors as sf


def _base_ind(**kwargs):
    ind = {
        "ni": 5e8,
        "roe": 15,
        "gm": 30,
        "momentum_60d": 25,
        "momentum_20d": 8,
        "price": 20,
        "ma20": 19,
        "ma60": 18,
        "pe": 20,
        "pb": 2.5,
        "np_yoy": 25,
        "rev_yoy": 18,
        "ocfps": 1.2,
        "eps": 1.0,
        "vol_today": 1.1e6,
        "vol_ma5": 1.0e6,
        "amount_ma20": 30_000_000,
        "change_pct": 1.5,
        "chg_3d": 4,
        "chg_5d": 7,
        "bps": 8,
    }
    ind.update(kwargs)
    return ind


class FactorsP4Test(unittest.TestCase):
    def test_good_candidate_passes(self):
        bd = sf.p4_aggressive_breakdown(_base_ind())
        self.assertIsNotNone(bd)
        self.assertGreater(bd["total"], 15)

    def test_rejects_low_liquidity(self):
        bd = sf.p4_aggressive_breakdown(_base_ind(amount_ma20=1_000_000))
        self.assertIsNone(bd)

    def test_soft_penalizes_short_term_overheat(self):
        cool = sf.p4_aggressive_breakdown(_base_ind())
        hot = sf.p4_aggressive_breakdown(_base_ind(chg_5d=28, chg_3d=16))
        self.assertIsNotNone(cool)
        self.assertIsNotNone(hot)
        self.assertGreater(cool["total"], hot["total"])
        self.assertGreater(hot["risk"], cool["risk"])

    def test_keeps_below_ma20_for_p5_buy_filter(self):
        # 选股层不过度二次阉割; 破位MA20 交给 P5 买点
        bd = sf.p4_aggressive_breakdown(_base_ind(price=17, ma20=20, ma60=16.5))
        self.assertIsNotNone(bd)

    def test_industry_exclusion_and_st(self):
        inds = {
            "sh.600000": _base_ind(momentum_60d=30),
            "sz.000001": _base_ind(momentum_60d=28),
            "sh.600519": _base_ind(momentum_60d=40),
        }
        names = {
            "sh.600000": "浦发银行",
            "sz.000001": "平安银行",
            "sh.600519": "贵州茅台",
        }
        industries = {
            "sh.600000": "货币金融服务",
            "sz.000001": "货币金融服务",
            "sh.600519": "酒、饮料和精制茶制造业",
        }
        rows = sf.p4_aggressive_rows(inds, names, industries, top_n=10)
        self.assertEqual(rows, [])

    def test_keeps_growth_name(self):
        inds = {"sz.300750": _base_ind(momentum_60d=32, roe=18, np_yoy=40)}
        names = {"sz.300750": "宁德时代"}
        industries = {"sz.300750": "电气机械和器材制造业"}
        rows = sf.p4_aggressive_rows(inds, names, industries, top_n=5)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["代码"], "sz.300750")

    def test_filters_st_name(self):
        inds = {"sz.000001": _base_ind(momentum_60d=30)}
        names = {"sz.000001": "*ST示例"}
        industries = {"sz.000001": "计算机、通信和其他电子设备制造业"}
        rows = sf.p4_aggressive_rows(inds, names, industries, top_n=5)
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
