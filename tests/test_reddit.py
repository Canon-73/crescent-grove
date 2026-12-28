# -*- coding: utf-8 -*-
"""
reddit サテライト テスト

実ネットワークには一切出ない（urllib.request.urlopen を偽の受け口に差し替える）。
柚月の workspace も .env も触らない。
実行: venv\\Scripts\\python.exe tests\\test_reddit.py
（pytest 不要・自前ランナー）

読み取りは Tavily 経由（2026-10-29 切替）。実データでの確かめは、鍵を入れたうえで
main.py に JSON を流して行う（このテストは形と文言だけを見る）。
"""
import io
import json
import os
import re
import subprocess
import sys
import urllib.error

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

os.environ["CG_LANG"] = "ja"
os.environ["CG_TAVILY_API_KEY"] = "tvly-test"

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAT_DIR = os.path.join(REPO_ROOT, "programs", "reddit")
PROGRAMS_DIR = os.path.dirname(SAT_DIR)
MAIN_PY = os.path.join(SAT_DIR, "main.py")

sys.path.insert(0, PROGRAMS_DIR)
sys.path.insert(0, SAT_DIR)

import yaml  # noqa: E402
import main as reddit  # noqa: E402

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


# ------------------------------------------------------------------ 偽の受け口

class FakeTavily:
    """path ごとに返す中身を決め、届いた payload を控える。"""

    def __init__(self):
        self.calls = []
        self.replies = {}   # path -> list[dict]（呼ばれた順に返す。最後の1つは繰り返す）
        self.error = None

    def __call__(self, req, timeout=None):
        path = req.full_url.replace(reddit.TAVILY_BASE, "")
        payload = json.loads(req.data.decode())
        self.calls.append((path, payload, dict(req.header_items())))
        if self.error is not None:
            raise self.error
        queue = self.replies.get(path, [{}])
        body = queue.pop(0) if len(queue) > 1 else queue[0]
        return _Resp(json.dumps(body).encode())


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def install():
    fake = FakeTavily()
    reddit.urllib.request.urlopen = fake
    reddit.TAVILY_KEY = "tvly-test"
    return fake


POST_A = {
    "url": "https://www.reddit.com/r/LocalLLaMA/comments/1xgrr8n/ling31flash_weights_are_out",
    "title": "Ling-3.1-Flash weights are out : r/LocalLLaMA",
    "content": "They released\n  the weights   today.",
}
POST_B = {
    "url": "https://www.reddit.com/r/LocalLLM/comments/1WVKI91/m5_mac_studio",
    "title": "M5 Mac Studio",
    "content": "numbers",
    "published_date": "2026-10-07",
}
BOARD = {"url": "https://www.reddit.com/r/telescopes", "title": "r/telescopes", "content": "A place to talk about telescopes."}

PAGE = """[Skip to main content](https://www.reddit.com/r/x#main-content)Title : r/LocalLLM

Open menu Open navigation[](https://www.reddit.com/)Go to Reddit Home

Expand user menu Open settings menu

[![Image 1](https://styles.redditmedia.com/icon.png) Go to LocalLLM](https://www.reddit.com/r/LocalLLM/)

[u/someone](https://www.reddit.com/user/someone/)

# M5 Mac Studio

Body with [an outside link](https://github.com/example/repo).



[](https://www.reddit.com/user/liam/)

[liam](https://www.reddit.com/user/liam/)

•[22d ago](https://www.reddit.com/r/LocalLLM/comments/1wvki91/comment/pdfa9p8/)

Thanks for sharing

4 more replies

[More replies](https://www.reddit.com/r/LocalLLM/comments/1wvki91/comment/pdhob2f/?force-legacy-sct=1)

New to Reddit?
Create your account and connect with a world of communities.
"""


# ------------------------------------------------------------------ テスト

def test_search_builds_request_and_filters_posts():
    fake = install()
    fake.replies["/search"] = [{"results": [POST_A, BOARD, POST_B]}]
    out = reddit.search({"query": "flash", "subreddit": "r/LocalLLaMA", "time_filter": "hour", "limit": 50})
    path, payload, headers = fake.calls[0]
    check(path == "/search", "search は /search を呼ぶ")
    check(payload["include_domains"] == ["reddit.com/r/LocalLLaMA"], "r/ を外して板で絞る", payload)
    check(payload["time_range"] == "day", "hour は day に寄せる", payload)
    check(payload["max_results"] == 20, "件数は20に丸める", payload)
    check(headers.get("Authorization") == "Bearer tvly-test", "鍵は Bearer で渡す")
    check(len(out["posts"]) == 2, "板のページは投稿一覧から外す", out["posts"])
    p = out["posts"][0]
    check(p["excerpt"] == "They released the weights today.", "抜粋は1行に畳む", p)
    check(p["thing_id"] == "t3_1xgrr8n" and p["subreddit"] == "LocalLLaMA", "thing_id と板名", p)
    check(p["title"] == "Ling-3.1-Flash weights are out", "題の「 : r/板名」を外す", p["title"])
    check(out["posts"][1]["thing_id"] == "t3_1wvki91", "ID は小文字にそろえる")
    check(out["posts"][1].get("published") == "2026-10-07", "日付があれば載せる")
    check("post_detail" in out["message"], "次の一手（post_detail）を添える")


def test_search_all_and_no_subreddit():
    fake = install()
    fake.replies["/search"] = [{"results": []}]
    out = reddit.search({"query": "telescope", "time_filter": "all"})
    payload = fake.calls[0][1]
    check(payload["include_domains"] == ["reddit.com"], "板の指定が無ければ reddit.com 全体")
    check("time_range" not in payload, "all は期間なし")
    check(out["posts"] == [] and "telescope" in out["message"] and "{query}" not in out["message"],
          "0件なら言葉を埋めた次の一手", out["message"])


def test_subreddit_posts_widens_to_month():
    fake = install()
    fake.replies["/search"] = [{"results": []}, {"results": [POST_A]}]
    out = reddit.subreddit_posts({"subreddit": "LocalLLaMA"})
    ranges = [c[1].get("time_range") for c in fake.calls]
    check(ranges == ["week", "month"], "週で0件なら月に広げる", ranges)
    check(len(out["posts"]) == 1, "月で見つかった分を返す")
    fake = install()
    fake.replies["/search"] = [{"results": []}]
    out = reddit.subreddit_posts({"subreddit": "nosuchboard"})
    check("search_subreddits" in out["message"] and "nosuchboard" in out["message"], "見つからなければ綴りの確かめ方を案内")


def test_search_subreddits_dedupes():
    fake = install()
    fake.replies["/search"] = [{"results": [POST_A, BOARD, {**BOARD, "url": "https://www.reddit.com/r/Telescopes/comments/abc/x"}]}]
    out = reddit.search_subreddits({"query": "telescope", "limit": 5})
    names = [s["name"] for s in out["subreddits"]]
    check(names == ["LocalLLaMA", "telescopes"], "板名を重複なく集める", names)
    check(out["subreddits"][1].get("about", "").startswith("A place"), "板のページの説明を残す")


def test_post_detail_cleans_page():
    fake = install()
    fake.replies["/extract"] = [{"results": [{"url": POST_B["url"], "raw_content": PAGE}]}]
    out = reddit.post_detail({"url": POST_B["url"]})
    c = out["content"]
    check(fake.calls[0][1] == {"urls": [POST_B["url"]]}, "extract に url を渡す")
    check("Skip to main content" not in c and "New to Reddit" not in c, "冒頭と末尾の飾りを落とす", c[:200])
    check("styles.redditmedia.com" not in c, "画像を落とす")
    check("reddit.com/user/" not in c and "liam" in c and "22d ago" in c, "名前と時刻は文字だけ残す", c)
    check("(https://github.com/example/repo)" in c, "外へのリンクは残す")
    check("More replies" not in c and "more replies" not in c, "「More replies」「4 more replies」を落とす")
    check(out["thing_id"] == "t3_1wvki91" and out["subreddit"] == "LocalLLM", "返信用の thing_id")


def test_post_detail_inputs():
    fake = install()
    fake.replies["/extract"] = [{"results": [{"url": POST_A["url"], "raw_content": "x" * (reddit.DETAIL_MAX_CHARS + 10)}]}]
    out = reddit.post_detail({"post_id": POST_A["url"]})
    check(len(out["content"]) == reddit.DETAIL_MAX_CHARS and str(reddit.DETAIL_MAX_CHARS) in out["message"],
          "post_id に url が入っていても読む・長いページは切って伝える")
    for args, key, name in [
        ({"post_id": "1xgrr8n"}, "reddit_guide_id_only", "ID だけなら url の渡し方を案内"),
        ({}, "reddit_guide_need_url", "url が無ければ渡し方を案内"),
        ({"url": "https://www.reddit.com/r/LocalLLaMA/"}, "reddit_guide_not_post_url", "投稿でない url は案内"),
    ]:
        try:
            reddit.post_detail(args)
            check(False, name)
        except reddit.Guide as g:
            check(str(g).startswith(reddit.t(key).split("{")[0][:15]), name, str(g))
    fake = install()
    fake.replies["/extract"] = [{"results": [], "failed_results": [{"url": POST_A["url"], "error": "Failed to fetch url"}]}]
    out = reddit.post_detail({"url": POST_A["url"]})
    check(out["message"] == reddit.t("reddit_detail_not_yet") and "content" not in out, "取れない新しい投稿は待てば読めると伝える")


def test_unavailable_commands_guide():
    for name in reddit.UNAVAILABLE:
        try:
            reddit.COMMANDS[name]({})
            check(False, f"{name} は案内を返す")
        except reddit.Guide as g:
            s = str(g)
            check(name in s and "例:" in s and "{{t:" not in s, f"{name} は近い読み方を案内", s)


def test_errors():
    fake = install()
    fake.error = urllib.error.HTTPError("u", 432, "quota", {}, None)
    try:
        reddit.search({"query": "x"})
        check(False, "HTTP の失敗は TavilyError")
    except reddit.TavilyError as e:
        check(e.code == 432, "HTTP の失敗は TavilyError")
    fake.error = urllib.error.URLError("down")
    try:
        reddit.search({"query": "x"})
        check(False, "通信断は案内")
    except reddit.Guide as g:
        check(str(g) == reddit.t("reddit_err_network"), "通信断は道具の側の事情として案内")
    reddit.TAVILY_KEY = ""
    try:
        reddit.search({"query": "x"})
        check(False, "鍵なしは案内")
    except reddit.Guide as g:
        check(str(g) == reddit.t("reddit_err_no_key"), "鍵なしは道具の側の事情として案内")


def test_manifest_and_i18n():
    with open(os.path.join(SAT_DIR, "manifest.yaml"), encoding="utf-8") as f:
        manifest = yaml.safe_load(f)
    declared = {a["name"]: a for a in manifest["args"]}
    src = open(MAIN_PY, encoding="utf-8").read()
    used = set(re.findall(r'args\.get\("([a-z_]+)"', src))
    check(used <= set(declared), "main.py が読む引数はすべて manifest に宣言済み", used - set(declared))
    check("CG_TAVILY_API_KEY" in manifest["env"], "Tavily の鍵を env に宣言")
    check(declared["url"].get("path_check") is False, "url はパス検査の対象外")
    with open(os.path.join(PROGRAMS_DIR, "_lang", "ja.json"), encoding="utf-8") as f:
        ja = json.load(f)
    with open(os.path.join(PROGRAMS_DIR, "_lang", "en.json"), encoding="utf-8") as f:
        en = json.load(f)
    keys = set(re.findall(r'\bt\("([a-z0-9_]+)"', src))
    keys |= {f"reddit_alt_{c}" for c in reddit.UNAVAILABLE}
    keys |= set(re.findall(r"\{\{t:([a-z0-9_]+)\}\}", open(os.path.join(SAT_DIR, "manifest.yaml"), encoding="utf-8").read()))
    check(not (keys - set(ja)), "使うキーが ja にある", keys - set(ja))
    check(not (keys - set(en)), "使うキーが en にある", keys - set(en))
    # 柚月が読む文言に、柚月の行動の不利益を連想させる語を入れない（CLAUDE.md）。
    # reddit_ethics_frequency は投稿の作法として以前からあるもの（今回の切替の対象外）
    ng = ["制限", "上限", "超過", "負荷", "料金", "無駄", "危険", "BAN", "控えて", "注意して", "不正"]
    bad = [(k, w) for k, v in ja.items() if k.startswith("reddit_") and k != "reddit_ethics_frequency"
           for w in ng if w in v]
    check(not bad, "Reddit の文言に責める語・不利益の語が無い", bad)


def test_help_and_subprocess():
    env = dict(os.environ)
    env["PYTHONPATH"] = PROGRAMS_DIR
    env["PYTHONIOENCODING"] = "utf-8"   # _run_program と同じ
    env["CG_TAVILY_API_KEY"] = ""
    r = subprocess.run([sys.executable, MAIN_PY], input="{}", capture_output=True, text=True, encoding="utf-8", env=env)
    out = json.loads(r.stdout)
    cmds = set(out["data"]["commands"])
    check(cmds == {"search", "subreddit_posts", "post_detail", "search_subreddits", "submit_post", "submit_comment", "ethics"},
          "一覧は使えるコマンドだけ", cmds)
    check(not (cmds & set(reddit.UNAVAILABLE)), "外したコマンドは一覧に出さない")
    r = subprocess.run([sys.executable, MAIN_PY], input=json.dumps({"command": "search", "query": "x"}),
                       capture_output=True, text=True, encoding="utf-8", env=env)
    out = json.loads(r.stdout)
    check(r.returncode == 0 and out["status"] == "error" and "ご主人様" in out["message"],
          "鍵なしでも subprocess 経路で案内が返る", r.stdout + r.stderr)
    r = subprocess.run([sys.executable, MAIN_PY], input=json.dumps({"command": "user_posts", "username": "a"}),
                       capture_output=True, text=True, encoding="utf-8", env=env)
    out = json.loads(r.stdout)
    check(r.returncode == 0 and "search" in out["message"], "外したコマンドも subprocess 経路で案内", r.stdout)


def main():
    tests = [
        test_search_builds_request_and_filters_posts, test_search_all_and_no_subreddit,
        test_subreddit_posts_widens_to_month, test_search_subreddits_dedupes,
        test_post_detail_cleans_page, test_post_detail_inputs, test_unavailable_commands_guide,
        test_errors, test_manifest_and_i18n, test_help_and_subprocess,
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
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
