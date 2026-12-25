# US Market Terminal

แดชบอร์ดติดตามหุ้นอเมริกาสไตล์ terminal: heatmap ตามกลุ่มอุตสาหกรรม, watchlist, กราฟแท่งเทียน (SMA / RSI / MACD)
และ **Agent** ที่สแกนหุ้นทุกตัวทุกครั้งที่ข้อมูลอัปเดต เพื่อบอกว่าตัวไหนน่าสนใจ ตัวไหนเริ่มถูก ตัวไหนเทคนิคเริ่มกลับตัวเป็นขาขึ้น

ไม่ต้องใช้ API key และไม่มี dependency นอกจาก Python 3.9+ (ใช้ standard library ล้วน) ข้อมูลมาจาก Yahoo Finance

## ใช้งาน 2 แบบ

### 1) Live บนเครื่องตัวเอง (เรียลไทม์ที่สุด)

```bash
python3 server.py
```

เปิด http://localhost:8000 ช่วงตลาดเปิด ราคาจะอัปเดตทุก 20 วินาที (ปรับได้ด้วย `REFRESH_SECONDS=15`)
นอกเวลาตลาดอัปเดตทุก 5 นาที

### 2) ออนไลน์ผ่าน GitHub Pages (ฟรี เปิดจากมือถือได้)

1. push โปรเจกต์นี้ขึ้น GitHub (repo แบบ public ใช้ Pages ได้ฟรี)
2. ที่ repo ไปที่ **Settings → Pages → Source** แล้วเลือก **GitHub Actions**
3. เสร็จแล้ว workflow `.github/workflows/update.yml` จะดึงข้อมูลใหม่และ deploy เองทุก ~10 นาทีในช่วงตลาดเปิด

หมายเหตุ: cron ของ GitHub Actions ไม่รับประกันเวลาเป๊ะ ช่วงคนใช้เยอะอาจช้ากว่า 10 นาที
ถ้าต้องการราคาสดระดับวินาที ให้ใช้แบบที่ 1

## Agent ทำงานอย่างไร

Agent เป็นชุดกฎ (rule-based) ใน `engine/analysis.py` ไม่ใช่ LLM จึงให้ผลเหมือนเดิมทุกครั้งกับข้อมูลชุดเดียวกัน และตรวจสอบย้อนได้ว่าทำไมหุ้นถึงติดรายการ

| กลุ่ม | ตัวอย่างกฎ |
|---|---|
| กลับตัวขึ้น | MACD ตัดขึ้นใต้ศูนย์, RSI ฟื้นจาก oversold, ราคากลับยืนเหนือ SMA20/50/200, Golden Cross, Bullish Divergence, ยก low + เบรก high 10 วัน |
| เริ่มถูก | P/E ต่ำกว่าค่าเฉลี่ย 5 ไตรมาสของตัวเอง, ลงจาก high 52 สัปดาห์เกิน 20%, RSI oversold, ต่ำกว่า SMA200, P/E ต่ำกว่าค่ากลางของกลุ่ม |
| โมเมนตัม | New high 52 สัปดาห์, ราคา > SMA20 > SMA50 > SMA200, ชนะ S&P 500 ใน 3 เดือน |
| ระวัง | RSI overbought, หลุด SMA50/200, Death Cross, MACD ตัดลง, ลงแรงพร้อมวอลุ่ม |

แต่ละกฎมีน้ำหนัก รวมเป็น Agent score 1–99 หุ้นที่ทั้ง "ถูก" และ "เริ่มกลับตัว" ได้คะแนนพิเศษ

ข้อจำกัดที่ควรรู้:
- P/E และ P/S เป็นค่าประมาณ: ใช้ค่ารายไตรมาสล่าสุดจาก Yahoo ปรับตามราคาปัจจุบัน และเทียบกับค่าเฉลี่ย 5 ไตรมาสเท่านั้น
- วอลุ่มระหว่างวันยังไม่ครบวัน สัญญาณที่ใช้วอลุ่มจึงเชื่อถือได้หลังตลาดปิด
- ผลสแกนเป็นการคัดกรองเบื้องต้น ไม่ใช่คำแนะนำการลงทุน

## Market Intelligence (v1.1)

ทุกครั้งที่ข้อมูลอัปเดต `engine/intel.py` จะสร้างบทสรุปตลาดใน Agent Desk: Market Regime, Risk Score 0–100, Sector Rotation,
ความเคลื่อนไหวผิดปกติรายตัว, สิ่งที่ต้องติดตามสัปดาห์หน้า และสิ่งที่เปลี่ยนจากรายงานก่อนหน้า ทั้งหมดคำนวณด้วยกฎ ไม่ใช้ LLM

- น้ำหนักและเกณฑ์ทั้งหมดอยู่ใน `CONFIG` ต้นไฟล์ `engine/intel.py`
- ความจำ: `.cache/intel/history.json` (สำเนาที่ `site/data/intel_history.json`) เก็บหนึ่งรายงานต่อวันทำการ
- เหตุการณ์ที่ยืนยันแล้ว (FOMC, CPI, วันประกาศงบ) ใส่เองได้ที่ `config/events.json` ระบบจะไม่เดาวันที่ให้
- ทดสอบ: `python3 -m unittest discover -s tests`
- ทดลองเกณฑ์ใหม่โดยไม่แตะ production: `python3 research/evaluate.py '{"regime_bull": 0.45}'`

## ปรับแต่ง

- เพิ่ม/ลดหุ้น: แก้ `config/universe.json` (จัดตามกลุ่ม) แล้วรัน `python3 build.py`
- ปรับกฎหรือน้ำหนักของ agent: `engine/analysis.py`
- หน้าจอ: `site/index.html`, `site/app.css`, `site/app.js` (ไม่มี build step)

## โครงสร้าง

```
build.py            สร้าง site/data/snapshot.json + ประวัติราคารายตัว
server.py           โหมด live: เสิร์ฟหน้าเว็บ + อัปเดตข้อมูลอัตโนมัติ
engine/yahoo.py     ดึงข้อมูลจาก Yahoo Finance
engine/analysis.py  อินดิเคเตอร์ + กฎของ agent
config/universe.json
site/               หน้าเว็บ (static) ที่ deploy ขึ้น GitHub Pages
.github/workflows/update.yml
```
