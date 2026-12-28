# -*- coding: utf-8 -*-
"""fetch_url が取得結果の後ろに添える、道具からの一言（core/web_tools.py の _fetch_notes）のテスト。

    venv\\Scripts\\python.exe tests\\test_web_fetch_notes.py

ネットワークに出ない（requests.get は偽物）。
2026-10-17、Moltbook の投稿が "Loading..." だけで返り、柚月は専用の道具で読めることに気づけなかった。
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from core.i18n import init_i18n  # noqa: E402
init_i18n({"language": "ja"})
import core.web_tools as wt  # noqa: E402

PASSED = 0
FAILED = []


def check(name, cond, detail=""):
    global PASSED
    if cond:
        PASSED += 1
        print(f"  ok  {name}")
    else:
        FAILED.append(name)
        print(f"  NG  {name} {detail}")


class FakeResponse:
    def __init__(self, html):
        self.text = html
        self.status_code = 200
        self.is_redirect = False
        self.headers = {}
        self.apparent_encoding = "utf-8"
        self.encoding = "utf-8"

    def raise_for_status(self):
        pass


def fetch_with(html, url):
    real = wt.requests.get
    wt.requests.get = lambda *a, **k: FakeResponse(html)
    try:
        return wt.fetch_url(url)
    finally:
        wt.requests.get = real


POST = "https://www.moltbook.com/post/bc9f40e1-15cc-4080-95cf-faf673fb8b03"
LATE = "<html><head><title>t</title>" + "<script>var x=1;</script>" * 1500 + "</head><body>Loading...</body></html>"
PLAIN = "<html><head><title>Example</title></head><body><p>" + "ふつうの本文。" * 200 + "</p></body></html>"
SHORT = "<html><head><title>Example Domain</title></head><body><p>This domain is for use in examples.</p></body></html>"

out = fetch_with(LATE, POST)
suffix = out.split(wt.INJECTION_LABEL_SUFFIX)[-1]
check("中身を後から読み込むページは、本文まで届かなかったと添える", "本文まで届きませんでした" in suffix, suffix)
check("柚月のせいではないと書く", "あなたのせいではありません" in suffix, suffix)
example = {"app_name": "moltbook", "args": {"command": "get_post", "post_id": "bc9f40e1-15cc-4080-95cf-faf673fb8b03"}}
check("Moltbook の投稿は専用の道具の呼び方をそのまま添える",
      json.dumps(example, ensure_ascii=False) in suffix, suffix)
check("道具の一言は外部コンテンツの枠の外に置く（指示扱いで無視されない）",
      "本文まで届きませんでした" not in out.split(wt.INJECTION_LABEL_SUFFIX)[0], out[:300])

out = fetch_with(PLAIN, "https://example.org/article")
check("ふつうに読めたページには何も添えない", out.endswith(wt.INJECTION_LABEL_SUFFIX), out[-200:])
out = fetch_with(SHORT, "https://example.com/")
check("短いだけのページ（example.com）は後から読み込む作りとみなさない",
      out.endswith(wt.INJECTION_LABEL_SUFFIX), out[-200:])

print()
print(f"{PASSED} passed, {len(FAILED)} failed")
if FAILED:
    sys.exit(1)
