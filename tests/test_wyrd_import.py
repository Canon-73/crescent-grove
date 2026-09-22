# -*- coding: utf-8 -*-
"""
記憶グラフ（Wyrd Network）への取り込みのテスト。pytest 不要。

背景（2026-09-20）: 事実をグラフへ移す処理は Layer0 定期圧縮の枝の中にしか無く、生ターンを先に畳む
仕組みが入った 9/16 以降は 3 時の判定がほとんど発動せず、4 日半ぶん 768 件が
data/fact_buffer.jsonl に溜まっていた。さらに保存が最後の一度だけだったので、途中で再起動すると
それまでの説明文が全部捨てられた（その晩にカノンが再起動をためらう原因になった）。

確かめること:
  - 出来事の取り込みは、説明文（長い LLM 処理）の**前に**保存され、バッファが空になること
  - 途中で止まっても、進んだ分はグラフに残り、残りは待ち行列に残ること（次回は続きから）
  - バッファも待ち行列も空なら、LLM を一度も呼ばずに終わること
  - 取り込みが Layer0 の枝から切り離され、毎日 1 回・3 時以降に走ること

実行: venv\\Scripts\\python.exe tests\\test_wyrd_import.py
ネットワークに出ない（LLM は差し替える）。**柚月の実データには一切触れない**
（グラフの保存先と data ディレクトリを一時フォルダへ差し替えてから実行する）。
"""
import asyncio
import inspect
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

import numpy as np  # noqa: E402

from core.i18n import init_i18n  # noqa: E402
init_i18n({"language": "ja"})

from core import wyrd_network as wn  # noqa: E402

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


# --- 柚月の実データに触れないよう、保存先を一時フォルダへ差し替える ---
TMP = tempfile.TemporaryDirectory()
TMP_DIR = Path(TMP.name)
REAL_GRAPH = wn.GRAPH_PATH
wn.DATA_DIR = TMP_DIR
wn.GRAPH_PATH = str(TMP_DIR / "wyrd_network.json")
check("テストは柚月のグラフを見ていない（保存先を差し替えた）",
      wn.GRAPH_PATH != REAL_GRAPH and "Temp" in wn.GRAPH_PATH or "tmp" in wn.GRAPH_PATH.lower(),
      wn.GRAPH_PATH)


def fake_embed(text):
    """短い決め打ちのベクトル（中身は問わない。同じ語には同じ値）。"""
    rng = np.random.RandomState(abs(hash(text)) % (2 ** 31))
    v = rng.rand(8).astype(np.float32)
    return v / (np.linalg.norm(v) or 1.0)


def write_buffer(path, n, start=1):
    with open(path, "w", encoding="utf-8") as f:
        for i in range(start, start + n):
            f.write(json.dumps({
                "content": f"出来事{i}",
                "timestamp": f"2026-09-20T10:{i % 60:02d}:00",
                "source_turn_id": f"t{i}",
                "concepts": [f"概念{i}", "共通の概念"],
                "valence": 0.0,
            }, ensure_ascii=False) + "\n")


def new_graph():
    return {"episodic_nodes": {}, "semantic_nodes": {}, "_embeddings": {}}


def run(coro):
    return asyncio.run(coro)


print("[1] 出来事の取り込みは、説明文より先に保存されてバッファが空になる")
buf = TMP_DIR / "fact_buffer.jsonl"
write_buffer(buf, 5)
graph = new_graph()
seen = {"buffer_at_first_llm": None, "graph_at_first_llm": None, "calls": 0}


async def llm_watch(prompt):
    seen["calls"] += 1
    if seen["buffer_at_first_llm"] is None:
        seen["buffer_at_first_llm"] = buf.stat().st_size
        saved = json.load(open(wn.GRAPH_PATH, encoding="utf-8"))
        seen["graph_at_first_llm"] = len(saved.get("episodic_nodes", {}))
    return f"説明文{seen['calls']}"


n = run(wn.process_fact_buffer_async(graph, buffer_path=str(buf), embed_fn=fake_embed, llm_fn=llm_watch))
check("5件の出来事を取り込んだ", n == 5 and len(graph["episodic_nodes"]) == 5, f"{n} {len(graph['episodic_nodes'])}")
check("最初の説明文を作る時点で、出来事はもう保存されている（途中で止まっても失われない）",
      seen["graph_at_first_llm"] == 5, str(seen["graph_at_first_llm"]))
check("最初の説明文を作る時点で、バッファはもう空（同じ事実を二重に取り込まない）",
      seen["buffer_at_first_llm"] == 0, str(seen["buffer_at_first_llm"]))
check("バッファは空になっている", buf.stat().st_size == 0)
check("新しい概念すべてに説明文が付いた",
      all(node.get("description") for node in graph["semantic_nodes"].values()),
      str([s for s, x in graph["semantic_nodes"].items() if not x.get("description")]))
check("待ち行列は空になった", wn.pending_description_count(graph) == 0)
saved = json.load(open(wn.GRAPH_PATH, encoding="utf-8"))
check("保存されたグラフにも説明文が入っている",
      all(node.get("description") for node in saved["semantic_nodes"].values()))
check("保存されたグラフに埋め込み（_ で始まるキー）は入らない",
      not any(k.startswith("_") for k in saved))
check("保存のあともメモリ上のグラフは埋め込みを持ったまま", bool(graph.get("_embeddings")))


print("[2] 説明文の途中で止まっても、進んだ分は残り、残りは次回に続きから")
write_buffer(buf, 12)
graph = new_graph()
state = {"calls": 0}


async def llm_boom(prompt):
    state["calls"] += 1
    if state["calls"] > 3:
        raise KeyboardInterrupt("ここで再起動されたことにする")
    return f"説明文{state['calls']}"


try:
    run(wn.process_fact_buffer_async(graph, buffer_path=str(buf), embed_fn=fake_embed,
                                     llm_fn=llm_boom, save_every=2))
    stopped = False
except KeyboardInterrupt:
    stopped = True
check("途中で止まった", stopped)
saved = json.load(open(wn.GRAPH_PATH, encoding="utf-8"))
with_desc = [s for s, x in saved["semantic_nodes"].items() if x.get("description")]
pending = saved.get(wn.PENDING_KEY) or []
check("出来事は全部保存されている（止まっても失われない）", len(saved["episodic_nodes"]) == 12,
      str(len(saved["episodic_nodes"])))
check("作れた説明文は保存されている", len(with_desc) == 3, f"{len(with_desc)}")
check("残りは待ち行列に残っている", len(pending) == len(saved["semantic_nodes"]) - 3, f"{len(pending)}")
check("作り終えた概念は待ち行列に残っていない", not (set(with_desc) & set(pending)))
check("バッファは空のまま（出来事の二重取り込みは起きない）", buf.stat().st_size == 0)

print(" [2b] 次回は、バッファが空でも待ち行列の続きから処理する")
graph2 = wn.load_graph(wn.GRAPH_PATH)
state2 = {"calls": 0}


async def llm_ok(prompt):
    state2["calls"] += 1
    return f"続きの説明文{state2['calls']}"


n2 = run(wn.process_fact_buffer_async(graph2, buffer_path=str(buf), embed_fn=fake_embed, llm_fn=llm_ok))
check("新しい出来事は0件（バッファは空）", n2 == 0, str(n2))
check("残りの説明文を作った", state2["calls"] == len(pending), f"{state2['calls']} / {len(pending)}")
check("待ち行列が空になった", wn.pending_description_count(graph2) == 0)
saved2 = json.load(open(wn.GRAPH_PATH, encoding="utf-8"))
check("全部の概念に説明文が付いた",
      all(x.get("description") for x in saved2["semantic_nodes"].values()))
check("出来事の数は増えていない", len(saved2["episodic_nodes"]) == 12)


print("[3] 何も無いときは LLM を一度も呼ばない（毎日呼ばれても静か）")
graph3 = wn.load_graph(wn.GRAPH_PATH)
state3 = {"calls": 0}


async def llm_never(prompt):
    state3["calls"] += 1
    return "呼ばれてはいけない"


n3 = run(wn.process_fact_buffer_async(graph3, buffer_path=str(buf), embed_fn=fake_embed, llm_fn=llm_never))
check("0件を返し、LLM を呼ばない", n3 == 0 and state3["calls"] == 0, f"{n3} {state3['calls']}")

print(" [3b] 説明文が作れなかった概念で止まり続けない")
write_buffer(buf, 3, start=100)
graph4 = new_graph()
state4 = {"calls": 0}


async def llm_flaky(prompt):
    state4["calls"] += 1
    if state4["calls"] == 1:
        raise RuntimeError("この概念だけ失敗")
    return "説明文"


n4 = run(wn.process_fact_buffer_async(graph4, buffer_path=str(buf), embed_fn=fake_embed, llm_fn=llm_flaky))
check("失敗した概念は飛ばして先へ進み、待ち行列は空になる",
      n4 == 3 and wn.pending_description_count(graph4) == 0, f"{n4} {wn.pending_description_count(graph4)}")


print("[4] スケジューラ: Layer0 の枝から切り離され、毎日1回・3時以降に走る")
from core.scheduler import Scheduler as TaskScheduler  # noqa: E402

layer0_src = inspect.getsource(TaskScheduler._check_layer0_compression)
check("Layer0 の枝は、もう取り込みを呼ばない",
      "process_fact_buffer_async" not in layer0_src)
check("Layer0 の枝は、生ターンを畳む処理は今まで通り持っている",
      "fold_raw_turns" in layer0_src)

loop_src = inspect.getsource(TaskScheduler._loop)
check("監視ループが取り込みを呼ぶ", "_check_wyrd_import" in loop_src)
check("呼ぶ順は Layer0・Layer1 の後（その晩に畳んだ事実も同じ回で拾う）",
      loop_src.index("_check_layer1_compression") < loop_src.index("_check_wyrd_import"))

import_src = inspect.getsource(TaskScheduler._check_wyrd_import)
check("3時より前は走らない", "now.hour < 3" in import_src)
check("実行日をファイルにも残す（再起動のたびに始まらない）",
      "_write_wyrd_done_date" in import_src and "_read_wyrd_done_date" in import_src)
check("例外を握って会話を止めない", "except Exception" in import_src)


class FakeAgent:
    agent_name = "柚月"
    llm = None

    def _get_embedding(self, text):
        return fake_embed(text)


def make_scheduler(tmp_logs):
    s = TaskScheduler.__new__(TaskScheduler)
    s.agent = FakeAgent()
    s.get_active_agent = None
    s._last_wyrd_import_date = None
    s._done_written = []
    s._read_wyrd_done_date = lambda: (s._done_written[-1] if s._done_written else None)
    s._write_wyrd_done_date = lambda d: s._done_written.append(d)
    return s


calls = {"n": 0}


async def fake_import(graph, **kw):
    calls["n"] += 1
    return 0


_real = wn.process_fact_buffer_async
wn.process_fact_buffer_async = fake_import
try:
    sch = make_scheduler(TMP_DIR)
    run(sch._check_wyrd_import(datetime(2026, 9, 21, 2, 59)))
    check("2:59 には走らない", calls["n"] == 0)
    run(sch._check_wyrd_import(datetime(2026, 9, 21, 3, 0)))
    check("3:00 に走る", calls["n"] == 1)
    run(sch._check_wyrd_import(datetime(2026, 9, 21, 9, 0)))
    run(sch._check_wyrd_import(datetime(2026, 9, 21, 22, 0)))
    check("同じ日は二度と走らない（昼の再起動で始まらない）", calls["n"] == 1, str(calls["n"]))
    sch2 = make_scheduler(TMP_DIR)
    sch2._done_written = sch._done_written          # 再起動しても実行日はファイルから引き継ぐ
    run(sch2._check_wyrd_import(datetime(2026, 9, 21, 23, 0)))
    check("再起動しても、その日ぶんは走り直さない", calls["n"] == 1, str(calls["n"]))
    run(sch2._check_wyrd_import(datetime(2026, 9, 22, 3, 0)))
    check("翌日の3時には走る", calls["n"] == 2, str(calls["n"]))
    sch3 = make_scheduler(TMP_DIR)
    sch3.agent = None
    run(sch3._check_wyrd_import(datetime(2026, 9, 23, 3, 0)))
    check("エージェントが未設定なら静かに見送る", calls["n"] == 2, str(calls["n"]))
finally:
    wn.process_fact_buffer_async = _real

TMP.cleanup()
print(f"\n{PASSED} passed, {len(FAILED)} failed")
if FAILED:
    print("failed:", FAILED)
    sys.exit(1)
