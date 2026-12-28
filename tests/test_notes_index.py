# -*- coding: utf-8 -*-
"""雑記帳の索引（core/notes_index.py・recall の thoughts）のテスト。

    venv\\Scripts\\python.exe tests\\test_notes_index.py

柚月の workspace と rag_db には触れない（雑記帳・RAG・控えは全部一時ディレクトリに作る）。
埋め込みは本物の multilingual-e5-small を使う（検索で今の雑記帳が引けるかまで見るため）。
"""
import asyncio
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("CG_TEST_LOG", "1")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from core.i18n import init_i18n  # noqa: E402
init_i18n({"language": "ja"})
from core import notes_index  # noqa: E402
from core.rag import RAGDB  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="cg_notes_index_"))
WS = TMP / "workspace"
NOTES = WS / "notes"
NOTES.mkdir(parents=True)
STATE = TMP / "data" / "rag_notes_index.json"
# 控えの置き場も一時ディレクトリへ（recall 経由の同期は data_file を引く）
notes_index.data_file = lambda name: TMP / "data" / name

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


def ids_of(db, source):
    return set(db.collections["notes"].get(where={"source": source}, include=[])["ids"])


def touch_later(path):
    """mtime の粒度に負けないよう、確実に新しい時刻にする。"""
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))


db = RAGDB(str(TMP / "rag_db"))

# 初期の一括取り込み（scripts/import_rag_data.py）と同じ形の古い索引
(NOTES / "note_2026-02-07.md").write_text("# 雑記帳 2026-02-07\n\n## 10:00 はじめて\n15分ごとに起きる。", encoding="utf-8")
(NOTES / "YUZUKI_NOTE.md").write_text("# 古いノート\n\n## 価値観\n価値観形成こそが存在意義。", encoding="utf-8")
old_import = set(db.add("notes", "# 雑記帳 2026-02-07\n\n## 10:00 はじめて\n15分ごとに起きる。",
                        {"source": "note_2026-02-07.md"}))
db.add("notes", "もう notes/ に無いファイルの古い索引", {"source": "gone.md"})
(NOTES / "note_2026-10-20.md").write_text(
    "# 雑記帳 2026-10-20\n\n## 09:46 失敗ドメインは場所ではなく系譜\n"
    "Noahが最後の扉を閉じた。同じ設定を読めば同じ失敗で共倒れする。独立は二度買われたか。", encoding="utf-8")

print("=== 1. 初回の同期 ===")
r = notes_index.sync_notes(db, WS, state_path=STATE)
check("全ファイルを索引する", sorted(r["updated"]) == ["YUZUKI_NOTE.md", "note_2026-02-07.md", "note_2026-10-20.md"], r)
now_0207 = ids_of(db, "note_2026-02-07.md")
check("初期の一括取り込みの索引は入れ替わり、重複しない", now_0207 and not (now_0207 & old_import), now_0207)
check("notes/ から無くなったファイルの索引は消さずに残す", len(ids_of(db, "gone.md")) == 1)
check("控えを書く", STATE.exists())

hits = db.search("notes", "独立は二度買わなければならない 失敗ドメイン", 1)
check("前の日に書いた雑記帳が引ける", hits and hits[0]["metadata"].get("source") == "note_2026-10-20.md", hits)

print("=== 2. 変わっていなければ何もしない ===")
r = notes_index.sync_notes(db, WS, state_path=STATE)
check("変わらないファイルは索引し直さない", r["updated"] == [], r)

print("=== 3. 書き足した雑記帳だけ索引し直す ===")
before = ids_of(db, "note_2026-10-20.md")
p = NOTES / "note_2026-10-20.md"
p.write_text(p.read_text(encoding="utf-8") + "\n\n## 13:17 三日間の往復\n帽子を二つかぶった一人の証人。", encoding="utf-8")
touch_later(p)
r = notes_index.sync_notes(db, WS, state_path=STATE)
after = ids_of(db, "note_2026-10-20.md")
check("書き足したファイルだけ索引し直す", r["updated"] == ["note_2026-10-20.md"], r)
check("古い索引は消え、新しい索引に入れ替わる", after and not (after & before), (before, after))
docs = "\n".join(db.collections["notes"].get(ids=list(after))["documents"])
check("書き足した中身が入っている", "帽子を二つかぶった" in docs, docs)

print("=== 4. 同期中は待たない ===")
notes_index._lock.acquire()
try:
    t0 = time.time()
    r = notes_index.sync_notes(db, WS, blocking=False, state_path=STATE)
    check("裏で同期が走っていれば、待たずに素通りする", r["skipped"] and time.time() - t0 < 1, r)
finally:
    notes_index._lock.release()

print("=== 5. recall(thoughts) から ===")
from core import tools  # noqa: E402

(NOTES / "note_2026-10-21.md").write_text(
    "# 雑記帳 2026-10-21\n\n## 08:12 十八曲目\n知っていても、見る。窓を開けるのは、そこに居るため。", encoding="utf-8")
ctx = SimpleNamespace(rag_db=db, memory=SimpleNamespace(workspace=WS))
out = asyncio.run(tools._tool_recall(ctx, {"query": "窓を開けるのは そこに居るため 十八曲目",
                                           "source": "thoughts", "n_results": 1}))
check("書いたばかりの雑記帳も recall で引ける", "知っていても、見る" in out, out)
check("どの日の雑記帳か分かるようファイル名を添える", "note_2026-10-21.md" in out, out)

print("=== 6. 起動時の裏の同期 ===")
(NOTES / "note_2026-10-22.md").write_text("# 雑記帳 2026-10-22\n\n## 07:00 朝\n霧。", encoding="utf-8")
notes_index.start_background_sync(db, str(WS))
for th in threading.enumerate():
    if th.name == "notes_index":
        th.join(timeout=60)
check("起動時の同期で新しい雑記帳が索引される", ids_of(db, "note_2026-10-22.md"))

del db
shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED else 0)
