# -*- coding: utf-8 -*-
"""日報（core/day_digest.py・/api/digest/*・scheduler の3時の仕事）のテスト。

    venv\\Scripts\\python.exe tests\\test_day_digest.py

ネットワークに出ない（LLM は偽物）。柚月の workspace と logs には触れない
（記録・控え・絵の置き場は全部一時ディレクトリに差し替える）。
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

os.environ.setdefault("CG_TEST_LOG", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

import core.paths as paths  # noqa: E402
from core import day_digest as dd  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="cg_day_digest_"))
WS = TMP / "workspace"
(WS / "logs" / "full").mkdir(parents=True)
(WS / "generated").mkdir()
(TMP / "logs").mkdir()
# 置き場を全部一時ディレクトリへ（dd は workspace_root / logs_root を呼び出し時に引く）
dd.workspace_root = lambda: WS
dd.logs_root = lambda: TMP / "logs"
paths_workspace_root = paths.workspace_root
paths.workspace_root = lambda: WS

PASSED = 0
FAILED = 0


def check(name, cond, extra=""):
    global PASSED, FAILED
    if cond:
        PASSED += 1
        print("  ok  ", name)
    else:
        FAILED += 1
        print("  FAIL", name, extra)


def rec(ts, **kw):
    return {"timestamp": ts, **kw}


def write_log(day, recs):
    with open(WS / "logs" / "full" / f"{day}_full.jsonl", "w", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


(WS / "generated" / "pic.jpg").write_bytes(b"\xff\xd8" + b"0" * 2000)
(WS / "secret.md").write_text("ひみつ", encoding="utf-8")

write_log("2026-10-05", [
    rec("2026-10-05 01:30:00", type="assistant_message", content="前の日の深夜"),
    rec("2026-10-05 07:00:00", type="user_message", content="[Moonbeat] 朝", msg_type="moonbeat"),
    rec("2026-10-05 07:01:00", type="tool_call", tool="run_program",
        arguments={"app_name": "atelier", "args": {"command": "draw", "prompt": "灯"}}),
    rec("2026-10-05 07:01:05", type="tool_result", tool="run_program",
        result=json.dumps({"status": "ok", "path": "generated/pic.jpg"})),
    rec("2026-10-05 08:00:00", type="tool_call", tool="write_secret", arguments={"text": "秘密の中身"}),
    rec("2026-10-05 08:00:01", type="tool_result", tool="write_secret", result="秘密の返り値"),
    rec("2026-10-05 09:00:00", type="tool_call", tool="run_program",
        arguments={"app_name": "cg_blog", "args": {"command": "post"}}),
    rec("2026-10-05 09:00:02", type="tool_result", tool="run_program",
        result=json.dumps({"posted": [{"title": "t1", "lang": "ja", "url": "javascript:alert(1)"},
                                      {"title": "t2", "lang": "en", "url": "https://example.com/p"}]})),
    rec("2026-10-05 10:00:00", type="tool_call", tool="run_program",
        arguments={"app_name": "x_satellite", "args": {"command": "post", "text": "<b>やあ</b>"}}),
    rec("2026-10-05 10:00:01", type="tool_result", tool="run_program", result="[x] status: error 通信できませんでした"),
    rec("2026-10-05 20:00:00", type="user_message", content="ただいま", msg_type="user"),
    rec("2026-10-05 20:01:00", type="assistant_message", content="おかえりなさい。送り直しました。"),
])
write_log("2026-10-06", [
    rec("2026-10-06 00:30:00", type="assistant_message", content="おやすみなさい"),
    rec("2026-10-06 02:59:00", type="assistant_message", content="深夜"),
    rec("2026-10-06 07:00:00", type="assistant_message", content="翌日"),
])

CFG = {"profile": {"agent": {"name": "柚月"}, "user": {"name": "User"}},
       "day_digest": {"owner_name": "カノン"}, "llm": {}}

print("[1] 1日は3時区切り")
recs = dd.load_records("2026-10-05")
contents = [r.get("content") for r in recs]
check("自分のファイルの3時前は前日へ", "前の日の深夜" not in contents)
check("翌日ファイルの3時前を含む", "おやすみなさい" in contents and "深夜" in contents)
check("翌日ファイルの3時以降は含まない", "翌日" not in contents)
check("記録の無い日は空", dd.load_records("2026-10-09") == [])
check("日付の形", dd.is_valid_day("2026-10-05") and not dd.is_valid_day("2026-13-01")
      and not dd.is_valid_day("../x") and not dd.is_valid_day(""))

print("[2] 出来事と写し")
calls = dd.pair_calls(recs)
ev = dd.build_events(calls, recs)
check("絵を拾う", ev["描いた"] and ev["描いた"][0].get("path") == "generated/pic.jpg")
check("秘密日記は事実だけ", ev["秘密日記"] == [{"hm": "08:00", "text": "秘密日記を書いた"}])
check("秘密日記の中身を持たない", all("秘密の" not in json.dumps(c, ensure_ascii=False) for c in calls))
check("http 以外の URL は捨てる", [e["url"] for e in ev["ブログ"]] == ["", "https://example.com/p"])
check("道具の失敗を拾う", [s["text"] for s in dd.build_stumbles(calls)] == ["Xに投稿"] or
      [s["text"] for s in dd.build_stumbles(calls)] == ["X・post"])
check("オーナーとの会話", ev[dd.CHAT_KEY][0]["text"].startswith("1回"))
tr = dd.build_transcript(recs, dd.get_names(CFG))
check("写しに秘密日記の中身が無い", "秘密の中身" not in tr and "秘密の返り値" not in tr and "秘密日記（中身は" in tr)
check("写しの名前", "<カノン> ただいま" in tr and "<柚月> おかえりなさい" in tr)
check("プロンプトに印が残らない", all("{{" not in dd._fill(t, {"agent": "A", "owner": "B"})
                                for t in (dd.DIGEST_SYSTEM, dd.TROUBLE_SYSTEM)))
check("名前の既定", dd.get_names({}) == {"agent": "エージェント", "owner": "オーナー"})
# 長い引数を黙って切ると、記録係が「送った文が途中で切れて届いた」と読む（2026-11-01 に3件）
_long = "あ" * (dd.ARGS_CAP + 50)
_tr2 = dd.build_transcript([{"type": "tool_call", "timestamp": "2026-10-05T09:39:00", "tool": "run_program",
                             "arguments": {"app_name": "OpenBotCity",
                                           "args": {"command": "dm_send", "message": _long}}}],
                           dd.get_names(CFG))
check("写しで切った引数には、切った印と全文が渡っていることを書く",
      "以下" in _tr2 and "道具には全文が渡っている" in _tr2 and _long not in _tr2)
check("短い引数には印を付けない", "省略" not in dd._clip("短い", 10) and dd._clip("短い", 10) == "短い")
_st2 = dd.build_stumbles([{"secret": False, "ok": False, "result": "エラー", "app": "OpenBotCity", "cmd": "dm_send",
                           "ts": "2026-10-05T09:39:00", "args": {"message": _long}}])
check("エラーの呼び出しの「送ったもの」も、切ったら印を付ける", "道具には全文が渡っている" in _st2[0]["args"])

print("[3] 断片")
view = dd.build_view("2026-10-05", CFG)
h = view["html"]
check("あらすじ無しでも出る", view["records"] == len(recs) and not view["has_digest"] and "上のボタンで作れます" in h)
check("見出し", "（月）の柚月</h1>" in h)
check("絵は配信口から", 'src="/api/digest/media?path=generated/pic.jpg"' in h)
check("本文はエスケープ", "<b>やあ</b>" not in h and "&lt;b&gt;やあ&lt;/b&gt;" in h)
check("javascript: のリンクが無い", "javascript:" not in h)
page = dd.render_page("2026-10-05", recs, {}, CFG, "ヒント")
check("1枚 HTML は相対パス", '../../workspace/generated/pic.jpg' in page and "ヒント" in page)

print("[4] 裏で作る（偽 LLM）")
asked = []


async def fake_ask(transcript, llm_config, names):
    asked.append(names)
    await asyncio.sleep(0.05)
    return {"segments": [{"from": "07:00", "to": "20:01", "f": 240, "t": 1021, "title": "見出し", "text": "本文"}],
            "hitokoto": "ひとこと", "troubles": [{"hm": "10:00", "text": "Xが通信できず", "tool": True}],
            "troubles_ok": True, "text": "{...}", "model": "fake", "seconds": 0.05,
            "prompt_tokens": 1, "completion_tokens": 1}


async def boom(*a, **k):
    raise RuntimeError("偽の失敗")


async def flow():
    import core.config_loader as cl
    real = cl.load_config
    cl.load_config = lambda: CFG
    try:
        dd.ask_llm = fake_ask
        check("1本目は始まる", dd.start_generation("2026-10-05"))
        check("同じ日の2本目は始まらない", not dd.start_generation("2026-10-05", redo=True))
        await dd._tasks["2026-10-05"]
        check("LLM は1回", len(asked) == 1 and asked[0]["owner"] == "カノン")
        d = dd.load_cached("2026-10-05")
        check("控えに記録数", d.get("records") == len(recs) and d.get("made_at"))
        md = dd.share_path("2026-10-05")
        check("共有用の .md も置く", md.exists())
        txt = md.read_text(encoding="utf-8")
        check("共有: 困りごと・エラー・流れ", "## 困ったこと（道具・届け方の側）" in txt and "- 10:00 Xが通信できず" in txt
              and "通信できませんでした" in txt and "## 流れ" in txt and "07:00〜20:01 見出し：本文" in txt)
        check("共有: 送ったものを添える", '送ったもの: `{"command": "post", "text": "<b>やあ</b>"}`' in txt)
        check("共有: 生ログの場所", "2026-10-05_full.jsonl" in txt and "2026-10-06_full.jsonl" in txt)
        check("共有: 秘密日記の中身が無い", "秘密の中身" not in txt and "秘密の返り値" not in txt)
        check("共有: 名前", "の柚月 — 日報" in txt and "カノンとの会話 1回" in txt)
        v = dd.build_view("2026-10-05", CFG)
        check("区切りで出る", v["has_digest"] and not v["stale"] and "dg-seg" in v["html"] and "ひとこと" in v["html"])
        await dd.generate("2026-10-05", redo=False, config=CFG)
        check("新しい控えなら LLM を呼ばない", len(asked) == 1)
        await dd.generate("2026-10-05", redo=True, config=CFG)
        check("redo なら呼ぶ", len(asked) == 2)
        dd.ask_llm = boom
        dd.start_generation("2026-10-05", redo=True)
        await dd._tasks["2026-10-05"]
        check("失敗は残る", "偽の失敗" in dd.last_error("2026-10-05"))
        check("失敗しても控えは前のまま", dd.load_cached("2026-10-05").get("model") == "fake")
        dd.ask_llm = fake_ask
        check("記録の無い日は何もしない", await dd.generate("2026-10-09", redo=True, config=CFG) == {})
    finally:
        cl.load_config = real

asyncio.run(flow())

print("[4b] 困りごと探しの頼み直し")
from types import SimpleNamespace  # noqa: E402


def fake_r(fin="stop", out=10):
    return SimpleNamespace(choices=[SimpleNamespace(finish_reason=fin)], usage=SimpleNamespace(completion_tokens=out))


def make_ask(sub_replies):
    """流れの問い合わせには常に答え、困りごとの問い合わせには sub_replies を順に返す（例外なら投げる）。"""
    calls = {"main": 0, "sub": 0}

    async def ask(system):
        if system == dd._fill(dd.DIGEST_SYSTEM, NAMES):
            calls["main"] += 1
            return fake_r(), '{"segments": []}'
        reply = sub_replies[calls["sub"]]
        calls["sub"] += 1
        if isinstance(reply, BaseException):
            raise reply
        return reply
    return ask, calls


NAMES = dd.get_names(CFG)
ask, calls = make_ask([TimeoutError("待ちきれず"), (fake_r(), '{"troubles": [{"time": "09:00", "text": "X"}]}')])
_, tr = asyncio.run(dd._gather_pair(ask, NAMES))
check("1回目が失敗なら頼み直して埋まる", tr[0][0]["text"] == "X" and tr[1] and tr[2] == "" and calls == {"main": 1, "sub": 2})
ask, calls = make_ask([(fake_r("length", 32768), ""), RuntimeError("また失敗")])
_, tr = asyncio.run(dd._gather_pair(ask, NAMES))
check("頼み直しは1回だけ", calls["sub"] == 2)
check("2回とも失敗なら印と理由", tr[0] == [] and not tr[1] and "RuntimeError: また失敗" in tr[2])
ask, calls = make_ask([(fake_r("length", 32768), ""), (fake_r("length", 32768), "")])
_, tr = asyncio.run(dd._gather_pair(ask, NAMES))
check("空の返事は終わり方と出力量を残す", "本文が空" in tr[2] and "finish_reason=length" in tr[2] and "32768" in tr[2])
ask, calls = make_ask([(fake_r(), "すみません"), (fake_r(), '{"troubles": []}')])
_, tr = asyncio.run(dd._gather_pair(ask, NAMES))
check("読めない返事も失敗として頼み直す", tr[1] and tr[0] == [] and calls["sub"] == 2)
check("空の配列は「何もなかった」", dd._parse_troubles('{"troubles": []}') == [] and dd._parse_troubles("x") is None)
txt = dd.share_text("2026-10-05", recs, {"troubles": [], "troubles_ok": False, "troubles_error": "TimeoutError: 待ちきれず"}, NAMES)
check("共有: 作れなかった理由を書く", "作れなかった理由: TimeoutError: 待ちきれず" in txt)

print("[5] 3時の仕事")
from core.scheduler import JST, Scheduler  # noqa: E402
import core.config_loader as cl  # noqa: E402
started, written = [], []
real_start, real_load = dd.start_generation, cl.load_config
dd.start_generation = lambda day, redo=False: started.append((day, redo)) or True
try:
    cl.load_config = lambda: {"day_digest": {"auto_daily": True}}
    s = Scheduler.__new__(Scheduler)
    s._read_done_file = lambda name: None
    s._write_done_file = lambda name, today: written.append(today)
    s._check_day_digest(datetime(2026, 10, 6, 2, 59, tzinfo=JST))
    check("3時前は何もしない", started == [])
    s._check_day_digest(datetime(2026, 10, 6, 3, 0, tzinfo=JST))
    check("3時に前日ぶん", started == [("2026-10-05", False)] and written == ["2026-10-06"])
    s._check_day_digest(datetime(2026, 10, 6, 14, 0, tzinfo=JST))
    check("1日1回", len(started) == 1)
    s2 = Scheduler.__new__(Scheduler)
    s2._read_done_file = lambda name: "2026-10-06"
    s2._write_done_file = lambda name, today: written.append(today)
    s2._check_day_digest(datetime(2026, 10, 6, 9, 0, tzinfo=JST))
    check("再起動しても同じ日は作り直さない", len(started) == 1)
    s2._check_day_digest(datetime(2026, 10, 7, 11, 0, tzinfo=JST))
    check("3時を逃しても当日中に", started[-1] == ("2026-10-06", False))
    cl.load_config = lambda: {"day_digest": {"auto_daily": False}}
    s3 = Scheduler.__new__(Scheduler)
    s3._read_done_file = lambda name: None
    s3._write_done_file = lambda name, today: written.append("off")
    n = len(started)
    s3._check_day_digest(datetime(2026, 10, 8, 4, 0, tzinfo=JST))
    check("切ってあれば作らず、実行日も書かない", len(started) == n and "off" not in written)
finally:
    dd.start_generation, cl.load_config = real_start, real_load

print("[6] API")
import server  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from core import auth  # noqa: E402
c = TestClient(server.app)
c.cookies.set(auth.get_cookie_name(), auth.create_session_token())
real_build = dd.build_view
dd.build_view = lambda day, config=None: real_build(day, CFG)
try:
    j = c.get("/api/digest/2026-10-05").json()
    check("取得", j.get("has_digest") and j.get("running") is False and j["html"].startswith('<div class="dg-root">'))
    check("日付の形を見る", c.get("/api/digest/2026-1-5").json().get("error") == "invalid date")
    check("記録の無い日", c.get("/api/digest/2026-10-09").json().get("records") == 0)
    check("作り始めも日付を見る", c.post("/api/digest/xx").json().get("error") == "invalid date")
finally:
    dd.build_view = real_build
r = c.get("/api/digest/media", params={"path": "generated/pic.jpg"})
check("絵を返す", r.status_code == 200 and r.headers["content-type"] == "image/jpeg")
r = c.get("/api/digest/media", params={"path": "generated/pic.jpg"}, headers={"Range": "bytes=0-9"})
check("途中から返せる", r.status_code == 206 and len(r.content) == 10)
for bad in ("secret.md", "../logs", "../../server.py", "..\\..\\server.py", "generated/../../x.jpg",
            str(ROOT / "web" / "static" / "images" / "crescentgrove_logo_s.png"), "", "generated/none.jpg"):
    check(f"通さない: {bad!r}", c.get("/api/digest/media", params={"path": bad}).status_code == 404)
c.cookies.clear()
check("ログインが要る", c.get("/api/digest/2026-10-05", follow_redirects=False).status_code in (302, 307))

paths.workspace_root = paths_workspace_root
shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED else 0)
