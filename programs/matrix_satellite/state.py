# -*- coding: utf-8 -*-
"""
ローカル状態・設定・プロセス間ロック

置き場はプロジェクト統一方針どおり workspace/program_data/matrix_satellite/。

  state.json     端末の身元（setup_login.py が書く）・同期位置・受信箱・送信待ちなど
  config.json    連絡先（受け取ってよい相手）と見に行く間隔。カノンが編集する
  crypto_store/  暗号の鍵の保管庫（matrix-nio の SQLite）。**消すと別の端末になる**
  history/       相手ごとのやり取りの控え（JSON Lines・追記のみ・消さない）
  matrix.lock    nio を使うコマンドを1つずつに並べるロック

パスは呼ばれた時に CG_WORKSPACE から組み立てる（テストが一時ディレクトリへ差し替えるため）。
"""
import contextlib
import json
import os
import re
import time
from datetime import datetime, timezone

try:
    import msvcrt  # Windows
except ImportError:  # POSIX
    msvcrt = None
    import fcntl


_PROG_DIR = os.path.dirname(os.path.abspath(__file__))

# 二重受け取りを防ぐために覚えておく event_id の数
SEEN_KEEP = 2000
# カノン向け診断の記録（読めなかったメッセージ・取りこぼしの疑い）
UNDECRYPTABLE_KEEP = 100
GAPS_KEEP = 50

DEFAULT_POLL_MIN = 10

USER_ID_RE = re.compile(r"^@[^:\s]+:\S+$")


def data_dir():
    ws = os.environ.get("CG_WORKSPACE", _PROG_DIR)
    return os.path.join(ws, "program_data", "matrix_satellite")


def state_path():
    return os.path.join(data_dir(), "state.json")


def config_path():
    return os.path.join(data_dir(), "config.json")


def store_dir():
    return os.path.join(data_dir(), "crypto_store")


def history_dir():
    return os.path.join(data_dir(), "history")


def lock_path():
    return os.path.join(data_dir(), "matrix.lock")


def _ensure_dir():
    os.makedirs(data_dir(), exist_ok=True)


# ------------------------------------------------------------------ ロック

class LockBusy(Exception):
    """別プロセスが Matrix を使用中。柚月向けの文言への整形は main.py が行う。"""


def _try_lock(f):
    """ノンブロッキングでロックを試す。取れたら True。"""
    try:
        if msvcrt:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(f):
    try:
        if msvcrt:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


@contextlib.contextmanager
def matrix_lock(timeout=30):
    """
    nio を使うコマンド全体を挟むプロセス間ロック。

    scheduler の見回り（poll）と柚月の send が同時に走ると、同じ鍵の保管庫を
    2つのプロセスが開くことになる。使い捨ての鍵（one-time key）の払い出しが
    食い違うと、相手との暗号のやり取りが噛み合わなくなる。state.json の
    read-modify-write の食い違い（受信箱の消失）も同じロックで防ぐ。
    ロックはプロセス終了で OS が必ず解放するので、クラッシュしても残らない。
    """
    _ensure_dir()
    f = open(lock_path(), "a+")
    try:
        deadline = time.monotonic() + timeout
        while not _try_lock(f):
            if time.monotonic() > deadline:
                raise LockBusy()
            time.sleep(0.2)
        try:
            yield
        finally:
            _unlock(f)
    finally:
        f.close()


# ------------------------------------------------------------------ state.json

def default_state():
    return {
        "version": 1,
        # setup_login.py が書く端末の身元 {user_id, device_id, homeserver, device_name, setup_at}
        "account": {},
        # 同期位置。受信箱と同じ保存で進める（位置だけ進んで受信箱が消える隙間を作らない）
        "next_batch": "",
        # 相手の user_id → やり取りに使う部屋の room_id
        "rooms": {},
        # 相手の user_id → joined / invited / none（最後に確かめた時点）
        "room_status": {},
        # 連絡先からの招待で、まだ入れていない部屋 {room_id: inviter}
        "pending_invites": {},
        # 連絡先以外からの招待（入らない。カノン向けの記録）{room_id: {inviter, at}}
        "ignored_invites": {},
        # まだ柚月に届けていないメッセージ
        "inbox": [],
        # 相手が部屋に来ていない等で、道具側が預かっている送信
        "outbox": [],
        # 鍵待ちで読めていないメッセージ（生のイベントを持っておき、鍵が届いたら読む）
        "pending_decrypt": [],
        # 長く待っても鍵が届かなかったもの（カノン向けの記録）
        "undecryptable": [],
        "seen": [],
        # 同期の隙間（timeline.limited）が起きた記録（カノン向け）
        "gaps": [],
        "last_sync_ok": None,
        "last_error": None,
    }


def normalize(st):
    """読み込んだ state の欠けたキー・型の崩れを既定値で埋める。"""
    base = default_state()
    if not isinstance(st, dict):
        return base
    for k, v in base.items():
        if v is None:
            st.setdefault(k, None)
        elif not isinstance(st.get(k), type(v)):
            st[k] = v
    return st


def _read_json(path):
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else None


def load_state():
    """本体が壊れていても直前の正常な世代（.bak）から復旧する。"""
    path = state_path()
    for p in (path, path + ".bak"):
        try:
            if os.path.exists(p):
                data = _read_json(p)
                if data is not None:
                    return normalize(data)
        except Exception:
            continue
    return default_state()


def _is_valid_json_file(path):
    try:
        return _read_json(path) is not None
    except Exception:
        return False


def save_state(st):
    _ensure_dir()
    path = state_path()
    st["updated_at"] = datetime.now(timezone.utc).isoformat()
    # 一時ファイルに書き切って fsync してから原子的に置き換える。
    # 置き換えの直前に、読める世代だけを .bak として残す（破損時の復旧元）。
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    if os.path.exists(path) and _is_valid_json_file(path):
        try:
            os.replace(path, path + ".bak")
        except OSError:
            pass
    os.replace(tmp, path)


def remember_seen(st, event_id):
    seen = st["seen"]
    if event_id in seen:
        return
    seen.append(event_id)
    if len(seen) > SEEN_KEEP:
        del seen[:len(seen) - SEEN_KEEP]


def push_capped(lst, entry, keep):
    lst.append(entry)
    if len(lst) > keep:
        del lst[:len(lst) - keep]


# ------------------------------------------------------------------ config.json

CONFIG_TEMPLATE = {
    "contacts": [],
    "poll_interval_min": DEFAULT_POLL_MIN,
    "_how_to_add_contact": {
        "name": "相手の呼び名（柚月が send の name に書く名前）",
        "user_id": "@someone:matrix.org",
        "about": "どんな相手か（任意。柚月の help / status にも出る）",
    },
}


def ensure_config_template():
    """config.json が無ければ雛形を置く（既にあれば触らない）。"""
    _ensure_dir()
    path = config_path()
    if os.path.exists(path):
        return False
    with open(path, "w", encoding="utf-8") as f:
        json.dump(CONFIG_TEMPLATE, f, ensure_ascii=False, indent=2)
    return True


def load_config():
    """
    config.json を読む。壊れていても落とさず、読めた分だけ返す。
    読めなかった理由は problems に入れる（カノン向け。柚月の出力には出さない）。
    """
    cfg = {"contacts": [], "poll_interval_min": DEFAULT_POLL_MIN, "problems": [],
           "hold_notices": False}
    path = config_path()
    if not os.path.exists(path):
        cfg["problems"].append("config.json がまだ無い")
        return cfg
    try:
        raw = _read_json(path) or {}
    except Exception as e:
        cfg["problems"].append(f"config.json を JSON として読めない: {type(e).__name__}")
        return cfg

    seen_uid = set()
    for c in raw.get("contacts") or []:
        if not isinstance(c, dict):
            cfg["problems"].append("contacts に辞書でない要素がある")
            continue
        name = str(c.get("name") or "").strip()
        uid = str(c.get("user_id") or "").strip()
        if not name or not USER_ID_RE.match(uid):
            cfg["problems"].append(f"連絡先の name / user_id が読めない: {name!r} {uid!r}")
            continue
        if uid in seen_uid:
            cfg["problems"].append(f"同じ user_id が2回ある: {uid}")
            continue
        seen_uid.add(uid)
        cfg["contacts"].append({
            "name": name,
            "user_id": uid,
            "about": str(c.get("about") or "").strip(),
        })

    try:
        n = int(raw.get("poll_interval_min", DEFAULT_POLL_MIN))
        cfg["poll_interval_min"] = min(max(n, 1), 720)
    except (TypeError, ValueError):
        cfg["problems"].append("poll_interval_min が数字でない")
    # true の間は、受け取った分を受信箱に貯めるだけで柚月への知らせを出さない（カノン用のスイッチ）
    cfg["hold_notices"] = raw.get("hold_notices") is True
    return cfg


# ------------------------------------------------------------------ history/

def _history_file(user_id):
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", user_id)
    return os.path.join(history_dir(), safe + ".jsonl")


def append_history(user_id, entry):
    """やり取りの控えを1行追記する（消さない・書き換えない）。"""
    os.makedirs(history_dir(), exist_ok=True)
    with open(_history_file(user_id), "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def read_history(user_id, limit=20):
    """
    末尾から limit 件を古い順で返す。

    控えは state.json より先に書くので、保存の途中で落ちると同じ event_id の行が
    2回残ることがある。読むときに1つにまとめる。
    """
    path = _history_file(user_id)
    if not os.path.exists(path):
        return []
    out, ids = [], set()
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except Exception:
                continue
            eid = entry.get("event_id")
            if eid:
                if eid in ids:
                    continue
                ids.add(eid)
            out.append(entry)
    return out[-limit:] if limit else out
