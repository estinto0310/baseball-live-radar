import os
import csv
import requests
from datetime import datetime, timezone, timedelta

TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN", "")
ADMIN_CHAT_ID = "1037730962"

RECORD_FILES = [
    ("🏀 NBA Beta-2 模型", "nba_records.csv"),
    ("🏒 NHL Alpha-1 模型", "nhl_records.csv"),
    ("🏒 NHL Gamma-3 大小分", "nhl_ou_records.csv"),`n    ("⚽ 五大聯賽 Soccer Delta-4", "soccer_delta4_records.csv"),
]

def parse_date(row: dict):
    raw = (row.get("比賽日期") or "").strip().replace("/", "").replace("-", "")
    if len(raw) >= 8 and raw[:8].isdigit():
        try:
            return datetime.strptime(raw[:8], "%Y%m%d")
        except ValueError:
            pass
    return None

def parse_result(row: dict):
    status = (row.get("比賽狀態") or "").strip()
    if status and status != "已完賽":
        return None

    val = (
        row.get("推薦方向是否過盤")
        or row.get("大小分賽果")
        or row.get("推薦方向是否贏球")
        or ""
    ).strip()

    if any(k in val for k in ("過盤", "贏球", "過", "WIN", "W")):
        return "W"
    if any(k in val for k in ("倒盤", "輸球", "倒", "LOSS", "L")):
        return "L"
    return None

def extract_match_label(row: dict) -> str:
    strong = (row.get("讓分強隊") or "").strip()
    weak = (row.get("受讓弱隊") or "").strip()
    away = (row.get("客隊") or "").strip()
    home = (row.get("主隊") or "").strip()
    rule = (row.get("觸發規則") or "").strip()
    final_score = (row.get("最終比分(強:弱)") or row.get("最終總分") or "").strip()

    if strong and weak:
        base = f"{strong} vs {weak}"
    elif away and home:
        base = f"{away} @ {home}"
    else:
        base = f"場次 {row.get('比賽ID', '')}"

    extras = [x for x in (rule, f"終場 {final_score}" if final_score and final_score != "-" else "") if x]
    return f"{base} ({'｜'.join(extras)})" if extras else base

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
                date_tag = (row.get("比賽日期") or "").strip()[4:8]
                date_prefix = f"[{date_tag[:2]}/{date_tag[2:]}] " if len(date_tag) == 4 else ""

                if res == "W":
                    w_count += 1
                    recent_highlights.append(f"✅ {date_prefix}{match_str}")
                elif res == "L":
                    l_count += 1
                    recent_highlights.append(f"❌ {date_prefix}{match_str}")
                else:
                    p_count += 1

        total_w += w_count
        total_l += l_count

        settled = w_count + l_count
        rate_str = f"{(w_count / settled * 100):.1f}%" if settled > 0 else "尚無已結算場次"
        line = f"• {label}：{w_count}勝 {l_count}敗（過盤率 {rate_str}）"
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
            "【本週已結算場次對獎明細】",
            *recent_highlights[-10:]
        ])

    report.extend([
        "━━━━━━━━━━━━━━━━━━",
        "💡 複製上方戰績貼至粉專留言區置頂，即可作為本週公開對獎佐證！"
    ])
    return "\n".join(report)

def send_admin_report(text: str):
    print(text)
    if not TG_BOT_TOKEN:
        return
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": ADMIN_CHAT_ID, "text": text}, timeout=10)
        print("✅ 已成功將每週戰績報表私訊至管理員 Telegram！")
    except Exception as e:
        print(f"⚠️ 發送失敗：{e}")

if __name__ == "__main__":
    msg = generate_weekly_report()
    send_admin_report(msg)

