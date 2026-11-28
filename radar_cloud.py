import os
import re
import time
import datetime
import requests
from bs4 import BeautifulSoup

NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "sam-baseball-radar-test")
SCAN_INTERVAL = 45       # 每 45 秒掃描一次
RUN_DURATION_SEC = 19800 # 單次排程持續運行 5.5 小時

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
}

BASEBALL_LEAGUES = [
    {"code": "MLB",  "name": "美職MLB", "aid": 1},
    {"code": "NPB",  "name": "日職NPB", "aid": 2},
    {"code": "KBO",  "name": "韓職KBO", "aid": 9},
    {"code": "CPBL", "name": "中職CPBL", "aid": 6},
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

def scan_nhl(today_str):
    """掃描 NHL 美國冰球 (aid=91)，在 第1節~第3節 關盤前偵測規則2與規則4"""
    url = f"https://www.playsport.cc/livescore.php?aid=91&gamedate={today_str}"
    resp = requests.get(url, headers=HEADERS, timeout=15)
    soup = BeautifulSoup(resp.text, "html.parser")

    for box in soup.find_all("div", class_="js-gameOnbox"):
        box_id = box.get("id", "").replace("gamebox-", "")
        if not box_id:
            continue

        inn_el = box.find(id=f"{box_id}_inning_big")
        status_text = inn_el.get_text(strip=True) if inn_el else ""
        # 僅在正規時間 第1節、第2節、第3節 進行中監控（進入 OT 或結束則跳過）
        m_period = re.search(r"第(\d+)節", status_text)
        if not m_period:
            continue
        curr_period = int(m_period.group(1))
        if curr_period > 3:
            continue

        away_team = box.get("data-namea", "").strip()
        home_team = box.get("data-nameh", "").strip()
        show_team_el = box.find(id=f"{box_id}_showTeam")
        bet_el = box.find(id=f"{box_id}_bet")
        if not (away_team and home_team and show_team_el and bet_el):
            continue

        show_team = show_team_el.get_text(strip=True)
        bet_text = bet_el.get_text(strip=True)
        if "分" not in bet_text:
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

        state_key = f"NHL_{box_id}"
        if state_key not in game_states:
            game_states[state_key] = {"first_scorer": None, "stage": 0}
        st = game_states[state_key]

        if st["first_scorer"] is None and (s_fav > 0 or s_dog > 0):
            if s_fav > s_dog:
                st["first_scorer"] = "FAV"
            elif s_dog > s_fav:
                st["first_scorer"] = "DOG"
                st["stage"] = 1

        if st["first_scorer"] == "DOG":
            # NHL 規則 2：強隊超車（回測過盤率 79.71%、贏球率 81.16%）
            if st["stage"] == 1 and s_fav > s_dog:
                st["stage"] = 2
                alert_key = f"{state_key}_R2"
                if alert_key not in sent_alerts:
                    sent_alerts.add(alert_key)
                    send_iphone_alert(
                        f"🏒 [NHL冰球] 規則2王牌：強隊超車 ({status_text})",
                        f"強隊【{fav_team}】反超為 {s_fav}:{s_dog}（弱隊：{dog_team}）\n初盤：{bet_text}\nNHL強隊超車過盤率達 79.7%（含空網球紅利），趁關盤前查看走地！",
                        priority="high",
                        tags="ice_hockey,fire"
                    )
            # NHL 規則 4：弱隊二度超車
            elif st["stage"] == 2 and s_dog > s_fav:
                st["stage"] = 3
                alert_key = f"{state_key}_R4"
                if alert_key not in sent_alerts:
                    sent_alerts.add(alert_key)
                    send_iphone_alert(
                        f"🚨 [NHL冰球] 規則4王牌：弱隊二度超車 ({status_text})",
                        f"弱隊【{dog_team}】再度超前為 {s_dog}:{s_fav}（強隊：{fav_team}）\n初盤：{bet_text}\n建議優先看「含延長賽(OT)獨贏」或受讓盤！",
                        priority="urgent",
                        tags="ice_hockey,rotating_light"
                    )

def scan_baseball_league(league, today_str):
    code, name, aid = league["code"], league["name"], league["aid"]
    url = f"https://www.playsport.cc/livescore.php?aid={aid}&gamedate={today_str}"
    resp = requests.get(url, headers=HEADERS, timeout=15)
    soup = BeautifulSoup(resp.text, "html.parser")

    for box in soup.find_all("div", class_="outer-gamebox"):
        box_id = box.get("id", "").replace("outer-gamebox-", "")
        if not box_id:
            continue

        aname_el = box.find(id=f"{box_id}_aname")
        hname_el = box.find(id=f"{box_id}_hname")
        show_team_el = box.find(id=f"{box_id}_showTeam")
        bet_el = box.find(id=f"{box_id}_bet")
        if not (aname_el and hname_el and show_team_el and bet_el):
            continue

        away_team = aname_el.get_text(strip=True)
        home_team = hname_el.get_text(strip=True)
        show_team = show_team_el.get_text(strip=True)
        bet_text = bet_el.get_text(strip=True)
        if "分" not in bet_text:
            continue

        if "受讓" in bet_text:
            dog_team = show_team
            fav_team = home_team if dog_team == away_team else away_team
        else:
            fav_team = show_team
            dog_team = home_team if fav_team == away_team else away_team

        sit_el = box.find("div", class_="big_score__situation")
        sit_text = sit_el.get_text(strip=True) if sit_el else ""
        m_inn = re.search(r"(\d+)[上下]", sit_text)
        curr_inn = int(m_inn.group(1)) if m_inn else None

        as_el = box.find(id=f"{box_id}_as_b")
        hs_el = box.find(id=f"{box_id}_hs_b")
        if not (as_el and hs_el):
            continue
        a_txt, h_txt = as_el.get_text(strip=True), hs_el.get_text(strip=True)
        if not (a_txt.isdigit() and h_txt.isdigit()):
            continue

        s_away, s_home = int(a_txt), int(h_txt)
        s_fav = s_away if fav_team == away_team else s_home
        s_dog = s_home if fav_team == away_team else s_away

        state_key = f"{code}_{box_id}"
        if state_key not in game_states:
            game_states[state_key] = {"first_scorer": None, "stage": 0}
        st = game_states[state_key]

        if st["first_scorer"] is None and (s_fav > 0 or s_dog > 0):
            if s_fav > s_dog:
                st["first_scorer"] = "FAV"
            elif s_dog > s_fav:
                st["first_scorer"] = "DOG"
                st["stage"] = 1

        if st["first_scorer"] == "DOG":
            if st["stage"] == 1 and s_fav > s_dog:
                st["stage"] = 2
                alert_key = f"{state_key}_R2"
                if curr_inn and curr_inn <= 7 and alert_key not in sent_alerts:
                    sent_alerts.add(alert_key)
                    if code in ["MLB", "NPB"]:
                        win_ref = "79.1%" if code == "NPB" else "75.8%"
                        send_iphone_alert(
                            f"🔥 [{name}] 規則2：強隊超車 ({sit_text})",
                            f"強隊【{fav_team}】反超為 {s_fav}:{s_dog}（弱隊：{dog_team}）\n初盤：{bet_text}\n1~7局直接贏球率：{win_ref}，尚未關盤！",
                            tags="baseball,fire"
                        )
                    elif code == "CPBL":
                        send_iphone_alert(
                            f"⚠️ [{name}] 中職強隊超車卡盤訊號 ({sit_text})",
                            f"強隊【{fav_team}】反超為 {s_fav}:{s_dog}（弱隊：{dog_team}）\n中職強隊超車後近7成僅贏1分卡盤，可反向關注【{dog_team}】受讓盤！",
                            tags="baseball,warning"
                        )
            elif st["stage"] == 2 and s_dog > s_fav:
                st["stage"] = 3
                alert_key = f"{state_key}_R4"
                if curr_inn and curr_inn <= 7 and alert_key not in sent_alerts:
                    sent_alerts.add(alert_key)
                    if code in ["MLB", "NPB", "KBO"]:
                        send_iphone_alert(
                            f"🚨 [{name}] 規則4王牌訊號：弱隊二度超車 ({sit_text})",
                            f"弱隊【{dog_team}】再度超前為 {s_dog}:{s_fav}（強隊：{fav_team}）\n初盤：{bet_text}\n1~7局過盤率高達 76%~79%，趁7局下關盤前快看走地！",
                            priority="urgent",
                            tags="baseball,rotating_light"
                        )

if __name__ == "__main__":
    start_ts = time.time()
    tw_now = get_tw_time()
    print(f"📡 雲端【NHL冰球＋四大職棒】走地雷達啟動（台灣時間：{tw_now.strftime('%Y-%m-%d %H:%M:%S')}）")

    while (time.time() - start_ts) < RUN_DURATION_SEC:
        tw_now = get_tw_time()
        today_str = tw_now.strftime("%Y%m%d")
        # 1. 掃描 NHL 冰球
        try:
            scan_nhl(today_str)
        except Exception as e:
            print(f"[{tw_now.strftime('%H:%M:%S')}] NHL 掃描異常: {e}")

        # 2. 掃描四大職棒（3~11月賽季自動生效）
        for lg in BASEBALL_LEAGUES:
            try:
                scan_baseball_league(lg, today_str)
            except Exception as e:
                print(f"[{tw_now.strftime('%H:%M:%S')}] {lg['code']} 掃描異常: {e}")

        print(f"[{tw_now.strftime('%H:%M:%S')}] 掃描完成，追蹤中場次：{len(game_states)} 場")
        time.sleep(SCAN_INTERVAL)

    print("🏁 本時段雲端巡邏結束，等待下一班排程接力。")
