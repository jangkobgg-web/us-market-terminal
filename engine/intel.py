"""Market Intelligence layer (v1.1) on top of the existing screening agent.

Everything here is deterministic: numbers are computed first, then turned into Thai text
by fixed rules. No LLM is involved, so the same data always gives the same brief.

  index_trend / regime   BULLISH / SIDEWAYS / BEARISH from SPY, QQQ, DIA, IWM + breadth
  risk                   composite Risk Sentiment Score 0-100
  rotation               sector ETF relative strength and state
  alerts                 unusual stock activity, deduplicated against earlier reports
  events                 scheduled events that can be derived without guessing
  build                  assembles the brief, compares it with the previous report

All weights and thresholds live in CONFIG. research/evaluate.py replays the regime model
with a candidate CONFIG; production values change only by editing this file on purpose.
"""
import copy
import hashlib
import json
import time
from datetime import date, datetime, timedelta, timezone

from . import analysis as A

VERSION = "1.1.0"

CONFIG = {
    "benchmarks": {"SPY": 0.40, "QQQ": 0.25, "DIA": 0.15, "IWM": 0.20},
    "trend_checks": {"ema20": 0.10, "ema50": 0.20, "ema200": 0.25, "golden": 0.20, "slope50": 0.15, "r63": 0.10},
    "slope50_pct": 0.5,          # 20-day change of EMA50 that counts as rising / falling
    "r63_pct": 3.0,              # 3-month return that counts as up / down
    "breadth_weight": 0.15,      # share of the regime score taken by market breadth
    "regime_bull": 0.35,
    "regime_bear": -0.35,
    "regime_hysteresis": 0.08,   # keep yesterday's regime unless the score clears the line by this much
    "risk_weights": {"trend": 30, "momentum": 10, "breadth": 25, "volatility": 20, "macro": 15},
    "risk_on": 62,
    "risk_off": 40,
    "alert_min_points": 2,
    "alert_max": 12,
    "alert_max_per_category": 4,
    "alert_eval_days": 5,
    "history_max": 260,
}

DEFENSIVE = {"Consumer Staples", "Utilities", "Health Care", "Real Estate"}
TH_REGIME = {"BULLISH": "ขาขึ้น", "SIDEWAYS": "ไซด์เวย์/พักตัว", "BEARISH": "ขาลง"}
TH_CONF = {"HIGH": "สูง", "MEDIUM": "ปานกลาง", "LOW": "ต่ำ"}


def _sg(x, d=1):
    return "—" if x is None else f"{x:+.{d}f}%"


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def _day_of(ts, offset=-18000):
    d = datetime.fromtimestamp(ts + offset, tz=timezone.utc)
    return d.year * 10000 + d.month * 100 + d.day


def _ret(c, k):
    return A.pct(c[-1], c[-1 - k]) if len(c) > k else None


# ---------- 1. market regime ----------

def index_trend(H, cfg=CONFIG):
    """Trend score in [-1, 1] for one index from EMA structure. None when history is too short."""
    c = (H or {}).get("c") or []
    if len(c) < 60:
        return None
    px = c[-1]
    e20, e50 = A.ema(c, 20), A.ema(c, 50)
    e200 = A.ema(c, 200) if len(c) >= 200 else None
    w = cfg["trend_checks"]
    votes = {"ema20": 1 if px > e20[-1] else -1, "ema50": 1 if px > e50[-1] else -1}
    slope = A.pct(e50[-1], e50[-21]) if e50[-21] else None
    if slope is not None:
        votes["slope50"] = 1 if slope > cfg["slope50_pct"] else -1 if slope < -cfg["slope50_pct"] else 0
    r63 = _ret(c, 63)
    if r63 is not None:
        votes["r63"] = 1 if r63 > cfg["r63_pct"] else -1 if r63 < -cfg["r63_pct"] else 0
    if e200:
        votes["ema200"] = 1 if px > e200[-1] else -1
        votes["golden"] = 1 if e50[-1] > e200[-1] else -1
    used = sum(w[k] for k in votes)
    score = sum(w[k] * v for k, v in votes.items()) / used
    cls = "BULLISH" if score >= cfg["regime_bull"] else "BEARISH" if score <= cfg["regime_bear"] else "SIDEWAYS"
    return {
        "score": round(score, 2), "cls": cls, "px": round(px, 2),
        "d20": round(A.pct(px, e20[-1]), 1), "d50": round(A.pct(px, e50[-1]), 1),
        "d200": round(A.pct(px, e200[-1]), 1) if e200 else None,
        "golden": (e50[-1] > e200[-1]) if e200 else None,
        "slope50": round(slope, 1) if slope is not None else None,
        "r5": _rnd(_ret(c, 5)), "r21": _rnd(_ret(c, 21)), "r63": _rnd(r63),
        "complete": bool(e200),
    }


def _rnd(x, d=1):
    return None if x is None else round(x, d)


def breadth(stock_hists):
    """Participation across the tracked universe, from EMA50 / EMA200 and 52-week extremes."""
    n = a50 = a200 = n200 = adv = dec = nh = nl = 0
    for H in stock_hists:
        c = (H or {}).get("c") or []
        if len(c) < 60:
            continue
        n += 1
        px = c[-1]
        a50 += px > A.ema(c, 50)[-1]
        if len(c) >= 200:
            n200 += 1
            a200 += px > A.ema(c, 200)[-1]
        adv += px > c[-2]
        dec += px < c[-2]
        win = min(len(c), 252)
        nh += px >= max(H["h"][-win:]) * 0.995
        nl += px <= min(H["l"][-win:]) * 1.005
    if not n:
        return None
    return {"n": n, "a50": round(100 * a50 / n), "a200": round(100 * a200 / n200) if n200 else None,
            "adv": adv, "dec": dec, "nh": nh, "nl": nl}


def regime(trends, br, prev=None, cfg=CONFIG):
    """Composite regime from the benchmark trends (+ breadth). `trends` maps symbol -> index_trend()."""
    have = {s: t for s, t in trends.items() if t}
    if not have:
        return None
    wsum = sum(cfg["benchmarks"][s] for s in have)
    idx = sum(cfg["benchmarks"][s] * t["score"] for s, t in have.items()) / wsum
    bscore = None
    if br and br.get("a200") is not None:
        bscore = _clamp((br["a200"] - 50) / 25.0, -1, 1)
    comp = idx if bscore is None else (1 - cfg["breadth_weight"]) * idx + cfg["breadth_weight"] * bscore
    cls = "BULLISH" if comp >= cfg["regime_bull"] else "BEARISH" if comp <= cfg["regime_bear"] else "SIDEWAYS"
    held = False
    if prev and prev.get("cls") and prev["cls"] != cls:
        line = cfg["regime_bull"] if "BULLISH" in (cls, prev["cls"]) and "BEARISH" not in (cls, prev["cls"]) else cfg["regime_bear"]
        if {cls, prev["cls"]} == {"BULLISH", "BEARISH"}:
            line = None  # a full flip is never held back
        if line is not None and abs(comp - line) < cfg["regime_hysteresis"]:
            cls, held = prev["cls"], True

    sign = lambda x: 1 if x >= cfg["regime_bull"] else -1 if x <= cfg["regime_bear"] else 0
    agree = sum(1 for t in have.values() if sign(t["score"]) == sign(comp)) / len(have)
    nearest = min(abs(comp - cfg["regime_bull"]), abs(comp - cfg["regime_bear"]))
    complete = len(have) / len(cfg["benchmarks"]) * (1.0 if bscore is not None else 0.8)
    conf = 0.35 * min(1.0, nearest / 0.3) + 0.45 * agree + 0.20 * complete
    classes = {t["cls"] for t in have.values()}
    if {"BULLISH", "BEARISH"} <= classes:
        conf -= 0.2      # indices point in opposite directions: never call that high confidence
    if held:
        conf -= 0.1
    conf_l = "HIGH" if conf >= 0.7 else "MEDIUM" if conf >= 0.45 else "LOW"

    ev, con = [], []
    for s, t in have.items():
        pos = "เหนือ" if (t["d200"] or 0) > 0 else "ใต้"
        txt = (f"{s} อยู่{pos} EMA200 {_sg(t['d200'])} · EMA50 {'เหนือ' if t['golden'] else 'ใต้'} EMA200 · 3 เดือน {_sg(t['r63'])}"
               if t["d200"] is not None else f"{s} เทียบ EMA50 {_sg(t['d50'])} (ประวัติไม่พอคำนวณ EMA200)")
        (ev if sign(t["score"]) == sign(comp) else con).append(txt)
    above = [s for s, t in have.items() if (t["d200"] or 0) > 0]
    below = [s for s, t in have.items() if t["d200"] is not None and t["d200"] <= 0]
    if above and below:
        con.insert(0, f"{', '.join(above)} ยืนเหนือ EMA200 แต่ {', '.join(below)} อยู่ใต้ ดัชนีหลักยังไม่ยืนยันทิศทางเดียวกัน")
    if br:
        txt = f"Breadth: {br['a50']}% ของหุ้นที่ติดตามอยู่เหนือ EMA50" + (f" และ {br['a200']}% เหนือ EMA200" if br.get("a200") is not None else "")
        strong = br.get("a200") is not None and br["a200"] >= 55
        weak = br.get("a200") is not None and br["a200"] <= 45
        (ev if (strong and comp > 0) or (weak and comp < 0) else con if (weak and comp > 0) or (strong and comp < 0) else ev).append(txt)
    if held:
        con.append(f"คะแนนแตะเส้นแบ่งแล้ว ({comp:+.2f}) แต่ยังไม่ทะลุชัดเจน จึงคงสถานะเดิมไว้ก่อน")
    return {"cls": cls, "th": TH_REGIME[cls], "score": round(comp, 2), "indexScore": round(idx, 2),
            "confidence": conf_l, "confScore": round(conf, 2), "evidence": ev, "conflicts": con,
            "indices": have, "held": held, "missing": [s for s in cfg["benchmarks"] if s not in have]}


# ---------- 2. risk sentiment ----------

def risk(trends, br, vix, tnx, dxy, cfg=CONFIG):
    """Risk Sentiment Score 0-100. Components with no data are dropped and the weights renormalised."""
    comps, missing = [], []

    def add(key, name, score, detail):
        comps.append({"k": key, "name": name, "score": round(_clamp(score, 0, 100)), "w": cfg["risk_weights"][key], "detail": detail})

    eq = [trends[s] for s in ("SPY", "QQQ", "IWM") if trends.get(s)]
    trend_score = None
    if eq:
        trend_score = (sum(t["score"] for t in eq) / len(eq) + 1) * 50
        add("trend", "แนวโน้มดัชนี", trend_score, " · ".join(f"{s} {trends[s]['score']:+.2f}" for s in ("SPY", "QQQ", "IWM") if trends.get(s)))
    else:
        missing.append("แนวโน้มดัชนี (SPY/QQQ/IWM)")
    spy = trends.get("SPY")
    if spy and spy.get("r21") is not None:
        add("momentum", "โมเมนตัม 1 เดือน", 50 + spy["r21"] * 5, f"SPY 1 เดือน {_sg(spy['r21'])}")
    else:
        missing.append("โมเมนตัม SPY")
    if br:
        parts = [br["a50"]] + ([br["a200"]] if br.get("a200") is not None else [])
        parts.append(50 + 50 * (br["nh"] - br["nl"]) / max(br["nh"] + br["nl"], 5))
        add("breadth", "Breadth", sum(parts) / len(parts),
            f"{br['a50']}% เหนือ EMA50 · {br.get('a200', '—')}% เหนือ EMA200 · New High {br['nh']} / Low {br['nl']} · บวก {br['adv']} ลบ {br['dec']}")
    else:
        missing.append("Breadth")
    vc = (vix or {}).get("c") or []
    if len(vc) > 6:
        lvl, ch5 = vc[-1], vc[-1] - vc[-6]
        base = 100 - (lvl - 12) * 6.25 if lvl <= 20 else 50 - (lvl - 20) * (50 / 15.0)
        add("volatility", "ความผันผวน (VIX)", base - _clamp(ch5 * 2, -10, 10),
            f"VIX {lvl:.1f} · เปลี่ยน 5 วัน {ch5:+.1f} จุด")
    else:
        missing.append("VIX")
    macro, notes = [], []
    tc = (tnx or {}).get("c") or []
    if len(tc) > 22:
        dbp = (tc[-1] - tc[-22]) * 100
        macro.append(50 - _clamp(dbp / 50.0, -1, 1) * 25)
        notes.append(f"US10Y {tc[-1]:.2f}% ({dbp:+.0f} bp ใน 1 เดือน)")
    else:
        missing.append("US 10Y yield")
    dc = (dxy or {}).get("c") or []
    if len(dc) > 22:
        r = A.pct(dc[-1], dc[-22])
        macro.append(50 - _clamp(r / 3.0, -1, 1) * 25)
        notes.append(f"DXY {dc[-1]:.1f} ({_sg(r)} ใน 1 เดือน)")
    else:
        missing.append("DXY")
    if macro:
        m = sum(macro) / len(macro)
        if m < 50 and trend_score is not None and trend_score >= 65:
            m = 50 - (50 - m) / 2   # stocks are absorbing the macro headwind: halve the penalty
            notes.append("หุ้นยังแข็งแรงแม้ yield/ดอลลาร์ขึ้น จึงลดน้ำหนักแรงกดดันลงครึ่งหนึ่ง")
        add("macro", "Macro (yield, ดอลลาร์)", m, " · ".join(notes))
    if not comps:
        return None
    wsum = sum(c["w"] for c in comps)
    for c in comps:
        c["wUsed"] = round(100 * c["w"] / wsum)
    score = round(sum(c["score"] * c["w"] for c in comps) / wsum)
    label = "RISK-ON" if score >= cfg["risk_on"] else "RISK-OFF" if score <= cfg["risk_off"] else "NEUTRAL"
    ranked = sorted(comps, key=lambda c: abs(c["score"] - 50) * c["w"], reverse=True)
    drivers = [f"{c['name']} {c['score']}/100 ({'หนุน' if c['score'] >= 50 else 'กดดัน'}): {c['detail']}" for c in ranked[:3]]
    return {"score": score, "label": label, "components": comps, "missing": missing, "drivers": drivers,
            "coverage": round(100 * wsum / sum(cfg["risk_weights"].values()))}


# ---------- 3. sector rotation ----------

def rotation(etfs, spy, cfg=CONFIG):
    """`etfs` maps sector name -> (symbol, history). Relative strength is measured against SPY."""
    sc = (spy or {}).get("c") or []
    if len(sc) < 70:
        return None
    s5, s21, s63 = _ret(sc, 5), _ret(sc, 21), _ret(sc, 63)
    rows = []
    for name, (sym, H) in etfs.items():
        c = (H or {}).get("c") or []
        if len(c) < 70:
            continue
        px, e50 = c[-1], A.ema(c, 50)[-1]
        e200 = A.ema(c, 200)[-1] if len(c) >= 200 else None
        r5, r21, r63 = _ret(c, 5), _ret(c, 21), _ret(c, 63)
        rel5, rel21, rel63 = r5 - s5, r21 - s21, r63 - s63
        accel = rel21 - rel63 / 3.0          # last month vs the 3-month monthly pace
        rsi = A.rsi(c)[-1]
        above50, above200 = px > e50, (px > e200) if e200 else None
        if rel63 > 0 and rel21 >= -1 and above50:
            state, th = "STRONG", "แข็งแรง"
        elif rel63 > 0:
            state, th = "WEAKENING", "เริ่มอ่อนแรง"
        elif rel21 >= 1.5 and above200 is False and (rsi < 40 or r63 < -8):
            state, th = "RECOVERING", "oversold เริ่มฟื้น"
        elif rel21 >= 1.5:
            state, th = "IMPROVING", "กำลังดีขึ้น"
        else:
            state, th = "WEAK", "อ่อนแอ"
        rows.append({"name": name, "etf": sym, "r5": _rnd(r5), "r21": _rnd(r21), "r63": _rnd(r63),
                     "rel21": _rnd(rel21), "rel63": _rnd(rel63), "accel": _rnd(accel),
                     "above50": above50, "above200": above200, "state": state, "th": th,
                     "strength": round(0.5 * rel63 + 0.3 * rel21 + 0.2 * rel5, 2),
                     "defensive": name in DEFENSIVE})
    if not rows:
        return None
    rows.sort(key=lambda r: -r["strength"])
    core = [r for r in rows if r["name"] != "Semiconductors"]
    obs = []
    dfn = [r["rel21"] for r in core if r["defensive"]]
    cyc = [r["rel21"] for r in core if not r["defensive"]]
    tilt = None
    if dfn and cyc:
        diff = sum(dfn) / len(dfn) - sum(cyc) / len(cyc)
        if diff >= 2:
            tilt = "DEFENSIVE"
            obs.append(f"เงินหมุนเข้ากลุ่ม defensive: 1 เดือนล่าสุดชนะกลุ่ม cyclical/growth เฉลี่ย {diff:.1f} จุด")
        elif diff <= -2:
            tilt = "CYCLICAL"
            obs.append(f"เงินหมุนเข้ากลุ่ม cyclical/growth: 1 เดือนล่าสุดชนะกลุ่ม defensive เฉลี่ย {-diff:.1f} จุด")
        else:
            obs.append(f"ยังไม่เห็นการหมุนกลุ่มชัดเจนระหว่าง defensive กับ cyclical (ต่างกัน {abs(diff):.1f} จุดใน 1 เดือน)")
    for st, label in (("IMPROVING", "กำลังได้โมเมนตัม"), ("WEAKENING", "กำลังเสียโมเมนตัม"), ("RECOVERING", "oversold แต่เริ่มฟื้น")):
        hit = [r for r in rows if r["state"] == st]
        if hit:
            obs.append(f"{label}: " + ", ".join(f"{r['name']} (1 เดือนเทียบ SPY {_sg(r['rel21'])})" for r in hit[:3]))
    return {"rows": rows, "top": [r["name"] for r in core[:3]], "bottom": [r["name"] for r in core[-3:]][::-1],
            "tilt": tilt, "observations": obs}


# ---------- 4. unusual stock activity ----------

CAT_TH = {
    "MOMENTUM BREAKOUT": ("ทะลุแนวต้าน", "ราคาปิดเหนือ high ของ 60 วันล่าสุด แสดงว่าแรงซื้อชนะแรงขายที่เคยกดไว้",
                          "ถ้ายืนเหนือแนวเดิมได้ต่อ มักเป็นจุดเริ่มของขาขึ้นรอบใหม่ ถ้าหลุดกลับลงมาเร็วเป็นสัญญาณหลอก"),
    "OPPORTUNITY WATCH": ("เริ่มฟื้นหลังอ่อนตัวนาน", "ราคากลับขึ้นเหนือเส้นค่าเฉลี่ยสำคัญหลังอยู่ใต้เส้นมานาน",
                          "เป็นสัญญาณแรกของการเปลี่ยนแนวโน้ม ควรรอดูว่ายืนได้หลายวันหรือไม่"),
    "RELATIVE STRENGTH IMPROVEMENT": ("แข็งกว่าตลาดชัดขึ้น", "ผลตอบแทนเทียบ SPY เร่งตัวขึ้นกว่าช่วง 3 เดือนก่อน",
                                      "เงินกำลังไหลเข้าหุ้นตัวนี้มากกว่าตลาด มักนำหน้าการทำ high ใหม่"),
    "UNUSUAL VOLUME": ("วอลุ่มผิดปกติ", "วอลุ่มสูงกว่าค่าเฉลี่ย 20 วันหลายเท่า มักมีข่าวหรือรายใหญ่เข้าออก",
                       "ทิศทางราคาในวันเดียวกันบอกว่าเป็นแรงซื้อหรือแรงขาย ควรหาสาเหตุก่อนตัดสินใจ"),
    "WEAKNESS WARNING": ("อ่อนแอผิดปกติ", "ราคาลงแรงเกินความผันผวนปกติของตัวเอง หรืออ่อนกว่าตลาดมาก",
                         "อาจเป็นข่าวเฉพาะตัวหรือจุดเริ่มของการปรับฐาน ยังไม่ใช่สัญญาณขายโดยอัตโนมัติ"),
    "DOWNTREND RISK": ("เสี่ยงเป็นขาลง", "ราคาหลุดแนวรับหรือเส้นค่าเฉลี่ยสำคัญ",
                       "โครงสร้างขาขึ้นเสียหาย ความเสี่ยงขาลงสูงขึ้นจนกว่าจะกลับมายืนเหนือแนวเดิม"),
}
BULL_CATS = {"MOMENTUM BREAKOUT", "OPPORTUNITY WATCH", "RELATIVE STRENGTH IMPROVEMENT"}
BEAR_CATS = {"WEAKNESS WARNING", "DOWNTREND RISK"}


def _atr_pct(H, n=14):
    c, h, l = H["c"], H["h"], H["l"]
    if len(c) <= n + 1:
        return None
    tr = [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(len(c) - n, len(c))]
    return sum(tr) / n / c[-1] * 100


def alerts(stocks, hist, spy, regime_cls, as_of, cfg=CONFIG):
    """At most one alert per stock: the condition with the most supporting evidence."""
    sc = (spy or {}).get("c") or []
    s21, s63 = (_ret(sc, 21), _ret(sc, 63)) if len(sc) > 64 else (None, None)
    out = []
    for s in stocks:
        H = hist.get(s["s"])
        if not H or len(H["c"]) < 70:
            continue
        c, h, l, o = H["c"], H["h"], H["l"], H["o"]
        px, chg, vr = c[-1], s.get("chg") or 0.0, s.get("volR")
        atr = _atr_pct(H)
        if not atr:
            continue
        move, gap = chg / atr, (o[-1] / c[-2] - 1) * 100 / atr
        e50 = A.ema(c, 50)[-1]
        e200 = A.ema(c, 200)[-1] if len(c) >= 200 else None
        keys = {x["k"] for x in s.get("sig", [])}
        res, sup = max(h[-61:-1]), min(l[-61:-1])
        rel21 = s["r21"] - s21 if s.get("r21") is not None and s21 is not None else None
        rel63 = s["r63"] - s63 if s.get("r63") is not None and s63 is not None else None
        vtxt = f"วอลุ่ม {vr:.1f}x" if vr is not None else "ไม่มีข้อมูลวอลุ่ม"
        cand = []
        if px > res:
            cand.append(("MOMENTUM BREAKOUT", 1 + (vr is not None and vr >= 1.3) + ("hi52" in keys) + (move >= 1), move,
                         f"ปิด {px:,.2f} เหนือ high 60 วัน ({res:,.2f}) · {vtxt} · ขยับ {move:+.1f} ATR" + (" · high ใหม่ 52 สัปดาห์" if "hi52" in keys else "")))
        rec = "reclaim200" in keys or "reclaim50" in keys
        if rec:
            which = "200" if "reclaim200" in keys else "50"
            cand.append(("OPPORTUNITY WATCH", 1 + ("reclaim200" in keys) + (vr is not None and vr >= 1.3) + (s.get("sc", {}).get("val", 0) >= 2.5), abs(s.get("offHi") or 0) / 10,
                         f"กลับยืนเหนือเส้น {which} วันหลังอยู่ใต้เส้น 15+ จาก 20 วัน · ห่าง high 52W {_sg(s.get('offHi'))} · {vtxt}"))
        if rel21 is not None and rel63 is not None and rel21 >= 10 and rel21 - rel63 / 3.0 >= 6 and px > e50:
            cand.append(("RELATIVE STRENGTH IMPROVEMENT", 1 + (rel21 >= 15) + (e200 is not None and px > e200), (rel21 - rel63 / 3.0) / 10,
                         f"1 เดือนชนะ SPY {rel21:+.1f} จุด (3 เดือน {rel63:+.1f}) · ราคาเหนือ EMA50"))
        if vr is not None and vr >= 2:
            cand.append(("UNUSUAL VOLUME", 1 + (vr >= 3) + (abs(move) >= 1.5), vr,
                         f"วอลุ่ม {vr:.1f}x ของค่าเฉลี่ย 20 วัน · ราคา {_sg(chg, 2)} ({move:+.1f} ATR)"))
        weak = []
        if move <= -2:
            weak.append((2 + (vr is not None and vr >= 1.5), f"ลง {_sg(chg, 2)} เท่ากับ {abs(move):.1f} ATR · {vtxt}"))
        if gap <= -1.5:
            weak.append((2, f"เปิดกระโดดลง {gap * atr:+.1f}% ({abs(gap):.1f} ATR)"))
        if regime_cls == "BULLISH" and rel21 is not None and rel21 <= -10 and px < e50:
            weak.append((2 + (e200 is not None and px < e200), f"ตลาดเป็นขาขึ้นแต่ 1 เดือนแพ้ SPY {rel21:+.1f} จุด และอยู่ใต้ EMA50"))
        if weak:
            best = max(weak)
            cand.append(("WEAKNESS WARNING", best[0], abs(move), best[1]))
        broke = [k for k in ("lose200", "lose50", "death", "lo52") if k in keys]
        if broke or px < sup:
            names = {"lose200": "หลุดเส้น 200 วัน", "lose50": "หลุดเส้น 50 วัน", "death": "Death Cross", "lo52": "low ใหม่ 52 สัปดาห์"}
            ev = [names[k] for k in broke] + ([f"ปิด {px:,.2f} ต่ำกว่า low 60 วัน ({sup:,.2f})"] if px < sup else [])
            cand.append(("DOWNTREND RISK", len(ev) + (vr is not None and vr >= 1.5), abs(move), " · ".join(ev) + f" · {vtxt}"))
        if not cand:
            continue
        cat, pts, mag, ev = max(cand, key=lambda x: (x[1], x[2]))
        if pts < cfg["alert_min_points"]:
            continue
        cond, why, interp = CAT_TH[cat]
        out.append({"id": f"{s['s']}:{cat}", "s": s["s"], "n": s.get("n", s["s"]), "cat": cat, "cond": cond,
                    "evidence": ev, "why": why, "interp": interp, "points": int(pts), "mag": round(mag, 2),
                    "severity": "HIGH" if pts >= 4 else "MEDIUM" if pts >= 3 else "LOW",
                    "px": px, "ts": as_of})
    out.sort(key=lambda a: (-a["points"], -a["mag"], a["s"]))
    kept, per_cat = [], {}
    for a in out:     # keep the list varied: no single condition may crowd out the rest
        if per_cat.get(a["cat"], 0) < cfg["alert_max_per_category"]:
            per_cat[a["cat"]] = per_cat.get(a["cat"], 0) + 1
            kept.append(a)
    return kept[:cfg["alert_max"]]


# ---------- 5. scheduled events (derived by rule, never guessed) ----------

def _easter(y):
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    hh = (19 * a + b - d - g + 15) % 30
    j, k = c // 4, c % 4
    m = (a + 11 * hh) // 319
    r = (2 * e + 2 * j - k - hh + m + 32) % 7
    mo = (hh - m + r + 90) // 25
    return date(y, mo, (hh - m + r + mo + 19) % 32)


def _nth(y, m, wd, n):
    d = date(y, m, 1)
    d += timedelta((wd - d.weekday()) % 7)
    return d + timedelta(7 * (n - 1))


def _observed(d):
    return d - timedelta(1) if d.weekday() == 5 else d + timedelta(1) if d.weekday() == 6 else d


def nyse_holidays(y):
    last_mon_may = max(d for d in (date(y, 5, 31) - timedelta(i) for i in range(7)) if d.weekday() == 0)
    ny = date(y, 1, 1)
    out = {
        _nth(y, 1, 0, 3): "Martin Luther King Jr. Day", _nth(y, 2, 0, 3): "Presidents' Day",
        _easter(y) - timedelta(2): "Good Friday", last_mon_may: "Memorial Day",
        _observed(date(y, 6, 19)): "Juneteenth", _observed(date(y, 7, 4)): "Independence Day",
        _nth(y, 9, 0, 1): "Labor Day", _nth(y, 11, 3, 4): "Thanksgiving", _observed(date(y, 12, 25)): "Christmas Day",
    }
    if ny.weekday() != 5:   # a Saturday New Year's Day is not observed on the Friday before
        out[ny + timedelta(1) if ny.weekday() == 6 else ny] = "New Year's Day"
    return out


def events(today, manual=None, days=7):
    """Scheduled events in the next `days` days: computed market-calendar rules + user-maintained entries."""
    hol = {}
    for y in (today.year, today.year + 1):
        hol.update(nyse_holidays(y))
    is_open = lambda d: d.weekday() < 5 and d not in hol
    end = today + timedelta(days)
    rows = []
    d = today
    while d <= end:
        if d in hol:
            rows.append({"date": d.isoformat(), "name": f"ตลาดหุ้นสหรัฐปิดทำการ ({hol[d]})", "impact": "ไม่มีการซื้อขาย สภาพคล่องวันก่อนและหลังมักบาง",
                         "scope": "ทั้งตลาด", "source": "คำนวณจากกฎวันหยุด NYSE", "kind": "computed"})
        third_fri = _nth(d.year, d.month, 4, 3)
        opex = third_fri if is_open(third_fri) else third_fri - timedelta(1)
        if d == opex:
            quad = d.month in (3, 6, 9, 12)
            rows.append({"date": d.isoformat(), "name": "Options expiration รายเดือน" + (" (Triple Witching)" if quad else ""),
                         "impact": "วอลุ่มและความผันผวนช่วงท้ายวันมักสูงกว่าปกติ", "scope": "ทั้งตลาด",
                         "source": "คำนวณจากกฎวันศุกร์ที่ 3 ของเดือน", "kind": "computed"})
        nxt = d + timedelta(1)
        while not is_open(nxt):
            nxt += timedelta(1)
        if is_open(d) and nxt.month != d.month and d.month in (3, 6, 9, 12):
            rows.append({"date": d.isoformat(), "name": "วันทำการสุดท้ายของไตรมาส" + ("และของปี" if d.month == 12 else ""),
                         "impact": "กองทุนปรับพอร์ตสิ้นงวด ราคาช่วงท้ายวันอาจแกว่งจากแรงซื้อขายเชิงเทคนิค", "scope": "ทั้งตลาด",
                         "source": "คำนวณจากปฏิทินวันทำการ", "kind": "computed"})
        d += timedelta(1)
    for m in manual or []:
        try:
            md = date.fromisoformat(m["date"])
        except (KeyError, ValueError, TypeError):
            continue
        if today <= md <= end and m.get("name"):
            rows.append({"date": md.isoformat(), "name": m["name"], "impact": m.get("impact", ""), "scope": m.get("scope", ""),
                         "source": m.get("source", "config/events.json"), "kind": "manual"})
    rows.sort(key=lambda r: r["date"])
    return {"window": [today.isoformat(), end.isoformat()], "scheduled": rows, "manualCount": len(manual or []),
            "coverage": "ครอบคลุมเฉพาะวันหยุดตลาด, options expiration, สิ้นไตรมาส และรายการที่ใส่เองใน config/events.json "
                        "ยังไม่มีวันประกาศงบ, ตัวเลขเศรษฐกิจ และการประชุม Fed เพราะแหล่งข้อมูลปัจจุบันไม่ให้ปฏิทินเหล่านี้"}


def observations(reg, rsk, rot, br, alist, limit=5):
    """Things worth watching next week, each tied to a number in the data. Labelled as agent-derived."""
    cand = []
    for name, key, pr in (("EMA200", "d200", 9), ("EMA50", "d50", 7)):
        near = [(s, t[key]) for s, t in (reg or {}).get("indices", {}).items() if t.get(key) is not None and abs(t[key]) <= 1.5]
        if near:
            cand.append((pr, ", ".join(f"{s} ({_sg(d)})" for s, d in near) + f" อยู่ใกล้ {name} การยืนหรือหลุดเส้นนี้จะเปลี่ยนน้ำหนักของแนวโน้ม"))
    if reg and reg["conflicts"]:
        cand.append((8, "สัญญาณขัดแย้งหลัก: " + reg["conflicts"][0]))
    if rsk:
        gap_on, gap_off = rsk["score"] - CONFIG["risk_on"], rsk["score"] - CONFIG["risk_off"]
        if abs(gap_on) <= 5:
            cand.append((7, f"Risk score {rsk['score']} อยู่ใกล้เส้น Risk-on ({CONFIG['risk_on']}) การเปลี่ยนแปลงเล็กน้อยทำให้สถานะเปลี่ยนได้"))
        if abs(gap_off) <= 5:
            cand.append((8, f"Risk score {rsk['score']} อยู่ใกล้เส้น Risk-off ({CONFIG['risk_off']})"))
        v = next((c for c in rsk["components"] if c["k"] == "volatility"), None)
        if v and v["score"] <= 40:
            cand.append((8, "ความผันผวนสูง: " + v["detail"]))
    if br and 45 <= br["a50"] <= 55:
        cand.append((6, f"Breadth ก้ำกึ่ง: {br['a50']}% ของหุ้นอยู่เหนือ EMA50 ทิศทางของตัวเลขนี้จะบอกว่าตลาดกว้างขึ้นหรือแคบลง"))
    if rot:
        for o in rot["observations"][1:3]:
            cand.append((6, "กลุ่ม" + o))
        if rot["tilt"]:
            cand.append((7, rot["observations"][0]))
    hi = [a for a in alist if a["severity"] == "HIGH"][:3]
    if hi:
        cand.append((6, "หุ้นที่มีความเคลื่อนไหวเด่น: " + ", ".join(f"{a['s']} ({a['cond']})" for a in hi)))
    cand.sort(key=lambda x: -x[0])
    return [t for _, t in cand[:limit]]


# ---------- 6. data quality ----------

def quality(now, as_of, session, coverage, errors):
    """FRESH / DELAYED / STALE / PARTIAL / ERROR at the moment of analysis."""
    reg = (session or {}).get("regular") or {}
    age = max(0, now - as_of) if as_of else None
    if errors and not coverage.get("stocks"):
        status = "ERROR"
    elif age is None:
        status = "ERROR"
    elif reg and reg.get("start", 0) <= now < reg.get("end", 0):
        status = "FRESH" if age <= 20 * 60 else "DELAYED" if age <= 60 * 60 else "STALE"
    else:
        status = "FRESH" if age <= 4 * 86400 else "STALE"   # last close; allow a long weekend
    missing = [k for k, (got, want) in coverage.items() if got < want]
    if status in ("FRESH", "DELAYED") and (missing or errors):
        status = "PARTIAL"
    return {"status": status, "provider": "Yahoo Finance (ไม่ใช่ real-time)", "generatedAt": now, "dataAsOf": as_of,
            "ageMinutes": None if age is None else round(age / 60),
            "coverage": {k: f"{got}/{want}" for k, (got, want) in coverage.items()},
            "missing": missing, "errors": errors}


# ---------- 7. memory ----------

def fingerprint(rep):
    key = [rep["dataDay"], rep["regime"]["cls"], rep["regime"]["score"], rep["risk"]["score"],
           rep["sectors"]["order"], sorted(a["id"] for a in rep["alerts"]), rep["quality"]]
    return hashlib.sha1(json.dumps(key, sort_keys=True).encode()).hexdigest()[:12]


def compact(intel, day):
    """What is kept in history for one report."""
    rep = {
        "id": f"{day}-v{VERSION}", "dataDay": day, "generatedAt": intel["quality"]["generatedAt"], "dataAsOf": intel["quality"]["dataAsOf"],
        "methodology": VERSION,
        "regime": {k: intel["regime"][k] for k in ("cls", "score", "confidence")} if intel.get("regime") else {"cls": None, "score": None, "confidence": None},
        "risk": {k: intel["risk"][k] for k in ("score", "label")} if intel.get("risk") else {"score": None, "label": None},
        "breadth": intel.get("breadth"),
        "sectors": {"order": [r["name"] for r in intel["sectors"]["rows"]], "states": {r["name"]: r["state"] for r in intel["sectors"]["rows"]},
                    "top": intel["sectors"]["top"], "bottom": intel["sectors"]["bottom"]} if intel.get("sectors") else {"order": [], "states": {}, "top": [], "bottom": []},
        "alerts": [{"id": a["id"], "s": a["s"], "cat": a["cat"], "severity": a["severity"], "px": a["px"], "firstSeen": a.get("firstSeen", day)} for a in intel["alerts"]],
        "observations": intel["watch"]["observations"], "conclusion": intel["brief"]["conclusion"],
        "quality": intel["quality"]["status"], "coverage": intel["quality"]["coverage"],
    }
    rep["fingerprint"] = fingerprint(rep)
    return rep


def changes(prev, cur):
    """WHAT CHANGED SINCE LAST UPDATE, from two compact reports."""
    if not prev:
        return {"since": None, "summary": "นี่คือรายงานฉบับแรก ยังไม่มีรายงานก่อนหน้าให้เปรียบเทียบ",
                "improved": [], "deteriorated": [], "unchanged": [], "newRisks": [], "newOpps": [], "invalidated": []}
    imp, det, same, risks, opps, inv = [], [], [], [], [], []
    order = {"BEARISH": 0, "SIDEWAYS": 1, "BULLISH": 2}
    a, b = prev["regime"], cur["regime"]
    if a["cls"] and b["cls"]:
        if a["cls"] != b["cls"]:
            (imp if order[b["cls"]] > order[a["cls"]] else det).append(f"Market regime เปลี่ยนจาก {TH_REGIME[a['cls']]} เป็น {TH_REGIME[b['cls']]}")
            inv.append(f"มุมมองเดิมว่าตลาดเป็น{TH_REGIME[a['cls']]}ไม่ได้รับการยืนยันจากข้อมูลล่าสุดแล้ว")
        elif abs(b["score"] - a["score"]) >= 0.1:
            (imp if b["score"] > a["score"] else det).append(f"คะแนนแนวโน้มตลาด {a['score']:+.2f} → {b['score']:+.2f} (regime ยังเป็น{TH_REGIME[b['cls']]})")
        else:
            same.append(f"Market regime ยังเป็น{TH_REGIME[b['cls']]} (คะแนน {b['score']:+.2f})")
    ra, rb = prev["risk"], cur["risk"]
    if ra["score"] is not None and rb["score"] is not None:
        d = rb["score"] - ra["score"]
        if ra["label"] != rb["label"]:
            (imp if d > 0 else det).append(f"Risk sentiment เปลี่ยนจาก {ra['label']} เป็น {rb['label']} ({ra['score']} → {rb['score']})")
        elif abs(d) >= 3:
            (imp if d > 0 else det).append(f"Risk score {ra['score']} → {rb['score']} ({d:+d})")
        else:
            same.append(f"Risk sentiment ยังเป็น {rb['label']} ({rb['score']}/100)")
    ba, bb = prev.get("breadth"), cur.get("breadth")
    if ba and bb and abs(bb["a50"] - ba["a50"]) >= 5:
        (imp if bb["a50"] > ba["a50"] else det).append(f"หุ้นที่อยู่เหนือ EMA50: {ba['a50']}% → {bb['a50']}%")
    for name in cur["sectors"]["top"]:
        if name not in prev["sectors"]["top"] and prev["sectors"]["top"]:
            opps.append(f"{name} ขึ้นมาอยู่ใน 3 กลุ่มที่แข็งแรงที่สุด")
    for name in cur["sectors"]["bottom"]:
        if name not in prev["sectors"]["bottom"] and prev["sectors"]["bottom"]:
            risks.append(f"{name} ตกลงมาอยู่ใน 3 กลุ่มที่อ่อนแอที่สุด")
    rank = {"WEAK": 0, "RECOVERING": 1, "WEAKENING": 1, "IMPROVING": 2, "STRONG": 3}
    for name, st in cur["sectors"]["states"].items():
        old = prev["sectors"]["states"].get(name)
        if old and old != st:
            (opps if rank[st] > rank[old] else risks).append(f"{name}: {old} → {st}")
    old_ids = {x["id"] for x in prev["alerts"]}
    new_ids = {x["id"] for x in cur["alerts"]}
    for x in cur["alerts"]:
        if x["id"] not in old_ids:
            (risks if x["cat"] in BEAR_CATS else opps).append(f"สัญญาณใหม่ {x['s']}: {CAT_TH[x['cat']][0]}")
    gone = [x for x in prev["alerts"] if x["id"] not in new_ids]
    if gone:
        same.append("สัญญาณที่หายไปจากรายการ: " + ", ".join(x["s"] for x in gone[:6]))
    parts = []
    if imp or opps:
        parts.append(f"ดีขึ้น {len(imp) + len(opps)} เรื่อง")
    if det or risks:
        parts.append(f"แย่ลง {len(det) + len(risks)} เรื่อง")
    summary = " · ".join(parts) if parts else "ภาพรวมไม่เปลี่ยนอย่างมีนัยสำคัญจากรายงานก่อนหน้า"
    return {"since": prev["dataDay"], "summary": summary, "improved": imp, "deteriorated": det, "unchanged": same,
            "newRisks": risks[:8], "newOpps": opps[:8], "invalidated": inv}


def evaluate_alerts(history, hist, cfg=CONFIG):
    """Did earlier alerts persist? Adds an `outcome` to alerts old enough to judge and returns summary stats.
    Only appends a field; nothing already recorded is rewritten."""
    k = cfg["alert_eval_days"]
    stats = {}
    for rep in history:
        for a in rep["alerts"]:
            if a["cat"] not in BULL_CATS | BEAR_CATS or a["firstSeen"] != rep["dataDay"]:
                continue
            if "outcome" not in a:
                H = hist.get(a["s"])
                if not H or rep["dataDay"] not in H["d"]:
                    continue
                i = H["d"].index(rep["dataDay"])
                if i + k >= len(H["c"]):
                    continue
                r = (H["c"][i + k] / H["c"][i] - 1) * 100
                a["outcome"] = {"ret": round(r, 2), "days": k, "persisted": (r > 0) == (a["cat"] in BULL_CATS)}
            st = stats.setdefault(a["cat"], {"n": 0, "persisted": 0})
            st["n"] += 1
            st["persisted"] += a["outcome"]["persisted"]
    n = sum(s["n"] for s in stats.values())
    flips = sum(1 for x, y in zip(history, history[1:]) if x["regime"]["cls"] != y["regime"]["cls"])
    notes = []
    for cat, s in stats.items():
        if s["n"] >= 20 and s["persisted"] / s["n"] < 0.45:
            notes.append(f"{cat}: ยืนทิศทางได้เพียง {s['persisted']}/{s['n']} ครั้งหลัง {k} วัน ควรทบทวนเกณฑ์ (ทดสอบด้วย research/evaluate.py ก่อนแก้)")
    if len(history) >= 20 and flips / len(history) > 0.25:
        notes.append(f"Regime เปลี่ยน {flips} ครั้งใน {len(history)} รายงาน อาจไวเกินไป ควรทดสอบค่า hysteresis ที่กว้างขึ้น")
    return {"reports": len(history), "alertsEvaluated": n, "byCategory": stats, "regimeFlips": flips, "evalDays": k,
            "suggestions": notes,
            "note": "ต้องมีข้อมูลอย่างน้อย 20 ครั้งต่อประเภทจึงจะเสนอให้ทบทวนเกณฑ์ และไม่มีการแก้เกณฑ์อัตโนมัติ"}


# ---------- 8. brief ----------

def write_brief(reg, rsk, rot, br, alist, watch, q):
    lines, concl = [], []
    if reg:
        lines.append(f"ตลาดหุ้นสหรัฐอยู่ในภาวะ{reg['th']} (ความมั่นใจ{TH_CONF[reg['confidence']]})")
    if rsk:
        lines.append(f"บรรยากาศการลงทุนเป็น {rsk['label']} ที่ {rsk['score']}/100")
    if br:
        lines.append(f"{br['a50']}% ของหุ้นที่ติดตามอยู่เหนือ EMA50")
    if rot:
        lines.append(f"กลุ่มนำคือ {', '.join(rot['top'][:2])} ส่วนกลุ่มที่อ่อนสุดคือ {rot['bottom'][0]}")
    summary = " · ".join(lines)
    if reg:
        spy, iwm = reg["indices"].get("SPY"), reg["indices"].get("IWM")
        if reg["cls"] == "BULLISH":
            concl.append("แนวโน้มหลักยังเป็นบวก" + (f" โดย SPY อยู่เหนือ EMA200 {_sg(spy['d200'])}" if spy and spy["d200"] is not None else ""))
        elif reg["cls"] == "BEARISH":
            concl.append("แนวโน้มหลักเป็นลบ" + (f" โดย SPY อยู่ใต้ EMA200 {_sg(spy['d200'])}" if spy and spy["d200"] is not None else ""))
        else:
            concl.append(f"ตลาดยังไม่เลือกทิศทางชัดเจน (คะแนนแนวโน้ม {reg['score']:+.2f} อยู่ระหว่างเส้นขาขึ้นและขาลง)")
        if spy and iwm and spy["d200"] is not None and iwm["d200"] is not None and (spy["d200"] > 0) != (iwm["d200"] > 0):
            concl.append(f"แต่หุ้นเล็ก (IWM {_sg(iwm['d200'])} จาก EMA200) ยังไม่ไปทางเดียวกับหุ้นใหญ่ การมีส่วนร่วมของตลาดจึงยังไม่เต็ม")
        elif br and reg["cls"] == "BULLISH" and br["a50"] < 50:
            concl.append(f"แต่มีหุ้นเพียง {br['a50']}% ที่อยู่เหนือ EMA50 แรงขึ้นกระจุกอยู่ในหุ้นจำนวนน้อย")
        elif br and reg["cls"] == "BEARISH" and br["a50"] > 50:
            concl.append(f"แต่ {br['a50']}% ของหุ้นยังอยู่เหนือ EMA50 แรงขายยังไม่กระจายทั้งตลาด")
    if reg and rsk and rsk["label"] == "RISK-ON" and reg["cls"] != "BULLISH":
        top = max(rsk["components"], key=lambda c: (c["score"] - 50) * c["w"])
        concl.append(f"Risk score สูงเพราะ{top['name']} ({top['score']}/100) แต่โครงสร้างแนวโน้มของดัชนียังไม่ยืนยัน จึงยังไม่ใช่ขาขึ้นเต็มตัว")
    elif reg and rsk and rsk["label"] == "RISK-OFF" and reg["cls"] == "BULLISH":
        low = min(rsk["components"], key=lambda c: (c["score"] - 50) * c["w"])
        concl.append(f"แม้แนวโน้มดัชนียังเป็นบวก แต่{low['name']} ({low['score']}/100) กดบรรยากาศการลงทุนให้ระมัดระวัง")
    if rot and rot["tilt"] == "DEFENSIVE":
        concl.append("กลุ่ม defensive กำลังชนะกลุ่ม growth ซึ่งมักสะท้อนท่าทีระมัดระวังมากขึ้น")
    elif rot and rot["tilt"] == "CYCLICAL":
        concl.append("เงินไหลเข้ากลุ่ม cyclical/growth มากกว่ากลุ่ม defensive สอดคล้องกับการเปิดรับความเสี่ยง")
    bear = sum(1 for a in alist if a["cat"] in BEAR_CATS)
    bull = sum(1 for a in alist if a["cat"] in BULL_CATS)
    if alist:
        concl.append(f"ระดับรายตัวพบสัญญาณฝั่งบวก {bull} ตัว และฝั่งเตือน {bear} ตัว")
    if q["status"] not in ("FRESH",):
        concl.append(f"ข้อควรระวัง: สถานะข้อมูลเป็น {q['status']} ความมั่นใจของบทสรุปนี้จึงลดลง")
    return {"summary": summary, "conclusion": " ".join(concl)}


# ---------- entry point ----------

def build(hist, stocks, session, as_of, sector_etfs, expected, history=None, manual_events=None, now=None, cfg=CONFIG):
    """Assemble the Market Intelligence report.

    hist          symbol -> daily history (same structure build.py already uses)
    stocks        analysed stock rows from analysis.finalize()
    sector_etfs   sector name -> ETF symbol
    expected      {"stocks": n, ...} how many symbols were requested, for coverage
    history       earlier compact reports (oldest first); not modified
    Returns (intel, history) where history has today's report appended or replaced.
    """
    now = int(now or time.time())
    history = copy.deepcopy(history or [])
    errors = []
    day = _day_of(as_of) if as_of else 0
    earlier = [r for r in history if r["dataDay"] < day]
    prev = earlier[-1] if earlier else None

    def guard(name, fn):
        try:
            return fn()
        except Exception as e:   # one failing module must not take the report down
            errors.append(f"{name}: {type(e).__name__}: {e}")
            return None

    trends = {s: guard(f"trend {s}", lambda s=s: index_trend(hist.get(s), cfg)) for s in cfg["benchmarks"]}
    br = guard("breadth", lambda: breadth([hist[s["s"]] for s in stocks if s["s"] in hist]))
    reg = guard("regime", lambda: regime(trends, br, prev["regime"] if prev else None, cfg))
    rsk = guard("risk", lambda: risk(trends, br, hist.get("^VIX"), hist.get("^TNX"), hist.get("DX-Y.NYB"), cfg))
    etfs = {name: (sym, hist.get(sym)) for name, sym in sector_etfs.items()}
    rot = guard("rotation", lambda: rotation(etfs, hist.get("SPY"), cfg))
    alist = guard("alerts", lambda: alerts(stocks, hist, hist.get("SPY"), reg["cls"] if reg else None, as_of, cfg)) or []
    seen = {}
    for rep in history:
        for a in rep["alerts"]:
            seen.setdefault(a["id"], a["firstSeen"])
    prev_ids = {a["id"] for a in prev["alerts"]} if prev else set()
    for a in alist:
        a["firstSeen"] = seen.get(a["id"], day) if a["id"] in prev_ids else day   # a gap restarts the clock
        a["isNew"] = a["id"] not in prev_ids
    today = datetime.fromtimestamp(now, tz=timezone.utc).date()
    ev = guard("events", lambda: events(today, manual_events)) or {"scheduled": [], "coverage": "ไม่สามารถสร้างปฏิทินได้", "window": []}
    obs = guard("observations", lambda: observations(reg, rsk, rot, br, alist)) or []
    coverage = {
        "stocks": (len(stocks), expected.get("stocks", len(stocks))),
        "benchmarks": (sum(1 for t in trends.values() if t), len(cfg["benchmarks"])),
        "sectorEtfs": (len(rot["rows"]) if rot else 0, len(sector_etfs)),
        "macro": (sum(1 for s in ("^VIX", "^TNX", "DX-Y.NYB") if len((hist.get(s) or {}).get("c") or []) > 22), 3),
    }
    q = quality(now, as_of, session, coverage, errors)
    if rsk and rsk["missing"]:
        q["missing"] = q["missing"] + rsk["missing"]
    conf = reg["confidence"] if reg else "LOW"
    if q["status"] in ("STALE", "PARTIAL", "ERROR") or (rsk and rsk["coverage"] < 80):
        conf = {"HIGH": "MEDIUM", "MEDIUM": "LOW", "LOW": "LOW"}[conf]
    intel = {
        "version": VERSION, "status": q["status"], "confidence": conf, "confidenceTh": TH_CONF[conf],
        "regime": reg, "risk": rsk, "breadth": br, "sectors": rot, "alerts": alist,
        "watch": {"events": ev, "observations": obs}, "quality": q,
    }
    intel["brief"] = write_brief(reg, rsk, rot, br, alist, intel["watch"], q)
    cur = compact(intel, day)
    same_day = next((r for r in history if r["dataDay"] == day), None)
    if same_day and same_day["fingerprint"] == cur["fingerprint"]:
        intel["quality"]["analysisAt"] = same_day["generatedAt"]   # identical data: keep the original analysis
        intel["duplicate"] = True
    else:
        history = [r for r in history if r["dataDay"] != day] + [cur]
        history.sort(key=lambda r: r["dataDay"])
        history = history[-cfg["history_max"]:]
        intel["quality"]["analysisAt"] = now
        intel["duplicate"] = False
    intel["reportId"] = cur["id"]
    intel["changes"] = changes(prev, cur)
    intel["learning"] = guard("learning", lambda: evaluate_alerts(history, hist, cfg))
    intel["methodology"] = {
        "regime": f"คะแนน -1 ถึง +1 จาก EMA20/50/200, ความชันของ EMA50 และผลตอบแทน 3 เดือนของ SPY, QQQ, DIA, IWM รวมกับ breadth ≥ {cfg['regime_bull']:+.2f} = ขาขึ้น, ≤ {cfg['regime_bear']:+.2f} = ขาลง",
        "risk": f"คะแนน 0-100 ถ่วงน้ำหนัก: แนวโน้ม {cfg['risk_weights']['trend']}, โมเมนตัม {cfg['risk_weights']['momentum']}, breadth {cfg['risk_weights']['breadth']}, VIX {cfg['risk_weights']['volatility']}, macro {cfg['risk_weights']['macro']} · ≥ {cfg['risk_on']} = Risk-on, ≤ {cfg['risk_off']} = Risk-off",
        "sectors": "จัดอันดับด้วยผลตอบแทนเทียบ SPY ช่วง 3 เดือน (50%), 1 เดือน (30%), 1 สัปดาห์ (20%)",
        "alerts": f"หนึ่งสัญญาณต่อหุ้น ต้องมีหลักฐานอย่างน้อย {cfg['alert_min_points']} ข้อ แสดงสูงสุด {cfg['alert_max']} ตัว",
    }
    return intel, history
