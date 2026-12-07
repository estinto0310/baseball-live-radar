import os
import csv
import requests
from datetime import datetime, timezone, timedelta

TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN", "")
ADMIN_CHAT_ID = "1037730962"

RECORD_FILES = [
    ("🏀 NBA 讓分狙擊 (Beta-2)", "nba_records.csv"),
    ("🏒 NHL 獨贏超車 (Alpha-1)", "nhl_records.csv"),
    ("🏒 NHL 大小分引擎 (Gamma-3)", "nhl_ou_records.csv"),
]

WIN_KEYWORDS = {"WIN", "W", "過", "贏", "紅", "綠單", "HIT", "1", "TRUE"}
LOSS_KEYWORDS = {"LOSS", "L", "倒", "輸", "黑", "黑單", "MISS", "0", "FALSE"}

def parse_date(row: dict):
    for key, val in row.items():
        if not val:
            continue
        k = key.lower().strip()
        if any(w in k for w in ("date", "time", "日期", "時間", "created")):
            raw = val.strip()[:10].replace("/", "-")
            for fmt in ("%Y-%m-%d", "%m-%d-%Y"):
                try:
                    return datetime.strptime(raw, fmt)
                except ValueError:
                    pass
    return None

def parse_result(row: dict):
    for key, val in row.items():
        if not val:
            continue
        k = key.lower().strip()
        if any(w in k for w in ("result", "status", "outcome", "win", "結果", "勝負", "過盤")):
            v = val.strip().upper()
            if v in WIN_KEYWORDS or v.startswith("W"):
                return "W"
            if v in LOSS_KEYWORDS or v.startswith("L"):
                return "L"
    return None

def extract_match_label(row: dict) -> str:
    team = ""
    pick = ""
    for key, val in row.items():
        if not val:
            continue
        k = key.lower().strip()
        if any(w in k for w in ("match", "game", "team", "對戰", "賽事", "隊伍")):
            team = val.strip()
        elif any(w in k for w in ("pick", "bet", "line", "推薦", "盤口", "選項")):
            pick = val.strip()
    if team and pick:
        return f"{team} ({pick})"
    return team or pick or "未命名場次"

def generate_weekly_report() -> str:
    tw_tz = timezone(timedelta(hours=8))
    now_tw = datetime.now(tw_tz)
    cutoff = (now_tw - timedelta(days=7)).replace(tzinfo=None)
    start_str = (now_tw - timedelta(days=7)).strftime("%m/%d")
    end_str = now_tw.strftime("%m/%d")

    total_w = 0
    total_l = 0
    section_lines = []
    recent_highlights = []

    for label, filepath in RECORD_FILES:
        if not os.path.exists(filepath):
            section_lines.append(f"• {label}：尚無紀錄檔")
            continue

        w_count = 0
        l_count = 0
        p_count = 0

        with open(filepath, "r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                dt = parse_date(row)
                if dt and dt < cutoff:
                    continue
                res = parse_result(row)
                match_str = extract_match_label(row)
                if res == "W":
                    w_count += 1
                    if len(recent_highlights) < 8:
                        recent_highlights.append(f"✅ {match_str}")
                elif res == "L":
                    l_count += 1
                    if len(recent_highlights) < 8:
                        recent_highlights.append(f"❌ {match_str}")
                else:
                    p_count += 1

        total_w += w_count
        total_l += l_count

        settled = w_count + l_count
        rate_str = f"{(w_count / settled * 100):.1f}%" if settled > 0 else "尚無已結算場次"
        line = f"• {label}：{w_count}勝 {l_count}敗（勝率 {rate_str}）"
        if p_count > 0:
            line += f"｜待結算 {p_count} 場"
        section_lines.append(line)

    overall_settled = total_w + total_l
    overall_rate = f"{(total_w / overall_settled * 100):.1f}%" if overall_settled > 0 else "0.0%"

    report = [
        "📊 【ALPHA-BETA 量化雷達站｜週度實戰對獎報表】",
        f"📅 統計區間：{start_str} ～ {end_str}",
        "━━━━━━━━━━━━━━━━━━",
        f"🏆 本週總結算：{total_w} 勝 {total_l} 敗（綜合過盤率 {overall_rate}）",
        "",
        "【各模型分項戰績】",
        *section_lines,
    ]

    if recent_highlights:
        report.extend([
            "",
            "【近期場次對獎明細（可直接複製貼文）】",
            *recent_highlights
        ])

    report.extend([
        "━━━━━━━━━━━━━━━━━━",
        "💡 複製上方戰績貼至粉專留言區置頂，即可作為本週公開對獎佐證！"
    ])
    return "\n".join(report)

def send_admin_report(text: str):
    print(text)
    if not TG_BOT_TOKEN:
        print("⚠️ 未偵測到 TG_BOT_TOKEN，僅於終端機輸出報表。")
        return
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    try:
        resp = requests.post(url, json={"chat_id": ADMIN_CHAT_ID, "text": text}, timeout=10)
        if resp.status_code == 200:
            print("✅ 已成功將每週戰績報表私訊至管理員 Telegram！")
        else:
            print(f"⚠️ Telegram 發送異常：{resp.text}")
    except Exception as e:
        print(f"⚠️ 發送失敗：{e}")

if __name__ == "__main__":
    msg = generate_weekly_report()
    send_admin_report(msg)
