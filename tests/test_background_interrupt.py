# -*- coding: utf-8 -*-
"""
裏の処理（Moonbeat・通知）の途中でご主人様の発言が届いたときの終わり方のテスト。pytest 不要。

背景（2026-09-14）: AI Lounge の通知が届いた直後にカノンがチャットを送ると、
「【処理中断】ご主人様がお呼びのため、現在のバックグラウンドタスクを中断しました。」が
柚月の発言として履歴に残っていた。仕組みの都合の文を柚月の口に入れる形だったのでやめ、
履歴には何も足さず静かに終わる（agent.py の _stopped_by_owner）。
LLM 呼び出しの途中で止まった場合は CancelledError が上まで飛んで通知の ack が付かず、
同じ通知が30分後にもう一度届いていた。これも同じ終わり方に揃える。

実行: venv\\Scripts\\python.exe tests\\test_background_interrupt.py
ネットワークに出ない（LLM は差し替える）。サーバにも柚月の workspace にも触らない。
"""
import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

from core.i18n import init_i18n, t  # noqa: E402
init_i18n({"language": "ja"})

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


class FakeLock:
    def __init__(self):
        self.interrupt_flag = False


class FakeLogger:
    def __init__(self):
        self.events = []

    def log_full_event(self, event_type, data):
        self.events.append((event_type, data))

    def log_assistant_message(self, text, **_kw):
        self.events.append(("assistant_message", {"content": text}))

    def log_user_message(self, text, **_kw):
        # agent.py は msg_type= も渡す（2026-09-15 以降）。中身は見ないので受け流す
        self.events.append(("user_message", {"content": text}))


def make_ctx():
    """会話履歴だけ持つ ContextBuilder（ファイルも天気も触らない）。"""
    ctx = ContextBuilder.__new__(ContextBuilder)
    ctx.conversation_history = []
    ctx._pending_prefill = ""
    ctx._pending_vital_prompt = ""
    ctx._pending_system_notice = ""
    ctx.config = {"llm": {"streaming": False}}
    ctx.save_state = lambda: None
    ctx.build_messages = lambda: list(ctx.conversation_history)
    # 送る直前の緊急判定（2026-09-19）はトークンを数えるので、ここでは「要らない」と答える
    ctx.needs_emergency_compression = lambda: False

    def add_user_message(content, image=None, msg_type="user", images=None, files=None):
        # 本物の add_user_message の骨組みだけ（ヘッダ・通知・本文）
        parts = ["[SYSTEM]"] + ctx._build_pending_notice_parts() + [f"<{msg_type}>\n{content}\n</{msg_type}>"]
        ctx.conversation_history.append({"role": "user", "content": "\n\n".join(parts)})
    ctx.add_user_message = add_user_message
    ctx.add_assistant_message = lambda text: ctx.conversation_history.append({"role": "assistant", "content": text})
    return ctx


def make_agent(ctx, lock, behaviors):
    """behaviors: LLM 呼び出しごとの振る舞い。"interrupt" なら中断フラグを立てて None を返す。"""
    agent = Agent.__new__(Agent)
    agent.context = ctx
    agent.logger = FakeLogger()
    agent.processing_lock = lock
    agent.honorific = "ご主人様"
    agent.vital_manager = None
    agent.salia = None
    calls = []

    async def fake_call(messages, **kw):
        calls.append(messages)
        b = behaviors[min(len(calls), len(behaviors)) - 1]
        if b == "interrupt":
            lock.interrupt_flag = False
            if not kw.get("is_background"):
                ctx.conversation_history.pop()
            return None
        return b

    async def noop(*a, **k):
        pass

    async def maybe_fire(user_message, msg_type):
        return user_message, False

    agent._call_llm_with_interrupt = fake_call
    agent._update_debug_context = noop
    agent._maybe_fire_user_flashback = maybe_fire
    agent._read_salia_flag = lambda name: False
    return agent, calls


def run(coro):
    return asyncio.run(coro)


async def process_bg(agent, text, intermediates):
    async def on_intermediate(s):
        intermediates.append(s)
    return await agent.process_message(text, is_background=True, msg_type="external",
                                       on_intermediate_text=on_intermediate)


print("[1] 文言")
NOTE = t("agent_interrupted_bg_note", honorific="ご主人様")
MARK = t("agent_interrupted_bg_marker", honorific="ご主人様")
check("辞書にある", not NOTE.startswith("{{t:") and not MARK.startswith("{{t:"))
check("添え書きは柚月を責めず・急かさない",
      "落ち度ではありません" in NOTE
      and not any(w in NOTE for w in ("中断", "制限", "上限", "注意", "控え", "すぐ", "早く", "必ず")))
# 旧キー agent_interrupted_bg は、再起動前の稼働中サーバ（古い agent.py がメモリに常駐）が
# まだ引くので辞書には残してある。再起動後に ja/en から消してよい。
_agent_src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                               "core", "agent.py"), encoding="utf-8").read()
check("agent.py はもう旧キー agent_interrupted_bg を引かない", 't("agent_interrupted_bg"' not in _agent_src)
check("agent.py は中断文を柚月の発言として積まない",
      "add_assistant_message(interrupt_msg)" not in _agent_src)


print("[2] LLM を呼ぶ前に止まった（今回の実例）: 履歴には何も足さない")
ctx = make_ctx()
lock = FakeLock()
lock.interrupt_flag = True  # 通知を積んだ直後にご主人様の発言が来た
agent, calls = make_agent(ctx, lock, ["unused"])
seen = []
result = run(process_bg(agent, "[AI Lounge] 新しい書き込みがあります。", seen))
check("戻り値は空（吹き出しを出さない）", result == "", repr(result))
check("LLM は呼ばれていない", len(calls) == 0)
check("履歴は通知1通だけ・柚月の発言は足されていない",
      len(ctx.conversation_history) == 1 and ctx.conversation_history[0]["role"] == "user",
      str(ctx.conversation_history))
check("フラグは消費されている", lock.interrupt_flag is False)
check("画面には ⏸ の目印だけ", seen == [MARK], str(seen))
check("ログには background_interrupted（tools_used=False）",
      ("background_interrupted", {"msg_type": "external", "tools_used": False}) in agent.logger.events
      and not any(e[0] == "assistant_message" for e in agent.logger.events), str(agent.logger.events))
check("次の本文に添え書きは載らない（作業は始まっていなかった）", ctx._pending_system_notice == "")

# 続けてご主人様の発言が届く
ctx.add_user_message("柚月はこの家を誇っていい。")
check("通知の直後にご主人様の発言が並ぶ（両方読める）",
      [m["role"] for m in ctx.conversation_history] == ["user", "user"]
      and "<system_notice>" not in ctx.conversation_history[1]["content"])


print("[3] LLM 呼び出しの途中で止まった: 例外を投げず、同じく静かに終わる")
ctx = make_ctx()
lock = FakeLock()
agent, calls = make_agent(ctx, lock, ["interrupt"])
seen = []
try:
    result = run(process_bg(agent, "[AI Lounge] 新しい書き込みがあります。", seen))
    err = None
except BaseException as e:  # noqa: BLE001
    result, err = None, e
check("例外にならない（呼び出し側で ack できる）", err is None, repr(err))
check("戻り値は空", result == "")
check("通知は履歴に残る", len(ctx.conversation_history) == 1 and ctx.conversation_history[0]["role"] == "user")
check("画面には ⏸ の目印", seen == [MARK], str(seen))


print("[4] ツールを動かした後で止まった: 次の本文に一言だけ添える")
import core.agent as agent_mod  # noqa: E402

ctx = make_ctx()
ctx.get_token_count = lambda: 0
ctx.max_tokens = 1_000_000
ctx.needs_compression = lambda: False
ctx.reload_memories = lambda: None
ctx.add_tool_call = lambda m: ctx.conversation_history.append(m)
ctx.add_tool_result = lambda tid, res, system_notice="": ctx.conversation_history.append(
    {"role": "tool", "tool_call_id": tid, "content": res})
lock = FakeLock()
# 1回目: ツール呼び出しを返す → 2回目: 中断（ツール結果まで積んだ後の周回頭で止まる）
tool_resp = types.SimpleNamespace(
    content="", reasoning_content=None, raw={"usage": {}},
    tool_calls=[types.SimpleNamespace(id="c1", name="read_file", arguments={"path": "x"})])
agent, calls = make_agent(ctx, lock, [tool_resp, "interrupt"])
agent.memory = None
agent.scheduler = None
agent.llm = None
agent.agent_name = "柚月"
agent.logger.log_tool_call = lambda *a: None
agent.logger.log_tool_result = lambda *a: None


async def fake_execute(memory, name, args, **kw):
    return "(read)"

_orig_execute = agent_mod.execute_tool
agent_mod.execute_tool = fake_execute
seen = []
try:
    result = run(process_bg(agent, "[AI Lounge] 新しい書き込みがあります。", seen))
finally:
    agent_mod.execute_tool = _orig_execute
check("戻り値は空", result == "")
check("LLM は2回（ツール呼び出し→中断）", len(calls) == 2, str(len(calls)))
check("履歴は 通知→ツール呼び出し→ツール結果 で終わり、柚月の『中断しました』は無い",
      [m["role"] for m in ctx.conversation_history] == ["user", "assistant", "tool"],
      str([m["role"] for m in ctx.conversation_history]))
check("添え書きが次の本文用に置かれている", ctx._pending_system_notice == NOTE, repr(ctx._pending_system_notice))
check("ログには tools_used=True",
      ("background_interrupted", {"msg_type": "external", "tools_used": True}) in agent.logger.events,
      str(agent.logger.events))

ctx.add_user_message("柚月はこの家を誇っていい。")
last = ctx.conversation_history[-1]["content"]
check("添え書きはご主人様の発言と同じ1通に載る（別の user 発言を足さない）",
      f"<system_notice>\n{NOTE}\n</system_notice>" in last and "<user>" in last, last)
check("添え書きは一度きり（消費される）", ctx._pending_system_notice == "")
ctx.add_user_message("二言目")
check("次の発言には載らない", "<system_notice>" not in ctx.conversation_history[-1]["content"])


print("[5] ユーザー会話の中断は従来どおり（巻き戻して定型文を返す）")
ctx = make_ctx()
lock = FakeLock()
lock.interrupt_flag = True
agent, calls = make_agent(ctx, lock, ["unused"])
result = run(agent.process_message("こんにちは", is_background=False))
check("定型文を返す", result == t("agent_interrupted"), repr(result))
check("履歴は巻き戻されて空", ctx.conversation_history == [], str(ctx.conversation_history))


print()
print(f"{PASSED} passed, {len(FAILED)} failed")
if FAILED:
    for n in FAILED:
        print(f"  - {n}")
    sys.exit(1)
