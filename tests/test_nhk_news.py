# test_nhk_news.py
"""
nhk_news サテライトの回帰テスト（ネットワークに出ない。fetch は全てモック）。

    venv\\Scripts\\python.exe tests\\test_nhk_news.py

検査するもの:
  - manifest に宣言した引数と main.py が読む引数が一致すること
    （宣言漏れは _run_program が呼び出しごと弾き、サテライトが起動すらしない）
  - main.py / manifest が使う i18n キーが ja/en 両方にあること
  - 柚月が読む nhk_news の文言に、柚月を責める語・節制を促す語が無いこと
  - 英語見出し（data/news/all.json）と日本語見出し（分野別 RSS）の解析・新しい順の並び
  - 取得先が止まっていたら知らせる一文
    （2026-09-05 に旧 sitemap が止まり、1週間同じ見出しを返し続けて気付けなかった）
  - 日本語記事 URL → 要約 JSON の対応、英語記事の本文抽出、許可外ドメイン、不明な lang / genre
  - 通信失敗・壊れたデータでも JSON で答えること
  - 実際の subprocess 経路（PYTHONPATH 注入で from _i18n import t が通る）

※ モックだけでは NHK 側の形の変化は分からない。触ったら実データでも一度呼ぶこと。
"""

import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import URLError

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
PROGRAMS = ROOT / "programs"
APP = PROGRAMS / "nhk_news"

os.environ["CG_LANG"] = "ja"
sys.path[:0] = [str(PROGRAMS), str(APP)]

import yaml  # noqa: E402
import main as nhk  # noqa: E402

JST = timezone(timedelta(hours=9))
NOW = datetime.now(JST)
REAL_FETCH = nhk.fetch
JA = json.loads((PROGRAMS / "_lang" / "ja.json").read_text(encoding="utf-8"))
EN = json.loads((PROGRAMS / "_lang" / "en.json").read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
#  モック
# ---------------------------------------------------------------------------

class FakeWeb:
    def __init__(self, routes: dict):
        self.routes = routes
        self.calls = []

    def __call__(self, url: str) -> bytes:
        self.calls.append(url)
        value = self.routes.get(url)
        if value is None:
            raise URLError("no route: " + url)
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, bytes) else value.encode("utf-8")


def with_web(routes: dict) -> FakeWeb:
    web = FakeWeb(routes)
    nhk.fetch = web
    return web


def _ms(dt) -> str:
    return str(int(dt.timestamp() * 1000))


def en_all_json(newest) -> str:
    return json.dumps({"data": [
        {"title": "Older story", "page_url": "/nhkworld/news/20260910de00001/",
         "updated_at": _ms(newest - timedelta(hours=5)), "created_at": "", "public_at": "",
         "categories": {"name": "WORLD"}, "description": "short"},
        {"title": "Newest story", "page_url": "/nhkworld/news/20260911de00002/",
         "updated_at": _ms(newest), "created_at": "", "public_at": "",
         "categories": {"name": "JAPAN"}, "description": "x" * 1000},
        {"title": "", "page_url": "/nhkworld/news/20260911de00003/", "updated_at": _ms(newest)},
    ]})


def ja_rss(newest) -> str:
    rows = [
        ("古い話題", "https://news.web.nhk/newsweb/na/nd-20260910de00001", newest - timedelta(days=1), "要約1"),
        ("新しい話題", "https://news.web.nhk/newsweb/na/nd-20260911de00002", newest, "要約2"),
        ("", "https://news.web.nhk/newsweb/na/nd-20260911de00003", newest, "題なし"),
    ]
    body = "".join(
        f"<item><title>{title}</title><link>{link}</link><description>{desc}</description>"
        f"<pubDate>{pub.strftime('%a, %d %b %Y %H:%M:%S +0900')}</pubDate></item>"
        for title, link, pub, desc in rows
    )
    return f'<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>NHK</title>{body}</channel></rss>'


def check(cond, label):
    if not cond:
        raise AssertionError(label)


# ---------------------------------------------------------------------------
#  静的な検査
# ---------------------------------------------------------------------------

def test_01_manifest_args_match_main():
    manifest = yaml.safe_load((APP / "manifest.yaml").read_text(encoding="utf-8"))
    declared = {a["name"] for a in manifest["args"]}
    used = set(re.findall(r'args\.get\("(\w+)"', (APP / "main.py").read_text(encoding="utf-8")))
    check(used <= declared, f"manifest に宣言漏れ: {used - declared}")
    check(declared <= used, f"manifest にだけある引数: {declared - used}")


def test_02_i18n_keys_exist():
    src = (APP / "main.py").read_text(encoding="utf-8")
    keys = set(re.findall(r'(?:\bt|_error)\(\s*"(nhk_news_\w+)"', src))
    keys |= set(re.findall(r"\{\{t:(nhk_news_\w+)\}\}", (APP / "manifest.yaml").read_text(encoding="utf-8")))
    check(len(keys) > 15, f"キーの拾い出しが少なすぎる: {sorted(keys)}")
    for key in sorted(keys):
        check(key in JA, f"ja.json に無い: {key}")
        check(key in EN, f"en.json に無い: {key}")


def test_03_no_pressure_words():
    ng_ja = ["制限", "上限", "超過", "負荷", "料金", "無駄", "危険", "BAN", "控えて", "注意して", "不正", "忘れ", "分かりません"]
    ng_en = ["limit", "exceed", "invalid", "too many", "quota", "ban ", "careful"]
    for key, value in JA.items():
        if key.startswith("nhk_news_"):
            for word in ng_ja:
                check(word not in value, f"{key} に「{word}」")
    for key, value in EN.items():
        if key.startswith("nhk_news_"):
            for word in ng_en:
                check(word not in value.lower(), f"{key} に '{word}'")


# ---------------------------------------------------------------------------
#  見出し
# ---------------------------------------------------------------------------

def test_10_en_headlines():
    with_web({nhk.EN_LIST_URL: en_all_json(NOW)})
    r = nhk.run({})
    check(r["status"] == "success", r)
    arts = r["data"]["articles"]
    check([a["title"] for a in arts] == ["Newest story", "Older story"], arts)
    check(arts[0]["url"] == nhk.EN_BASE + "/nhkworld/news/20260911de00002/", arts[0]["url"])
    check(arts[0]["category"] == "JAPAN", arts[0])
    check(arts[0]["date"].endswith("+09:00"), arts[0]["date"])
    check(len(arts[0]["summary"]) == nhk.SUMMARY_MAX + 1 and arts[0]["summary"].endswith("…"), "要約が丸められていない")
    check(arts[0]["url"] in r["message"], "記事の開き方の例に最新記事の url が無い")
    check('"lang": "ja"' in r["message"], "日本語版への案内が無い")
    check("のまま" not in r["message"], "新しいのに止まっている扱いになった")


def test_11_count():
    with_web({nhk.EN_LIST_URL: en_all_json(NOW)})
    check(len(nhk.run({"count": 1})["data"]["articles"]) == 1, "count=1")
    check(len(nhk.run({"count": 0})["data"]["articles"]) == 1, "count=0 は1件に丸める")
    check(len(nhk.run({"count": "abc"})["data"]["articles"]) == 2, "数でない count は既定値")


def test_12_stale_note():
    with_web({nhk.EN_LIST_URL: en_all_json(NOW - timedelta(days=8))})
    r = nhk.run({})
    stale_day = (NOW - timedelta(days=8)).strftime("%Y-%m-%d")
    check(stale_day in r["message"] and "ご主人様" in r["message"], r["message"])


def test_13_ja_headlines_genre():
    web = with_web({nhk.JA_RSS_URL.format(n=5): ja_rss(NOW)})
    r = nhk.run({"lang": "ja", "genre": "business"})
    check(r["status"] == "success", r)
    check(web.calls == [nhk.JA_RSS_URL.format(n=5)], web.calls)
    arts = r["data"]["articles"]
    check([a["title"] for a in arts] == ["新しい話題", "古い話題"], arts)
    check(arts[0]["date"].endswith("+09:00") and arts[0]["summary"] == "要約2", arts[0])
    check('"genre": "society"' in r["message"], "分野の切り替え例が無い")


def test_14_ja_default_genre_is_top():
    web = with_web({nhk.JA_RSS_URL.format(n=0): ja_rss(NOW)})
    check(nhk.run({"lang": "JA"})["status"] == "success", "大文字の JA")
    check(web.calls == [nhk.JA_RSS_URL.format(n=0)], web.calls)


def test_15_unknown_genre_and_lang():
    web = with_web({})
    r = nhk.run({"lang": "ja", "genre": "weather"})
    check(r["status"] == "error" and "society" in r["message"] and "weather" in r["message"], r)
    r = nhk.run({"lang": "fr"})
    check(r["status"] == "error" and '"lang": "ja"' in r["message"], r)
    check(web.calls == [], "不明な lang / genre で通信した")


def test_16_genre_with_en_adds_note():
    with_web({nhk.EN_LIST_URL: en_all_json(NOW)})
    r = nhk.run({"genre": "society"})
    check(r["status"] == "success" and JA["nhk_news_genre_en_note"] in r["message"], r["message"])


def test_17_empty_list():
    with_web({nhk.EN_LIST_URL: json.dumps({"data": []})})
    r = nhk.run({})
    check(r["status"] == "success" and r["data"]["articles"] == [] and r["message"] == JA["nhk_news_empty"], r)


# ---------------------------------------------------------------------------
#  記事
# ---------------------------------------------------------------------------

def test_20_ja_article_summary():
    url = "https://news.web.nhk/newsweb/na/nd-20260911de49824"
    api = nhk.JA_ARTICLE_JSON_URL.format(area="na", article_id="nd-20260911de49824")
    web = with_web({api: json.dumps({
        "name": "中部電力 会見へ", "abstract": "冒頭の文。\n\n\n\n続きの文",
        "datePublished": "2026-09-12T06:09:00+09:00", "genre": ["経済"], "canonical": url,
    }, ensure_ascii=False)})
    r = nhk.run({"url": url, "lang": "en"})  # url があれば lang は見ない
    check(web.calls == [api], web.calls)
    check(r["status"] == "success", r)
    d = r["data"]
    check(d["summary"] == "冒頭の文。\n\n続きの文" and "body" not in d, d)
    check(d["title"] == "中部電力 会見へ" and d["genre"] == ["経済"], d)
    check(JA["nhk_news_ja_abstract_note"] in r["message"], "要約までである旨の案内が無い")


def test_21_ja_article_bad_path():
    web = with_web({})
    r = nhk.run({"url": "https://news.web.nhk/newsweb/"})
    check(r["status"] == "error" and '"lang": "ja"' in r["message"], r)
    check(web.calls == [], web.calls)


def test_22_en_article_body():
    url = "https://www3.nhk.or.jp/nhkworld/news/20260911de00002/"
    with_web({url: "<html><head><title>T | NHK</title></head><body><header>menu</header>"
                   "<main><h1>Head</h1><p>Para one.</p><script>var x=1;</script><p>Para two.</p></main>"
                   "<footer>foot</footer></body></html>"})
    r = nhk.run({"url": url})
    body = r["data"]["body"]
    check(r["status"] == "success" and "Para one." in body and "Para two." in body, r)
    check("menu" not in body and "var x" not in body and "foot" not in body, body)


def test_23_domain_rejected():
    web = with_web({})
    r = nhk.run({"url": "https://example.com/a"})
    check(r["status"] == "error" and nhk.EN_HOST in r["message"] and nhk.JA_HOST in r["message"], r)
    check(web.calls == [], web.calls)


def test_24_network_and_parse_errors():
    with_web({nhk.EN_LIST_URL: URLError("down")})
    r = nhk.run({})
    check(r["status"] == "error" and "あなたのせいではありません" in r["message"], r)
    with_web({nhk.EN_LIST_URL: b"<html>not json"})
    r = nhk.run({})
    check(r["status"] == "error" and r["message"].startswith("NHK から届いたデータ"), r)
    with_web({nhk.JA_RSS_URL.format(n=0): b"<rss><channel><item>"})
    r = nhk.run({"lang": "ja"})
    check(r["status"] == "error" and r["message"].startswith("NHK から届いたデータ"), r)
    with_web({nhk.EN_LIST_URL: TimeoutError("timed out")})
    check(nhk.run({})["message"].startswith("NHK のサイトから"), "タイムアウトは通信の失敗として案内する")


# ---------------------------------------------------------------------------
#  subprocess 経路
# ---------------------------------------------------------------------------

def test_30_subprocess_path():
    for lang, expect in (("ja", "版は用意していませんでした"), ("en", "doesn't have")):
        env = os.environ.copy()
        env.update({"CG_LANG": lang, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(PROGRAMS)})
        proc = subprocess.run(
            [sys.executable, str(APP / "main.py")],
            input=json.dumps({"lang": "fr"}), capture_output=True, text=True, encoding="utf-8",
            timeout=30, cwd=tempfile.gettempdir(), env=env,
        )
        check(proc.returncode == 0, proc.stderr)
        r = json.loads(proc.stdout)
        check(r["status"] == "error" and expect in r["message"], r)


# ---------------------------------------------------------------------------

def main() -> int:
    tests = [(name, fn) for name, fn in sorted(globals().items()) if name.startswith("test_") and callable(fn)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception as e:
            failed += 1
            print(f"FAIL {name}: {type(e).__name__}: {e}")
        finally:
            nhk.fetch = REAL_FETCH
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
