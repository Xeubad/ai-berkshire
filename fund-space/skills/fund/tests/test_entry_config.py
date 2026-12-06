"""Offline regressions for configurable entry rules (strategy.json entry_rules).

All values synthetic; network modules are patched out so the suite stays offline.
"""
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / 'skills/fund')]
import fundkit.cli as cli


def mkt(sh=3350.0, cyb=2000.0):
    a = []
    if sh is not None:
        a.append({"name": "上证指数", "price": sh})
    if cyb is not None:
        a.append({"name": "创业板指", "price": cyb})
    return {"indices": {"a": a}}


def turnover(amounts):
    return {"daily": [{"total_yi": v} for v in amounts]}


def run_entry(mkt_=None, strategy=None, amounts=None, metrics=None):
    if amounts is None:
        amounts = [10000.0] * 18 + [5000.0] * 5
    if metrics is None:
        metrics = {"dividend_vs_ma250": -2.0}
    return cli.entry_conditions(mkt=mkt_ if mkt_ is not None else mkt(),
                                strategy=strategy or {},
                                turnover=turnover(amounts),
                                metrics=metrics)


class EntryRulesMergeTests(unittest.TestCase):
    def test_defaults_match_legacy_thresholds(self):
        rules, warns = cli._entry_rules({})
        self.assertEqual(warns, [])
        self.assertEqual(rules["volume"],
                         {"avg_days": 20, "max_ratio_pct": 75.0, "consecutive_days": 3})
        self.assertEqual(rules["price"], {"sh_range": [3300.0, 3400.0],
                                          "cyb_range": [2100.0, 2300.0]})
        self.assertEqual(rules["structure"], {"dividend_vs_ma250_max_pct": -3.0})
        self.assertIn("脚本不猜", rules["external"]["note"])

    def test_full_override(self):
        strategy = {"entry_rules": {
            "volume": {"avg_days": 10, "max_ratio_pct": 80, "consecutive_days": 2},
            "price": {"sh_range": [3000, 3100], "cyb_range": [2000, 2200]},
            "structure": {"dividend_vs_ma250_max_pct": -2.0},
            "external": {"note": "自定义外部说明"},
        }}
        rules, warns = cli._entry_rules(strategy)
        self.assertEqual(warns, [])
        self.assertEqual(rules["volume"]["avg_days"], 10)
        self.assertEqual(rules["volume"]["max_ratio_pct"], 80.0)
        self.assertEqual(rules["price"]["sh_range"], [3000.0, 3100.0])
        self.assertEqual(rules["structure"]["dividend_vs_ma250_max_pct"], -2.0)
        self.assertEqual(rules["external"]["note"], "自定义外部说明")

    def test_invalid_values_fall_back_with_warnings(self):
        strategy = {"entry_rules": {
            "volume": {"avg_days": "x", "max_ratio_pct": -1, "consecutive_days": 0},
            "price": {"sh_range": [3400, 3300], "cyb_range": "bad"},
            "structure": {"dividend_vs_ma250_max_pct": None},
        }}
        rules, warns = cli._entry_rules(strategy)
        self.assertEqual(rules["volume"]["avg_days"], 20)
        self.assertEqual(rules["volume"]["max_ratio_pct"], 75.0)
        self.assertEqual(rules["volume"]["consecutive_days"], 3)
        self.assertEqual(rules["price"]["sh_range"], [3300.0, 3400.0])
        self.assertEqual(rules["price"]["cyb_range"], [2100.0, 2300.0])
        self.assertEqual(rules["structure"]["dividend_vs_ma250_max_pct"], -3.0)
        self.assertEqual(len(warns), 6)
        for key in ("avg_days", "max_ratio_pct", "consecutive_days",
                    "sh_range", "cyb_range", "dividend_vs_ma250_max_pct"):
            self.assertTrue(any(key in w for w in warns), key)

    def test_unreadable_strategy_falls_back_to_defaults(self):
        with patch.object(cli, "_load_strategy", side_effect=OSError("missing")):
            rules, warns = cli._entry_rules(None)
        self.assertEqual(rules["volume"]["avg_days"], 20)
        self.assertTrue(any("不可读" in w for w in warns))


class EntryConditionTests(unittest.TestCase):
    def test_volume_met_and_detail_format(self):
        e = run_entry()
        vol = e["conditions"][0]
        # 前 20 日（不含最后一日）均值 9000 亿，阈值 6750 亿，近 3 日 5000 亿
        self.assertIs(vol["met"], True)
        self.assertIn("20日均量 0.90万亿×75%=0.68万亿", vol["detail"])
        self.assertIn("近3日 [0.5, 0.5, 0.5]万亿", vol["detail"])

    def test_volume_not_met_when_last_days_above_threshold(self):
        e = run_entry(amounts=[10000.0] * 23)
        self.assertIs(e["conditions"][0]["met"], False)

    def test_volume_insufficient_rows(self):
        e = run_entry(amounts=[10000.0] * 10)
        self.assertIsNone(e["conditions"][0]["met"])
        self.assertIn("日线不足 21 根", e["conditions"][0]["detail"])

    def test_volume_custom_rule(self):
        strategy = {"entry_rules": {"volume": {"avg_days": 5, "max_ratio_pct": 50,
                                               "consecutive_days": 2}}}
        e = run_entry(strategy=strategy,
                      amounts=[10000.0] * 4 + [4000.0, 3500.0, 3000.0])
        vol = e["conditions"][0]
        self.assertIs(vol["met"], True)
        self.assertIn("5日均量", vol["detail"])
        self.assertIn("×50%", vol["detail"])
        self.assertEqual(e["rules"]["volume"]["avg_days"], 5)

    def test_price_default_ranges(self):
        e = run_entry(mkt_=mkt(sh=3350.0, cyb=2000.0))
        price = e["conditions"][1]
        self.assertIs(price["met"], True)
        self.assertIn("3300~3400", price["detail"])
        self.assertIn("2100~2300", price["detail"])

    def test_price_out_of_range_both(self):
        e = run_entry(mkt_=mkt(sh=3500.0, cyb=2400.0))
        self.assertIs(e["conditions"][1]["met"], False)

    def test_price_custom_ranges(self):
        strategy = {"entry_rules": {"price": {"sh_range": [3200, 3300],
                                              "cyb_range": [1900, 2100]}}}
        e = run_entry(mkt_=mkt(sh=3350.0, cyb=2000.0), strategy=strategy)
        self.assertIs(e["conditions"][1]["met"], True)  # 创业板命中自定义区间
        self.assertIn("1900~2100", e["conditions"][1]["detail"])

    def test_price_partial_data_is_uncovered(self):
        e = run_entry(mkt_=mkt(sh=None, cyb=2400.0))
        self.assertIsNone(e["conditions"][1]["met"])

    def test_structure_threshold(self):
        hit = run_entry(metrics={"dividend_vs_ma250": -3.5})
        miss = run_entry(metrics={"dividend_vs_ma250": -2.9})
        self.assertIs(hit["conditions"][2]["met"], True)
        self.assertIs(miss["conditions"][2]["met"], False)
        self.assertIn("跌破 3%", hit["conditions"][2]["detail"])

    def test_structure_custom_threshold(self):
        strategy = {"entry_rules": {"structure": {"dividend_vs_ma250_max_pct": -2.0}}}
        e = run_entry(strategy=strategy, metrics={"dividend_vs_ma250": -2.5})
        self.assertIs(e["conditions"][2]["met"], True)
        self.assertIn("跌破 2%", e["conditions"][2]["detail"])

    def test_structure_missing_metric(self):
        e = run_entry(metrics={})
        self.assertIsNone(e["conditions"][2]["met"])
        self.assertIn("取不到", e["conditions"][2]["detail"])

    def test_output_shape_and_external_note(self):
        strategy = {"entry_rules": {"external": {"note": "等 12 月议息落地"}}}
        e = run_entry(strategy=strategy)
        self.assertEqual([c["name"] for c in e["conditions"]],
                         ["量能", "价格", "结构", "外部"])
        self.assertIsNone(e["conditions"][3]["met"])
        self.assertEqual(e["conditions"][3]["detail"], "等 12 月议息落地")
        self.assertEqual(e["auto_cov"], 3)
        self.assertIn("rules", e)
        self.assertEqual(e["rule_warnings"], [])
        self.assertIn("自动项仅供观察", e["note"])

    def test_injected_inputs_avoid_network(self):
        with patch("fundkit.market_source.fetch_turnover_yoy",
                   side_effect=AssertionError("network")), \
             patch("fundkit.market_source.run",
                   side_effect=AssertionError("network")), \
             patch("fundkit.thesis_check.collect_metrics",
                   side_effect=AssertionError("network")):
            e = run_entry()
        self.assertEqual(len(e["conditions"]), 4)

    def test_cmd_entry_prints_rule_warnings(self):
        fake = {"conditions": [], "hit": 0, "auto_cov": 0,
                "first_batch_ready": False, "note": "n",
                "rule_warnings": ["阈值回退默认"]}
        buf = io.StringIO()
        with patch.object(cli, "entry_conditions", return_value=fake), \
             redirect_stdout(buf):
            rc = cli.cmd_entry(None)
        self.assertEqual(rc, 0)
        self.assertIn("⚠ 阈值回退默认", buf.getvalue())


if __name__ == '__main__':
    unittest.main()
