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

def encode_watermark(chat_id: str) -> str:
    try:
        binary = bin(int(abs(int(chat_id))))[2:]
        return "".join({"0": "\u200b", "1": "\u200c"}[b] for b in binary) + "\u200d"
    except Exception: return ""

def load_active_subscribers():
    subs = json.load(open(SUBSCRIBERS_FILE, "r", encoding="utf-8")) if os.path.exists(SUBSCRIBERS_FILE) else {}
    ids = [cid for cid, info in subs.items() if info.get("active", True)]
    if ADMIN_CHAT_ID not in ids: ids.append(ADMIN_CHAT_ID)
    return ids

def broadcast_tg(text: str):
    if not TG_BOT_TOKEN: return print(text)
    for cid in load_active_subscribers():
        try: requests.post(f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage", json={"chat_id": cid, "text": text + encode_watermark(cid), "parse_mode": "Markdown"}, timeout=10)
        except Exception as e: print(f"發送失敗: {e}")

def parse_stat(lines, keyword):
    for line in lines:
        parts = [x.strip() for x in line.split("\t") if x.strip()]
        if len(parts) == 3 and parts[1] == keyword:
            try: return int(parts[0]), int(parts[2])
            except ValueError: return 0, 0
    return 0, 0
def evaluate_betsapi_match(m: dict):
    minute = m["minute"]
    if not (60 <= minute <= 65): return None
    hs, aws = m["home_score"], m["away_score"]
    total_goals = hs + aws
    if total_goals >= 3 or (hs, aws) not in [(0, 0), (1, 1)]: return None

    h_shots, a_shots = m["home_shots"], m["away_shots"]
    h_cor, a_cor = m["home_corners"], m["away_corners"]
    total_shots = h_shots + a_shots
    weekend_note = "\n⚠️ 假日賽事變數較高，建議單場注碼減半（嚴守均注）" if get_tw_now().weekday() in (5, 6) else ""

    if h_shots >= 10 and h_cor >= 5:
        return {"rule": "D4-A 主場圍攻破蛋", "msg": f"⚽ 📈 **[足球雷達] Soccer Delta-4 黃金訊號 ({minute}')**\n聯賽：{m['league']}｜{m['home']} (主) vs {m['away']} (客)\n目前比分：{hs}:{aws}｜主隊射門 {h_shots} 次、角球 {h_cor} 個（全面圍攻壓制）\n歷史回測：此結構主隊不敗率 **94.9%**｜下半場破蛋率 **87.2%**\n🎯 **模型方向：全場大 1.5 / 2.5 球 或 主隊受讓 0**\n💡 風控提示：確認賠率 ≥ 1.15 再切入，水位過低請放棄{weekend_note}"}

    if total_shots >= 16 and h_shots >= 6 and a_shots >= 5:
        return {"rule": "D4-B 高壓對轟均值回歸", "msg": f"⚽ 🔥 **[足球雷達] Soccer Delta-4 對攻訊號 ({minute}')**\n聯賽：{m['league']}｜{m['home']} (主) vs {m['away']} (客)\n目前比分：{hs}:{aws}｜雙方射門 {h_shots}:{a_shots}（角球 {h_cor}:{a_cor}）\n歷史回測：高壓對轟局下半場破蛋率 **85.5%**\n🎯 **模型方向：全場大 1.5 / 2.5 球**\n💡 風控提示：確認賠率 ≥ 1.15 再切入{weekend_note}"}

    if total_shots <= 8 and (h_cor + a_cor) <= 4:
        target_ou = "1.5 小" if total_goals == 0 else "3.5 小"
        return {"rule": "D4-C 悶戰一球空間小分", "msg": f"⚽ 🛡️ **[足球雷達] Soccer Delta-4 防守小分 ({minute}')**\n聯賽：{m['league']}｜{m['home']} (主) vs {m['away']} (客)\n目前比分：{hs}:{aws}｜雙方合計射門僅 {total_shots} 次（節奏偏悶）\n🎯 **模型方向：全場 {target_ou}（具備 1 球剩餘容錯空間）**\n💡 風控提示：確認賠率 ≥ 1.15 再切入{weekend_note}"}
    return None
def load_recorded_ids():
    if not os.path.exists(SOCCER_RECORD_FILE): return set()
    with open(SOCCER_RECORD_FILE, "r", encoding="utf-8-sig") as f:
        return {r.get("比賽ID", "") for r in csv.DictReader(f)}

def append_record(row_dict: dict):
    exists = os.path.exists(SOCCER_RECORD_FILE)
    with open(SOCCER_RECORD_FILE, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=CSV_HEADERS)
        if not exists: w.writeheader()
        w.writerow(row_dict)

def scan_betsapi_inplay(page, sent_ids: set):
    page.goto("https://tw.betsapi.com/soccer/in-play", wait_until="domcontentloaded", timeout=20000)
    page.wait_for_timeout(2000)
    candidates, current_league = [], ""
    for tr in page.locator("table tr").all():
        txt = tr.inner_text().strip()
        if not txt: continue
        if any(k in txt for k in TOP5_KEYWORDS) and len(txt) < 40:
            current_league = next((k for k in TOP5_KEYWORDS if k in txt), "")
            continue
        if not current_league: continue
        m_min, m_score = re.search(r"\b(6[0-5])\s*'", txt), re.search(r"\b([01])\s*-\s*([01])\b", txt)
        link_el = tr.locator("a[href*='/soccer/r/']").first
        if m_min and m_score and link_el.count() > 0:
            href = link_el.get_attribute("href") or ""
            m_id = re.search(r"/soccer/r/(\d+)/", href)
            if m_id and m_id.group(1) not in sent_ids:
                teams = [x.strip() for x in link_el.inner_text().split("vs") if x.strip()]
                candidates.append({"match_id": m_id.group(1), "league": current_league, "minute": int(m_min.group(1)), "home": teams[0] if teams else "主隊", "away": teams[1] if len(teams)>1 else "客隊", "home_score": int(m_score.group(1)), "away_score": int(m_score.group(2)), "url": "https://tw.betsapi.com" + href if href.startswith("/") else href})

    for cand in candidates:
        try:
            page.goto(cand["url"], wait_until="domcontentloaded", timeout=15000)
            page.wait_for_timeout(1200)
            lines = page.locator("body").inner_text().split("\n")
            cand["home_shots"], cand["away_shots"] = parse_stat(lines, "射門")
            cand["home_corners"], cand["away_corners"] = parse_stat(lines, "角球")
            decision = evaluate_betsapi_match(cand)
            if decision:
                broadcast_tg(decision["msg"])
                sent_ids.add(cand["match_id"])
                now_tw = get_tw_now()
                append_record({"比賽日期": now_tw.strftime("%Y%m%d"), "比賽ID": cand["match_id"], "聯賽": cand["league"], "觸發規則": decision["rule"], "觸發分鐘": f"{cand['minute']}'", "觸發時間(台灣)": now_tw.strftime("%H:%M:%S"), "主隊": cand["home"], "客隊": cand["away"], "觸發時比分": f"{cand['home_score']}:{cand['away_score']}", "最終比分": "-", "比賽狀態": "進行中", "賽果": "待完賽"})
        except Exception as e: print(f"解析異常: {e}")

def main():
    start_ts, sent_ids = time.time(), load_recorded_ids()
    print(f"🚀 BetsAPI 足球雲端雷達啟動，已載入 {len(sent_ids)} 筆紀錄")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_context(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36").new_page()
        while (time.time() - start_ts) < RUN_DURATION_SEC:
            try: scan_betsapi_inplay(page, sent_ids)
            except Exception as e: print(f"掃描異常: {e}")
            time.sleep(SCAN_INTERVAL)
        browser.close()

if __name__ == "__main__": main()
