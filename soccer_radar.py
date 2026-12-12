import os, re, csv, json, time, requests
from datetime import datetime, timezone, timedelta
from playwright.sync_api import sync_playwright

TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN", "")
ADMIN_CHAT_ID = "1037730962"
SUBSCRIBERS_FILE = "subscribers.json"
SOCCER_RECORD_FILE = "soccer_delta4_records.csv"
RUN_DURATION_SEC = 19800
SCAN_INTERVAL = 90
TOP5_KEYWORDS = {"英超", "英格蘭超級聯賽", "Premier League", "西甲", "西班牙甲級聯賽", "La Liga", "德甲", "德國甲級聯賽", "Bundesliga", "義甲", "意大利甲級聯賽", "義大利甲級聯賽", "Serie A", "法甲", "法國甲級聯賽", "Ligue 1"}
CSV_HEADERS = ["比賽日期", "比賽ID", "聯賽", "觸發規則", "觸發分鐘", "觸發時間(台灣)", "主隊", "客隊", "觸發時比分", "最終比分", "比賽狀態", "賽果"]

def get_tw_now(): return datetime.now(timezone(timedelta(hours=8)))
def encode_watermark(cid):
    try: return "".join({"0": "\u200b", "1": "\u200c"}[b] for b in bin(int(abs(int(cid))))[2:]) + "\u200d"
    except Exception: return ""

def load_subs():
    subs = json.load(open(SUBSCRIBERS_FILE, "r", encoding="utf-8")) if os.path.exists(SUBSCRIBERS_FILE) else {}
    ids = [c for c, i in subs.items() if i.get("active", True)]
    if ADMIN_CHAT_ID not in ids: ids.append(ADMIN_CHAT_ID)
    return ids

def broadcast_tg(text):
    if not TG_BOT_TOKEN: return print(text)
    for c in load_subs():
        try: requests.post(f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage", json={"chat_id": c, "text": text + encode_watermark(c), "parse_mode": "Markdown"}, timeout=10)
        except Exception: pass

def parse_stat(lines, kw):
    for line in lines:
        p = [x.strip() for x in line.split("\t") if x.strip()]
        if len(p) == 3 and p[1] == kw:
            try: return int(p[0]), int(p[2])
            except ValueError: return 0, 0
    return 0, 0

def evaluate(m):
    if not (60 <= m["minute"] <= 65): return None
    hs, aws = m["home_score"], m["away_score"]
    if hs + aws >= 3 or (hs, aws) not in [(0, 0), (1, 1)]: return None
    h_s, a_s, h_c, a_c = m["home_shots"], m["away_shots"], m["home_corners"], m["away_corners"]
    wn = "\n⚠️ 假日賽事變數較高，建議單場注碼減半（嚴守均注）" if get_tw_now().weekday() in (5, 6) else ""
    if h_s >= 10 and h_c >= 5:
        return {"rule": "D4-A 主場圍攻破蛋", "msg": f"⚽ 📈 **[足球雷達] Soccer Delta-4 黃金訊號 ({m['minute']}')**\n聯賽：{m['league']}｜{m['home']} (主) vs {m['away']} (客)\n目前比分：{hs}:{aws}｜主隊射門 {h_s} 次、角球 {h_c} 個\n歷史回測：主隊不敗率 **94.9%**｜下半場破蛋率 **87.2%**\n🎯 **模型方向：全場大 1.5 / 2.5 球 或 主隊受讓 0**{wn}"}
    if (h_s + a_s) >= 16 and h_s >= 6 and a_s >= 5:
        return {"rule": "D4-B 高壓對轟均值回歸", "msg": f"⚽ 🔥 **[足球雷達] Soccer Delta-4 對攻訊號 ({m['minute']}')**\n聯賽：{m['league']}｜{m['home']} (主) vs {m['away']} (客)\n目前比分：{hs}:{aws}｜雙方射門 {h_s}:{a_s}（角球 {h_c}:{a_c}）\n🎯 **模型方向：全場大 1.5 / 2.5 球**{wn}"}
    if (h_s + a_s) <= 8 and (h_c + a_c) <= 4:
        ou = "1.5 小" if hs + aws == 0 else "3.5 小"
        return {"rule": "D4-C 悶戰一球空間小分", "msg": f"⚽ 🛡️ **[足球雷達] Soccer Delta-4 防守小分 ({m['minute']}')**\n聯賽：{m['league']}｜{m['home']} (主) vs {m['away']} (客)\n目前比分：{hs}:{aws}｜雙方射門僅 {h_s + a_s} 次\n🎯 **模型方向：全場 {ou}**{wn}"}
    return None

def wait_cf(page):
    for _ in range(6):
        if "Just a moment" not in page.title(): return True
        page.wait_for_timeout(2500)
    return "Just a moment" not in page.title()

def scan(page, sent):
    page.goto("https://tw.betsapi.com/soccer/in-play", wait_until="domcontentloaded", timeout=25000)
    if not wait_cf(page): return print("⚠️ BetsAPI 驗證中，下輪重試")
    cands, cur_lg = [], ""
    for tr in page.locator("table tr").all():
        txt = tr.inner_text().strip()
        if not txt: continue
        if any(k in txt for k in TOP5_KEYWORDS) and len(txt) < 40:
            cur_lg = next((k for k in TOP5_KEYWORDS if k in txt), "")
            continue
        if not cur_lg: continue
        mm, ms = re.search(r"\b(6[0-5])\s*'", txt), re.search(r"\b([01])\s*-\s*([01])\b", txt)
        lk = tr.locator("a[href*='/soccer/r/']").first
        if mm and ms and lk.count() > 0:
            href = lk.get_attribute("href") or ""
            mid = re.search(r"/soccer/r/(\d+)/", href)
            if mid and mid.group(1) not in sent:
                ts = [x.strip() for x in lk.inner_text().split("vs") if x.strip()]
                cands.append({"match_id": mid.group(1), "league": cur_lg, "minute": int(mm.group(1)), "home": ts[0] if ts else "主隊", "away": ts[1] if len(ts)>1 else "客隊", "home_score": int(ms.group(1)), "away_score": int(ms.group(2)), "url": "https://tw.betsapi.com" + href if href.startswith("/") else href})
    for c in cands:
        try:
            page.goto(c["url"], wait_until="domcontentloaded", timeout=20000)
            wait_cf(page)
            lines = page.locator("body").inner_text().split("\n")
            c["home_shots"], c["away_shots"] = parse_stat(lines, "射門")
            c["home_corners"], c["away_corners"] = parse_stat(lines, "角球")
            dec = evaluate(c)
            if dec:
                broadcast_tg(dec["msg"])
                sent.add(c["match_id"])
                nt = get_tw_now()
                ex = os.path.exists(SOCCER_RECORD_FILE)
                with open(SOCCER_RECORD_FILE, "a", newline="", encoding="utf-8-sig") as f:
                    w = csv.DictWriter(f, fieldnames=CSV_HEADERS)
                    if not ex: w.writeheader()
                    w.writerow({"比賽日期": nt.strftime("%Y%m%d"), "比賽ID": c["match_id"], "聯賽": c["league"], "觸發規則": dec["rule"], "觸發分鐘": f"{c['minute']}'", "觸發時間(台灣)": nt.strftime("%H:%M:%S"), "主隊": c["home"], "客隊": c["away"], "觸發時比分": f"{c['home_score']}:{c['away_score']}", "最終比分": "-", "比賽狀態": "進行中", "賽果": "待完賽"})
        except Exception as e: print(f"解析異常: {e}")

def main():
    st = time.time()
    sent = {r.get("比賽ID", "") for r in csv.DictReader(open(SOCCER_RECORD_FILE, encoding="utf-8-sig"))} if os.path.exists(SOCCER_RECORD_FILE) else set()
    print(f"🚀 BetsAPI 足球反偵測雷達啟動，已載入 {len(sent)} 筆")
    with sync_playwright() as p:
        b = p.chromium.launch(headless=False, args=["--disable-blink-features=AutomationControlled", "--no-sandbox"])
        ctx = b.new_context(viewport={"width": 1366, "height": 768}, locale="zh-TW", timezone_id="Asia/Taipei", user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
        ctx.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
        page = ctx.new_page()
        while (time.time() - st) < RUN_DURATION_SEC:
            try: scan(page, sent)
            except Exception as e: print(f"掃描異常: {e}")
            time.sleep(SCAN_INTERVAL)
        b.close()

if __name__ == "__main__": main()
