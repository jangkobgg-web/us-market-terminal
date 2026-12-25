/* US market terminal — front end.
   Reads data/snapshot.json (rebuilt by build.py / server.py / GitHub Actions) and polls it for changes.
   Per-symbol daily history is loaded on demand from data/hist/<symbol>.json. */
(() => {
  'use strict';

  const POLL_MS = 15000;
  const PERIODS = [
    { k: 'chg', l: '1D', max: 3 }, { k: 'r5', l: '1W', max: 6 }, { k: 'r21', l: '1M', max: 12 },
    { k: 'r63', l: '3M', max: 20 }, { k: 'ytd', l: 'YTD', max: 40 }, { k: 'r252', l: '1Y', max: 50 },
  ];
  const RANGES = [{ n: 63, l: '3M' }, { n: 126, l: '6M' }, { n: 252, l: '1Y' }, { n: 500, l: '2Y' }];
  const TABS = [
    { k: 'ideas', l: 'น่าสนใจ', d: 'คะแนนรวมสูงและมีสัญญาณบวกเกิดใหม่ในไม่กี่วันล่าสุด' },
    { k: 'value', l: 'เริ่มถูก', d: 'P/E ต่ำกว่าค่าเฉลี่ยของตัวเอง หรือราคาลงลึกจากจุดสูงสุด 52 สัปดาห์' },
    { k: 'reversal', l: 'กลับตัวขึ้น', d: 'อยู่ในขาลงหรือพักฐาน แล้วเริ่มมีสัญญาณเทคนิคกลับตัวเป็นขาขึ้น' },
    { k: 'momentum', l: 'โมเมนตัม', d: 'ขาขึ้นแข็งแรง ทำ high ใหม่ หรือชนะตลาดชัดเจน' },
    { k: 'risk', l: 'ระวัง', d: 'มีสัญญาณเตือน เช่น หลุดแนวรับสำคัญ หรือซื้อมากเกินไป' },
  ];
  const COLS = [
    { k: 'fav', l: '★', cls: 'l' },
    { k: 's', l: 'TICKER', cls: 'l', str: true },
    { k: 'px', l: 'LAST' }, { k: 'chg', l: 'CHG%' },
    { k: 'v', l: 'TREND', cls: 'l', str: true }, { k: 'score', l: 'SCORE' },
    { k: 'r5', l: '1W' }, { k: 'r21', l: '1M' }, { k: 'ytd', l: 'YTD' },
    { k: 'rsi', l: 'RSI' }, { k: 'd50', l: 'VS 50D' }, { k: 'offHi', l: 'จาก HIGH' }, { k: 'pe', l: 'P/E' },
    { k: 'mcap', l: 'MKT CAP' }, { k: 'spark', l: '30D' },
  ];
  const C = { up: '#2fc98a', down: '#f2605d', text: '#dbe2ea', muted: '#8794a3', dim: '#5a6675', line: '#212a35',
    accent: '#ffa31a', s1: '#338ced', s2: '#d28e05', s3: '#e24d8b' };

  const state = {
    snap: null, by: {}, period: 'chg', tab: 'ideas', sort: { k: 'mcap', dir: -1 },
    sector: 'ALL', q: '', favOnly: false, fav: new Set(), detail: null, range: 126, hist: {}, hover: null, briefOpen: false,
  };
  const $ = (s) => document.querySelector(s);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  // ---------- formatting ----------
  const nf = (d) => new Intl.NumberFormat('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
  const NF0 = nf(0), NF1 = nf(1), NF2 = nf(2);
  const px = (x) => (x == null ? '—' : x >= 10000 ? NF0.format(x) : NF2.format(x));
  const pct = (x, d = 2) => (x == null ? '—' : (x > 0 ? '+' : x < 0 ? '−' : '') + nf(d).format(Math.abs(x)) + '%');
  const dir = (x) => (x == null || x === 0 ? 'flat' : x > 0 ? 'up' : 'down');
  const cap = (b) => (b == null ? '—' : b >= 1000 ? NF2.format(b / 1000) + 'T' : NF0.format(b) + 'B');
  const vol = (v) => (v == null ? '—' : v >= 1e9 ? NF2.format(v / 1e9) + 'B' : v >= 1e6 ? NF1.format(v / 1e6) + 'M' : NF0.format(v / 1e3) + 'K');
  const safe = (s) => s.replace(/[^A-Za-z0-9-]/g, '_');
  const dayStr = (d) => `${String(d).slice(6, 8)}/${String(d).slice(4, 6)}/${String(d).slice(0, 4)}`;

  function sparkSvg(a, w = 72, h = 20) {
    if (!a || a.length < 2) return '';
    const mn = Math.min(...a), mx = Math.max(...a), r = mx - mn || 1;
    const pts = a.map((v, i) => [(i / (a.length - 1)) * (w - 4) + 2, h - 3 - ((v - mn) / r) * (h - 6)]);
    const col = a[a.length - 1] >= a[0] ? C.up : C.down;
    const line = pts.map((p) => p[0].toFixed(1) + ',' + p[1].toFixed(1)).join(' ');
    const last = pts[pts.length - 1];
    return `<svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true"><polygon points="2,${h} ${line} ${w - 2},${h}" fill="${col}" opacity=".12"/><polyline points="${line}" fill="none" stroke="${col}" stroke-width="1.3" vector-effect="non-scaling-stroke"/><circle cx="${last[0].toFixed(1)}" cy="${last[1].toFixed(1)}" r="1.8" fill="${col}"/></svg>`;
  }

  // ---------- persistence ----------
  try { state.fav = new Set(JSON.parse(localStorage.getItem('umt.fav') || '[]')); } catch (e) { /* storage unavailable */ }
  const saveFav = () => { try { localStorage.setItem('umt.fav', JSON.stringify([...state.fav])); } catch (e) { /* ignore */ } };

  // ---------- data ----------
  async function load(first) {
    try {
      const r = await fetch('data/snapshot.json?t=' + Date.now(), { cache: 'no-store' });
      if (!r.ok) throw new Error(r.status);
      const snap = await r.json();
      if (state.snap && snap.generatedAt === state.snap.generatedAt) { renderStatus(); return; }
      const prev = state.by;
      state.snap = snap;
      state.by = {};
      for (const s of snap.stocks) state.by[s.s] = s;
      for (const m of snap.macro) state.by[m.s] = Object.assign({ macro: true }, m);
      renderAll(first ? null : prev);
    } catch (e) {
      if (first) $('#heat').innerHTML = '<div class="empty">โหลดข้อมูลไม่สำเร็จ ให้รัน <span class="mono">python3 build.py</span> เพื่อสร้าง data/snapshot.json ก่อน</div>';
    }
  }

  function renderAll(prev) {
    renderStatus(); renderMacro(); renderHeat(); renderAgent(); renderSectors(); renderMovers(); renderFeed(); renderTable(prev);
    if (state.detail) refreshDetail();
  }

  // ---------- status ----------
  function renderStatus() {
    const snap = state.snap; if (!snap) return;
    const now = Date.now() / 1000, ses = snap.session || {}, age = now - snap.generatedAt;
    const inside = (p) => p && now >= p.start && now < p.end;
    let mk = ['CLOSED', ''], knownSession = ses.post && now < ses.post.end + 6 * 3600;
    if (inside(ses.regular)) mk = ['MARKET OPEN', 'good live'];
    else if (inside(ses.pre)) mk = ['PRE-MARKET', 'warn'];
    else if (inside(ses.post)) mk = ['AFTER-HOURS', 'warn'];
    else if (!knownSession) {
      // snapshot is older than its session: fall back to the New York clock
      const p = new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', weekday: 'short', hour: 'numeric', minute: 'numeric', hour12: false }).formatToParts(new Date());
      const g = (t) => p.find((x) => x.type === t).value;
      const mins = (+g('hour') % 24) * 60 + +g('minute');
      if (!['Sat', 'Sun'].includes(g('weekday')) && mins >= 570 && mins < 960) mk = ['MARKET HOURS', 'warn'];
    }
    const m = $('#mktState'); m.textContent = mk[0]; m.className = 'pill ' + mk[1];
    const ageTxt = age < 90 ? `${Math.max(0, Math.round(age))}s` : age < 5400 ? `${Math.round(age / 60)}m` : age < 172800 ? `${Math.round(age / 3600)}h` : `${Math.round(age / 86400)}d`;
    let ds;
    if (mk[0] === 'MARKET OPEN') ds = age < 90 ? ['LIVE', 'good live'] : age < 1500 ? [`DELAYED ${ageTxt}`, 'warn'] : [`STALE ${ageTxt}`, 'bad'];
    else if (mk[0] === 'MARKET HOURS') ds = [`SNAPSHOT ${ageTxt}`, 'bad'];
    else ds = ['LAST CLOSE', ''];
    const d = $('#dataState'); d.textContent = ds[0]; d.className = 'pill ' + ds[1];
    const f = (ts) => new Intl.DateTimeFormat('th-TH', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Bangkok' }).format(new Date(ts * 1000));
    $('#asOf').textContent = `ราคาล่าสุด ${f(snap.asOf)} · อัปเดตข้อมูล ${f(snap.generatedAt)} (เวลาไทย)`;
  }
  function tick() {
    const f = (tz) => new Intl.DateTimeFormat('en-GB', { timeZone: tz, hour: '2-digit', minute: '2-digit', second: '2-digit' }).format(new Date());
    $('#clockNY').textContent = f('America/New_York'); $('#clockBKK').textContent = f('Asia/Bangkok');
  }

  // ---------- macro strip ----------
  function renderMacro() {
    $('#macro').innerHTML = state.snap.macro.map((m) => `<button class="mx" data-s="${esc(m.s)}"><span class="nm">${esc(m.n)}</span><span class="px">${px(m.px)}</span><span class="ch ${dir(m.chg)}">${pct(m.chg)}</span>${sparkSvg(m.spark, 120, 22)}</button>`).join('');
  }

  // ---------- heatmap ----------
  const mix = (a, b, t) => a.map((v, i) => Math.round(v + (b[i] - v) * t));
  function heatColor(v, max) {
    if (v == null) return '#20262d';
    const t = Math.max(-1, Math.min(1, v / max)), a = Math.pow(Math.abs(t), 0.8);
    return 'rgb(' + mix([43, 50, 59], t >= 0 ? [14, 138, 69] : [198, 47, 54], a).join(',') + ')';
  }
  function squarify(items, rect) {
    const total = items.reduce((s, i) => s + i.v, 0); if (!total) return [];
    const k = (rect.w * rect.h) / total, nodes = items.map((i) => ({ i, a: i.v * k })), out = [];
    const r = { ...rect }; let row = [];
    const worst = (rw, side) => { const s = rw.reduce((x, n) => x + n.a, 0), mx = Math.max(...rw.map((n) => n.a)), mn = Math.min(...rw.map((n) => n.a)); return Math.max((side * side * mx) / (s * s), (s * s) / (side * side * mn)); };
    const flush = () => {
      const s = row.reduce((x, n) => x + n.a, 0);
      if (r.w >= r.h) { const cw = s / r.h; let y = r.y; for (const n of row) { const hh = n.a / cw; out.push({ x: r.x, y, w: cw, h: hh, i: n.i }); y += hh; } r.x += cw; r.w -= cw; }
      else { const rh = s / r.w; let x = r.x; for (const n of row) { const ww = n.a / rh; out.push({ x, y: r.y, w: ww, h: rh, i: n.i }); x += ww; } r.y += rh; r.h -= rh; }
      row = [];
    };
    while (nodes.length) {
      const side = Math.min(r.w, r.h), n = nodes[0];
      if (!row.length || worst([...row, n], side) <= worst(row, side)) { row.push(n); nodes.shift(); } else flush();
    }
    if (row.length) flush();
    return out;
  }
  function renderHeat() {
    const box = $('#heat'), W = box.clientWidth, H = box.clientHeight; if (!W || !state.snap) return;
    const p = PERIODS.find((x) => x.k === state.period), size = (s) => Math.pow(s.mcap || 20, 0.65);
    const groups = {};
    for (const s of state.snap.stocks) (groups[s.sec] = groups[s.sec] || []).push(s);
    const secs = Object.entries(groups).map(([name, list]) => ({ name, list: list.slice().sort((a, b) => size(b) - size(a)), v: list.reduce((x, s) => x + size(s), 0) })).sort((a, b) => b.v - a.v);
    let html = '';
    for (const g of squarify(secs, { x: 0, y: 0, w: W, h: H })) {
      const head = g.h > 46 && g.w > 54 ? 14 : 0, inner = { x: g.x + 1, y: g.y + head + 1, w: g.w - 3, h: g.h - head - 3 };
      if (head) html += `<div class="sec-lbl" style="left:${g.x + 1}px;top:${g.y}px;width:${g.w - 4}px">${esc(g.i.name)}</div>`;
      for (const t of squarify(g.i.list.map((s) => ({ v: size(s), s })), inner)) {
        const s = t.i.s, v = s[p.k], w = t.w - 1, h = t.h - 1, fs = Math.max(8, Math.min(20, w / 4.4, h / 2.4));
        const label = w >= 26 && h >= 14 ? `<span class="tk" style="font-size:${fs.toFixed(1)}px">${esc(s.s)}</span>${h >= 30 && w >= 38 ? `<span class="pc" style="font-size:${Math.max(8, fs * 0.72).toFixed(1)}px">${pct(v, Math.abs(v) >= 10 ? 1 : 2)}</span>` : ''}` : '';
        html += `<div class="tile" data-s="${esc(s.s)}" style="left:${t.x.toFixed(1)}px;top:${t.y.toFixed(1)}px;width:${w.toFixed(1)}px;height:${h.toFixed(1)}px;background:${heatColor(v, p.max)}">${label}</div>`;
      }
    }
    box.innerHTML = html;
    $('#heatScale').innerHTML = `<span>−${p.max}%</span><i style="background:linear-gradient(90deg,${heatColor(-p.max, p.max)},${heatColor(0, p.max)},${heatColor(p.max, p.max)})"></i><span>+${p.max}%</span>`;
    $('#sectorPeriod').textContent = 'ช่วง ' + p.l + ' · ETF กลุ่ม SPDR';
  }
  function renderSeg(id, items, cur, on) {
    const box = $(id);
    box.innerHTML = items.map((x) => `<button data-v="${x.v}" aria-pressed="${x.v === cur}">${x.l}</button>`).join('');
    box.onclick = (e) => { const b = e.target.closest('button'); if (!b) return; on(b.dataset.v); box.querySelectorAll('button').forEach((x) => x.setAttribute('aria-pressed', x === b)); };
  }

  // ---------- tooltip ----------
  function showTip(s, e) {
    const p = PERIODS.find((x) => x.k === state.period), tip = $('#tip');
    const tags = (s.sig || []).slice().sort((a, b) => b.w - a.w).slice(0, 3).map((x) => `<span class="tag ${x.kind}">${esc(x.t)}</span>`).join('');
    tip.innerHTML = `<div class="h"><b>${esc(s.s)}</b><span>${px(s.px)} <span class="${dir(s.chg)}">${pct(s.chg)}</span></span></div><div class="s">${esc(s.n)} · ${esc(s.sec)}</div>
      <div class="g"><span>${p.l}</span><span class="${dir(s[p.k])}">${pct(s[p.k])}</span><span>RSI 14</span><span>${s.rsi ?? '—'}</span><span>จาก high 52W</span><span>${pct(s.offHi, 1)}</span><span>P/E</span><span>${s.pe ?? '—'}</span><span>Mkt cap</span><span>${cap(s.mcap)}</span><span>แนวโน้ม</span><span>${esc(s.vt)}</span></div>${tags ? `<div class="tags">${tags}</div>` : ''}`;
    tip.hidden = false;
    const r = tip.getBoundingClientRect();
    tip.style.left = Math.max(8, Math.min(e.clientX + 14, innerWidth - r.width - 8)) + 'px';
    tip.style.top = Math.max(8, Math.min(e.clientY + 14, innerHeight - r.height - 8)) + 'px';
  }

  // ---------- agent desk ----------
  function ideaRow(s) {
    const chips = (s.sig || []).slice().sort((a, b) => b.w - a.w).slice(0, 4).map((x) => `<span class="tag ${x.kind}">${esc(x.t)}</span>`).join('');
    return `<button class="idea" data-s="${esc(s.s)}"><div class="r1"><span class="sy">${esc(s.s)}</span><span class="nm">${esc(s.n)}</span><span class="pq">${px(s.px)} <span class="${dir(s.chg)}">${pct(s.chg)}</span></span></div>
      <div class="r2"><span class="sc" title="Agent score">${s.score}</span><span class="tag ${s.v}">${esc(s.vt)}</span>${chips}</div><p class="note">${esc(s.note)}</p></button>`;
  }
  // ---------- market intelligence brief (rendered inside the Agent Desk summary area) ----------
  const thTime = (ts) => (ts ? new Intl.DateTimeFormat('th-TH', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Bangkok' }).format(new Date(ts * 1000)) : '—');
  const ul = (items, cls = '') => (items && items.length ? `<ul class="${cls}">${items.map((x) => `<li>${esc(x)}</li>`).join('')}</ul>` : '');
  function intelHtml(it) {
    const r = it.regime, k = it.risk, sec = it.sectors, q = it.quality, ch = it.changes, w = it.watch;
    const regCls = { BULLISH: 'UP', BEARISH: 'DOWN', SIDEWAYS: 'SIDE' }[r.cls], riskCls = { 'RISK-ON': 'UP', 'RISK-OFF': 'DOWN', NEUTRAL: 'SIDE' }[k.label];
    const qCls = { FRESH: 'UP', DELAYED: 'TURN', PARTIAL: 'TURN', STALE: 'DOWN', ERROR: 'DOWN' }[q.status] || 'SIDE';
    const stCls = { STRONG: 'mom', IMPROVING: 'val', RECOVERING: 'rev', WEAKENING: 'rev', WEAK: 'risk' };
    const idx = Object.entries(r.indices).map(([s, t]) => `<tr><td class="l"><b>${esc(s)}</b></td><td>${t.score > 0 ? '+' : ''}${t.score.toFixed(2)}</td><td class="${dir(t.d50)}">${pct(t.d50, 1)}</td><td class="${dir(t.d200)}">${pct(t.d200, 1)}</td><td class="${dir(t.r63)}">${pct(t.r63, 1)}</td></tr>`).join('');
    const comps = k.components.map((c) => `<div class="irow"><span>${esc(c.name)} <small>น้ำหนัก ${c.wUsed}%</small></span><span class="sbar"><i><b style="width:${c.score}%"></b></i>${c.score}</span><small>${esc(c.detail)}</small></div>`).join('');
    const secRow = (n) => { const x = sec.rows.find((y) => y.name === n); return `<li>${esc(n)} <span class="tag ${stCls[x.state]}">${esc(x.th)}</span> <small>1M ${pct(x.r21, 1)} · เทียบ SPY ${pct(x.rel21, 1)}</small></li>`; };
    const alerts = it.alerts.map((a) => `<button class="frow ${a.cat === 'WEAKNESS WARNING' || a.cat === 'DOWNTREND RISK' ? 'risk' : a.cat === 'UNUSUAL VOLUME' ? '' : 'mom'}" data-s="${esc(a.s)}"><b>${esc(a.s)}</b><span>${esc(a.cond)} <span class="tag">${esc(a.cat)}</span> <span class="tag">${a.severity}</span>${a.isNew ? ' <span class="tag rev">ใหม่</span>' : ''}<small>${esc(a.evidence)}</small><small>${esc(a.why)} ${esc(a.interp)}</small></span></button>`).join('');
    const evs = w.events.scheduled.map((e) => `<li><b class="mono">${esc(e.date)}</b> ${esc(e.name)}<small> · ${esc(e.impact)} · ที่มา: ${esc(e.source)}</small></li>`).join('');
    const chg = ch.since ? [['ดีขึ้น', ch.improved], ['แย่ลง', ch.deteriorated], ['โอกาสใหม่', ch.newOpps], ['ความเสี่ยงใหม่', ch.newRisks], ['มุมมองเดิมที่ไม่ยืนยันแล้ว', ch.invalidated], ['ไม่เปลี่ยน', ch.unchanged]].filter((x) => x[1].length).map(([t, l]) => `<h5>${t}</h5>${ul(l)}`).join('') : '';
    const lr = it.learning;
    return `<div class="ichips"><span class="tag ${regCls}">ตลาด: ${esc(r.th)}</span><span class="tag ${riskCls}">${esc(k.label)} ${k.score}/100</span><span class="tag">ความมั่นใจ: ${esc(it.confidenceTh)}</span><span class="tag ${qCls}">ข้อมูล: ${esc(q.status)}</span></div>
      <p class="hl">${esc(it.brief.summary)}</p><p class="iconc">${esc(it.brief.conclusion)}</p>
      <p class="ichg"><b>เปลี่ยนจากครั้งก่อน${ch.since ? ' (' + dayStr(ch.since) + ')' : ''}:</b> ${esc(ch.summary)}</p>
      <details id="intelMore" class="imore"><summary>Market Intelligence Brief ฉบับเต็ม และหลักฐานประกอบ</summary>
        <h4>MARKET REGIME</h4><p>${esc(r.th)} · คะแนน ${r.score > 0 ? '+' : ''}${r.score.toFixed(2)} (ช่วง −1 ถึง +1) · ความมั่นใจ${esc(it.confidenceTh)}</p>
        <table class="itab"><thead><tr><th class="l">ดัชนี</th><th>คะแนน</th><th>vs EMA50</th><th>vs EMA200</th><th>3 เดือน</th></tr></thead><tbody>${idx}</tbody></table>
        <h5>หลักฐานสนับสนุน</h5>${ul(r.evidence)}<h5>สัญญาณขัดแย้ง</h5>${ul(r.conflicts) || '<p class="hint">ไม่มี</p>'}
        <h4>RISK SENTIMENT</h4><p>${esc(k.label)} · ${k.score}/100 · ใช้ข้อมูลได้ ${k.coverage}% ของน้ำหนักทั้งหมด${k.missing.length ? ' · ขาด: ' + esc(k.missing.join(', ')) : ''}</p>${comps}
        <h4>SECTOR INTELLIGENCE</h4><h5>แข็งแรงที่สุด</h5><ul>${sec.top.map(secRow).join('')}</ul><h5>อ่อนแอที่สุด</h5><ul>${sec.bottom.map(secRow).join('')}</ul><h5>การหมุนกลุ่ม</h5>${ul(sec.observations)}
        <h4>UNUSUAL MARKET ACTIVITY</h4>${alerts || '<p class="hint">ไม่มีหุ้นที่เข้าเกณฑ์ความเคลื่อนไหวผิดปกติ</p>'}<p class="hint">สัญญาณเหล่านี้ไม่ใช่คำแนะนำซื้อหรือขาย</p>
        <h4>UPCOMING WEEK</h4><h5>กำหนดการที่ยืนยันได้ (${esc(w.events.window.join(' ถึง '))})</h5>${evs ? `<ul>${evs}</ul>` : '<p class="hint">ไม่มีรายการในช่วงนี้</p>'}<p class="hint">${esc(w.events.coverage)}</p>
        <h5>ข้อสังเกตจาก agent (วิเคราะห์จากข้อมูล ไม่ใช่กำหนดการ)</h5>${ul(w.observations)}
        ${chg ? `<h4>WHAT CHANGED SINCE LAST UPDATE</h4>${chg}` : ''}
        <h4>AGENT CONCLUSION</h4><p>${esc(it.brief.conclusion)}</p>
        <h4>DATA &amp; METHOD</h4>
        <ul><li>แหล่งข้อมูล: ${esc(q.provider)}</li><li>เวลาของข้อมูลตลาด: ${thTime(q.dataAsOf)}</li><li>เวลาที่ agent วิเคราะห์: ${thTime(q.analysisAt)}</li>
        <li>ความครบถ้วน: หุ้น ${esc(q.coverage.stocks)} · ดัชนี ${esc(q.coverage.benchmarks)} · ETF กลุ่ม ${esc(q.coverage.sectorEtfs)} · macro ${esc(q.coverage.macro)}</li>
        ${q.missing.length ? `<li>ข้อมูลที่ขาด: ${esc(q.missing.join(', '))}</li>` : ''}${q.errors.length ? `<li>ข้อผิดพลาด: ${esc(q.errors.join(' | '))}</li>` : ''}
        <li>รายงาน ${esc(it.reportId)} · ระเบียบวิธี v${esc(it.version)}</li></ul>
        ${ul(Object.values(it.methodology), 'imeth')}
        ${lr ? `<p class="hint">ความจำของ agent: ${lr.reports} รายงาน · ประเมินสัญญาณย้อนหลังแล้ว ${lr.alertsEvaluated} ครั้ง · regime เปลี่ยน ${lr.regimeFlips} ครั้ง. ${esc(lr.note)}</p>${ul(lr.suggestions)}` : ''}
      </details>`;
  }

  function renderAgent() {
    const a = state.snap.agent, b = a.brief;
    const rg = $('#regime'), it = a.intel && a.intel.regime && a.intel.risk ? a.intel : null;
    if (it) {   // Market Intelligence v1.1; the older 4-line brief stays as the fallback
      rg.textContent = `${it.risk.label} ${it.risk.score}`; rg.className = 'pill ' + (it.risk.label === 'RISK-ON' ? 'good' : it.risk.label === 'RISK-OFF' ? 'bad' : 'warn');
      $('#brief').innerHTML = intelHtml(it);
      const more = $('#intelMore'); more.open = state.briefOpen; more.ontoggle = () => { state.briefOpen = more.open; };
    } else {
      rg.textContent = b.regime; rg.className = 'pill ' + (b.regime === 'RISK-ON' ? 'good' : b.regime === 'RISK-OFF' ? 'bad' : 'warn');
      $('#brief').innerHTML = `<p class="hl">${esc(b.headline)}</p><ul>${b.lines.map((l) => `<li>${esc(l)}</li>`).join('')}</ul>` + (a.intel && a.intel.error ? `<p class="hint">Market Intelligence ไม่พร้อมใช้งาน: ${esc(a.intel.error)}</p>` : '');
    }
    $('#agentTabs').innerHTML = TABS.map((t) => `<button role="tab" data-v="${t.k}" aria-selected="${t.k === state.tab}">${t.l}<span class="n">${a.lists[t.k].length}</span></button>`).join('');
    const t = TABS.find((x) => x.k === state.tab), list = a.lists[state.tab].map((s) => state.by[s]).filter(Boolean);
    $('#agentList').innerHTML = `<div class="tabdesc">${t.d}</div>` + (list.length ? list.map(ideaRow).join('') : '<div class="empty">วันนี้ไม่มีหุ้นเข้าเกณฑ์นี้</div>');
  }

  // ---------- sectors / movers / feed ----------
  function renderSectors() {
    const k = state.period === 'r252' ? 'ytd' : state.period, rows = state.snap.sectors.filter((s) => s[k] != null).sort((a, b) => b[k] - a[k]);
    const max = Math.max(0.5, ...rows.map((s) => Math.abs(s[k])));
    $('#sectors').innerHTML = rows.map((s) => `<div class="srow" title="${esc(s.etf)}"><span class="nm">${esc(s.name)}</span><span class="bar"><i class="${s[k] >= 0 ? 'p' : 'n'}" style="width:${(Math.abs(s[k]) / max * 50).toFixed(1)}%"></i></span><span class="v ${dir(s[k])}">${pct(s[k])}</span></div>`).join('')
      + (state.period === 'r252' ? '<div class="hint">ช่วง 1Y ไม่มีในข้อมูลกลุ่ม จึงแสดง YTD แทน</div>' : '');
  }
  function renderMovers() {
    const st = state.snap.stocks.filter((s) => s.chg != null).sort((a, b) => b.chg - a.chg);
    const row = (s) => `<button class="mv" data-s="${esc(s.s)}"><b>${esc(s.s)}</b><span>${px(s.px)}</span><span class="${dir(s.chg)}">${pct(s.chg)}</span></button>`;
    $('#movers').innerHTML = `<div>${st.slice(0, 5).map(row).join('')}</div><div>${st.slice(-5).reverse().map(row).join('')}</div>`;
  }
  function renderFeed() {
    $('#feed').innerHTML = state.snap.agent.feed.map((f) => `<button class="frow ${f.kind}" data-s="${esc(f.s)}"><b>${esc(f.s)}</b><span>${esc(f.t)}<small>${esc(f.d)}</small></span></button>`).join('') || '<div class="empty">ยังไม่มีสัญญาณใหม่</div>';
  }

  // ---------- watchlist ----------
  function renderTable(prev) {
    const head = $('#watch thead');
    head.innerHTML = '<tr>' + COLS.map((c) => {
      const on = state.sort.k === c.k, sortable = c.k !== 'spark';
      return `<th class="${c.cls || ''}"${on ? ` aria-sort="${state.sort.dir > 0 ? 'ascending' : 'descending'}"` : ''}>${sortable ? `<button data-k="${c.k}">${c.l}${on ? (state.sort.dir > 0 ? ' ▲' : ' ▼') : ''}</button>` : `<button disabled>${c.l}</button>`}</th>`;
    }).join('') + '</tr>';
    const q = state.q.trim().toUpperCase();
    let rows = state.snap.stocks.filter((s) => (state.sector === 'ALL' || s.sec === state.sector) && (!state.favOnly || state.fav.has(s.s)) && (!q || s.s.includes(q) || s.n.toUpperCase().includes(q)));
    const { k, dir: d } = state.sort, col = COLS.find((c) => c.k === k);
    rows.sort((a, b) => {
      if (k === 'fav') return (state.fav.has(b.s) - state.fav.has(a.s)) * -d || a.s.localeCompare(b.s);
      const x = a[k], y = b[k];
      if (x == null && y == null) return 0; if (x == null) return 1; if (y == null) return -1;
      return (col && col.str ? String(x).localeCompare(String(y)) : x - y) * d;
    });
    $('#watchCount').textContent = `${rows.length}/${state.snap.stocks.length}`;
    const rsiCls = (r) => (r == null ? '' : r >= 70 ? 'down' : r <= 30 ? 'up' : '');
    $('#watch tbody').innerHTML = rows.map((s) => {
      const changed = prev && prev[s.s] && prev[s.s].px !== s.px;
      return `<tr data-s="${esc(s.s)}"><td class="l"><button class="star" aria-pressed="${state.fav.has(s.s)}" aria-label="ติดตาม ${esc(s.s)}">★</button></td>
      <td class="l sym"><b>${esc(s.s)}</b><span>${esc(s.n)}</span></td><td class="${changed ? 'flash' : ''}">${px(s.px)}</td><td class="${dir(s.chg)}">${pct(s.chg)}</td>
      <td class="l"><span class="tag ${s.v}">${esc(s.vt)}</span></td><td><span class="sbar"><i><b style="width:${s.score}%"></b></i>${s.score}</span></td>
      <td class="${dir(s.r5)}">${pct(s.r5, 1)}</td><td class="${dir(s.r21)}">${pct(s.r21, 1)}</td><td class="${dir(s.ytd)}">${pct(s.ytd, 1)}</td>
      <td class="${rsiCls(s.rsi)}">${s.rsi == null ? '—' : NF0.format(s.rsi)}</td><td class="${dir(s.d50)}">${pct(s.d50, 1)}</td><td class="${dir(s.offHi)}">${pct(s.offHi, 1)}</td>
      <td>${s.pe == null ? '—' : NF1.format(s.pe)}</td><td>${cap(s.mcap)}</td><td>${sparkSvg(s.spark)}</td></tr>`;
    }).join('') || `<tr><td colspan="${COLS.length}" class="empty">ไม่พบหุ้นตามตัวกรอง</td></tr>`;
  }

  // ---------- detail drawer ----------
  const sma = (a, n) => { const o = Array(a.length).fill(null); let s = 0; for (let i = 0; i < a.length; i++) { s += a[i]; if (i >= n) s -= a[i - n]; if (i >= n - 1) o[i] = s / n; } return o; };
  const ema = (a, n) => { const o = Array(a.length).fill(null), k = 2 / (n + 1); let e = null; for (let i = 0; i < a.length; i++) { if (i === n - 1) e = a.slice(0, n).reduce((x, y) => x + y, 0) / n; else if (i >= n) e = a[i] * k + e * (1 - k); o[i] = e; } return o; };
  function rsi(c, n = 14) {
    const o = Array(c.length).fill(null); if (c.length <= n) return o; let g = 0, l = 0;
    for (let i = 1; i <= n; i++) { const d = c[i] - c[i - 1]; g += Math.max(d, 0); l += Math.max(-d, 0); }
    g /= n; l /= n; o[n] = l ? 100 - 100 / (1 + g / l) : 100;
    for (let i = n + 1; i < c.length; i++) { const d = c[i] - c[i - 1]; g = (g * (n - 1) + Math.max(d, 0)) / n; l = (l * (n - 1) + Math.max(-d, 0)) / n; o[i] = l ? 100 - 100 / (1 + g / l) : 100; }
    return o;
  }
  function macd(c) {
    const f = ema(c, 12), s = ema(c, 26), line = f.map((v, i) => (v == null || s[i] == null ? null : v - s[i]));
    const st = line.findIndex((v) => v != null), sig = Array(Math.max(st, 0)).fill(null).concat(st < 0 ? [] : ema(line.slice(st), 9));
    return { line, sig, hist: line.map((v, i) => (v == null || sig[i] == null ? null : v - sig[i])) };
  }
  function prep(H) { return Object.assign(H, { s20: sma(H.c, 20), s50: sma(H.c, 50), s200: sma(H.c, 200), rsi: rsi(H.c), macd: macd(H.c) }); }

  async function openDetail(sym) {
    const s = state.by[sym];
    if (!s) { toast(`${sym} ยังไม่อยู่ในรายการ เพิ่มได้ที่ config/universe.json แล้วรัน build ใหม่`); return; }
    state.detail = sym; state.hover = null;
    $('#drawer').hidden = false; $('#scrim').hidden = false; $('#tip').hidden = true;
    refreshDetail();
    if (!state.hist[sym]) {
      try {
        const r = await fetch(`data/hist/${safe(sym)}.json`); if (!r.ok) throw new Error(r.status);
        state.hist[sym] = await r.json();
      } catch (e) { $('#legend').textContent = 'โหลดประวัติราคาไม่สำเร็จ'; return; }
    }
    if (state.detail === sym) refreshDetail();
    $('#dClose').focus();
  }
  function closeDetail() { state.detail = null; $('#drawer').hidden = true; $('#scrim').hidden = true; }

  function refreshDetail() {
    const s = state.by[state.detail]; if (!s) return;
    $('#dSym').textContent = s.s; $('#dName').textContent = s.n + (s.sec ? ' · ' + s.sec : '');
    const fav = $('#dFav'); fav.hidden = !!s.macro; fav.setAttribute('aria-pressed', state.fav.has(s.s));
    $('#dQuote').innerHTML = `<span class="big">${px(s.px)}</span><span class="chg ${dir(s.chg)}">${pct(s.chg)} (${s.prev != null ? (s.px - s.prev >= 0 ? '+' : '−') + NF2.format(Math.abs(s.px - s.prev)) : '—'})</span>${s.vt ? `<span class="tag ${s.v}">${esc(s.vt)}</span>` : ''}${s.score ? `<span class="hint">Agent score <b class="mono" style="color:var(--accent)">${s.score}</b>/99</span>` : ''}`;
    const st = [
      ['ช่วงราคาวันนี้', `${px(s.dayL)} – ${px(s.dayH)}`],
      ['กรอบ 52 สัปดาห์', `${px(s.lo52)} – ${px(s.hi52)}<div class="rng"><i style="left:${Math.max(0, Math.min(100, s.pos52))}%"></i></div>`],
      ['จาก high 52W', `<span class="${dir(s.offHi)}">${pct(s.offHi, 1)}</span>`],
      ['RSI 14', s.rsi ?? '—'],
      ['เทียบ SMA 20 / 50 / 200', [s.d20, s.d50, s.d200].map((v) => `<span class="${dir(v)}">${pct(v, 1)}</span>`).join(' / ')],
      ['1W / 1M / 3M', [s.r5, s.r21, s.r63].map((v) => `<span class="${dir(v)}">${pct(v, 1)}</span>`).join(' / ')],
      ['YTD / 1Y', [s.ytd, s.r252].map((v) => `<span class="${dir(v)}">${pct(v, 1)}</span>`).join(' / ')],
      ['วอลุ่ม (เทียบเฉลี่ย 20 วัน)', `${vol(s.vol)}${s.volR != null ? ` (${NF2.format(s.volR)}x)` : ''}`],
    ];
    if (!s.macro) st.push(['Market cap', cap(s.mcap)], ['P/E (ประมาณ) / เฉลี่ย 5 ไตรมาส', s.pe != null ? `${NF1.format(s.pe)} / ${NF1.format(s.peAvg)} <span class="${dir(-s.peDisc)}">(${pct(s.peDisc, 0)})</span>` : '—'],
      ['P/S (ประมาณ) / เฉลี่ย', s.ps != null ? `${NF1.format(s.ps)} / ${NF1.format(s.psAvg)}` : '—']);
    $('#dStats').innerHTML = st.map(([k, v]) => `<div><div class="k">${k}</div><div class="v">${v}</div></div>`).join('');
    $('#dAgent').innerHTML = s.macro ? '' : `<h3>AGENT ANALYSIS</h3>${s.note ? `<p class="note">${esc(s.note)}</p>` : ''}` +
      (s.sig.length ? `<ul>${s.sig.slice().sort((a, b) => b.w - a.w).map((x) => `<li><span><span class="tag ${x.kind}">${esc(x.t)}</span></span><span>${esc(x.d)}</span></li>`).join('')}</ul>` : '<p class="hint">ยังไม่มีสัญญาณเด่นจากกฎที่ตั้งไว้</p>') +
      '<p class="small">P/E และ P/S ประมาณจากค่ารายไตรมาสล่าสุดของ Yahoo ปรับตามราคาปัจจุบัน · ผลสแกนเป็นการคัดกรองอัตโนมัติ ไม่ใช่คำแนะนำซื้อขาย</p>';
    const H = state.hist[state.detail];
    if (H) {
      const n = H.c.length - 1;   // fold the live quote into the last bar
      if (s.px != null && H.c[n] !== s.px) { H.c[n] = s.px; H.h[n] = Math.max(H.h[n], s.px); H.l[n] = Math.min(H.l[n], s.px); H.s20 = null; }
      if (!H.s20) prep(H);
      drawChart();
    } else $('#legend').textContent = 'กำลังโหลดกราฟ…';
  }

  function drawChart() {
    const H = state.hist[state.detail], cv = $('#chart'); if (!H || !cv.clientWidth) return;
    const dpr = window.devicePixelRatio || 1, W = cv.clientWidth, Hh = cv.clientHeight;
    cv.width = W * dpr; cv.height = Hh * dpr;
    const g = cv.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, Hh);
    const N = H.c.length, n = Math.min(state.range, N), i0 = N - n, padR = 54, padL = 4, plotW = W - padL - padR, step = plotW / n;
    const avail = Hh - 20 - 12, pP = { y: 4, h: avail * 0.6 }, pR = { y: pP.y + pP.h + 6, h: avail * 0.16 }, pM = { y: pR.y + pR.h + 6, h: avail * 0.24 };
    const X = (i) => padL + (i - i0 + 0.5) * step;
    const rng = (arrs) => { let mn = Infinity, mx = -Infinity; for (const a of arrs) for (let i = i0; i < N; i++) { const v = a[i]; if (v != null) { if (v < mn) mn = v; if (v > mx) mx = v; } } return [mn, mx]; };
    g.font = '10.5px "IBM Plex Mono", monospace'; g.textBaseline = 'middle';
    const frame = (p) => { g.strokeStyle = C.line; g.lineWidth = 1; g.strokeRect(padL + 0.5, p.y + 0.5, plotW, p.h); };
    const paneLabel = (p, lbl) => { g.textAlign = 'left'; g.fillStyle = 'rgba(14,18,23,.85)'; g.fillRect(padL + 2, p.y + 2, g.measureText(lbl).width + 10, 15); g.fillStyle = C.muted; g.fillText(lbl, padL + 7, p.y + 10); };
    const yaxis = (p, mn, mx, ticks, fmt, avoid) => { const Y = (v) => p.y + p.h - ((v - mn) / (mx - mn)) * p.h; g.textAlign = 'left'; for (const t of ticks) { const y = Math.round(Y(t)) + 0.5; g.strokeStyle = 'rgba(255,255,255,.05)'; g.beginPath(); g.moveTo(padL, y); g.lineTo(padL + plotW, y); g.stroke(); if (avoid != null && Math.abs(y - Y(avoid)) < 14) continue; g.fillStyle = C.muted; g.fillText(fmt(t), padL + plotW + 6, y); } return Y; };
    const nice = (mn, mx, cnt) => { const raw = (mx - mn) / cnt, mag = Math.pow(10, Math.floor(Math.log10(raw))), f = raw / mag, st = (f < 1.5 ? 1 : f < 3 ? 2 : f < 7 ? 5 : 10) * mag, o = []; for (let v = Math.ceil(mn / st) * st; v <= mx; v += st) o.push(v); return o; };
    const line = (a, Y, col, w = 1.5) => { g.strokeStyle = col; g.lineWidth = w; g.beginPath(); let on = false; for (let i = i0; i < N; i++) { if (a[i] == null) { on = false; continue; } const x = X(i), y = Y(a[i]); on ? g.lineTo(x, y) : g.moveTo(x, y); on = true; } g.stroke(); };

    // price pane
    let [lo, hi] = rng([H.l, H.h]); const pad = (hi - lo) * 0.06 || 1; lo -= pad; hi += pad;
    frame(pP);
    const YP = yaxis(pP, lo, hi, nice(lo, hi, 5), (v) => (v >= 1000 ? NF0.format(v) : NF2.format(v)), H.c[N - 1]);
    const vmax = Math.max(...H.v.slice(i0)) || 1, bw = Math.max(1, Math.min(14, step * 0.64));
    for (let i = i0; i < N; i++) {
      const upDay = H.c[i] >= H.o[i], x = X(i), col = upDay ? C.up : C.down;
      g.fillStyle = upDay ? 'rgba(47,201,138,.22)' : 'rgba(242,96,93,.22)';
      const vh = (H.v[i] / vmax) * pP.h * 0.2; g.fillRect(x - bw / 2, pP.y + pP.h - vh, bw, vh);
      g.strokeStyle = col; g.lineWidth = 1; g.beginPath(); g.moveTo(Math.round(x) + 0.5, YP(H.h[i])); g.lineTo(Math.round(x) + 0.5, YP(H.l[i])); g.stroke();
      const yo = YP(H.o[i]), yc = YP(H.c[i]), top = Math.min(yo, yc), bh = Math.max(1, Math.abs(yc - yo));
      if (upDay && bw >= 4) { g.fillStyle = '#0e1217'; g.fillRect(x - bw / 2, top, bw, bh); g.strokeRect(Math.round(x - bw / 2) + 0.5, Math.round(top) + 0.5, Math.round(bw) - 1, Math.max(1, Math.round(bh) - 1)); }
      else { g.fillStyle = col; g.fillRect(x - bw / 2, top, bw, bh); }
    }
    g.save(); g.beginPath(); g.rect(padL, pP.y, plotW, pP.h); g.clip();
    line(H.s20, YP, C.s1); line(H.s50, YP, C.s2); line(H.s200, YP, C.s3); g.restore();
    const yl = YP(H.c[N - 1]); g.fillStyle = H.c[N - 1] >= H.c[N - 2] ? C.up : C.down; g.fillRect(padL + plotW + 1, yl - 8, padR - 2, 16);
    g.fillStyle = '#08110c'; g.textAlign = 'left'; g.fillText(H.c[N - 1] >= 1000 ? NF0.format(H.c[N - 1]) : NF2.format(H.c[N - 1]), padL + plotW + 6, yl);

    // RSI pane
    frame(pR);
    const YR = yaxis(pR, 0, 100, [30, 70], (v) => v);
    g.fillStyle = 'rgba(255,163,26,.05)'; g.fillRect(padL, YR(70), plotW, YR(30) - YR(70));
    line(H.rsi, YR, C.accent); paneLabel(pR, 'RSI 14');

    // MACD pane
    const M = H.macd; let [ml, mh] = rng([M.line, M.sig, M.hist]); const mm = Math.max(Math.abs(ml), Math.abs(mh)) * 1.1 || 1;
    frame(pM);
    const YM = yaxis(pM, -mm, mm, [0], () => '0');
    for (let i = i0; i < N; i++) { const v = M.hist[i]; if (v == null) continue; g.fillStyle = v >= 0 ? 'rgba(47,201,138,.55)' : 'rgba(242,96,93,.55)'; const y0 = YM(0), y1 = YM(v); g.fillRect(X(i) - bw / 2, Math.min(y0, y1), bw, Math.max(1, Math.abs(y1 - y0))); }
    line(M.line, YM, C.s1); line(M.sig, YM, C.s3); paneLabel(pM, 'MACD 12 26 9');

    // time axis
    g.fillStyle = C.muted; g.textAlign = 'center'; let lastM = -1, lastX = -99;
    const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    for (let i = i0; i < N; i++) { const m = Math.floor(H.d[i] / 100) % 100; if (m !== lastM) { const x = X(i); if (i > i0 && x - lastX > 44) { g.fillText(m === 1 ? String(Math.floor(H.d[i] / 10000)) : MON[m - 1], x, Hh - 9); lastX = x; } lastM = m; } }

    // crosshair
    const hv = state.hover != null && state.hover >= i0 ? state.hover : N - 1;
    if (state.hover != null) { const x = Math.round(X(hv)) + 0.5; g.strokeStyle = 'rgba(255,255,255,.35)'; g.setLineDash([3, 3]); g.beginPath(); g.moveTo(x, pP.y); g.lineTo(x, pM.y + pM.h); g.stroke(); g.setLineDash([]); }
    const f = (v) => (v == null ? '—' : NF2.format(v)), pc = hv > 0 ? (H.c[hv] / H.c[hv - 1] - 1) * 100 : null;
    $('#legend').innerHTML = `<span><b>${dayStr(H.d[hv])}</b></span><span>O <b>${f(H.o[hv])}</b> H <b>${f(H.h[hv])}</b> L <b>${f(H.l[hv])}</b> C <b>${f(H.c[hv])}</b> <b class="${dir(pc)}">${pct(pc)}</b></span><span>Vol <b>${vol(H.v[hv])}</b></span>
      <span><i class="sw" style="background:${C.s1}"></i>SMA20 <b>${f(H.s20[hv])}</b></span><span><i class="sw" style="background:${C.s2}"></i>SMA50 <b>${f(H.s50[hv])}</b></span><span><i class="sw" style="background:${C.s3}"></i>SMA200 <b>${f(H.s200[hv])}</b></span>
      <span><i class="sw" style="background:${C.accent}"></i>RSI <b>${H.rsi[hv] == null ? '—' : NF1.format(H.rsi[hv])}</b></span><span><i class="sw" style="background:${C.s1}"></i>MACD <b>${f(M.line[hv])}</b> <i class="sw" style="background:${C.s3}"></i>Signal <b>${f(M.sig[hv])}</b></span>`;
    cv._geo = { i0, N, step, padL };
  }

  // ---------- misc ----------
  let toastT;
  function toast(msg) { const t = $('#toast'); t.textContent = msg; t.hidden = false; clearTimeout(toastT); toastT = setTimeout(() => { t.hidden = true; }, 4200); }
  function toggleFav(sym) { state.fav.has(sym) ? state.fav.delete(sym) : state.fav.add(sym); saveFav(); renderTable(); if (state.detail === sym) $('#dFav').setAttribute('aria-pressed', state.fav.has(sym)); }

  function wire() {
    renderSeg('#periodSeg', PERIODS.map((p) => ({ v: p.k, l: p.l })), state.period, (v) => { state.period = v; renderHeat(); renderSectors(); });
    renderSeg('#rangeSeg', RANGES.map((r) => ({ v: String(r.n), l: r.l })), String(state.range), (v) => { state.range = +v; state.hover = null; drawChart(); });
    document.addEventListener('click', (e) => {
      const star = e.target.closest('.star'); if (star) { e.stopPropagation(); toggleFav(star.closest('tr').dataset.s); return; }
      const th = e.target.closest('#watch thead button[data-k]');
      if (th) { const k = th.dataset.k; state.sort = { k, dir: state.sort.k === k ? -state.sort.dir : (k === 's' || k === 'v' ? 1 : -1) }; renderTable(); return; }
      const tab = e.target.closest('#agentTabs button'); if (tab) { state.tab = tab.dataset.v; renderAgent(); return; }
      const t = e.target.closest('[data-s]'); if (t && !e.target.closest('#drawer')) openDetail(t.dataset.s);
    });
    const heat = $('#heat');
    heat.addEventListener('mousemove', (e) => { const t = e.target.closest('.tile'); t ? showTip(state.by[t.dataset.s], e) : ($('#tip').hidden = true); });
    heat.addEventListener('mouseleave', () => { $('#tip').hidden = true; });
    $('#scrim').onclick = closeDetail; $('#dClose').onclick = closeDetail;
    $('#dFav').onclick = () => toggleFav(state.detail);
    $('#favOnly').onclick = (e) => { state.favOnly = !state.favOnly; e.currentTarget.setAttribute('aria-pressed', state.favOnly); renderTable(); };
    $('#sectorSel').onchange = (e) => { state.sector = e.target.value; renderTable(); };
    $('#filter').oninput = (e) => { state.q = e.target.value; renderTable(); };
    $('#cmdForm').addEventListener('submit', (e) => {
      e.preventDefault(); const inp = $('#cmd'), v = inp.value.trim().toUpperCase(); if (!v) return;
      const hit = state.by[v] || state.snap.stocks.find((s) => s.n.toUpperCase().startsWith(v));
      if (hit) { inp.value = ''; inp.blur(); openDetail(hit.s); } else toast(`ไม่พบ ${v} ในรายการ เพิ่มได้ที่ config/universe.json แล้วรัน build ใหม่`);
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') { if (state.detail) closeDetail(); else document.activeElement.blur(); }
      else if (e.key === '/' && !/INPUT|SELECT|TEXTAREA/.test(document.activeElement.tagName)) { e.preventDefault(); $('#cmd').focus(); }
    });
    const cv = $('#chart');
    const move = (e) => { const g = cv._geo; if (!g) return; const r = cv.getBoundingClientRect(), i = g.i0 + Math.floor((e.clientX - r.left - g.padL) / g.step); const h = Math.max(g.i0, Math.min(g.N - 1, i)); if (h !== state.hover) { state.hover = h; drawChart(); } };
    cv.addEventListener('pointermove', move); cv.addEventListener('pointerdown', move);
    cv.addEventListener('pointerleave', () => { state.hover = null; drawChart(); });
    let rz; new ResizeObserver(() => { clearTimeout(rz); rz = setTimeout(() => { renderHeat(); if (state.detail) drawChart(); }, 80); }).observe(document.body);
  }

  async function start(saved) {
    for (const k of ['period', 'tab', 'sector', 'range', 'favOnly']) if (saved && saved[k] != null) state[k] = saved[k];
    if (saved && saved.sort) state.sort = saved.sort;
    wire(); tick(); setInterval(tick, 1000); setInterval(renderStatus, 5000);
    await load(true);
    if (!state.snap) return;
    const secs = [...new Set(state.snap.stocks.map((s) => s.sec))];
    $('#sectorSel').innerHTML = '<option value="ALL">ทุกกลุ่ม</option>' + secs.map((s) => `<option${s === state.sector ? ' selected' : ''}>${esc(s)}</option>`).join('');
    $('#favOnly').setAttribute('aria-pressed', state.favOnly);
    $('#symList').innerHTML = state.snap.stocks.map((s) => `<option value="${esc(s.s)}">${esc(s.n)}</option>`).join('');
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { if (state.detail) drawChart(); });
    if (saved && saved.detail) openDetail(saved.detail);
    setInterval(() => load(false), POLL_MS);
  }

  const hot = window.claude && window.claude.hot;
  if (hot && hot.snapshot) hot.snapshot(() => ({ period: state.period, tab: state.tab, sector: state.sector, range: state.range, favOnly: state.favOnly, sort: state.sort, detail: state.detail }));
  if (hot && hot.ready) hot.ready(start); else start((hot && hot.data) || {});
})();
