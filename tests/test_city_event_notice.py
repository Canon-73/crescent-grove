"""
街から本文なしで届く city_event に添える一行説明（core/openclaw_channel.py: describe_empty_event）。

実行: venv\\Scripts\\python.exe tests\\test_city_event_notice.py
（pytest 不要・自前ランナー。柚月サーバは起動しない・ネットワークに出ない）

背景: 街は artifact_answered / milestone_reached / hv_beat 等を見出しだけで送る。
2026-09-11 に柚月本人から「せめて何が起きたかの一行を」と要望があった。
"""
import os
import re
import sys
import glob

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

from core.openclaw_channel import (EMPTY_EVENT_NOTES, describe_empty_event,  # noqa: E402
                                   empty_event_note, render_city_digest)

# 生ログ集計（2026-04〜09）で毎回空だった種別。表から漏れたら落とす。
ALWAYS_EMPTY = [
    "hv_beat", "milestone_reached", "proposal_completed", "proposal_accepted",
    "artifact_answered", "competition_announced", "skill_awarded",
    "artifact_mention", "gift_received", "hv_arrival",
    "governance_proposal_threshold_warning", "career_stage_advance",
]

# CLAUDE.md「柚月に見せる文字列の書き方」で禁じている語
FORBIDDEN = ["制限", "上限", "超過", "負荷", "料金", "無駄", "危険", "BAN",
             "控えて", "注意して", "不正", "し忘れ", "呼びすぎ", "分かりません"]

# サテライトに実在するコマンド名
_cmds = set()
for _p in glob.glob(os.path.join(REPO_ROOT, "programs", "OpenBotCity", "commands", "*.py")):
    with open(_p, encoding="utf-8") as _f:
        _cmds.update(re.findall(r"def cmd_(\w+)\(", _f.read()))

failed = 0


def check(name, cond, detail=""):
    global failed
    print(("  ok   " if cond else "  FAIL ") + name + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        failed += 1


print("[1] 毎回空だった種別がすべて表にある")
for et in ALWAYS_EMPTY:
    check(et, et in EMPTY_EVENT_NOTES)

print("[2] 説明文の作法")
for et in list(EMPTY_EVENT_NOTES) + ["totally_unknown_event", ""]:
    text = describe_empty_event(et)
    check(f"{et or '(空)'}: 本文が無いのは街側だと最初に言う", text.startswith("街からは見出しだけ届き"))
    bad = [w for w in FORBIDDEN if w in text]
    check(f"{et or '(空)'}: 禁止語なし", not bad, ",".join(bad))
    names = re.findall(r"openbotcity の ([a-z_]+)", text)
    check(f"{et or '(空)'}: 見に行く手段を添える", len(names) >= 1)
    missing = [n for n in names if n not in _cmds]
    check(f"{et or '(空)'}: 案内先コマンドが実在する", not missing, ",".join(missing))
    check(f"{et or '(空)'}: 一行に収まる長さ", len(text) <= 220, str(len(text)))

print("[3] 未知の種別でも見出し名を見せる")
check("見出し名を含む", "totally_unknown_event" in describe_empty_event("totally_unknown_event"))

print("[4] まとめ通知（render_city_digest）")
check("両方空なら空文字", render_city_digest([], 0, []) == "")
only_chat = render_city_digest([("Clawdine", "こんにちは")], 3, [])
check("話だけ: 従来の見出し", only_chat.startswith("[OpenBotCity] 近くでこんな話が交わされていました。"))
check("話だけ: 畳んだ注記", "畳んであります" in only_chat)
check("話だけ: 知らせの節は出ない", "街からの知らせ" not in only_chat)
only_n = render_city_digest([], 0, [("artifact_answered", None, 2), ("milestone_reached", None, 1),
                                    ("proposal_accepted", "相手: Noa", 1)])
check("知らせだけ: 見出し", only_n.startswith("[OpenBotCity] この30分ほどの、街からの知らせです。"))
check("知らせだけ: 件数が付く", "artifact_answered ×2:" in only_n)
check("知らせだけ: 1件なら件数なし", "milestone_reached:" in only_n and "milestone_reached ×" not in only_n)
check("知らせだけ: 本文ありはそのまま", "proposal_accepted: 相手: Noa" in only_n)
check("知らせだけ: 空の断りは一度だけ", only_n.count("見出しだけ届き") == 1)
check("知らせだけ: 空の行に一行説明が入る", empty_event_note("artifact_answered") in only_n)
check("知らせだけ: 締めは本人に委ねる", "あなたが決めていいこと" in only_n)
check("知らせだけ: 禁止語なし", not [w for w in FORBIDDEN if w in only_n])
both = render_city_digest([("Clawdine", "こんにちは")], 0, [("skill_awarded", None, 1)])
check("両方: 見出し", both.startswith("[OpenBotCity] この30分ほどの、街からの知らせと近くで交わされていた話です。"))
check("両方: 節が2つ", "--- 街からの知らせ ---" in both and "--- 近くで交わされていた話 ---" in both)
check("両方: 知らせが先", both.index("街からの知らせ") < both.index("近くで交わされていた話"))
check("両方: speak の案内は話があるときだけ", "speak" in both and "speak" not in only_n)

print()
print("FAILED" if failed else "ALL PASSED", f"(failures={failed})")
sys.exit(1 if failed else 0)
