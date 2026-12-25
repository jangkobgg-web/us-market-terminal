"""Run with:  python3 -m unittest discover -s tests -v"""
import copy
import os
import sys
import unittest
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from engine import intel  # noqa: E402
from fixtures import market, series  # noqa: E402

AS_OF = 1798135360          # 2026-12-24 13:02 New York
SESSION = {"regular": {"start": AS_OF - 12000, "end": AS_OF - 160}}


def run(kind, history=None, now=AS_OF + 3600, mutate=None, as_of=AS_OF):
    hist, stocks, etfs = market(kind)
    if mutate:
        mutate(hist, stocks)
    return intel.build(hist, stocks, SESSION, as_of, etfs, {"stocks": len(stocks)}, history, [], now=now)


class Regime(unittest.TestCase):
    def test_bull(self):
        it, _ = run("bull")
        self.assertEqual(it["regime"]["cls"], "BULLISH")
        self.assertEqual(it["risk"]["label"], "RISK-ON")
        self.assertEqual(it["regime"]["confidence"], "HIGH")

    def test_bear(self):
        it, _ = run("bear")
        self.assertEqual(it["regime"]["cls"], "BEARISH")
        self.assertEqual(it["risk"]["label"], "RISK-OFF")

    def test_sideways(self):
        it, _ = run("sideways")
        self.assertEqual(it["regime"]["cls"], "SIDEWAYS")

    def test_mixed_reports_divergence_and_never_high_confidence(self):
        it, _ = run("mixed")
        r = it["regime"]
        self.assertNotEqual(r["confidence"], "HIGH")
        self.assertTrue(any("SPY" in c and "IWM" in c for c in r["conflicts"]), r["conflicts"])

    def test_one_bad_day_does_not_flip_a_bull_market(self):
        def crash(hist, stocks):
            for s in ("SPY", "QQQ", "DIA", "IWM"):
                hist[s]["c"][-1] *= 0.96
        it, _ = run("bull", mutate=crash)
        self.assertEqual(it["regime"]["cls"], "BULLISH")

    def test_hysteresis_keeps_previous_regime_near_the_line(self):
        trends = {s: {"score": 0.30, "cls": "SIDEWAYS", "d200": 1.0, "d50": 1.0, "golden": True, "r63": 1.0} for s in intel.CONFIG["benchmarks"]}
        self.assertEqual(intel.regime(trends, None)["cls"], "SIDEWAYS")
        held = intel.regime(trends, None, prev={"cls": "BULLISH"})
        self.assertEqual(held["cls"], "BULLISH")
        self.assertTrue(held["held"])


class Risk(unittest.TestCase):
    def test_score_in_range_and_ordered(self):
        bull, bear = run("bull")[0]["risk"]["score"], run("bear")[0]["risk"]["score"]
        self.assertTrue(0 <= bear < bull <= 100)

    def test_missing_inputs_renormalise_and_lower_confidence(self):
        def drop(hist, stocks):
            for s in ("^VIX", "^TNX", "DX-Y.NYB"):
                del hist[s]
        it, _ = run("bull", mutate=drop)
        k = it["risk"]
        self.assertAlmostEqual(sum(c["wUsed"] for c in k["components"]), 100, delta=1)   # shares are rounded for display
        self.assertEqual(k["coverage"], 65)
        self.assertIn("VIX", k["missing"])
        self.assertEqual(it["status"], "PARTIAL")
        self.assertNotEqual(it["confidence"], "HIGH")

    def test_rising_yields_are_not_automatically_bearish(self):
        def yields_up(hist, stocks):
            c = hist["^TNX"]["c"]
            for i in range(1, 23):
                c[-i] = c[-23] + 0.6 * (23 - i) / 22
        base, _ = run("bull")
        hit, _ = run("bull", mutate=yields_up)
        macro = next(c for c in hit["risk"]["components"] if c["k"] == "macro")
        self.assertLess(macro["score"], 50)
        self.assertGreaterEqual(macro["score"], 37)      # penalty halved while equities stay strong
        self.assertEqual(hit["risk"]["label"], "RISK-ON")
        self.assertLessEqual(hit["risk"]["score"], base["risk"]["score"])


class Sectors(unittest.TestCase):
    def test_ranking_follows_relative_strength(self):
        it, _ = run("bull")
        rows = it["sectors"]["rows"]
        self.assertEqual([r["strength"] for r in rows], sorted((r["strength"] for r in rows), reverse=True))
        self.assertEqual(it["sectors"]["top"][0], "Sector5")
        self.assertEqual(it["sectors"]["bottom"][0], "Sector0")
        self.assertEqual(rows[0]["state"], "STRONG")


class Alerts(unittest.TestCase):
    def test_abnormal_volume_and_price_drop(self):
        def shock(hist, stocks):
            H = hist["S3"]
            H["c"][-1] = H["c"][-2] * 0.90
            H["l"][-1] = H["c"][-1] * 0.99
            H["v"][-1] = 5_000_000
            stocks[3].update({"chg": -10.0, "volR": 5.0})
        it, _ = run("bull", mutate=shock)
        a = next(x for x in it["alerts"] if x["s"] == "S3")
        self.assertIn(a["cat"], ("WEAKNESS WARNING", "DOWNTREND RISK", "UNUSUAL VOLUME"))
        self.assertIn(a["severity"], ("MEDIUM", "HIGH"))
        for key in ("s", "n", "cond", "evidence", "ts", "severity", "why", "interp"):
            self.assertTrue(a[key])

    def test_quiet_market_has_no_alert_flood(self):
        it, _ = run("sideways")
        self.assertLessEqual(len(it["alerts"]), intel.CONFIG["alert_max"])
        self.assertEqual(len({a["s"] for a in it["alerts"]}), len(it["alerts"]))

    def test_repeated_alert_is_not_new(self):
        def shock(hist, stocks):
            hist["S3"]["c"][-1] = hist["S3"]["c"][-2] * 0.90
            stocks[3].update({"chg": -10.0, "volR": 5.0})
        it1, h1 = run("bull", mutate=shock)
        self.assertTrue(next(x for x in it1["alerts"] if x["s"] == "S3")["isNew"])
        it2, _ = run("bull", history=h1, mutate=shock, as_of=AS_OF + 86400 * 4, now=AS_OF + 86400 * 4 + 60)
        a = next(x for x in it2["alerts"] if x["s"] == "S3")
        self.assertFalse(a["isNew"])
        self.assertEqual(a["firstSeen"], 20261224)


class Memory(unittest.TestCase):
    def test_duplicate_report_is_not_stored_twice(self):
        it1, h1 = run("bull")
        it2, h2 = run("bull", history=h1, now=AS_OF + 7200)
        self.assertFalse(it1["duplicate"])
        self.assertTrue(it2["duplicate"])
        self.assertEqual(len(h2), 1)
        self.assertEqual(it2["quality"]["analysisAt"], it1["quality"]["analysisAt"])

    def test_history_is_retrievable_and_input_not_mutated(self):
        _, h1 = run("bull")
        frozen = copy.deepcopy(h1)
        it2, h2 = run("bear", history=h1, as_of=AS_OF + 86400 * 4, now=AS_OF + 86400 * 4 + 60)
        self.assertEqual(h1, frozen)
        self.assertEqual([r["dataDay"] for r in h2], [20261224, 20261228])
        for key in ("id", "generatedAt", "dataAsOf", "regime", "risk", "sectors", "alerts", "observations", "conclusion", "coverage", "methodology"):
            self.assertIn(key, h2[-1])
        ch = it2["changes"]
        self.assertEqual(ch["since"], 20261224)
        self.assertTrue(any("ขาขึ้น" in x and "ขาลง" in x for x in ch["deteriorated"]), ch)
        self.assertTrue(ch["invalidated"])

    def test_first_report_says_nothing_to_compare(self):
        it, _ = run("bull")
        self.assertIsNone(it["changes"]["since"])

    def test_alert_outcomes_are_evaluated_after_enough_days(self):
        hist, stocks, _ = market("bull")
        H = hist["S1"]
        day = H["d"][-10]
        history = [{"dataDay": day, "regime": {"cls": "BULLISH"}, "alerts": [
            {"id": "S1:MOMENTUM BREAKOUT", "s": "S1", "cat": "MOMENTUM BREAKOUT", "px": H["c"][-10], "firstSeen": day}]}]
        out = intel.evaluate_alerts(history, hist)
        self.assertEqual(out["alertsEvaluated"], 1)
        self.assertIn("outcome", history[0]["alerts"][0])
        self.assertEqual(out["suggestions"], [])     # far too few observations to propose anything


class Quality(unittest.TestCase):
    def test_fresh_after_close(self):
        self.assertEqual(run("bull")[0]["status"], "FRESH")

    def test_stale_data(self):
        it, _ = run("bull", now=AS_OF + 86400 * 6)
        self.assertEqual(it["status"], "STALE")
        self.assertNotEqual(it["confidence"], "HIGH")
        self.assertIn("STALE", it["brief"]["conclusion"])

    def test_delayed_and_stale_during_session(self):
        ses = {"regular": {"start": AS_OF - 3600, "end": AS_OF + 7200}}
        cov = {"stocks": (10, 10)}
        self.assertEqual(intel.quality(AS_OF + 600, AS_OF, ses, cov, [])["status"], "FRESH")
        self.assertEqual(intel.quality(AS_OF + 1800, AS_OF, ses, cov, [])["status"], "DELAYED")
        self.assertEqual(intel.quality(AS_OF + 5400, AS_OF, ses, cov, [])["status"], "STALE")

    def test_missing_benchmarks_degrade_gracefully(self):
        def drop(hist, stocks):
            del hist["IWM"], hist["DIA"]
        it, _ = run("bull", mutate=drop)
        self.assertEqual(it["status"], "PARTIAL")
        self.assertEqual(it["regime"]["missing"], ["DIA", "IWM"])
        self.assertEqual(it["quality"]["coverage"]["benchmarks"], "2/4")

    def test_everything_missing_reports_error_not_crash(self):
        it, _ = intel.build({}, [], SESSION, AS_OF, {}, {"stocks": 10}, [], [], now=AS_OF + 60)
        self.assertIsNone(it["regime"])
        self.assertIn(it["status"], ("PARTIAL", "ERROR"))
        self.assertEqual(it["confidence"], "LOW")

    def test_short_history_skips_ema200_without_inventing_it(self):
        t = intel.index_trend(series(n=120, drift=0.001))
        self.assertIsNone(t["d200"])
        self.assertFalse(t["complete"])


class Events(unittest.TestCase):
    def test_known_holidays(self):
        h26, h27 = intel.nyse_holidays(2026), intel.nyse_holidays(2027)
        self.assertEqual(h26[date(2026, 12, 25)], "Christmas Day")
        self.assertEqual(h26[date(2026, 4, 3)], "Good Friday")
        self.assertEqual(h26[date(2026, 7, 3)], "Independence Day")      # July 4 falls on a Saturday
        self.assertEqual(h27[date(2027, 1, 1)], "New Year's Day")
        self.assertEqual(h27[date(2027, 11, 25)], "Thanksgiving")

    def test_window_and_manual_events(self):
        ev = intel.events(date(2026, 12, 25), [{"date": "2026-12-29", "name": "Test event", "source": "x"},
                                               {"date": "2027-03-01", "name": "Too far"}, {"date": "bad", "name": "Broken"}])
        names = [e["name"] for e in ev["scheduled"]]
        self.assertIn("Test event", names)
        self.assertNotIn("Too far", names)
        self.assertTrue(any("สิ้น" in n or "สุดท้าย" in n for n in names))
        self.assertTrue(all(e["source"] for e in ev["scheduled"]))

    def test_monthly_options_expiration(self):
        ev = intel.events(date(2027, 3, 15), [])
        self.assertTrue(any("Triple Witching" in e["name"] and e["date"] == "2027-03-19" for e in ev["scheduled"]))


if __name__ == "__main__":
    unittest.main()
