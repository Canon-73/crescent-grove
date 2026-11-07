# core/safe_write.py
"""記憶ファイルを安全に書くための小道具。

Windows では、ほかのプロセス（3時のバックアップ・ウイルス対策・エディタ・サテライト等）が
ファイルを開いているあいだ、os.replace による差し替えが「アクセスが拒否されました」
（WinError 5 / 32）で断られる。Linux と違い、読み手がいるだけで失敗する
（2026-11-02 に実験で確認。読み手が FILE_SHARE_DELETE 付きで開いていても防げない）。
以前は再試行が無く、ぶつかった瞬間の保存はそのまま失われていた。

また LETHE（event_db.json）・Wyrd（wyrd_network.json）・柚月の日記の追記は、
本物のファイルを空にしてからその場で書き直していたため、書いている途中で
落ちると中身が切れたファイルが残る構造だった。

- atomic_open / write_text_atomic: 一時ファイルに書き切ってから差し替える
  （本物のファイルが「書きかけ」になる瞬間を作らない）。保存の本流はこちら
- replace_with_retry: 差し替えを、少し待ちながらやり直す（ファイルの移動・世代交代用）
- path_lock: 同じファイルへの「読んで足して書く」を1つずつ通す（日記の追記など）

同じファイルへの保存は path_lock で1つずつ通す。待ちに入った保存のあいだに別の保存が
割り込むと、①共有の一時ファイルを相手が書き換えて、書きかけが本物に差し替わる
②古い方が後から差し替わって新しい方を上書きする、が起きうるため（2026-11-02 Codex 指摘）。
一時ファイルの名前も保存ごとに別にしてある。

消すのは「この保存が作った、名前に印の入った一時ファイル」だけ（失敗したとき）。
本物のファイルや、ほかの処理の一時ファイルを消す処理はここに置かない。
"""

import os
import threading
import time
import uuid
import weakref
from contextlib import contextmanager
from pathlib import Path

# 待ち時間の合計は約 10 秒。3時のバックアップが 37MB の wyrd_network.json を
# 読み終えるまで待てる長さ。ぶつからなければ 1 回目で通るので待たない
_RETRY_DELAYS = (0.05, 0.1, 0.2, 0.4, 0.8, 1.5, 2.0, 2.5, 3.0)

# 5: アクセス拒否 / 32: 共有違反 / 33: ロック違反
_BUSY_WINERRORS = (5, 32, 33)

# 保存先ごとの錠。RLock なのは、path_lock の中から atomic_open を呼ぶ（同じスレッドが
# 同じ錠を取り直す）ため。プロセスをまたぐ排他はしない（サーバ1プロセスの中だけ）
# 弱参照の辞書なので、誰も持っていない錠は自然に消える（日付ごとのファイル等で増え続けない）。
# 使っている間は path_lock が強参照を持つので、同時に来た保存は必ず同じ錠を取る
_locks: "weakref.WeakValueDictionary[str, threading.RLock]" = weakref.WeakValueDictionary()
_locks_guard = threading.Lock()


def _key(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _lock_for(path) -> threading.RLock:
    k = _key(path)
    with _locks_guard:
        lock = _locks.get(k)
        if lock is None:
            lock = _locks[k] = threading.RLock()
        return lock


@contextmanager
def path_lock(path):
    """同じファイルへの保存・読み書きを1つずつ通す（このプロセスの中で）。"""
    lock = _lock_for(path)
    with lock:
        yield


def _is_busy(e: OSError) -> bool:
    return isinstance(e, PermissionError) or getattr(e, "winerror", None) in _BUSY_WINERRORS


def replace_with_retry(src, dst) -> None:
    """os.replace(src, dst) を、相手がファイルを開いている間は少し待ってやり直す。

    使用中以外の失敗（場所が無い等）は待たずにそのまま例外を上げる。
    待ち切っても通らなければ最後の例外を上げる（呼び出し側の従来の扱いに任せる）。
    宛先ごとの錠を取るので、同じ宛先への差し替えは追い越さない。
    """
    with path_lock(dst):
        for i, delay in enumerate(_RETRY_DELAYS):
            try:
                os.replace(src, dst)
                if i:
                    _log(f"[safe_write] {Path(dst).name} の差し替えが {i + 1} 回目で通りました"
                         f"（ほかのプロセスが開いていた）")
                return
            except OSError as e:
                if not _is_busy(e):
                    raise
                time.sleep(delay)
        try:
            os.replace(src, dst)
        except OSError as e:
            _log(f"[safe_write] {Path(dst).name} の差し替えを約10秒待っても通せませんでした: {e}")
            raise
        _log(f"[safe_write] {Path(dst).name} の差し替えが最後の1回で通りました")


@contextmanager
def atomic_open(path, mode: str = "w", encoding: str = "utf-8"):
    """with atomic_open(p) as f: ... で書くと、抜けたときにまとめて本物と差し替える。

    with の中で例外が出たら差し替えない（本物は前の版のまま残る）。
    mode は "w" か "wb"。改行の扱いは open() の既定と同じ（Path.write_text と同じ出力になる）。
    書き始めから差し替えまで保存先の錠を持つので、同じファイルへの保存は割り込まない。
    """
    path = Path(path)
    # 保存ごとに別の名前（共有すると、待っているあいだに別の保存に書き換えられる）。
    # 保存先の名前を含めないのは、パスの長さが Windows の上限（260文字）にかからないため
    tmp = path.with_name(f".{uuid.uuid4().hex[:10]}.tmp")
    kwargs = {} if "b" in mode else {"encoding": encoding}
    with path_lock(path):
        replaced = False
        try:
            with open(tmp, mode, **kwargs) as f:
                yield f
                f.flush()
                # 電源断でも「差し替えたのに中身が空」にならないよう、差し替え前にディスクへ落とす
                os.fsync(f.fileno())
            replace_with_retry(tmp, path)
            replaced = True
        finally:
            if not replaced:
                # この保存が作った一時ファイルだけを片付ける（本物には触れない）
                try:
                    tmp.unlink()
                except OSError:
                    pass


def write_text_atomic(path, text: str, encoding: str = "utf-8") -> None:
    """Path.write_text の代わり。本物のファイルが書きかけになる瞬間を作らない。"""
    with atomic_open(path, "w", encoding=encoding) as f:
        f.write(text)


def _log(msg: str) -> None:
    try:
        from core.time_utils import tlog
        tlog(msg)
    except Exception:
        pass
