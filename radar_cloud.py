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

NHL_CSV_FILE = "nhl_records.csv"
NHL_OU_CSV_FILE = "nhl_ou_records.csv"
NBA_CSV_FILE = "nba_records.csv"

NBA_MIN_DEFICIT = 5      # NBA 盤中最小落後門檻（落後達 5 分以上再反超才觸發）

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
}

NHL_CSV_HEADERS = [
    "比賽日期", "比賽ID", "觸發規則", "觸發時段", "觸發時間(台灣)",
    "讓分強隊", "受讓弱隊", "賽前初盤", "觸發時比分(強:弱)",
    "最終比分(強:弱)", "比賽狀態", "推薦方向是否贏球", "推薦方向是否過盤"
]

NHL_OU_CSV_HEADERS = [
    "比賽日期", "比賽ID", "客隊", "主隊", "初盤大小分文字", "初盤大小分門檻",
    "第1節總分", "前2節總分", "最終總分", "比賽狀態", "大小分賽果"
]

NBA_CSV_HEADERS = [
    "比賽日期", "比賽ID", "觸發規則", "觸發時段", "觸發時間(台灣)",
    "讓分強隊", "受讓弱隊", "賽前初盤", "盤中最大落後分差", "觸發時比分(強:弱)",
    "最終比分(強:弱)", "比賽狀態", "推薦方向是否贏球", "推薦方向是否過盤"
]

nhl_states = {}
nba_states = {}
sent_nhl_alerts = set()
sent_nba_alerts = set()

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
        if os.environ.get("TG_BOT_TOKEN"): requests.post(f"https://api.telegram.org/bot{os.environ['TG_BOT_TOKEN']}/sendMessage", json={"chat_id": "1037730962", "text": f"*{title}*\n{message}", "parse_mode": "Markdown"}, timeout=10)
    except Exception as e:
        print(f"⚠️ 推播失敗: {e}")

def parse_handicap_value(bet_text):
    m = re.search(r"(\d+(?:\.\d+)?)\s*分?(.*)", str(bet_text))
    if not m:
        return None
    base = float(m.group(1))
    tail = m.group(2)
    if "贏50" in tail:
        return base - 0.25
    elif "輸50" in tail:
        return base + 0.25
    return base

def parse_ou_value(ou_text):
    txt = str(ou_text).strip()
    m = re.search(r"(\d+(?:\.\d+)?)\s*分?(.*)", txt)
    if not m:
        return None
    base = float(m.group(1))
    if base < 4.0 or base > 9.5:
        return None
    tail = m.group(2)
    if "贏50" in tail:
        return base - 0.25
    elif "輸50" in tail:
        return base + 0.25
    return base

def extract_ou_near_onbox(onbox):
    """在賽前或開打初期從相鄰對戰表擷取 '今日大小盤口'"""
    search_targets = []
    if onbox.parent:
        search_targets.append(onbox.parent)
        sib = onbox.parent.find_next_sibling()
        if sib:
            search_targets.append(sib)
    sib_direct = onbox.find_next_sibling()
    if sib_direct:
        search_targets.append(sib_direct)

    for container in search_targets:
        for td in container.find_all("td"):
            if "今日大小盤口" in td.get_text(strip=True):
                tr = td.find_parent("tr")
                if not tr:
                    continue
                cells = [c.get_text(strip=True) for c in tr.find_all(["td", "th"])]
                for cell_txt in cells:
                    if "今日大小盤口" in cell_txt or not cell_txt:
                        continue
                    val = parse_ou_value(cell_txt)
                    if val is not None:
                        return cell_txt, val
    return None, None

def load_csv_dict(filepath, key_fn, track_set=None):
    records = {}
    if not os.path.exists(filepath):
        return records
    with open(filepath, mode="r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            k = key_fn(row)
            records[k] = row
            if track_set is not None:
                track_set.add(k)
    return records

def save_csv_dict(filepath, headers, records):
    with open(filepath, mode="w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=headers)
        writer.writeheader()
        for row in records.values():
            writer.writerow(row)

# =====================================================================
# 模組一：NHL 冰球即時雷達（讓分反超 + 大小分建檔）
# =====================================================================
def scan_nhl_and_record(today_str, records, ou_records):
    url = f"https://www.playsport.cc/livescore.php?aid=91&gamedate={today_str}"
    resp = requests.get(url, headers=HEADERS, timeout=15)
    soup = BeautifulSoup(resp.text, "html.parser")
    updated = False
    ou_updated = False

    for box in soup.find_all("div", class_="js-gameOnbox"):
        box_id = box.get("id", "").replace("gamebox-", "")
        if not box_id:
            continue

        inn_el = box.find(id=f"{box_id}_inning_big")
        status_text = inn_el.get_text(strip=True) if inn_el else ""
        away_team = box.get("data-namea", "").strip()
        home_team = box.get("data-nameh", "").strip()

        # A. 大小分初盤快照與賽後對獎
        if box_id not in ou_records and "結束" not in status_text:
            ou_text, ou_line = extract_ou_near_onbox(box)
            if ou_line is not None and away_team and home_team:
                ou_records[box_id] = {
                    "比賽日期": today_str,
                    "比賽ID": box_id,
                    "客隊": away_team,
                    "主隊": home_team,
                    "初盤大小分文字": ou_text,
                    "初盤大小分門檻": ou_line,
                    "第1節總分": "-",
                    "前2節總分": "-",
                    "最終總分": "-",
                    "比賽狀態": "待完賽",
                    "大小分賽果": "待完賽"
                }
                ou_updated = True
                print(f"📝 [NHL大小分建檔] {away_team} vs {home_team} | 初盤：{ou_text} ({ou_line})")

        if "結束" in status_text and box_id in ou_records and ou_records[box_id]["比賽狀態"] != "已完賽":
            asr_end = box.find(id=f"{box_id}_asr") or box.find(id=f"{box_id}_asr_big")
            hsr_end = box.find(id=f"{box_id}_hsr") or box.find(id=f"{box_id}_hsr_big")
            if asr_end and hsr_end:
                a_s, h_s = asr_end.get_text(strip=True), hsr_end.get_text(strip=True)
                if a_s.isdigit() and h_s.isdigit():
                    final_tot = int(a_s) + int(h_s)
                    line_val = float(ou_records[box_id]["初盤大小分門檻"])
                    ou_res = "走水" if final_tot == line_val else ("大分過盤" if final_tot > line_val else "小分過盤")

                    p1_tot, p2_tot = "-", "-"
                    as1, hs1 = box.find(id=f"{box_id}_as1"), box.find(id=f"{box_id}_hs1")
                    as2, hs2 = box.find(id=f"{box_id}_as2"), box.find(id=f"{box_id}_hs2")
                    if as1 and hs1 and as1.get_text(strip=True).isdigit() and hs1.get_text(strip=True).isdigit():
                        p1_val = int(as1.get_text(strip=True)) + int(hs1.get_text(strip=True))
                        p1_tot = p1_val
                        if as2 and hs2 and as2.get_text(strip=True).isdigit() and hs2.get_text(strip=True).isdigit():
                            p2_tot = p1_val + int(as2.get_text(strip=True)) + int(hs2.get_text(strip=True))

                    ou_records[box_id]["第1節總分"] = p1_tot
                    ou_records[box_id]["前2節總分"] = p2_tot
                    ou_records[box_id]["最終總分"] = final_tot
                    ou_records[box_id]["比賽狀態"] = "已完賽"
                    ou_records[box_id]["大小分賽果"] = ou_res
                    ou_updated = True
                    print(f"📊 [NHL大小分對獎] {away_team} vs {home_team} | 總分 {final_tot} vs {line_val} -> {ou_res}")

        # B. 讓分盤 Alpha-1 / Beta-2 訊號偵測與對獎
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
                    print(f"📊 [NHL讓分對獎] {fav_team} vs {dog_team} ({rule_tag}) -> {win_res} / {cov_res}")
            continue

        m_period = re.search(r"第(\d+)節", status_text)
        if not m_period or int(m_period.group(1)) > 3:
            continue

        if box_id not in nhl_states:
            nhl_states[box_id] = {"first_scorer": None, "r2_triggered": False, "r4_triggered": False}
        st = nhl_states[box_id]

        if st["first_scorer"] is None and (s_fav > 0 or s_dog > 0):
            if s_fav > s_dog:
                st["first_scorer"] = "FAV"
            elif s_dog > s_fav:
                st["first_scorer"] = "DOG"

        if st["first_scorer"] == "DOG" and not st["r2_triggered"] and s_fav > s_dog:
            st["r2_triggered"] = True
            rec_key = f"{box_id}_R2"
            if rec_key not in sent_nhl_alerts:
                sent_nhl_alerts.add(rec_key)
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
                    f"🏒 [NHL 雷達] Alpha-1 動能訊號 ({status_text})",
                    f"關注標的：【{fav_team}】\n目前比分：{fav_team} {s_fav} : {s_dog} {dog_team}\n賽前參考：{show_team} {bet_text}\n💡 模型觸發高勝率區間，請留意場中水位",
                    priority="high",
                    tags="ice_hockey,chart_with_upwards_trend"
                )

        if st["first_scorer"] == "FAV" and not st["r4_triggered"] and s_dog > s_fav:
            st["r4_triggered"] = True
            rec_key = f"{box_id}_R4"
            if rec_key not in sent_nhl_alerts:
                sent_nhl_alerts.add(rec_key)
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
                    "觸發時比分(強:弱)": f"{s_fav}:{s_dog}",
                    "最終比分(強:弱)": "-",
                    "比賽狀態": "進行中",
                    "推薦方向是否贏球": "待完賽",
                    "推薦方向是否過盤": "待完賽"
                }
                updated = True
                send_iphone_alert(
                    f"🚨 [NHL 雷達] Beta-2 特級訊號 ({status_text})",
                    f"關注標的：【{dog_team}】\n目前比分：{dog_team} {s_dog} : {s_fav} {fav_team}\n賽前參考：{show_team} {bet_text}\n💡 觸發高賠率動能區間，請留意場中水位",
                    priority="urgent",
                    tags="ice_hockey,fire"
                )

    if updated:
        save_csv_dict(NHL_CSV_FILE, NHL_CSV_HEADERS, records)
    if ou_updated:
        save_csv_dict(NHL_OU_CSV_FILE, NHL_OU_CSV_HEADERS, ou_records)

# =====================================================================
# 模組二：NBA 籃球即時雷達（盤中落後 >= 5 分後反超 Alpha-1 / Beta-2）
# =====================================================================
def scan_nba_and_record(today_str, nba_records):
    url = f"https://www.playsport.cc/livescore.php?aid=3&gamedate={today_str}"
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

        # 1. 比賽結束後自動對獎更新試算表
        if "結束" in status_text:
            for rule_tag, target_side in [("NBA_R2", "FAV"), ("NBA_R4", "DOG")]:
                rec_key = f"{box_id}_{rule_tag}"
                if rec_key in nba_records and nba_records[rec_key]["比賽狀態"] != "已完賽":
                    diff = s_fav - s_dog
                    if target_side == "FAV":
                        win_res = "贏球" if diff > 0 else "輸球"
                        cov_res = "走水" if diff == h_val else ("過盤" if diff > h_val else "倒盤")
                    else:
                        win_res = "贏球" if diff < 0 else "輸球"
                        cov_res = "走水" if diff == h_val else ("過盤" if diff < h_val else "倒盤")

                    nba_records[rec_key]["最終比分(強:弱)"] = f"{s_fav}:{s_dog}"
                    nba_records[rec_key]["比賽狀態"] = "已完賽"
                    nba_records[rec_key]["推薦方向是否贏球"] = win_res
                    nba_records[rec_key]["推薦方向是否過盤"] = cov_res
                    updated = True
                    print(f"📊 [NBA對獎寫入] {fav_team} vs {dog_team} ({rule_tag}) -> {win_res} / {cov_res}")
            continue

        # 2. 僅在 第1節~第3節 偵測盤中逆轉（避免第4節末段封盤與犯規戰術）
        m_period = re.search(r"第(\d+)節", status_text)
        if not m_period or int(m_period.group(1)) > 3:
            continue

        if box_id not in nba_states:
            nba_states[box_id] = {
                "max_fav_deficit": 0, # 強隊盤中最大落後分差 (s_dog - s_fav)
                "max_dog_deficit": 0, # 弱隊盤中最大落後分差 (s_fav - s_dog)
                "r2_triggered": False,
                "r4_triggered": False
            }
        st = nba_states[box_id]

        # 動態刷新盤中各自經歷過的最大落後分差
        if s_dog > s_fav:
            st["max_fav_deficit"] = max(st["max_fav_deficit"], s_dog - s_fav)
        elif s_fav > s_dog:
            st["max_dog_deficit"] = max(st["max_dog_deficit"], s_fav - s_dog)

        # NBA 規則 2（強隊盤中曾落後 >= 5 分 -> 當下正式反超）-> 包裝為 NBA Alpha-1
        if st["max_fav_deficit"] >= NBA_MIN_DEFICIT and not st["r2_triggered"] and s_fav > s_dog:
            st["r2_triggered"] = True
            rec_key = f"{box_id}_NBA_R2"
            if rec_key not in sent_nba_alerts:
                sent_nba_alerts.add(rec_key)
                tw_time_str = get_tw_time().strftime("%H:%M:%S")
                nba_records[rec_key] = {
                    "比賽日期": today_str,
                    "比賽ID": box_id,
                    "觸發規則": "NBA_R2",
                    "觸發時段": status_text,
                    "觸發時間(台灣)": tw_time_str,
                    "讓分強隊": fav_team,
                    "受讓弱隊": dog_team,
                    "賽前初盤": bet_text,
                    "盤中最大落後分差": st["max_fav_deficit"],
                    "觸發時比分(強:弱)": f"{s_fav}:{s_dog}",
                    "最終比分(強:弱)": "-",
                    "比賽狀態": "進行中",
                    "推薦方向是否贏球": "待完賽",
                    "推薦方向是否過盤": "待完賽"
                }
                updated = True
                send_iphone_alert(
                    f"🏀 [NBA 雷達] Alpha-1 動能訊號 ({status_text})",
                    f"關注標的：【{fav_team}】\n目前比分：{fav_team} {s_fav} : {s_dog} {dog_team}\n賽前參考：{show_team} {bet_text}\n💡 模型觸發高勝率獨贏區間，請留意場中水位",
                    priority="high",
                    tags="basketball,chart_with_upwards_trend"
                )

        # NBA 規則 4（弱隊盤中曾落後 >= 5 分 -> 當下正式反超）-> 包裝為 NBA Beta-2
        if st["max_dog_deficit"] >= NBA_MIN_DEFICIT and not st["r4_triggered"] and s_dog > s_fav:
            st["r4_triggered"] = True
            rec_key = f"{box_id}_NBA_R4"
            if rec_key not in sent_nba_alerts:
                sent_nba_alerts.add(rec_key)
                tw_time_str = get_tw_time().strftime("%H:%M:%S")
                nba_records[rec_key] = {
                    "比賽日期": today_str,
                    "比賽ID": box_id,
                    "觸發規則": "NBA_R4",
                    "觸發時段": status_text,
                    "觸發時間(台灣)": tw_time_str,
                    "讓分強隊": fav_team,
                    "受讓弱隊": dog_team,
                    "賽前初盤": bet_text,
                    "盤中最大落後分差": st["max_dog_deficit"],
                    "觸發時比分(強:弱)": f"{s_fav}:{s_dog}",
                    "最終比分(強:弱)": "-",
                    "比賽狀態": "進行中",
                    "推薦方向是否贏球": "待完賽",
                    "推薦方向是否過盤": "待完賽"
                }
                updated = True
                send_iphone_alert(
                    f"🔥 [NBA 雷達] Beta-2 特級訊號 ({status_text})",
                    f"關注標的：【{dog_team}】\n目前比分：{dog_team} {s_dog} : {s_fav} {fav_team}\n賽前參考：{show_team} {bet_text}\n💡 模型觸發高過盤率區間，請留意場中受讓水位",
                    priority="urgent",
                    tags="basketball,fire"
                )

    if updated:
        save_csv_dict(NBA_CSV_FILE, NBA_CSV_HEADERS, nba_records)

if __name__ == "__main__":
    start_ts = time.time()
    tw_now = get_tw_time()

    nhl_records = load_csv_dict(NHL_CSV_FILE, lambda r: f"{r['比賽ID']}_{r['觸發規則']}", sent_nhl_alerts)
    nhl_ou_records = load_csv_dict(NHL_OU_CSV_FILE, lambda r: r["比賽ID"])
    nba_records = load_csv_dict(NBA_CSV_FILE, lambda r: f"{r['比賽ID']}_{r['觸發規則']}", sent_nba_alerts)

    if not os.path.exists(NHL_CSV_FILE):
        save_csv_dict(NHL_CSV_FILE, NHL_CSV_HEADERS, nhl_records)
    if not os.path.exists(NHL_OU_CSV_FILE):
        save_csv_dict(NHL_OU_CSV_FILE, NHL_OU_CSV_HEADERS, nhl_ou_records)
    if not os.path.exists(NBA_CSV_FILE):
        save_csv_dict(NBA_CSV_FILE, NBA_CSV_HEADERS, nba_records)

    print(f"📡 NHL 冰球 ＋ NBA 籃球雙棲全自動雷達啟動（台灣時間：{tw_now.strftime('%Y-%m-%d %H:%M:%S')}）")

    while (time.time() - start_ts) < RUN_DURATION_SEC:
        tw_now = get_tw_time()
        today_str = tw_now.strftime("%Y%m%d")
        try:
            scan_nhl_and_record(today_str, nhl_records, nhl_ou_records)
        except Exception as e:
            print(f"[{tw_now.strftime('%H:%M:%S')}] NHL 掃描異常: {e}")

        try:
            scan_nba_and_record(today_str, nba_records)
        except Exception as e:
            print(f"[{tw_now.strftime('%H:%M:%S')}] NBA 掃描異常: {e}")

        print(f"[{tw_now.strftime('%H:%M:%S')}] 巡邏完成 | NHL讓分:{len(nhl_records)} | NHL大小:{len(nhl_ou_records)} | NBA訊號:{len(nba_records)}")
        time.sleep(SCAN_INTERVAL)

    print("🏁 本時段巡邏結束，準備將三張試算表儲存回 GitHub。")
