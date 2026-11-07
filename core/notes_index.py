"""雑記帳（workspace/notes/*.md）を RAG の notes コレクションへ索引し続ける。

recall(source="thoughts") の検索先は notes コレクションだが、2026-10-22 まで中身は
scripts/import_rag_data.py で初期に一度だけ取り込んだ古い雑記帳しか無く、note_quill で
その後に書いた雑記帳は一件も索引されていなかった（10/21、前日の雑記帳を探して古いメモだけが返った）。

ここでは、前回から変わったファイルだけを索引し直す。
- 起動直後に裏で一度まわす（初回は全ファイル。数分かかることがある）
- recall で thoughts を引く直前にもまわす（ふだんは今日の雑記帳だけなので一瞬）。
  裏でまわっている最中なら待たずに、いま入っている索引で探す

原文の雑記帳には触らない。索引は「新しいものを足してから古いものを消す」順にするので、
途中で止まっても重複するだけで、抜けはしない。notes/ から無くなったファイルの索引は消さずに残す。
"""
from core.safe_write import write_text_atomic
import json
import os
import threading
import uuid
from pathlib import Path

from core.paths import data_file
from core.time_utils import tlog

COLLECTION = "notes"
STATE_NAME = "rag_notes_index.json"

_lock = threading.Lock()


def _load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data.get("files"), dict):
            return data
    except (OSError, ValueError, AttributeError):
        pass
    return {"version": 1, "files": {}}


def _save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(state, ensure_ascii=False, indent=1))


def _old_ids(collection, name: str, entry) -> list:
    """そのファイルの今の索引の ID。控えに無ければ（初期の一括取り込みぶん）source で探す。"""
    if entry and entry.get("ids") is not None:
        return list(entry["ids"])
    found = collection.get(where={"source": name}, include=[])
    return list(found.get("ids") or [])


def sync_notes(rag_db, workspace, blocking: bool = True, state_path=None) -> dict:
    """変わった雑記帳だけ索引し直す。{"updated": [...], "skipped": bool}。

    blocking=False で別の同期が走っていれば、何もせず skipped=True を返す。
    """
    if rag_db is None or COLLECTION not in getattr(rag_db, "collections", {}):
        return {"updated": [], "skipped": True}
    if not _lock.acquire(blocking=blocking):
        return {"updated": [], "skipped": True}
    try:
        notes_dir = Path(workspace) / "notes"
        state_path = Path(state_path) if state_path else data_file(STATE_NAME)
        state = _load_state(state_path)
        files = state["files"]
        collection = rag_db.collections[COLLECTION]
        updated = []
        for path in sorted(notes_dir.glob("*.md")) if notes_dir.is_dir() else []:
            name = path.name
            try:
                st = path.stat()
                entry = files.get(name)
                if entry and entry.get("mtime_ns") == st.st_mtime_ns and entry.get("size") == st.st_size:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                old = _old_ids(collection, name, entry)
                new = rag_db.add(COLLECTION, text, {"source": name}, doc_id=uuid.uuid4().hex) \
                    if text.strip() else []
                if old:     # 新しい ID は毎回作り直すので、古い ID と重ならない
                    collection.delete(ids=old)
                files[name] = {"mtime_ns": st.st_mtime_ns, "size": st.st_size, "ids": new}
                _save_state(state_path, state)
                updated.append(name)
            except Exception as e:
                # 1ファイルで躓いても、残りの雑記帳の索引は進める（次回また試す）
                tlog(f"[notes_index] {name} の索引に失敗: {type(e).__name__}: {e}")
        if updated:
            tlog(f"[notes_index] 雑記帳の索引を更新: {len(updated)} 件")
        return {"updated": updated, "skipped": False}
    finally:
        _lock.release()


def start_background_sync(rag_db, workspace) -> None:
    """起動直後に裏で一度まわす（初回の全件は時間がかかるので、起動や応答を待たせない）。"""
    if rag_db is None:
        return

    def _run():
        try:
            sync_notes(rag_db, workspace)
        except Exception as e:
            tlog(f"[notes_index] 起動時の同期に失敗: {type(e).__name__}: {e}")

    threading.Thread(target=_run, name="notes_index", daemon=True).start()
