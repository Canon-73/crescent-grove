# -*- coding: utf-8 -*-
"""
API が画像を受け付けなかったときの立ち直り（core/llm.py の ImageRejectedError・
ContextBuilder.replace_rejected_images・Agent._call_llm_recovering_images）のテスト。pytest 不要。

背景: 壊れた画像（途中で切れた PNG・中身が画像でない等）が会話履歴に入ると DeepSeek は 400 で弾く。
残したままだと次の呼び出しでも同じ画像で弾かれ、柚月の会話が止まり続けていた
（see_image・サテライト経由の画像はターンの巻き戻し対象外だったため）。

実行: venv\\Scripts\\python.exe tests\\test_image_rejected.py
ネットワークに出ない（API クライアントは差し替える）。サーバにも柚月の workspace にも触らない。
"""
import asyncio
import copy
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

from core.i18n import init_i18n  # noqa: E402
init_i18n({"language": "ja"})

from core.llm import OpenAICompatibleProvider, ImageRejectedError, _as_image_rejected  # noqa: E402
from core.context import ContextBuilder  # noqa: E402
from core.agent import Agent  # noqa: E402
from core.i18n import t  # noqa: E402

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


class FakeBadRequest(Exception):
    """openai.BadRequestError の代わり（str と status_code だけ使う）。"""

    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status_code = status


# 2026-09-12 に openai ライブラリ経由で deepseek-flash から実際に返ってきた str(e)
MSG_UNSUPPORTED = ("Error code: 400 - {'error': {'message': '.messages[3].image[0]: You have uploaded an "
                   "unsupported image. Please make sure your image is valid and has one of the following "
                   "formats: webp, png, jpeg, and gif.', 'type': 'invalid_request_error', 'param': None, "
                   "'code': 'invalid_request_error'}}")
MSG_BAD_BASE64 = ("Error code: 400 - {'error': {'message': '.messages[3]: Invalid base64 data', "
                  "'type': 'invalid_request_error', 'param': None, 'code': 'invalid_request_error'}}")
MSG_MODEL_GONE = ("Error code: 400 - {'error': {'message': 'The supported API model names are deepseek-flash, "
                  "but you passed m.', 'type': 'invalid_request_error'}}")


print("[1] エラー文言の読み取り（実測した文言）")
r = _as_image_rejected(FakeBadRequest(MSG_UNSUPPORTED))
check("unsupported image は番号つきで読める", r is not None and (r.message_index, r.image_index) == (3, 0),
      str(r and (r.message_index, r.image_index)))
r = _as_image_rejected(FakeBadRequest(MSG_UNSUPPORTED.replace("messages[3].image[0]", "messages[12].image[5]")))
check("2桁の番号も読める", r is not None and (r.message_index, r.image_index) == (12, 5))
r = _as_image_rejected(FakeBadRequest(MSG_BAD_BASE64))
check("Invalid base64 はメッセージ番号だけ", r is not None and (r.message_index, r.image_index) == (3, None))
check("元の例外を持っている", r.original.__class__ is FakeBadRequest and str(r) == MSG_BAD_BASE64)
check("status_code が無い例外でも文言で読める", _as_image_rejected(Exception(MSG_UNSUPPORTED)) is not None)
check("モデル廃止の 400 は対象外", _as_image_rejected(FakeBadRequest(MSG_MODEL_GONE)) is None)
check("429 は同じ文言でも対象外", _as_image_rejected(FakeBadRequest(MSG_UNSUPPORTED, status=429)) is None)
check("無関係なエラーは対象外", _as_image_rejected(FakeBadRequest("Error code: 400 - context too long")) is None)


print("[2] プロバイダは画像エラーを退避・再試行せず、そのまま呼び出し側へ渡す")


class FakeCompletions:
    """呼ばれるたびに excs を順に投げる（尽きたら最後のものを投げ続ける）。"""

    def __init__(self, *excs):
        self.excs = list(excs)
        self.calls = []

    async def create(self, **kw):
        self.calls.append(kw)
        raise self.excs[min(len(self.calls), len(self.excs)) - 1]


def make_provider(*excs, fallback="fb"):
    p = OpenAICompatibleProvider(api_key="dummy", base_url="http://127.0.0.1:9/v1", model="m",
                                 provider="deepseek", thinking="off", fallback_model=fallback)
    comp = FakeCompletions(*excs)
    p.client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=comp))
    return p, comp


async def expect_raise(coro):
    try:
        await coro
    except Exception as e:  # noqa: BLE001
        return e
    return None


msgs = [{"role": "user", "content": "x"}]
p, comp = make_provider(FakeBadRequest(MSG_UNSUPPORTED))
e = asyncio.run(expect_raise(p.chat(msgs)))
check("chat は ImageRejectedError", isinstance(e, ImageRejectedError), repr(e))
check("chat は1回しか叩かない（退避先へ行かない）", len(comp.calls) == 1 and p._fallback_until == 0.0,
      str(len(comp.calls)))

p, comp = make_provider(FakeBadRequest(MSG_UNSUPPORTED))
e = asyncio.run(expect_raise(p.chat_streamed(msgs)))
check("chat_streamed も ImageRejectedError", isinstance(e, ImageRejectedError), repr(e))
check("chat_streamed は送り方を変えて叩き直さない", len(comp.calls) == 1, str(len(comp.calls)))

p, comp = make_provider(FakeBadRequest("Error code: 400 - stream_options is not supported"),
                        FakeBadRequest(MSG_UNSUPPORTED))
e = asyncio.run(expect_raise(p.chat_streamed(msgs)))
check("別のエラーで stream_options を外した再試行で画像エラーが出ても、chat() へ切り替えずに渡す",
      isinstance(e, ImageRejectedError) and len(comp.calls) == 2
      and "stream_options" in comp.calls[0] and "stream_options" not in comp.calls[1],
      f"{repr(e)} calls={len(comp.calls)}")

p, comp = make_provider(FakeBadRequest(MSG_UNSUPPORTED), fallback="")
e = asyncio.run(expect_raise(p.chat(msgs)))
check("退避先が無い設定でも ImageRejectedError", isinstance(e, ImageRejectedError), repr(e))

p, comp = make_provider(FakeBadRequest(MSG_MODEL_GONE))
e = asyncio.run(expect_raise(p.chat(msgs)))
check("モデル廃止は従来どおり退避先で叩き直す",
      len(comp.calls) == 2 and comp.calls[1]["model"] == "fb" and not isinstance(e, ImageRejectedError),
      f"{len(comp.calls)} {repr(e)}")

p, comp = make_provider(FakeBadRequest("Error code: 429 - rate limit", status=429))
e = asyncio.run(expect_raise(p.chat(msgs)))
check("レート制限は従来どおりそのまま", isinstance(e, FakeBadRequest) and len(comp.calls) == 1)


print("[3] 履歴の差し替え（ContextBuilder.replace_rejected_images）")
NOTE = t("ctx_image_rejected_note")
GOOD = "data:image/jpeg;base64,R09PRA=="
BAD = "data:image/png;base64,QkFEQkFE"
BAD_B64 = "data:image/png;base64,@@@@"


def make_ctx(history, keep=24):
    ctx = ContextBuilder.__new__(ContextBuilder)
    ctx.system_top = "TOP"
    ctx.system_memories = "MEM"
    ctx.system_bottom = ""
    ctx._summary_view = ""
    ctx.summary_layer1 = ""
    ctx.summary_layer2 = ""
    ctx._pending_prefill = ""
    ctx._pending_vital_prompt = ""
    ctx.conversation_history = history
    ctx.keep_recent_images = keep
    ctx.tools_tokens = 0
    ctx.max_tokens = 1_000_000
    return ctx


def img(url):
    return {"type": "image_url", "image_url": {"url": url}}


def msg(head, *urls):
    return {"role": "user", "content": [{"type": "text", "text": head}] + [img(u) for u in urls]}


def image_urls(history):
    return [p["image_url"]["url"] for m in history if isinstance(m.get("content"), list)
            for p in m["content"] if isinstance(p, dict) and p.get("type") == "image_url"]


def sent_index(sent, head):
    for i, m in enumerate(sent):
        c = m.get("content")
        if isinstance(c, list) and c and c[0].get("text") == head:
            return i
    return -1


check("文言が辞書にある", NOTE and not NOTE.startswith("{{t:"), NOTE[:40])
check("文言が柚月を責めない・行動を止める語を含まない",
      "せいではありません" in NOTE and not any(w in NOTE for w in ("制限", "上限", "超過", "注意", "控え", "不正", "危険")))
check("同じファイルを開き直すよう促さない（また失敗するため）", "開き直" not in NOTE)

hist = [{"role": "user", "content": "こんにちは"},
        {"role": "assistant", "content": "こんにちは"},
        msg("[see_image結果] a", GOOD, BAD),
        {"role": "assistant", "content": "見ました"}]
ctx = make_ctx(hist)
sent = ctx.build_messages()
before_sent = copy.deepcopy(sent)
mi = sent_index(sent, "[see_image結果] a")
n = ctx.replace_rejected_images(sent, mi, 1)
check("画像番号どおり2枚目だけ差し替わる", n == 1 and image_urls(ctx.conversation_history) == [GOOD],
      f"{n} {image_urls(ctx.conversation_history)}")
new_content = ctx.conversation_history[2]["content"]
check("位置はそのまま・出所の一行も残る",
      len(new_content) == 3 and new_content[0]["text"] == "[see_image結果] a" and new_content[2]["text"] == NOTE)
check("送った messages は書き換えない", sent == before_sent)
check("件数は変わらない", len(ctx.conversation_history) == 4)

print("[3b] 送信用コピーで古い画像がプレースホルダになっていても、正しい画像を指す")
hist = [msg("[see_image結果] old", GOOD), msg("[see_image結果] new", BAD)]
ctx = make_ctx(hist, keep=1)
sent = ctx.build_messages()
mi = sent_index(sent, "[see_image結果] new")
n = ctx.replace_rejected_images(sent, mi, 0)
check("new の画像だけ差し替わり、old は履歴に残る", n == 1 and image_urls(ctx.conversation_history) == [GOOD],
      f"{n} {image_urls(ctx.conversation_history)}")

print("[3c] 壊れた画像を特定できたときは、同じ中身が履歴に何度出ていても全部差し替える")
hist = [msg("[see_image結果] 1", BAD), msg("[see_image結果] 2", GOOD), msg("[see_image結果] 3", BAD)]
ctx = make_ctx(hist)
sent = ctx.build_messages()
n = ctx.replace_rejected_images(sent, sent_index(sent, "[see_image結果] 3"), 0)
check("2枚とも差し替わる", n == 2 and image_urls(ctx.conversation_history) == [GOOD], str(n))

print("[3d] Invalid base64（画像番号なし）は base64 として読めない画像を探す")
hist = [msg("[see_image結果] b", GOOD, BAD_B64)]
ctx = make_ctx(hist)
sent = ctx.build_messages()
n = ctx.replace_rejected_images(sent, sent_index(sent, "[see_image結果] b"), None)
check("読めない方だけ差し替わる", n == 1 and image_urls(ctx.conversation_history) == [GOOD],
      f"{n} {image_urls(ctx.conversation_history)}")

print("[3e] 原因を特定できないときは、その1通だけを諦め、他のメッセージの同じ画像には触らない")
hist = [msg("[see_image結果] 前", GOOD),
        {"role": "assistant", "content": "前の絵を見ました"},
        msg("[see_image結果] c", GOOD, BAD)]
ctx = make_ctx(hist)
sent = ctx.build_messages()
n = ctx.replace_rejected_images(sent, sent_index(sent, "[see_image結果] c"), None)
check("その1通の画像2枚だけが差し替わる", n == 2, str(n))
check("前のメッセージの同じ中身の画像は残る",
      image_urls(ctx.conversation_history) == [GOOD]
      and ctx.conversation_history[0]["content"][1]["type"] == "image_url",
      str(image_urls(ctx.conversation_history)))
hist = [msg("[see_image結果] old", GOOD), msg("[see_image結果] new", GOOD, BAD)]
ctx = make_ctx(hist, keep=2)  # 送信用コピーでは old の画像がプレースホルダになる
sent = ctx.build_messages()
n = ctx.replace_rejected_images(sent, sent_index(sent, "[see_image結果] new"), None)
check("送信用コピーと履歴で画像の並びが違っても、正しい1通を指す",
      n == 2 and ctx.conversation_history[0]["content"][1]["type"] == "image_url"
      and all(p.get("type") == "text" for p in ctx.conversation_history[1]["content"]),
      f"{n} {ctx.conversation_history}")

print("[3f] 指す先がおかしければ何もしない")
hist = [msg("[see_image結果] d", GOOD)]
ctx = make_ctx(hist)
sent = ctx.build_messages()
check("範囲外のメッセージ番号", ctx.replace_rejected_images(sent, 999, 0) == 0)
check("文字列のメッセージ（system）", ctx.replace_rejected_images(sent, 0, 0) == 0)
check("範囲外の画像番号", ctx.replace_rejected_images(sent, sent_index(sent, "[see_image結果] d"), 5) == 0)
check("履歴は元のまま", image_urls(ctx.conversation_history) == [GOOD])


print("[4] 送り直し（Agent._call_llm_recovering_images）")


class FakeCtx:
    def __init__(self, replace_results):
        self.replace_results = list(replace_results)
        self.replace_calls = []
        self.saved = 0
        self.built = 0

    def replace_rejected_images(self, messages, mi, ii):
        self.replace_calls.append((messages, mi, ii))
        return self.replace_results.pop(0) if self.replace_results else 0

    def save_state(self):
        self.saved += 1

    def build_messages(self):
        self.built += 1
        return [{"role": "user", "content": f"rebuilt-{self.built}"}]


def make_agent(ctx, behaviors):
    """behaviors: 呼ばれるたびに順に使う。例外なら投げ、それ以外は返す。"""
    agent = Agent.__new__(Agent)
    agent.context = ctx
    agent.logger = None
    calls = []

    async def fake_call(messages, **kw):
        calls.append(messages)
        b = behaviors[min(len(calls), len(behaviors)) - 1]
        if isinstance(b, BaseException):
            raise b
        return b

    async def fake_debug(messages, is_input=False):
        pass

    agent._call_llm_with_interrupt = fake_call
    agent._update_debug_context = fake_debug
    return agent, calls


def rejected():
    return ImageRejectedError(3, 0, FakeBadRequest(MSG_UNSUPPORTED))


orig = [{"role": "user", "content": "orig"}]
ctx = FakeCtx([1])
agent, calls = make_agent(ctx, [rejected(), "RESPONSE"])
resp, used = asyncio.run(agent._call_llm_recovering_images(orig))
check("差し替えて送り直し、応答が返る", resp == "RESPONSE" and len(calls) == 2, f"{resp} {len(calls)}")
check("2回目は組み立て直した messages で送る", calls[1] == [{"role": "user", "content": "rebuilt-1"}] and used is calls[1])
check("差し替えは送った messages と番号で呼ぶ", ctx.replace_calls[0][0] is orig and ctx.replace_calls[0][1:] == (3, 0))
check("送り直しの途中では保存しない（巻き戻しと保存済みの側が食い違わないように）", ctx.saved == 0, str(ctx.saved))

ctx = FakeCtx([0])
agent, calls = make_agent(ctx, [rejected()])
e = asyncio.run(expect_raise(agent._call_llm_recovering_images(orig)))
check("差し替える場所が無ければ元の例外を投げる（従来どおり）",
      isinstance(e, FakeBadRequest) and len(calls) == 1 and ctx.saved == 0, repr(e))

ctx = FakeCtx([1] * 20)
agent, calls = make_agent(ctx, [rejected()])
e = asyncio.run(expect_raise(agent._call_llm_recovering_images(orig)))
check("直しても弾かれ続けるなら9回で諦めて元の例外を投げる（無限に回らない）",
      isinstance(e, FakeBadRequest) and len(calls) == 9, f"{len(calls)} {repr(e)}")
check("最後の回も差し替えは済ませてから投げ、途中で保存はしない",
      len(ctx.replace_calls) == 9 and ctx.saved == 0, f"{len(ctx.replace_calls)} saved={ctx.saved}")

ctx = FakeCtx([1])
agent, calls = make_agent(ctx, [FakeBadRequest("Error code: 500 - server")])
e = asyncio.run(expect_raise(agent._call_llm_recovering_images(orig)))
check("画像以外のエラーは触らずそのまま", isinstance(e, FakeBadRequest) and len(calls) == 1 and not ctx.replace_calls)

ctx = FakeCtx([])
agent, calls = make_agent(ctx, [None])
resp, used = asyncio.run(agent._call_llm_recovering_images(orig))
check("中断（None）はそのまま返す", resp is None and used is orig)


print(f"\n{PASSED} passed, {len(FAILED)} failed")
if FAILED:
    print("failed:", FAILED)
    sys.exit(1)
