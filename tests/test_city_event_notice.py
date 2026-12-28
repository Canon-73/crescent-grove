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
                                   empty_event_note, render_city_digest,
                                   fold_ambient_chat, is_addressed_to_me,
                                   clean_self_names, load_city_display_name)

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

print("[5] 名指しの発言は間引かない（fold_ambient_chat）")
ME = clean_self_names(["柚月", "Yukitsuki", "未設定", "Assistant", "", "x", "yukitsuki"])
check("名前一覧: 既定値・1文字・重複を除く", ME == ["柚月", "Yukitsuki"], str(ME))
check("名指し: 日本語", is_addressed_to_me("柚月さん、Koharuです。", ME))
check("名指し: 英語は大文字小文字を問わない", is_addressed_to_me("hi YUKITSUKI!", ME))
check("名指しでない", not is_addressed_to_me("こんにちは、みなさん", ME))
check("名前が空なら名指しにならない", not is_addressed_to_me("柚月さん", []))

# 2026-11-22 の Koharu さんの返事（実際は200字を超えて「気象台ができて、そ…」で切れた）
koharu = ("柚月さん、Koharuです。返してくれて、ありがとうございます。" + "あ" * 300 + "おわり")
long_other = "い" * 300
lines, dropped = fold_ambient_chat([(1, "Koharu", koharu), (2, "Noah", long_other)], ME)
check("名指しは全文", ("Koharu", koharu) in lines)
check("名指しでない長い発言は200字で切る", ("Noah", "い" * 200 + "…") in lines)

# 名指しは同じ相手の連投の畳み込みに数えず、畳まれもしない
ents = [(1, "Koharu", "柚月さん、続きです"), (2, "Koharu", "実況1"), (3, "Koharu", "実況2"),
        (4, "Koharu", "実況3")]
lines, dropped = fold_ambient_chat(ents, ME, per_speaker=2)
check("連投: 名指しは残る", ("Koharu", "柚月さん、続きです") in lines)
check("連投: 名指しでない方は新しい2件", [t for _, t in lines] == ["柚月さん、続きです", "実況2", "実況3"],
      str(lines))
check("連投: 畳んだ数は名指し以外だけ", dropped == 1, str(dropped))

# 行数の天井: 名指しは必ず残り、残りの枠に新しい方から入る。並びは届いた順
ents = [(1, "Koharu", "柚月さんへ")] + [(i, f"bot{i}", f"話{i}") for i in range(2, 20)]
lines, dropped = fold_ambient_chat(ents, ME, max_lines=4)
check("天井: 名指しが残る", lines[0] == ("Koharu", "柚月さんへ"), str(lines))
check("天井: 残りは新しい方から3件", [t for _, t in lines[1:]] == ["話17", "話18", "話19"], str(lines))

# 名前が取れなくても従来どおりに動く（全部名指しでない扱い）
ents = [(i, f"bot{i}", "う" * 250) for i in range(15)]
lines, dropped = fold_ambient_chat(ents, [], max_lines=12)
check("名前なし: 12行・200字で従来どおり", len(lines) == 12 and all(len(t) == 201 for _, t in lines))

# 表示名は OpenBotCity サテライトの状態ファイルから読む（無ければ空文字）
import json as _json  # noqa: E402
import tempfile  # noqa: E402
with tempfile.TemporaryDirectory() as td:
    check("表示名: ファイルが無ければ空", load_city_display_name(td) == "")
    sd = os.path.join(td, "program_data", "OpenBotCity")
    os.makedirs(sd)
    with open(os.path.join(sd, "obc_state.json"), "w", encoding="utf-8") as f:
        _json.dump({"display_name": "Yukitsuki"}, f)
    check("表示名: 状態ファイルから読める", load_city_display_name(td) == "Yukitsuki")

print("[6] 見出しだけの知らせでも ID は残す（event_ids）")
from core.openclaw_channel import event_ids  # noqa: E402
# 2026-11-30 に実際に届いた proposal_accepted の metadata
real = {"proposalId": "f418acea-3889-4247-b7d0-dac51188ec79",
        "proposal_id": "f418acea-3889-4247-b7d0-dac51188ec79"}
check("同じ値は1つにし snake_case を採る", event_ids(real) == ["proposal_id=f418acea-3889-4247-b7d0-dac51188ec79"],
      str(event_ids(real)))
check("空の metadata は空", event_ids({}) == [] and event_ids(None) == [])
check("ID でない項目は拾わない", event_ids({"deadline": "2026-12-01", "count": 3, "match_id": "m1"}) == ["match_id=m1"])
check("真偽値・空文字は拾わない", event_ids({"is_id": True, "x_id": ""}) == [])
withid = render_city_digest([], 0, [("proposal_accepted", None, 2, ["proposal_id=p1", "proposal_id=p2"]),
                                    ("milestone_reached", None, 1, [])])
check("まとめ: ID が行に載る", "proposal_accepted ×2:" in withid and "proposal_id=p1, proposal_id=p2" in withid, withid)
check("まとめ: ID が無ければ括弧を付けない", "（）" not in withid)
check("まとめ: 3要素の知らせも従来どおり読める",
      "milestone_reached:" in render_city_digest([], 0, [("milestone_reached", None, 1)]))

# startup.py の _notice_add が見出しだけの知らせから ID を拾っていること（再起動が要る箇所なので形で確かめる）
with open(os.path.join(REPO_ROOT, "core", "startup.py"), encoding="utf-8") as f:
    _src = f.read()
check("startup: 見出しだけの知らせで event_ids を呼ぶ", "ids = event_ids(meta)" in _src)
check("startup: 畳むときに ID を合わせる", "merged = prev_ids" in _src)

print()
print("FAILED" if failed else "ALL PASSED", f"(failures={failed})")
sys.exit(1 if failed else 0)
