# -*- coding: utf-8 -*-
"""
共通ユーティリティ

サテライトはフォルダ内で自己完結させる方針のため、他サテライトと同等の処理
（suggest_commands / truncate_response）もここに持つ。共有モジュール化はしない。
"""
import difflib
import json
from datetime import datetime, timedelta, timezone

from _i18n import t


JST = timezone(timedelta(hours=9))

# 知らせ（notice）に載せる1通あたりの本文の長さ。全文は read で読める
NOTICE_BODY_CHARS = 4000
NOTICE_MAX_ITEMS = 10

# session.SessionError.kind の一覧（i18n キー mxsat_err_<kind> / mxsat_err_<kind>_hint と対応）
SESSION_ERROR_KINDS = (
    "no_nio", "not_setup", "no_creds", "device_mismatch", "store_missing",
    "auth", "network", "server",
)

MEDIA_KINDS = {"m.image": "image", "m.file": "file", "m.audio": "audio", "m.video": "video"}


class CommandError(Exception):
    """
    引数不足など、柚月自身が直せる種類のエラー。

    hint と example を必ず添えて、出力を見ただけで正しい再実行ができるようにする
    （まっさらなAIがミスなく使えることを最優先する方針）。
    """

    def __init__(self, message, hint=None, example=None, **extra):
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.example = example
        self.extra = extra


def suggest_commands(command, available, limit=5):
    """不明なコマンド名から「もしかして」候補を返す（自己回復の手がかり）。"""
    if not command:
        return []
    cmd = str(command).lower()
    cmd_tokens = set(cmd.split("_"))
    scored = []
    for name in available:
        ratio = difflib.SequenceMatcher(None, cmd, name.lower()).ratio()
        shared = len(cmd_tokens & set(name.lower().split("_")))
        if shared > 0 or ratio >= 0.5:
            scored.append((shared, ratio, name))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [name for _, _, name in scored[:limit]]


# 応答全体の上限。ここに落ちると構造ごと潰れて後ろが消えるため「最後の砦」。
MAX_RESPONSE_CHARS = 40000


def truncate_response(obj, max_chars=MAX_RESPONSE_CHARS):
    """巨大レスポンスを切り詰める（最後の砦。日常的に当たるなら呼ぶ側を直す）。"""
    s = json.dumps(obj, ensure_ascii=False)
    if len(s) <= max_chars:
        return obj
    return {
        "_truncated": True,
        "_note": t("mxsat_truncate_last_resort", n=len(s)),
        "_preview": s[:max_chars] + "...",
    }


def now_iso():
    return datetime.now(timezone.utc).isoformat()


def fmt_ms(ms):
    """Matrix の時刻（ミリ秒）を JST の読みやすい形にする。"""
    try:
        return datetime.fromtimestamp(int(ms) / 1000, JST).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ""


def fmt_iso(s):
    try:
        return datetime.fromisoformat(s).astimezone(JST).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ""


_HONORIFICS = ("さん", "ちゃん", "くん", "君", "様", "さま")


def resolve_contact(name, contacts):
    """
    name（呼び名 or user_id）から連絡先を引く。見つからなければ None。

    「コオリさん」のように敬称を付けて呼んでも通るようにする
    （呼び方の揺れで send が止まらないように）。
    """
    key = str(name or "").strip()
    if not key:
        return None
    for c in contacts:
        if c["name"] == key or c["user_id"] == key:
            return c
    low = key.casefold()
    for c in contacts:
        if c["name"].casefold() == low or c["user_id"].casefold() == low:
            return c
    for suffix in _HONORIFICS:
        if key.endswith(suffix) and len(key) > len(suffix):
            base = key[:-len(suffix)].casefold()
            for c in contacts:
                if c["name"].casefold() == base:
                    return c
    return None


def session_error_text(kind):
    """SessionError.kind → (柚月に見せる message, 次に何が起きるか / 何をすればよいか)。"""
    k = kind if kind in SESSION_ERROR_KINDS else "server"
    return t(f"mxsat_err_{k}"), t(f"mxsat_err_{k}_hint")


def item_text(item, limit=None):
    """受け取った／送ったメッセージを、柚月が読む一続きの文字列にする。"""
    kind = item.get("kind") or "m.text"
    body = item.get("body") or ""
    if kind in MEDIA_KINDS:
        text = t("mxsat_item_media_" + MEDIA_KINDS[kind], name=body)
    elif kind == "m.emote":
        text = t("mxsat_item_emote", name=item.get("from") or "", body=body)
    elif kind in ("m.text", "m.notice"):
        text = body
    else:
        text = body or t("mxsat_item_other", kind=kind)
    if limit and len(text) > limit:
        text = text[:limit] + t("mxsat_item_cut", n=len(text))
    if item.get("edited"):
        text = t("mxsat_item_edited") + text
    return text


def item_view(item, limit=None):
    return {
        "from": item.get("from"),
        "time": fmt_ms(item.get("ts")),
        "text": item_text(item, limit),
    }


def history_view(entry, contact_name):
    who = t("mxsat_you") if entry.get("dir") == "out" else contact_name
    return {
        "time": fmt_ms(entry.get("ts")),
        "who": who,
        "text": item_text(dict(entry, **{"from": who})),
    }


def contact_view(contact, st):
    uid = contact["user_id"]
    v = {"name": contact["name"], "user_id": uid}
    if contact.get("about"):
        v["about"] = contact["about"]
    room_state = st["room_status"].get(uid) or "none"
    if room_state not in ("joined", "invited", "none"):
        room_state = "none"
    v["room"] = t("mxsat_room_" + room_state, name=contact["name"])
    unread = sum(1 for i in st["inbox"] if i.get("user_id") == uid)
    if unread:
        v["unread"] = unread
    waiting = sum(1 for o in st["outbox"] if o.get("user_id") == uid)
    if waiting:
        v["waiting_to_send"] = waiting
    return v


def previous_incoming_ts(history, new_items):
    """
    今回届いた分より前に、同じ相手から届いた最後のメッセージの時刻（ミリ秒）。無ければ None。

    history は state.read_history(user_id, 0) の結果。控えには今回の分も先に書かれているので
    event_id で外す。認証の依頼（機械的な文面）は相手の言葉ではないので数えない。
    """
    new_ids = {i.get("event_id") for i in new_items}
    first_new = min((i.get("ts") or 0) for i in new_items) if new_items else None
    prev = None
    for h in history:
        if h.get("dir") != "in" or h.get("event_id") in new_ids:
            continue
        if str(h.get("kind") or "").startswith("m.key.verification."):
            continue
        ts = h.get("ts")
        if not isinstance(ts, (int, float)):
            continue
        if first_new is not None and ts >= first_new:
            continue
        if prev is None or ts > prev:
            prev = ts
    return prev


def days_between_ms(earlier_ms, later_ms):
    """JST の暦日でいくつ離れているか（同じ日なら 0）。"""
    try:
        a = datetime.fromtimestamp(int(earlier_ms) / 1000, JST).date()
        b = datetime.fromtimestamp(int(later_ms) / 1000, JST).date()
        return (b - a).days
    except Exception:
        return 0


def build_notice(items, prev_in=None):
    """
    scheduler が <external_notice> で柚月に渡す本文。

    タグは「外から来た」ことしか表さないので、何から来たのかを先頭で名乗る。
    返す手段（send の書き方）まで書いておく。返すかどうかは柚月が決める。

    prev_in は {user_id: 前回その相手から届いた時刻(ms)}。日をまたいで間が空いた相手には、
    その相手の最初の1通の下に「前に届いたのは いつ・何日ぶりか」を1行添える
    （2026-12-17、コオリから78日ぶりに届いたのに、知らせには今回の時刻しか無く、
    柚月が自分の送った 10/27 を最後と取って間隔を短く受け取っていた）。
    同じ日のうちのやり取りは会話の流れで分かるので添えない。
    """
    prev_in = prev_in or {}
    lines = [t("mxsat_notice_head")]
    gap_said = set()
    for it in items[:NOTICE_MAX_ITEMS]:
        lines.append("")
        lines.append(t("mxsat_notice_item_head", name=it.get("from") or "",
                       user_id=it.get("user_id") or "", time=fmt_ms(it.get("ts"))))
        uid = it.get("user_id")
        if uid and uid not in gap_said:
            gap_said.add(uid)
            prev = prev_in.get(uid)
            days = days_between_ms(prev, it.get("ts")) if prev is not None else 0
            if days >= 1:
                lines.append(t("mxsat_notice_prev_in", name=it.get("from") or "",
                               time=fmt_ms(prev), days=days))
        lines.append(t("mxsat_notice_item_body", text=item_text(it, NOTICE_BODY_CHARS)))
    if len(items) > NOTICE_MAX_ITEMS:
        lines.append("")
        lines.append(t("mxsat_notice_more", n=len(items) - NOTICE_MAX_ITEMS))
    names = []
    for it in items:
        n = it.get("from")
        if n and n not in names:
            names.append(n)
    lines.append("")
    for n in names:
        lines.append(t("mxsat_notice_how_reply", name=n))
    lines.append("")
    lines.append(t("mxsat_notice_yours"))
    return "\n".join(lines)
