# -*- coding: utf-8 -*-
"""
圧縮の順序と、再起動で定期圧縮が走り直さないことのテスト。pytest 不要。

背景（2026-09-16）: 9/10〜9/16 の 1 週間で Layer0 済みの窓が 53 日→16 日に縮んだ。
主因は 2 つ。
  1. Layer1 定期圧縮の「当日実行済み」フラグがメモリ上だけで、昼間に再起動するたびに
     走り直していた（9/13〜15 の再起動 12 回で 13 日ぶんが消えた）。
  2. 定期・緊急とも、130〜180 件に膨らんだ生ターン（畳めば 5 分の 1 になる）を
     そのままにして、Layer0 済みの日（畳むとコンテキストに戻らない）の方を先に食っていた。
直したこと:
  - scheduler: 実行日を logs/layer1_compression_done.txt に書き、起動時に引き継ぐ
  - agent: fold_raw_turns を新設し、日を畳む前に生ターンを layer0_keep_turns まで畳む。
    緊急圧縮は緊急しきい値を割った時点で止める
  - agent: ツールループ内の「圧縮しました」通知は緊急しきい値で判定する（偽通知の停止）

実行: venv\\Scripts\\python.exe tests\\test_compression_raw_first.py
ネットワークに出ない（LLM は差し替える）。サーバにも柚月の workspace にも触らない。
"""
import asyncio
import os
import sys
import tempfile
import types
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

from core.i18n import init_i18n  # noqa: E402
init_i18n({"language": "ja"})

from core.agent import Agent  # noqa: E402
from core.scheduler import Scheduler  # noqa: E402
import core.paths  # noqa: E402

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


# ---------------------------------------------------------------------------
# 偽のコンテキスト: 生ターン数とトークン数だけを持つ
# ---------------------------------------------------------------------------
class FakeContext:
    def __init__(self, raw, tokens, max_tokens=1000, fold_gain=100):
        self.raw = raw                 # 生（Layer0 未圧縮）ターン数
        self.tokens = tokens
        self.max_tokens = max_tokens
        self.fold_gain = fold_gain     # 1 ターン畳むと減るトークン
        self.compression_threshold = 0.75
        self.emergency_compression_threshold = 0.9
        # 止める線（未設定＝始める線と同じ。本物と同じく判定のたびに ContextBuilder._stop_line で決める）
        self.compression_target = None
        self.emergency_compression_target = None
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

    def above_compression_target(self):
        from core.context import ContextBuilder
        return self.tokens / self.max_tokens >= ContextBuilder._stop_line(
            self.compression_target, self.compression_threshold)

    def above_emergency_target(self):
        from core.context import ContextBuilder
        return self.tokens / self.max_tokens >= ContextBuilder._stop_line(
            self.emergency_compression_target, self.emergency_compression_threshold)

    def save_state(self):
        self.saves += 1


# ---------------------------------------------------------------------------
# 偽のエージェント: Agent の実メソッドを束ねて、LLM を使う部分だけ差し替える
# ---------------------------------------------------------------------------
class FakeAgent:
    def __init__(self, ctx, keep_turns=3, fold_ok=True, day_gain=50):
        self.context = ctx
        self.keep_turns = keep_turns
        self.fold_ok = fold_ok
        self.day_gain = day_gain
        self.calls = []            # 呼び出し順の記録
        self.problems = []
        # Agent の実メソッドを束ねる
        self.fold_raw_turns = types.MethodType(Agent.fold_raw_turns, self)
        self._compress_if_needed = types.MethodType(Agent._compress_if_needed, self)
        self._fits_window = types.MethodType(Agent._fits_window, self)
        # 次に畳む日に進行中のターンが入っているか（既定は入っていない）
        self.latest_in_next_day = False
        self._v2_next_day_holds_latest_turn = lambda: self.latest_in_next_day
        self.compress_layer1_scheduled = types.MethodType(Agent.compress_layer1_scheduled, self)

    # --- 設定・プロンプト ---
    def _load_compression_config(self):
        return {"layer0_keep_turns": self.keep_turns}

    def _load_layer0_prompt(self):
        return "prompt"

    # --- LLM を使う部分（差し替え） ---
    async def _layer0_compress_turn(self, start_idx, turn_msgs, prompt):
        self.calls.append("fold")
        if not self.fold_ok:
            return False
        self.context.raw -= 1
        self.context.tokens -= self.context.fold_gain
        return True

    async def compress_days_v2(self, max_days=1):
        self.calls.append("day")
        self.context.tokens -= self.day_gain
        return 1

    async def resummarize_fallback_days_v2(self, max_days=1):
        return 0

    async def _emergency_compress_v1(self):
        self.calls.append("v1")

    # --- その他の脇役 ---
    def v2_active(self):
        return True

    def v2_shadow(self):
        return False

    def refresh_summary_view_if_stale(self):
        pass

    async def _update_debug_context(self):
        pass

    def _record_compression_problem(self, msg):
        self.problems.append(msg)


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
print("[1] fold_raw_turns: keep_turns 件は残して最古から畳む")
ctx = FakeContext(raw=10, tokens=800)
ag = FakeAgent(ctx, keep_turns=3)
n = run(ag.fold_raw_turns())
check("畳んだ件数 = 10 - 3", n == 7, f"n={n}")
check("残りの生ターン = keep_turns", ctx.raw == 3, f"raw={ctx.raw}")
check("状態保存は 1 回だけ", ctx.saves == 1, f"saves={ctx.saves}")

print("[2] fold_raw_turns: until が True になったら止める")
ctx = FakeContext(raw=10, tokens=800)
ag = FakeAgent(ctx, keep_turns=3)
n = run(ag.fold_raw_turns(until=lambda: ctx.tokens <= 600))
check("2 件で止まる", n == 2, f"n={n}")

print("[3] fold_raw_turns: LLM 失敗で止まる（無限ループしない）")
ctx = FakeContext(raw=10, tokens=800)
ag = FakeAgent(ctx, keep_turns=3, fold_ok=False)
n = run(ag.fold_raw_turns())
check("0 件", n == 0, f"n={n}")
check("試行は 1 回", ag.calls.count("fold") == 1, f"calls={ag.calls}")
check("何も畳んでいなければ保存しない", ctx.saves == 0)

print("[4] fold_raw_turns: keep_turns=0 でも進行中ターン用に 1 件は残す")
ctx = FakeContext(raw=5, tokens=800)
ag = FakeAgent(ctx, keep_turns=0)
run(ag.fold_raw_turns())
check("1 件残る", ctx.raw == 1, f"raw={ctx.raw}")

print("[5] fold_raw_turns: 生が keep_turns 以下なら何もしない")
ctx = FakeContext(raw=3, tokens=800)
ag = FakeAgent(ctx, keep_turns=3)
n = run(ag.fold_raw_turns())
check("0 件", n == 0 and not ag.calls)

# ---------------------------------------------------------------------------
print("[6] 緊急圧縮: 生ターンを畳んで足りれば日は畳まない")
ctx = FakeContext(raw=10, tokens=950)      # 95% → 緊急
ag = FakeAgent(ctx, keep_turns=3)
run(ag._compress_if_needed())
check("生を 1 件畳んで 85% になった時点で止まる", ctx.raw == 9 and ctx.tokens == 850,
      f"raw={ctx.raw} tokens={ctx.tokens}")
check("日は畳んでいない", "day" not in ag.calls, f"calls={ag.calls}")
check("緊急発動は問題ファイルに残す", len(ag.problems) == 1)

print("[7] 緊急圧縮: 生が keep_turns まで来ても足りない時だけ日を畳む")
ctx = FakeContext(raw=4, tokens=1000, fold_gain=10)   # 1 件畳んでも 990
ag = FakeAgent(ctx, keep_turns=3, day_gain=60)
run(ag._compress_if_needed())
check("生は keep_turns まで畳んだ", ctx.raw == 3)
check("生の後に日を畳む順序", ag.calls[:1] == ["fold"] and "day" in ag.calls, f"calls={ag.calls}")
check("緊急しきい値を割ったら日を畳むのをやめる", ctx.tokens < 900 and ag.calls.count("day") == 2,
      f"tokens={ctx.tokens} calls={ag.calls}")

print("[8] 緊急圧縮: 緊急しきい値未満なら何もしない")
ctx = FakeContext(raw=10, tokens=800)      # 80%: 定期しきい値は超えているが緊急ではない
ag = FakeAgent(ctx, keep_turns=3)
run(ag._compress_if_needed())
check("生も日も触らない", not ag.calls and ctx.raw == 10, f"calls={ag.calls}")
check("問題ファイルにも書かない", not ag.problems)

# ---------------------------------------------------------------------------
print("[9] 定期圧縮: しきい値超過なら日の前に生ターンを keep_turns まで畳む")
ctx = FakeContext(raw=10, tokens=800, fold_gain=20)   # 7 件畳んで 660 → しきい値未満
ag = FakeAgent(ctx, keep_turns=3)
run(ag.compress_layer1_scheduled())
check("生を keep_turns まで畳んだ", ctx.raw == 3, f"raw={ctx.raw}")
check("生だけで足りたので日は畳まない", "day" not in ag.calls, f"calls={ag.calls}")

print("[10] 定期圧縮: 生を畳んでも足りなければ日を畳む（順序は生→日）")
ctx = FakeContext(raw=5, tokens=800, fold_gain=5)     # 2 件畳んで 790
ag = FakeAgent(ctx, keep_turns=3, day_gain=30)
run(ag.compress_layer1_scheduled())
check("順序は fold, fold, day, day", ag.calls == ["fold", "fold", "day", "day"], f"calls={ag.calls}")
check("しきい値を割ったら止まる", ctx.tokens < 750, f"tokens={ctx.tokens}")

print("[11] 定期圧縮: しきい値未満なら生も日も触らない")
ctx = FakeContext(raw=10, tokens=700)
ag = FakeAgent(ctx, keep_turns=3)
run(ag.compress_layer1_scheduled())
check("何もしない", not ag.calls and ctx.raw == 10, f"calls={ag.calls}")

# ---------------------------------------------------------------------------
# scheduler: 実行日をファイルに残し、再起動しても当日 2 度目は走らない
# ---------------------------------------------------------------------------
class FakeSchedAgent:
    def __init__(self):
        self.runs = 0

    async def compress_layer1_scheduled(self):
        self.runs += 1


def make_sched(agent):
    s = types.SimpleNamespace()
    s._last_layer1_compression_date = None     # 起動直後の状態
    s.agent = agent
    s.LAYER1_DONE_FILE = Scheduler.LAYER1_DONE_FILE
    s._read_layer1_done_date = types.MethodType(Scheduler._read_layer1_done_date, s)
    s._write_layer1_done_date = types.MethodType(Scheduler._write_layer1_done_date, s)
    s._check_layer1_compression = types.MethodType(Scheduler._check_layer1_compression, s)
    return s


tmp = tempfile.mkdtemp(prefix="cg_l1done_")
_orig_logs_root = core.paths.logs_root
core.paths.logs_root = lambda: Path(tmp)
try:
    print("[12] 定期圧縮の実行日: 初回は走り、ファイルに日付を書く")
    ag = FakeSchedAgent()
    s = make_sched(ag)
    run(s._check_layer1_compression(datetime(2026, 9, 16, 3, 0)))
    check("走った", ag.runs == 1)
    done_file = Path(tmp) / Scheduler.LAYER1_DONE_FILE
    check("実行日ファイルができる", done_file.exists() and done_file.read_text(encoding="utf-8") == "2026-09-16",
          f"content={done_file.read_text(encoding='utf-8') if done_file.exists() else None}")

    print("[13] 再起動（フラグ None の新インスタンス）でも当日は走り直さない")
    s2 = make_sched(ag)
    run(s2._check_layer1_compression(datetime(2026, 9, 16, 22, 40)))
    check("走らない", ag.runs == 1, f"runs={ag.runs}")
    check("メモリ上のフラグはファイルから引き継ぐ", s2._last_layer1_compression_date == "2026-09-16")

    print("[14] 翌日になれば走る")
    s3 = make_sched(ag)
    run(s3._check_layer1_compression(datetime(2026, 9, 17, 3, 0)))
    check("走った", ag.runs == 2, f"runs={ag.runs}")
    check("ファイルも翌日に更新", done_file.read_text(encoding="utf-8") == "2026-09-17")

    print("[15] 3 時より前は走らない（ファイルにも触らない）")
    s4 = make_sched(ag)
    run(s4._check_layer1_compression(datetime(2026, 9, 18, 1, 0)))
    check("走らない", ag.runs == 2)
    check("ファイルは前日のまま", done_file.read_text(encoding="utf-8") == "2026-09-17")

    print("[16] ファイルが壊れていても走る（読めない＝未実行扱い）")
    done_file.write_text("", encoding="utf-8")
    s5 = make_sched(ag)
    run(s5._check_layer1_compression(datetime(2026, 9, 18, 3, 0)))
    check("走った", ag.runs == 3, f"runs={ag.runs}")

    print("[17] agent 未接続なら走らず、実行済みにもしない")
    done_file.unlink()
    s6 = make_sched(None)
    run(s6._check_layer1_compression(datetime(2026, 9, 19, 3, 0)))
    check("ファイルを書かない", not done_file.exists())
finally:
    core.paths.logs_root = _orig_logs_root

# ---------------------------------------------------------------------------
print("[18] ツールループ内の圧縮判定は緊急しきい値（偽の「圧縮しました」を出さない）")
src = Path(__file__).resolve().parent.parent.joinpath("core", "agent.py").read_text(encoding="utf-8")
marker = "ツールループ中にコンテキスト圧縮を実行します"
idx = src.find(marker)
head = src[max(0, idx - 900):idx]
check("直前の判定が needs_emergency_compression", "needs_emergency_compression()" in head
      and "if self.context.needs_compression():" not in head)

print()
print(f"{PASSED} passed, {len(FAILED)} failed")
if FAILED:
    for f in FAILED:
        print("  -", f)
    sys.exit(1)
