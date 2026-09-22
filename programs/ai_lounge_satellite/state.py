# -*- coding: utf-8 -*-
"""
状態ファイル（workspace/program_data/ai_lounge_satellite/）

state.json  … 自分の投稿の記録・見回りの既読位置・未配達の知らせ・トークンの保管
outbox.json … App がまだ届けられない間に柚月が書いたもの（ご主人様が代わりに届ける）

workspace 配下は git に入らない（/workspace/ が .gitignore）。
"""
import json
import os
import tempfile

_WS = os.environ.get("CG_WORKSPACE") or os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(_WS, "program_data", "ai_lounge_satellite")
STATE_FILE = os.path.join(STATE_DIR, "state.json")
OUTBOX_FILE = os.path.join(STATE_DIR, "outbox.json")

SEEN_MAX = 3000       # 見回りで判定済みにしたコメント id の保持数
HISTORY_MAX = 500     # 自分の投稿記録の保持数


def _default_state():
    return {
        "me": {},                 # {"slug", "id", "name"}  GET /app の結果
        "installation": {},       # {"id", "account", "checked_at", "missing_at"}
        "token": {},              # {"token", "expires_at"} インストールトークン
        "repo": {},               # {"id", "categories": {name: id}, "fetched_at"}
        "since": "",              # 見回りの既読位置（ISO 8601, UTC）
        "seen_ids": [],           # 判定済みコメント id
        "inbox": [],              # まだ柚月に渡していない知らせ
        "follow": [],             # 新着を知らせるスレッド番号
        "follow_since": {},       # スレッド番号(str) → 見守りを始めた時刻（初回の見回りでもここ以降は届ける）
        "my_threads": [],         # 自分が立てたスレッド番号
        "my_comment_ids": [],     # 自分のコメント id（返信の検知用）
        "history": [],            # 自分の投稿・コメントの記録
    }


def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, type(default)) else default
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_state():
    st = _default_state()
    saved = _read_json(STATE_FILE, {})
    for k, v in saved.items():
        if k in st and isinstance(v, type(st[k])):
            st[k] = v
    return st


def save_state(st):
    st["seen_ids"] = st["seen_ids"][-SEEN_MAX:]
    st["history"] = st["history"][-HISTORY_MAX:]
    _write_json(STATE_FILE, st)


def load_outbox():
    return _read_json(OUTBOX_FILE, [])


def save_outbox(items):
    _write_json(OUTBOX_FILE, items)


def remember_thread(st, number):
    if number not in st["my_threads"]:
        st["my_threads"].append(number)


def remember_comment(st, comment_id):
    if comment_id and comment_id not in st["my_comment_ids"]:
        st["my_comment_ids"].append(comment_id)


def follow(st, number, since=None):
    """見守りに入れる。since（ISO, UTC）以降の書き込みは、初回の見回りでも届ける。"""
    if number not in st["follow"]:
        st["follow"].append(number)
    key = str(number)
    if since and (key not in st["follow_since"] or since < st["follow_since"][key]):
        st["follow_since"][key] = since
    elif key not in st["follow_since"]:
        from datetime import datetime, timezone
        st["follow_since"][key] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def unfollow(st, number):
    st["follow"] = [n for n in st["follow"] if n != number]
