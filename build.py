#!/usr/bin/env python3
"""Build site/data/snapshot.json and per-symbol history files from Yahoo Finance.

  python3 build.py            full refresh (history cached 6h, fundamentals 24h, quotes always live)
  python3 build.py --fresh    ignore every cache
  python3 build.py --quiet    no progress output
"""
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from engine import analysis, intel, yahoo

ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, "site", "data")
CACHE = os.path.join(ROOT, ".cache")
HIST_TTL = 6 * 3600
FUND_TTL = 24 * 3600


def safe(sym):
    return "".join(ch if ch.isalnum() or ch == "-" else "_" for ch in sym)


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def _cached(kind, sym, ttl, fetch, fresh):
    path = os.path.join(CACHE, kind, safe(sym) + ".json")
    hit = None if fresh else _read(path)
    if hit and time.time() - hit["at"] < ttl:
        return hit["data"], True
    try:
        data = fetch(sym)
    except Exception as e:
        if hit:  # stale beats missing
            return hit["data"], True
        raise e
    _write(path, {"at": time.time(), "data": data})
    return data, False


def _merge_quote(H, m):
    """Fold the latest quote into the last daily bar. Returns False when a new day started."""
    px, ts = m.get("regularMarketPrice"), m.get("regularMarketTime")
    if px is None or ts is None or not H["d"]:
        return True
    day = yahoo._day(ts, m.get("gmtoffset", -18000))
    if day > H["d"][-1]:
        return False
    if day == H["d"][-1]:
        H["c"][-1] = px
        H["h"][-1] = max(H["h"][-1], m.get("regularMarketDayHigh") or px)
        H["l"][-1] = min(H["l"][-1], m.get("regularMarketDayLow") or px)
        if m.get("regularMarketVolume"):
            H["v"][-1] = m["regularMarketVolume"]
        H["meta"].update({k: m[k] for k in ("regularMarketTime", "currentTradingPeriod") if k in m})
    return True


def _intelligence(uni, hist, stocks, session, as_of, n_expected, log):
    """Market Intelligence report + its history. A failure here never blocks the snapshot."""
    cache_path = os.path.join(CACHE, "intel", "history.json")
    site_path = os.path.join(OUT, "intel_history.json")
    try:
        history = _read(cache_path) or _read(site_path) or []
        manual = (_read(os.path.join(ROOT, "config", "events.json")) or {}).get("events")
        sector_map = dict(uni["sectorEtfs"], **uni.get("rotationEtfs", {}))
        report, history = intel.build(hist, stocks, session, as_of, sector_map, {"stocks": n_expected}, history, manual)
        if not report["duplicate"] or not os.path.exists(site_path) or not os.path.exists(cache_path):
            _write(cache_path, history)
            _write(site_path, history)
        return report
    except Exception as e:
        log(f"  ! market intelligence: {e}")
        return {"version": intel.VERSION, "status": "ERROR", "error": f"{type(e).__name__}: {e}"}


def run(fresh=False, log=print):
    t0 = time.time()
    uni = _read(os.path.join(ROOT, "config", "universe.json"))
    stock_sec = {s: sec for sec, syms in uni["sectors"].items() for s in syms}
    macro_syms = [m["s"] for m in uni["macro"]]
    etf_syms = list(uni["sectorEtfs"].values())
    all_syms = list(stock_sec) + macro_syms + etf_syms
    # Market Intelligence inputs: index ETFs for the regime model, extra ETFs for sector rotation
    all_syms += [x for x in list(intel.CONFIG["benchmarks"]) + list(uni.get("rotationEtfs", {}).values()) if x not in all_syms]

    def load_hist(sym, force=False):
        try:
            return sym, _cached("hist", sym, HIST_TTL, yahoo.chart, fresh or force)
        except Exception as e:
            log(f"  ! history {sym}: {e}")
            return sym, (None, False)

    def load_fund(sym):
        try:
            return sym, _cached("fund", sym, FUND_TTL, yahoo.fundamentals, fresh)[0]
        except Exception as e:
            log(f"  ! fundamentals {sym}: {e}")
            return sym, {}

    with ThreadPoolExecutor(6) as ex:
        hist_res = dict(ex.map(load_hist, all_syms))
        fund = dict(ex.map(load_fund, list(stock_sec)))
    hist = {s: r[0] for s, r in hist_res.items() if r[0]}
    from_cache = [s for s, r in hist_res.items() if r[0] and r[1]]

    hist_changed = len(from_cache) < len(hist)
    if from_cache:  # cached bars need the live price folded in
        try:
            q = yahoo.quotes(from_cache)
        except Exception as e:
            log(f"  ! quotes: {e}")
            q = {}
        stale = [s for s in from_cache if s in q and not _merge_quote(hist[s], q[s])]
        if stale:
            log(f"  new session for {len(stale)} symbols, reloading history")
            with ThreadPoolExecutor(6) as ex:
                for s, r in ex.map(lambda x: load_hist(x, True), stale):
                    if r[0]:
                        hist[s] = r[0]
            hist_changed = True

    def nm(sym):
        m = hist[sym]["meta"]
        return m.get("shortName") or m.get("longName") or sym

    bench = hist.get(uni["benchmark"])
    bench_r63 = analysis.pct(bench["c"][-1], bench["c"][-64]) if bench and len(bench["c"]) > 64 else None

    stocks = []
    for sym, sec in stock_sec.items():
        if sym in hist:
            a = analysis.analyze(sym, nm(sym), sec, hist[sym], fund.get(sym), bench_r63,
                                 share_mult=uni.get("shareMultiplier", {}).get(sym, 1))
            if a:
                stocks.append(a)
    if len(stocks) < len(stock_sec) * 0.5:
        raise SystemExit(f"only {len(stocks)}/{len(stock_sec)} stocks loaded; keeping the previous snapshot")
    analysis.finalize(stocks)
    macro = []
    for m in uni["macro"]:
        if m["s"] in hist:
            a = analysis.analyze(m["s"], m["n"], "", hist[m["s"]], light=True)
            if a:
                macro.append(a)
    sectors = []
    for name, etf in uni["sectorEtfs"].items():
        members = [s for s in stocks if s["sec"] == name]
        row = {"name": name, "etf": etf, "count": len(members)}
        if etf in hist:
            a = analysis.analyze(etf, name, "", hist[etf], light=True)
            if a:
                row.update({k: a[k] for k in ("chg", "r5", "r21", "r63", "ytd", "rsi", "d50")})
        sectors.append(row)

    lists = analysis.agent_lists(stocks)
    ref = hist.get("AAPL") or next(iter(hist.values()))
    period = ref["meta"].get("currentTradingPeriod") or {}
    as_of = max((hist[s]["meta"].get("regularMarketTime") or 0) for s in stock_sec if s in hist)
    snap = {
        "generatedAt": int(time.time()),
        "asOf": as_of,
        "source": "Yahoo Finance",
        "session": {k: {"start": period[k]["start"], "end": period[k]["end"]} for k in ("pre", "regular", "post") if k in period},
        "macro": macro,
        "sectors": sectors,
        "stocks": stocks,
        "agent": {"brief": analysis.brief(stocks, macro, sectors, lists), "lists": lists, "feed": analysis.feed(stocks)},
    }
    snap["agent"]["intel"] = _intelligence(uni, hist, stocks, snap["session"], as_of, len(stock_sec), log)
    _write(os.path.join(OUT, "snapshot.json"), snap)
    for sym, H in hist.items():
        path = os.path.join(OUT, "hist", safe(sym) + ".json")
        if hist_changed or not os.path.exists(path):
            r = lambda a: [round(x, 2 if x >= 1 else 4) for x in a]
            _write(path, {"s": sym, "d": H["d"], "o": r(H["o"]), "h": r(H["h"]), "l": r(H["l"]), "c": r(H["c"]), "v": H["v"]})
    log(f"snapshot: {len(stocks)} stocks, {len(macro)} macro, {len(sectors)} sectors in {time.time() - t0:.1f}s "
        f"({len(hist) - len(from_cache)} histories fetched)")
    return snap


if __name__ == "__main__":
    quiet = "--quiet" in sys.argv
    run(fresh="--fresh" in sys.argv, log=(lambda *a: None) if quiet else print)
