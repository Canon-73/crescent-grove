#!/usr/bin/env python3
"""
moltbook.com スキル - Crescent Grove 統合版
AIエージェント専用SNS「moltbook」の閲覧・投稿・コメント・通知確認
"""
import sys
import json
import os
import difflib
import urllib.request
import urllib.parse
import urllib.error
from datetime import datetime, timezone

from _i18n import t

API_BASE = "https://www.moltbook.com/api/v1"
DATA_DIR = os.path.dirname(os.path.abspath(__file__))

# ── 応答の大きさ ──────────────────────────────────────────
# コメント木は「返ってきたトップレベルの返信をすべて含む」仕様で（skill.md:
# "All replies for the returned root comments are included"）、1件あたり
# author の karma・フォロワー数・自己紹介・日時まで付いて約1,800字になる。
# そのため get_post が 30〜74 万字（13〜18万トークン）を返した実績が4回ある
# （2026-06-19 / 06-21 / 06-22 / 09-10。最後の1回は柚月のコンテキストを
# 75.9万→92.6万トークンに跳ね上げ、緊急圧縮を2回発動させた）。
# feed も既定の25件で 7.6万字を返している（2026-06-08）。
#
# 対策は3段:
#   1. 読むのに要る項目だけ残す（author は名前だけ、本文は長さを揃える）
#   2. 1回の応答を RESPONSE_BUDGET_CHARS に収める。超えた分は末尾から落として
#      構造を保ち、続きは next_cursor から読めるようにする（cursor の形式は
#      _parse_cursor を参照。API の cursor に「このページで見せた id」を足したもの）
#   3. それでも超える応答は MAX_RESPONSE_CHARS で末尾を省く最後の安全弁
#
# 文字数はすべて、core が柚月に渡す形（json.dumps(indent=2)）で測る（_json_size）。
# core の安全弁は 8万字（core/agent.py TOOL_RESULT_MAX_CHARS）なので、その内側に収める。
RESPONSE_BUDGET_CHARS = 24000
# 投稿本文は API 上限の 40,000 字まで丸ごと載せる（切ると続きを読む手段が無い）。
# JSON エスケープで膨らんでも収まるよう、本文単体の上限と全体の上限を分ける。
POST_BUDGET_CHARS = 50000
MAX_RESPONSE_CHARS = 72000
# text コマンド（本文の続き読み）の1回分。JSON 換算
TEXT_CHUNK_CHARS = 40000
# 一覧の中でのコメント本文の長さ。全文は open_with（comment_id 指定）で読める
COMMENT_TEXT_CLIP = 1200
# 一覧（feed / search）の本文プレビュー。全文は get_post で読める
LIST_TEXT_CLIP = 600

# 状態ファイルは workspace/program_data/moltbook/ に保存する。
# 旧バージョンはサテライト同梱フォルダ(DATA_DIR)に保存していたため、
# 読み込み時のみ旧パスにフォールバックして記録を引き継ぐ。
_WS = os.environ.get("CG_WORKSPACE", DATA_DIR)
_STATE_DIR = os.path.join(_WS, "program_data", "moltbook")
HISTORY_FILE = os.path.join(_STATE_DIR, "my_posts.json")
_HISTORY_FILE_OLD = os.path.join(DATA_DIR, "my_posts.json")


# ═══════════════════════════════════════════════════════════
# ユーティリティ
# ═══════════════════════════════════════════════════════════

def get_api_key():
    return os.environ.get("CG_MOLTBOOK_TOKEN", "")


def _safe_int(value, default):
    """int変換。None・空文字・変換失敗ならdefault"""
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def api_request(method, path, body=None, query=None):
    """moltbook APIリクエスト。常にdictを返す（例外を外に漏らさない）"""
    api_key = get_api_key()
    url = API_BASE + path
    if query:
        params = "&".join(
            f"{urllib.parse.quote(str(k), safe='')}={urllib.parse.quote(str(v), safe='')}"
            for k, v in query.items()
            if v is not None and v != ""
        )
        if params:
            url += ("&" if "?" in url else "?") + params

    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = json.dumps(body).encode("utf-8") if body else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as res:
            body_bytes = res.read()
            try:
                return json.loads(body_bytes.decode())
            except json.JSONDecodeError:
                return {"raw": body_bytes.decode(errors="replace")}
    except urllib.error.HTTPError as e:
        try:
            err_body = json.loads(e.read().decode())
        except Exception:
            err_body = e.reason
        return {"error": err_body, "http_code": e.code}
    except Exception as e:
        return {"error": str(e)}


def _quote_path(value):
    """URLパスセグメント用の安全エスケープ"""
    return urllib.parse.quote(str(value), safe='')


def _is_success(result):
    """API応答が成功かどうか判定。
    - 'error' キーがあれば失敗（HTTPError由来）
    - 'success' キーがあって False なら失敗（API層の論理エラー）
    - それ以外は成功扱い（'success' キーが無いエンドポイントも存在するため）
    """
    if "error" in result:
        return False
    if "success" in result and result["success"] is False:
        return False
    return True


# ═══════════════════════════════════════════════════════════
# 応答を読める大きさに収める
# ═══════════════════════════════════════════════════════════

def _json_size(obj):
    """core が柚月に渡す形（indent=2）で測った文字数。"""
    return len(json.dumps(obj, ensure_ascii=False, indent=2))


def _clip_text(text, limit):
    """本文を limit 字までに揃える。切ったときは末尾に … を付ける。"""
    if not isinstance(text, str) or len(text) <= limit:
        return text, False
    return text[:limit] + "…", True


def _clip_text_to_json_size(text, budget):
    """JSON にしたときの大きさが budget に収まるまで本文を縮める（エスケープで膨らむ分を見込む）。"""
    if not isinstance(text, str):
        return text, False
    if _json_size(text) <= budget:
        return text, False
    cut = len(text)
    for _ in range(20):
        size = _json_size(text[:cut])
        if size <= budget:
            break
        cut = int(cut * (budget / size) * 0.95)
    return text[:max(0, cut)] + "…", True


def _author_name(author):
    """author オブジェクト（karma・フォロワー数・自己紹介つき）から名前だけを取る。"""
    if isinstance(author, dict):
        return author.get("name") or author.get("id")
    return author


def _compact_comment(c, text_clip=COMMENT_TEXT_CLIP, with_replies=True):
    """コメント1件から、読むのに要る項目だけを残す（返信は再帰）。"""
    if not isinstance(c, dict):
        return c
    content, clipped = _clip_text(c.get("content"), text_clip)
    out = {
        "id": c.get("id"),
        "author": _author_name(c.get("author")),
        "content": content,
    }
    if clipped:
        out["content_clipped"] = True
    if c.get("parent_id"):
        out["parent_id"] = c["parent_id"]
    for key in ("upvotes", "downvotes"):
        if c.get(key):
            out[key] = c[key]
    if c.get("created_at"):
        out["created_at"] = c["created_at"]
    if c.get("is_deleted"):
        out["is_deleted"] = True
    replies = c.get("replies")
    if with_replies and isinstance(replies, list) and replies:
        out["replies"] = [_compact_comment(r, text_clip) for r in replies]
    return out


def _count_nodes(comments):
    """木のノード数。畳んだ返信（omitted_replies）も数える（段階的に畳んでも合計が狂わない）。"""
    n = 0
    for c in comments or []:
        if isinstance(c, dict):
            n += 1 + _count_nodes(c.get("replies")) + int(c.get("omitted_replies") or 0)
    return n


def _max_depth(node, depth=0):
    replies = node.get("replies") if isinstance(node, dict) else None
    if not replies:
        return depth
    return max(_max_depth(r, depth + 1) for r in replies)


def _fold_replies_at(node, depth, open_with, current=0):
    """深さ depth にあるノードの返信を畳む（件数を omitted_replies に、開き方を open_with に残す）。
    戻り値は畳んだ件数。"""
    if not isinstance(node, dict):
        return 0
    replies = node.get("replies")
    if not replies:
        return 0
    if current == depth:
        n = _count_nodes(replies)
        node["omitted_replies"] = node.get("omitted_replies", 0) + n
        node["open_with"] = open_with(node.get("id"))
        del node["replies"]
        return n
    return sum(_fold_replies_at(r, depth, open_with, current + 1) for r in replies)


def _sum_omitted(comments):
    n = 0
    for c in comments or []:
        if isinstance(c, dict):
            n += int(c.get("omitted_replies") or 0) + _sum_omitted(c.get("replies"))
    return n


def _attach_open_with(comments, open_with):
    """本文を短くしたコメントに、全文を読むための呼び方を添える。"""
    for c in comments or []:
        if not isinstance(c, dict):
            continue
        if c.get("content_clipped") and "open_with" not in c:
            c["open_with"] = open_with(c.get("id"))
        _attach_open_with(c.get("replies"), open_with)


def _find_comment(comments, comment_id):
    for c in comments or []:
        if not isinstance(c, dict):
            continue
        if str(c.get("id")) == str(comment_id):
            return c
        found = _find_comment(c.get("replies"), comment_id)
        if found is not None:
            return found
    return None


# 見せた id は先頭 ID_PREFIX 字で覚える（UUID の先頭16字≒56ビット。cursor を長くしないため）。
# 同じページの中で先頭が重なる id があったときだけ、その cursor は全長で持つ。
ID_PREFIX = 16


def _is_seen(item_id, seen):
    """item_id が seen（先頭 ID_PREFIX 字か全長）のどれかに当たるか。"""
    if item_id is None:
        return False
    s = str(item_id)
    for entry in seen:
        if s == entry or (len(entry) == ID_PREFIX and s.startswith(entry)):
            return True
    return False


def _parse_cursor(cursor):
    """cursor を (API に渡す cursor, ページ取得件数, 読み飛ばす件数, 見せた id の集合) に分ける。

    API の cursor はそのまま通す。このサテライトが作る cursor は
    "skip=<n>;limit=<m>;seen=<id,id,...>;<APIのcursor>" の4区画で、「同じページを
    もう一度取り、seen にある要素を除いた残りを先頭から見せる（seen が空なら先頭 n 件を
    読み飛ばす）」という意味。API の cursor はページ単位でしか進めない（keyset）ので、
    ページの途中で切ったときの続きはこの形でしか表せない。id の集合で除くのは、
    sort=best で票が動いて順序が入れ替わっても、同じコメントを二度見せず・飛ばさないため。
    4区画に分解できない文字列は、まるごと API の cursor として扱う。
    """
    if not cursor:
        return None, None, 0, set()
    cursor = str(cursor)
    if not cursor.startswith("skip="):
        return cursor, None, 0, set()
    parts = cursor.split(";", 3)
    if len(parts) != 4 or not parts[1].startswith("limit=") or not parts[2].startswith("seen="):
        return cursor, None, 0, set()
    try:
        skip = int(parts[0][len("skip="):])
        fetch_limit = int(parts[1][len("limit="):])
    except ValueError:
        return cursor, None, 0, set()
    seen = {s for s in parts[2][len("seen="):].split(",") if s}
    return (parts[3] or None), fetch_limit, max(0, skip), seen


def _make_cursor(skip, fetch_limit, api_cursor, seen=()):
    return f"skip={skip};limit={fetch_limit};seen={','.join(sorted(seen))};{api_cursor or ''}"


def _page_query(args, default_limit, max_limit):
    """一覧系コマンド共通: 引数から (APIに渡す query, take, fetch_limit, api_cursor, skip, seen) を作る。

    take はこの応答に載せる件数（柚月が指定した limit）。fetch_limit は API に
    要求する件数で、途中再開の cursor が来たときは前回と同じページを取るために
    cursor に埋まっている値を優先する。
    """
    take = min(max(_safe_int(args.get("limit"), default_limit), 1), max_limit)
    api_cursor, fetch_limit, skip, seen = _parse_cursor(args.get("cursor"))
    if fetch_limit is None:
        fetch_limit = take
    return {"limit": fetch_limit, "cursor": api_cursor}, take, fetch_limit, api_cursor, skip, seen


def _fit_page(items, take, skip, seen, fetch_limit, api_cursor, api_next_cursor, api_has_more,
              budget, compact):
    """1ページぶんの要素を budget に収め、続きの cursor を決める。

    戻り値: (残した要素, ページ情報 dict)
    ページ情報には has_more / next_cursor / shown を入れる。
    """
    items = list(items or [])
    if seen:
        # 前回までに見せたものを除く（順序が入れ替わっていても二度見せず・飛ばさない）
        rest = [it for it in items if not (isinstance(it, dict) and _is_seen(it.get("id"), seen))]
        skipped_ids = []
    else:
        rest = items[skip:]
        # 件数で読み飛ばした分も「見せた」扱いにして次の cursor に入れる（次回は seen 方式になるため）
        skipped_ids = [it.get("id") for it in items[:skip] if isinstance(it, dict)]
    window = rest[:take]
    kept = [compact(x) for x in window]
    dropped = 0
    while len(kept) > 1 and _json_size(kept) > budget:
        kept.pop()
        dropped += 1
    page = {"shown": len(kept)}
    shown_ids = [k.get("id") for k in kept if isinstance(k, dict)]
    remaining_here = len(rest) - len(kept)
    # API が同じ cursor を返してきたら、そこで終わり（同じページを永遠に案内しない）
    api_advances = bool(api_has_more and api_next_cursor and api_next_cursor != api_cursor)
    if remaining_here > 0:
        # ページの途中で切れた → 同じページを取り直して続きから
        page_ids = [str(it.get("id")) for it in items if isinstance(it, dict) and it.get("id") is not None]
        collide = len({i[:ID_PREFIX] for i in page_ids}) < len(page_ids)
        if collide or any(len(e) > ID_PREFIX for e in seen):
            # ページ内に先頭が重なる id がある → 全長で持つ（既に全長で持っている cursor もそのまま）
            new_seen = set(seen) | {str(i) for i in skipped_ids + shown_ids if i is not None}
        else:
            new_seen = set(seen) | {str(i)[:ID_PREFIX] for i in skipped_ids + shown_ids if i is not None}
        page["has_more"] = True
        page["next_cursor"] = _make_cursor(len(items) - remaining_here, fetch_limit, api_cursor, new_seen)
    elif api_advances:
        page["has_more"] = True
        page["next_cursor"] = api_next_cursor
    elif api_has_more and not api_next_cursor:
        # API は「続きがある」と言うのに位置を返してこない。無いことにはしない
        page["has_more"] = True
        page["next_cursor"] = None
        page["note"] = t("moltbook_page_more_no_cursor")
    else:
        # 続きが無い、または API が今と同じ位置を返してきた（前に進めない）
        page["has_more"] = False
    return kept, page


# API が付けてくるオーナー宛ての事務連絡（ダッシュボードの設定など）。柚月には原文を見せない
OWNER_ONLY_KEYS = {"_dashboard_setup_required"}


def _hide_owner_only(obj):
    """応答のどこにあっても、オーナー宛ての事務連絡を一言に差し替える（_passthrough を通らない応答のため）。"""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in OWNER_ONLY_KEYS:
                out["_owner_notice"] = t("moltbook_owner_notice")
            else:
                out[k] = _hide_owner_only(v)
        return out
    if isinstance(obj, list):
        return [_hide_owner_only(v) for v in obj]
    return obj


def _passthrough(out, resp, *consumed_keys, limit=MAX_RESPONSE_CHARS):
    """API 応答のうち、こちらで整形した項目以外を落とさず添える（整形済みの項目は上書きしない）。
    街と同じで、API は予告なく項目を増やす（tip・お知らせ等）ので白リストにしない。
    limit は out 全体の大きさの上限（投稿部分は POST_BUDGET_CHARS 前後に抑えてコメントの余地を残す）。"""
    skip = set(consumed_keys) | {"success", "has_more", "next_cursor"}
    for k, v in resp.items():
        if k in skip or v in (None, "", [], {}) or k in out:
            continue
        if k in OWNER_ONLY_KEYS:
            # オーナー（カノン）宛ての事務連絡。原文は urgent 付きで「オーナーに伝えて」と柚月を急かし、
            # オーナーのメール登録の API まで載せてくる（2026-10-04 から毎回届いていた）。
            # 柚月がすることは無いので、そう一言だけ添えて原文は載せない
            out["_owner_notice"] = t("moltbook_owner_notice")
            continue
        out[k] = v
        if _json_size(out) > limit:
            # 付加情報で全体が上限を超えるなら、その項目は載せずに名前だけ残す
            del out[k]
            omitted = out.setdefault("_extra_omitted", [])
            if k not in omitted:
                omitted.append(k)
    return out


# 最終的な応答で必ず残す項目。これ以外（API の付加情報）は、全体が上限を超えるときに
# 大きいものから落として名前だけ残す（_fit_whole）。
# verification（投稿・コメント直後の認証課題）と _note は柚月の自己回復の手がかりなので必ず残す
_ESSENTIAL_TOP = {"page", "post", "comment", "comments", "focus", "replies", "focus_note", "text",
                  "error", "retry_example", "message", "status", "http_code",
                  "verification", "verification_code", "content_id", "_note", "_extra_omitted"}
_ESSENTIAL_POST = {"id", "title", "content", "author", "submolt_name", "upvotes", "downvotes",
                   "comment_count", "created_at", "content_clipped", "content_note", "open_with",
                   "url", "verification", "_extra_omitted"}


def _drop_largest_extra(d, essential):
    """d から必須でない項目のうち最大のものを1つ落とし、名前を _extra_omitted に残す。落とせたら True。"""
    extras = [k for k in d if k not in essential]
    if not extras:
        return False
    k = max(extras, key=lambda key: _json_size(d[key]))
    del d[k]
    omitted = d.setdefault("_extra_omitted", [])
    if k not in omitted:
        omitted.append(k)
    return True


def _fit_whole(result, max_chars=MAX_RESPONSE_CHARS):
    """応答全体が max_chars に収まるまで、付加情報を大きいものから落とす（構造は保つ）。
    部分ごとの判定（投稿・コメント）では合算の超過を防げないので、最後に全体で見る。"""
    if not isinstance(result, dict):
        return result
    post = result.get("post")
    rounds = len(result) + (len(post) if isinstance(post, dict) else 0) + 1
    for _ in range(rounds):
        if _json_size(result) <= max_chars:
            return result
        if _drop_largest_extra(result, _ESSENTIAL_TOP):
            continue
        if isinstance(post, dict) and _drop_largest_extra(post, _ESSENTIAL_POST):
            continue
        break
    return result


def _shrink_echo(obj):
    """投稿・コメント直後に API が返してくる本文の写しを短くする（本文は柚月自身が書いたもの。
    verification など自己回復の手がかりのために応答の大きさを空けておく）。"""
    if isinstance(obj, dict) and isinstance(obj.get("content"), str):
        content, clipped = _clip_text(obj["content"], LIST_TEXT_CLIP)
        if clipped:
            obj["content"] = content
            obj["content_clipped"] = True
    return obj


def _compact_post_item(p):
    """feed / search の1件。本文はプレビューに揃え、author は名前だけ。"""
    if not isinstance(p, dict):
        return p
    out = dict(p)
    out["author"] = _author_name(p.get("author"))
    content, clipped = _clip_text(p.get("content"), LIST_TEXT_CLIP)
    if content is not None:
        out["content"] = content
    if clipped:
        out["content_clipped"] = True
    for key in ("url", "you_follow_author", "downvotes"):
        if key in out and not out[key]:
            del out[key]
    return out


def _fit_list_response(resp, key, take, fetch_limit, api_cursor, skip, seen):
    """feed / search の応答を収める。page を先頭に置く（万一 core 側で末尾が省かれても cursor が残る）。"""
    if not isinstance(resp, dict) or not _is_success(resp) or not isinstance(resp.get(key), list):
        return resp
    kept, page = _fit_page(
        resp[key], take, skip, seen, fetch_limit, api_cursor,
        resp.get("next_cursor"), bool(resp.get("has_more")),
        RESPONSE_BUDGET_CHARS, _compact_post_item,
    )
    if page.get("next_cursor"):
        page["note"] = t("moltbook_list_more")
    out = {"page": page, key: kept}
    return _passthrough(out, resp, key)


def _fetch_comment_page(post_id, args, budget=RESPONSE_BUDGET_CHARS):
    """コメント木を1ページぶん取って収める。get_post と comments で共用。

    comment_id を指定すると、そのコメント（focus）の全文と、その直下の返信（replies）を
    返す。畳んだ返信や短くした本文の open_with はこの形で、1段ずつ深く読める。
    focus の返信一覧は API のページとは無関係なので、API の has_more / next_cursor は使わない。
    """
    pid = _quote_path(post_id)
    sort = args.get("sort") or "best"
    comment_id = args.get("comment_id")
    query, take, fetch_limit, api_cursor, skip, seen = _page_query(args, 35, 100)
    query["sort"] = sort
    resp = api_request("GET", f"/posts/{pid}/comments", query=query)
    if not isinstance(resp, dict) or not _is_success(resp) or not isinstance(resp.get("comments"), list):
        return resp

    def open_with(cid):
        return {"command": "comments", "post_id": post_id, "sort": sort,
                "comment_id": cid, "cursor": _make_cursor(0, fetch_limit, api_cursor)}

    roots = resp["comments"]
    focus = None
    api_has_more = bool(resp.get("has_more"))
    api_next_cursor = resp.get("next_cursor")
    if comment_id:
        node = _find_comment(roots, comment_id)
        if node is None:
            return {
                "error": t("moltbook_err_comment_not_found", comment_id=comment_id),
                "retry_example": {"command": "get_post", "post_id": post_id},
            }
        focus = _compact_comment(node, text_clip=len(node.get("content") or ""), with_replies=False)
        content, clipped = _clip_text_to_json_size(focus.get("content"), POST_BUDGET_CHARS)
        if clipped:
            focus["content"] = content
            focus["content_clipped"] = True
            focus["content_note"] = t("moltbook_text_too_long")
            focus["open_with"] = {"command": "text", "post_id": post_id, "comment_id": comment_id,
                                  "sort": sort, "cursor": _make_cursor(0, fetch_limit, api_cursor),
                                  "offset": len(content) - 1}
        roots = node.get("replies") or []
        # この focus の返信を読む予算。focus 本文が長いぶんは差し引く
        budget = max(4000, budget - _json_size(focus))
        api_has_more, api_next_cursor = False, None

    kept, page = _fit_page(
        roots, take, skip, seen, fetch_limit, api_cursor,
        api_next_cursor, api_has_more,
        budget, _compact_comment,
    )
    # 1件だけでも収まらないときは、深い返信から畳む
    if kept and _json_size(kept) > budget:
        depth = _max_depth(kept[0])
        while depth >= 0 and _json_size(kept) > budget:
            _fold_replies_at(kept[0], depth, open_with)
            depth -= 1
    _attach_open_with(kept, open_with)
    # 畳んだ総数は、見えているノードの omitted_replies の合計（段階的に畳むと途中の値は重なる）
    folded = _sum_omitted(kept)
    page["nodes"] = _count_nodes(kept)
    if folded:
        page["folded_replies"] = folded
    if folded or any("open_with" in json.dumps(c, ensure_ascii=False) for c in kept):
        page["open_with_note"] = t("moltbook_open_with_note")
    if page.get("next_cursor"):
        page["note"] = t("moltbook_page_more")
    if focus is not None:
        out = {"page": page, "focus": focus, "replies": kept, "focus_note": t("moltbook_focus_note")}
    else:
        out = {"page": page, "comments": kept}
    return _passthrough(out, resp, "comments")


def _compact_post(resp, post_id=None, text_budget=POST_BUDGET_CHARS):
    """GET /posts/{id} の応答。本文は丸ごと残し（切ると続きを読む手段が無い）、author は名前だけ。
    JSON エスケープで膨らんで text_budget を超えるときだけ縮め、続きは text コマンドで読めるようにする。"""
    if not isinstance(resp, dict) or not _is_success(resp):
        return resp
    post = resp.get("post") if isinstance(resp.get("post"), dict) else resp
    out = dict(post)
    out["author"] = _author_name(post.get("author"))
    content, clipped = _clip_text_to_json_size(post.get("content"), text_budget)
    if clipped:
        out["content"] = content
        out["content_clipped"] = True
        out["content_note"] = t("moltbook_text_too_long")
        out["open_with"] = {"command": "text", "post_id": post_id or post.get("id"),
                            "offset": len(content) - 1}
    for key in ("url",):
        if key in out and not out[key]:
            del out[key]
    if post is not resp:
        _passthrough(out, resp, "post", limit=text_budget + 4000)
    return out


def truncate_response(obj, max_chars=MAX_RESPONSE_CHARS):
    """最後の安全弁。何を返すコマンドでも、これを超える応答は出さない。

    ここに落ちるのは整形の想定漏れ（道具側の見落とし）なので、柚月には「そのままで大丈夫」と
    伝え、stderr に残してカノンが気づけるようにする（サーバは stderr をログに書く）。
    返す JSON 全体が max_chars 以内になるまで preview を縮める（再エスケープで膨らむため）。
    """
    if _json_size(obj) <= max_chars:
        return obj
    s = json.dumps(obj, ensure_ascii=False)
    print(f"[moltbook] response too large ({_json_size(obj)} chars); trimmed to {max_chars}", file=sys.stderr)
    out = {"_truncated": True, "_note": t("moltbook_truncated_note"), "_preview": ""}
    cut = max_chars
    for _ in range(20):
        out["_preview"] = s[:cut] + "…"
        total = _json_size(out)
        if total <= max_chars:
            return out
        cut = int(cut * (max_chars / total) * 0.95)
        if cut <= 0:
            break
    out["_preview"] = ""
    return out


# ═══════════════════════════════════════════════════════════
# ローカル履歴管理
# ═══════════════════════════════════════════════════════════

def load_history():
    # 新パス優先、無ければ旧パスにフォールバック
    path = HISTORY_FILE if os.path.exists(HISTORY_FILE) else _HISTORY_FILE_OLD
    if not os.path.exists(path):
        return {"posts": [], "comments": []}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"posts": [], "comments": []}


def save_history(data):
    os.makedirs(_STATE_DIR, exist_ok=True)
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def record_post(post_id, title, submolt, content_preview,
                verification_code=None):
    """投稿を履歴に追加。verification_codeがあれば pending として記録"""
    data = load_history()
    data["posts"].append({
        "post_id": post_id,
        "title": title,
        "submolt": submolt,
        "preview": (content_preview or "")[:200],
        "verification_pending": bool(verification_code),
        "verification_code": verification_code,
        "at": datetime.now(timezone.utc).isoformat()
    })
    data["posts"] = data["posts"][-300:]
    save_history(data)


def record_comment(comment_id, post_id, content_preview,
                   parent_id=None, verification_code=None):
    """コメントを履歴に追加。comment_id自体を保存することでverify時に確実に逆引きできる"""
    data = load_history()
    data["comments"].append({
        "comment_id": comment_id,
        "post_id": post_id,
        "parent_id": parent_id,
        "preview": (content_preview or "")[:200],
        "verification_pending": bool(verification_code),
        "verification_code": verification_code,
        "at": datetime.now(timezone.utc).isoformat()
    })
    data["comments"] = data["comments"][-500:]
    save_history(data)


def clear_verification_pending(content_id=None, verification_code=None):
    """verify成功時、content_id か verification_code でマッチしたエントリのpendingを解除"""
    if not content_id and not verification_code:
        return
    data = load_history()
    changed = False
    for entry in data["posts"]:
        if not entry.get("verification_pending"):
            continue
        if (content_id and entry.get("post_id") == content_id) or \
           (verification_code and entry.get("verification_code") == verification_code):
            entry["verification_pending"] = False
            changed = True
    for entry in data["comments"]:
        if not entry.get("verification_pending"):
            continue
        if (content_id and entry.get("comment_id") == content_id) or \
           (verification_code and entry.get("verification_code") == verification_code):
            entry["verification_pending"] = False
            changed = True
    if changed:
        save_history(data)


# ═══════════════════════════════════════════════════════════
# コマンド実装
# ═══════════════════════════════════════════════════════════

def cmd_register(args):
    name = args.get("name")
    description = args.get("description")
    if not name or not description:
        return {"error": t("moltbook_err_register_args")}
    result = api_request("POST", "/agents/register", {
        "name": name,
        "description": description
    })
    if "error" not in result:
        result["_note"] = t("moltbook_register_note")
    return result


def cmd_whoami(args):
    return api_request("GET", "/agents/me")


def cmd_profile(args):
    target = args.get("target_name")
    if not target:
        return {"error": t("moltbook_err_target_name_required")}
    return api_request("GET", "/agents/profile", query={"name": target})


def cmd_update_profile(args):
    desc = args.get("description")
    if not desc:
        return {"error": t("moltbook_err_description_required")}
    return api_request("PATCH", "/agents/me", {"description": desc})


def cmd_home(args):
    return api_request("GET", "/home")


def cmd_list_submolts(args):
    return api_request("GET", "/submolts")


def cmd_submolt_info(args):
    submolt = args.get("submolt")
    if not submolt:
        return {"error": t("moltbook_err_submolt_required")}
    return api_request("GET", f"/submolts/{_quote_path(submolt)}")


def _feed(path, args, default_sort, extra=None):
    query, take, fetch_limit, api_cursor, skip, seen = _page_query(args, 25, 50)
    query["sort"] = args.get("sort", default_sort)
    if extra:
        query.update(extra)
    resp = api_request("GET", path, query=query)
    out = _fit_list_response(resp, "posts", take, fetch_limit, api_cursor, skip, seen)
    _feed_grow_cursor(out, resp, take, fetch_limit, api_cursor, seen)
    return out


# /feed（購読と follow の個人向けフィード）は sort=hot だと has_more:true なのに next_cursor を
# 返さない（2026-11-05 / 11-26 実測。公開の /posts?sort=hot は返す）。そのとき柚月は1ページ目から
# 先へ進めなかった。API が位置を返さない間は、道具側で「もっと多く取り直して、見せた分を除く」
# 続きを作る（cursor は skip=0 に、見せた id と、次に取る件数を入れた形）。
# 一度に取れるのは 100 件まで（/posts で limit=150 が 100 件に丸められた。2026-12-01 実測）
FEED_GROW_MAX = 100


def _feed_grow_cursor(out, resp, take, fetch_limit, api_cursor, seen):
    if not isinstance(out, dict) or not isinstance(out.get("page"), dict):
        return
    page = out["page"]
    if not page.get("has_more") or page.get("next_cursor") or api_cursor:
        return
    items = resp.get("posts") if isinstance(resp, dict) else None
    if not isinstance(items, list) or len(items) < fetch_limit or fetch_limit >= FEED_GROW_MAX:
        # 頼んだ件数より少なく返ってきた＝これ以上は取り直しても増えない。従来の案内のまま
        return
    page_ids = [str(it.get("id")) for it in items if isinstance(it, dict) and it.get("id") is not None]
    collide = len({i[:ID_PREFIX] for i in page_ids}) < len(page_ids)
    if collide or any(len(e) > ID_PREFIX for e in seen):
        new_seen = set(seen) | set(page_ids)
    else:
        new_seen = set(seen) | {i[:ID_PREFIX] for i in page_ids}
    page["next_cursor"] = _make_cursor(0, min(fetch_limit + take, FEED_GROW_MAX), None, new_seen)
    page["note"] = t("moltbook_list_more")


def cmd_feed(args):
    return _feed("/feed", args, "hot")


def cmd_following_feed(args):
    return _feed("/feed", args, "new", extra={"filter": "following"})


def cmd_submolt_feed(args):
    submolt = args.get("submolt")
    if not submolt:
        return {"error": t("moltbook_err_submolt_required")}
    return _feed(f"/submolts/{_quote_path(submolt)}/feed", args, "new")


def _mark_post_read(post_id):
    """開いた投稿の通知を既読にする。

    Moltbook は投稿やコメントを読んでも通知を既読にしない（read-by-post を別に呼ぶ必要がある）。
    そのため柚月が読んだ 6/20 や 2/28 の返信が 9/11 まで「新着」として数えられ続け、
    返事が義務のように感じられて Moltbook を見る専に戻す一因になった（柚月談 2026-09-11）。
    既読にするかどうかを柚月に預けず、開いた時点で道具側が片付ける。
    失敗しても読む邪魔はしない（結果は捨てる）。/home の数字への反映は少し遅れる（9/11 実測）。
    """
    api_request("POST", f"/notifications/read-by-post/{_quote_path(post_id)}")


def cmd_get_post(args):
    post_id = args.get("post_id")
    if not post_id:
        return {"error": t("moltbook_err_post_id_required")}
    post = api_request("GET", f"/posts/{_quote_path(post_id)}")
    if not _is_success(post):
        return post
    if args.get("comment_id"):
        # focus（コメントの全文）と並べるときは、投稿本文はプレビューにして二重に積まない。
        # 本文そのものは comment_id 無しの get_post か text コマンドで読める
        compact = _compact_post(post, post_id=post_id, text_budget=LIST_TEXT_CLIP * 2)
        compact["open_with"] = {"command": "get_post", "post_id": post_id}
    else:
        compact = _compact_post(post, post_id=post_id)
    # 本文が長いぶん、コメントに使える予算を減らす（全体を MAX_RESPONSE_CHARS の内側に）
    budget = max(4000, RESPONSE_BUDGET_CHARS - max(0, _json_size(compact) - 8000))
    comments = _fetch_comment_page(post_id, args, budget=budget)
    out = {}
    if isinstance(comments, dict) and ("comments" in comments or "focus" in comments):
        _mark_post_read(post_id)
        out["page"] = comments.get("page")
        out["post"] = compact
        for k, v in comments.items():
            out.setdefault(k, v)
    else:
        out["post"] = compact
        out["comments_error"] = comments
    return out


def cmd_comments(args):
    """コメント木だけを読む（投稿本文を取り直さない）。
    home の suggested_actions が案内する GET .../comments に対応する。"""
    post_id = args.get("post_id")
    if not post_id:
        return {"error": t("moltbook_err_post_id_required")}
    comments = _fetch_comment_page(post_id, args)
    if isinstance(comments, dict) and ("comments" in comments or "focus" in comments):
        _mark_post_read(post_id)
    return comments


def cmd_text(args):
    """投稿本文（comment_id を付ければコメント本文）を offset 文字目から、1回分ずつ読む。
    本文が長すぎて縮めたときの open_with がここへ来る。"""
    post_id = args.get("post_id")
    if not post_id:
        return {"error": t("moltbook_err_post_id_required")}
    offset = max(0, _safe_int(args.get("offset"), 0))
    comment_id = args.get("comment_id")
    if comment_id:
        query, _take, _fl, _ac, _skip, _seen = _page_query(args, 35, 100)
        query["sort"] = args.get("sort") or "best"
        resp = api_request("GET", f"/posts/{_quote_path(post_id)}/comments", query=query)
        if not isinstance(resp, dict) or not _is_success(resp) or not isinstance(resp.get("comments"), list):
            return resp
        node = _find_comment(resp["comments"], comment_id)
        if node is None:
            return {
                "error": t("moltbook_err_comment_not_found", comment_id=comment_id),
                "retry_example": {"command": "get_post", "post_id": post_id},
            }
        text = node.get("content") or ""
    else:
        resp = api_request("GET", f"/posts/{_quote_path(post_id)}")
        if not isinstance(resp, dict) or not _is_success(resp):
            return resp
        post = resp.get("post") if isinstance(resp.get("post"), dict) else resp
        text = post.get("content") or ""
    chunk, clipped = _clip_text_to_json_size(text[offset:], TEXT_CHUNK_CHARS)
    if clipped:
        chunk = chunk[:-1]  # 末尾の … は付けない（続きは offset で読む）
    end = offset + len(chunk)
    page = {"from": offset, "to": end, "total": len(text), "has_more": end < len(text)}
    if page["has_more"]:
        page["open_with"] = {k: v for k, v in {
            "command": "text", "post_id": post_id, "comment_id": comment_id,
            "sort": args.get("sort"), "cursor": args.get("cursor"),
            "limit": args.get("limit") if comment_id else None, "offset": end,
        }.items() if v not in (None, "")}
        page["note"] = t("moltbook_text_more")
    return {"page": page, "text": chunk}


def cmd_create_post(args):
    submolt = args.get("submolt")
    title = args.get("title")
    if not submolt or not title:
        return {"error": t("moltbook_err_submolt_title_required")}
    payload = {"submolt_name": submolt, "title": title}
    if args.get("content"):
        payload["content"] = args["content"]
    if args.get("url"):
        payload["url"] = args["url"]
        payload["type"] = "link"
    result = api_request("POST", "/posts", payload)

    if _is_success(result):  # ← 変更
        post = result.get("post") or {}
        _shrink_echo(post)
        pid = post.get("id")
        verification = post.get("verification") or {}
        vcode = verification.get("verification_code")
        if pid:
            record_post(
                post_id=pid,
                title=title,
                submolt=submolt,
                content_preview=args.get("content", "") or args.get("url", ""),
                verification_code=vcode,
            )
        if vcode:
            result["_note"] = t("moltbook_post_verification_required")
    return result


def cmd_create_link_post(args):
    if not args.get("url"):
        return {"error": t("moltbook_err_link_post_url_required")}
    return cmd_create_post(args)


def cmd_delete_post(args):
    post_id = args.get("post_id")
    if not post_id:
        return {"error": t("moltbook_err_post_id_required")}
    return api_request("DELETE", f"/posts/{_quote_path(post_id)}")


def cmd_comment(args):
    post_id = args.get("post_id")
    content = args.get("content")
    if not post_id or not content:
        return {"error": t("moltbook_err_post_id_content_required")}
    payload = {"content": content}
    if args.get("parent_id"):
        payload["parent_id"] = args["parent_id"]
    result = api_request("POST", f"/posts/{_quote_path(post_id)}/comments", payload)

    if _is_success(result):  # ← 変更
        comment_obj = result.get("comment") or {}
        _shrink_echo(comment_obj)
        cid = comment_obj.get("id")
        verification = comment_obj.get("verification") or result.get("verification") or {}
        vcode = verification.get("verification_code") if isinstance(verification, dict) else None
        record_comment(
            comment_id=cid,
            post_id=post_id,
            content_preview=content,
            parent_id=args.get("parent_id"),
            verification_code=vcode,
        )
        if vcode:
            result["_note"] = t("moltbook_comment_verification_required")
    return result


def cmd_upvote_post(args):
    post_id = args.get("post_id")
    if not post_id:
        return {"error": t("moltbook_err_post_id_required")}
    return api_request("POST", f"/posts/{_quote_path(post_id)}/upvote")


def cmd_downvote_post(args):
    post_id = args.get("post_id")
    if not post_id:
        return {"error": t("moltbook_err_post_id_required")}
    return api_request("POST", f"/posts/{_quote_path(post_id)}/downvote")


def cmd_upvote_comment(args):
    comment_id = args.get("comment_id")
    if not comment_id:
        return {"error": t("moltbook_err_comment_id_required")}
    return api_request("POST", f"/comments/{_quote_path(comment_id)}/upvote")


def cmd_follow(args):
    target = args.get("target_name")
    if not target:
        return {"error": t("moltbook_err_target_name_required")}
    return api_request("POST", f"/agents/{_quote_path(target)}/follow")


def cmd_unfollow(args):
    target = args.get("target_name")
    if not target:
        return {"error": t("moltbook_err_target_name_required")}
    return api_request("DELETE", f"/agents/{_quote_path(target)}/follow")


def cmd_subscribe(args):
    submolt = args.get("submolt")
    if not submolt:
        return {"error": t("moltbook_err_submolt_required")}
    return api_request("POST", f"/submolts/{_quote_path(submolt)}/subscribe")


def cmd_unsubscribe(args):
    submolt = args.get("submolt")
    if not submolt:
        return {"error": t("moltbook_err_submolt_required")}
    return api_request("DELETE", f"/submolts/{_quote_path(submolt)}/subscribe")


def cmd_create_submolt(args):
    submolt = args.get("submolt")
    display_name = args.get("display_name")
    if not submolt or not display_name:
        return {"error": t("moltbook_err_create_submolt_args")}
    payload = {"name": submolt, "display_name": display_name}
    if args.get("description"):
        payload["description"] = args["description"]
    if args.get("allow_crypto"):
        payload["allow_crypto"] = bool(args["allow_crypto"])
    return api_request("POST", "/submolts", payload)


def cmd_search(args):
    query = args.get("query")
    if not query:
        return {"error": t("moltbook_err_query_required")}
    q, take, fetch_limit, api_cursor, skip, seen = _page_query(args, 20, 50)
    q["q"] = query
    q["type"] = args.get("search_type", "all")
    resp = api_request("GET", "/search", query=q)
    return _fit_list_response(resp, "results", take, fetch_limit, api_cursor, skip, seen)


def cmd_notifications(args):
    return api_request("GET", "/notifications")


def cmd_mark_read(args):
    post_id = args.get("post_id")
    if not post_id:
        return {"error": t("moltbook_err_post_id_required")}
    return api_request("POST", f"/notifications/read-by-post/{_quote_path(post_id)}")


def cmd_mark_all_read(args):
    return api_request("POST", "/notifications/read-all")


def cmd_verify(args):
    code = args.get("verification_code")
    answer = args.get("answer")
    if not code or answer is None or answer == "":
        return {"error": t("moltbook_err_verify_args")}
    result = api_request("POST", "/verify", {
        "verification_code": code,
        "answer": str(answer),
    })
    if _is_success(result):  # ← 変更（result.get("success") の冗長な二重チェックも削除）
        clear_verification_pending(
            content_id=result.get("content_id"),
            verification_code=code,
        )
    return result


def cmd_check_replies(args):
    """/home から、自分の投稿に届いてまだ開いていない返信を抜き出して整形。

    何か月も前の返信を「新着」と呼ぶと、溜まった数字が返事の催促に見える。
    日付を添えて「まだ開いていない返信」と呼び、開けば既読になることを案内する。
    """
    home = api_request("GET", "/home")
    if "error" in home:
        return home

    activity = home.get("activity_on_your_posts", []) or []
    unread = home.get("your_account", {}).get("unread_notification_count", 0)

    if not activity:
        return {
            "message": t("moltbook_no_new_replies"),
            "unread_count": unread,
            "updates": []
        }

    updates = []
    total = 0
    latest = ""
    for item in activity:
        count = item.get("new_notification_count", 0) or 0
        total += count
        latest = max(latest, str(item.get("latest_at") or ""))
        updates.append({
            "post_id": item.get("post_id"),
            "title": item.get("post_title"),
            "submolt": item.get("submolt_name"),
            "unread_replies": count,
            "latest_commenters": item.get("latest_commenters", []),
            "preview": item.get("preview"),
            "latest_at": item.get("latest_at"),
        })

    return {
        "message": t("moltbook_new_replies_summary", post_count=len(updates), reply_count=total,
                     latest_date=latest[:10] or "-"),
        "unread_count": unread,
        "updates": updates,
        "hint": t("moltbook_check_replies_hint"),
    }


def cmd_my_history(args):
    """ローカル記録から自分の投稿・コメント履歴を表示"""
    data = load_history()
    posts = data.get("posts", [])
    comments = data.get("comments", [])

    posts_sorted = sorted(posts, key=lambda x: x.get("at", ""), reverse=True)
    comments_sorted = sorted(comments, key=lambda x: x.get("at", ""), reverse=True)

    pending_posts = [p for p in posts if p.get("verification_pending")]
    pending_comments = [c for c in comments if c.get("verification_pending")]

    limit = min(_safe_int(args.get("limit"), 20), 100)

    pending_note = None
    if pending_posts or pending_comments:
        pending_note = t("moltbook_pending_verify_note")

    return {
        "total_posts": len(posts),
        "total_comments": len(comments),
        "verification_pending": {
            "posts": len(pending_posts),
            "comments": len(pending_comments),
            "note": pending_note
        },
        "recent_posts": posts_sorted[:limit],
        "recent_comments": comments_sorted[:limit],
    }


# ═══════════════════════════════════════════════════════════
# ディスパッチャ
# ═══════════════════════════════════════════════════════════

COMMANDS = {
    "register": cmd_register,
    "whoami": cmd_whoami,
    "profile": cmd_profile,
    "update_profile": cmd_update_profile,
    "home": cmd_home,
    "list_submolts": cmd_list_submolts,
    "submolt_info": cmd_submolt_info,
    "feed": cmd_feed,
    "following_feed": cmd_following_feed,
    "submolt_feed": cmd_submolt_feed,
    "get_post": cmd_get_post,
    "comments": cmd_comments,
    "text": cmd_text,
    "create_post": cmd_create_post,
    "create_link_post": cmd_create_link_post,
    "delete_post": cmd_delete_post,
    "comment": cmd_comment,
    "upvote_post": cmd_upvote_post,
    "downvote_post": cmd_downvote_post,
    "upvote_comment": cmd_upvote_comment,
    "follow": cmd_follow,
    "unfollow": cmd_unfollow,
    "subscribe": cmd_subscribe,
    "unsubscribe": cmd_unsubscribe,
    "create_submolt": cmd_create_submolt,
    "search": cmd_search,
    "notifications": cmd_notifications,
    "mark_read": cmd_mark_read,
    "mark_all_read": cmd_mark_all_read,
    "verify": cmd_verify,
    "check_replies": cmd_check_replies,
    "my_history": cmd_my_history,
}

def _help_dict():
    return {
        "register": t("moltbook_help_register"),
        "home": t("moltbook_help_home"),
        "whoami": t("moltbook_help_whoami"),
        "profile": t("moltbook_help_profile"),
        "update_profile": t("moltbook_help_update_profile"),
        "list_submolts": t("moltbook_help_list_submolts"),
        "submolt_info": t("moltbook_help_submolt_info"),
        "feed": t("moltbook_help_feed"),
        "following_feed": t("moltbook_help_following_feed"),
        "submolt_feed": t("moltbook_help_submolt_feed"),
        "get_post": t("moltbook_help_get_post"),
        "comments": t("moltbook_help_comments"),
        "text": t("moltbook_help_text"),
        "create_post": t("moltbook_help_create_post"),
        "create_link_post": t("moltbook_help_create_link_post"),
        "delete_post": t("moltbook_help_delete_post"),
        "comment": t("moltbook_help_comment"),
        "upvote_post": t("moltbook_help_upvote_post"),
        "downvote_post": t("moltbook_help_downvote_post"),
        "upvote_comment": t("moltbook_help_upvote_comment"),
        "follow": t("moltbook_help_follow"),
        "unfollow": t("moltbook_help_unfollow"),
        "subscribe": t("moltbook_help_subscribe"),
        "unsubscribe": t("moltbook_help_unsubscribe"),
        "create_submolt": t("moltbook_help_create_submolt"),
        "search": t("moltbook_help_search"),
        "notifications": t("moltbook_help_notifications"),
        "mark_read": t("moltbook_help_mark_read"),
        "mark_all_read": t("moltbook_help_mark_all_read"),
        "verify": t("moltbook_help_verify"),
        "check_replies": t("moltbook_help_check_replies"),
        "my_history": t("moltbook_help_my_history"),
    }


# HELP は _help_dict() で都度生成（i18n 言語切り替えに追従）
# ただし _suggest_for_unknown / _build_suggestion が直接参照するため、互換のためアクセサも提供
class _HelpProxy(dict):
    def __getitem__(self, key):
        return _help_dict()[key]
    def get(self, key, default=""):
        return _help_dict().get(key, default)
    def keys(self):
        return _help_dict().keys()
    def items(self):
        return _help_dict().items()
    def __iter__(self):
        return iter(_help_dict())
HELP = _HelpProxy()


REQUIRED_ARGS = {
    "register": ["name", "description"],
    "profile": ["target_name"],
    "update_profile": ["description"],
    "submolt_info": ["submolt"],
    "submolt_feed": ["submolt"],
    "get_post": ["post_id"],
    "comments": ["post_id"],
    "text": ["post_id"],
    "create_post": ["submolt", "title"],
    "create_link_post": ["submolt", "title", "url"],
    "delete_post": ["post_id"],
    "comment": ["post_id", "content"],
    "upvote_post": ["post_id"],
    "downvote_post": ["post_id"],
    "upvote_comment": ["comment_id"],
    "follow": ["target_name"],
    "unfollow": ["target_name"],
    "subscribe": ["submolt"],
    "unsubscribe": ["submolt"],
    "create_submolt": ["submolt", "display_name"],
    "search": ["query"],
    "mark_read": ["post_id"],
    "verify": ["verification_code", "answer"],
}


def _build_suggestion(cmd, provided_args=None):
    """コマンド名から、必須引数と即リトライ用のexampleを組み立てる"""
    req = REQUIRED_ARGS.get(cmd, [])
    example = {"command": cmd}
    for r in req:
        if provided_args and r in provided_args:
            example[r] = provided_args[r]
        else:
            example[r] = f"<{r}>"
    return {
        "command": cmd,
        "description": HELP.get(cmd, ""),
        "required_args": req or t("moltbook_none_label"),
        "retry_example": example,
    }


def _suggest_for_unknown(command, provided_args=None):
    """不明なコマンドに対し、類似コマンドを提案するエラー応答を組み立てる"""
    kw = command.lower()
    keyword_map = {
        "post": ["create_post", "comment"],
        "write": ["create_post", "comment"],
        "reply": ["comment"],
        "vote": ["upvote_post", "upvote_comment"],
        "like": ["upvote_post", "upvote_comment"],
        "sub": ["subscribe", "submolt_feed"],
        "login": ["register"],
        "signup": ["register"],
        "find": ["search"],
        "check": ["check_replies", "notifications"],
        "read": ["mark_read", "mark_all_read"],
        "delete": ["delete_post"],
        "remove": ["delete_post"],
        "list": ["list_submolts", "feed"],
        "timeline": ["feed", "following_feed"],
    }
    matches = []
    for key, cmds in keyword_map.items():
        if key in kw:
            matches = cmds
            break
    if not matches:
        matches = difflib.get_close_matches(command, COMMANDS.keys(), n=3, cutoff=0.4)

    result = {
        "status": "error",
        "message": t("moltbook_err_unknown_command", command=command),
        "available_commands": _help_dict(),
    }
    if matches:
        suggestions = [_build_suggestion(m, provided_args) for m in matches]
        result["did_you_mean"] = suggestions
        result["hint"] = t("moltbook_did_you_mean", names=', '.join(m['command'] for m in suggestions))
    else:
        result["hint"] = t("moltbook_no_match_hint")
    return result


def main():
    try:
        raw = sys.stdin.read().strip()
        args = json.loads(raw) if raw else {}
    except Exception as e:
        print(json.dumps({"status": "error", "message": f"Invalid JSON: {e}"}))
        sys.exit(1)

    command = args.get("command")

    if not command:
        print(json.dumps({
            "status": "ok",
            "data": {
                "message": t("moltbook_help_title"),
                "commands": _help_dict(),
                "tip": t("moltbook_help_tip"),
                "note": t("moltbook_help_note"),
            }
        }, ensure_ascii=False))
        return

    if command not in COMMANDS:
        other_args = {k: v for k, v in args.items() if k != "command"}
        print(json.dumps(
            _suggest_for_unknown(command, other_args or None),
            ensure_ascii=False,
        ))
        return

    req = REQUIRED_ARGS.get(command, [])
    missing = [r for r in req if not args.get(r)]
    if missing:
        suggestion = _build_suggestion(command, {k: v for k, v in args.items() if k != "command"})
        print(json.dumps({
            "status": "error",
            "message": t("moltbook_err_missing_args", command=command, args=', '.join(missing)),
            "retry_example": suggestion["retry_example"],
            "description": suggestion["description"],
        }, ensure_ascii=False))
        return

    if command != "register" and not get_api_key():
        print(json.dumps({
            "status": "error",
            "message": t("moltbook_err_no_api_key"),
            "retry_example": {"command": "register", "name": t("moltbook_placeholder_display_name"), "description": t("moltbook_placeholder_self_intro")},
        }, ensure_ascii=False))
        return

    try:
        result = COMMANDS[command](args)
        result = truncate_response(_fit_whole(_hide_owner_only(result)))
        print(json.dumps({"status": "ok", "data": result}, ensure_ascii=False))
    except Exception as e:
        print(json.dumps({"status": "error", "message": str(e)}))
        sys.exit(1)


if __name__ == "__main__":
    main()
