# -*- coding: utf-8 -*-
"""
ダッシュボードの「いま何をしているか」表示（core/activity.py と core/llm.py の観測口）のテスト。pytest 不要。

背景: 2026-11-07、DeepSeek の障害で 500 が返り、送り直しの返事待ちのまま十数分なにも表示されなかった。
待っているのか固まったのか画面から区別できなかったので、段階（返事待ち・話している・道具・送り直し）と
ターンの終わりを流すようにした。

確かめること:
  - ターンの出入り・段階の切り替え・ターン終了の知らせ（種類・成否・送り直し回数）
  - 本物の openai ライブラリ＋httpx（通信は MockTransport で差し替え）で、500 → SDK の送り直し → ストリーム、
    の流れが send / http_status / retry / first_token / received として観測口に届くこと
  - 観測口を付けていない呼び出し（Salia 等）は何も知らせないこと
  - openai / httpx の INFO ログを拾うために段階を下げても、画面やファイルへの出力は増えないこと
  - Agent.process_message が例外で抜けても必ずターン終了を知らせること
  - 裏の処理（Salia の振り返り）を数えること

実行: venv\\Scripts\\python.exe tests\\test_activity.py
ネットワークに出ない。サーバにも柚月の workspace / logs にも触らない（作業ディレクトリは一時フォルダ）。
"""
import asyncio
import io
import json
import logging
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8")
os.environ["CG_TEST_LOG"] = "1"   # tlog をサーバのコンソールログと分ける

from core.i18n import init_i18n  # noqa: E402
init_i18n({"language": "ja"})

import httpx  # noqa: E402
from openai import AsyncOpenAI  # noqa: E402
from core import activity  # noqa: E402
from core.llm import OpenAICompatibleProvider, set_call_observer, reset_call_observer  # noqa: E402
from core.agent import Agent  # noqa: E402

# 相対パスで書くログ（logs/llm_usage.log 等）が本物に混ざらないよう、作業ディレクトリを一時フォルダへ
_tmp = tempfile.mkdtemp(prefix="cg_test_activity_")
os.chdir(_tmp)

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


# 送った知らせを横取りして溜める（本物の broadcast には行かせない）
emitted = []
activity._emit = lambda turn_ended=None: emitted.append(activity.snapshot(turn_ended))


print("■ 状態の切り替え")
activity._reset_for_tests(); emitted.clear()
activity.set_phase(activity.TOOL, label="x")
check("ターンの外の段階変更は無視する（フラッシュバック等のターン外の呼び出しを数えない）",
      not emitted and activity.snapshot()["phase"] == activity.IDLE)

activity.turn_begin("moonbeat")
s = emitted[-1]
check("ターン開始で返事待ち・種類つき", s["phase"] == "waiting" and s["kind"] == "moonbeat", s)
activity.llm_observer("send", {})
activity.llm_observer("http_status", {"status": 500, "reason": "Internal Server Error"})
activity.llm_observer("retry", {"wait": 0.83})
s = emitted[-1]
check("500 の後の送り直しは回数と理由と待ち秒を持つ",
      s["retries"] == 1 and s["last_error"] == "500 Internal Server Error" and s["retry_wait"] == 0.8, s)
activity.llm_observer("retry", {"wait": 1.7})
s = emitted[-1]
check("応答コード無しの送り直しは時間切れ扱い（返事が来ないまま切れた）",
      s["retries"] == 2 and s["last_error"] == "timeout", s)
activity.llm_observer("send", {})
check("同じ呼び出しの中で送り直しても回数は消えない", activity.snapshot()["retries"] == 2)
activity.llm_observer("first_token", {})
check("最初の文字で『話しています』", emitted[-1]["phase"] == "streaming")
activity.llm_observer("received", {})
check("受け取り終えたら『次の段取り』", emitted[-1]["phase"] == "working")
activity.set_phase(activity.TOOL, label="garden")
check("道具の名前が載る", emitted[-1]["phase"] == "tool" and emitted[-1]["label"] == "garden")
activity.set_phase(activity.WAITING)
check("次の LLM 呼び出しでは送り直し回数を数え直す",
      emitted[-1]["retries"] == 0 and emitted[-1]["last_error"] is None, emitted[-1])
activity.llm_observer("retry", {"error": "500 InternalServerError"})
activity.turn_end(ok=True)
s = emitted[-1]
te = s.get("turn_ended") or {}
check("ターン終了は待機中に戻り、種類・成否・送り直し回数を添える",
      s["phase"] == "idle" and te.get("kind") == "moonbeat" and te.get("ok") is True and te.get("retries") == 1, s)
check("ターン終了の後は時間が空になる", s["turn_elapsed_ms"] is None)
seqs = [e["seq"] for e in emitted]
check("通し番号は増え続ける（画面が追い越しを捨てられる）", seqs == sorted(seqs) and len(set(seqs)) == len(seqs))


print("■ 裏の処理")
activity._reset_for_tests(); emitted.clear()


async def _bg():
    gate = asyncio.Event()

    async def work():
        await gate.wait()
        return 42

    task = asyncio.ensure_future(activity.background("salia", work()))
    await asyncio.sleep(0)
    during = activity.snapshot()["background"]
    gate.set()
    r = await task
    return during, r, activity.snapshot()["background"]

during, r, after = asyncio.run(_bg())
check("走っている間は background に載り、終われば消える", during == ["salia"] and after == [] and r == 42,
      f"{during} {after}")


async def _bg_fail():
    async def boom():
        raise ValueError("x")
    try:
        await activity.background("salia", boom())
    except ValueError:
        pass
    return activity.snapshot()["background"]

check("裏の処理が例外で終わっても数えたままにしない", asyncio.run(_bg_fail()) == [])


print("■ Agent.process_message の出入り")
activity._reset_for_tests(); emitted.clear()


class FakeAgent:
    def __init__(self, fail):
        self.fail = fail
        self.released = 0

    async def _process_message_impl(self, *a, **kw):
        if self.fail:
            raise RuntimeError("boom")
        return "ok"

    def _release_ears(self, why):
        self.released += 1


fa = FakeAgent(fail=False)
r = asyncio.run(Agent.process_message(fa, "hi", msg_type="city_event"))
check("普通に終わればターン終了 ok=True・種類は msg_type",
      r == "ok" and emitted[0]["kind"] == "city_event" and emitted[-1]["turn_ended"]["ok"] is True)
emitted.clear()
fa = FakeAgent(fail=True)
try:
    asyncio.run(Agent.process_message(fa, "hi"))
    raised = False
except RuntimeError:
    raised = True
check("例外で抜けてもターン終了を知らせる（ok=False）・例外はそのまま上へ",
      raised and emitted[-1]["turn_ended"]["ok"] is False and emitted[0]["kind"] == "user"
      and activity.snapshot()["phase"] == "idle" and fa.released == 1)


print("■ 本物の openai ライブラリで観測口を確かめる（通信は差し替え）")


def sse(chunks):
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return body.encode("utf-8")


def chunk(content=None, finish=None):
    return {"id": "c1", "object": "chat.completion.chunk", "created": 0, "model": "m",
            "choices": [{"index": 0, "delta": ({"content": content} if content else {}),
                         "finish_reason": finish}]}


def make_provider(responses):
    """responses: 順に返す (status, body) の列。"""
    calls = {"n": 0}

    def handler(request):
        i = min(calls["n"], len(responses) - 1)
        calls["n"] += 1
        status, body = responses[i]
        headers = {"content-type": "text/event-stream"} if status == 200 else {"content-type": "application/json"}
        return httpx.Response(status, content=body, headers=headers)

    p = OpenAICompatibleProvider(api_key="k", base_url="https://example.invalid/v1", model="m", provider="deepseek")
    p.client = AsyncOpenAI(api_key="k", base_url="https://example.invalid/v1", max_retries=2,
                           http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return p, calls


ERR500 = json.dumps({"error": {"message": "Internal Server Error", "type": "internal_error"}}).encode()
OK = sse([chunk("こん"), chunk("にちは"), chunk(finish="stop")])

# openai / httpx のログがどこかへ出てしまわないかを見る（root に手持ちのハンドラを付けておく）
root_buf = io.StringIO()
root_handler = logging.StreamHandler(root_buf)
logging.getLogger().addHandler(root_handler)

events = []
p, calls = make_provider([(500, ERR500), (200, OK)])


async def run_observed():
    token = set_call_observer(lambda ev, info: events.append((ev, info)))
    try:
        # Agent と同じく、観測口を付けてから Task を作る（Task は作った時点の文脈を引き継ぐ）
        task = asyncio.create_task(p.chat_streamed([{"role": "user", "content": "hi"}]))
    finally:
        reset_call_observer(token)
    return await task

resp = asyncio.run(run_observed())
names = [e for e, _ in events]
check("応答の本文はふだんどおり", resp.content == "こんにちは", repr(resp.content))
check("API には2回送った（500 の後に SDK が送り直した）", calls["n"] == 2, calls)
check("send → http_status 500 → retry → http_status 200 → first_token → received の順",
      names == ["send", "http_status", "retry", "http_status", "first_token", "received"], names)
statuses = [i.get("status") for e, i in events if e == "http_status"]
waits = [i.get("wait") for e, i in events if e == "retry"]
check("応答コードと待ち秒が取れている", statuses == [500, 200] and all(isinstance(w, float) for w in waits),
      f"{statuses} {waits}")

events.clear()
p2, calls2 = make_provider([(200, OK)])
resp2 = asyncio.run(p2.chat_streamed([{"role": "user", "content": "hi"}]))
check("観測口を付けていない呼び出し（Salia 等）は何も知らせない", resp2.content == "こんにちは" and events == [], events)

logging.getLogger().removeHandler(root_handler)
check("openai / httpx の INFO はどこにも出ていない（拾うだけで出力は今までどおり）",
      "HTTP Request" not in root_buf.getvalue() and "Retrying" not in root_buf.getvalue(), root_buf.getvalue()[:200])


print(f"\n{PASSED} passed, {len(FAILED)} failed")
if FAILED:
    print("failed:", FAILED)
    sys.exit(1)
