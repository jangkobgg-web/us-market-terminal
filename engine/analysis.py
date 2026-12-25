"""Technical indicators and the rule-based screening agent.

Every stock gets the same checklist on each refresh. A rule that fires becomes a
signal {k, kind, w, t, d}:
  kind  rev  = technical reversal to the upside
        mom  = momentum / trend strength
        val  = getting cheap (valuation or price damage)
        risk = warning
  w     weight used for scoring
  t     short chip label, d = one-sentence explanation (Thai)
"""
import math
from statistics import mean, median


# ---------- indicators ----------

def sma(a, n):
    out, s = [None] * len(a), 0.0
    for i, x in enumerate(a):
        s += x
        if i >= n:
            s -= a[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema(a, n):
    out, k, e = [None] * len(a), 2.0 / (n + 1), None
    for i, x in enumerate(a):
        if i == n - 1:
            e = sum(a[:n]) / n
        elif i >= n:
            e = x * k + e * (1 - k)
        out[i] = e
    return out


def rsi(c, n=14):
    out = [None] * len(c)
    if len(c) <= n:
        return out
    g = l = 0.0
    for i in range(1, n + 1):
        d = c[i] - c[i - 1]
        g += max(d, 0)
        l += max(-d, 0)
    g, l = g / n, l / n
    out[n] = 100 - 100 / (1 + g / l) if l else 100.0
    for i in range(n + 1, len(c)):
        d = c[i] - c[i - 1]
        g = (g * (n - 1) + max(d, 0)) / n
        l = (l * (n - 1) + max(-d, 0)) / n
        out[i] = 100 - 100 / (1 + g / l) if l else 100.0
    return out


def macd(c, fast=12, slow=26, sig=9):
    ef, es = ema(c, fast), ema(c, slow)
    line = [None if (a is None or b is None) else a - b for a, b in zip(ef, es)]
    start = next((i for i, x in enumerate(line) if x is not None), len(line))
    s = [None] * start + ema(line[start:], sig)
    hist = [None if (a is None or b is None) else a - b for a, b in zip(line, s)]
    return line, s, hist


def pct(a, b):
    return (a / b - 1) * 100 if a is not None and b else None


def _cross(a, b, within, up=True):
    """Bars since `a` last crossed `b` within the window, or None."""
    n = len(a)
    for i in range(n - 1, max(n - 1 - within, 0), -1):
        if None in (a[i - 1], b[i - 1], a[i], b[i]):
            continue
        if up and a[i - 1] <= b[i - 1] and a[i] > b[i]:
            return n - 1 - i
        if not up and a[i - 1] >= b[i - 1] and a[i] < b[i]:
            return n - 1 - i
    return None


def _ago(k):
    return "ในวันล่าสุด" if k == 0 else f"เมื่อ {k} วันทำการก่อน"


def _side_count(c, s, end, look, below=True):
    cnt = 0
    for i in range(max(end - look, 0), end):
        if s[i] is None:
            continue
        if (c[i] < s[i]) == below:
            cnt += 1
    return cnt


def _r(x, nd=2):
    return None if x is None else round(x, nd)


# ---------- per-symbol analysis ----------

def analyze(sym, name, sector, H, fund=None, bench_r63=None, light=False, share_mult=1):
    c, h, l, v, days = H["c"], H["h"], H["l"], H["v"], H["d"]
    n = len(c)
    if n < 30:
        return None
    px = c[-1]

    def ret(k):
        return pct(px, c[-1 - k]) if n > k else None

    year = days[-1] // 10000
    prior = [i for i, d in enumerate(days) if d // 10000 < year]
    s20, s50, s200 = sma(c, 20), sma(c, 50), sma(c, 200)
    R = rsi(c)
    M, S, MH = macd(c)
    win = min(n, 252)
    hi52, lo52 = max(h[-win:]), min(l[-win:])
    off_hi = pct(px, hi52)
    pos52 = (px - lo52) / (hi52 - lo52) * 100 if hi52 > lo52 else 50.0
    vavg = mean(v[-21:-1]) if n > 21 else 0
    vol_ratio = v[-1] / vavg if vavg else None
    chg = ret(1)
    d20, d50, d200 = pct(px, s20[-1]), pct(px, s50[-1]), pct(px, s200[-1])
    rsi_now = R[-1]

    out = {
        "s": sym, "n": name, "sec": sector,
        "px": _r(px, 2 if px >= 1 else 4), "chg": _r(chg),
        "r5": _r(ret(5)), "r21": _r(ret(21)), "r63": _r(ret(63)), "r126": _r(ret(126)),
        "r252": _r(ret(252)), "ytd": _r(pct(px, c[prior[-1]])) if prior else None,
        "hi52": _r(hi52), "lo52": _r(lo52), "offHi": _r(off_hi, 1), "pos52": _r(pos52, 0),
        "d20": _r(d20, 1), "d50": _r(d50, 1), "d200": _r(d200, 1),
        "rsi": _r(rsi_now, 1), "macdH": _r(MH[-1], 3),
        "vol": int(v[-1]), "volR": _r(vol_ratio, 2),
        "dayH": _r(h[-1]), "dayL": _r(l[-1]), "prev": _r(c[-2]),
        "spark": [_r(x, 2 if x >= 1 else 4) for x in c[-30:]],
    }
    if light:
        return out

    # ---- valuation (approximate: last reported quarterly ratio rescaled to today's price)
    def close_on(day):
        last = None
        for d, x in zip(days, c):
            if d > day:
                break
            last = x
        return last

    fund = fund or {}
    for key, src in (("pe", "quarterlyPeRatio"), ("ps", "quarterlyPsRatio")):
        rows = [(d, x) for d, x in fund.get(src, []) if 0 < x < 400]
        if len(rows) >= 3:
            d_last, x_last = rows[-1]
            pq = close_on(d_last)
            if pq:
                now = x_last * px / pq
                avg = mean([x for _, x in rows])
                out[key] = _r(now, 1)
                out[key + "Avg"] = _r(avg, 1)
                out[key + "Disc"] = _r(pct(now, avg), 0)
    shares = fund.get("quarterlyOrdinarySharesNumber") or []
    if shares:
        out["mcap"] = round(shares[-1][1] * share_mult * px / 1e9, 1)  # USD bn

    # ---- signals
    sig = []

    def add(k, kind, w, t, d):
        sig.append({"k": k, "kind": kind, "w": w, "t": t, "d": d})

    below50 = _side_count(c, s50, n, 40) / 40.0
    downtrend_ctx = (off_hi is not None and off_hi <= -10) or below50 >= 0.5

    k = _cross(M, S, 3)
    if k is not None and MH[-1] and MH[-1] > 0:
        under = M[-1] < 0
        add("macd_up", "rev", 2.0 if under else 1.0, "MACD ตัดขึ้น",
            f"MACD ตัดเส้น Signal ขึ้น{' ใต้ระดับศูนย์ ซึ่งมักเป็นสัญญาณกลับตัวช่วงต้น' if under else ''} {_ago(k)}")

    if rsi_now is not None and n > 20:
        low = min(x for x in R[-12:-1] if x is not None)
        if low < 32 and rsi_now >= 38 and rsi_now > (R[-3] or 0):
            add("rsi_recover", "rev", 2.0, "RSI ฟื้นจาก oversold",
                f"RSI ลงไปต่ำสุด {low:.0f} แล้วฟื้นกลับขึ้นมาที่ {rsi_now:.0f}")

    for name_, s_, within, look, need, w in (("20", s20, 3, 10, 8, 1.5), ("50", s50, 5, 20, 15, 2.0),
                                             ("200", s200, 5, 20, 15, 2.5)):
        k = _cross(c, s_, within)
        if k is not None and s_[-1] and px > s_[-1]:
            idx = n - 1 - k
            if _side_count(c, s_, idx, look) >= need:
                add("reclaim" + name_, "rev", w, f"กลับยืนเหนือ SMA{name_}",
                    f"ราคากลับขึ้นมายืนเหนือเส้นค่าเฉลี่ย {name_} วัน {_ago(k)} หลังอยู่ใต้เส้นมานาน")
        k = _cross(c, s_, within, up=False)
        if name_ != "20" and k is not None and s_[-1] and px < s_[-1]:
            idx = n - 1 - k
            if _side_count(c, s_, idx, look, below=False) >= need:
                add("lose" + name_, "risk", w, f"หลุด SMA{name_}",
                    f"ราคาหลุดเส้นค่าเฉลี่ย {name_} วัน {_ago(k)} หลังยืนเหนือเส้นมานาน")

    k = _cross(s50, s200, 10)
    if k is not None:
        add("golden", "rev", 2.0, "Golden Cross", f"เส้น 50 วันตัดขึ้นเหนือเส้น 200 วัน {_ago(k)}")
    k = _cross(s50, s200, 10, up=False)
    if k is not None:
        add("death", "risk", 2.0, "Death Cross", f"เส้น 50 วันตัดลงใต้เส้น 200 วัน {_ago(k)}")

    if n >= 45:
        i1 = max(range(n - 10, n), key=lambda i: -l[i])
        i0 = max(range(n - 40, n - 10), key=lambda i: -l[i])
        if (l[i1] < l[i0] * 0.995 and R[i1] is not None and R[i0] is not None
                and R[i1] > R[i0] + 3 and R[i0] < 40 and px > l[i1] * 1.01):
            add("bull_div", "rev", 2.0, "Bullish Divergence",
                f"ราคาทำ low ใหม่ แต่ RSI ยกตัวสูงขึ้น ({R[i0]:.0f} → {R[i1]:.0f}) แรงขายเริ่มอ่อน")
        low_a, low_b = min(l[-10:]), min(l[-30:-10])
        if downtrend_ctx and low_a > low_b * 1.01 and px > max(h[-11:-1]):
            add("higher_low", "rev", 1.5, "ยก low + เบรก high",
                "ยกฐาน low สูงขึ้นและเบรก high ของ 10 วันล่าสุด")

    if s200[-1] and n > 210 and s200[-1] > s200[-10]:
        touched = any(l[i] <= s200[i] * 1.015 for i in range(n - 6, n - 1) if s200[i])
        if touched and px >= s200[-1] * 1.02 and c[-1] > c[-2]:
            add("bounce200", "rev", 1.5, "เด้งจาก SMA200", "ลงไปทดสอบเส้น 200 วันแล้วเด้งกลับ เส้นยังชี้ขึ้น")

    if chg is not None and vol_ratio is not None:
        if chg >= 2 and vol_ratio >= 1.5:
            add("vol_thrust", "rev" if downtrend_ctx else "mom", 1.5, "แรงซื้อ+วอลุ่ม",
                f"บวก {chg:.1f}% พร้อมวอลุ่ม {vol_ratio:.1f} เท่าของค่าเฉลี่ย 20 วัน")
        if chg <= -3 and vol_ratio >= 1.5:
            add("vol_dump", "risk", 2.0, "แรงขาย+วอลุ่ม",
                f"ลบ {abs(chg):.1f}% พร้อมวอลุ่ม {vol_ratio:.1f} เท่าของค่าเฉลี่ย 20 วัน")

    if n > 60:
        prev_hi = max(h[-win:-1])
        if px >= prev_hi * 0.995:
            add("hi52", "mom", 2.0, "New High 52W", "ราคาอยู่ที่จุดสูงสุดรอบ 52 สัปดาห์")
        if l[-1] <= min(l[-win:-1]) * 1.005:
            add("lo52", "risk", 2.0, "New Low 52W", "ราคาทำจุดต่ำสุดใหม่รอบ 52 สัปดาห์")
    if s20[-1] and s50[-1] and s200[-1] and px > s20[-1] > s50[-1] > s200[-1]:
        add("stack", "mom", 1.5, "เส้นค่าเฉลี่ยเรียงตัวขาขึ้น", "ราคา > SMA20 > SMA50 > SMA200 แนวโน้มขาขึ้นครบทุกกรอบเวลา")
    r63 = out["r63"]
    if r63 is not None and bench_r63 is not None and r63 - bench_r63 >= 10:
        add("rs", "mom", 1.0, "แข็งกว่าตลาด", f"3 เดือนชนะ S&P 500 อยู่ {r63 - bench_r63:.0f} จุด")
    if out["r21"] is not None and out["r21"] >= 12 and d50 is not None and d50 > 0:
        add("mom21", "mom", 1.0, "1 เดือนแรง", f"1 เดือนล่าสุดบวก {out['r21']:.0f}%")

    if rsi_now is not None and rsi_now >= 75:
        add("overbought", "risk", 1.5, "RSI overbought", f"RSI {rsi_now:.0f} ซื้อมากเกินไป เสี่ยงพักฐาน")
    k = _cross(M, S, 3, up=False)
    if k is not None and M[-1] is not None and M[-1] > 0 and MH[-1] < 0:
        add("macd_dn", "risk", 1.5, "MACD ตัดลง", f"MACD ตัดเส้น Signal ลง {_ago(k)} โมเมนตัมขาขึ้นเริ่มอ่อน")
    if d50 is not None and d50 >= 20:
        add("extended", "risk", 1.0, "ห่างเส้น 50 วันมาก", f"ราคาอยู่เหนือเส้น 50 วัน {d50:.0f}% ไล่ราคาตอนนี้ความเสี่ยงสูง")

    disc, basis = out.get("peDisc"), "P/E"
    if disc is None:
        disc, basis = out.get("psDisc"), "P/S"
    if disc is not None and disc <= -10:
        add("cheap_own", "val", 2.5 if disc <= -20 else 1.5, f"{basis} ต่ำกว่าเฉลี่ย {abs(disc):.0f}%",
            f"{basis} ปัจจุบันต่ำกว่าค่าเฉลี่ย 5 ไตรมาสของตัวเอง {abs(disc):.0f}%")
    if off_hi is not None and off_hi <= -20:
        add("drawdown", "val", 2.5 if off_hi <= -30 else 1.5, f"{off_hi:.0f}% จาก high",
            f"ราคาลงมา {abs(off_hi):.0f}% จากจุดสูงสุด 52 สัปดาห์")
    if rsi_now is not None and rsi_now <= 32:
        add("oversold", "val", 1.5, "RSI oversold", f"RSI {rsi_now:.0f} อยู่ในโซนขายมากเกินไป")
    if d200 is not None and d200 <= -8:
        add("below200", "val", 1.0, "ต่ำกว่า SMA200", f"ราคาต่ำกว่าเส้น 200 วัน {abs(d200):.0f}%")
    if pos52 <= 20:
        add("low_range", "val", 1.0, "โซนล่างของกรอบ 52W", f"ราคาอยู่ที่ {pos52:.0f}% ของกรอบราคา 52 สัปดาห์")

    out["sig"] = sig
    out["_ctx"] = downtrend_ctx
    out["_trend"] = (s20[-1], s50[-1], s200[-1])
    out["_rsiUp"] = bool(rsi_now is not None and R[-4] is not None and rsi_now > R[-4])
    return out


EVENTS = {"macd_up", "rsi_recover", "reclaim20", "reclaim50", "reclaim200", "golden", "bull_div",
          "higher_low", "bounce200", "vol_thrust", "hi52"}


def finalize(stocks):
    """Second pass: sector-relative valuation, scores, verdict, Thai note."""
    by_sec = {}
    for s in stocks:
        if s.get("pe"):
            by_sec.setdefault(s["sec"], []).append(s["pe"])
    med = {k: median(v) for k, v in by_sec.items() if len(v) >= 4}

    for s in stocks:
        sig = s["sig"]
        m = med.get(s["sec"])
        if m and s.get("pe") and s["pe"] <= m * 0.75:
            sig.append({"k": "cheap_sector", "kind": "val", "w": 1.0, "t": "P/E ต่ำกว่ากลุ่ม",
                        "d": f"P/E {s['pe']:.0f} เท่า ต่ำกว่าค่ากลางของกลุ่ม ({m:.0f} เท่า)"})
        w = lambda kind: sum(x["w"] for x in sig if x["kind"] == kind)
        rev_raw, mom, val, risk = w("rev"), w("mom"), w("val"), w("risk")
        ctx = s.pop("_ctx")
        rev = rev_raw if ctx else 0.0
        if not ctx:
            mom += rev_raw * 0.5
        anchor = any(x["k"] in ("cheap_own", "drawdown") for x in sig)
        val_list = val if anchor else 0.0
        raw = 3.5 * rev + 2 * val_list + 3 * mom - 5 * risk + (6 if rev >= 3 and val_list >= 2.5 else 0)
        total = 50 + 45 * math.tanh(raw / 24)
        s20, s50, s200 = s.pop("_trend")
        px = s["px"]
        rsi_up = s.pop("_rsiUp")
        if rev >= 3:
            verdict = ("TURN", "กำลังกลับตัวขึ้น")
        elif s50 and s200 and px > s50 > s200 and (not s20 or px > s20):
            verdict = ("UP", "ขาขึ้น")
        elif s50 and s200 and px < s50 < s200:
            verdict = ("DOWN", "ขาลง")
        elif s50 and s200 and s200 < px < s50:
            verdict = ("PULL", "พักตัวในขาขึ้น")
        elif s50 and s200 and s50 < px < s200:
            verdict = ("RECOV", "ฟื้นตัว")
        else:
            verdict = ("SIDE", "ไซด์เวย์")
        stable = (s.get("r5") or 0) >= 0 and rsi_up
        if rev >= 3 and val_list >= 2.5:
            setup = "ถูก + กลับตัว"
        elif rev >= 3:
            setup = "กลับตัว"
        elif mom >= 3.5:
            setup = "โมเมนตัม"
        elif val_list >= 3:
            setup = "เริ่มถูก"
        else:
            setup = "สัญญาณบวก"
        top = sorted(sig, key=lambda x: -x["w"])
        bull = [x["d"] for x in top if x["kind"] != "risk"][:3]
        bear = [x["d"] for x in top if x["kind"] == "risk"][:2]
        note = " · ".join(bull)
        if val_list >= 3 and rev < 3:
            note += " — ราคาเริ่มนิ่งแล้ว รอสัญญาณยืนยันการกลับตัว" if stable else " — ยังไม่มีสัญญาณกลับตัว ระวังรับมีดที่กำลังตก"
        if bear:
            note += (" | ข้อควรระวัง: " if note else "ข้อควรระวัง: ") + " · ".join(bear)
        s.update({
            "score": int(max(1, min(99, round(total)))),
            "sc": {"rev": round(rev, 1), "mom": round(mom, 1), "val": round(val_list, 1), "risk": round(risk, 1)},
            "v": verdict[0], "vt": verdict[1], "setup": setup, "note": note, "stable": stable,
            "fresh": any(x["k"] in EVENTS for x in sig),
        })
    return stocks


def agent_lists(stocks, cap=12):
    def pick(cond, key):
        return [s["s"] for s in sorted((s for s in stocks if cond(s)), key=key)][:cap]
    return {
        "ideas": pick(lambda s: s["fresh"] and s["score"] >= 62 and s["sc"]["risk"] < 2.5, lambda s: -s["score"]),
        "value": pick(lambda s: s["sc"]["val"] >= 3, lambda s: (-s["sc"]["val"], s.get("offHi") or 0)),
        "reversal": pick(lambda s: s["sc"]["rev"] >= 3, lambda s: (-s["sc"]["rev"], -s["score"])),
        "momentum": pick(lambda s: s["sc"]["mom"] >= 3.5 and s["sc"]["risk"] < 2.5, lambda s: (-s["sc"]["mom"], -(s.get("r21") or 0))),
        "risk": pick(lambda s: s["sc"]["risk"] >= 2.5, lambda s: -s["sc"]["risk"]),
    }


def feed(stocks, cap=40):
    """Fresh events across the universe, heaviest first."""
    rows = []
    for s in stocks:
        for x in s["sig"]:
            if x["k"] in EVENTS or x["kind"] == "risk":
                rows.append({"s": s["s"], "k": x["k"], "kind": x["kind"], "w": x["w"], "t": x["t"], "d": x["d"]})
    rows.sort(key=lambda r: (-r["w"], r["s"]))
    return rows[:cap]


def brief(stocks, macro, sectors, lists):
    by = {m["s"]: m for m in macro}
    spx, ndq, vix = by.get("^GSPC"), by.get("^IXIC"), by.get("^VIX")
    adv = sum(1 for s in stocks if (s["chg"] or 0) > 0)
    dec = sum(1 for s in stocks if (s["chg"] or 0) < 0)
    a50 = 100 * sum(1 for s in stocks if (s["d50"] or 0) > 0) / len(stocks)
    a200 = 100 * sum(1 for s in stocks if (s["d200"] or 0) > 0) / len(stocks)
    nh = sum(1 for s in stocks if any(x["k"] == "hi52" for x in s["sig"]))
    nl = sum(1 for s in stocks if any(x["k"] == "lo52" for x in s["sig"]))
    vx = vix["px"] if vix else None
    pts = 0
    if spx:
        pts += (spx["d50"] or 0) > 0
        pts += (spx["d200"] or 0) > 0
    pts += a50 >= 55
    if vx is not None:
        pts += vx < 18
        pts -= vx > 25
    regime = "RISK-ON" if pts >= 3 else "NEUTRAL" if pts == 2 else "RISK-OFF"
    regime_th = {"RISK-ON": "ตลาดเปิดรับความเสี่ยง แนวโน้มหลักยังเป็นขาขึ้น",
                 "NEUTRAL": "ตลาดก้ำกึ่ง เลือกหุ้นรายตัวและคุมขนาดการลงทุน",
                 "RISK-OFF": "ตลาดระวังความเสี่ยง ควรรอสัญญาณยืนยันก่อนเพิ่มน้ำหนัก"}[regime]
    vdesc = "" if vx is None else ("ความผันผวนต่ำ" if vx < 15 else "ความผันผวนปกติ" if vx < 20 else "ความผันผวนสูงขึ้น" if vx < 28 else "ตลาดตื่นกลัว")
    lines = []
    if spx:
        t = f"S&P 500 {spx['px']:,.0f} ({spx['chg']:+.2f}%)"
        if ndq:
            t += f" · Nasdaq {ndq['chg']:+.2f}%"
        if vx is not None:
            t += f" · VIX {vx:.1f} {vdesc}"
        lines.append(t)
    lines.append(f"Breadth: บวก {adv} ลบ {dec} ตัว · {a50:.0f}% ยืนเหนือเส้น 50 วัน · {a200:.0f}% เหนือเส้น 200 วัน · New High {nh} / New Low {nl}")
    sec = sorted((x for x in sectors if x.get("chg") is not None), key=lambda x: -x["chg"])
    if sec:
        lines.append(f"กลุ่มนำ {sec[0]['name']} {sec[0]['chg']:+.2f}% · กลุ่มอ่อนสุด {sec[-1]['name']} {sec[-1]['chg']:+.2f}%")
    lines.append(f"Agent สแกน {len(stocks)} ตัว: กลับตัวขาขึ้น {len(lists['reversal'])} · เริ่มถูก {len(lists['value'])} · "
                 f"โมเมนตัมแรง {len(lists['momentum'])} · ควรระวัง {len(lists['risk'])}")
    return {"regime": regime, "headline": regime_th, "lines": lines,
            "breadth": {"adv": adv, "dec": dec, "a50": round(a50), "a200": round(a200), "nh": nh, "nl": nl}}
