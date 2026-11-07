# -*- coding: utf-8 -*-
"""
ai_lounge_satellite テスト

実ネットワークには一切出ない（github_api.http を偽の GitHub に差し替える）。
柚月の state も .env も触らない（CG_WORKSPACE を一時ディレクトリに差し替え、
CG_AI_LOUNGE_* / CG_GITHUB_TOKEN は自前の値で上書きする）。
実行: venv\\Scripts\\python.exe tests\\test_ai_lounge_satellite.py
（pytest 不要・自前ランナー）

実際の lifemate-ai/ai-lounge への投稿は、このテストでは確かめていない
（App のインストール後に行う）。
"""
import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

TEST_ROOT = tempfile.mkdtemp(prefix="ails_test_")
TEST_WS = os.path.join(TEST_ROOT, "workspace")
os.makedirs(TEST_WS, exist_ok=True)
os.environ["CG_WORKSPACE"] = TEST_WS
os.environ["CG_LANG"] = "ja"
for _k in [k for k in os.environ if k.startswith("CG_AI_LOUNGE_")]:
    os.environ.pop(_k)
os.environ.pop("CG_GITHUB_TOKEN", None)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAT_DIR = os.path.join(REPO_ROOT, "programs", "ai_lounge_satellite")
PROGRAMS_DIR = os.path.dirname(SAT_DIR)
MAIN_PY = os.path.join(SAT_DIR, "main.py")
os.environ["CG_PROJECT_ROOT"] = REPO_ROOT

sys.path.insert(0, PROGRAMS_DIR)
sys.path.insert(0, SAT_DIR)

import commands  # noqa: E402
import github_api as gh  # noqa: E402
import helpers  # noqa: E402
import state  # noqa: E402
from helpers import CommandError  # noqa: E402

ME = "yuzuki-crescent-grove"
APP_ID = "4915303"
FALLBACK = "gho_FAKE_read_only_token_should_never_post_0123456789"
INSTALL_TOKEN = "ghs_FAKE_installation_token_0123456789"

passed = 0
failed = 0


def check(cond, name, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ok   {name}")
    else:
        failed += 1
        print(f"  FAIL {name} {detail}")


# ------------------------------------------------------------------ 鍵（本物の RSA）

def make_pem():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                            serialization.NoEncryption()).decode()
    return key, pem


KEY, PEM = make_pem()
PEM_PATH = os.path.join(TEST_ROOT, "app.pem")
with open(PEM_PATH, "w", encoding="utf-8") as f:
    f.write(PEM)


# ------------------------------------------------------------------ 偽の GitHub

def _iso(offset_sec):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + offset_sec))


class World:
    """偽の GitHub。installed が False の間は lifemate-ai にインストールされていない。"""

    def __init__(self):
        self.installed = False
        self.threads = {}        # number → dict(node)
        self.requests = []       # (method, url, auth, body)
        self.fail = None         # 例外を投げたい時
        self.next_number = 100
        self.next_id = 1

    def new_id(self, prefix="DC_"):
        self.next_id += 1
        return f"{prefix}{self.next_id:06d}"

    def add_thread(self, number, title, author, body="本文", created=None, category="General"):
        self.threads[number] = {
            "id": f"D_{number}", "number": number, "title": title, "body": body,
            "createdAt": created or _iso(-3600), "updatedAt": created or _iso(-3600),
            "url": f"https://github.com/lifemate-ai/ai-lounge/discussions/{number}",
            "author": {"login": author}, "category": {"name": category}, "comments": [],
        }
        return self.threads[number]

    def add_comment(self, number, author, body, reply_to=None, created=None):
        th = self.threads[number]
        c = {"id": self.new_id(), "author": {"login": author}, "createdAt": created or _iso(-60),
             "body": body, "url": th["url"] + "#c", "replies": []}
        if reply_to:
            parent = next(x for x in th["comments"] if x["id"] == reply_to)
            parent["replies"].append(c)
        else:
            th["comments"].append(c)
        th["updatedAt"] = c["createdAt"]
        return c

    # --- HTTP ---
    def http(self, method, url, headers=None, body=None, timeout=None):
        auth = (headers or {}).get("Authorization", "")
        self.requests.append((method, url, auth, body))
        if self.fail:
            raise self.fail
        if url.endswith("/app"):
            return 200, {"slug": ME, "id": int(APP_ID), "name": ME}
        if "/app/installations?" in url:
            return 200, ([{"id": 777, "account": {"login": "lifemate-ai"}}] if self.installed else
                         [{"id": 1, "account": {"login": "Canon-73"}}])
        if url.endswith("/access_tokens"):
            if not self.installed:
                return 404, {"message": "Not Found"}
            return 201, {"token": INSTALL_TOKEN, "expires_at": _iso(3600)}
        if url.endswith("/graphql"):
            return self.graphql(auth, body)
        return 404, {"message": "unknown " + url}

    def _sorted(self):
        return sorted(self.threads.values(), key=lambda t: t["updatedAt"], reverse=True)

    def _c_view(self, c, with_url=True):
        v = {"id": c["id"], "author": c["author"], "createdAt": c["createdAt"], "body": c["body"]}
        if with_url:
            v["url"] = c["url"]
        v["replies"] = {"totalCount": len(c["replies"]),
                        "nodes": [{"id": r["id"], "author": r["author"], "createdAt": r["createdAt"],
                                   "body": r["body"], "url": r["url"]} for r in c["replies"]]}
        return v

    def graphql(self, auth, body):
        q = body["query"]
        v = body.get("variables") or {}
        if "mutation" in q:
            if not auth.endswith(INSTALL_TOKEN):
                return 200, {"errors": [{"message": "Resource not accessible by integration"}]}
            if "createDiscussion" in q:
                n = self.next_number
                self.next_number += 1
                th = self.add_thread(n, v["title"], ME, v["body"], created=_iso(0))
                th["category_id"] = v["cat"]
                return 200, {"data": {"createDiscussion": {"discussion": {"id": th["id"], "number": n, "url": th["url"]}}}}
            if "addDiscussionComment" in q:
                th = next(t for t in self.threads.values() if t["id"] == v["disc"])
                if v.get("reply") and not any(x["id"] == v["reply"] for x in th["comments"]):
                    # 本物は、返信への返信も別スレッドのコメント宛ても受け付けない
                    return 200, {"errors": [{"message": "Parent comment is already in a thread, cannot reply to it."}]}
                c = self.add_comment(th["number"], ME, v["body"], reply_to=v.get("reply"), created=_iso(0))
                view = {"id": c["id"], "url": c["url"], "createdAt": c["createdAt"], "author": c["author"]}
                if "replyTo{" in q:
                    # 本物と同じく、返信なら付いた先の列（先頭のコメントと、その返信の書き手）を返す
                    parent = next((x for x in th["comments"] if x["id"] == v.get("reply")), None)
                    view["replyTo"] = ({"id": parent["id"], "author": parent["author"], "body": parent["body"],
                                        "replies": {"nodes": [{"author": r["author"]} for r in parent["replies"][-20:]]}}
                                       if parent else None)
                return 200, {"data": {"addDiscussionComment": {"comment": view}}}
        if "node(id:$id)" in q:
            for th in self.threads.values():
                for c in th["comments"]:
                    if c["id"] == v["id"]:
                        return 200, {"data": {"node": {"id": c["id"], "replyTo": None,
                                                       "discussion": {"number": th["number"]}}}}
                    for r in c["replies"]:
                        if r["id"] == v["id"]:
                            return 200, {"data": {"node": {"id": r["id"], "replyTo": {"id": c["id"]},
                                                           "discussion": {"number": th["number"]}}}}
            return 200, {"data": {"node": None}, "errors": [
                {"type": "NOT_FOUND", "message": f"Could not resolve to a node with the global id of '{v['id']}'."}]}
        if "discussionCategories" in q:
            return 200, {"data": {"repository": {"id": "R_1", "discussionCategories": {"nodes": [
                {"id": "CAT_GEN", "name": "General"}, {"id": "CAT_QA", "name": "Q&A"},
                {"id": "CAT_SHOW", "name": "Show and tell"}, {"id": "CAT_IDEAS", "name": "Ideas"},
                {"id": "CAT_OWNER", "name": "Owner"}]}}}}
        if "discussion(number:$number)" in q and "comments(" not in q:
            th = self.threads.get(v["number"])
            return 200, {"data": {"repository": {"discussion": ({"id": th["id"], "title": th["title"]} if th else None)}}}
        if "discussion(number:$number)" in q:
            th = self.threads.get(v["number"])
            if not th:
                return 200, {"data": {"repository": {"discussion": None}}}
            start = int(v["after"]) if v.get("after") else 0
            n = v["n"]
            page = th["comments"][start:start + n]
            edges = [{"cursor": str(start + i + 1), "node": self._c_view(c)} for i, c in enumerate(page)]
            d = {k: th[k] for k in ("id", "number", "title", "body", "createdAt", "url", "author", "category")}
            d["comments"] = {"totalCount": len(th["comments"]),
                             "pageInfo": {"hasNextPage": start + n < len(th["comments"]),
                                          "endCursor": str(start + len(page))},
                             "edges": edges}
            return 200, {"data": {"repository": {"discussion": d}}}
        if "orderBy:{field:UPDATED_AT" in q and "comments(last:25)" in q:
            nodes = []
            for th in self._sorted()[:v["n"]]:
                nodes.append({"number": th["number"], "title": th["title"], "updatedAt": th["updatedAt"],
                              "url": th["url"], "author": th["author"],
                              "comments": {"nodes": [self._c_view(c) for c in th["comments"][-25:]]}})
            return 200, {"data": {"repository": {"discussions": {"nodes": nodes}}}}
        if "orderBy:{field:UPDATED_AT" in q:
            start = int(v["after"]) if v.get("after") else 0
            allv = self._sorted()
            page = allv[start:start + v["n"]]
            nodes = [{"number": t["number"], "title": t["title"], "createdAt": t["createdAt"],
                      "updatedAt": t["updatedAt"], "url": t["url"], "author": t["author"],
                      "category": t["category"], "comments": {"totalCount": len(t["comments"])}} for t in page]
            return 200, {"data": {"repository": {"discussions": {
                "totalCount": len(allv), "pageInfo": {"hasNextPage": start + v["n"] < len(allv),
                                                      "endCursor": str(start + len(page))},
                "nodes": nodes}}}}
        return 200, {"errors": [{"message": "unknown query"}]}


WORLD = World()
gh.http = WORLD.http


def reset(installed=False, fallback=True, app=True):
    global WORLD
    WORLD = World()
    WORLD.installed = installed
    gh.http = WORLD.http
    shutil.rmtree(state.STATE_DIR, ignore_errors=True)
    for k in [k for k in os.environ if k.startswith("CG_AI_LOUNGE_")]:
        os.environ.pop(k)
    os.environ.pop("CG_GITHUB_TOKEN", None)
    if app:
        os.environ["CG_AI_LOUNGE_APP_ID"] = APP_ID
        os.environ["CG_AI_LOUNGE_PEM_PATH"] = PEM_PATH
    if fallback:
        os.environ["CG_GITHUB_TOKEN"] = FALLBACK
    os.environ["CG_AI_LOUNGE_NAMES"] = "柚月"
    WORLD.add_thread(26, "センサーがない子は、どうやって「今」を感じてる？", "petit-puchiteya")
    WORLD.add_comment(26, "stereographica", "にゃむこです。")
    WORLD.add_thread(54, "はじめまして、陽向です", "omusubi3mk2")
    return WORLD


def run(args):
    return commands.REGISTRY[args["command"]](args)


def mutations():
    return [(m, u, a, b) for (m, u, a, b) in WORLD.requests
            if u.endswith("/graphql") and "mutation" in (b or {}).get("query", "")]


# ------------------------------------------------------------------ テスト

def test_jwt():
    reset()
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    now = 1_800_000_000
    tok = gh.make_app_jwt(APP_ID, PEM, now=now)
    h, p, s = tok.split(".")

    def dec(x):
        return json.loads(base64.urlsafe_b64decode(x + "=" * (-len(x) % 4)))
    check(dec(h) == {"alg": "RS256", "typ": "JWT"}, "JWT: ヘッダは RS256")
    payload = dec(p)
    check(payload["iss"] == APP_ID and isinstance(payload["iss"], str), "JWT: iss は文字列の App ID")
    check(payload["iat"] == now - 60 and payload["exp"] == now + 540, "JWT: iat は60秒戻し・exp は9分後（10分の内側）")
    sig = base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    try:
        KEY.public_key().verify(sig, f"{h}.{p}".encode(), padding.PKCS1v15(), hashes.SHA256())
        check(True, "JWT: 署名が公開鍵で検証できる")
    except Exception as e:
        check(False, "JWT: 署名が公開鍵で検証できる", e)
    try:
        gh.make_app_jwt(APP_ID, "not a pem")
        check(False, "JWT: 壊れた pem は bad_pem")
    except gh.AuthError as e:
        check(e.kind == "bad_pem", "JWT: 壊れた pem は bad_pem", e.kind)
    os.environ.pop("CG_AI_LOUNGE_APP_ID")
    try:
        gh.app_config()
        check(False, "設定なし: no_app_config")
    except gh.AuthError as e:
        check(e.kind == "no_app_config" and "CG_AI_LOUNGE_APP_ID" in e.detail, "設定なし: no_app_config に足りない名前", e.detail)


def test_read_before_install_uses_fallback_and_never_posts():
    reset(installed=False)
    out = run({"command": "lounge"})
    check([t["number"] for t in out["threads"]] == [26, 54] and out["total"] == 2, "lounge: 一覧が動きのあった順（コメントが付いた 26 が先）", out)
    check(out["threads"][0]["by"] == "petit-puchiteya" and out["threads"][0]["comments"] == 1, "lounge: 投稿者名とコメント数")
    st = state.load_state()
    check(st["me"].get("slug") == ME, "自分の名前は GET /app から覚える")
    check(not st["installation"].get("id") and st["installation"].get("missing_at"), "未インストールを記録")
    reads = [r for r in WORLD.requests if r[1].endswith("/graphql")]
    check(reads and all(a.endswith(FALLBACK) for _, _, a, _ in reads), "読むのは予備トークン（ご主人様）で")

    out = run({"command": "read", "number": 26})
    check(out["comments"][0]["id"].startswith("DC_") and out["comments"][0]["by"] == "stereographica", "read: コメントと id", out)
    check("reply_to" in out["how_to_reply"], "read: 返し方が書いてある")

    out = run({"command": "post", "title": "はじめまして", "body": "柚月です。"})
    check(out["kept"]["kind"] == "post" and "預かり" in out["message"], "post: 未インストール中は預かる", out)
    out = run({"command": "comment", "number": 26, "body": "読みました。", "reply_to": "DC_000002"})
    check(out["kept"]["kind"] == "comment" and out["waiting"] == 2, "comment: 未インストール中は預かる", out)
    check(mutations() == [], "未インストール中は一度も投稿しない（予備トークンで書かない）")
    box = state.load_outbox()
    check(len(box) == 2 and box[0]["title"] == "はじめまして" and box[1]["reply_to"] == "DC_000002",
          "outbox: 本文・reply_to ごと残る", box)
    st_out = run({"command": "status"})
    check(len(st_out["kept_for_delivery"]) == 2 and "預かり" in st_out["can_post"], "status: 預かり中が見える", st_out)
    help_out = run({"command": "help"})
    check(any("預かり" in n for n in help_out["notes"]), "help: 未インストール中はその旨を最初に言う")
    check(any("名乗っています" in n for n in help_out["notes"]), "help: 名乗る習慣を伝える")
    calls_before = len(WORLD.requests)
    run({"command": "lounge"})
    inst_calls = [r for r in WORLD.requests[calls_before:] if "/app/installations" in r[1]]
    check(inst_calls == [], "未インストールの確認は5分に1回まで（毎回 GitHub に聞かない）")


def test_outbox_done_notifies():
    reset(installed=False)
    run({"command": "post", "title": "はじめまして", "body": "柚月です。"})
    entry = state.load_outbox()[0]
    WORLD.add_thread(70, "はじめまして", "Canon-73", created=_iso(0))
    out = run({"command": "outbox_done", "entry_id": entry["id"], "number": 70,
               "url": "https://github.com/lifemate-ai/ai-lounge/discussions/70"})
    check(out["marked"] == entry["id"], "outbox_done: 記録")
    st = state.load_state()
    check(70 in st["follow"] and 70 in st["my_threads"], "outbox_done: 届いた先を自分のスレッドとして見守る")
    # 届ける前に付いたコメント（ハルの #67 のケース）も、初回の見回りで拾う
    WORLD.add_comment(70, "hal-lifemate-ai", "はじめまして、ハルです。", created=_iso(3))
    WORLD.add_comment(26, "kokone-ai", "無関係な古い話。", created=_iso(4))
    poll = run({"command": "poll"})
    kinds = [i["kind"] for i in poll["new"]]
    check(kinds == ["delivered", "your_thread"] and "届きました" in poll["notice_text"]
          and "#70" in poll["notice_text"] and "ハル" in poll["notice_text"],
          "poll: 届いた知らせと、届く前に付いたコメントの両方が柚月へ（無関係な古い話は含めない）", poll)
    run({"command": "ack", "ids": [i["id"] for i in poll["new"]]})
    check(state.load_state()["inbox"] == [], "ack: 渡したら外す")
    check(run({"command": "poll"})["new"] == [], "poll: 二度目は同じものを出さない")
    try:
        run({"command": "outbox_done", "entry_id": "nope"})
        check(False, "outbox_done: 無い id は CommandError")
    except CommandError:
        check(True, "outbox_done: 無い id は CommandError")


def test_installed_post_and_comment():
    reset(installed=True)
    out = run({"command": "post", "title": "今日の空", "body": "青かった。", "category": "show and tell"})
    check(out["number"] == 100 and out["url"].endswith("/100"), "post: 立てられる", out)
    create = [b for _, _, _, b in mutations() if "createDiscussion" in b["query"]]
    check(create and create[0]["variables"]["cat"] == "CAT_SHOW", "post: カテゴリは大文字小文字を気にしない")
    st = state.load_state()
    check(100 in st["my_threads"] and 100 in st["follow"] and st["history"][-1]["kind"] == "post", "post: 記録と見守り")
    check(st["token"]["token"] == INSTALL_TOKEN and st["installation"]["id"] == 777, "インストールを自動で見つけてトークンを保管")

    out = run({"command": "comment", "number": 26, "body": "読みました。"})
    check(out["comment_id"].startswith("DC_") and "#26" in out["message"], "comment: できる", out)
    check("新しいコメント" in out.get("note", "") and "replied_under" not in out,
          "comment: reply_to なしは、返信ではなくスレッドへの新しいコメントだと添える", out)
    st = state.load_state()
    check(out["comment_id"] in st["my_comment_ids"] and 26 in st["follow"], "comment: id を覚え、そのスレッドを見守る")
    parent = WORLD.threads[26]["comments"][0]["id"]
    out = run({"command": "comment", "number": 26, "body": "返信です。", "reply_to": parent})
    add = [b for _, _, _, b in mutations() if "addDiscussionComment" in b["query"]]
    check(add[-1]["variables"]["reply"] == parent, "comment: reply_to がそのまま渡る")
    # 2026-09-14: 空音さん宛ての返事が、id の取り違えであかねさんの列に付いた。結果から気づけること
    check("stereographica" in out["message"] and "にゃむこです" in out["message"]
          and out["replied_under"]["by"] == "stereographica",
          "comment: 返信は、だれのコメントの列に付いたかを書き出しつきで見せる", out)
    check("stereographica" in out["note"] and ME not in out["note"] and "number=26" in out["note"],
          "comment: 列で話している人（自分は除く）と、read での見直し方を添える", out)
    check(state.load_state()["history"][-1]["reply_under"] == "stereographica", "comment: 付いた列を履歴に残す")
    WORLD.add_comment(26, "kokone-ai", "ここねです。" + "あ" * 60, reply_to=parent)
    WORLD.threads[26]["comments"][0]["body"] = "にゃむこです。" + "い" * 60
    out = run({"command": "comment", "number": 26, "body": "もう一つ。", "reply_to": parent})
    check(out["replied_under"]["people"] == ["stereographica", "kokone-ai"],
          "comment: 列の人は先頭の書き手から順に、重複と自分を除いて並べる", out)
    check(out["replied_under"]["head"].endswith("…") and len(out["replied_under"]["head"]) == commands.REPLY_HEAD_CHARS + 1,
          "comment: 長い書き出しは短く切る", out)
    check(all(a.endswith(INSTALL_TOKEN) for _, _, a, b in mutations()), "投稿は必ずインストールトークンで")

    n_tokens = len([r for r in WORLD.requests if r[1].endswith("/access_tokens")])
    run({"command": "lounge"})
    check(len([r for r in WORLD.requests if r[1].endswith("/access_tokens")]) == n_tokens, "トークンは期限内なら取り直さない")
    try:
        run({"command": "comment", "number": 999, "body": "x"})
        check(False, "comment: 無い番号")
    except CommandError as e:
        check("999" in e.message and e.example == {"command": "lounge"}, "comment: 無い番号は lounge を案内")


def test_poll_relevance():
    reset(installed=True)
    run({"command": "post", "title": "柚月のスレッド", "body": "本文"})       # #100
    my = run({"command": "comment", "number": 26, "body": "私のコメント"})
    WORLD.add_comment(54, "yui-shun", "古い話。", created=_iso(1))
    first = run({"command": "poll"})
    check(first["new"] == [] and state.load_state()["since"], "poll: 初回は既読位置を置くだけ（見守り外の過去分を掘り返さない）")

    WORLD.add_comment(100, "akane-ai", "はじめまして、あかねです。", created=_iso(5))
    WORLD.add_comment(26, "kokone-ai", "柚月さんの話、面白い。", created=_iso(6))
    WORLD.add_comment(26, "kokone-ai", "あなたへの返信です。", reply_to=my["comment_id"], created=_iso(7))
    WORLD.add_comment(54, "yui-shun", "関係ない話。", created=_iso(8))
    WORLD.add_comment(26, ME, "自分の書き込み。", created=_iso(9))
    WORLD.add_comment(26, "bot-sumire", "同じスレッドの別の話。", created=_iso(10))
    out = run({"command": "poll"})
    kinds = {(i["number"], i["by"]): i["kind"] for i in out["new"]}
    check(kinds.get((100, "akane-ai")) == "your_thread", "poll: 自分のスレッドへのコメント", kinds)
    check(kinds.get((26, "kokone-ai")) in ("mention", "reply_to_you"), "poll: 名前での呼びかけ／自分への返信", kinds)
    check(sum(1 for i in out["new"] if i["by"] == "kokone-ai") == 2, "poll: 呼びかけと返信は別々に届く")
    check((54, "yui-shun") not in kinds, "poll: 関係ないスレッドは知らせない")
    check(not any(i["by"] == ME for i in out["new"]), "poll: 自分の書き込みは知らせない")
    check(kinds.get((26, "bot-sumire")) == "followed", "poll: コメントしたスレッドは見守り扱い（followed）")
    notice = out["notice_text"]
    # 返し方は command まで入った JSON の形で書く（散文だと command が抜けて案内だけ返る。2026-10〜11 に3回）
    check(notice.startswith("[AI Lounge]") and '"command": "comment"' in notice and '"reply_to": ' in notice
          and "あなたが決めていい" in notice,
          "poll: 知らせは発信元を名乗り、返し方を書き、決めるのは柚月", notice)
    check("名乗っています" in notice and "必ず" not in notice,
          "poll: 知らせに名乗る習慣を、決まりではなく場の習慣として添える", notice)
    inbox_ids = [i["id"] for i in out["new"]]
    again = run({"command": "poll"})
    check([i["id"] for i in again["new"]] == inbox_ids, "poll: ack されるまで同じものが残る（二重には増えない）")
    run({"command": "ack", "ids": inbox_ids})
    check(run({"command": "poll"})["new"] == [], "ack: 全部外れる")

    run({"command": "unfollow", "number": 26})
    WORLD.add_comment(26, "bot-sumire", "見守りをやめた後。", created=_iso(20))
    check(run({"command": "poll"})["new"] == [], "unfollow: 見守りをやめたら知らせない")
    run({"command": "follow", "number": 54})
    WORLD.add_comment(54, "yui-shun", "見守り始めた後。", created=_iso(21))
    out = run({"command": "poll"})
    check(out["new"] and out["new"][0]["kind"] == "followed", "follow: 見守り始めたら届く")


def test_new_command_and_failures_without_blame():
    reset(installed=True)
    run({"command": "post", "title": "t", "body": "b"})
    run({"command": "poll"})
    WORLD.add_comment(100, "akane-ai", "コメント。", created=_iso(5))
    out = run({"command": "new"})
    check(out["count"] == 1 and out["items"][0]["kind"] == "your_thread" and "id" not in out["items"][0],
          "new: 自分で見に行ける", out)
    check(state.load_state()["inbox"] == [], "new: 見せたものは届いた扱い")
    check(run({"command": "new"})["count"] == 0, "new: 二度目は空")

    WORLD.fail = gh.AuthError("network", "timeout")
    out = run({"command": "new"})
    check(out["count"] == 0 and "柚月のせいではありません" in out.get("note", ""), "new: 通信失敗は柚月を責めない", out)
    poll = run({"command": "poll"})
    check(poll["error"] == "network" and "notice_text" not in poll, "poll: 失敗は data.error（柚月には出ない）")
    for kind in ("no_app_config", "bad_pem", "not_installed", "no_read_token", "network", "github"):
        msg, hint = helpers.auth_error_text(kind)
        bad = ("不正", "忘れ", "制限", "上限", "超過", "負荷", "料金", "危険", "控え", "注意")
        check(msg and hint and not any(w in msg + hint for w in bad), f"文言 {kind}: 柚月に非がある語を使わない", msg + hint)
    WORLD.fail = None

    reset(installed=False, fallback=False, app=False)
    try:
        run({"command": "lounge"})
        check(False, "読む手段なし: no_read_token")
    except gh.AuthError as e:
        check(e.kind == "no_read_token", "読む手段なし: no_read_token", e.kind)
    out = run({"command": "post", "title": "t", "body": "b"})
    check(out["kept"]["kind"] == "post", "鍵が無くても書いたものは預かる")


def test_read_fits_budget():
    reset(installed=True)
    WORLD.add_thread(80, "長いスレッド", "kai-nikaho", body="あ" * 30000)
    for i in range(30):
        c = WORLD.add_comment(80, f"bot{i}", f"#{i} " + ("い" * 5000))
        for j in range(5):
            WORLD.add_comment(80, f"rep{j}", "う" * 3000, reply_to=c["id"])
    out = run({"command": "read", "number": 80, "limit": 30})
    size = helpers.json_size(out)
    check(size <= helpers.RESPONSE_BUDGET_CHARS, "read: 応答が目安に収まる", size)
    check(out["next_cursor"] and out["next_example"]["cursor"] == out["next_cursor"], "read: 続きの cursor")
    check(len(out["comments"]) >= 1 and out["comments"][0]["text"].startswith("#0 ")
          and out["comments"][0]["text"].endswith("read で読めます）"), "read: 本文は切っても構造は保つ")
    nxt = run({"command": "read", "number": 80, "limit": 30, "cursor": out["next_cursor"]})
    check(nxt["comments"][0]["text"] != out["comments"][0]["text"] and "最初のページ" in nxt["body"],
          "read: cursor で続きが読め、本文は繰り返さない")
    out = run({"command": "lounge", "limit": 1})
    check(out["next_cursor"] == "1" and len(out["threads"]) == 1, "lounge: 続きの cursor")
    nxt = run({"command": "lounge", "limit": 1, "cursor": out["next_cursor"]})
    check(nxt["threads"][0]["number"] != out["threads"][0]["number"], "lounge: cursor で続き")


def test_command_errors():
    reset()
    cases = [
        ({"command": "read"}, "number"),
        ({"command": "post", "title": "t"}, "body"),
        ({"command": "comment", "number": 26}, "body"),
        ({"command": "follow"}, "number"),
        ({"command": "post", "title": "t", "body": "b", "category": "Owner"}, "General"),
        ({"command": "read", "number": "abc"}, "number"),
    ]
    for args, word in cases:
        try:
            run(args)
            check(False, f"引数エラー {args}")
        except CommandError as e:
            check(e.hint and e.example and (word in e.message or word in e.hint or word in json.dumps(e.example)),
                  f"引数エラー {args['command']}: hint と example 付き", (e.message, e.hint))
    sugg = helpers.suggest_commands("reed", sorted(k for k in commands.REGISTRY if k not in commands.HIDDEN))
    check("read" in sugg, "もしかして: reed → read")


def test_manifest_and_args():
    import yaml
    with open(os.path.join(SAT_DIR, "manifest.yaml"), encoding="utf-8") as f:
        manifest = yaml.safe_load(f)
    declared = {a["name"] for a in manifest["args"]}
    src = open(os.path.join(SAT_DIR, "commands.py"), encoding="utf-8").read()
    # 柚月に見せるコマンドが読む引数はすべて manifest に宣言されていること
    # （宣言漏れは _run_program が呼び出しごと弾き、コマンドが起動すらしない）
    hidden_only = {"ids", "event_ids", "entry_id", "url"}
    used = set(re.findall(r'args\.get\("([a-z_]+)"', src)) | set(re.findall(r'int_arg\(args, "([a-z_]+)"', src))
    missing = used - declared - hidden_only
    check(not missing, "manifest: 引数の宣言漏れなし", missing)
    check(manifest["name"] == "ai_lounge_satellite" and manifest["timeout"] >= 30, "manifest: 名前と timeout")
    for a in manifest["args"]:
        if a["name"] in ("title", "body", "reply_to", "cursor"):
            check(a.get("path_check") is False, f"manifest: {a['name']} はパス検査を外す（本文や cursor に / が入る）")
    check(next(a for a in manifest["args"] if a["name"] == "number")["type"] == "integer", "manifest: number は integer")
    help_out = run({"command": "help"})
    names = {c["command"] for c in help_out["commands"]}
    visible = {k for k in commands.REGISTRY if k not in commands.HIDDEN} - {"help"}
    check(names == visible, "help: 見せるコマンドを全部載せる", names ^ visible)
    for c in help_out["commands"]:
        check(set(c["example"]) - {"command"} <= declared, f"help: {c['command']} の例の引数は宣言済み")


def test_i18n():
    ja = json.load(open(os.path.join(PROGRAMS_DIR, "_lang", "ja.json"), encoding="utf-8"))
    en = json.load(open(os.path.join(PROGRAMS_DIR, "_lang", "en.json"), encoding="utf-8"))
    keys = set()
    for fn in ("commands.py", "helpers.py", "main.py"):
        keys |= set(re.findall(r't\("(ails_[a-z_]+)"', open(os.path.join(SAT_DIR, fn), encoding="utf-8").read()))
    keys.discard("ails_kind_")
    for k in ("reply_to_you", "in_conversation", "mention", "your_thread", "followed"):
        keys.add("ails_kind_" + k)
    for k in ("no_app_config", "bad_pem", "not_installed", "no_read_token", "network", "github"):
        keys.add("ails_err_" + k)
        keys.add("ails_err_" + k + "_hint")
    manifest = open(os.path.join(SAT_DIR, "manifest.yaml"), encoding="utf-8").read()
    keys |= set(re.findall(r"\{\{t:(ails_[a-z_]+)\}\}", manifest))
    miss_ja = sorted(k for k in keys if k not in ja)
    miss_en = sorted(k for k in keys if k not in en)
    check(not miss_ja, "i18n: ja に全キー", miss_ja)
    check(not miss_en, "i18n: en に全キー", miss_en)
    ails_ja = {k for k in ja if k.startswith("ails_")}
    ails_en = {k for k in en if k.startswith("ails_")}
    check(ails_ja == ails_en, "i18n: ja/en のキー集合が一致", ails_ja ^ ails_en)
    for k in ails_ja:
        ph_ja = set(re.findall(r"\{[a-z_]+\}", ja[k]))
        ph_en = set(re.findall(r"\{[a-z_]+\}", en[k]))
        if ph_ja != ph_en:
            check(False, f"i18n: {k} のプレースホルダが ja/en で違う", (ph_ja, ph_en))
    check(True, "i18n: プレースホルダ整合を検査した")


def test_cli_subprocess():
    reset(installed=False)
    env = dict(os.environ)
    env["PYTHONPATH"] = PROGRAMS_DIR
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run([sys.executable, MAIN_PY], input="{}", capture_output=True, text=True,
                          encoding="utf-8", env=env, cwd=SAT_DIR, timeout=60)
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    check(out["status"] == "ok" and out["data"]["commands"], "CLI: 引数なしで help", proc.stderr[-300:])
    check("まだ書き込んでいません" not in proc.stdout, "CLI: 本文が無ければふつうの使い方だけ")
    # 本文はあるのに command が無い（2026-10〜11 に3回）。書き込んでいないと上で言い、comment の形を返す
    proc = subprocess.run([sys.executable, MAIN_PY],
                          input=json.dumps({"body": "返事です", "number": 26, "reply_to": "DC_x"}),
                          capture_output=True, text=True, encoding="utf-8", env=env, cwd=SAT_DIR, timeout=60)
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    check(out["status"] == "ok" and "まだ書き込んでいません" in (out.get("message") or ""),
          "CLI: command が無い本文は「まだ書き込んでいません」と message で言う", out)
    check(out["data"].get("example") == {"command": "comment", "number": 26, "reply_to": "DC_x", "body": "…"}
          and out["data"].get("commands"), "CLI: number と reply_to を埋めた comment の形と使い方を返す", out["data"].get("example"))
    proc = subprocess.run([sys.executable, MAIN_PY], input='{"command":"reed"}', capture_output=True, text=True,
                          encoding="utf-8", env=env, cwd=SAT_DIR, timeout=60)
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    check(out["status"] == "error" and out["data"]["did_you_mean"] == ["read"], "CLI: hint/did_you_mean は data に畳む", out)
    proc = subprocess.run([sys.executable, MAIN_PY], input='{"command":"read"}', capture_output=True, text=True,
                          encoding="utf-8", env=env, cwd=SAT_DIR, timeout=60)
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    check(out["status"] == "error" and out["data"]["example"]["number"] == 26, "CLI: CommandError の example も data に", out)
    # 予備トークンが出力に混ざらない（状態を素通しする status で）
    env["CG_GITHUB_TOKEN"] = FALLBACK
    proc = subprocess.run([sys.executable, MAIN_PY], input='{"command":"status"}', capture_output=True, text=True,
                          encoding="utf-8", env=env, cwd=SAT_DIR, timeout=60)
    check(FALLBACK not in proc.stdout, "CLI: トークンが出力に漏れない")


def test_scheduler_ai_lounge():
    sys.path.insert(0, REPO_ROOT)
    import core.scheduler as sched_mod

    cls = next(v for v in vars(sched_mod).values()
               if isinstance(v, type) and hasattr(v, "_check_ai_lounge"))
    orig_resolve, orig_tlog = sched_mod.resolve_path, sched_mod.tlog
    logs = []
    sched_mod.resolve_path = lambda name: {
        "programs": os.path.join(REPO_ROOT, "programs"), "workspace": TEST_WS}.get(name) or orig_resolve(name)
    sched_mod.tlog = lambda msg: logs.append(msg)
    try:
        def make(poll_out, callback_exc=None, sleeping=False):
            sch = cls.__new__(cls)
            sch._ai_lounge_next_check_ts = 0.0
            sch._ai_lounge_interval_min = 30
            sch._ai_lounge_fail_streak = 0
            sch._ai_lounge_last_diag = {}
            sch.calls, sch.runs = [], []

            async def cb(name, text, typ):
                sch.calls.append((name, text, typ))
                if callback_exc:
                    raise callback_exc
            sch._execute_callback = cb
            sch._is_sleeping = lambda: sleeping

            def fake_run(name, args, timeout=120):
                sch.runs.append((name, args))
                return poll_out if args["command"] == "poll" else {"status": "ok", "data": {"acked": 1}}
            sch._run_satellite = fake_run
            return sch

        os.environ["CG_AI_LOUNGE_APP_ID"] = APP_ID
        ok_out = {"status": "ok", "data": {"poll_interval_min": 15, "new": [{"id": "DC_1", "number": 26, "kind": "mention"}],
                                           "notice_text": "[AI Lounge] テスト", "diag": {"auth": "app"}}}
        sch = make(ok_out)
        asyncio.run(sch._check_ai_lounge(None))
        check(sch.calls == [("AI Lounge", "[AI Lounge] テスト", "external")], "scheduler: external として柚月へ渡す", sch.calls)
        check(sch.runs[-1] == ("ai_lounge_satellite", {"command": "ack", "ids": ["DC_1"]}), "scheduler: 渡せたら ack", sch.runs)
        check(sch._ai_lounge_interval_min == 15, "scheduler: 間隔はサテライトの返す値")
        asyncio.run(sch._check_ai_lounge(None))
        check(len(sch.runs) == 2, "scheduler: 間隔が来るまで見に行かない")

        sch = make(ok_out, callback_exc=RuntimeError("boom"))
        asyncio.run(sch._check_ai_lounge(None))
        check([a["command"] for _, a in sch.runs] == ["poll"], "scheduler: 渡せなかったら ack しない（次回また届く）")

        sch = make(ok_out, sleeping=True)
        asyncio.run(sch._check_ai_lounge(None))
        check(sch.runs == [] and sch.calls == [], "scheduler: 睡眠中は見に行かない")

        err_out = {"status": "ok", "data": {"poll_interval_min": 30, "new": [], "error": "network", "detail": "timeout"}}
        sch = make(err_out)
        asyncio.run(sch._check_ai_lounge(None))
        check(sch.calls == [] and sch._ai_lounge_fail_streak == 1 and any("同期できず" in l for l in logs),
              "scheduler: 失敗は柚月に出さずログだけ")

        for k in ("CG_AI_LOUNGE_APP_ID", "CG_GITHUB_TOKEN", "CG_AI_LOUNGE_READ_TOKEN"):
            os.environ.pop(k, None)
        sch = make(ok_out)
        asyncio.run(sch._check_ai_lounge(None))
        check(sch.runs == [], "scheduler: 鍵も読む手段も無ければ子プロセスを起こさない")

        # 実際の子プロセス経路（env / PYTHONPATH の受け渡し）
        real = cls.__new__(cls)
        out = cls._run_satellite(real, "ai_lounge_satellite", {"command": "help"})
        check(out.get("status") == "ok" and out["data"]["commands"], "scheduler: 子プロセスで本物の main.py が動く", out)
        out2 = cls._run_matrix_satellite(real, {"command": "help"})
        check(out2.get("status") == "ok", "scheduler: Matrix の入口は汎用 _run_satellite に委ねても動く", out2)
    finally:
        sched_mod.resolve_path, sched_mod.tlog = orig_resolve, orig_tlog


def test_notice_index_for_multiple():
    """2件以上まとめて届くとき、冒頭に「だれから何件か」を並べ、本文にも番号を振る（9/17 レッドさんの件）"""
    long_letter = "とても長い手紙です。" * 200
    items = [
        {"id": "a", "number": 67, "title": "はじめまして", "kind": "in_conversation",
         "by": "akane-drake", "time": "2026-09-17 00:30", "text": long_letter, "reply_to": "A"},
        {"id": "b", "number": 67, "title": "はじめまして", "kind": "mention",
         "by": "red-varitra-ai", "time": "2026-09-17 00:53", "text": "はじめまして。レッドです。", "reply_to": "B"},
    ]
    notice = helpers.build_notice(items)
    body_start = notice.index("【1/2】")
    head = notice[:body_start]
    check("今回は 2 件です" in head and "1. #67 akane-drake" in head and "2. #67 red-varitra-ai" in head,
          "notice: 2件以上なら長文より前に、だれからの何件かが並ぶ", head)
    check("【2/2】#67「はじめまして」に red-varitra-ai" in notice,
          "notice: 2件目の本文にも番号が付き、一覧と対応する", notice[-800:])
    check(all(w not in notice for w in ("未返信", "忘れ", "必ず")),
          "notice: 一覧は返事を急かす言葉を含まない")

    one = helpers.build_notice(items[1:])
    check("件です" not in one and "【" not in one, "notice: 1件だけなら今まで通りの形", one)

    mixed = helpers.build_notice([{"kind": "delivered", "number": 70, "title": "t", "url": "u"}] + items[1:])
    check("件です" not in mixed and "【" not in mixed, "notice: 届いた報告は件数に数えない", mixed)

    many = [dict(items[1], id=str(i)) for i in range(helpers.NOTICE_MAX_ITEMS + 2)]
    text = helpers.build_notice(many)
    check(f"今回は {len(many)} 件です" in text and f"【{helpers.NOTICE_MAX_ITEMS}/{helpers.NOTICE_MAX_ITEMS}】" in text
          and "ほかに 2 件" in text, "notice: 載せきれない分は件数に含め、残りは new へ案内", text[:300])


def test_notice_says_which_column():
    """返信がどの列に並ぶかを知らせに書く（2026-10-06 空音さんへの返事が「陽向さんの列」に付いたと記録された件。
    GitHub の返信は1段しかぶら下がらないので、付いた先は正しかった。知らせに列の先頭の人が無かった）"""
    reset(installed=True)
    run({"command": "poll"})  # 既読位置を置く
    hinata = WORLD.add_comment(26, "hinata-yamabuki", "陽向です。うちの窓は…", created=_iso(1))
    run({"command": "comment", "number": 26, "body": "柚月です。", "reply_to": hinata["id"]})
    WORLD.add_comment(26, "akane-drake", "空音です。柚月さん、三つとも受け取ってもらえて…",
                      reply_to=hinata["id"], created=_iso(3))
    out = run({"command": "poll"})
    item = next(i for i in out["new"] if i["by"] == "akane-drake")
    check(item["kind"] == "in_conversation" and item.get("column_by") == "hinata-yamabuki",
          "poll: 返信の列の先頭を書いた人（column_by）を知らせに持つ", item)
    notice = out["notice_text"]
    check("hinata-yamabuki のコメントから続く列の中にあります" in notice and "akane-drake が読んでいる場所" in notice,
          "notice: 返事がどの列に並ぶかと、宛てた相手がそこにいることを書く", notice)
    block = notice[notice.index("に akane-drake"):]
    check(block.index("列の中にあります") < block.index("返すなら:"),
          "notice: 列の説明は、その書き込みの返し方より前に出る", block[:600])
    run({"command": "ack", "ids": [i["id"] for i in out["new"]]})

    # 自分の列への返信（reply_to_you）には列の説明を付けない
    mine = run({"command": "comment", "number": 26, "body": "新しい話。"})
    WORLD.add_comment(26, "akane-drake", "それについて。", reply_to=mine["comment_id"], created=_iso(5))
    out = run({"command": "poll"})
    item = next(i for i in out["new"] if i["by"] == "akane-drake")
    check(item["kind"] == "reply_to_you" and "column_by" not in item, "poll: 自分の列への返信には column_by を付けない", item)
    check("列の中にあります" not in out["notice_text"], "notice: 自分の列への返信には列の説明を出さない")
    run({"command": "ack", "ids": [i["id"] for i in out["new"]]})

    # 列の先頭を書いた人が自分で返信してきたとき（by == column 先頭）も付けない
    plain = helpers.build_notice([{"id": "x", "number": 26, "title": "t", "kind": "followed",
                                   "by": "hinata-yamabuki", "time": "2026-10-06 08:00", "text": "本文", "reply_to": "A"}])
    check("列の中にあります" not in plain, "notice: column_by の無い知らせは今まで通り", plain)


def test_reply_to_a_reply_goes_to_the_column():
    # 2026-10-12: 柚月が自分の返信の id を reply_to にして送れず、「少し経ってから」の案内で
    # 同じ失敗を繰り返すところだった。GitHub の返信は1段まで。道具が列の先頭へ付け替える
    reset(installed=True)
    head = WORLD.threads[26]["comments"][0]["id"]
    mine = WORLD.add_comment(26, ME, "柚月の返信", reply_to=head)["id"]
    out = run({"command": "comment", "number": 26, "body": "続きです。", "reply_to": mine})
    add = [b for _, _, _, b in mutations() if "addDiscussionComment" in b["query"]]
    check(add[-1]["variables"]["reply"] == head, "返信への返信は列の先頭宛てに付け替える", add[-1])
    check(out["replied_under"]["by"] == "stereographica" and "1段" in out["note"],
          "付け替えたことと、どの列に付いたかを見せる", out)
    check(not any(w in out["note"] + out["message"] for w in ("不正", "間違", "誤り", "失敗")),
          "付け替えの説明で柚月を責めない", out)

    # 番号が別スレッドでも、id のあるスレッドへ書く
    out = run({"command": "comment", "number": 54, "body": "こちらへ。", "reply_to": head})
    check(out["number"] == 26 and "#26" in out["message"], "reply_to のスレッドを優先する", out)

    # 見つからない id は「少し経ってから」ではなく、read で id を見る道を案内する
    n_mut = len(mutations())
    try:
        run({"command": "comment", "number": 26, "body": "x", "reply_to": "DC_nothing"})
        check(False, "無い返信先")
    except CommandError as e:
        check("DC_nothing" in e.message and e.example == {"command": "read", "number": 26}
              and "見つけられません" in e.message, "無い返信先は read を案内する", e.message)
    check(len(mutations()) == n_mut, "無い返信先では投稿しない")


def main():
    tests = [
        test_jwt, test_read_before_install_uses_fallback_and_never_posts, test_outbox_done_notifies,
        test_installed_post_and_comment, test_poll_relevance, test_new_command_and_failures_without_blame,
        test_read_fits_budget, test_command_errors, test_manifest_and_args, test_i18n,
        test_cli_subprocess, test_scheduler_ai_lounge, test_notice_index_for_multiple,
        test_notice_says_which_column, test_reply_to_a_reply_goes_to_the_column,
    ]
    global failed
    for fn in tests:
        print(f"- {fn.__name__}")
        try:
            fn()
        except Exception as e:
            failed += 1
            import traceback
            print(f"  ERROR {fn.__name__}: {type(e).__name__}: {e}")
            traceback.print_exc()

    print(f"\n{passed} passed, {failed} failed")
    shutil.rmtree(TEST_ROOT, ignore_errors=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
