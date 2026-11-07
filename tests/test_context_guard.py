# -*- coding: utf-8 -*-
"""
コンテキストの関所と圧縮しきい値の見直し（docs/CONTEXT_GUARD_DESIGN.md）のテスト。pytest 不要。

  A. 上限は設定値（context.max_tokens）をそのまま窓として使う
  B. 3時: compression_threshold を超えていたら compression_target まで
  C. 送る前の関所（core/llm.py _check_context_budget）と、会話側の畳んで1回だけ送り直し
  D. ツール結果の切り詰めをトークン数でも確かめる
  E. 緊急: emergency_compression_threshold を超えたら emergency_compression_target まで
  F. 添付テキストファイルを workspace/received/ に保存し、中身は本文に入れない
  ＋ core/tokens.py の数えた結果の覚え書き

実行: venv\\Scripts\\python.exe tests\\test_context_guard.py
ネットワークに出ない（API クライアントは差し替える）。サーバにも柚月の workspace にも触らない
（ファイル保存は一時ディレクトリで確かめる）。
"""
import asyncio
import inspect
import os
import sys
import tempfile
import types
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

from core.i18n import init_i18n  # noqa: E402
init_i18n({"language": "ja"})

import core.tokens as tokens  # noqa: E402
from core.tokens import count_text_tokens, count_messages_tokens  # noqa: E402
from core.llm import (OpenAICompatibleProvider, ContextBudgetExceeded,  # noqa: E402
                      ImageRejectedError, _as_context_exceeded)
from core.context import ContextBuilder, save_received_text  # noqa: E402
from core.agent import (Agent, clip_tool_result, TOOL_RESULT_MIN_CHARS,  # noqa: E402
                        TOOL_RESULT_MAX_CHARS)
from core.i18n import t  # noqa: E402
import core.tools as tools_mod  # noqa: E402

# 切り詰めは全文を data/tool_spill に保管し、そのたびに古いものを掃除する。本物の保管場所
# （柚月が read_more で続きを読むためのもの）に書かない・消さないよう、最初の切り詰めより前に
# 一時ディレクトリへ差し替える（2026-09-19 Codex 指摘。差し替えが途中からで、本物に書いていた）
_real_spill_dir = Path(tools_mod._spill_dir())
_snap = lambda: (sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in _real_spill_dir.glob("*"))
                 if _real_spill_dir.exists() else [])
_real_spill_before = _snap()
_spill_tmp = tempfile.mkdtemp()
tools_mod._spill_dir = lambda: Path(_spill_tmp)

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


async def expect_raise(coro):
    try:
        await coro
    except Exception as e:  # noqa: BLE001
        return e
    return None


JA = "柚月は今日も街を歩いて、図書館で古い楽譜を見つけました。" * 40   # 日本語（約1.3字/トークン）
EN = "Yuzuki walked through the city and found an old score in the library. " * 40


# ---------------------------------------------------------------------------
print("[1] 数えた結果の覚え書き（core/tokens.py）")
tokens._COUNT_CACHE.clear()
tokens._COUNT_CACHE_CHARS = 0
first = count_text_tokens(JA)
second = count_text_tokens(JA)
check("同じ文字列は同じ数になる", first == second and first > 0, f"{first} {second}")
check("長い文字列は覚えておく", JA in tokens._COUNT_CACHE)
check("覚えた数は数え直した数と同じ", tokens._COUNT_CACHE[JA] == tokens._encode_len(JA))
check("短い文字列は覚えない（数え直しても速い）", count_text_tokens("こんにちは") > 0
      and "こんにちは" not in tokens._COUNT_CACHE)
saved_max = tokens._COUNT_CACHE_MAX_CHARS
tokens._COUNT_CACHE_MAX_CHARS = len(JA) + 10
count_text_tokens(EN)
check("覚えた量が増えすぎたら丸ごと忘れる（畳まれた文字列を抱え続けない）",
      JA not in tokens._COUNT_CACHE and EN in tokens._COUNT_CACHE)
tokens._COUNT_CACHE_MAX_CHARS = saved_max
check("空文字は 0", count_text_tokens("") == 0)


# ---------------------------------------------------------------------------
print("[2] 送信口の関所（core/llm.py）")


class FakeBadRequest(Exception):
    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status_code = status


class FakeCompletions:
    """behaviors を順に使う。例外なら投げ、それ以外は返す。"""

    def __init__(self, *behaviors):
        self.behaviors = list(behaviors)
        self.calls = []

    async def create(self, **kw):
        self.calls.append(kw)
        b = self.behaviors[min(len(self.calls), len(self.behaviors)) - 1]
        if isinstance(b, BaseException):
            raise b
        return b


def make_provider(*behaviors, limit=None, max_tokens=100):
    p = OpenAICompatibleProvider(api_key="dummy", base_url="http://127.0.0.1:9/v1", model="m",
                                 provider="deepseek", thinking="off", max_tokens=max_tokens)
    comp = FakeCompletions(*behaviors)
    p.client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=comp))
    if limit is not None:
        p.context_limit_getter = lambda: limit
    return p, comp


# 実際の API の文面（DeepSeek・2026-08-16 の報告より）
MSG_TOO_LONG = ("Error code: 400 - {'error': {'message': \"This model's maximum context length is 1048576 "
                "tokens. However, you requested 1048667 tokens (792667 in the messages, 256000 in the "
                "completion). Please reduce the length of the messages or completion.\", "
                "'type': 'invalid_request_error'}}")

msgs = [{"role": "user", "content": JA}]
need = count_messages_tokens(msgs) + 100

p, comp = make_provider(FakeBadRequest("never"), limit=need - 1)
e = asyncio.run(expect_raise(p.chat(msgs)))
check("窓に収まらなければ送らずに ContextBudgetExceeded", isinstance(e, ContextBudgetExceeded) and not comp.calls,
      f"{e!r} calls={len(comp.calls)}")
check("数えた量と窓を持っている", isinstance(e, ContextBudgetExceeded) and e.needed == need and e.limit == need - 1,
      f"{getattr(e, 'needed', None)} {getattr(e, 'limit', None)}")

p, comp = make_provider(FakeBadRequest("通った"), limit=need)
e = asyncio.run(expect_raise(p.chat(msgs)))
check("ちょうど収まれば送る（入力＋出力の枠 = 窓）", len(comp.calls) == 1 and not isinstance(e, ContextBudgetExceeded),
      repr(e))

tools_def = [{"type": "function", "function": {"name": "read_file", "description": JA[:500],
                                                "parameters": {"type": "object", "properties": {}}}}]
p, comp = make_provider(FakeBadRequest("通った"), limit=need + 5)
e = asyncio.run(expect_raise(p.chat(msgs, tools=tools_def)))
check("ツール定義の分も数える", isinstance(e, ContextBudgetExceeded) and not comp.calls, repr(e))

p, comp = make_provider(FakeBadRequest("通った"), limit=None)
e = asyncio.run(expect_raise(p.chat(msgs)))
check("窓を知らないプロバイダ（getter なし）は数えずに送る", len(comp.calls) == 1, repr(e))

p, comp = make_provider(FakeBadRequest(MSG_TOO_LONG), limit=None)
e = asyncio.run(expect_raise(p.chat(msgs)))
check("API が「長すぎる」と返したら ContextBudgetExceeded に包む",
      isinstance(e, ContextBudgetExceeded) and e.original is not None and e.needed is None, repr(e))
check("文面の読み取り", _as_context_exceeded(FakeBadRequest(MSG_TOO_LONG)) is not None
      and _as_context_exceeded(FakeBadRequest("rate limit", status=429)) is None
      and _as_context_exceeded(FakeBadRequest("Error code: 400 - Invalid base64 data")) is None)

p, comp = make_provider(FakeBadRequest("never"), limit=need - 1)
e = asyncio.run(expect_raise(p.chat_streamed(msgs)))
check("chat_streamed も送らずに渡す（chat() へ切り替えない）",
      isinstance(e, ContextBudgetExceeded) and not comp.calls, f"{e!r} calls={len(comp.calls)}")

p, comp = make_provider(FakeBadRequest("Error code: 400 - stream_options is not supported"),
                        FakeBadRequest(MSG_TOO_LONG), limit=None)
e = asyncio.run(expect_raise(p.chat_streamed(msgs)))
check("stream_options を外した再試行で「長すぎる」が出ても chat() へ切り替えずに渡す",
      isinstance(e, ContextBudgetExceeded) and len(comp.calls) == 2, f"{e!r} calls={len(comp.calls)}")

# 画像を受け付けなかった例外は従来どおり（窓の判定と取り違えない）
MSG_IMG = ("Error code: 400 - {'error': {'message': '.messages[3].image[0]: You have uploaded an "
           "unsupported image.', 'type': 'invalid_request_error'}}")
p, comp = make_provider(FakeBadRequest(MSG_IMG), limit=None)
e = asyncio.run(expect_raise(p.chat(msgs)))
check("画像エラーは従来どおり ImageRejectedError", isinstance(e, ImageRejectedError), repr(e))


# ---------------------------------------------------------------------------
print("[3] 会話側: 窓に収まらなければ畳んで1回だけ送り直す（Agent._call_llm_recovering_images）")


class FakeCtx:
    def __init__(self):
        self.built = 0

    def build_messages(self):
        self.built += 1
        return [{"role": "user", "content": f"rebuilt-{self.built}"}]


def make_agent(behaviors):
    agent = Agent.__new__(Agent)
    agent.context = FakeCtx()
    agent.logger = None
    calls, folds = [], []

    async def fake_call(messages, **kw):
        calls.append(messages)
        b = behaviors[min(len(calls), len(behaviors)) - 1]
        if isinstance(b, BaseException):
            raise b
        return b

    async def fake_compress(force=False):
        folds.append(force)

    async def fake_debug(messages, is_input=False):
        pass

    agent._call_llm_with_interrupt = fake_call
    agent._compress_if_needed = fake_compress
    agent._update_debug_context = fake_debug
    return agent, calls, folds


orig = [{"role": "user", "content": "orig"}]
agent, calls, folds = make_agent([ContextBudgetExceeded(10, 5), "RESPONSE"])
resp, used = asyncio.run(agent._call_llm_recovering_images(orig))
check("畳んで送り直し、応答が返る", resp == "RESPONSE" and len(calls) == 2, f"{resp} {len(calls)}")
check("畳むときは発動の線を見ずに畳む（force=True）", folds == [True], str(folds))
check("2回目は組み立て直した messages で送る", calls[1] == [{"role": "user", "content": "rebuilt-1"}] and used is calls[1])

agent, calls, folds = make_agent([ContextBudgetExceeded(10, 5), ContextBudgetExceeded(9, 5), "never"])
e = asyncio.run(expect_raise(agent._call_llm_recovering_images(orig)))
check("2回目も収まらなければ投げる（無限に畳まない）", isinstance(e, ContextBudgetExceeded) and len(calls) == 2
      and folds == [True], f"{e!r} calls={len(calls)} folds={folds}")

agent, calls, folds = make_agent([ImageRejectedError(3, 0, FakeBadRequest(MSG_IMG)), "RESPONSE"])
agent.context.replace_rejected_images = lambda m, mi, ii: 1
resp, used = asyncio.run(agent._call_llm_recovering_images(orig))
check("画像の送り直しは従来どおり（畳まない）", resp == "RESPONSE" and folds == [], f"{resp} {folds}")

agent, calls, folds = make_agent([ImageRejectedError(3, 0, FakeBadRequest(MSG_IMG))])
agent.context.replace_rejected_images = lambda m, mi, ii: 1
e = asyncio.run(expect_raise(agent._call_llm_recovering_images(orig)))
check("画像の送り直しは9回で諦める（回数の数え方が変わっていない）",
      e is not None and not isinstance(e, ImageRejectedError) and len(calls) == 9, f"{e!r} calls={len(calls)}")

# ループの本体は _process_message_impl（process_message は耳を必ず返すための出口。2026-09-20）
src = inspect.getsource(Agent._process_message_impl)
i_pre = src.find("送る直前の緊急判定")
i_build = src.find("messages = self.context.build_messages()", i_pre)
check("会話ループで、組み立てる前に緊急判定を通す", 0 < i_pre < i_build
      and "needs_emergency_compression()" in src[i_pre:i_build], f"{i_pre} {i_build}")

src_init = inspect.getsource(Agent.__init__)
check("柚月の会話の llm に窓の読み出しを渡す", "context_limit_getter" in src_init
      and "self.context.max_tokens" in src_init)


# ---------------------------------------------------------------------------
print("[4] 3時の 85→75 と緊急の 95→90（止める線）")


class FakeContext:
    def __init__(self, raw, tokens_, max_tokens=1000, fold_gain=10,
                 threshold=0.85, target=None, e_threshold=0.95, e_target=None):
        self.raw = raw
        self.tokens = tokens_
        self.max_tokens = max_tokens
        self.fold_gain = fold_gain
        self.compression_threshold = threshold
        self.compression_target = target
        self.emergency_compression_threshold = e_threshold
        self.emergency_compression_target = e_target
        self.saves = 0

    def count_uncompressed_turns(self):
        return self.raw

    def extract_oldest_uncompressed_turn(self):
        if self.raw <= 0:
            return None
        return (0, [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}])

    def get_token_count(self):
        return self.tokens

    def needs_compression(self):
        return self.tokens / self.max_tokens >= self.compression_threshold

    def needs_emergency_compression(self):
        return self.tokens / self.max_tokens >= self.emergency_compression_threshold

    above_compression_target = ContextBuilder.above_compression_target
    above_emergency_target = ContextBuilder.above_emergency_target
    _stop_line = staticmethod(ContextBuilder._stop_line)

    def get_token_usage(self):
        return {"ratio": self.tokens / self.max_tokens}

    def save_state(self):
        self.saves += 1


class FakeAgent:
    def __init__(self, ctx, keep_turns=70, day_gain=50, days=30):
        self.context = ctx
        self.keep_turns = keep_turns
        self.day_gain = day_gain
        self.days_left = days
        self.calls = []
        self.problems = []
        self.fold_raw_turns = types.MethodType(Agent.fold_raw_turns, self)
        self._compress_if_needed = types.MethodType(Agent._compress_if_needed, self)
        self._fits_window = types.MethodType(Agent._fits_window, self)
        # 次に畳む日に進行中のターンが入っているか（既定は入っていない）
        self.latest_in_next_day = False
        self._v2_next_day_holds_latest_turn = lambda: self.latest_in_next_day
        self.compress_layer1_scheduled = types.MethodType(Agent.compress_layer1_scheduled, self)

    def _load_compression_config(self):
        return {"layer0_keep_turns": self.keep_turns}

    def _load_layer0_prompt(self):
        return "p"

    async def _layer0_compress_turn(self, start_idx, turn_msgs, prompt):
        self.calls.append("fold")
        self.context.raw -= 1
        self.context.tokens -= self.context.fold_gain
        return True

    async def compress_days_v2(self, max_days=1):
        if self.days_left <= 0:
            return 0
        self.days_left -= 1
        self.calls.append("day")
        self.context.tokens -= self.day_gain
        return 1

    async def resummarize_fallback_days_v2(self, max_days=1):
        return 0

    async def _emergency_compress_v1(self):
        self.calls.append("v1")

    async def _update_debug_context(self, *a, **kw):
        pass

    def v2_active(self):
        return True

    def v2_shadow(self):
        return False

    def refresh_summary_view_if_stale(self):
        pass

    def _record_compression_problem(self, msg):
        self.problems.append(msg)


# 3時: 始める線 85% / 止める線 75%
ctx = FakeContext(raw=100, tokens_=800, target=0.75)
ag = FakeAgent(ctx)
asyncio.run(ag.compress_layer1_scheduled())
check("3時に 80%（始める線の下）なら何も畳まない（静かだった翌朝）", ag.calls == [] and ctx.tokens == 800,
      str(ag.calls))

ctx = FakeContext(raw=100, tokens_=880, target=0.75)
ag = FakeAgent(ctx)
asyncio.run(ag.compress_layer1_scheduled())
check("3時に 88% なら、生を keep_turns まで畳む", ag.calls[:30] == ["fold"] * 30 and ctx.raw == 70,
      f"{ag.calls[:5]} raw={ctx.raw}")
check("生で 58% まで下がれば、日は畳まない", "day" not in ag.calls and ctx.tokens == 580, f"{ctx.tokens}")

ctx = FakeContext(raw=75, tokens_=900, target=0.75)
ag = FakeAgent(ctx)
asyncio.run(ag.compress_layer1_scheduled())
check("生で足りなければ、75% を割るまで日を畳む（85% ではなく）",
      ag.calls == ["fold"] * 5 + ["day"] * 3 and ctx.tokens == 700, f"{ag.calls} tokens={ctx.tokens}")

ctx = FakeContext(raw=75, tokens_=900, threshold=0.85, target=None)
ag = FakeAgent(ctx)
asyncio.run(ag.compress_layer1_scheduled())
check("止める線が無い設定は、以前どおり始める線を割るまで（後方互換）",
      ag.calls == ["fold"] * 5 + ["day"] and ctx.tokens == 800, f"{ag.calls} tokens={ctx.tokens}")

ctx = FakeContext(raw=75, tokens_=900, threshold=0.85, target=0.95)
ag = FakeAgent(ctx)
asyncio.run(ag.compress_layer1_scheduled())
check("止める線を始める線より上に書いても、始める線で止まる", ctx.tokens < 850, f"{ctx.tokens}")

# 緊急: 発動 95% / 止める線 90%
ctx = FakeContext(raw=140, tokens_=960, e_target=0.90)
ag = FakeAgent(ctx)
asyncio.run(ag._compress_if_needed())
check("緊急は 95% を超えたら 90% を割るまで生を畳む", ag.calls == ["fold"] * 7 and ctx.tokens == 890,
      f"{ag.calls} tokens={ctx.tokens}")
check("緊急では日を畳まない（生で足りるとき）", "day" not in ag.calls)
check("緊急は問題ファイルに残す", len(ag.problems) == 1)

ctx = FakeContext(raw=140, tokens_=940, e_target=0.90)
ag = FakeAgent(ctx)
asyncio.run(ag._compress_if_needed())
check("94%（発動の線の下）なら何もしない", ag.calls == [] and not ag.problems, str(ag.calls))

ctx = FakeContext(raw=140, tokens_=960, e_target=None)
ag = FakeAgent(ctx)
asyncio.run(ag._compress_if_needed())
check("緊急の止める線が無い設定は、以前どおり発動の線を割るまで（後方互換）",
      ag.calls == ["fold"] * 2 and ctx.tokens == 940, f"{ag.calls} tokens={ctx.tokens}")

ctx = FakeContext(raw=140, tokens_=930, e_target=0.90)
ag = FakeAgent(ctx)
asyncio.run(ag._compress_if_needed(force=True))
check("関所からの force=True は発動の線の下でも 90% まで畳む", ag.calls == ["fold"] * 4 and ctx.tokens == 890,
      f"{ag.calls} tokens={ctx.tokens}")
check("force のときは問題ファイルに関所の件として残す", ag.problems and "関所" in ag.problems[0], str(ag.problems))

ctx = FakeContext(raw=140, tokens_=930, e_target=0.90)
ag = FakeAgent(ctx)
ag.llm = types.SimpleNamespace(max_tokens=200)   # 窓 1000 に出力の枠 200（配布版の小さい窓の形）
asyncio.run(ag._compress_if_needed(force=True))
check("force は「入力＋出力の枠」が窓に収まるまで畳む（90% では止まらない）",
      ctx.tokens + 200 + 5 <= 1000 and ctx.tokens > 780, f"tokens={ctx.tokens}")

ctx = FakeContext(raw=140, tokens_=960, e_target=0.90)
ag = FakeAgent(ctx)
ag.llm = types.SimpleNamespace(max_tokens=200)
asyncio.run(ag._compress_if_needed())
check("ふだんの緊急（force なし）は出力の枠を見ずに 90% で止まる", ctx.tokens == 890, f"tokens={ctx.tokens}")

ctx = FakeContext(raw=71, tokens_=990, e_target=0.90)
ag = FakeAgent(ctx)
ag.latest_in_next_day = True
asyncio.run(ag._compress_if_needed())
check("次に畳む日に進行中のターンが入っていれば、日は畳まない（v1 にも落とさない）",
      "day" not in ag.calls and "v1" not in ag.calls and ag.calls == ["fold"], f"{ag.calls}")

ctx = FakeContext(raw=72, tokens_=990, e_target=0.90)
ag = FakeAgent(ctx)
asyncio.run(ag._compress_if_needed())
check("生を畳みきっても足りなければ日を畳む（生 → 日の順）",
      ag.calls == ["fold", "fold", "day", "day"] and ctx.tokens == 870, f"{ag.calls} tokens={ctx.tokens}")

check("止める線: 未設定なら始める線", ContextBuilder._stop_line(None, 0.85) == 0.85)
check("止める線: 始める線より上なら始める線", ContextBuilder._stop_line(0.9, 0.85) == 0.85)
check("止める線: 壊れた値なら始める線", ContextBuilder._stop_line("abc", 0.85) == 0.85)
check("止める線: ふつうはその値", ContextBuilder._stop_line(0.75, 0.85) == 0.75)


# ---------------------------------------------------------------------------
print("[5] ツール結果の切り詰めをトークン数でも確かめる")
MAX = 1_048_576
long_ja = JA * 20   # 約5.6万字
cur = MAX - 30_000  # 残り 3万トークン（入力＋出力の枠で見る）
out = clip_tool_result(long_ja, cur, MAX, tool_name="x", reserve_tokens=16_384)
budget = int((MAX - cur - 16_384) * 0.8)
body = out
check("日本語でも残り容量の8割に収まる（字数換算の甘さを直した）",
      count_text_tokens(body) <= budget + 1500, f"tokens={count_text_tokens(body)} budget={budget}")
check("省いたことを先頭に書く", out.startswith(t("agent_tool_result_clipped_head", shown="", total="")[:6]))

out_en = clip_tool_result(EN, 700_000, MAX, tool_name="x")
check("残り容量に余裕があれば、そのまま", out_en == EN)
small = "短い結果"
check("最低幅以下はそのまま（残量ゼロでも）", clip_tool_result(small, MAX, MAX) == small)
huge_en = "a" * (TOOL_RESULT_MAX_CHARS * 2)
out_h = clip_tool_result(huge_en, 700_000, MAX, tool_name="x")
check("絶対幅 8万字は従来どおり効く", len(out_h) < TOOL_RESULT_MAX_CHARS + 2000, str(len(out_h)))


# ---------------------------------------------------------------------------
print("[6] 添付テキストファイルは workspace/received/ に保存し、中身は本文に入れない")
with tempfile.TemporaryDirectory() as ws:
    body = "一行目\n二行目\n三行目"
    rel = save_received_text(body, "memo.md", ws, 1)
    check("received/ に保存し、相対パスを返す", rel and rel.startswith("received/") and rel.endswith("_1.md"), str(rel))
    check("中身がそのまま保存される", Path(ws, rel).read_text(encoding="utf-8") == body)
    rel2 = save_received_text("別のもの", "memo.md", ws, 1)
    check("同じ名前があれば番号を進めて上書きしない", rel2 != rel and Path(ws, rel).read_text(encoding="utf-8") == body,
          f"{rel} {rel2}")
    rel3 = save_received_text("x", "weird.name.<script>", ws, 1)
    check("読めない拡張子は txt にする", rel3 and rel3.endswith(".txt"), str(rel3))

    ctx = ContextBuilder.__new__(ContextBuilder)
    ctx.memory = types.SimpleNamespace(workspace=Path(ws))
    parts = ctx._build_attached_file_parts([{"name": "memo.md", "content": JA}])
    joined = "\n".join(parts)
    check("本文に中身が入らない", JA[:40] not in joined, joined[:120])
    check("保存場所と大きさを知らせる", "received/" in joined and f"{len(JA):,}" in joined, joined[:200])
    check("開き方の例（そのまま打てる JSON）を添える", '"path": "received/' in joined and "read_file" in joined)
    check("元の名前も残す", 'name="memo.md"' in joined)
    note = t("ctx_attached_file_saved", path="p", chars="1", lines="1", ext="md")
    check("文言が辞書にある（日本語）", note and not note.startswith("{{t:"))
    check("文言が柚月に節制や警戒を求めない",
          not any(w in note for w in ("大き", "注意", "制限", "上限", "超過", "負荷", "控え", "無駄", "危険")), note)

ctx = ContextBuilder.__new__(ContextBuilder)
ctx.memory = types.SimpleNamespace(workspace=Path(tempfile.gettempdir()) / "cg_no_such_dir" / "\0bad")
parts = ctx._build_attached_file_parts([{"name": "memo.txt", "content": "中身"}])
check("保存できなければ従来どおり中身を渡す（届かなくならない）",
      len(parts) == 1 and "中身" in parts[0] and "saved=" not in parts[0], str(parts))

ctx.memory = types.SimpleNamespace(workspace="")
parts = ctx._build_attached_file_parts([{"name": "memo.txt", "content": "中身"}])
check("workspace が分からなくても中身を渡す", len(parts) == 1 and "中身" in parts[0])
check("添付が無ければ何も足さない", ctx._build_attached_file_parts(None) == [] and ctx._build_attached_file_parts([]) == [])

print("[7] 8万字を超える1通（貼られた文章・知らせ）はファイルに逃がす")
from core.context import INCOMING_BODY_MAX_CHARS  # noqa: E402
check("幅はツール結果1件と同じ8万字", INCOMING_BODY_MAX_CHARS == TOOL_RESULT_MAX_CHARS)
with tempfile.TemporaryDirectory() as ws:
    ctx = ContextBuilder.__new__(ContextBuilder)
    ctx.memory = types.SimpleNamespace(workspace=Path(ws))
    big = ("長い文章の一行です。\n" * 9000)
    check("（前提）試す本文は8万字を超える", len(big) > INCOMING_BODY_MAX_CHARS, str(len(big)))
    out = ctx._spill_oversized_body(big)
    check("本文の代わりに置き場所を渡す", len(out) < 1000 and "received/" in out and "read_file" in out, out[:120])
    saved_rel = out.split("received/", 1)[1].split("（", 1)[0].split(" ", 1)[0]
    check("中身はそのまま保存される", Path(ws, "received", saved_rel).read_text(encoding="utf-8") == big, saved_rel)
    check("8万字ちょうどまではそのまま", ctx._spill_oversized_body("あ" * INCOMING_BODY_MAX_CHARS) == "あ" * INCOMING_BODY_MAX_CHARS)
    check("ふつうの発言はそのまま", ctx._spill_oversized_body("おはよう") == "おはよう")
    note = t("ctx_incoming_body_saved", path="p", chars="1", lines="1")
    check("文面が柚月に節制や警戒を求めない",
          not any(w in note for w in ("大き", "長", "注意", "制限", "上限", "超過", "負荷", "控え", "無駄", "危険")), note)
ctx.memory = types.SimpleNamespace(workspace="")
check("保存できなければ本文をそのまま使う（届かなくならない）", ctx._spill_oversized_body(big) == big)
src_typed = inspect.getsource(ContextBuilder._build_typed_body)
check("伝言と付加ブロックを切り分けた後に、本文だけを逃がす",
      0 < src_typed.find("_extract_appendix_blocks(content)")
      < src_typed.find("clean_content = self._spill_oversized_body(clean_content)"))
with tempfile.TemporaryDirectory() as ws:
    ctx = ContextBuilder.__new__(ContextBuilder)
    ctx.memory = types.SimpleNamespace(workspace=Path(ws))
    ctx._load_self_memo = lambda: ""
    body = "パルスの本文。\n" + ("街の様子の長い記録。\n" * 9000)
    mb = body + "\n<user_message>\nおやすみ、また明日ね\n</user_message>\n<tips>\nひとこと\n</tips>"
    parts = ctx._build_typed_body(mb, "moonbeat")
    joined = "\n".join(parts)
    check("Moonbeat の本文が8万字を超えても、伝言はいつもの位置に届く",
          "<user_message>\nおやすみ、また明日ね\n</user_message>" in joined, joined[:300])
    check("付加ブロック（tips）もいつもの位置に残る", "<tips>\nひとこと\n</tips>" in joined)
    check("本文だけがファイルに逃げる", "received/" in joined and "街の様子の長い記録。" not in joined)
    parts = ctx._build_typed_body("x" * 90_000, "system")
    check("system_notice でも8万字を超えれば逃がす", "received/" in parts[0] and "xxxxxxxxxx" not in parts[0])

print("[8] 案内どおりに read_more で読み進めると、飛ばさず・止まらず最後まで届く")
import re as _re  # noqa: E402
from core.agent import tool_result_char_limit  # noqa: E402


def _line_offset(text, n):
    off = 0
    for _ in range(n - 1):
        nl = text.find("\n", off)
        if nl == -1:
            return len(text)
        off = nl + 1
    return off


def follow(text, first_tool="fetch_url", first_args=None, cur=759_000):
    """最初の結果から、末尾の案内どおりに read_more を打ち続ける。
    返り値: (最後まで届いたか, 読み飛ばしが無かったか, 必ず前に進んだか, 回数)"""
    first_args = first_args or {"url": "u"}
    out = clip_tool_result(text, cur, MAX, tool_name=first_tool, arguments=first_args)
    if out == text:
        return True, True, True, 0
    shown_end = tool_result_char_limit(cur, MAX)   # 最初は先頭からこの字数を載せた
    prev_start = 0
    no_skip, progress = True, True
    for step in range(1, 300):
        m = _re.search(r'id="([0-9a-f]{6})" と start_(line|char)=(\d+)', out)
        if not m:
            return False, no_skip, progress, step
        sid, unit, n = m.group(1), m.group(2), int(m.group(3))
        start = n - 1 if unit == "char" else _line_offset(text, n)
        no_skip &= start <= shown_end
        progress &= start > prev_start
        if not (no_skip and progress):
            return False, no_skip, progress, step
        args = {"id": sid, f"start_{unit}": n}
        res = asyncio.run(tools_mod._tool_read_more(None, args))
        out = clip_tool_result(res, cur, MAX, tool_name="read_more", arguments=args)
        if out == res:
            return res.endswith(text[-50:]), no_skip, progress, step
        header_len = res.find("\n") + 1
        shown_end = start + tool_result_char_limit(cur, MAX) - header_len
        prev_start = start
    return False, no_skip, progress, 300


one_line = "".join(str(i % 10) for i in range(250_000))
done, ns, pg, steps = follow(one_line)
check("改行の無い25万字の1行を最後まで読める（文字の位置で進む）", done and ns and pg,
      f"done={done} no_skip={ns} progress={pg} steps={steps}")
mixed = "\n".join(f"short {i}" for i in range(100)) + "\n" + ("x" * 120_000) + "\n" + \
    "\n".join(f"tail {i}" for i in range(3000))
done, ns, pg, steps = follow(mixed)
check("ふつうの行の間に12万字の1行が混ざっていても最後まで読める", done and ns and pg,
      f"done={done} no_skip={ns} progress={pg} steps={steps}")
many = "\n".join(f"line {i}" for i in range(1, 30001))
done, ns, pg, steps = follow(many)
check("ふつうの複数行は行で読み進めて最後まで届く", done and ns and pg,
      f"done={done} no_skip={ns} progress={pg} steps={steps}")
rf_body = tools_mod._read_file_range(many, "big.txt", 5001, None)
done, ns, pg, steps = follow(rf_body, first_tool="read_file", first_args={"path": "big.txt", "start_line": 5001})
check("範囲指定の read_file が切れても、保管の中の番号で最後まで読める（元ファイルの番号を足さない）",
      done and ns and pg, f"done={done} no_skip={ns} progress={pg} steps={steps}")

crlf = "a\r\nb\r\n" + "c" * 200_000
sid = tools_mod.spill_tool_result(crlf)
check("保管は改行を変えずに書いて読む（\\r\\n が \\r\\r\\n や空行に化けない）", tools_mod.read_spill(sid) == crlf)
done, ns, pg, steps = follow(crlf)
check("\\r\\n の混ざった本文も、案内どおりに最後まで読める", done and ns and pg,
      f"done={done} no_skip={ns} progress={pg} steps={steps}")
check("行の区切りは \\n だけ（\\u2028 などで分けない。citron と同じ数え方）",
      len(tools_mod.split_lines_keepends("a b\nc")) == 2
      and tools_mod._read_file_range("a b\nc\n", "f", 2, 2).endswith("c\n"))

# 保管できなかった read_file: 2行目以降の長い行でも、元のファイルの文字の位置へ進める
import core.agent as agent_mod  # noqa: E402
_orig_spill_fn = agent_mod.spill_tool_result
agent_mod.spill_tool_result = lambda text: None
src_file = "short\n" + "".join(str(i % 10) for i in range(120_000)) + "\ntail\n"
res = tools_mod._read_file_range(src_file, "big.txt", 2, None)
out = clip_tool_result(res, 759_000, MAX, tool_name="read_file",
                       arguments={"path": "big.txt", "start_line": 2}, source_loader=lambda: src_file)
m = _re.search(r"start_char=(\d+)", out)
shown_body_len = tool_result_char_limit(759_000, MAX) - (res.find("\n") + 1)
check("保管できず2行目の長い行で切れても、元ファイルの文字の位置で案内する（同じ行へ戻らない）",
      m is not None and int(m.group(1)) == len("short\n") + shown_body_len + 1, out[-250:])
out = clip_tool_result(res, 759_000, MAX, tool_name="read_file",
                       arguments={"path": "big.txt", "start_line": 2}, source_loader=lambda: 1 / 0)
check("保管も読み直しもできず位置が分からないときは、同じ行を案内しない（道具側の失敗として伝える）",
      "start_line=2" not in out[-300:] and t("agent_tool_result_clipped_hint_default") in out, out[-200:])
agent_mod.spill_tool_result = _orig_spill_fn

r = tools_mod._read_file_range("abcdef", "f.txt", None, None, 3)
check("start_char は見出しつきでその位置から返す", r.endswith("cdef") and "3" in r.split("\n", 1)[0], r)
r = tools_mod._read_file_range("abcdef", "f.txt", 2, 4, "5")
check("start_char は start_line / end_line より先に効く（文字列の数字も受ける）", r.endswith("ef"), r)
r = tools_mod._read_file_range("abcdef", "f.txt", None, None, 99)
check("範囲外の start_char は直し方つきで伝える", "start_char" in r and "6" in r and "{{t:" not in r, r)
check("行番号の数え方は変えない（citron と同じ実際の行）",
      tools_mod._read_file_range("a\n" + "b" * 10_000 + "\nc\n", "f", 3, 3).endswith("c\n"))
defs = {d["function"]["name"]: d["function"]["parameters"]["properties"] for d in tools_mod.get_tool_definitions()}
check("read_file と read_more の定義に start_char がある",
      "start_char" in defs.get("read_file", {}) and "start_char" in defs.get("read_more", {}))

init_i18n({"language": "en"})
note_en = t("ctx_attached_file_saved", path="p", chars="1", lines="1", ext="md")
check("届いた本文の文言が辞書にある（英語）",
      not t("ctx_incoming_body_saved", path="p", chars="1", lines="1").startswith("{{t:"))
check("文言が辞書にある（英語）", note_en and not note_en.startswith("{{t:") and "read_file" in note_en)
init_i18n({"language": "ja"})


_real_spill_after = _snap()
check("本物の保管場所（data/tool_spill）には何も書かず、何も消していない",
      _real_spill_before == _real_spill_after, f"{_real_spill_before} -> {_real_spill_after}")

print()
print(f"{PASSED} passed, {len(FAILED)} failed")
if FAILED:
    for f in FAILED:
        print("  -", f)
    sys.exit(1)
