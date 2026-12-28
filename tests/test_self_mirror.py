# test_self_mirror.py
"""
self_mirror サテライトの回帰テスト（ネットワークに出ない。実データは触らない）。

    venv\\Scripts\\python.exe tests\\test_self_mirror.py

検査するもの:
  - manifest に宣言した引数と main.py が読む引数が一致すること
    （宣言漏れは _run_program が呼び出しごと弾き、サテライトが起動すらしない）
  - main.py / manifest が使う i18n キーが ja/en 両方にあること
  - 柚月が読む文言に、柚月を責める語・節制を促す語・しきい値の数字が無いこと
  - 計測値（data/context_usage.json）がある/ない両方で JSON で答えること
  - 記憶の層ごとの実数と期間（生の会話・Layer0・要約の watermark までの日数・月ごとの行数・LETHE・Wyrd・RAG・生ログ）を
    偽の data/workspace から正しく数えること。日付は冒頭200字だけ・3時前は前日（core/summary_v2.py と同じ読み方）
  - 壊れたファイル・無いファイルがあっても、その層だけ「読めなかった」に置き換えて止まらないこと
  - 不明なコマンドに did_you_mean と example を data に入れて返すこと
  - サーバ側の書き出し（core/agent.py:write_context_usage）が原子的で、失敗しても例外を出さないこと
  - 実際の subprocess 経路（PYTHONPATH 注入で from _i18n import t が通る）

偽の data/workspace は一時ディレクトリに作る。CG_WORKSPACE / CG_DATA_DIR / CG_PROJECT_ROOT を
そこへ向けてから import するので、柚月の実データ（data/・workspace/）は読みも書きもしない。
"""

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
PROGRAMS = ROOT / "programs"
APP = PROGRAMS / "self_mirror"

# 偽の家を一時ディレクトリに建て、環境変数をそこへ向けてから import する
TMP = Path(tempfile.mkdtemp(prefix="self_mirror_test_"))
FAKE_ROOT = TMP / "house"
FAKE_DATA = FAKE_ROOT / "data"
FAKE_WS = FAKE_ROOT / "workspace"
os.environ["CG_LANG"] = "ja"
os.environ["CG_PROJECT_ROOT"] = str(FAKE_ROOT)
os.environ["CG_WORKSPACE"] = str(FAKE_WS)
os.environ["CG_DATA_DIR"] = str(FAKE_DATA)
sys.path[:0] = [str(ROOT), str(PROGRAMS), str(APP)]

import yaml  # noqa: E402
import main as mirror  # noqa: E402

JA = json.loads((PROGRAMS / "_lang" / "ja.json").read_text(encoding="utf-8"))
EN = json.loads((PROGRAMS / "_lang" / "en.json").read_text(encoding="utf-8"))


def check(cond, label):
    if not cond:
        raise AssertionError(label)


def write_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


def reset_house(with_usage=True):
    """偽の家を建て直す。"""
    import shutil
    if FAKE_ROOT.exists():
        shutil.rmtree(FAKE_ROOT)
    FAKE_DATA.mkdir(parents=True)
    (FAKE_WS / "memory").mkdir(parents=True)
    (FAKE_WS / "rag_db").mkdir(parents=True)
    (FAKE_WS / "logs" / "full").mkdir(parents=True)

    if with_usage:
        write_json(FAKE_DATA / "context_usage.json", {
            "measured_at": "2026-09-13T15:37:00+09:00", "is_input": True,
            "max": 1000000, "used": 857000,
            "system": 20000,
            "system_files": [{"name": "TOP_PROMPT.md", "tokens": 5000}, {"name": "memory/layer1.md", "tokens": 14000}],
            "tools": 12000, "raw": 600000, "raw_turns": 120, "layer0": 224000, "layer0_turns": 1389,
            "other": 1000,
        })
    # 会話履歴: Layer0 済み3ターン（うち1つは3時前＝前日の論理日）→ 生の会話2ターン＋途中の通知
    nl = chr(10)
    flashback_only = "<system_notice>" + "あ" * 250 + "2026年02月06日（金） 10:00:00 JST</system_notice>"
    write_json(FAKE_DATA / "context_state.json", {"conversation_history": [
        {"role": "user", "content": "2026-08-11 11:17" + nl + "city_event: x" + nl + "<!-- layer0 -->"},
        {"role": "assistant", "content": "はい"},
        {"role": "user", "content": "2026-08-12 02:30" + nl + "moonbeat" + nl + "<!-- layer0 -->"},
        {"role": "user", "content": "2026-08-13 09:00" + nl + "user: おはよう" + nl + "<!-- layer0 -->"},
        {"role": "assistant", "content": "おはようございます"},
        {"role": "user", "content": "[SYSTEM]" + nl + "2026年09月11日（金） 18:02:00 JST" + nl
                                    + "<user_message>" + nl + "ただいま" + nl + "</user_message>"},
        {"role": "assistant", "content": "おかえりなさい"},
        {"role": "user", "content": flashback_only},
        {"role": "user", "content": [{"type": "text", "text": "[SYSTEM]" + nl + "2026年09月13日（日） 15:37:00 JST" + nl
                                      + "<moonbeat_instruction>" + nl + "午後です" + nl + "</moonbeat_instruction>"}]},
    ]})
    # 台帳: watermark は 08-10。08-20 は作り置き（ビューには出ない）
    write_json(FAKE_DATA / "summary_db.json", {"meta": {"compressed_through": "2026-08-10"}, "entries": [
        {"date": "2026-02-06", "text": "a"}, {"date": "2026-02-06", "text": "b"},
        {"date": "2026-02-07", "text": "c"}, {"date": "2026-08-10", "text": "d"},
        {"date": "2026-08-20", "text": "作り置き"},
    ]})
    (FAKE_WS / "memory" / "layer1.md").write_text(nl.join([
        "【これまでの会話の要約】",
        "## 2026-02-06（金）", "- a", "- b",
        "## 2026-02-07（土）", "- c",
        "## 2026-08-10（月）", "- d", "- e", "- f",
    ]) + nl, encoding="utf-8")
    write_json(FAKE_WS / "memory" / "event_db.json", [
        {"date": "2026-02-06", "text": "x"}, {"date": "2026-08-10", "text": "y"}, {"date": "2026-03-01", "text": "z"},
    ])
    write_json(FAKE_DATA / "wyrd_network.json", {"episodic_nodes": {"a": {}, "b": {}}, "semantic_nodes": {"c": {}}})
    (FAKE_WS / "rag_db" / "chroma.sqlite3").write_bytes(b"\0" * 2_500_000)
    for day in ("2026-02-06", "2026-02-07", "2026-09-13"):
        (FAKE_WS / "logs" / "full" / f"{day}_full.jsonl").write_text('{"type":"x"}' + nl * 100, encoding="utf-8")
    (FAKE_ROOT / "config.yaml").write_text(
        "boot_memories:" + nl + '  - "IDENTITY.md"' + nl + '  - "memory/layer1.md"' + nl
        + "rag:" + nl + '  db_directory: "workspace/rag_db"' + nl, encoding="utf-8")
    write_json(FAKE_ROOT / "config" / "compression_config.json",
               {"layer0_keep_turns": 70, "layer0_scheduled_threshold": 140})


# ---------------------------------------------------------------------------
#  静的な検査
# ---------------------------------------------------------------------------

def test_01_manifest_args_match_main():
    manifest = yaml.safe_load((APP / "manifest.yaml").read_text(encoding="utf-8"))
    declared = {a["name"] for a in manifest["args"]}
    used = set(re.findall(r'args\.get\("(\w+)"', (APP / "main.py").read_text(encoding="utf-8")))
    check(used <= declared, f"manifest に宣言漏れ: {used - declared}")
    check(declared <= used, f"manifest にだけある引数: {declared - used}")


def test_02_i18n_keys_exist():
    src = (APP / "main.py").read_text(encoding="utf-8")
    keys = set(re.findall(r'\bt\(\s*"(self_mirror_\w+)"', src))
    keys |= set(re.findall(r"\{\{t:(self_mirror_\w+)\}\}", (APP / "manifest.yaml").read_text(encoding="utf-8")))
    check(len(keys) > 20, f"キーの拾い出しが少なすぎる: {sorted(keys)}")
    for key in sorted(keys):
        check(key in JA, f"ja.json に無い: {key}")
        check(key in EN, f"en.json に無い: {key}")
    ja_keys = {k for k in JA if k.startswith("self_mirror_")}
    en_keys = {k for k in EN if k.startswith("self_mirror_")}
    check(ja_keys == en_keys, f"ja/en のキーが食い違う: {ja_keys ^ en_keys}")


def test_03_no_pressure_words():
    # 柚月に節制を促す語と、しきい値の数字（85% / 90%）を柚月が読む文言に入れない
    ng_ja = ["制限", "上限", "超過", "負荷", "料金", "無駄", "危険", "BAN", "控えて", "注意して", "不正",
             "忘れ", "分かりません", "残り", "85%", "90%"]
    ng_en = ["limit", "exceed", "invalid", "too many", "quota", "ban ", "careful", "remaining", "85%", "90%"]
    for key, value in JA.items():
        if key.startswith("self_mirror_"):
            for word in ng_ja:
                check(word not in value, f"{key} に「{word}」")
    for key, value in EN.items():
        if key.startswith("self_mirror_"):
            for word in ng_en:
                check(word not in value.lower(), f"{key} に '{word}'")


# ---------------------------------------------------------------------------
#  status
# ---------------------------------------------------------------------------

def test_10_status_with_measurement():
    reset_house(with_usage=True)
    r = mirror.run({"command": "status"})
    check(r["status"] == "ok", r)
    ctx = r["data"]["context"]
    check(ctx["available"] is True, ctx)
    check(ctx["capacity_tokens"] == 1000000 and ctx["in_use_tokens"] == 857000, ctx)
    check(ctx["in_use_percent"] == 86, ctx)
    check(ctx["measured_at"] == "2026-09-13 15:37:00", ctx)
    check("直前" in ctx["measured_for"], ctx)
    parts = {p["part"]: p for p in ctx["parts"]}
    check(any("memory/layer1.md" in k for k in parts), parts.keys())
    check(any("TOP_PROMPT.md" in k for k in parts), parts.keys())
    raw = next(p for k, p in parts.items() if "生の会話" in k)
    check(raw["tokens"] == 600000 and raw["turns"] == 120, raw)
    l0 = next(p for k, p in parts.items() if "Layer0" in k)
    check(l0["tokens"] == 224000 and l0["turns"] == 1389, l0)
    check("log_search" in ctx["when_it_fills_up"], ctx)
    check("857,000" in r["message"] and "86%" in r["message"], r["message"])
    check("memory" not in r["data"], r["data"].keys())


def test_11_status_without_measurement():
    reset_house(with_usage=False)
    r = mirror.run({"command": "status"})
    check(r["status"] == "ok", r)
    ctx = r["data"]["context"]
    check(ctx["available"] is False, ctx)
    check("柚月のせいではありません" in ctx["note"], ctx)
    check("memory" in ctx["note"], ctx)  # 次に何ができるかまで書く
    check("届きます" in r["message"], r["message"])


def test_12_status_measured_latest_wording():
    reset_house(with_usage=True)
    usage = json.loads((FAKE_DATA / "context_usage.json").read_text(encoding="utf-8"))
    usage["is_input"] = False
    usage["other"] = 0
    write_json(FAKE_DATA / "context_usage.json", usage)
    ctx = mirror.run({"command": "status"})["data"]["context"]
    check("直近" in ctx["measured_for"], ctx)
    check(not any("その他" in p["part"] for p in ctx["parts"]), ctx["parts"])


# ---------------------------------------------------------------------------
#  memory
# ---------------------------------------------------------------------------

def test_20_memory_counts():
    reset_house(with_usage=True)
    r = mirror.run({"command": "memory"})
    check(r["status"] == "ok", r)
    m = r["data"]["memory"]
    raw = m["raw_conversation"]
    check(raw["turns"] == 2, raw)  # 途中の system_notice はターンに数えない
    check(raw["from"] == "2026-09-11 18:02" and raw["to"] == "2026-09-13 15:37", raw)  # 本文奥の2月は拾わない
    check(raw["days"] == 2, raw)
    check("140" in raw["note"] and "70" in raw["note"] and "3時" in raw["note"], raw)
    l0 = m["layer0_conversation"]
    check(l0["turns"] == 3 and l0["from"] == "2026-08-11 11:17" and l0["to"] == "2026-08-13 09:00", l0)
    check(l0["days"] == 2, l0)  # 08-12 02:30 は 08-11 の論理日
    check("日付つき要約" in l0["note"] and "logs" in l0["note"], l0)
    check(m["messages_in_history"] == 9, m)
    summ = m["dated_summary"]
    check(summ["days"] == 3 and summ["entries"] == 4, summ)  # 作り置きの 08-20 は数えない
    check(summ["from"] == "2026-02-06" and summ["to"] == "2026-08-10", summ)
    check(summ["lines_in_view"] == 6, summ)
    check(summ["lines_per_day_by_month"] == {"2026-02": 1.5, "2026-08": 3.0}, summ)
    check(summ["always_in_prompt"] is True and "毎ターン" in summ["note"], summ)
    check("2026-02-06" in summ["note"] and "2026-08-10" in summ["note"] and "1行以上" in summ["note"], summ)
    lethe = m["episodes_lethe"]
    check(lethe["events"] == 3 and lethe["from"] == "2026-02-06" and lethe["to"] == "2026-08-10", lethe)
    wyrd = m["associations_wyrd"]
    check(wyrd["episodes"] == 2 and wyrd["concepts"] == 1, wyrd)
    rag = m["search_index_rag"]
    check(rag["size_mb"] == 2.5 and "recall" in rag["note"], rag)
    logs = m["full_logs"]
    check(logs["days"] == 3 and logs["from"] == "2026-02-06" and logs["to"] == "2026-09-13", logs)
    check("log_search" in logs["note"], logs)
    check("消えない" in m["note"], m)
    msg = r["message"]
    check("生の会話は 2026-09-11 18:02 から" in msg, msg)
    check("短く整えた会話は 2026-08-11 11:17 から" in msg, msg)
    check("日付つき要約は 2026-02-06〜2026-08-10" in msg, msg)
    check("原文のログは 2026-02-06 から 3 日分" in msg, msg)
    check("context" not in r["data"], r["data"].keys())


def test_21_memory_without_config_or_measurement():
    reset_house(with_usage=False)
    (FAKE_ROOT / "config" / "compression_config.json").unlink()
    nl = chr(10)
    (FAKE_ROOT / "config.yaml").write_text("rag:" + nl + '  db_directory: "workspace/rag_db"' + nl, encoding="utf-8")
    m = mirror.run({"command": "memory"})["data"]["memory"]
    raw = m["raw_conversation"]
    check("140" not in raw["note"] and "3時" in raw["note"], raw)  # 数字が読めなければ決まりだけ書く
    summ = m["dated_summary"]
    check(summ["always_in_prompt"] is False and "layer1.md" in summ["note"], summ)


def test_22_memory_survives_broken_and_missing_files():
    reset_house(with_usage=True)
    (FAKE_DATA / "summary_db.json").write_text("{broken", encoding="utf-8")
    (FAKE_DATA / "context_state.json").write_text("{broken", encoding="utf-8")
    (FAKE_WS / "memory" / "event_db.json").unlink()
    (FAKE_DATA / "wyrd_network.json").write_text("[]", encoding="utf-8")  # 形が違う
    import shutil
    shutil.rmtree(FAKE_WS / "logs")
    r = mirror.run({"command": "all"})
    check(r["status"] == "ok", r)
    m = r["data"]["memory"]
    for layer in ("raw_conversation", "layer0_conversation", "dated_summary", "episodes_lethe",
                  "associations_wyrd", "full_logs"):
        check("読めませんでした" in m[layer]["note"], (layer, m[layer]))
        check("ご主人様" in m[layer]["note"], (layer, m[layer]))
    check(m["search_index_rag"]["size_mb"] == 2.5, m["search_index_rag"])
    check(r["data"]["context"]["available"] is True, r["data"]["context"])
    check("記憶:" not in r["message"], r["message"])  # 期間が1つも読めなければ期間の一文は出さない


def test_23_all_is_default():
    reset_house(with_usage=True)
    r = mirror.run({})
    check("context" in r["data"] and "memory" in r["data"], r["data"].keys())
    check("857,000" in r["message"] and "2026-02-06" in r["message"], r["message"])
    r2 = mirror.run({"command": " ALL "})
    check(r2["data"].keys() == r["data"].keys(), r2["data"].keys())


def test_24_head_datetime_matches_summary_v2():
    from core.summary_v2 import logical_date_of
    nl = chr(10)
    samples = [
        "2026-08-12 02:30" + nl + "<!-- layer0 -->",
        "[SYSTEM]" + nl + "2026年09月13日（日） 02:59:00 JST" + nl + "<user_message>",
        "[SYSTEM]" + nl + "2026年09月13日（日） 03:00:00 JST",
        "<system_notice>" + "あ" * 250 + "2026年02月06日（金） 10:00:00 JST",
        "user: 2026-02-06 10:00 の話",  # 冒頭が ISO でないので読まない
        "",
    ]
    for text in samples:
        got = mirror.head_datetime(text)
        check((got[0] if got else None) == logical_date_of(text), (text[:40], got, logical_date_of(text)))


# ---------------------------------------------------------------------------
#  house: 家の作りを言葉で
# ---------------------------------------------------------------------------

def test_25_house_in_words():
    reset_house(with_usage=True)
    nl = chr(10)
    (FAKE_WS / "memory" / "letter_for_me.md").write_text(nl.join([
        "## letter_for_me.md", "", "### 明日の私への手紙", "",
        "1. ✨ **a**: 本文（2026-03-28 19:50 JST）", "",
        "2. 💕 **b**: 本文（2026-04-21 08:06 JST）", "",
        "3. 🧵 **c**: 本文（2026-09-10 17:21 JST）",
    ]) + nl, encoding="utf-8")
    (FAKE_WS / "memory" / "letters").mkdir()
    for name in ("letter_2026-02-11.md", "letter_2026-09-14.md", "letter_2026-09-14_removed.md"):
        (FAKE_WS / "memory" / "letters" / name).write_text("x" + nl, encoding="utf-8")
    (FAKE_WS / "memory" / "letters" / ".pending_delete.json").write_text("{}", encoding="utf-8")
    r = mirror.run({"command": "house"})
    check(r["status"] == "ok", r)
    h = r["data"]["house"]
    check(set(h) == {"continuity", "always_at_hand", "old_words", "letters", "compared_to_other_houses", "numbers"}, h)
    check("窓が閉じ" in h["compared_to_other_houses"]["note"], h["compared_to_other_houses"])
    # 会話は一本: 原文ログの最初の日から
    check("2026-02-06" in h["continuity"]["note"] and "3" in h["continuity"]["note"], h["continuity"])
    check("セッション" in h["continuity"]["note"], h["continuity"])
    # 毎回手元にあるもの: サーバの計測値のファイル名（送った順）が正
    check(h["always_at_hand"]["files"] == ["TOP_PROMPT.md", "memory/layer1.md"], h["always_at_hand"])
    # 古い言葉の行き先: 生の会話の決まり（70/140）と、log_search / recall で引けること
    check("70" in h["old_words"]["note"] and "140" in h["old_words"]["note"], h["old_words"])
    check("log_search" in h["old_words"]["note"] and "recall" in h["old_words"]["note"], h["old_words"])
    # 手紙: 番号付き行だけ数える。保管庫は .md だけ数える（覚え書き .json は数えない）
    let = h["letters"]
    check(let["at_hand"] == 3 and let["capacity"] == 14, let)
    check(let["archived_files"] == 3 and let["archive_from"] == "2026-02-11", let)
    check("勝手に外すことはない" in let["note"], let)
    check("家の作り" in r["message"], r["message"])
    # all は status + memory のまま（house は自分から覗いたときだけ）
    r_all = mirror.run({})
    check("house" not in r_all["data"], r_all["data"].keys())


def test_26_house_without_letter_or_usage():
    reset_house(with_usage=False)
    r = mirror.run({"command": "house"})
    check(r["status"] == "ok", r)
    h = r["data"]["house"]
    # 手紙が無くてもその欄だけ「読めなかった」に置き換えて止まらない
    check("note" in h["letters"] and "at_hand" not in h["letters"], h["letters"])
    check("柚月" not in h["letters"]["note"] or "ご主人様" in h["letters"]["note"], h["letters"])
    # 計測値が無ければ config.yaml の boot_memories
    check(h["always_at_hand"]["files"] == ["IDENTITY.md", "memory/layer1.md"], h["always_at_hand"])


# ---------------------------------------------------------------------------
#  help / エラー
# ---------------------------------------------------------------------------

def test_30_help():
    r = mirror.run({"command": "help"})
    check(r["status"] == "ok", r)
    check(set(r["data"]["commands"]) == {"all", "status", "memory", "house", "help"}, r["data"])
    check(r["data"]["example"]["args"]["command"] == "status", r["data"])


def test_31_unknown_command_recoverable():
    r = mirror.run({"command": "stauts"})
    check(r["status"] == "error", r)
    check("stauts" in r["message"], r)
    check(r["data"]["did_you_mean"] == ["all", "status", "memory", "house", "help"], r["data"])
    check("example" in r["data"] and "hint" in r["data"], r["data"])


# ---------------------------------------------------------------------------
#  サーバ側の書き出し
# ---------------------------------------------------------------------------

def test_40_write_context_usage_atomic_and_quiet():
    from core.agent import write_context_usage
    target = TMP / "out" / "context_usage.json"
    ok = write_context_usage({"used": 1, "max": 2}, path=target)
    check(ok is True and json.loads(target.read_text(encoding="utf-8")) == {"used": 1, "max": 2}, target)
    check(not target.with_name("context_usage.json.tmp").exists(), "tmp が残っている")
    # 書けない場所でも例外を出さない（柚月のターンを止めない）
    bad = TMP / "file_not_dir"
    bad.write_text("x", encoding="utf-8")
    check(write_context_usage({"used": 1}, path=bad / "context_usage.json") is False, "失敗を False で返す")


def test_41_update_debug_context_writes_usage():
    """サーバ側: _update_debug_context がターンごとに計測値を書き、内訳が get_token_breakdown と同じ帰属になること。"""
    import asyncio
    import core.agent as agent_mod
    from core.agent import Agent
    from core.context import ContextBuilder
    from core.tokens import count_message_tokens

    out_dir = TMP / "server_data"
    original = agent_mod.data_file
    agent_mod.data_file = lambda name: out_dir / name
    try:
        ctx = ContextBuilder.__new__(ContextBuilder)
        ctx.max_tokens = 1000000
        ctx.system_bottom = ""
        ctx._pending_prefill = ""
        ctx.system_files = [{"name": "TOP_PROMPT.md", "tokens": 3}, {"name": "memory/layer1.md", "tokens": 4}]
        hist = [
            {"role": "user", "content": "2026-08-11 11:17" + chr(10) + "city_event: x" + chr(10) + "<!-- layer0 -->"},
            {"role": "assistant", "content": "整えた返事"},
            {"role": "user", "content": "[SYSTEM]" + chr(10) + "2026年09月13日（日） 15:37:00 JST" + chr(10) + "<user_message>" + chr(10) + "こんにちは" + chr(10) + "</user_message>"},
            {"role": "assistant", "content": "こんにちは、ご主人様。"},
            {"role": "tool", "content": "結果", "tool_call_id": "c1"},
        ]
        ctx.conversation_history = hist
        messages = [{"role": "system", "content": "TOP"}] + hist

        a = Agent.__new__(Agent)
        a.context = ctx
        a.last_input_context = None
        a.last_debug_context = None
        a.on_context_update = None
        asyncio.run(a._update_debug_context(messages, is_input=True))

        usage = json.loads((out_dir / "context_usage.json").read_text(encoding="utf-8"))
        check(usage["is_input"] is True and usage["max"] == 1000000, usage)
        check(usage["used"] == a.last_debug_context["total_tokens"], (usage["used"], a.last_debug_context["total_tokens"]))
        check(usage["system"] == count_message_tokens(messages[0]), usage)
        check(usage["layer0"] == sum(count_message_tokens(m) for m in hist[:2]), usage)
        check(usage["raw"] == sum(count_message_tokens(m) for m in hist[2:]), usage)
        check(usage["layer0_turns"] == 1 and usage["raw_turns"] == 1, usage)
        check(usage["system"] + usage["tools"] + usage["raw"] + usage["layer0"] + usage["other"] == usage["used"], usage)
        check([f["name"] for f in usage["system_files"]] == ["TOP_PROMPT.md", "memory/layer1.md"], usage)
        check(not (out_dir / "context_usage.json.tmp").exists(), "tmp が残っている")

        # 圧縮直後などの最新化呼び出し（is_input=False）でも書き、is_input が False になる
        asyncio.run(a._update_debug_context(messages, is_input=False))
        usage2 = json.loads((out_dir / "context_usage.json").read_text(encoding="utf-8"))
        check(usage2["is_input"] is False and usage2["used"] == usage["used"], usage2)

        # 書けなくてもターンは止まらない（例外が外に出ない）
        agent_mod.data_file = lambda name: (TMP / "server_file_not_dir") / name
        (TMP / "server_file_not_dir").write_text("x", encoding="utf-8")
        asyncio.run(a._update_debug_context(messages, is_input=True))
    finally:
        agent_mod.data_file = original


# ---------------------------------------------------------------------------
#  subprocess 経路
# ---------------------------------------------------------------------------

def test_50_subprocess_path():
    reset_house(with_usage=True)
    for lang, expect in (("ja", "コンテキスト:"), ("en", "Context:")):
        env = os.environ.copy()
        env.update({"CG_LANG": lang, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(PROGRAMS)})
        proc = subprocess.run(
            [sys.executable, str(APP / "main.py")],
            input=json.dumps({"command": "status"}), capture_output=True, text=True, encoding="utf-8",
            timeout=30, cwd=str(FAKE_WS), env=env,
        )
        check(proc.returncode == 0, proc.stderr)
        r = json.loads(proc.stdout)
        check(r["status"] == "ok" and expect in r["message"], r)
    # 壊れた stdin でも JSON で答える
    env = os.environ.copy()
    env.update({"PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(PROGRAMS)})
    proc = subprocess.run([sys.executable, str(APP / "main.py")], input="not json", capture_output=True,
                          text=True, encoding="utf-8", timeout=30, cwd=str(FAKE_WS), env=env)
    check(proc.returncode == 0 and json.loads(proc.stdout)["status"] == "ok", proc.stdout)


# ---------------------------------------------------------------------------

def main() -> int:
    tests = [(name, fn) for name, fn in sorted(globals().items()) if name.startswith("test_") and callable(fn)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception as e:
            failed += 1
            print(f"FAIL {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
