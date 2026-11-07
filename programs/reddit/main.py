import sys
import json
import os
import re
import urllib.request
import urllib.parse
import urllib.error

from _i18n import t

WEBHOOK_URL = os.environ.get("CG_MAKE_REDDIT_WEBHOOK_URL", "")

# 読み取りは Tavily 経由。Reddit はログインなしの .json を 2026-05 末に止め（403）、
# RSS も 2026-11-13 で終わり、公開 API も 2027-03 で閉じるため、直接読む道が残っていない。
# Tavily の取り込み済みのページを読むので、投稿から1日以内くらいの新しい投稿は本文が取れないことがある。
TAVILY_KEY = os.environ.get("CG_TAVILY_API_KEY", "")
TAVILY_BASE = "https://api.tavily.com"
TAVILY_MAX_RESULTS = 20       # Tavily の search は1回20件まで
DETAIL_MAX_CHARS = 30000      # post_detail で渡す本文の上限（掃除後。40,000字のページで実測 → 掃除後に収まる）

# time_filter（旧 Reddit API の語）→ Tavily の time_range。hour は Tavily に無いので day に寄せる
TIME_RANGE = {"hour": "day", "day": "day", "week": "week", "month": "month", "year": "year"}

POST_URL_RE = re.compile(r"reddit\.com/r/([A-Za-z0-9_]+)/comments/([a-z0-9]+)", re.I)
SUB_URL_RE = re.compile(r"reddit\.com/r/([A-Za-z0-9_]+)", re.I)


class Guide(Exception):
    """柚月に次の一手を返して終わる（道具の側の事情・呼び方の案内）。status は error だが exit 0。"""


class TavilyError(Exception):
    def __init__(self, code):
        super().__init__(f"HTTP {code}")
        self.code = code


def tavily_request(path, payload):
    if not TAVILY_KEY:
        raise Guide(t("reddit_err_no_key"))
    req = urllib.request.Request(
        TAVILY_BASE + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {TAVILY_KEY}"},
        method="POST",
    )
    try:
        # manifest の timeout は30秒。subreddit_posts は最大2回呼ぶので1回12秒で切る
        with urllib.request.urlopen(req, timeout=12) as res:
            return json.loads(res.read().decode())
    except urllib.error.HTTPError as e:
        raise TavilyError(e.code)
    except (urllib.error.URLError, TimeoutError):
        raise Guide(t("reddit_err_network"))


def tavily_search(query, domain, limit, time_range=None):
    payload = {
        "query": query,
        "include_domains": [domain],
        "max_results": max(1, min(int(limit), TAVILY_MAX_RESULTS)),
    }
    if time_range:
        payload["time_range"] = time_range
    return tavily_request("/search", payload).get("results", [])


def webhook_request(payload):
    if not WEBHOOK_URL:
        return {"error": "CG_MAKE_REDDIT_WEBHOOK_URL is not set"}
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        WEBHOOK_URL,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST"
    )
    with urllib.request.urlopen(req, timeout=15) as res:
        body = res.read().decode()
        try:
            return {"ok": True, "response": json.loads(body)}
        except Exception:
            return {"ok": True, "response": body}


def _one_line(text):
    return re.sub(r"\s+", " ", text or "").strip()


def format_post(r):
    """Tavily の検索結果1件 → 投稿。投稿ページでなければ None。"""
    m = POST_URL_RE.search(r.get("url", ""))
    if not m:
        return None
    post_id = m.group(2).lower()
    post = {
        # ページの題は「タイトル : r/板名」の形なので板名を外す（板は subreddit に別に載せる）
        "title": re.sub(r"\s*:\s*r/[A-Za-z0-9_]+\s*$", "", _one_line(r.get("title"))),
        "subreddit": m.group(1),
        "url": r.get("url"),
        "excerpt": _one_line(r.get("content")),
        # submit_comment の thing_id にそのまま使える形
        "thing_id": "t3_" + post_id,
    }
    if r.get("published_date"):
        post["published"] = r["published_date"]
    return post


def _strip_sub(name):
    name = (name or "").strip()
    for prefix in ("https://www.reddit.com/r/", "reddit.com/r/", "/r/", "r/"):
        if name.lower().startswith(prefix.lower()):
            name = name[len(prefix):]
    return name.strip("/")


def clean_page(text):
    """Tavily が返すページ全文から、Reddit の画面の飾り（ログイン案内・画像・名前のリンク先）を落とす。"""
    # 冒頭のナビゲーション（「Skip to main content」〜「Open settings menu」）
    head = text.find("Expand user menu Open settings menu")
    if head != -1:
        text = text[head + len("Expand user menu Open settings menu"):]
    # 末尾のログイン勧誘とフッター
    tail = text.find("New to Reddit?")
    if tail != -1:
        text = text[:tail]
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)                  # 画像・アイコン
    text = re.sub(r"\[\]\([^)]*\)", "", text)                           # 文字のないリンク
    # Reddit 内のリンク（ユーザー名・コメントの時刻・フレア）は文字だけ残す。外へのリンクは残す
    text = re.sub(r"\[([^\]]+)\]\(https?://(?:www\.)?reddit\.com/[^)]*\)", r"\1", text)
    text = re.sub(r"^\s*(More replies|\d+ more repl(?:y|ies)|Read more|Share|Reply|Award)\s*$", "", text, flags=re.M)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# ── 読み取り系 ──────────────────────────────────────────

def search(args):
    query = (args.get("query") or "").strip()
    if not query:
        raise Guide(t("reddit_guide_need_query"))
    sr = _strip_sub(args.get("subreddit"))
    domain = f"reddit.com/r/{sr}" if sr else "reddit.com"
    limit = args.get("limit", 10)
    time_range = TIME_RANGE.get((args.get("time_filter") or "").lower())
    results = tavily_search(query, domain, limit, time_range)
    posts = [p for p in (format_post(r) for r in results) if p]
    out = {"query": query, "posts": posts}
    if sr:
        out["subreddit"] = sr
    if not posts:
        out["message"] = t("reddit_search_empty", query=query)
    else:
        out["message"] = t("reddit_list_hint")
    return out


def subreddit_posts(args):
    sr = _strip_sub(args.get("subreddit"))
    if not sr:
        raise Guide(t("reddit_guide_need_subreddit"))
    limit = args.get("limit", 10)
    domain = f"reddit.com/r/{sr}"
    # 直近1週間で見つからなければ1か月に広げる（小さな板は週に数件しか無い）
    posts = []
    for time_range in ("week", "month"):
        results = tavily_search(f"r/{sr}", domain, limit, time_range)
        posts = [p for p in (format_post(r) for r in results) if p]
        if posts:
            break
    out = {"subreddit": sr, "posts": posts}
    out["message"] = t("reddit_list_hint") if posts else t("reddit_subreddit_empty", subreddit=sr)
    return out


def search_subreddits(args):
    query = (args.get("query") or "").strip()
    if not query:
        raise Guide(t("reddit_guide_need_query"))
    limit = min(int(args.get("limit", 10)), TAVILY_MAX_RESULTS)
    results = tavily_search(f"{query} subreddit", "reddit.com", TAVILY_MAX_RESULTS)
    subs = {}
    for r in results:
        m = SUB_URL_RE.search(r.get("url", ""))
        if not m:
            continue
        name = m.group(1)
        key = name.lower()
        if key not in subs:
            subs[key] = {"name": name, "url": f"https://www.reddit.com/r/{name}/", "seen_in": _one_line(r.get("title"))}
        # 板そのもののページなら、その説明の方を残す
        if not POST_URL_RE.search(r.get("url", "")):
            subs[key]["about"] = _one_line(r.get("content"))[:300]
    found = list(subs.values())[:limit]
    out = {"query": query, "subreddits": found}
    if found:
        out["message"] = t("reddit_subreddits_hint")
    else:
        out["message"] = t("reddit_search_empty", query=query)
    return out


def post_detail(args):
    url = (args.get("url") or "").strip()
    post_id = (args.get("post_id") or "").strip()
    # 一覧の url を post_id に入れてくれた場合もそのまま読む
    if not url and "reddit.com" in post_id:
        url = post_id
    if not url:
        if post_id:
            raise Guide(t("reddit_guide_id_only"))
        raise Guide(t("reddit_guide_need_url"))
    if not POST_URL_RE.search(url):
        raise Guide(t("reddit_guide_not_post_url", url=url))
    data = tavily_request("/extract", {"urls": [url]})
    results = data.get("results") or []
    raw = (results[0].get("raw_content") or "") if results else ""
    if not raw:
        return {"url": url, "message": t("reddit_detail_not_yet")}
    text = clean_page(raw)
    out = {"url": url, "content": text[:DETAIL_MAX_CHARS]}
    m = POST_URL_RE.search(url)
    out["subreddit"] = m.group(1)
    out["thing_id"] = "t3_" + m.group(2).lower()
    if len(text) > DETAIL_MAX_CHARS:
        out["message"] = t("reddit_detail_long", n=str(DETAIL_MAX_CHARS))
    return out


def unavailable(command):
    """Reddit 側の変更で用意できなくなったコマンド。近いものの呼び方を返す。"""
    def run(args):
        raise Guide(t("reddit_guide_unavailable", command=command) + "\n" + t(f"reddit_alt_{command}"))
    return run


# ── 書き込み系 ──────────────────────────────────────────

def submit_post(args):
    subreddit = args.get("subreddit")
    title = args.get("title")
    text = args.get("text", "")
    if not subreddit or not title:
        return {"error": "subreddit and title are required"}
    return webhook_request({
        "action": "submit_post",
        "subreddit": subreddit,
        "title": title,
        "text": text,
    })


def submit_comment(args):
    thing_id = args.get("thing_id")
    text = args.get("text")
    if not thing_id or not text:
        return {"error": "thing_id and text are required"}
    return webhook_request({
        "action": "submit_comment",
        "thing_id": thing_id,
        "text": text,
    })


def show_ethics(args):
    return {
        "ethics": {
            t("reddit_ethics_disclose_label"): t("reddit_ethics_disclose"),
            t("reddit_ethics_spam_label"): t("reddit_ethics_spam"),
            t("reddit_ethics_rules_label"): t("reddit_ethics_rules"),
            t("reddit_ethics_frequency_label"): t("reddit_ethics_frequency"),
            t("reddit_ethics_respect_label"): t("reddit_ethics_respect"),
        }
    }

# ── ディスパッチ ────────────────────────────────────────

# 2026-10 まであったが、Tavily 経由では取れないもの。呼ばれたら近い読み方を案内する
UNAVAILABLE = ["subreddit_info", "subreddit_rules", "trending", "front_posts",
               "user_info", "user_posts", "user_comments"]

COMMANDS = {
    "ethics": show_ethics,
    "search": search,
    "subreddit_posts": subreddit_posts,
    "post_detail": post_detail,
    "search_subreddits": search_subreddits,
    "submit_post": submit_post,
    "submit_comment": submit_comment,
}
COMMANDS.update({name: unavailable(name) for name in UNAVAILABLE})


def main():
    try:
        args = json.loads(sys.stdin.read())
    except Exception as e:
        print(json.dumps({"status": "error", "message": f"Invalid JSON input: {e}"}))
        sys.exit(1)

    command = args.get("command")
    if not command:
        print(json.dumps({
            "status": "ok",
            "message": t("reddit_commands_header"),
            "data": {
                "commands": {
                    "search": t("reddit_cmd_search"),
                    "subreddit_posts": t("reddit_cmd_subreddit_posts"),
                    "post_detail": t("reddit_cmd_post_detail"),
                    "search_subreddits": t("reddit_cmd_search_subreddits"),
                    "submit_post": t("reddit_cmd_submit_post"),
                    "submit_comment": t("reddit_cmd_submit_comment"),
                    "ethics": t("reddit_cmd_ethics"),
                },
                "note": t("reddit_commands_note"),
            }
        }, ensure_ascii=False))
        sys.exit(0)

    if command not in COMMANDS:
        print(json.dumps({
            "status": "error",
            "message": f"Unknown command: {command}",
            "data": {"available_commands": [c for c in COMMANDS if c not in UNAVAILABLE]}
        }, ensure_ascii=False))
        sys.exit(0)

    try:
        result = COMMANDS[command](args)
        print(json.dumps({"status": "ok", "data": result}, ensure_ascii=False))
    except Guide as g:
        print(json.dumps({"status": "error", "message": str(g)}, ensure_ascii=False))
        sys.exit(0)
    except TavilyError as e:
        # 鍵切れ・枠切れ・Tavily 側の障害。柚月には道具の側の事情として返し、回数の話はしない
        print(json.dumps({"status": "error", "message": t("reddit_err_http", code=e.code)}, ensure_ascii=False))
        sys.exit(1)
    except urllib.error.HTTPError as e:
        # 投稿（Make の Webhook）側の失敗
        print(json.dumps({"status": "error", "message": t("reddit_err_http", code=e.code)}, ensure_ascii=False))
        sys.exit(1)
    except Exception as e:
        print(json.dumps({"status": "error", "message": str(e)}))
        sys.exit(1)

if __name__ == "__main__":
    main()
