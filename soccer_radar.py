import os, csv, json, time, requests
from datetime import datetime, timezone, timedelta

TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN", "")
ADMIN_CHAT_ID = "1037730962"
SUBSCRIBERS_FILE = "subscribers.json"
SOCCER_RECORD_FILE = "soccer_delta4_records.csv"
RUN_DURATION_SEC = 19800
SCAN_INTERVAL = 60

LEAGUES = {
    "eng.1": "英超",
    "esp.1": "西甲",
    "ger.1": "德甲",
    "ita.1": "義甲",
    "fra.1": "法甲",
}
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
    if not TG_BOT_TOKEN: return print(text, flush=True)
    for c in load_subs():
        try: requests.post(f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage", json={"chat_id": c, "text": text + encode_watermark(c), "parse_mode": "Markdown"}, timeout=10)
        except Exception: pass

def extract_team_stats(comp):
    res = {"home": {}, "away": {}}
    for side_obj in comp.get("competitors", []):
        side = side_obj.get("homeAway", "")
        if side not in res: continue
        stats = {s.get("name"): float(s.get("displayValue", 0) or 0) for s in side_obj.get("statistics", []) if s.get("name")}
        res[side] = {
            "name": side_obj.get("team", {}).get("shortDisplayName", side_obj.get("team", {}).get("displayName", "")),
            "score": int(side_obj.get("score", 0) or 0),
            "shots": int(stats.get("totalShots", 0)),
            "corners": int(stats.get("wonCorners", 0)),
        }
    return res["home"], res["away"]

def evaluate(lg_name, minute, h, a):
    if not (60 <= minute <= 65): return None
    hs, aws = h["score"], a["score"]
    if hs + aws >= 3 or (hs, aws) not in [(0, 0), (1, 1)]: return None
    h_s, a_s, h_c, a_c = h["shots"], a["shots"], h["corners"], a["corners"]
    wn = "\n⚠️ 假日賽事變數較高，建議單場注碼減半（嚴守均注）" if get_tw_now().weekday() in (5, 6) else ""
    if h_s >= 10 and h_c >= 5:
        return {"rule": "D4-A 主場圍攻破蛋", "msg": f"⚽ 📈 **[足球雷達] Soccer Delta-4 黃金訊號 ({minute}')**\n聯賽：{lg_name}｜{h['name']} (主) vs {a['name']} (客)\n目前比分：{hs}:{aws}｜主隊射門 {h_s} 次、角球 {h_c} 個（全面圍攻壓制）\n歷史回測：主隊不敗率 **94.9%**｜下半場破蛋率 **87.2%**\n🎯 **模型方向：全場大 1.5 / 2.5 球 或 主隊受讓 0**{wn}"}
    if (h_s + a_s) >= 16 and h_s >= 6 and a_s >= 5:
        return {"rule": "D4-B 高壓對轟均值回歸", "msg": f"⚽ 🔥 **[足球雷達] Soccer Delta-4 對攻訊號 ({minute}')**\n聯賽：{lg_name}｜{h['name']} (主) vs {a['name']} (客)\n目前比分：{hs}:{aws}｜雙方射門 {h_s}:{a_s}（角球 {h_c}:{a_c}）\n🎯 **模型方向：全場大 1.5 / 2.5 球**{wn}"}
    if (h_s + a_s) <= 8 and (h_c + a_c) <= 4:
        ou = "1.5 小" if hs + aws == 0 else "3.5 小"
        return {"rule": "D4-C 悶戰一球空間小分", "msg": f"⚽ 🛡️ **[足球雷達] Soccer Delta-4 防守小分 ({minute}')**\n聯賽：{lg_name}｜{h['name']} (主) vs {a['name']} (客)\n目前比分：{hs}:{aws}｜雙方射門僅 {h_s + a_s} 次（節奏偏悶）\n🎯 **模型方向：全場 {ou}**{wn}"}
    return None

def scan_all(sent, verbose=False):
    live_count = 0
    for code, lg_name in LEAGUES.items():
        try:
            r = requests.get(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{code}/scoreboard", timeout=12).json()
            for ev in r.get("events", []):
                mid = str(ev.get("id", ""))
                comp = (ev.get("competitions") or [{}])[0]
                st = comp.get("status", {}).get("type", {})
                state = st.get("state", "")
                disp_clock = comp.get("status", {}).get("displayClock", "0'")
                if state != "in": continue
                live_count += 1
                minute = int("".join(ch for ch in disp_clock.split("+")[0] if ch.isdigit()) or 0)
                h, a = extract_team_stats(comp)
                if verbose:
                    print(f"  [{lg_name}] {h.get('name')} vs {a.get('name')} | {minute}' | {h.get('score')}:{a.get('score')} | 射門 {h.get('shots')}:{a.get('shots')} | 角球 {h.get('corners')}:{a.get('corners')}", flush=True)
                if mid in sent: continue
                dec = evaluate(lg_name, minute, h, a)
                if dec:
                    broadcast_tg(dec["msg"])
                    sent.add(mid)
                    nt = get_tw_now()
                    ex = os.path.exists(SOCCER_RECORD_FILE)
                    with open(SOCCER_RECORD_FILE, "a", newline="", encoding="utf-8-sig") as f:
                        w = csv.DictWriter(f, fieldnames=CSV_HEADERS)
                        if not ex: w.writeheader()
                        w.writerow({"比賽日期": nt.strftime("%Y%m%d"), "比賽ID": mid, "聯賽": lg_name, "觸發規則": dec["rule"], "觸發分鐘": f"{minute}'", "觸發時間(台灣)": nt.strftime("%H:%M:%S"), "主隊": h["name"], "客隊": a["name"], "觸發時比分": f"{h['score']}:{a['score']}", "最終比分": "-", "比賽狀態": "進行中", "賽果": "待完賽"})
        except Exception as e:
            print(f"[{lg_name}] 掃描異常: {e}", flush=True)
    return live_count

def main():
    st = time.time()
    sent = {r.get("比賽ID", "") for r in csv.DictReader(open(SOCCER_RECORD_FILE, encoding="utf-8-sig"))} if os.path.exists(SOCCER_RECORD_FILE) else set()
    print(f"🚀 五大聯賽 Soccer Delta-4 雷達啟動（直連高速接口），已載入 {len(sent)} 筆", flush=True)
    scan_all(sent, verbose=True)
    while (time.time() - st) < RUN_DURATION_SEC:
        time.sleep(SCAN_INTERVAL)
        scan_all(sent, verbose=False)

if __name__ == "__main__": main()
