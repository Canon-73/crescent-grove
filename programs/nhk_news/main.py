"""
nhk_news v4 - NHK ニュース取得サテライト（英語: NHK WORLD-JAPAN / 日本語: NHK ONE ニュース）

モード1（見出し一覧）: url なし
  - lang="en"（既定）: NHK WORLD の data/news/all.json から最新見出し
  - lang="ja": NHK ONE ニュースの分野別 RSS から最新見出し（genre で分野を選ぶ）
モード2（記事）: url 指定
  - www3.nhk.or.jp: 記事ページから本文テキストを抽出する
  - news.web.nhk: 公開 JSON から冒頭の要約を返す

取得先の移り変わり（2026-09-12 調査）:
  - NHK WORLD は /nhkworld/en/news/ → /nhkworld/news/ へ移転。旧 sitemap-news.xml と
    data/en/news/all.json は 2026-09-05 で更新が止まり、1週間同じ見出しを返し続けていた。
    旧 URL の記事ページ自体はまだ開ける。
  - 旧日本語 RSS（www3.nhk.or.jp/rss/news/）は 2026-08-08 で停止。現行は news.web.nhk の RSS。
  - 日本語記事の本文は api.web.nhk/r8/l/...（認証トークン必須）にしか無く、記事 HTML にも
    冒頭の要約しか入っていない。認証を越えることはしないので、日本語版は要約までにしている。
"""
import json
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.error import URLError, HTTPError
from urllib.parse import urlparse
from urllib.request import urlopen, Request

from _i18n import t

USER_AGENT = "CrescentGrove-NHKNews/4.0"
DEFAULT_COUNT = 15
MAX_COUNT = 50  # 柚月には見せない。巨大な応答でコンテキストを圧迫しないよう道具側で黙って丸める
SUMMARY_MAX = 300
# 一番新しい見出しがこれより古ければ取得先が止まっている疑い（今回の移転は1週間気付けなかった）
STALE_DAYS = 3

JST = timezone(timedelta(hours=9))
_EPOCH = datetime(1970, 1, 1, tzinfo=JST)

EN_HOST = "www3.nhk.or.jp"
EN_BASE = "https://www3.nhk.or.jp"
EN_LIST_URL = EN_BASE + "/nhkworld/data/news/all.json"

JA_HOST = "news.web.nhk"
JA_RSS_URL = "https://news.web.nhk/n-data/conf/na/rss/cat{n}.xml"
# 記事ページ自身が読み込む公開 JSON（t = 要約版）。本文入りの l 版は認証が要る
JA_ARTICLE_JSON_URL = "https://api.web.nhk/r8/t/newsarticle/{area}/{article_id}.json"
JA_GENRES = {
    "top": 0,            # 主要
    "society": 1,        # 社会
    "life": 2,           # 暮らし
    "science": 3,        # 科学・文化
    "politics": 4,       # 政治
    "business": 5,       # 経済
    "international": 6,  # 国際
    "sports": 7,         # スポーツ
}
DEFAULT_GENRE = "top"


# ---------------------------------------------------------------------------
#  共通
# ---------------------------------------------------------------------------

def fetch(url: str) -> bytes:
    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=20) as resp:
        return resp.read()


def _clip(text, limit: int = SUMMARY_MAX) -> str:
    text = re.sub(r"\n{3,}", "\n\n", (text or "").strip())
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def _from_ms(value):
    try:
        return datetime.fromtimestamp(int(value) / 1000, JST)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _from_rfc822(value):
    try:
        return parsedate_to_datetime(value).astimezone(JST)
    except (TypeError, ValueError, IndexError):
        return None


def _iso(dt) -> str:
    return dt.isoformat(timespec="minutes") if dt else ""


def _error(key: str, data=None, **kwargs) -> dict:
    return {"status": "error", "message": t(key, **kwargs), "data": data or {}}


# ---------------------------------------------------------------------------
#  モード1: 見出し一覧
# ---------------------------------------------------------------------------

def _finish_headlines(items: list, count: int, hint: str) -> dict:
    """(datetime, article) の組を新しい順に並べて count 件にし、応答を組み立てる。"""
    items.sort(key=lambda x: x[0] or _EPOCH, reverse=True)
    top = items[:count]
    articles = [a for _, a in top]

    if not articles:
        return {"status": "success", "message": t("nhk_news_empty"), "data": {"articles": []}}

    message = t("nhk_news_headlines_ok", count=len(articles))
    newest = top[0][0]
    if newest and datetime.now(JST) - newest > timedelta(days=STALE_DAYS):
        message += " " + t("nhk_news_stale_note", date=newest.strftime("%Y-%m-%d"))
    message += " " + hint

    return {"status": "success", "message": message, "data": {"articles": articles}}


def get_headlines_en(count: int) -> dict:
    payload = json.loads(fetch(EN_LIST_URL))
    items = []
    for entry in payload.get("data") or []:
        title = (entry.get("title") or "").strip()
        page_url = (entry.get("page_url") or "").strip()
        if not title or not page_url:
            continue
        # public_at / created_at は全件空で、埋まっているのは updated_at だけ（2026-09-12 時点）
        dt = _from_ms(entry.get("updated_at"))
        categories = entry.get("categories")
        category = categories.get("name", "") if isinstance(categories, dict) else ""
        items.append((dt, {
            "title": title,
            "url": EN_BASE + page_url,
            "date": _iso(dt),
            "category": category,
            "summary": _clip(entry.get("description")),
        }))

    example = items and max(items, key=lambda x: x[0] or _EPOCH)[1]["url"]
    return _finish_headlines(items, count, t("nhk_news_hint_en", example=example or ""))


def get_headlines_ja(count: int, genre: str) -> dict:
    root = ET.fromstring(fetch(JA_RSS_URL.format(n=JA_GENRES[genre])))
    items = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        if not title or not link:
            continue
        dt = _from_rfc822(item.findtext("pubDate"))
        items.append((dt, {
            "title": title,
            "url": link,
            "date": _iso(dt),
            "summary": _clip(item.findtext("description")),
        }))

    return _finish_headlines(items, count, t("nhk_news_hint_ja", genres=" / ".join(JA_GENRES)))


# ---------------------------------------------------------------------------
#  モード2: 記事
# ---------------------------------------------------------------------------

class ArticleExtractor(HTMLParser):
    """NHK World 記事ページから本文テキストを抽出する簡易パーサー"""

    # NHK World の記事は <article> 内、または <main> 内に本文がある
    CONTENT_TAGS = {"article", "main"}
    SKIP_TAGS = {"script", "style", "nav", "header", "footer", "aside", "figure", "figcaption", "button", "form"}

    def __init__(self):
        super().__init__()
        self.in_content = False
        self.in_skip = 0
        self.depth = 0
        self.content_depth = 0
        self.texts = []
        self.title = ""
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()

        if tag == "title":
            self.in_title = True
            return

        if tag in self.SKIP_TAGS:
            self.in_skip += 1
            return

        if tag in self.CONTENT_TAGS:
            self.in_content = True
            self.content_depth = self.depth

        if self.in_content:
            self.depth += 1
            # 段落やヘッダーの前に改行を入れる
            if tag in ("p", "h1", "h2", "h3", "h4", "h5", "h6", "br", "li"):
                self.texts.append("\n")

    def handle_endtag(self, tag):
        tag = tag.lower()

        if tag == "title":
            self.in_title = False
            return

        if tag in self.SKIP_TAGS:
            self.in_skip = max(0, self.in_skip - 1)
            return

        if self.in_content:
            self.depth -= 1
            if tag in self.CONTENT_TAGS and self.depth <= self.content_depth:
                self.in_content = False

    def handle_data(self, data):
        if self.in_title and not self.title:
            self.title = data.strip()

        if self.in_content and self.in_skip == 0:
            text = data.strip()
            if text:
                self.texts.append(text)

    def get_article(self) -> tuple:
        body = "\n".join(self.texts)
        # 連続する空行を整理
        body = re.sub(r"\n{3,}", "\n\n", body)
        return self.title, body.strip()


def get_article_en(url: str) -> dict:
    html_str = fetch(url).decode("utf-8", errors="replace")

    parser = ArticleExtractor()
    parser.feed(html_str)
    title, body = parser.get_article()

    if not body:
        return _error("nhk_news_err_no_body", {"url": url})

    return {
        "status": "success",
        "message": t("nhk_news_article_ok", title=title),
        "data": {"url": url, "title": title, "body": body},
    }


def get_article_ja(url: str, path: str) -> dict:
    # 記事 URL は https://news.web.nhk/newsweb/na/nd-20260911de49824 の形
    m = re.match(r"^/newsweb/([a-z]+)/([a-z]+-[0-9a-z]+)/?$", path)
    if not m:
        return _error("nhk_news_err_ja_url", {"url": url})

    data = json.loads(fetch(JA_ARTICLE_JSON_URL.format(area=m.group(1), article_id=m.group(2))))
    title = data.get("name") or data.get("headline") or ""
    title = title.strip() if isinstance(title, str) else ""
    summary = re.sub(r"\n{3,}", "\n\n", (data.get("abstract") or data.get("description") or "").strip())
    if not summary:
        return _error("nhk_news_err_no_body", {"url": url})

    return {
        "status": "success",
        "message": t("nhk_news_article_ja_ok", title=title) + " " + t("nhk_news_ja_abstract_note"),
        "data": {
            "url": data.get("canonical") or url,
            "title": title,
            "date": data.get("datePublished", ""),
            "genre": data.get("genre") or [],
            "summary": summary,
        },
    }


def get_article(url: str) -> dict:
    parsed = urlparse(url)
    host = parsed.hostname or ""
    if host == EN_HOST:
        return get_article_en(url)
    if host == JA_HOST:
        return get_article_ja(url, parsed.path)
    return _error("nhk_news_err_domain", hostname=host or url, allowed=f"{EN_HOST} / {JA_HOST}")


# ---------------------------------------------------------------------------
#  メイン
# ---------------------------------------------------------------------------

def run(args: dict) -> dict:
    url = str(args.get("url") or "").strip()
    lang = str(args.get("lang") or "en").strip().lower()
    genre_arg = str(args.get("genre") or "").strip().lower()
    try:
        count = max(1, min(int(args.get("count", DEFAULT_COUNT)), MAX_COUNT))
    except (TypeError, ValueError):
        count = DEFAULT_COUNT

    try:
        if url:
            print(f"[nhk_news] Fetching article: {url}", file=sys.stderr)
            return get_article(url)

        if lang == "ja":
            genre = genre_arg or DEFAULT_GENRE
            if genre not in JA_GENRES:
                return _error("nhk_news_err_genre", genre=genre, genres=" / ".join(JA_GENRES))
            print(f"[nhk_news] Fetching ja headlines (genre={genre}, count={count})", file=sys.stderr)
            return get_headlines_ja(count, genre)

        if lang != "en":
            return _error("nhk_news_err_lang", lang=lang)

        print(f"[nhk_news] Fetching en headlines (count={count})", file=sys.stderr)
        result = get_headlines_en(count)
        if genre_arg and result["status"] == "success":
            result["message"] += " " + t("nhk_news_genre_en_note")
        return result

    except (URLError, TimeoutError, ConnectionError) as e:
        return _error("nhk_news_err_http", e=e)
    except (ET.ParseError, json.JSONDecodeError) as e:
        return _error("nhk_news_err_parse", e=e)
    except Exception as e:
        return _error("nhk_news_err_unexpected", e=f"{type(e).__name__}: {e}")


def main():
    try:
        args = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError:
        args = {}
    if not isinstance(args, dict):
        args = {}
    print(json.dumps(run(args), ensure_ascii=False))


if __name__ == "__main__":
    main()
