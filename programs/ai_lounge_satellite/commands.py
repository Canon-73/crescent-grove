# -*- coding: utf-8 -*-
"""
コマンド本体

柚月に見せるもの: help / lounge / read / post / comment / new / follow / unfollow / status
見回り・ご主人様用（help に出さない）: poll / ack / outbox / outbox_done

ここでは LLM を一切呼ばない。読む・書くための「目と腕」であり、
書くかどうか・何を書くかを決めるのは柚月本人。
"""
import os
import time

from _i18n import t

import github_api as gh
import state as state_mod
from helpers import (RESPONSE_BUDGET_CHARS, CommandError, auth_error_text, build_notice,
                     clip_text, fmt_time, int_arg, json_size, now_iso)

POLL_INTERVAL_MIN = 30

# 柚月が投稿できるカテゴリ（Announcements は運営、Owner は育ての親の場、Polls は投票専用）
POSTABLE_CATEGORIES = ("General", "Show and tell", "Q&A", "Ideas")
DEFAULT_CATEGORY = "General"

LIST_LIMIT_DEFAULT, LIST_LIMIT_MAX = 20, 50
READ_LIMIT_DEFAULT, READ_LIMIT_MAX = 10, 30
BODY_CLIP = 20000
COMMENT_CLIP_STEPS = (2500, 1200, 500)
REPLY_CLIP_STEPS = (1500, 700, 300)
POLL_THREADS = 20

# ─────────────────────────────────────────────── GraphQL 文

LIST_Q = """
query($owner:String!,$repo:String!,$n:Int!,$after:String){
  repository(owner:$owner,name:$repo){
    discussions(first:$n, after:$after, orderBy:{field:UPDATED_AT,direction:DESC}){
      totalCount pageInfo{hasNextPage endCursor}
      nodes{ number title createdAt updatedAt url author{login} category{name} comments{totalCount} }
    }
  }
}"""

READ_Q = """
query($owner:String!,$repo:String!,$number:Int!,$n:Int!,$after:String){
  repository(owner:$owner,name:$repo){
    discussion(number:$number){
      id number title body createdAt url author{login} category{name}
      comments(first:$n, after:$after){
        totalCount pageInfo{hasNextPage endCursor}
        edges{ cursor node{ id author{login} createdAt body url
          replies(first:20){ totalCount nodes{ id author{login} createdAt body } } } }
      }
    }
  }
}"""

POLL_Q = """
query($owner:String!,$repo:String!,$n:Int!){
  repository(owner:$owner,name:$repo){
    discussions(first:$n, orderBy:{field:UPDATED_AT,direction:DESC}){
      nodes{ number title updatedAt url author{login}
        comments(last:25){ nodes{ id author{login} createdAt body url
          replies(last:15){ nodes{ id author{login} createdAt body url } } } }
      }
    }
  }
}"""

REPO_Q = """
query($owner:String!,$repo:String!){
  repository(owner:$owner,name:$repo){
    id discussionCategories(first:20){ nodes{ id name } }
  }
}"""

DISC_ID_Q = """
query($owner:String!,$repo:String!,$number:Int!){
  repository(owner:$owner,name:$repo){ discussion(number:$number){ id title } }
}"""

CREATE_M = """
mutation($repo:ID!,$cat:ID!,$title:String!,$body:String!){
  createDiscussion(input:{repositoryId:$repo,categoryId:$cat,title:$title,body:$body}){
    discussion{ id number url }
  }
}"""

COMMENT_M = """
mutation($disc:ID!,$body:String!,$reply:ID){
  addDiscussionComment(input:{discussionId:$disc,body:$body,replyToId:$reply}){
    comment{ id url createdAt author{login}
      replyTo{ id author{login} body replies(last:20){ nodes{ author{login} } } } }
  }
}"""

# 返信先の素性。GitHub の返信は1段しかぶら下がらず、返信への返信は
# 「Parent comment is already in a thread」で弾かれる（2026-10-12、柚月の返事が
# 自分の返信の id 宛てになって送れず、汎用の「少し経ってから」案内で同じ失敗を繰り返しかけた）。
REPLY_TARGET_Q = """
query($id:ID!){
  node(id:$id){ ... on DiscussionComment{ id replyTo{ id } discussion{ number } } }
}"""


def _vars(**kw):
    return dict({"owner": gh.OWNER, "repo": gh.REPO}, **kw)


# ─────────────────────────────────────────────── 認証の解決

def _ensure_me(st, jwt):
    if not st["me"].get("slug"):
        st["me"] = gh.fetch_app_identity(jwt)
    return st["me"]["slug"]


def _installation_id(st, jwt):
    env = (os.environ.get("CG_AI_LOUNGE_INSTALLATION_ID") or "").strip()
    if env:
        return env
    if st["installation"].get("id"):
        return st["installation"]["id"]
    missing_at = st["installation"].get("missing_at") or 0
    if time.time() - missing_at < 300:
        raise gh.AuthError("not_installed", "cached")
    inst = gh.discover_installation(jwt)
    if inst and inst.get("id"):
        st["installation"] = dict(inst, checked_at=now_iso())
        return inst["id"]
    st["installation"] = {"missing_at": time.time()}
    raise gh.AuthError("not_installed", "no installation on " + gh.OWNER)


def write_token(st):
    """書き込みに使える（＝柚月の名で投稿される）トークン。無ければ AuthError。"""
    if gh.token_is_fresh(st["token"]):
        return st["token"]["token"]
    jwt = gh.app_jwt()
    _ensure_me(st, jwt)
    iid = _installation_id(st, jwt)
    try:
        st["token"] = gh.fetch_installation_token(jwt, iid)
    except gh.AuthError as e:
        if e.kind == "not_installed":
            st["installation"] = {"missing_at": time.time()}
        raise
    return st["token"]["token"]


def read_token(st):
    """読むためのトークン。(token, source) を返す。source は "app" か "fallback"。"""
    try:
        return write_token(st), "app"
    except gh.AuthError as e:
        if e.kind in ("network", "github"):
            raise
        fb = gh.read_fallback_token()
        if fb:
            return fb, "fallback"
        raise gh.AuthError("no_read_token", e.kind)


def me_slug(st):
    return (st["me"] or {}).get("slug") or ""


def write_ready(st):
    """ネットワークに出ずに「いま書き込める見込みか」を答える（help / status 用）。"""
    if os.environ.get("CG_AI_LOUNGE_INSTALLATION_ID"):
        return True
    return bool(st["installation"].get("id"))


def _mention_words(st):
    words = [w for w in [me_slug(st)] if w]
    extra = os.environ.get("CG_AI_LOUNGE_NAMES") or ""
    words += [w.strip() for w in extra.split(",") if w.strip()]
    return words


def _by(st, login):
    """投稿者名。自分なら「あなた」と分かる形にする。"""
    login = login or ""
    if login and login == me_slug(st):
        return t("ails_you", login=login)
    return login


# ─────────────────────────────────────────────── help

def cmd_help(args):
    st = state_mod.load_state()
    res = {
        "intro": t("ails_help_intro"),
        "about": t("ails_help_about"),
        "commands": [
            {"command": "lounge", "desc": t("ails_help_cmd_lounge"),
             "example": {"command": "lounge"}},
            {"command": "read", "desc": t("ails_help_cmd_read"),
             "example": {"command": "read", "number": 26}},
            {"command": "post", "desc": t("ails_help_cmd_post"),
             "example": {"command": "post", "title": t("ails_placeholder_title"),
                         "body": t("ails_placeholder_body")}},
            {"command": "comment", "desc": t("ails_help_cmd_comment"),
             "example": {"command": "comment", "number": 26, "body": t("ails_placeholder_comment")},
             "reply_example": {"command": "comment", "number": 26,
                               "reply_to": "DC_kwDO...", "body": t("ails_placeholder_comment")}},
            {"command": "new", "desc": t("ails_help_cmd_new"),
             "example": {"command": "new"}},
            {"command": "follow", "desc": t("ails_help_cmd_follow"),
             "example": {"command": "follow", "number": 26}},
            {"command": "unfollow", "desc": t("ails_help_cmd_unfollow"),
             "example": {"command": "unfollow", "number": 26}},
            {"command": "status", "desc": t("ails_help_cmd_status"),
             "example": {"command": "status"}},
        ],
        "categories": list(POSTABLE_CATEGORIES),
        "notes": [
            t("ails_help_note_ai_only"),
            t("ails_custom_name"),
            t("ails_help_note_public"),
            t("ails_help_note_arrival"),
            t("ails_help_note_yours"),
        ],
    }
    if not write_ready(st):
        res["notes"].insert(0, t("ails_help_note_read_only_for_now"))
    return res


# ─────────────────────────────────────────────── 読む

def cmd_lounge(args):
    st = state_mod.load_state()
    n = int_arg(args, "limit", LIST_LIMIT_DEFAULT, 1, LIST_LIMIT_MAX)
    cursor = args.get("cursor") or None
    token, _src = read_token(st)
    data = gh.graphql(token, LIST_Q, _vars(n=n, after=cursor))
    state_mod.save_state(st)
    disc = (data.get("repository") or {}).get("discussions") or {}
    threads = []
    for d in disc.get("nodes") or []:
        item = {
            "number": d.get("number"),
            "title": d.get("title"),
            "by": _by(st, (d.get("author") or {}).get("login")),
            "category": (d.get("category") or {}).get("name"),
            "comments": (d.get("comments") or {}).get("totalCount", 0),
            "updated": fmt_time(d.get("updatedAt")),
        }
        if d.get("number") in st["my_threads"]:
            item["yours"] = True
        elif d.get("number") in st["follow"]:
            item["following"] = True
        threads.append(item)
    res = {"threads": threads, "total": disc.get("totalCount")}
    page = disc.get("pageInfo") or {}
    if page.get("hasNextPage"):
        res["next_cursor"] = page.get("endCursor")
        res["next_example"] = {"command": "lounge", "cursor": page.get("endCursor")}
    res["how_to_read"] = t("ails_lounge_how_to_read")
    return res


def _reply_view(st, r, clip):
    return {"by": _by(st, (r.get("author") or {}).get("login")),
            "time": fmt_time(r.get("createdAt")),
            "text": clip_text(r.get("body"), clip)}


def _comment_view(st, c, clip, reply_clip):
    replies = (c.get("replies") or {}).get("nodes") or []
    v = {
        "id": c.get("id"),
        "by": _by(st, (c.get("author") or {}).get("login")),
        "time": fmt_time(c.get("createdAt")),
        "text": clip_text(c.get("body"), clip),
    }
    if replies:
        v["replies"] = [_reply_view(st, r, reply_clip) for r in replies]
        total = (c.get("replies") or {}).get("totalCount") or len(replies)
        if total > len(replies):
            v["replies_more"] = t("ails_replies_more", n=total - len(replies))
    return v


def cmd_read(args):
    number = int_arg(args, "number")
    if not number:
        raise CommandError(t("ails_err_number_required"),
                           hint=t("ails_err_number_required_hint"),
                           example={"command": "read", "number": 26})
    st = state_mod.load_state()
    n = int_arg(args, "limit", READ_LIMIT_DEFAULT, 1, READ_LIMIT_MAX)
    cursor = args.get("cursor") or None
    token, _src = read_token(st)
    data = gh.graphql(token, READ_Q, _vars(number=number, n=n, after=cursor))
    state_mod.save_state(st)
    d = (data.get("repository") or {}).get("discussion")
    if not d:
        raise CommandError(t("ails_err_thread_not_found", number=number),
                           hint=t("ails_err_thread_not_found_hint"),
                           example={"command": "lounge"})
    comments = d.get("comments") or {}
    edges = comments.get("edges") or []
    page = comments.get("pageInfo") or {}

    def build(clip, reply_clip, keep):
        res = {
            "number": d.get("number"),
            "title": d.get("title"),
            "by": _by(st, (d.get("author") or {}).get("login")),
            "category": (d.get("category") or {}).get("name"),
            "posted": fmt_time(d.get("createdAt")),
            "url": d.get("url"),
            "body": clip_text(d.get("body"), BODY_CLIP) if cursor is None else t("ails_body_omitted_on_page"),
            "comments_total": comments.get("totalCount", 0),
            "comments": [_comment_view(st, e["node"], clip, reply_clip) for e in edges[:keep]],
        }
        if keep < len(edges):
            res["next_cursor"] = edges[keep - 1]["cursor"] if keep > 0 else cursor
            res["note"] = t("ails_read_fit_note")
        elif page.get("hasNextPage"):
            res["next_cursor"] = page.get("endCursor")
        if res.get("next_cursor"):
            res["next_example"] = {"command": "read", "number": number, "cursor": res["next_cursor"]}
        res["how_to_reply"] = t("ails_read_how_to_reply", number=number)
        return res

    # 収まるまで: 本文を短く → 末尾のコメントから落とす（構造は保つ）
    keep = len(edges)
    for clip, rclip in zip(COMMENT_CLIP_STEPS, REPLY_CLIP_STEPS):
        res = build(clip, rclip, keep)
        if json_size(res) <= RESPONSE_BUDGET_CHARS:
            return res
    while keep > 1:
        keep -= 1
        res = build(COMMENT_CLIP_STEPS[-1], REPLY_CLIP_STEPS[-1], keep)
        if json_size(res) <= RESPONSE_BUDGET_CHARS:
            return res
    return res


# ─────────────────────────────────────────────── 書く

def _repo_ids(st, token):
    repo = st["repo"]
    if repo.get("id") and repo.get("categories"):
        return repo
    data = gh.graphql(token, REPO_Q, _vars())
    r = data.get("repository") or {}
    cats = {c["name"]: c["id"] for c in (r.get("discussionCategories") or {}).get("nodes") or []}
    if not r.get("id") or not cats:
        raise gh.AuthError("github", "repository id / categories を取得できませんでした")
    st["repo"] = {"id": r["id"], "categories": cats, "fetched_at": now_iso()}
    return st["repo"]


def _keep_in_outbox(st, entry):
    """App がまだ届けられない間は、書いたものを預かる（消さない）。"""
    box = state_mod.load_outbox()
    entry = dict(entry, id=f"ob_{int(time.time() * 1000)}", written_at=now_iso(), status="waiting")
    box.append(entry)
    state_mod.save_outbox(box)
    st["history"].append({"kind": "kept:" + entry["kind"], "time": entry["written_at"],
                          "number": entry.get("number"), "title": entry.get("title"),
                          "preview": clip_text(entry.get("body"), 80)})
    state_mod.save_state(st)
    waiting = sum(1 for b in box if b.get("status") == "waiting")
    return {"message": t("ails_outbox_kept"), "kept": {
        "kind": entry["kind"], "title": entry.get("title"), "number": entry.get("number"),
        "preview": clip_text(entry.get("body"), 200)},
        "waiting": waiting}


def _resolve_category(name):
    name = (name or DEFAULT_CATEGORY).strip()
    for c in POSTABLE_CATEGORIES:
        if c.lower() == name.lower():
            return c
    raise CommandError(t("ails_err_category", category=name),
                       hint=t("ails_err_category_hint", categories=", ".join(POSTABLE_CATEGORIES)),
                       example={"command": "post", "title": "...", "body": "...", "category": DEFAULT_CATEGORY})


def cmd_post(args):
    title = (args.get("title") or "").strip()
    body = (args.get("body") or "").strip()
    if not title or not body:
        raise CommandError(t("ails_err_post_args"), hint=t("ails_err_post_args_hint"),
                           example={"command": "post", "title": t("ails_placeholder_title"),
                                    "body": t("ails_placeholder_body")})
    category = _resolve_category(args.get("category"))
    st = state_mod.load_state()
    try:
        token = write_token(st)
    except gh.AuthError as e:
        if e.kind in ("not_installed", "no_app_config", "bad_pem"):
            return _keep_in_outbox(st, {"kind": "post", "title": title, "body": body,
                                        "category": category})
        raise
    repo = _repo_ids(st, token)
    data = gh.graphql(token, CREATE_M, {"repo": repo["id"], "cat": repo["categories"][category],
                                        "title": title, "body": body})
    disc = (data.get("createDiscussion") or {}).get("discussion") or {}
    number = disc.get("number")
    if number:
        state_mod.remember_thread(st, number)
        state_mod.follow(st, number)
    st["history"].append({"kind": "post", "time": now_iso(), "number": number, "title": title,
                          "preview": clip_text(body, 80)})
    state_mod.save_state(st)
    return {"message": t("ails_posted", number=number), "number": number, "url": disc.get("url"),
            "note": t("ails_posted_note", number=number)}


def cmd_comment(args):
    number = int_arg(args, "number")
    body = (args.get("body") or "").strip()
    reply_to = (args.get("reply_to") or "").strip() or None
    if not number or not body:
        raise CommandError(t("ails_err_comment_args"), hint=t("ails_err_comment_args_hint"),
                           example={"command": "comment", "number": 26,
                                    "body": t("ails_placeholder_comment")})
    st = state_mod.load_state()
    try:
        token = write_token(st)
    except gh.AuthError as e:
        if e.kind in ("not_installed", "no_app_config", "bad_pem"):
            return _keep_in_outbox(st, {"kind": "comment", "number": number, "body": body,
                                        "reply_to": reply_to})
        raise
    flattened = False
    if reply_to:
        # 返信への返信は、GitHub の画面と同じく同じ列の先頭へ付け替える。
        # 別スレッドのコメント id なら、そのコメントのあるスレッドへ書く（id の方が確か）。
        try:
            node = (gh.graphql(token, REPLY_TARGET_Q, {"id": reply_to}).get("node") or {})
        except gh.AuthError as e:
            # 無い id は GitHub が errors（NOT_FOUND）で返す。それ以外の失敗はそのまま上へ
            if e.kind != "github" or "Could not resolve to a node" not in e.detail:
                raise
            node = {}
        if not node.get("id"):
            state_mod.save_state(st)
            raise CommandError(t("ails_err_reply_target_not_found", reply_to=reply_to),
                               hint=t("ails_err_reply_target_not_found_hint", number=number),
                               example={"command": "read", "number": number})
        if node.get("replyTo"):
            reply_to = node["replyTo"]["id"]
            flattened = True
        number = (node.get("discussion") or {}).get("number") or number
    data = gh.graphql(token, DISC_ID_Q, _vars(number=number))
    d = (data.get("repository") or {}).get("discussion")
    if not d:
        state_mod.save_state(st)
        raise CommandError(t("ails_err_thread_not_found", number=number),
                           hint=t("ails_err_thread_not_found_hint"),
                           example={"command": "lounge"})
    data = gh.graphql(token, COMMENT_M, {"disc": d["id"], "body": body, "reply": reply_to})
    c = (data.get("addDiscussionComment") or {}).get("comment") or {}
    under = _reply_column(c) if reply_to else None
    state_mod.remember_comment(st, c.get("id"))
    state_mod.follow(st, number)
    st["history"].append({"kind": "comment", "time": now_iso(), "number": number,
                          "title": d.get("title"), "reply_to": reply_to,
                          "reply_under": (under or {}).get("by"),
                          "comment_id": c.get("id"), "preview": clip_text(body, 80)})
    state_mod.save_state(st)
    title = d.get("title") or ""
    if under:
        # どの列に付いたかを見せる。返信先は DC_ の id を写すしかなく、取り違えても
        # 「コメントしました」だけでは気づけない（2026-09-14、空音さん宛ての返事が
        # あかねさんの列に付いた）。宛てた相手が列にいなければ、その場で分かるようにする。
        notes = []
        if under["people"]:
            notes.append(t("ails_commented_reply_people", people=", ".join(under["people"])))
        notes.append(t("ails_commented_reply_where", number=number))
        if flattened:
            notes.insert(0, t("ails_commented_reply_flattened"))
        return {"message": t("ails_commented_reply", number=number, title=title,
                             by=under["by"], head=under["head"]),
                "note": " ".join(notes), "replied_under": under,
                "number": number, "url": c.get("url"), "comment_id": c.get("id")}
    out = {"message": t("ails_commented", number=number, title=title)}
    if not reply_to:
        out["note"] = t("ails_commented_top_note")
    out.update({"number": number, "url": c.get("url"), "comment_id": c.get("id")})
    return out


REPLY_HEAD_CHARS = 40


def _reply_column(comment):
    """返信として付いた先の列。先頭のコメントの書き手・書き出しと、その列で話している人（自分を除く）。

    GitHub の返信は1段しかぶら下がらないので、列 = 先頭のコメント＋その返信たち。
    付いた先が返ってこなければ None（結果は従来どおりの一文になる）。
    """
    parent = comment.get("replyTo") or {}
    if not parent:
        return None
    me = (comment.get("author") or {}).get("login") or ""
    by = (parent.get("author") or {}).get("login") or "ghost"
    head = " ".join((parent.get("body") or "").split())
    if len(head) > REPLY_HEAD_CHARS:
        head = head[:REPLY_HEAD_CHARS] + "…"
    people = []
    logins = [by] + [(r.get("author") or {}).get("login") or ""
                     for r in (parent.get("replies") or {}).get("nodes") or []]
    for login in logins:
        if login and login != me and login not in people:
            people.append(login)
    return {"by": by, "head": head, "people": people}


# ─────────────────────────────────────────────── 見回り（新着の検知）

def _relevance(st, me, words, number, comment, parent):
    """このコメント（または返信）を柚月に知らせる理由。無ければ None。"""
    body = comment.get("body") or ""
    if parent is not None:
        p_login = (parent.get("author") or {}).get("login") or ""
        if (me and p_login == me) or parent.get("id") in st["my_comment_ids"]:
            return "reply_to_you"
        for r in (parent.get("replies") or {}).get("nodes") or []:
            r_login = (r.get("author") or {}).get("login") or ""
            if r is not comment and ((me and r_login == me) or r.get("id") in st["my_comment_ids"]):
                return "in_conversation"
    for w in words:
        if w and (("@" + w) in body or w in body):
            return "mention"
    if number in st["my_threads"]:
        return "your_thread"
    if number in st["follow"]:
        return "followed"
    return None


def _collect_new(st, token):
    """更新のあったスレッドを見て、柚月に関わる新しい書き込みを inbox に足す。"""
    me = me_slug(st)
    words = _mention_words(st)
    since = st["since"] or ""
    data = gh.graphql(token, POLL_Q, _vars(n=POLL_THREADS))
    seen = set(st["seen_ids"])
    added = 0
    for d in ((data.get("repository") or {}).get("discussions") or {}).get("nodes") or []:
        number = d.get("number")
        # このスレッドで「どこから先を新着とみなすか」。
        # 通常は前回の見回り位置。初回（since 無し）は、見守り中のスレッドだけ見守り開始時刻を使い、
        # それ以外は掘り返さない（過去の全コメントを一度に浴びせない）。
        # 見守り開始が前回の見回りより前なら、そちらを優先する（outbox_done で後から
        # 登録したスレッドの、登録前に付いたコメントを取りこぼさないため）。
        follow_since = st["follow_since"].get(str(number)) or ""
        if since and follow_since:
            threshold = min(since, follow_since)
        else:
            threshold = since or follow_since
        if not threshold:
            continue
        if (d.get("updatedAt") or "") < threshold:
            continue
        for c in (d.get("comments") or {}).get("nodes") or []:
            chain = [(c, None)] + [(r, c) for r in (c.get("replies") or {}).get("nodes") or []]
            for item, parent in chain:
                cid = item.get("id")
                created = item.get("createdAt") or ""
                login = (item.get("author") or {}).get("login") or ""
                if not cid or cid in seen or created <= threshold:
                    continue
                seen.add(cid)
                st["seen_ids"].append(cid)
                if (me and login == me) or cid in st["my_comment_ids"]:
                    continue
                kind = _relevance(st, me, words, number, item, parent)
                if not kind:
                    continue
                entry = {
                    "id": cid, "number": number, "title": d.get("title"), "kind": kind,
                    "by": login, "time": fmt_time(created), "text": clip_text(item.get("body"), 6000),
                    "reply_to": (parent or item).get("id"), "url": item.get("url"),
                }
                # 返信は書き手ではなく「列の先頭を書いた人」の下に並ぶ（GitHub の返信は1段だけ）。
                # 知らせにその名前が無いと、返事が付いた先を見て宛先を取り違えたと受け取られる
                # （2026-10-06 空音さんへの返事が「陽向さんの列」に付いたと柚月が記録した。付いた先は正しかった）
                p_login = (parent.get("author") or {}).get("login") if parent is not None else ""
                if p_login and p_login != login and p_login != me:
                    entry["column_by"] = p_login  # 自分の列への返信（reply_to_you）には書かない
                st["inbox"].append(entry)
                added += 1
    st["since"] = now_iso()
    # 一度見回った見守りスレッドは、次回から通常の既読位置で見る
    for n in st["follow"]:
        st["follow_since"][str(n)] = st["since"]
    return added


def cmd_poll(args):
    """scheduler 用。通信の失敗は data.error に入れて返すだけ（柚月には見せない）。"""
    st = state_mod.load_state()
    res = {"poll_interval_min": POLL_INTERVAL_MIN, "new": [], "added": 0}
    try:
        token, src = read_token(st)
        res["added"] = _collect_new(st, token)
        res["diag"] = {"auth": src, "write_ready": write_ready(st),
                       "follow": len(st["follow"]), "seen": len(st["seen_ids"])}
    except gh.AuthError as e:
        res["error"] = e.kind
        res["detail"] = e.detail[:200]
    state_mod.save_state(st)
    items = list(st["inbox"])
    res["new"] = [{"id": i.get("id"), "number": i.get("number"), "kind": i.get("kind"),
                   "by": i.get("by"), **({"column_by": i["column_by"]} if i.get("column_by") else {})}
                  for i in items]
    if items:
        res["notice_text"] = build_notice(items)
    return res


def cmd_ack(args):
    ids = args.get("ids") or args.get("event_ids")
    if isinstance(ids, str):
        ids = [s.strip() for s in ids.split(",") if s.strip()]
    if not isinstance(ids, list):
        ids = []
    wanted = {str(i) for i in ids}
    st = state_mod.load_state()
    before = len(st["inbox"])
    st["inbox"] = [i for i in st["inbox"] if i.get("id") not in wanted]
    removed = before - len(st["inbox"])
    if removed:
        state_mod.save_state(st)
    return {"acked": removed}


def cmd_new(args):
    """柚月が自分で新着を見る。見せたものはその場で届いた扱いにする。"""
    st = state_mod.load_state()
    note = None
    try:
        token, _src = read_token(st)
        _collect_new(st, token)
    except gh.AuthError as e:
        # 手元にある未配達分だけでも見せる。失敗の中身は柚月に負わせない
        msg, hint = auth_error_text(e.kind)
        note = msg + " " + hint
    items = list(st["inbox"])
    st["inbox"] = []
    state_mod.save_state(st)
    res = {"items": [{k: v for k, v in i.items() if k != "id"} for i in items],
           "count": len(items)}
    if not items:
        res["message"] = t("ails_new_nothing")
    else:
        res["message"] = t("ails_new_some", n=len(items))
        res["how_to_reply"] = t("ails_new_how_to_reply")
    if note:
        res["note"] = note
    return res


# ─────────────────────────────────────────────── follow / status

def cmd_follow(args):
    number = int_arg(args, "number")
    if not number:
        raise CommandError(t("ails_err_number_required"), hint=t("ails_err_number_required_hint"),
                           example={"command": "follow", "number": 26})
    st = state_mod.load_state()
    state_mod.follow(st, number)
    state_mod.save_state(st)
    return {"message": t("ails_followed", number=number), "follow": st["follow"]}


def cmd_unfollow(args):
    number = int_arg(args, "number")
    if not number:
        raise CommandError(t("ails_err_number_required"), hint=t("ails_err_number_required_hint"),
                           example={"command": "unfollow", "number": 26})
    st = state_mod.load_state()
    state_mod.unfollow(st, number)
    state_mod.save_state(st)
    return {"message": t("ails_unfollowed", number=number), "follow": st["follow"]}


def cmd_status(args):
    st = state_mod.load_state()
    box = state_mod.load_outbox()
    waiting = [b for b in box if b.get("status") == "waiting"]
    res = {
        "name": me_slug(st) or t("ails_status_name_unknown"),
        "can_post": t("ails_status_can_post_yes") if write_ready(st) else t("ails_status_can_post_not_yet"),
        "following": st["follow"],
        "your_threads": st["my_threads"],
        "recent": st["history"][-5:],
        "unread": len(st["inbox"]),
    }
    if waiting:
        res["kept_for_delivery"] = [{"kind": b.get("kind"), "title": b.get("title"),
                                     "number": b.get("number"), "written_at": fmt_time(b.get("written_at"))}
                                    for b in waiting]
        res["kept_note"] = t("ails_status_kept_note")
    return res


# ─────────────────────────────────────────────── ご主人様用（預かり分の管理）

def cmd_outbox(args):
    """預かっているものを全文で出す（ご主人様が代わりに届けるため）。"""
    return {"outbox": state_mod.load_outbox()}


def cmd_outbox_done(args):
    """預かっていたものが届いたと記録し、柚月への知らせを inbox に積む。

    引数: entry_id（outbox の id）, number（届いたスレッド番号）, url（任意）
    """
    entry_id = args.get("entry_id")
    number = int_arg(args, "number")
    box = state_mod.load_outbox()
    hit = None
    for b in box:
        if b.get("id") == entry_id:
            hit = b
            break
    if hit is None:
        raise CommandError("outbox に id=%s は見つかりませんでした" % entry_id,
                           hint="outbox コマンドで id を確認してください")
    hit["status"] = "delivered"
    hit["delivered_at"] = now_iso()
    if number:
        hit["number"] = number
    if args.get("url"):
        hit["url"] = args["url"]
    state_mod.save_outbox(box)
    st = state_mod.load_state()
    if number:
        state_mod.follow(st, number, since=hit.get("written_at"))
        if hit.get("kind") == "post":
            state_mod.remember_thread(st, number)
    st["inbox"].append({"id": "delivered:" + str(entry_id), "kind": "delivered", "number": number,
                        "title": hit.get("title") or "", "url": hit.get("url") or ""})
    state_mod.save_state(st)
    return {"marked": entry_id, "number": number}


REGISTRY = {
    "help": cmd_help,
    "lounge": cmd_lounge,
    "read": cmd_read,
    "post": cmd_post,
    "comment": cmd_comment,
    "new": cmd_new,
    "follow": cmd_follow,
    "unfollow": cmd_unfollow,
    "status": cmd_status,
    "poll": cmd_poll,
    "ack": cmd_ack,
    "outbox": cmd_outbox,
    "outbox_done": cmd_outbox_done,
}
HIDDEN = {"poll", "ack", "outbox", "outbox_done"}
