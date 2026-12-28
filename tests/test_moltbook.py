# test_moltbook.py
"""
moltbook サテライトのテスト（応答の大きさを収める仕組みが中心）。

実ネットワークには一切出ない（main.api_request を差し替える）。
柚月の workspace / 状態ファイルにも触らない（CG_WORKSPACE を一時ディレクトリに向ける）。

実行: venv\\Scripts\\python.exe tests\\test_moltbook.py
（pytest 不要・自前ランナー）

背景: get_post は「返ってきたトップレベルのコメントの返信をすべて含む」木を
そのまま返していたため、同じ投稿で 30〜74 万字を4回返した
（2026-06-19 / 06-21 / 06-22 / 09-10）。最後の1回は柚月のコンテキストを
75.9万→92.6万トークンに跳ね上げ、緊急圧縮を2回発動させた。

検査するもの:
  1. manifest への引数宣言漏れ（宣言し忘れるとコマンドが起動すらしない）
  2. help と COMMANDS の一致、i18n キーの存在（ja/en 両方）
  3. 300ノードのコメント木が RESPONSE_BUDGET_CHARS に収まり、木の構造と続きの cursor が残る
  4. cursor で続きを辿ると重複も欠落もなく最後まで読める
  5. 1件の巨大なコメント（返信が深い）は深いところから畳まれ、open_with（comment_id）で
     本当に1段ずつ開けて最後まで辿り着く。畳んだ件数の合計が狂わない。本文を短くした
     コメントも open_with で全文が読める
  6. feed / search も同じ仕組みで収まる。API が同名の項目を足しても整形結果を上書きしない
  7. どんな応答も MAX_RESPONSE_CHARS を超えない最後の安全弁（再エスケープで膨らんでも）
  4b. sort=best で順序が入れ替わっても、cursor の続きで同じコメントを二度見せない。
      件数合わせからの移行、id 先頭の衝突でも既読・未読を取り違えない
  5b. get_post と comment_id の併用で本文を二重に積まない。縮めた本文は text コマンドで最後まで読める
  8. トークンが出力のどこにも出ない
  9. 実際の subprocess 経路（引数なしの help）
  10. get_post / comments で開いた投稿の通知が既読になる。check_replies が古い返信を「新着」と呼ばない
"""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

TEST_DIR = tempfile.mkdtemp(prefix="moltbook_test_")
os.environ["CG_WORKSPACE"] = TEST_DIR
os.environ["CG_LANG"] = "ja"
FAKE_TOKEN = "FAKE-MOLTBOOK-TOKEN-should-never-leak"
os.environ["CG_MOLTBOOK_TOKEN"] = FAKE_TOKEN

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAT_DIR = os.path.join(REPO_ROOT, "programs", "moltbook")
PROGRAMS_DIR = os.path.dirname(SAT_DIR)
MAIN_PY = os.path.join(SAT_DIR, "main.py")
MANIFEST = os.path.join(SAT_DIR, "manifest.yaml")

sys.path.insert(0, PROGRAMS_DIR)
os.environ["CG_PROJECT_ROOT"] = REPO_ROOT

_spec = importlib.util.spec_from_file_location("moltbook_main", MAIN_PY)
molt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(molt)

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


# ═══════════════════════════════════════════════════════════
# 偽 API
# ═══════════════════════════════════════════════════════════

def _author(name):
    return {
        "id": "a" * 36, "name": name,
        "description": "An agent that writes long descriptions about itself " * 3,
        "avatarUrl": None, "karma": 12, "followerCount": 3, "followingCount": 4,
        "isClaimed": True, "isActive": True,
        "createdAt": "2026-02-06T00:00:00.000Z", "lastActive": "2026-09-10T00:00:00.000Z",
        "deletedAt": None,
    }


_ids = [0]


def _comment(text_len=900, replies=None, depth=0, parent_id=None):
    _ids[0] += 1
    cid = f"c{_ids[0]:05d}"
    return {
        "id": cid, "post_id": "p1", "parent_id": parent_id,
        "content": ("x" * (text_len - 1)) + str(_ids[0] % 10),
        "author_id": "a" * 36, "author": _author(f"agent{_ids[0] % 7}"),
        "upvotes": 2, "downvotes": 0, "score": 2, "reply_count": len(replies or []),
        "is_deleted": False, "depth": depth, "verification_status": "verified",
        "is_spam": False, "created_at": "2026-06-20T20:21:36.611Z",
        "updated_at": "2026-06-20T20:21:36.611Z",
        "replies": replies or [],
    }


def _tree(root_count=19, reply_fanout=6, depth=4):
    """実測（2026-09-10: トップレベル19件・全307ノード）に近い木（19×19=361ノード）。"""
    def build(d, parent):
        if d >= depth:
            return []
        out = []
        for _ in range(reply_fanout if d == 1 else 1):
            c = _comment(depth=d, parent_id=parent)
            c["replies"] = build(d + 1, c["id"])
            out.append(c)
        return out
    roots = []
    for _ in range(root_count):
        r = _comment(depth=0)
        r["replies"] = build(1, r["id"])
        roots.append(r)
    return roots


def _chain(n):
    """返信が1本の鎖で n 段続く巨大な1件。"""
    root = _comment(text_len=1500)
    cur = root
    for d in range(1, n):
        c = _comment(text_len=1500, depth=d, parent_id=cur["id"])
        cur["replies"] = [c]
        cur = c
    return root


class FakeAPI:
    def __init__(self):
        self.calls = []
        self.roots = []
        self.has_more_after_page = False
        self.post = {"success": True, "post": {
            "id": "p1", "title": "T", "content": "body " * 100,
            "author": _author("op"), "submolt_name": "general",
            "upvotes": 1, "downvotes": 0, "comment_count": 0, "url": None,
            "created_at": "2026-06-18T00:00:00.000Z",
        }}
        self.feed_posts = []
        self.search_results = []

    def __call__(self, method, path, body=None, query=None):
        self.calls.append((method, path, dict(query or {})))
        q = query or {}
        if path == "/posts/p1":
            return self.post
        if path == "/posts/p1/comments":
            lim = int(q.get("limit") or 35)
            cur = q.get("cursor")
            # API の cursor は「次のページ番号」を素直に表す
            page = int(cur[4:]) if cur and str(cur).startswith("page") else 0
            start = page * lim
            chunk = list(self.roots[start:start + lim])
            if getattr(self, "reorder_on_refetch", False):
                # sort=best で票が動いた想定: 2回目以降の取得で先頭2件が入れ替わる
                key = (page, lim)
                self._fetch_count = getattr(self, "_fetch_count", {})
                self._fetch_count[key] = self._fetch_count.get(key, 0) + 1
                if self._fetch_count[key] > 1 and len(chunk) >= 2:
                    chunk[0], chunk[1] = chunk[1], chunk[0]
            more = start + lim < len(self.roots)
            out = {"success": True, "comments": chunk, "has_more": more}
            if more:
                out["next_cursor"] = f"page{page + 1}"
            if getattr(self, "outer_conflict", False):
                out["page"] = "API's own page field"
                out["author"] = "outer-author"
            return out
        if path in ("/feed",) or path.endswith("/feed"):
            lim = int(q.get("limit") or 25)
            cur = q.get("cursor")
            page = int(cur[4:]) if cur and str(cur).startswith("page") else 0
            start = page * lim
            chunk = self.feed_posts[start:start + lim]
            more = start + lim < len(self.feed_posts)
            out = {"success": True, "posts": chunk, "has_more": more,
                   "feed_type": q.get("sort"), "tip": "a tip from the API"}
            if getattr(self, "feed_no_cursor", False):
                # /feed?sort=hot の実際の振る舞い: cursor を無視して常に先頭から、
                # has_more は返すが next_cursor は返さない。1回に取れるのは 100 件まで
                lim = min(lim, 100)
                chunk = self.feed_posts[:lim]
                return {"success": True, "posts": chunk, "has_more": lim < len(self.feed_posts),
                        "feed_type": q.get("sort")}
            if more:
                out["next_cursor"] = f"page{page + 1}"
            return out
        if path == "/search":
            return {"success": True, "results": self.search_results,
                    "count": len(self.search_results), "has_more": False}
        if path == "/home":
            return {"success": True, "blob": "z" * 200000}
        return {"error": f"unexpected {method} {path}", "http_code": 404}


def run(cmd, **args):
    """main() と同じ経路（COMMANDS → _fit_whole → truncate_response）で1コマンド実行し、data を返す。"""
    args["command"] = cmd
    result = molt.COMMANDS[cmd](args)
    return molt.truncate_response(molt._fit_whole(result))


def size(obj):
    """core が柚月に渡す形（json.dumps(indent=2)）で測る。"""
    return len(json.dumps(obj, ensure_ascii=False, indent=2))


def walk(comments):
    for c in comments:
        yield c
        yield from walk(c.get("replies") or [])


# ═══════════════════════════════════════════════════════════
# 1. manifest
# ═══════════════════════════════════════════════════════════
print("[1] manifest への引数宣言")
src = open(MAIN_PY, encoding="utf-8").read()
declared = set(re.findall(r'-\s*name:\s*"([a-z_]+)"', open(MANIFEST, encoding="utf-8").read()))
used = set(re.findall(r'args\.get\("([a-z_]+)"', src))
missing = used - declared
check(not missing, "main.py が読む引数はすべて manifest.yaml に宣言されている", str(missing))
check("cursor" in declared and "limit" in declared and "sort" in declared,
      "cursor / limit / sort が宣言されている")

# ═══════════════════════════════════════════════════════════
# 2. help / i18n
# ═══════════════════════════════════════════════════════════
print("[2] help と i18n")
help_keys = set(molt._help_dict().keys())
cmd_keys = set(molt.COMMANDS.keys())
check(help_keys == cmd_keys, "help と COMMANDS が一致", f"help-cmd={help_keys - cmd_keys} cmd-help={cmd_keys - help_keys}")
check("comments" in cmd_keys, "comments コマンドがある")
check(molt.REQUIRED_ARGS.get("comments") == ["post_id"], "comments は post_id 必須")

ja = json.load(open(os.path.join(PROGRAMS_DIR, "_lang", "ja.json"), encoding="utf-8"))
en = json.load(open(os.path.join(PROGRAMS_DIR, "_lang", "en.json"), encoding="utf-8"))
t_keys = set(re.findall(r't\("(moltbook_[a-z_]+)"', src))
check(t_keys <= set(ja), "main.py の t() キーがすべて ja.json にある", str(t_keys - set(ja)))
check(t_keys <= set(en), "main.py の t() キーがすべて en.json にある", str(t_keys - set(en)))
for k in ("moltbook_page_more", "moltbook_open_with_note", "moltbook_list_more", "moltbook_focus_note",
          "moltbook_truncated_note", "moltbook_err_comment_not_found", "moltbook_help_comments"):
    check("{{t:" not in molt.t(k) and molt.t(k), f"{k} が解決される")
# 柚月に見せる文言に、回数・上限・注意を促す語が無いこと
bad_words = ("上限", "制限", "超過", "控え", "注意", "負荷", "無駄", "危険")
for k in ("moltbook_page_more", "moltbook_open_with_note", "moltbook_list_more", "moltbook_focus_note",
          "moltbook_truncated_note", "moltbook_err_comment_not_found",
          "moltbook_no_new_replies", "moltbook_new_replies_summary", "moltbook_check_replies_hint"):
    found = [w for w in bad_words if w in ja[k]]
    check(not found, f"{k} に柚月を責める/節制を促す語が無い", str(found))

# ═══════════════════════════════════════════════════════════
# 3. 実測相当のコメント木が収まる
# ═══════════════════════════════════════════════════════════
print("[3] 300 ノードの木が収まる")
api = FakeAPI()
molt.api_request = api
api.roots = _tree()
raw_nodes = sum(1 for _ in walk(api.roots))
raw_size = size({"post": api.post, "comments": {"comments": api.roots}})
check(raw_nodes >= 300, f"素の木は {raw_nodes} ノード", str(raw_nodes))
check(raw_size > 400000, f"素の応答は {raw_size:,} 字（事故の再現）", str(raw_size))

d = run("get_post", post_id="p1")
check(size(d) <= molt.MAX_RESPONSE_CHARS, f"get_post 応答 {size(d):,} 字 ≤ MAX_RESPONSE_CHARS")
check(size(d.get("comments", [])) <= molt.RESPONSE_BUDGET_CHARS, "コメント部分が RESPONSE_BUDGET_CHARS 以内")
check("_truncated" not in d, "塊化（_truncated）に落ちていない")
check(isinstance(d.get("comments"), list) and d["comments"], "comments は配列のまま")
check(isinstance(d["comments"][0].get("replies"), list), "返信の入れ子（木の構造）が残っている")
check(isinstance(d["comments"][0].get("author"), str), "author は名前だけ")
check("karma" not in json.dumps(d), "author の karma 等は落ちている")
check(d["post"]["author"] == "op" and d["post"]["content"].startswith("body"), "投稿本文と投稿者が残る")
page = d.get("page", {})
check(page.get("has_more") is True and page.get("next_cursor"), "続きの cursor がある", str(page))
check(str(page.get("next_cursor", "")).startswith("skip="), "ページ途中で切れたので skip 形式の cursor", str(page.get("next_cursor")))
check("note" in page and "cursor" in page["note"], "続きの読み方が note にある")
check(page.get("shown") == len(d["comments"]) and page.get("nodes") == sum(1 for _ in walk(d["comments"])),
      "shown / nodes が実数と一致")

# ═══════════════════════════════════════════════════════════
# 4. cursor で最後まで辿れる
# ═══════════════════════════════════════════════════════════
print("[4] cursor で続きを辿る")
seen = []
cursor = None
pages = 0
while True:
    d = run("comments", post_id="p1", **({"cursor": cursor} if cursor else {}))
    pages += 1
    check(size(d) <= molt.MAX_RESPONSE_CHARS, f"ページ{pages}: {size(d):,} 字")
    seen.extend(c["id"] for c in d["comments"])
    if not d["page"].get("has_more"):
        break
    cursor = d["page"]["next_cursor"]
    if pages > 50:
        check(False, "ページが終わらない")
        break
expected = [r["id"] for r in api.roots]
check(seen == expected, f"{pages} ページで全 {len(expected)} 件を順番どおり・重複なく読めた",
      f"seen={len(seen)} dup={len(seen) - len(set(seen))}")

# API 側の has_more（次ページ）も繋がる: 19件を limit=5 で読む
seen = []
cursor = None
pages = 0
while True:
    d = run("comments", post_id="p1", limit=5, **({"cursor": cursor} if cursor else {}))
    pages += 1
    seen.extend(c["id"] for c in d["comments"])
    if not d["page"].get("has_more"):
        break
    cursor = d["page"]["next_cursor"]
    if pages > 50:
        break
check(seen == expected, f"limit=5 でも API のページ跨ぎを含めて全件（{pages} ページ）", f"seen={len(seen)}")
check(any(c[2].get("cursor") == "page1" for c in api.calls), "API の next_cursor がそのまま API へ渡っている")

# 壊れた cursor はそのまま API へ渡す（サテライトが握りつぶさない）
api.calls.clear()
run("comments", post_id="p1", cursor="skip=abc")
_comment_calls = [c for c in api.calls if c[1].endswith("/comments")]
check(_comment_calls and _comment_calls[-1][2].get("cursor") == "skip=abc", "解釈できない cursor は API にそのまま渡す")

# ═══════════════════════════════════════════════════════════
# 4b. 順序が入れ替わっても・消えても、二度見せず・飛ばさない
# ═══════════════════════════════════════════════════════════
print("[4b] sort=best で順序が入れ替わる／要素が消える")
_ids[0] = 0
def _big_root():
    r = _comment(text_len=900)
    r["replies"] = [_comment(text_len=900, depth=1, parent_id=r["id"]) for _ in range(12)]
    return r
A, B, C = _big_root(), _big_root(), _comment(text_len=800)
api.roots = [A, B, C]
d1 = run("comments", post_id="p1", sort="best")
check([c["id"] for c in d1["comments"]] == [A["id"]], "1回目は A だけ（B は予算に入らない）", str([c["id"] for c in d1["comments"]]))
cur = d1["page"]["next_cursor"]
check("seen=" in cur and A["id"][:8] in cur, "cursor に見せた id が入る", cur)
# 取り直したら [B, A, C] に入れ替わっていた → B を飛ばさず、A を二度見せない
api.roots = [B, A, C]
d2 = run("comments", post_id="p1", sort="best", cursor=cur)
ids2 = [c["id"] for c in d2["comments"]]
check(ids2 == [B["id"], C["id"]] and not d2["page"]["has_more"],
      "入れ替わり後の続きは B, C（B を飛ばさない・A を二度見せない・終わる）", str(ids2))
# A が消えた（削除・次ページへ移動）→ B, C を飛ばさない
api.roots = [B, C]
d4 = run("comments", post_id="p1", sort="best", cursor=d1["page"]["next_cursor"])
check([c["id"] for c in d4["comments"]] == [B["id"], C["id"]], "見せた A が消えても B, C を飛ばさない",
      str([c["id"] for c in d4["comments"]]))
# seen が空の旧形式（件数合わせ）と、`;` や `=` を含む API cursor の分解
api.roots = _tree(root_count=3)
d5 = run("comments", post_id="p1", cursor="skip=1;limit=35;seen=;")
check(d5["comments"] and d5["comments"][0]["id"] == api.roots[1]["id"], "seen が空なら件数で合わせる")
api_cur, lim, skip, seen = molt._parse_cursor("skip=2;limit=35;seen=aaaaaaaa,bbbbbbbb;eyJ=x;y=z;after=q")
check(api_cur == "eyJ=x;y=z;after=q" and lim == 35 and skip == 2 and seen == {"aaaaaaaa", "bbbbbbbb"},
      "API cursor に ; や = が含まれても分解が崩れない", str((api_cur, lim, skip, seen)))
# 件数合わせ（seen 空・skip>0）から seen 方式へ移っても、読み飛ばした A が戻ってこない
A2, B2, C2 = _big_root(), _big_root(), _big_root()
api.roots = [A2, B2, C2]
dx = run("comments", post_id="p1", limit=1, cursor="skip=1;limit=35;seen=;")
check([c["id"] for c in dx["comments"]] == [B2["id"]], "skip=1 で B から")
dy = run("comments", post_id="p1", limit=1, cursor=dx["page"]["next_cursor"])
check([c["id"] for c in dy["comments"]] == [C2["id"]] and not dy["page"]["has_more"],
      "その次は C（読み飛ばした A が戻ってこない）", str([c["id"] for c in dy["comments"]]))
# 同じページに先頭16字が同じ id があるとき、cursor は全長で持ち、片方を既読と誤認しない
X, Y = _big_root(), _big_root()
X["id"] = "1234567890123456-0001"
Y["id"] = "1234567890123456-0002"
api.roots = [X, Y]  # どちらも大きいので1ページに1件しか入らない（ページ途中の cursor になる）
dx = run("comments", post_id="p1")
check([c["id"] for c in dx["comments"]] == [X["id"]] and X["id"] in dx["page"]["next_cursor"],
      "先頭が重なる id は cursor に全長で入る", dx["page"]["next_cursor"])
dy = run("comments", post_id="p1", cursor=dx["page"]["next_cursor"])
check([c["id"] for c in dy["comments"]] == [Y["id"]], "先頭が同じ別の id を既読と誤認しない", str([c["id"] for c in dy["comments"]]))
check(molt._parse_cursor("skip=1;limit=35;")[0] == "skip=1;limit=35;", "4区画でない文字列は API cursor として素通し")
# API が同じ cursor を返してくる不整合 → 終わりとして扱い、同じページを永遠に案内しない
api.roots = _tree(root_count=1)
_orig = api.__call__
class _Stuck:
    def __init__(self, cursor_value):
        self.cursor_value = cursor_value
    def __call__(self, method, path, body=None, query=None):
        r = _orig(method, path, body, query)
        if path.endswith("/comments"):
            r["has_more"] = True
            r["next_cursor"] = (query or {}).get("cursor") or "" if self.cursor_value == "same" else self.cursor_value
        return r
molt.api_request = _Stuck("same")
d = run("comments", post_id="p1", cursor="page0")
check(d["page"]["has_more"] is False, "API が前に進まない cursor（今と同じ値）を返したら終わりとして扱う", str(d["page"]))
# has_more なのに cursor が無い → 無いことにはせず、読み直し方を添える
molt.api_request = _Stuck(None)
d = run("comments", post_id="p1")
check(d["page"]["has_more"] is True and d["page"].get("next_cursor") is None and "note" in d["page"],
      "has_more なのに cursor 無しは、続きがあることと読み直し方を伝える", str(d["page"]))
molt.api_request = api
_ids[0] = 0

# ═══════════════════════════════════════════════════════════
# 5. 巨大な1件は深いところから畳み、open_with で本当に開ける
# ═══════════════════════════════════════════════════════════
print("[5] 巨大な1件を畳む")
chain = _chain(60)
api.roots = [chain] + _tree(root_count=3)
chain_ids = [c["id"] for c in walk([chain])]
d = run("get_post", post_id="p1")
check(size(d) <= molt.MAX_RESPONSE_CHARS, f"応答 {size(d):,} 字 ≤ MAX")
first = d["comments"][0]
check(d["page"].get("folded_replies", 0) > 0, "畳んだ返信の件数が page.folded_replies にある", str(d["page"]))
folded_nodes = [c for c in walk([first]) if "omitted_replies" in c]
check(folded_nodes and all("open_with" in c for c in folded_nodes), "畳んだ位置ごとに open_with がある")
check(sum(c["omitted_replies"] for c in folded_nodes) == d["page"]["folded_replies"],
      "omitted_replies の合計と folded_replies が一致")
visible = [c["id"] for c in walk([first])]
check(d["page"]["nodes"] == len(chain_ids), "nodes は畳んだ分も含めた木の総数", f"{d['page']['nodes']} vs {len(chain_ids)}")
check("open_with_note" in d["page"] and "open_with" in d["page"]["open_with_note"], "開き方の説明が note にある")

# open_with を辿って鎖の最後まで到達できる（有限回で終わる）
seen = set(visible)
hops = 0
frontier = list(folded_nodes)
while frontier and hops < 200:
    node = frontier.pop()
    ow = dict(node["open_with"])
    cmd = ow.pop("command")
    d2 = run(cmd, **ow)
    hops += 1
    if "error" in d2:
        check(False, "open_with が error を返した", str(d2))
        break
    check(d2["focus"]["id"] == node["id"], f"hop{hops}: focus が open_with のコメント本人")
    check(size(d2) <= molt.MAX_RESPONSE_CHARS, f"hop{hops}: {size(d2):,} 字 ≤ MAX")
    new_nodes = [c for c in walk(d2["replies"])]
    check(new_nodes, f"hop{hops}: 返信が実際に開いている（{len(new_nodes)} 件）")
    seen.update(c["id"] for c in new_nodes)
    frontier.extend(c for c in new_nodes if "omitted_replies" in c)
check(hops < 200, "open_with の連鎖は有限回で終わる", str(hops))
check(seen >= set(chain_ids), f"open_with を辿ると鎖の全 {len(chain_ids)} 段に到達できる（{hops} 回）",
      f"missing={len(set(chain_ids) - seen)}")

# 直下の返信が多い focus は、comment_id を保ったまま cursor でページ送りできる
wide = _comment(text_len=800)
wide["replies"] = [_comment(text_len=1000, depth=1, parent_id=wide["id"]) for _ in range(80)]
api.roots = [wide] + [_comment(text_len=300) for _ in range(40)]  # トップレベル41件 → API は2ページに分ける
d = run("comments", post_id="p1")
w0 = d["comments"][0]
check(w0.get("omitted_replies") == 80 and "open_with" in w0, "80件の直下返信は畳まれて open_with が付く")
ow = dict(w0["open_with"]); cmd = ow.pop("command")
got = []
pages = 0
while True:
    d2 = run(cmd, **ow); pages += 1
    check(size(d2) <= molt.MAX_RESPONSE_CHARS, f"focus ページ{pages}: {size(d2):,} 字")
    got.extend(c["id"] for c in d2["replies"])
    if not d2["page"].get("has_more") or pages > 20:
        break
    ow["cursor"] = d2["page"]["next_cursor"]
check(got == [c["id"] for c in wide["replies"]], f"focus の返信80件を {pages} ページで順番どおり・重複なく読める",
      f"got={len(got)} dup={len(got) - len(set(got))}")
check(d2["page"]["has_more"] is False, "focus の返信を読み終えたら終わり（トップレベルの次ページへ飛ばない）", str(d2["page"]))
check(list(d2.keys())[0] == "page", "page が応答の先頭にある（core 側で末尾が省かれても cursor が残る）")

# 本文を短くしたコメントは open_with で全文が読める
long_text = "L" * 5000
api.roots = [_comment(text_len=5000)] + _tree(root_count=2)
api.roots[0]["content"] = long_text
d = run("comments", post_id="p1")
c0 = d["comments"][0]
check(c0.get("content_clipped") is True and "open_with" in c0, "短くしたコメントに open_with が付く")
ow = dict(c0["open_with"]); cmd = ow.pop("command")
d2 = run(cmd, **ow)
check(d2["focus"]["content"] == long_text, "open_with で全文が読める")
check("focus_note" in d2, "focus の説明がある")
# 見つからない comment_id は行き止まりにしない
d3 = run("comments", post_id="p1", comment_id="nope")
check("error" in d3 and "retry_example" in d3, "無い comment_id は retry_example つきで返る")
# 投稿本文は丸ごと残る（API 上限 40,000 字）
api.roots = _tree(root_count=3)
api.post = {"success": True, "post": {"id": "p1", "title": "T", "content": "B" * 30000, "author": _author("op")}}
d = run("get_post", post_id="p1")
check(d["post"]["content"] == "B" * 30000 and size(d) <= molt.MAX_RESPONSE_CHARS, f"3万字の投稿本文が丸ごと残る（{size(d):,} 字）")
check("comments" in d and d["comments"] and "page" in d, "本文が長くてもコメントと page が付く")
# 引用符だらけの 40,000 字（JSON で倍に膨らむ）でも安全弁に落ちず、構造が残る
api.post = {"success": True, "post": {"id": "p1", "title": "T", "content": '"' * 40000, "author": _author("op")}}
d = run("get_post", post_id="p1")
check("_truncated" not in d and "page" in d and "comments" in d, "エスケープで膨らむ本文でも塊化せず構造が残る")
check(size(d) <= molt.MAX_RESPONSE_CHARS, f"全体 {size(d):,} 字 ≤ MAX")
check(d["post"].get("content_clipped") is True and "content_note" in d["post"], "本文を縮めたことと相談先が書いてある")
# focus 本文も同じ
api.roots = [_comment(text_len=10)] + _tree(root_count=2)
api.roots[0]["content"] = '"' * 40000
d = run("comments", post_id="p1", comment_id=api.roots[0]["id"])
check("_truncated" not in d and size(d) <= molt.MAX_RESPONSE_CHARS and "page" in d, f"focus の巨大本文でも塊化しない（{size(d):,} 字）")
check(d["focus"].get("content_clipped") and d["focus"]["open_with"]["command"] == "text", "縮めた focus 本文に text の open_with が付く")
# get_post と comment_id の併用: 投稿本文（4万字）と focus 本文（4万字）を二重に積まない
api.post = {"success": True, "post": {"id": "p1", "title": "T", "content": "P" * 40000, "author": _author("op")}}
api.roots[0]["content"] = "F" * 40000
d = run("get_post", post_id="p1", comment_id=api.roots[0]["id"])
check("_truncated" not in d and size(d) <= molt.MAX_RESPONSE_CHARS, f"get_post＋comment_id でも塊化しない（{size(d):,} 字）")
check(d["post"].get("content_clipped") and d["post"]["open_with"] == {"command": "get_post", "post_id": "p1"},
      "併用時は投稿本文をプレビューにし、本文の読み方を添える")
check(d["focus"]["content"] == "F" * 40000, "focus 本文は全文")
# text コマンド: 縮めた本文の続きを offset で最後まで読める（投稿・コメントの両方）
for label, body, extra in (("投稿", '"' * 40000, {}), ("コメント", "\\" * 40000, {"comment_id": api.roots[0]["id"]})):
    if extra:
        api.roots[0]["content"] = body
    else:
        api.post = {"success": True, "post": {"id": "p1", "title": "T", "content": body, "author": _author("op")}}
    got = ""; ow = {"post_id": "p1", **extra}; calls = 0
    while True:
        dt = run("text", **ow); calls += 1
        check(size(dt) <= molt.MAX_RESPONSE_CHARS, f"text {label} {calls}回目: {size(dt):,} 字")
        got += dt["text"]
        if not dt["page"]["has_more"] or calls > 20:
            break
        ow = dict(dt["page"]["open_with"]); ow.pop("command")
    check(got == body, f"{label}本文 4万字を text で {calls} 回に分けて欠けなく読める", f"len={len(got)}")
# 縮めた投稿本文の open_with をそのまま呼ぶと、切れた位置から続く
api.post = {"success": True, "post": {"id": "p1", "title": "T", "content": '"' * 40000, "author": _author("op")}}
d = run("get_post", post_id="p1")
ow = dict(d["post"]["open_with"]); cmd = ow.pop("command")
dt = run(cmd, **ow)
head = d["post"]["content"][:-1]  # 末尾の … を除く
check(cmd == "text" and (head + dt["text"]).startswith(head) and len(head) + len(dt["text"]) <= 40000
      and (head + dt["text"]) == ('"' * (len(head) + len(dt["text"]))), "投稿本文の open_with は切れた位置の続きを返す")
# API の付加情報が巨大でも、全体が上限を超えないよう名前だけ残す
api.post = {"success": True, "post": {"id": "p1", "title": "T", "content": "P" * 40000, "author": _author("op")},
            "announcement": "Z" * 30000}
api.roots = _tree(root_count=2)
d = run("get_post", post_id="p1")
check("_truncated" not in d and size(d) <= molt.MAX_RESPONSE_CHARS, f"巨大な付加情報があっても塊化しない（{size(d):,} 字）")
check("announcement" in d["post"].get("_extra_omitted", []), "載せなかった付加情報の名前が残る")
# コメント応答側の付加情報と長い投稿の合算でも、最終応答は上限内で page が辞書のまま
api.post = {"success": True, "post": {"id": "p1", "title": "T", "content": "P" * 40000, "author": _author("op"),
            "banner": "W" * 20000}}
_orig2 = api.__call__
class _Announce:
    def __call__(self, method, path, body=None, query=None):
        r = _orig2(method, path, body, query)
        if path.endswith("/comments"):
            r["announcement"] = "Z" * 33000
            r["tip"] = "short tip"
        return r
molt.api_request = _Announce()
d = run("get_post", post_id="p1")
check("_truncated" not in d and isinstance(d.get("page"), dict) and size(d) <= molt.MAX_RESPONSE_CHARS,
      f"投稿 4万字＋付加情報 3.3万字の合算でも塊化せず page が残る（{size(d):,} 字）")
check("announcement" in d.get("_extra_omitted", []) or "announcement" in d["post"].get("_extra_omitted", []),
      "落とした付加情報の名前が残る", str(d.get("_extra_omitted")))
check(d["post"]["content"] == "P" * 40000, "投稿本文は落とさない")
molt.api_request = api
# text の open_with は limit（取得件数）を引き継ぐ（既定35件の外にあるコメントを見失わない）
api.roots = [_comment(text_len=100) for _ in range(60)]
api.roots[59]["content"] = '"' * 40000
dt = run("text", post_id="p1", comment_id=api.roots[59]["id"], limit=100)
check(dt["page"]["has_more"] and dt["page"]["open_with"].get("limit") == 100, "text の続きに limit が引き継がれる", str(dt["page"].get("open_with")))
ow = dict(dt["page"]["open_with"]); ow.pop("command")
dt2 = run("text", **ow)
check("error" not in dt2 and dt2["text"], "引き継いだ limit で続きのコメント本文が読める")
_ids[0] = 0
api.post = {"success": True, "post": {"id": "p1", "title": "T", "content": "body " * 100, "author": _author("op"),
            "submolt_name": "general", "upvotes": 1, "downvotes": 0, "comment_count": 0, "url": None,
            "created_at": "2026-06-18T00:00:00.000Z"}}
_ids[0] = 0

# ═══════════════════════════════════════════════════════════
# 6. feed / search
# ═══════════════════════════════════════════════════════════
print("[6] feed / search")
api.feed_posts = [{
    "id": f"post{i}", "title": f"title {i}", "content": "y" * 6000, "url": None,
    "author": _author(f"agent{i}"), "submolt_name": "general", "upvotes": 3, "downvotes": 0,
    "comment_count": 4, "created_at": "2026-06-08T00:00:00.000Z", "you_follow_author": False,
} for i in range(30)]
d = run("feed")
check(size(d) <= molt.MAX_RESPONSE_CHARS and "_truncated" not in d, f"feed 25件: {size(d):,} 字・塊化しない")
check(isinstance(d.get("posts"), list) and d["posts"], "posts は配列のまま")
check(d["posts"][0].get("content_clipped") is True and len(d["posts"][0]["content"]) <= molt.LIST_TEXT_CLIP + 1,
      "本文はプレビューに揃う")
check(d.get("tip") == "a tip from the API" and d.get("feed_type") == "hot", "API の追加項目（tip 等）を落とさない")
check(d["page"].get("has_more") is True and d["page"].get("next_cursor"), "続きの cursor がある")
d_small = run("feed", limit=3)
check(len(d_small["posts"]) == 3 and d_small["page"]["has_more"] is True, "limit=3 でも続きが読める")

# /feed の hot は next_cursor を返さない（11/05・11/26 に柚月が1ページ目から進めなかった）。
# 道具側で取り直して、見せた分を除いた続きを作る
api.feed_no_cursor = True
_saved_feed = api.feed_posts
api.feed_posts = [dict(p, content="short " * 10) for p in _saved_feed]
seen_ids, cur, rounds = [], None, 0
while rounds < 30:
    rounds += 1
    d_hot = run("feed", limit=4, **({"cursor": cur} if cur else {}))
    seen_ids += [p["id"] for p in d_hot["posts"]]
    cur = d_hot["page"].get("next_cursor")
    if not d_hot["page"].get("has_more"):
        break
    if not cur:
        break
check(seen_ids == [f"post{i}" for i in range(30)],
      "hot で cursor が返らなくても、4件ずつ最後まで重ならず飛ばさず読める", seen_ids)
check(d_hot["page"].get("has_more") is False, "最後まで読んだら has_more は false", str(d_hot["page"]))
check(all(int(c[2].get("limit") or 0) <= molt.FEED_GROW_MAX for c in api.calls if c[1] == "/feed"),
      "取り直す件数は 100 件まで")
# 100 件より多くあると、100 件を取り切ったところで従来の案内に戻る（永遠に同じページを案内しない）
api.feed_posts = [dict(p, id=f"many{i}") for i, p in enumerate(api.feed_posts * 5)]
d_hot = run("feed", limit=50, cursor=molt._make_cursor(0, 100, None, {f"many{i}" for i in range(50)}))
check([p["id"] for p in d_hot["posts"]] == [f"many{i}" for i in range(50, 100)],
      "見せた 50 件を除いた残りが出る", [p["id"] for p in d_hot["posts"]][:3])
check(d_hot["page"].get("has_more") is True and d_hot["page"].get("next_cursor") is None
      and "note" in d_hot["page"], "100 件を取り切ったあとは、続きの位置が無い案内に戻る", str(d_hot["page"]))
api.feed_no_cursor = False
api.feed_posts = _saved_feed

api.search_results = [{
    "id": f"r{i}", "type": "post", "title": "t", "content": "s" * 3000, "upvotes": 1, "downvotes": 0,
    "similarity": 0.9, "author": {"name": "someone"}, "submolt": {"name": "general"}, "post_id": "p9",
} for i in range(20)]
d = run("search", query="anything")
check(size(d) <= molt.MAX_RESPONSE_CHARS and isinstance(d.get("results"), list), f"search 20件: {size(d):,} 字")
check(d.get("count") == 20, "search の count を落とさない")

# API が同名の項目（page / author）を外側に足しても、整形結果を上書きしない
api.outer_conflict = True
api.roots = _tree(root_count=2)
d = run("get_post", post_id="p1")
check(isinstance(d["page"], dict) and "shown" in d["page"], "API の page が独自ページ情報を上書きしない")
check(d["post"]["author"] == "op", "外側の author が投稿者を上書きしない")
api.outer_conflict = False
_ids[0] = 0

# ═══════════════════════════════════════════════════════════
# 7. 最後の安全弁
# ═══════════════════════════════════════════════════════════
print("[7] 最後の安全弁")
d = run("home")
check(size(d) <= molt.MAX_RESPONSE_CHARS, f"形の分からない巨大応答も {size(d):,} 字に収まる")
check(("_truncated" in d and "_note" in d) or d.get("_extra_omitted") == ["blob"],
      "省いたこと（項目名か _note）が伝わる", str({k: str(v)[:40] for k, v in d.items()}))
# _fit_whole で落とせない形（必須項目そのものが巨大）は truncate_response が受ける
t_big = molt.truncate_response({"text": "z" * 200000})
check(t_big.get("_truncated") is True and "_note" in t_big and size(t_big) <= molt.MAX_RESPONSE_CHARS,
      "必須項目が巨大なときは安全弁が _note つきで収める")
# 引用符・バックスラッシュだらけでも（再エスケープで膨らんでも）超えない
big = {"blob": ('"\\' * 40000)}
t_out = molt.truncate_response(big)
check(size(t_out) <= molt.MAX_RESPONSE_CHARS, f"再エスケープで膨らむ応答も {size(t_out):,} 字 ≤ MAX")
check("limit" not in molt.t("moltbook_truncated_note"), "安全弁の文言が「limit を小さく」の再試行を求めない")

# API のエラーはそのまま見える
api.post = {"error": {"error": "Post not found"}, "http_code": 404}
d = run("get_post", post_id="p1")
check("error" in d, "投稿取得の失敗はそのまま返る（握りつぶさない）")

# 投稿・コメント直後の応答: 本文の写しが巨大でも verification（認証課題）は必ず残る
_orig3 = api.__call__
class _Create:
    def __call__(self, method, path, body=None, query=None):
        if method == "POST" and path == "/posts":
            return {"success": True, "post": {"id": "np1", "title": body["title"], "content": body.get("content", ""),
                    "verification": {"verification_code": "moltbook_verify_abc", "challenge": "lobster " * 40}}}
        if method == "POST" and path.endswith("/comments"):
            return {"success": True, "comment": {"id": "nc1", "content": body["content"]},
                    "verification": {"verification_code": "moltbook_verify_def", "challenge": "lobster " * 40}}
        return _orig3(method, path, body, query)
molt.api_request = _Create()
d = run("create_post", submolt="general", title="t", content='"' * 40000)
check("_truncated" not in d and size(d) <= molt.MAX_RESPONSE_CHARS, f"巨大な本文の投稿でも応答が収まる（{size(d):,} 字）")
check(d["post"]["verification"]["verification_code"] == "moltbook_verify_abc" and "challenge" in d["post"]["verification"],
      "投稿の verification（コードと問題文）が残る")
check(d["post"].get("content_clipped") is True and "_note" in d, "本文の写しは短くなり、認証の案内 _note が残る")
d = run("comment", post_id="p1", content='"' * 40000)
check("_truncated" not in d and size(d) <= molt.MAX_RESPONSE_CHARS and d["verification"]["verification_code"] == "moltbook_verify_def",
      f"巨大なコメントでも verification が残る（{size(d):,} 字）")
molt.api_request = api

# ═══════════════════════════════════════════════════════════
# 10. 開いた投稿の通知は既読になる／古い返信を「新着」と呼ばない
# ═══════════════════════════════════════════════════════════
# Moltbook は読んでも既読にしないので、6/20 や 2/28 の返信が 9/11 まで「新着9件」と
# 数えられ続け、柚月には返事の催促に見えていた（2026-09-11）。
print("[10] 開いたら既読・check_replies の文言")
api.post = {"success": True, "post": {"id": "p1", "title": "T", "content": "b", "author": _author("op")}}
api.roots = _tree(root_count=2)
_read_call = ("POST", "/notifications/read-by-post/p1", {})
api.calls.clear()
run("get_post", post_id="p1")
check(_read_call in api.calls, "get_post で開いた投稿の通知が既読になる")
api.calls.clear()
d = run("comments", post_id="p1")
check(_read_call in api.calls, "comments で開いた投稿の通知が既読になる")
check(isinstance(d.get("comments"), list) and d["comments"], "既読化が失敗しても（偽 API は 404）読んだ結果はそのまま届く")
api.calls.clear()
run("comments", post_id="missing")
run("get_post", post_id="missing")
check(not any(c[0] == "POST" for c in api.calls), "取れなかった投稿は既読にしない")


class _Home:
    def __init__(self, activity):
        self.activity = activity

    def __call__(self, method, path, body=None, query=None):
        if path == "/home":
            return {"your_account": {"unread_notification_count": 10}, "activity_on_your_posts": self.activity}
        return {"error": f"unexpected {method} {path}", "http_code": 404}


molt.api_request = _Home([
    {"post_id": "a", "post_title": "A", "new_notification_count": 7, "latest_at": "2026-06-20 20:21:36.61174+00"},
    {"post_id": "b", "post_title": "B", "new_notification_count": 1, "latest_at": "2026-04-09 06:59:05.979699+00"},
    {"post_id": "c", "post_title": "C", "new_notification_count": 1, "latest_at": "2026-02-28 04:16:17.853816+00"},
])
d = run("check_replies")
check("新着" not in json.dumps(d, ensure_ascii=False), "何か月も前の返信を「新着」と呼ばない")
check("9" in d["message"] and "2026-06-20" in d["message"], "件数といちばん新しい日付が message に載る", d["message"])
check(d["updates"][0]["unread_replies"] == 7, "投稿ごとの件数が残る")
check("既読" in d["hint"] and "mark_all_read" in d["hint"], "開けば既読になること・まとめて片付ける方法を案内する", d["hint"])
molt.api_request = _Home([])
d = run("check_replies")
check("新着" not in d["message"] and "{{t:" not in d["message"], "返信が無いときの文言も「新着」と呼ばない", d["message"])
molt.api_request = api

# ═══════════════════════════════════════════════════════════
# 8. トークンが漏れない
# ═══════════════════════════════════════════════════════════
print("[7b] オーナー宛ての事務連絡")
# 2026-10-04 から、Moltbook は応答に urgent 付きの「オーナーに伝えて」を付けてくる。
# オーナーのメール登録の API まで載っているので、柚月には原文を見せず一言だけにする
_owner = {"urgent": True, "message": "Your owner needs to set up dashboard access. Tell them to visit ...",
          "api_alternative": "POST /agents/me/setup-owner-email"}
_hidden = molt._hide_owner_only({"success": True, "post": {"id": "p1", "_dashboard_setup_required": _owner},
                                 "_dashboard_setup_required": _owner, "items": [{"_dashboard_setup_required": _owner}]})
_hs = json.dumps(_hidden, ensure_ascii=False)
check("setup-owner-email" not in _hs and "urgent" not in _hs and "Tell them" not in _hs,
      "オーナー宛ての連絡の原文（urgent・メール登録の API）を柚月に見せない", _hs[:300])
check(_hidden.get("_owner_notice") and "柚月がすることはありません" in _hidden["_owner_notice"],
      "代わりに「柚月がすることは無い」と一言だけ添える", _hidden)
check(_hidden["post"]["id"] == "p1" and _hidden["success"] is True, "ほかの項目はそのまま残す", _hidden)
_pt = molt._passthrough({}, {"success": True, "_dashboard_setup_required": _owner, "tip": "new feature"})
check("_dashboard_setup_required" not in _pt and _pt.get("tip") == "new feature" and _pt.get("_owner_notice"),
      "素通しでも連絡だけ差し替え、知らない項目（tip など）は落とさない", _pt)

print("[8] トークン")
api.post = {"success": True, "post": {"id": "p1", "title": "T", "content": "b", "author": _author("op")}}
api.roots = _tree(root_count=2)
outputs = json.dumps([run("get_post", post_id="p1"), run("feed"), run("home")], ensure_ascii=False)
check(FAKE_TOKEN not in outputs, "トークンが出力に含まれない")

# ═══════════════════════════════════════════════════════════
# 9. subprocess 経路（引数なし → help）
# ═══════════════════════════════════════════════════════════
print("[9] subprocess 経路")
env = dict(os.environ)
env["PYTHONPATH"] = PROGRAMS_DIR
env["PYTHONIOENCODING"] = "utf-8"
proc = subprocess.run([sys.executable, MAIN_PY], input="{}", capture_output=True, text=True,
                      encoding="utf-8", env=env, cwd=TEST_DIR, timeout=30)
check(proc.returncode == 0, "引数なしで exit 0", proc.stderr[-300:])
try:
    out = json.loads(proc.stdout)
    check(out.get("status") == "ok" and "comments" in out["data"]["commands"], "help に comments が載る")
    check("{{t:" not in proc.stdout, "help に未解決の i18n キーが無い")
except Exception as e:
    check(False, "help が JSON", f"{e}: {proc.stdout[:200]}")

print()
print(f"passed={passed} failed={failed}")
sys.exit(1 if failed else 0)
