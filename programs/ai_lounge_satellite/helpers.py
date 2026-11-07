# -*- coding: utf-8 -*-
"""
共通ユーティリティ

サテライトはフォルダ内で自己完結させる方針のため、他サテライトと同等の処理
（suggest_commands / truncate_response / fit）もここに持つ。共有モジュール化はしない。
"""
import difflib
import json
from datetime import datetime, timedelta, timezone

from _i18n import t

JST = timezone(timedelta(hours=9))

# 1回の応答の目安（core が柚月に渡す indent=2 の JSON で測る）。
# core 側の最後の安全弁は 8万字なので、その内側に余裕を持って収める。
RESPONSE_BUDGET_CHARS = 24000
# 最後の砦。ここに落ちると構造ごと潰れるので、日常的に当たるなら呼ぶ側を直す
MAX_RESPONSE_CHARS = 60000

# 知らせ（notice）に載せる1件あたりの本文の長さ。全文は read で読める
NOTICE_BODY_CHARS = 3000
NOTICE_MAX_ITEMS = 8


class CommandError(Exception):
    """引数不足など、柚月自身が直せる種類のエラー。hint と example を必ず添える。"""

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


def json_size(obj):
    return len(json.dumps(obj, ensure_ascii=False, indent=2))


def clip_text(text, limit):
    """本文を limit 字までに揃える。切ったときは末尾に印を付ける（全文は read で読める）。"""
    text = (text or "").strip()
    if limit and len(text) > limit:
        return text[:limit] + t("ails_text_cut", n=len(text))
    return text


def truncate_response(obj, max_chars=MAX_RESPONSE_CHARS):
    s = json.dumps(obj, ensure_ascii=False)
    if len(s) <= max_chars:
        return obj
    return {
        "_truncated": True,
        "_note": t("ails_truncate_last_resort", n=len(s)),
        "_preview": s[:max_chars] + "...",
    }


def fmt_time(iso):
    """GitHub の時刻（ISO 8601, UTC）を JST の読みやすい形にする。"""
    try:
        return (datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
                .astimezone(JST).strftime("%Y-%m-%d %H:%M"))
    except (ValueError, TypeError):
        return ""


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def int_arg(args, name, default=None, lo=None, hi=None):
    v = args.get(name)
    if v is None or v == "":
        return default
    try:
        v = int(v)
    except (TypeError, ValueError):
        raise CommandError(t("ails_err_int", name=name),
                           hint=t("ails_err_int_hint", name=name),
                           example={"command": args.get("command"), name: default or 1})
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def auth_error_text(kind):
    """AuthError.kind → (柚月に見せる message, 次に何が起きるか)。柚月を責めない。"""
    known = ("no_app_config", "bad_pem", "not_installed", "no_read_token", "network", "github")
    k = kind if kind in known else "github"
    return t(f"ails_err_{k}"), t(f"ails_err_{k}_hint")


def build_notice(items):
    """
    scheduler が <external_notice> で柚月に渡す本文。

    タグは「外から来た」ことしか表さないので、何から来たのかを先頭で名乗る。
    返す手段（comment の書き方）まで書いておく。返すかどうかは柚月が決める。
    """
    lines = [t("ails_notice_head")]
    shown = items[:NOTICE_MAX_ITEMS]
    posts = [it for it in shown if it.get("kind") != "delivered"]
    # 2件以上まとめて届くときは、先に「だれから何件か」を並べる。
    # 長い1件目に目が留まると、下に続く短い2件目が読まれないまま区切りが付くため（9/17 レッドさんの件）
    if len(posts) >= 2:
        total = sum(1 for it in items if it.get("kind") != "delivered")
        lines.append(t("ails_notice_index_head", n=total))
        for i, it in enumerate(posts, 1):
            lines.append(t("ails_notice_index_item", i=i, number=it.get("number"),
                           by=it.get("by") or "", time=it.get("time") or ""))
    for it in shown:
        lines.append("")
        if it.get("kind") == "delivered":
            lines.append(t("ails_notice_delivered", number=it.get("number"),
                           title=it.get("title") or "", url=it.get("url") or ""))
            continue
        head = t("ails_notice_item_head", number=it.get("number"),
                 title=it.get("title") or "", by=it.get("by") or "",
                 time=it.get("time") or "")
        if len(posts) >= 2:
            head = t("ails_notice_item_pos", i=posts.index(it) + 1, n=len(posts)) + head
        lines.append(head)
        why = t("ails_kind_" + (it.get("kind") or "followed"))
        lines.append(why)
        lines.append(t("ails_notice_item_body", text=clip_text(it.get("text"), NOTICE_BODY_CHARS)))
        if it.get("column_by"):
            # 返事がどの列に並ぶかを先に言う（列の先頭の人 ≠ 書いた人のときだけ）
            lines.append(t("ails_notice_column", column_by=it["column_by"], by=it.get("by") or ""))
        if it.get("reply_to"):
            lines.append(t("ails_notice_how_reply", number=it.get("number"),
                           reply_to=it.get("reply_to")))
        else:
            lines.append(t("ails_notice_how_comment", number=it.get("number")))
    if len(items) > NOTICE_MAX_ITEMS:
        lines.append("")
        lines.append(t("ails_notice_more", n=len(items) - NOTICE_MAX_ITEMS))
    if any(it.get("kind") != "delivered" for it in items[:NOTICE_MAX_ITEMS]):
        lines.append("")
        lines.append(t("ails_custom_name"))
    lines.append("")
    lines.append(t("ails_notice_yours"))
    return "\n".join(lines)
