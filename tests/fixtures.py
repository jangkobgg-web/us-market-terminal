"""Synthetic, repeatable market fixtures for the Market Intelligence tests."""
import math
import random


def series(n=320, start=100.0, drift=0.0, noise=0.008, seed=1, wave=0.0):
    """Daily bars with a constant daily drift (fraction), noise, and an optional sine wave."""
    rnd = random.Random(seed)
    days, d = [], 20250102
    y, m, dd = 2025, 1, 2
    c = []
    px = start
    for i in range(n):
        if wave:   # range-bound: oscillate around a flat level instead of drifting
            px = start * (1 + wave * math.sin(i / 6.0 + seed) + rnd.uniform(-noise, noise) / 2)
        else:
            px *= 1 + drift + rnd.uniform(-noise, noise)
        c.append(px)
        days.append(y * 10000 + m * 100 + dd)
        dd += 1
        if dd > 28:
            dd, m = 1, m + 1
            if m > 12:
                m, y = 1, y + 1
    o = [c[0]] + c[:-1]
    h = [max(a, b) * 1.004 for a, b in zip(o, c)]
    l = [min(a, b) * 0.996 for a, b in zip(o, c)]
    return {"d": days, "o": o, "h": h, "l": l, "c": c, "v": [1_000_000] * n, "meta": {}}


def market(kind, n_stocks=30):
    """A whole market: benchmarks, macro, sector ETFs and stocks, shaped as bull / bear / sideways / mixed."""
    drift = {"bull": 0.0012, "bear": -0.0012, "sideways": 0.0, "mixed": 0.0012}[kind]
    wave = 0.03 if kind == "sideways" else 0.0
    hist = {}
    for i, s in enumerate(("SPY", "QQQ", "DIA", "IWM")):
        d = drift
        if kind == "mixed" and s in ("IWM", "DIA"):
            d = -0.0012
        hist[s] = series(drift=d, seed=10 + i, wave=wave)
    hist["^VIX"] = series(start={"bull": 13, "bear": 32, "sideways": 18, "mixed": 19}[kind], noise=0.01, seed=20)
    hist["^TNX"] = series(start=4.2, noise=0.002, seed=21)
    hist["DX-Y.NYB"] = series(start=103, noise=0.002, seed=22)
    etfs = {f"Sector{i}": f"XL{i}" for i in range(6)}
    for i, sym in enumerate(etfs.values()):
        hist[sym] = series(drift=drift + (i - 2.5) * 0.0004, seed=30 + i, wave=wave)
    stocks = []
    for i in range(n_stocks):
        sym = f"S{i}"
        d = drift if kind != "mixed" else (0.0012 if i % 2 else -0.0012)
        hist[sym] = series(drift=d, seed=100 + i, wave=wave)
        c = hist[sym]["c"]
        stocks.append({"s": sym, "n": sym, "chg": (c[-1] / c[-2] - 1) * 100, "r21": (c[-1] / c[-22] - 1) * 100,
                       "r63": (c[-1] / c[-64] - 1) * 100, "volR": 1.0, "offHi": -5.0, "sig": [], "sc": {"val": 0}})
    return hist, stocks, etfs
