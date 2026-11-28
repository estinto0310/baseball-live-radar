import os
import re
import csv
import time
import datetime
import requests
from bs4 import BeautifulSoup

NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "sam-baseball-radar-test")
SCAN_INTERVAL = 45       # 每 45 秒掃描一次
RUN_DURATION_SEC = 19800 # 單次排程持續運行 5.5 小時
CSV_FILE = "nhl_records.csv"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
}

CSV_HEADERS = [
    "比賽日期", "比賽ID", "觸發規則", "觸發時段", "觸發時間(台灣)",
    "讓分強隊", "受讓弱隊", "賽前初盤", "觸發時比分(強:弱)",
    "最終比分(強:弱)", "比賽狀態", "推薦方向是否贏球", "推薦方向是否過盤"
]

game_states = {}
sent_alerts = set()

def get_tw_time():
    tz_tw = datetime.timezone(datetime.timedelta(hours=8))
    return datetime.datetime.now(tz_tw)

def send_iphone_alert(title, message, priority="high", tags="rotating_light"):
    url = f"https://ntfy.sh/{NTFY_TOPIC}"
    try:
        requests.post(
            url,
            data=message.encode("utf-8"),
            headers={
                "Title": title.encode("utf-8"),
                "Priority": priority,
                "Tags": tags
            },
            timeout=10
        )
        print(f"📲 [已推播] {title}")
    except Exception as e:
        print(f"⚠️ 推播失敗: {e}")

def parse_handicap_value(bet_text):
    m = re.search(r"(\d+)分(.*)", str(bet_text))
    if not m:
        return None
    base = float(m.group(1))
    tail = m.group(2)
    if "贏50" in tail:
        return base - 0.25
    elif "輸50" in tail:
        return base + 0.25
    return base

def load_existing_records():
    """讀取既有的試算表紀錄，避免重複寫入並持續追蹤未完賽場次"""
    records = {}
    if not os.path.exists(CSV_FILE):
        return records
    with open(CSV_FILE, mode="r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            key = f"{row['比賽ID']}_{row['觸發規則']}"
            records[key] = row
            sent_alerts.add(key)
    return records

def save_all_records(records):
    """將最新紀錄寫入 UTF-8-SIG 格式 CSV（Excel 與 Google 試算表皆可直接開啟）"""
    with open(CSV_FILE, mode="w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_HEADERS)
        writer.writeheader()
        for row in records.values():
            writer.writerow(row)

def scan_nhl_and_record(today_str, records):
    url = f"https://www.playsport.cc/livescore.php?aid=91&gamedate={today_str}"
    resp = requests.get(url, headers=HEADERS, timeout=15)
    soup = BeautifulSoup(resp.text, "html.parser")
    updated = False

    for box in soup.find_all("div", class_="js-gameOnbox"):
        box_id = box.get("id", "").replace("gamebox-", "")
        if not box_id:
            continue

        inn_el = box.find(id=f"{box_id}_inning_big")
        status_text = inn_el.get_text(strip=True) if inn_el else ""

        away_team = box.get("data-namea", "").strip()
        home_team = box.get("data-nameh", "").strip()
        show_team_el = box.find(id=f"{box_id}_showTeam")
        bet_el = box.find(id=f"{box_id}_bet")
        if not (away_team and home_team and show_team_el and bet_el):
            continue

        show_team = show_team_el.get_text(strip=True)
        bet_text = bet_el.get_text(strip=True)
        h_val = parse_handicap_value(bet_text)
        if h_val is None:
            continue

        if "受讓" in bet_text:
            dog_team = show_team
            fav_team = home_team if dog_team == away_team else away_team
        else:
            fav_team = show_team
            dog_team = home_team if fav_team == away_team else away_team

        asr_el = box.find(id=f"{box_id}_asr_big")
        hsr_el = box.find(id=f"{box_id}_hsr_big")
        if not (asr_el and hsr_el):
            continue
        a_txt, h_txt = asr_el.get_text(strip=True), hsr_el.get_text(strip=True)
        if not (a_txt.isdigit() and h_txt.isdigit()):
            continue

        s_away, s_home = int(a_txt), int(h_txt)
        s_fav = s_away if fav_team == away_team else s_home
        s_dog = s_home if fav_team == away_team else s_away

        # 1. 若比賽已結束，自動對獎並更新試算表中的「待完賽」紀錄
        if "結束" in status_text:
            for rule_tag, target_side in [("R2", "FAV"), ("R4", "DOG")]:
                rec_key = f"{box_id}_{rule_tag}"
                if rec_key in records and records[rec_key]["比賽狀態"] != "已完賽":
                    diff = s_fav - s_dog
                    if target_side == "FAV":
                        win_res = "贏球" if diff > 0 else "輸球"
                        cov_res = "走水" if diff == h_val else ("過盤" if diff > h_val else "倒盤")
                    else:
                        win_res = "贏球" if diff < 0 else "輸球"
                        cov_res = "走水" if diff == h_val else ("過盤" if diff < h_val else "倒盤")

                    records[rec_key]["最終比分(強:弱)"] = f"{s_fav}:{s_dog}"
                    records[rec_key]["比賽狀態"] = "已完賽"
                    records[rec_key]["推薦方向是否贏球"] = win_res
                    records[rec_key]["推薦方向是否過盤"] = cov_res
                    updated = True
                    print(f"📊 [自動對獎寫入] {fav_team} vs {dog_team} ({rule_tag}) -> {win_res} / {cov_res}")
            continue

        # 2. 僅在正規時間 第1節~第3節 偵測新訊號
        m_period = re.search(r"第(\d+)節", status_text)
        if not m_period or int(m_period.group(1)) > 3:
            continue

        if box_id not in game_states:
            game_states[box_id] = {"first_scorer": None, "stage": 0}
        st = game_states[box_id]

        if st["first_scorer"] is None and (s_fav > 0 or s_dog > 0):
            if s_fav > s_dog:
                st["first_scorer"] = "FAV"
            elif s_dog > s_fav:
                st["first_scorer"] = "DOG"
                st["stage"] = 1

        if st["first_scorer"] == "DOG":
            # 規則 2：強隊超車
            if st["stage"] == 1 and s_fav > s_dog:
                st["stage"] = 2
                rec_key = f"{box_id}_R2"
                if rec_key not in sent_alerts:
                    sent_alerts.add(rec_key)
                    tw_time_str = get_tw_time().strftime("%H:%M:%S")
                    records[rec_key] = {
                        "比賽日期": today_str,
                        "比賽ID": box_id,
                        "觸發規則": "R2",
                        "觸發時段": status_text,
                        "觸發時間(台灣)": tw_time_str,
                        "讓分強隊": fav_team,
                        "受讓弱隊": dog_team,
                        "賽前初盤": bet_text,
                        "觸發時比分(強:弱)": f"{s_fav}:{s_dog}",
                        "最終比分(強:弱)": "-",
                        "比賽狀態": "進行中",
                        "推薦方向是否贏球": "待完賽",
                        "推薦方向是否過盤": "待完賽"
                    }
                    updated = True
                    send_iphone_alert(
                        f"🏒 [NHL紀錄] 規則2：強隊超車 ({status_text})",
                        f"強隊【{fav_team}】反超為 {s_fav}:{s_dog}（弱隊：{dog_team}）\n初盤：{bet_text}\n已自動寫入試算表追蹤賽果！",
                        priority="high",
                        tags="ice_hockey,memo"
                    )

            # 規則 4：弱隊二度超車
            elif st["stage"] == 2 and s_dog > s_fav:
                st["stage"] = 3
                rec_key = f"{box_id}_R4"
                if rec_key not in sent_alerts:
                    sent_alerts.add(rec_key)
                    tw_time_str = get_tw_time().strftime("%H:%M:%S")
                    records[rec_key] = {
                        "比賽日期": today_str,
                        "比賽ID": box_id,
                        "觸發規則": "R4",
                        "觸發時段": status_text,
                        "觸發時間(台灣)": tw_time_str,
                        "讓分強隊": fav_team,
                        "受讓弱隊": dog_team,
                        "賽前初盤": bet_text,
                        "觸發時比分(強:弱)": f"{s_dog}:{s_fav}",
                        "最終比分(強:弱)": "-",
                        "比賽狀態": "進行中",
                        "推薦方向是否贏球": "待完賽",
                        "推薦方向是否過盤": "待完賽"
                    }
                    updated = True
                    send_iphone_alert(
                        f"🚨 [NHL紀錄] 規則4：弱隊二度超車 ({status_text})",
                        f"弱隊【{dog_team}】再度超前為 {s_dog}:{s_fav}（強隊：{fav_team}）\n初盤：{bet_text}\n已自動寫入試算表追蹤賽果！",
                        priority="urgent",
                        tags="ice_hockey,memo"
                    )

    if updated:
        save_all_records(records)

if __name__ == "__main__":
    start_ts = time.time()
    tw_now = get_tw_time()
    records = load_existing_records()
    # 確保首次執行即建立表頭
    if not os.path.exists(CSV_FILE):
        save_all_records(records)

    print(f"📡 NHL 冰球自動觀察＋試算表紀錄器啟動（台灣時間：{tw_now.strftime('%Y-%m-%d %H:%M:%S')}）")

    while (time.time() - start_ts) < RUN_DURATION_SEC:
        tw_now = get_tw_time()
        today_str = tw_now.strftime("%Y%m%d")
        try:
            scan_nhl_and_record(today_str, records)
        except Exception as e:
            print(f"[{tw_now.strftime('%H:%M:%S')}] NHL 掃描異常: {e}")

        print(f"[{tw_now.strftime('%H:%M:%S')}] 掃描完成 | 累計試算表紀錄：{len(records)} 筆")
        time.sleep(SCAN_INTERVAL)

    print("🏁 本時段巡邏結束，準備將最新試算表儲存回 GitHub。")
