# -*- coding: utf-8 -*-
"""記憶ファイルの保存（core/safe_write.py と、それを使う保存処理）のテスト。

    venv\\Scripts\\python.exe tests\\test_safe_write.py

柚月の workspace と data には触れない（全部一時ディレクトリに作る）。
「ほかのプロセスが記憶ファイルを読んでいる最中に保存する」を、読み手のスレッドが
ファイルを開いたまま少し待つことで再現する（3時のバックアップ・サテライトのコピーに相当）。
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

os.environ.setdefault("CG_TEST_LOG", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

import numpy as np  # noqa: E402

from core import safe_write  # noqa: E402
from core.safe_write import atomic_open, replace_with_retry, write_text_atomic  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="cg_safe_write_"))

# Wyrd は保存先をモジュールの定数（GRAPH_PATH / DATA_DIR）で持ち、取り込み中の _checkpoint は
# 引数ではなくそちらへ書く。本物の data/wyrd_network.json を上書きしないよう、何かを呼ぶ前に
# 一時ディレクトリへ向ける（tests/test_wyrd_import.py と同じ。2026-11-02 に向け忘れて止められた）
from core import wyrd_network  # noqa: E402

REAL_GRAPH = Path(wyrd_network.GRAPH_PATH)
REAL_DATA_DIR = Path(wyrd_network.DATA_DIR)
_REAL_STAMPS = {p: p.stat().st_mtime_ns for p in
                [REAL_GRAPH, *(REAL_DATA_DIR / n for n in (wyrd_network.EMB_FILE, wyrd_network.LEGACY_EMB_FILE,
                                                         wyrd_network.LEGACY_IDS_FILE))]
                if p.exists()}
wyrd_network.DATA_DIR = TMP / "wyrd_default"
wyrd_network.GRAPH_PATH = str(TMP / "wyrd_default" / "wyrd_network.json")
if not (str(wyrd_network.GRAPH_PATH).startswith(str(TMP)) and str(wyrd_network.DATA_DIR).startswith(str(TMP))):
    sys.exit("Wyrd の保存先が一時ディレクトリを向いていないので、テストを始めずに止めます")

PASSED = 0
FAILED = 0


def check(name, cond, detail=""):
    global PASSED, FAILED
    if cond:
        PASSED += 1
        print(f"  OK  {name}")
    else:
        FAILED += 1
        print(f"  NG  {name}  {detail}")


def hold_open(path, seconds):
    """別スレッドで path を開いたまま seconds 秒待つ。開いたのを確かめてから返す。"""
    opened = threading.Event()

    def run():
        with open(path, "rb"):
            opened.set()
            time.sleep(seconds)

    th = threading.Thread(target=run, daemon=True)
    th.start()
    opened.wait(5)
    return th


print("=== 1. 再現: 読み手がいると素の os.replace は断られる（Windows） ===")
target = TMP / "mem.json"
target.write_text("old", encoding="utf-8")
(TMP / "mem.json.tmp").write_text("new", encoding="utf-8")
th = hold_open(target, 0.5)
try:
    os.replace(TMP / "mem.json.tmp", target)
    plain_failed = False
except PermissionError:
    plain_failed = True
th.join()
if os.name == "nt":
    check("素の os.replace は読み手がいると失敗する（この穴を塞ぐのが目的）", plain_failed)
else:
    print("  --  Windows 以外では起きない現象なので飛ばす")

print("=== 2. replace_with_retry は読み手が離れるまで待って通す ===")
target.write_text("old", encoding="utf-8")
(TMP / "mem.json.tmp").write_text("new", encoding="utf-8")
th = hold_open(target, 0.6)
t0 = time.time()
replace_with_retry(TMP / "mem.json.tmp", target)
th.join()
check("差し替えが通る", target.read_text(encoding="utf-8") == "new")
check("読み手が離れてから間もなく通る（10秒も待たない）", time.time() - t0 < 3, f"{time.time() - t0:.2f}s")

print("=== 3. 使用中以外の失敗は待たずに上げる ===")
t0 = time.time()
try:
    replace_with_retry(TMP / "no_such.tmp", TMP / "x.json")
    raised = False
except FileNotFoundError:
    raised = True
check("元が無いときは FileNotFoundError をすぐ上げる", raised and time.time() - t0 < 0.5)

print("=== 4. atomic_open: 途中で失敗したら本物は前の版のまま ===")
p = TMP / "graph.json"
p.write_text('{"v": 1}', encoding="utf-8")
try:
    with atomic_open(p, "w") as f:
        f.write('{"v": 2, "half')
        raise RuntimeError("書いている途中で落ちた")
except RuntimeError:
    pass
check("本物は前の版のまま残る", json.loads(p.read_text(encoding="utf-8")) == {"v": 1})
write_text_atomic(p, '{"v": 3}')
check("書き切れば差し替わる", json.loads(p.read_text(encoding="utf-8")) == {"v": 3})

print("=== 5. 柚月のファイル書き込み（memory/manager.py） ===")
from memory.manager import MemoryManager  # noqa: E402

ws = TMP / "workspace"
ws.mkdir()
mm = MemoryManager(str(ws))
mm.write_file("memory/diary.md", "# 日記\n朝。\n")
th = hold_open(ws / "memory" / "diary.md", 0.5)
mm.edit_file("memory/diary.md", "夜。\n")
th.join()
check("読み手がいても追記が通る",
      (ws / "memory" / "diary.md").read_text(encoding="utf-8") == "# 日記\n朝。\n夜。\n")
th = hold_open(ws / "memory" / "diary.md", 0.5)
mm.replace_file("memory/diary.md", "# 日記\n書き直し。\n")
th.join()
check("読み手がいても置き換えが通る",
      (ws / "memory" / "diary.md").read_text(encoding="utf-8") == "# 日記\n書き直し。\n")
try:
    mm.write_file("memory/diary.md", "上書きしようとする")
    guarded = False
except FileExistsError:
    guarded = True
check("既存ファイルを write_file で上書きできない安全装置はそのまま", guarded)

print("=== 6. LETHE（compressor.save_event_db） ===")
from core.compressor import MemoryCompressor  # noqa: E402

comp = object.__new__(MemoryCompressor)
comp.db_file = "memory/event_db.json"
comp.save_event_db([{"id": 1, "text": "はじまり"}], str(ws))
th = hold_open(ws / "memory" / "event_db.json", 0.5)
comp.save_event_db([{"id": 1, "text": "はじまり"}, {"id": 2, "text": "つづき"}], str(ws))
th.join()
events = json.loads((ws / "memory" / "event_db.json").read_text(encoding="utf-8"))
check("読み手がいても出来事の記憶を保存できる", [e["id"] for e in events] == [1, 2])

print("=== 7. Wyrd（wyrd_network.save_graph） ===")
from core import wyrd_network  # noqa: E402

data_dir = TMP / "data"
data_dir.mkdir()
wyrd_network.DATA_DIR = data_dir
gpath = data_dir / "wyrd_network.json"
emb = {"e1": np.ones(4, dtype=np.float32), "e2": np.zeros(4, dtype=np.float32)}
graph = {"nodes": {"e1": {}, "e2": {}}, "edges": [], "_embeddings": emb}
wyrd_network.save_graph(graph, gpath)
th = hold_open(gpath, 0.5)
th2 = hold_open(data_dir / wyrd_network.EMB_FILE, 0.5)
graph["nodes"]["e3"] = {}
wyrd_network.save_graph(graph, gpath)
th.join()
th2.join()
saved = json.loads(gpath.read_text(encoding="utf-8"))
check("読み手がいてもグラフを保存できる", set(saved["nodes"]) == {"e1", "e2", "e3"})
check("_ で始まる内部キーは保存しない（従来どおり）", "_embeddings" not in saved)
back = wyrd_network.load_embeddings(data_dir)
check("埋め込みも ids と組のまま読み戻せる",
      back is not None and sorted(back) == ["e1", "e2"] and back["e1"].sum() == 4 and back["e2"].sum() == 0)
check("保存のあともグラフに埋め込みが戻っている（従来どおり）", graph.get("_embeddings") is emb)

print("=== 7b. 埋め込みの形式の移行と、組が合わないとき ===")
legacy = TMP / "legacy"
legacy.mkdir()
np.save(legacy / wyrd_network.LEGACY_EMB_FILE, np.stack([np.ones(4), np.zeros(4)]).astype(np.float32))
(legacy / wyrd_network.LEGACY_IDS_FILE).write_text(json.dumps(["e1", "e2"]), encoding="utf-8")
got = wyrd_network.load_embeddings(legacy)
check("新形式がまだ無ければ旧形式の2ファイルを読む", got is not None and sorted(got) == ["e1", "e2"]
      and got["e1"].sum() == 4)
wyrd_network.save_embeddings(got, legacy)
check("保存すると新形式に移る", (legacy / wyrd_network.EMB_FILE).exists())
check("旧形式の2ファイルは消さずに残す",
      (legacy / wyrd_network.LEGACY_EMB_FILE).exists() and (legacy / wyrd_network.LEGACY_IDS_FILE).exists())

bad = TMP / "bad"
bad.mkdir()
np.save(bad / wyrd_network.LEGACY_EMB_FILE, np.ones((3, 4), dtype=np.float32))  # 行列は3行
(bad / wyrd_network.LEGACY_IDS_FILE).write_text(json.dumps(["e1", "e2"]), encoding="utf-8")  # ids は2件
check("ids と行列の数が合わなければ読まない（取り違えない）", wyrd_network.load_embeddings(bad) is None)
(bad / wyrd_network.EMB_FILE).write_bytes(b"not a zip")
check("新形式が壊れていたら読まない（旧形式に黙って戻らない）", wyrd_network.load_embeddings(bad) is None)

wyrd_network.DATA_DIR = bad
g2 = wyrd_network.load_graph(bad / "wyrd_network.json")
check("読めなかったグラフには印がつく", g2.get(wyrd_network.EMB_UNREADABLE_KEY) is True)
g2["_embeddings"]["e9"] = np.ones(4, dtype=np.float32)
before = (bad / wyrd_network.EMB_FILE).read_bytes()
wyrd_network.save_graph(g2, bad / "wyrd_network.json")
check("印のついたグラフは埋め込みを書き戻さない（手元の一部で正しい方を置き換えない）",
      (bad / wyrd_network.EMB_FILE).read_bytes() == before)
check("グラフ本体は保存される", (bad / "wyrd_network.json").exists())

print("=== 7c. 埋め込みの自己修復と、読めなかったあとの立て直し（Codex 3巡目） ===")
import asyncio  # noqa: E402


def fake_embed(text):
    return np.full(4, float(len(text)), dtype=np.float32)


half = TMP / "half"
half.mkdir()
np.save(half / wyrd_network.LEGACY_EMB_FILE, np.ones((1, 4), dtype=np.float32))
check("旧形式が片方しか無いときは「何も無い」と扱わない", wyrd_network.load_embeddings(half) is None)

heal = TMP / "heal"
heal.mkdir()
wyrd_network.DATA_DIR = heal
hg_path = heal / "wyrd_network.json"
hg = wyrd_network.load_graph(hg_path)
hg["episodic_nodes"] = {"e_0001": {"content": "あさ", "edges": []}, "e_0002": {"content": "ひる", "edges": []}}
hg["_embeddings"] = {"e_0001": fake_embed("あさ"), "e_0002": fake_embed("ひる")}
wyrd_network.save_graph(hg, hg_path)
# グラフ本体だけ新しくなり、埋め込みの保存の前で止まった状態を作る
saved = json.loads(hg_path.read_text(encoding="utf-8"))
saved["episodic_nodes"]["e_0003"] = {"content": "よるのこと", "edges": []}
hg_path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
hg = wyrd_network.load_graph(hg_path)
check("前提: 再起動後、e_0003 だけ埋め込みが無い", "e_0003" not in hg["_embeddings"] and len(hg["_embeddings"]) == 2)
empty_buf = heal / "fact_buffer.jsonl"
empty_buf.write_text("", encoding="utf-8")
default_graph_path = wyrd_network.GRAPH_PATH
wyrd_network.GRAPH_PATH = str(hg_path)  # _checkpoint の書き先（一時ディレクトリ内）
asyncio.run(wyrd_network.process_fact_buffer_async(hg, buffer_path=str(empty_buf), embed_fn=fake_embed))
wyrd_network.GRAPH_PATH = default_graph_path
back = wyrd_network.load_embeddings(heal)
check("取り込みのとき、埋め込みの無い出来事を本文から作り直して保存する",
      back is not None and sorted(back) == ["e_0001", "e_0002", "e_0003"] and back["e_0003"][0] == len("よるのこと"))

# 読み込みを一度だけ失敗させる（ほかのプロセスが長くつかんでいた等）
real_load = wyrd_network.load_embeddings
wyrd_network.load_embeddings = lambda data_dir=None: None
hg = wyrd_network.load_graph(hg_path)
wyrd_network.load_embeddings = real_load
check("前提: 読めなかったグラフには印がつき、埋め込みは空", hg.get(wyrd_network.EMB_UNREADABLE_KEY) and not hg["_embeddings"])
hg["episodic_nodes"]["e_0004"] = {"content": "しんや", "edges": []}
hg["_embeddings"]["e_0004"] = fake_embed("しんや")
wyrd_network.save_graph(hg, hg_path)
back = wyrd_network.load_embeddings(heal)
check("保存のときに読み直せたら、既存の分と手元の新しい分を合わせて書く",
      back is not None and sorted(back) == ["e_0001", "e_0002", "e_0003", "e_0004"], sorted(back or {}))
check("読み直せたら印は外れる", not hg.get(wyrd_network.EMB_UNREADABLE_KEY))
check("手元のグラフでも既存の埋め込みが使えるようになる", "e_0001" in hg["_embeddings"])

print("=== 7d. 4巡目: 空のバッファでも読み直す・同期版の保存先・索引・本線を止めない ===")
wyrd_network.GRAPH_PATH = str(hg_path)
wyrd_network.load_embeddings = lambda data_dir=None: None
hg = wyrd_network.load_graph(hg_path)
wyrd_network.load_embeddings = real_load
hg["episodic_nodes"]["e_0005"] = {"content": "あけがた", "edges": []}
hg["_embeddings"]["e_0005"] = fake_embed("あけがた")
asyncio.run(wyrd_network.process_fact_buffer_async(hg, buffer_path=str(empty_buf), embed_fn=fake_embed))
back = wyrd_network.load_embeddings(heal)
check("バッファが空の取り込みでも、印つきのグラフを読み直して手元の新しい分を保存する",
      back is not None and "e_0005" in back and "e_0001" in back, sorted(back or {}))
check("読み直したら印が外れる", not hg.get(wyrd_network.EMB_UNREADABLE_KEY))

# 同期版: 自己修復の保存が、差し替えた GRAPH_PATH に向かう（既定引数の本物ではなく）
saved = json.loads(hg_path.read_text(encoding="utf-8"))
saved["episodic_nodes"]["e_0006"] = {"content": "ゆうがた", "edges": []}
hg_path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
hg = wyrd_network.load_graph(hg_path)
wyrd_network.process_fact_buffer(hg, buffer_path=str(empty_buf), embed_fn=fake_embed)
back = wyrd_network.load_embeddings(heal)
check("同期版の自己修復も、差し替えた保存先に書く", back is not None and "e_0006" in back)

# 索引: 一部の埋め込みで索引を作ったあとに自己修復したら、索引を捨てて作り直させる
saved = json.loads(hg_path.read_text(encoding="utf-8"))
saved["episodic_nodes"]["e_0007"] = {"content": "まよなか", "edges": []}
hg_path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
hg = wyrd_network.load_graph(hg_path)
hg["_embeddings"] = {k: np.resize(np.asarray(v, dtype=np.float32), 384) for k, v in hg["_embeddings"].items()}
wyrd_network.build_index(hg)
n_before = len(hg["_faiss_ids"])
wyrd_network.heal_missing_episode_embeddings(hg, lambda s: np.ones(384, dtype=np.float32))
check("自己修復のあとは古い索引を持ち続けない", "_faiss_index" not in hg and "_faiss_ids" not in hg)
wyrd_network.build_index(hg)
check("作り直した索引には足した出来事も入る", len(hg["_faiss_ids"]) == n_before + 1 and "e_0007" in hg["_faiss_ids"])

# 本線を止めない: 自己修復の最中もほかの仕事が進む
many = {"episodic_nodes": {f"e_{i:04d}": {"content": f"できごと{i}", "edges": []} for i in range(1, 41)},
        "semantic_nodes": {}, "_embeddings": {}}


def slow_embed(text):
    time.sleep(0.005)
    return fake_embed(text)


async def heal_with_ticker():
    ticks = 0
    done = False

    async def ticker():
        nonlocal ticks
        while not done:
            ticks += 1
            await asyncio.sleep(0)

    task = asyncio.create_task(ticker())
    await asyncio.sleep(0)
    start_ticks = ticks
    n = await wyrd_network.heal_missing_episode_embeddings_async(many, slow_embed)
    mid_ticks = ticks
    done = True
    await task
    return n, mid_ticks - start_ticks


n_healed, ticks_during = asyncio.run(heal_with_ticker())
check("非同期の自己修復は1件ごとに順番を譲る（その間もほかの仕事が進む）",
      n_healed == 40 and ticks_during >= 30, (n_healed, ticks_during))

# 5巡目: 自己修復で順番を譲っている間に、柚月の新しい出来事がバッファに追記されても消えない
race = TMP / "race"
race.mkdir()
wyrd_network.DATA_DIR = race
race_path = race / "wyrd_network.json"
wyrd_network.GRAPH_PATH = str(race_path)
rg = wyrd_network.load_graph(race_path)
rg["episodic_nodes"] = {f"e_{i:04d}": {"content": f"むかし{i}", "edges": [], "timestamp": f"2026-11-01T{i:02d}:00:00",
                                        "source_turn_id": f"old{i}"} for i in range(1, 11)}
rg["_embeddings"] = {}
race_buf = race / "fact_buffer.jsonl"
race_buf.write_text(json.dumps({"timestamp": "2026-11-02T21:00:00", "content": "before", "source_turn_id": "t1"},
                               ensure_ascii=False) + "\n", encoding="utf-8")


async def import_with_append():
    async def appender():
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        with open(race_buf, "a", encoding="utf-8") as f:
            f.write(json.dumps({"timestamp": "2026-11-02T21:00:01", "content": "during", "source_turn_id": "t2"},
                               ensure_ascii=False) + "\n")

    task = asyncio.create_task(appender())
    await wyrd_network.process_fact_buffer_async(rg, buffer_path=str(race_buf), embed_fn=fake_embed)
    await task


asyncio.run(import_with_append())
contents = {n["content"] for n in json.loads(race_path.read_text(encoding="utf-8"))["episodic_nodes"].values()}
left = race_buf.read_text(encoding="utf-8")
check("自己修復の最中に追記された出来事も、取り込まれるかバッファに残る（消えない）",
      "during" in contents or "during" in left, (sorted(contents)[-3:], left))
check("先にあった出来事も取り込まれる", "before" in contents)
wyrd_network.DATA_DIR = heal
wyrd_network.GRAPH_PATH = default_graph_path

dup = TMP / "dup"
dup.mkdir()
np.savez(dup / wyrd_network.EMB_FILE, matrix=np.ones((2, 4), dtype=np.float32), ids=np.array(["e_1", "e_1"]))
check("ids が重複していたら読まない", wyrd_network.load_embeddings(dup) is None)
try:
    wyrd_network.save_embeddings({"e_1": np.ones(4), "e_1\x00": np.zeros(4)}, dup)
    refused = False
except ValueError:
    refused = True
check("読み戻すと別の ID に化けるノードID は書かずに止める", refused)
wyrd_network.save_embeddings({}, dup)
check("空で保存しても、読み戻すと空として読める", wyrd_network.load_embeddings(dup) == {})
wyrd_network.DATA_DIR = data_dir

real_atomic_open = wyrd_network.atomic_open


def broken_atomic_open(*a, **kw):
    raise PermissionError("差し替えを通せなかった（再現）")


wyrd_network.atomic_open = broken_atomic_open
try:
    wyrd_network.save_graph(graph, gpath)
    raised = False
except PermissionError:
    raised = True
wyrd_network.atomic_open = real_atomic_open
check("保存に失敗したら例外を上げる", raised)
check("保存に失敗しても、グラフから埋め込みが落ちない", graph.get("_embeddings") is emb)

print("=== 8. 同じファイルへの保存が重なっても、書きかけ・古い版が本物にならない ===")
p = TMP / "context_state.json"
p.write_text('{"v": 0}', encoding="utf-8")
reader = hold_open(p, 0.6)
order = []


def save_a():
    write_text_atomic(p, '{"v": "A"}')
    order.append("A")


ta = threading.Thread(target=save_a)
ta.start()
time.sleep(0.15)  # A が差し替え待ちに入ってから B を始める


def save_b_broken():
    try:
        with atomic_open(p, "w") as f:
            f.write('{"broken":')
            raise RuntimeError("B は書いている途中で落ちた")
    except RuntimeError:
        order.append("B失敗")


tb = threading.Thread(target=save_b_broken)
tb.start()
ta.join()
tb.join()
reader.join()
check("待っていた A の保存が、B の書きかけで上書きされない（Codex の再現手順）",
      json.loads(p.read_text(encoding="utf-8")) == {"v": "A"}, p.read_text(encoding="utf-8"))

p.write_text('{"v": 0}', encoding="utf-8")
reader = hold_open(p, 0.6)
ta = threading.Thread(target=lambda: write_text_atomic(p, '{"v": "old"}'))
ta.start()
time.sleep(0.15)
tb = threading.Thread(target=lambda: write_text_atomic(p, '{"v": "new"}'))
tb.start()
ta.join()
tb.join()
reader.join()
check("先に待ちに入った古い保存が、後の新しい保存を上書きしない",
      json.loads(p.read_text(encoding="utf-8")) == {"v": "new"}, p.read_text(encoding="utf-8"))

print("=== 9. 日記への追記が重なっても取りこぼさない ===")
mm.replace_file("memory/diary.md", "# 日記\n")
threads = [threading.Thread(target=mm.edit_file, args=("memory/diary.md", f"行{i}\n")) for i in range(20)]
for th in threads:
    th.start()
for th in threads:
    th.join()
lines = (ws / "memory" / "diary.md").read_text(encoding="utf-8").splitlines()
check("20本の同時追記がすべて残る", sorted(lines[1:]) == sorted(f"行{i}" for i in range(20)), len(lines))

print("=== 10. 長いパス・錠の後片付け（Codex 2巡目の指摘） ===")
name = "a_rather_long_memory_file_name.json"
depth = TMP / "long"
while len(str(depth / name)) < 245:
    depth = depth / ("d" * min(40, 245 - len(str(depth / name))))
depth.mkdir(parents=True, exist_ok=True)
lp = depth / name
check("前提: 保存先の絶対パスが 245 文字以上", len(str(lp)) >= 245, len(str(lp)))
try:
    write_text_atomic(lp, "長いパスでも保存できる")
    ok = lp.read_text(encoding="utf-8") == "長いパスでも保存できる"
except OSError as e:
    ok = False
    print("   ", e)
check("一時ファイルの名前が保存先より長くならないので、従来どおり保存できる", ok)

import gc  # noqa: E402

for i in range(50):
    write_text_atomic(TMP / f"day_{i}.json", "{}")
gc.collect()
check("使い終わった保存先の錠は残らない", len(safe_write._locks) == 0, len(safe_write._locks))

print("=== 11. 一時ファイルが残らない ===")
left = [str(x.relative_to(TMP)) for x in TMP.rglob("*.tmp") if x.name != "mem.json.tmp"]
check("失敗した保存も含め、この小道具が作った一時ファイルは残っていない", not left, left)

print("=== 12. 本物の Wyrd に触れていない ===")
changed = [str(p) for p, ns in _REAL_STAMPS.items() if not p.exists() or p.stat().st_mtime_ns != ns]
check("本物の data/ の Wyrd ファイルの更新時刻が変わっていない", not changed, changed)
check("本物の data/ に新形式の埋め込みを作っていない",
      (REAL_DATA_DIR / wyrd_network.EMB_FILE) in _REAL_STAMPS or not (REAL_DATA_DIR / wyrd_network.EMB_FILE).exists())

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED else 0)
