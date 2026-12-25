#!/usr/bin/env python3
"""Experimental: replay the regime model over cached history and compare a candidate CONFIG
with production. Nothing here changes production. To adopt a candidate, review the output and
edit engine/intel.py CONFIG by hand.

  python3 research/evaluate.py                          production only
  python3 research/evaluate.py '{"regime_bull": 0.45}'  production vs candidate overrides
  python3 research/evaluate.py '{...}' --save           also write research/proposals/<date>.json

Run `python3 build.py` first so .cache/hist holds the benchmark histories.
"""
import copy
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from engine import intel  # noqa: E402

FWD = 21      # trading days used to judge a classification
WARMUP = 220  # bars needed before EMA200 is meaningful


def load(sym):
    path = os.path.join(ROOT, ".cache", "hist", "".join(ch if ch.isalnum() or ch == "-" else "_" for ch in sym) + ".json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)["data"]


def replay(cfg, hists):
    spy = hists["SPY"]["c"]
    n = min(len(h["c"]) for h in hists.values())
    rows, prev = [], None
    for end in range(WARMUP, n + 1):
        trends = {s: intel.index_trend({"c": h["c"][len(h["c"]) - n:][:end]}, cfg) for s, h in hists.items()}
        r = intel.regime(trends, None, prev, cfg)
        prev = {"cls": r["cls"]}
        i = len(spy) - n + end - 1
        fwd = (spy[i + FWD] / spy[i] - 1) * 100 if i + FWD < len(spy) else None
        rows.append((r["cls"], fwd))
    out = {"days": len(rows), "flips": sum(1 for a, b in zip(rows, rows[1:]) if a[0] != b[0])}
    for cls in ("BULLISH", "SIDEWAYS", "BEARISH"):
        f = [x[1] for x in rows if x[0] == cls and x[1] is not None]
        out[cls] = {"days": sum(1 for x in rows if x[0] == cls),
                    "avgFwd21": round(sum(f) / len(f), 2) if f else None,
                    "pctUp": round(100 * sum(1 for x in f if x > 0) / len(f)) if f else None}
    return out


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    hists = {s: load(s) for s in intel.CONFIG["benchmarks"]}
    result = {"generatedAt": int(time.time()), "methodology": intel.VERSION, "forwardDays": FWD,
              "production": replay(intel.CONFIG, hists)}
    if args:
        cand = copy.deepcopy(intel.CONFIG)
        overrides = json.loads(args[0])
        cand.update(overrides)
        result.update({"overrides": overrides, "candidate": replay(cand, hists)})
    result["caveat"] = ("About one year of usable history and a single market cycle. Breadth is left out of the replay. "
                        "Treat differences as hints, not proof, and never tune to this sample alone.")
    print(json.dumps(result, indent=2))
    if "--save" in sys.argv and args:
        path = os.path.join(ROOT, "research", "proposals", time.strftime("%Y%m%d-%H%M%S") + ".json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
        print("saved proposal for review:", path)


if __name__ == "__main__":
    main()
