"""Thin Yahoo Finance client. Standard library only, no API key.

Endpoints used (all public, unauthenticated):
  /v8/finance/chart/<sym>                        daily OHLCV history + quote meta
  /v7/finance/spark?symbols=a,b,...              batch quotes (max 20 symbols per call)
  /ws/fundamentals-timeseries/.../timeseries     quarterly valuation ratios + share count
"""
import json
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

HOSTS = ["https://query1.finance.yahoo.com", "https://query2.finance.yahoo.com"]
# Yahoo rate-limits full browser user agents that arrive without cookies; a short one is accepted.
UA = "Mozilla/5.0"


def _get(path, tries=5, timeout=20):
    last = None
    for i in range(tries):
        url = HOSTS[i % len(HOSTS)] + path
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (400, 404):
                break
        except Exception as e:  # timeouts, resets, bad JSON
            last = e
        time.sleep(min(8, 0.6 * (2 ** i)) + random.random() * 0.4)
    raise RuntimeError(f"Yahoo request failed: {path[:80]} ({last})")


def _day(ts, gmtoffset):
    """Exchange-local calendar day as an int YYYYMMDD."""
    d = datetime.fromtimestamp(ts + gmtoffset, tz=timezone.utc)
    return d.year * 10000 + d.month * 100 + d.day


def chart(sym, rng="2y"):
    """Daily bars for one symbol: {meta, d, o, h, l, c, v} with one bar per exchange day."""
    q = urllib.parse.quote(sym, safe="")
    res = _get(f"/v8/finance/chart/{q}?range={rng}&interval=1d")["chart"]["result"][0]
    meta = res["meta"]
    off = meta.get("gmtoffset", -18000)
    quote = res["indicators"]["quote"][0]
    bars = {}
    for i, ts in enumerate(res.get("timestamp") or []):
        c = quote["close"][i]
        if c is None:
            continue
        o, h, l, v = quote["open"][i], quote["high"][i], quote["low"][i], quote["volume"][i]
        # A later bar for the same day (the live bar) replaces the earlier one.
        bars[_day(ts, off)] = (o if o is not None else c, h if h is not None else c,
                               l if l is not None else c, c, v or 0)
    days = sorted(bars)
    return {
        "meta": meta,
        "d": days,
        "o": [bars[d][0] for d in days],
        "h": [bars[d][1] for d in days],
        "l": [bars[d][2] for d in days],
        "c": [bars[d][3] for d in days],
        "v": [bars[d][4] for d in days],
    }


def quotes(symbols):
    """Latest quote meta for many symbols, 20 per request. Returns {sym: meta}."""
    out = {}
    for i in range(0, len(symbols), 20):
        batch = symbols[i:i + 20]
        q = urllib.parse.quote(",".join(batch), safe=",")
        data = _get(f"/v7/finance/spark?symbols={q}&range=1d&interval=1d")
        for item in (data.get("spark") or {}).get("result") or []:
            try:
                out[item["symbol"]] = item["response"][0]["meta"]
            except (KeyError, IndexError, TypeError):
                pass
    return out


FUND_TYPES = ["quarterlyPeRatio", "quarterlyPsRatio", "quarterlyPbRatio",
              "quarterlyEnterprisesValueEBITDARatio", "quarterlyOrdinarySharesNumber"]


def fundamentals(sym):
    """Quarterly valuation history: {type: [(YYYYMMDD, value), ...]} oldest first."""
    q = urllib.parse.quote(sym, safe="")
    now = int(time.time())
    path = (f"/ws/fundamentals-timeseries/v1/finance/timeseries/{q}"
            f"?type={','.join(FUND_TYPES)}&period1={now - 86400 * 365 * 3}&period2={now}")
    out = {}
    for r in _get(path)["timeseries"]["result"]:
        t = r["meta"]["type"][0]
        rows = []
        for x in r.get(t) or []:
            try:
                rows.append((int(x["asOfDate"].replace("-", "")), float(x["reportedValue"]["raw"])))
            except (KeyError, TypeError, ValueError):
                pass
        out[t] = sorted(rows)
    return out
