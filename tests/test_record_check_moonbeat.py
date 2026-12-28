# -*- coding: utf-8 -*-
"""
記録判定（書き留める問いかけ）を次の Moonbeat に載せる仕組みのテスト。pytest 不要。

背景（2026-11-06）: 以前は道具を使ったターンの終わりに内省のステップを1回挟んでいて、
空振りの回も全文脈の LLM 呼び出しが1回増えていた（直近14日で 252回中 123回）。
いまはそのターンに印を立て（core/record_check_mark.py・ファイルに残す）、次の Moonbeat に
RECORD_CHECK.md の文面を <system_notice> として添える。置き場所は Moonbeat の本文と伝言の後、
tips 等の前（カノンと決定）。

実行: venv\\Scripts\\python.exe tests\\test_record_check_moonbeat.py
ネットワークに出ない（LLM と道具は差し替える）。印のファイルは一時フォルダに向ける。
サーバにも柚月の workspace / data にも触らない。
"""
import asyncio
import os
import sys
import tempfile
import types
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

from core.i18n import init_i18n  # noqa: E402
init_i18n({"language": "ja"})

from core import record_check_mark  # noqa: E402

# 印のファイルは一時フォルダへ（本物の data/record_check_pending.json に触らない）
_TMP = Path(tempfile.mkdtemp(prefix="cg_test_record_mark_"))
_MARK_PATH = _TMP / "record_check_pending.json"
record_check_mark._path = lambda: _MARK_PATH

import core.agent as agent_mod  # noqa: E402
from core.agent import Agent  # noqa: E402
from core.context import ContextBuilder  # noqa: E402

PASSED = 0
FAILED = []


def check(name, cond, detail=""):
    global PASSED
    if cond:
        PASSED += 1
        print(f"  ok   {name}")
    else:
        FAILED.append(name)
        print(f"  FAIL {name} {detail}")


def reset_mark():
    if _MARK_PATH.exists():
        _MARK_PATH.unlink()


PROMPT = "前のひと区切りから今までのことで、心に残ったことがあれば、いま書き留めておける。"
PULSE = "[Moonbeat] 夕方です。好きに過ごしてください。"
TIPS = "\n\n<tips>\nヒントの見出し\n- ひとつめ\n</tips>"
NOTE_BLOCK = "\n\n<user_message>\nご主人様（11月6日 18:00）\n今日はおつかれさま\n</user_message>"


print("[1] 印のファイル")
reset_mark()
check("ファイルが無ければ立っていない", record_check_mark.is_set() is False)
record_check_mark.set_mark()
check("立てると立っている", record_check_mark.is_set() is True)
first = _MARK_PATH.read_text(encoding="utf-8")
record_check_mark.set_mark()
check("立っているときにもう一度立てても書き直さない（立てた時刻が残る）",
      _MARK_PATH.read_text(encoding="utf-8") == first)
record_check_mark.clear_mark()
check("下ろすと立っていない", record_check_mark.is_set() is False)
check("下ろしてもファイルは残る（消す処理は持たない）", _MARK_PATH.exists())
_MARK_PATH.write_text("{壊れた", encoding="utf-8")
check("壊れたファイルは立っていない扱い", record_check_mark.is_set() is False)
record_check_mark.set_mark()
check("壊れていても次に立てるときに上書きできる", record_check_mark.is_set() is True)
reset_mark()


def make_body_ctx():
    """_build_typed_body が触る部分だけ持たせた ContextBuilder。"""
    ctx = ContextBuilder.__new__(ContextBuilder)
    ctx._load_self_memo = lambda: "<self_memo>\nメモ\n</self_memo>"
    ctx.memory = types.SimpleNamespace(workspace="")
    return ctx


print("[2] Moonbeat の中の並び")
ctx = make_body_ctx()
ctx._pending_record_notice = PROMPT
parts = ctx._build_typed_body(PULSE + NOTE_BLOCK + TIPS, "moonbeat")
body = "\n\n".join(parts)
i_mb = body.find("<moonbeat_instruction>")
i_note = body.find("<user_message>")
i_rec = body.find(f"<system_notice>\n{PROMPT}\n</system_notice>")
i_tips = body.find("<tips>")
i_memo = body.find("<self_memo>")
check("問いかけが <system_notice> で載る", i_rec >= 0, body)
check("並びは 本文 → 伝言 → 問いかけ → tips → self_memo",
      0 <= i_mb < i_note < i_rec < i_tips < i_memo, f"{(i_mb, i_note, i_rec, i_tips, i_memo)}")
check("問いかけは Moonbeat 本文の内側に入らない",
      PROMPT not in body[i_mb:body.find("</moonbeat_instruction>")])
check("一度きり（消費される）", ctx._pending_record_notice == "")
parts2 = ctx._build_typed_body(PULSE + TIPS, "moonbeat")
check("次の Moonbeat には載らない", "<system_notice>" not in "\n".join(parts2))

ctx = make_body_ctx()
ctx._pending_record_notice = PROMPT
parts = ctx._build_typed_body(PULSE + TIPS, "moonbeat")
body = "\n\n".join(parts)
check("伝言が無いときは 本文の直後・tips の前",
      body.find("</moonbeat_instruction>") < body.find("<system_notice>") < body.find("<tips>"), body)

ctx = make_body_ctx()
ctx._pending_record_notice = PROMPT
parts = ctx._build_typed_body("こんにちは", "user")
check("Moonbeat 以外には載せない", "<system_notice>" not in "\n".join(parts))

ctx = ContextBuilder.__new__(ContextBuilder)  # 古いテストの作り方（属性を持たない）でも落ちない
ctx._load_self_memo = lambda: ""
ctx.memory = types.SimpleNamespace(workspace="")
try:
    ctx._build_typed_body(PULSE, "moonbeat")
    ok = True
except AttributeError:
    ok = False
check("_pending_record_notice を持たない ContextBuilder でも組み立てられる", ok)


print("[3] 圧縮（Layer0）で問いかけは消える")
ctx = make_body_ctx()
ctx._pending_record_notice = PROMPT
raw = "[SYSTEM]\n2026年11月06日（木） 18:00:00 JST\n\n" + "\n\n".join(
    ctx._build_typed_body(PULSE + NOTE_BLOCK + TIPS, "moonbeat"))
l0 = Agent._format_user_for_layer0(Agent.__new__(Agent), raw)
check("問いかけの文は残らない", PROMPT not in l0, l0)
check("Moonbeat は 'moonbeat' の1語・伝言は残る", "moonbeat" in l0 and "user: " in l0, l0)


# ---------------- エージェントのループ ----------------

class FakeLock:
    def __init__(self):
        self.interrupt_flag = False


class FakeLogger:
    def __init__(self):
        self.events = []

    def log_full_event(self, event_type, data):
        self.events.append((event_type, data))

    def log_assistant_message(self, text, **_kw):
        self.events.append(("assistant_message", text))

    def log_user_message(self, text, **_kw):
        self.events.append(("user_message", text))

    def log_system_notice(self, kind, content):
        self.events.append(("system_notice", kind))

    def log_tool_call(self, *a, **k):
        pass

    def log_tool_result(self, *a, **k):
        pass

    async def log_chat_exchange(self, *a, **k):
        pass


def make_loop_ctx():
    ctx = make_body_ctx()
    ctx.conversation_history = []
    ctx._pending_prefill = ""
    ctx._pending_vital_prompt = ""
    ctx._pending_system_notice = ""
    ctx._pending_record_notice = ""
    ctx.config = {"llm": {"streaming": False}}
    ctx.save_state = lambda: None
    ctx.build_messages = lambda: list(ctx.conversation_history)
    ctx.needs_emergency_compression = lambda: False
    ctx.get_token_count = lambda: 0
    ctx.max_tokens = 1_000_000
    ctx.needs_compression = lambda: False
    ctx.reload_memories = lambda: None

    def add_user_message(content, image=None, msg_type="user", images=None, files=None):
        # 本物の add_user_message の骨組み（ヘッダ・通知・本文）。本文は本物の _build_typed_body で組む
        parts = (["[SYSTEM]"] + ctx._build_pending_notice_parts()
                 + ctx._build_typed_body(content, msg_type))
        ctx.conversation_history.append({"role": "user", "content": "\n\n".join(parts)})
    ctx.add_user_message = add_user_message
    ctx.add_assistant_message = lambda text: ctx.conversation_history.append(
        {"role": "assistant", "content": text})
    ctx.add_tool_call = lambda m: ctx.conversation_history.append(m)
    ctx.add_tool_result = lambda tid, res, system_notice="": ctx.conversation_history.append(
        {"role": "tool", "tool_call_id": tid, "content": res})
    return ctx


def text_resp(text):
    return types.SimpleNamespace(content=text, reasoning_content=None, raw={"usage": {}}, tool_calls=[])


def tool_resp(app_name, args=None):
    return types.SimpleNamespace(
        content="", reasoning_content=None, raw={"usage": {}},
        tool_calls=[types.SimpleNamespace(
            id="c1", name="run_program", arguments={"app_name": app_name, "args": args or {}})])


def make_agent(behaviors, record_check=True):
    ctx = make_loop_ctx()
    agent = Agent.__new__(Agent)
    agent.context = ctx
    agent.logger = FakeLogger()
    agent.processing_lock = FakeLock()
    agent.honorific = "ご主人様"
    agent.agent_name = "柚月"
    agent.vital_manager = None
    agent.salia = None
    agent.memory = None
    agent.scheduler = None
    agent.llm = None
    calls = []

    async def fake_call(messages, **kw):
        calls.append(messages)
        return behaviors[min(len(calls), len(behaviors)) - 1]

    async def noop(*a, **k):
        pass

    async def maybe_fire(user_message, msg_type):
        return user_message, False

    agent._call_llm_with_interrupt = fake_call
    agent._update_debug_context = noop
    agent._compress_if_needed = noop
    agent._maybe_fire_user_flashback = maybe_fire
    agent._record_picture_thought = lambda text: None
    agent._read_salia_flag = lambda name: record_check and name == "record_check"
    agent._load_record_check_prompt = lambda: PROMPT
    return agent, ctx, calls


async def fake_execute(memory, name, args, **kw):
    return "(done)"


def run_turn(agent, text, msg_type="user", is_background=False):
    orig = agent_mod.execute_tool
    agent_mod.execute_tool = fake_execute
    try:
        return asyncio.run(agent.process_message(text, is_background=is_background, msg_type=msg_type))
    finally:
        agent_mod.execute_tool = orig


print("[4] 道具を使ったターン: 内省のステップを挟まず、印を立てる")
reset_mark()
agent, ctx, calls = make_agent([tool_resp("nhk_news"), text_resp("ニュースを読みました。")])
result = run_turn(agent, "[街] 誰かが話しかけてきました", msg_type="city_event", is_background=True)
check("LLM は2回だけ（道具→返事。内省のステップが無い）", len(calls) == 2, str(len(calls)))
check("返事はそのまま返る", result == "ニュースを読みました。", repr(result))
check("ターンの中に記録判定の知らせは積まれない",
      not any("<system_notice>" in str(m.get("content")) for m in ctx.conversation_history))
check("印が立つ", record_check_mark.is_set() is True)

print("[5] 印が立っている Moonbeat: 問いかけが載り、終わったら下ろす")
agent, ctx, calls = make_agent([text_resp("夕方はのんびりします。")])
run_turn(agent, PULSE + TIPS, msg_type="moonbeat", is_background=True)
first_user = ctx.conversation_history[0]["content"]
check("Moonbeat の1通に問いかけが載る", f"<system_notice>\n{PROMPT}\n</system_notice>" in first_user, first_user)
check("問いかけは tips より前", first_user.find("<system_notice>") < first_user.find("<tips>"))
check("LLM は1回（Moonbeat の返事だけ）", len(calls) == 1, str(len(calls)))
check("Raw ログに record_check を残す", ("system_notice", "record_check") in agent.logger.events,
      str(agent.logger.events))
check("道具を使わなかったので印は下りる", record_check_mark.is_set() is False)

print("[6] 印が立っていない Moonbeat には載らない")
agent, ctx, calls = make_agent([text_resp("静かな夜。")])
run_turn(agent, PULSE, msg_type="moonbeat", is_background=True)
check("問いかけは載らない", "<system_notice>" not in ctx.conversation_history[0]["content"])

print("[7] 問いかけの Moonbeat でまた道具を使って書かなかった: 下ろしてから立て直す")
record_check_mark.set_mark()
agent, ctx, calls = make_agent([tool_resp("misskey_satellite"), text_resp("投稿しました。")])
run_turn(agent, PULSE, msg_type="moonbeat", is_background=True)
check("問いかけは載った", PROMPT in ctx.conversation_history[0]["content"])
check("印は立ったまま（次の Moonbeat にまた出る）", record_check_mark.is_set() is True)

print("[8] 雑記帳を使ったら下ろす・立てない")
record_check_mark.set_mark()
agent, ctx, calls = make_agent([tool_resp("note_quill", {"body": "メモ"}), text_resp("書きました。")])
run_turn(agent, "[街] 出来事", msg_type="city_event", is_background=True)
check("印は下りる", record_check_mark.is_set() is False)

record_check_mark.set_mark()
agent, ctx, calls = make_agent([tool_resp("add_preference", {"item": "x"}), text_resp("考え中。")])
run_turn(agent, "[街] 出来事", msg_type="city_event", is_background=True)
check("add_preference の1回目（confirmed なし）は記録に数えない → 印は立ったまま",
      record_check_mark.is_set() is True)

agent, ctx, calls = make_agent([tool_resp("add_preference", {"item": "x", "confirmed": True}),
                                text_resp("書きました。")])
run_turn(agent, "[街] 出来事", msg_type="city_event", is_background=True)
check("add_preference の confirmed:true で下りる", record_check_mark.is_set() is False)

print("[9] 立てないとき")
reset_mark()
agent, ctx, calls = make_agent([tool_resp("life_action", {"action": "eat"}), text_resp("ごちそうさま。")])
run_turn(agent, "[街] 出来事", msg_type="city_event", is_background=True)
check("生活行動をしたターンは立てない", record_check_mark.is_set() is False)

agent, ctx, calls = make_agent([text_resp("こんにちは。")])
run_turn(agent, "こんにちは")
check("道具を使わないターンは立てない", record_check_mark.is_set() is False)

agent, ctx, calls = make_agent([tool_resp("nhk_news"), text_resp("読みました。")], record_check=False)
run_turn(agent, "[街] 出来事", msg_type="city_event", is_background=True)
check("設定で記録判定を止めていれば立てない", record_check_mark.is_set() is False)

record_check_mark.set_mark()
agent, ctx, calls = make_agent([text_resp("夕方。")], record_check=False)
run_turn(agent, PULSE, msg_type="moonbeat", is_background=True)
check("設定で止めていれば、立っていても Moonbeat に載せない",
      "<system_notice>" not in ctx.conversation_history[0]["content"])
reset_mark()

print("[10] 再起動しても印は残る（ファイルから読み直す）")
record_check_mark.set_mark()
import importlib  # noqa: E402
fresh = importlib.reload(record_check_mark)
fresh._path = lambda: _MARK_PATH
check("読み込み直したモジュールからも立って見える", fresh.is_set() is True)
reset_mark()

print("[11] 雑記帳: 断られた直後の書き直しは通す・書けた後の2回目は止める（2026-11-29 18:42）")
_quill_results = []


async def _quill_execute(memory, name, args, **kw):
    a = args.get("args") or {}
    _quill_results.append(a)
    if not a.get("title"):
        return "[note_quill] status: error\ntitleとbodyは両方必要です。"
    return "[note_quill] status: success\n書き込みました: " + a["title"]


agent, ctx, calls = make_agent([tool_resp("note_quill", {"body": "本文"}),
                                tool_resp("note_quill", {"title": "題", "body": "本文"}),
                                tool_resp("note_quill", {"title": "題2", "body": "本文"}),
                                text_resp("書きました。")])
_orig_fake = fake_execute
fake_execute = _quill_execute
try:
    run_turn(agent, "[街] 出来事", msg_type="city_event", is_background=True)
finally:
    fake_execute = _orig_fake
check("断られた1回目と、書き直しの2回目は道具まで届く",
      [a.get("title") for a in _quill_results] == [None, "題"], repr(_quill_results))
check("書けた後の3回目は止まる（連投防止はそのまま）",
      any("さっき書いた分がもう入っています" in str(m.get("content")) for m in ctx.conversation_history))

print()
print(f"{PASSED} passed, {len(FAILED)} failed")
if FAILED:
    for n in FAILED:
        print(f"  - {n}")
    sys.exit(1)
