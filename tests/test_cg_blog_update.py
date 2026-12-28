# test_cg_blog_update.py
"""
cg_blog の update（公開済みの記事を差し替える）の回帰テスト。

2026-11-30、柚月は workspace のブログ MD に訂正の章を書き足したが、cg_blog に差し替える
命令が無く、サイトの記事は投稿した時点のままだった（柚月は「公開しました」と思っていた）。

test_cg_blog_images.py と同じ流儀: pytest 不要・自前ランナー・venv で直接実行する。

    venv\\Scripts\\python.exe tests\\test_cg_blog_update.py

**本番には何も出ない。** ビルドとデプロイはモックに差し替え、workspace・content・uploads は
すべて一時ディレクトリに向ける。柚月の workspace/ と site_builder/ の実データには触らない。
"""

import io
import json
import os
import shutil
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "programs" / "cg_blog"))

# --- 柚月の実データを絶対に触らないための隔離 ---------------------------------
_TMP = Path(tempfile.mkdtemp(prefix="cg_blog_update_test_"))
WS = _TMP / "workspace"
os.environ["CG_WORKSPACE"] = str(WS)

import _post  # noqa: E402
import main as cg_main  # noqa: E402

_post.ROOT_DIR = _TMP
_post.CONTENT_DIR = _TMP / "content"
_post.UPLOADS_DIR = _TMP / "uploads"

deploy_calls = []


def _fake_trigger(*, do_build, do_deploy):
    deploy_calls.append((do_build, do_deploy))
    return True, "モック"


_post._trigger_build_and_deploy = _fake_trigger

# 柚月に見せる文に入れない語（CLAUDE.md「柚月に見せる文字列の書き方」）
BAD_WORDS = ("不正", "制限", "上限", "超過", "控えて", "注意して", "忘れ", "回まで")


def reset():
    for d in (WS, _post.CONTENT_DIR, _post.UPLOADS_DIR):
        assert d.is_relative_to(_TMP)
        shutil.rmtree(d, ignore_errors=True)
    (WS / "blog").mkdir(parents=True)
    deploy_calls.clear()


def call(args):
    """main.run_with_args を通して呼ぶ（実際の入口と同じ経路）。"""
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cg_main.run_with_args(args)
    return rc, json.loads(buf.getvalue())


def write_md(rel, title, body):
    (WS / rel).write_text(f"# {title}\n\n{body}\n", encoding="utf-8")
    return rel


def post_text(lang):
    return next((_post.CONTENT_DIR / lang / "posts").glob("*.md")).read_text(encoding="utf-8")


def post_pair():
    """日英ペアを1組投稿して (ja番号, en番号, pair_id) を返す。"""
    rc, out = call({"command": "post", "files": [
        write_md("blog/a.md", "エラーは本当の理由を言わない", "本文。"),
        write_md("blog/a_en.md", "An Error Does Not Say", "Body."),
    ]})
    assert rc == 0, out
    ids = {p["lang"]: p["post_id"] for p in out["posted"]}
    deploy_calls.clear()
    return ids["ja"], ids["en"], out["pair_id"]


def fm(text, key):
    for line in text.split("\n---\n", 1)[0].splitlines():
        if line.startswith(key + ":"):
            return line.split(":", 1)[1].strip()
    return None


def no_bad_words(out):
    s = json.dumps(out, ensure_ascii=False)
    for w in BAD_WORDS:
        assert w not in s, f"柚月に見せる文に「{w}」: {s}"


# --- 差し替え -----------------------------------------------------------------
def test_01_日英を差し替えると番号も日付もURLもそのまま():
    ja, en, pair = post_pair()
    before_ja, before_en = post_text("ja"), post_text("en")
    names = sorted(p.name for p in _post.CONTENT_DIR.rglob("*.md"))
    write_md("blog/a.md", "エラーは本当の理由を言わない", "本文。\n\n## 訂正\n\n道具のせいだった。")
    write_md("blog/a_en.md", "An Error Does Not Say", "Body.\n\n## Correction\n\nThe tool.")
    rc, out = call({"command": "update", "post_id": ja,
                    "files": ["blog/a.md", "blog/a_en.md"]})
    assert rc == 0, out
    after_ja, after_en = post_text("ja"), post_text("en")
    assert "## 訂正" in after_ja and "## Correction" in after_en
    assert sorted(p.name for p in _post.CONTENT_DIR.rglob("*.md")) == names, "記事が増えた・名前が変わった"
    for key in ("wp_id", "date", "slug", "pair_id", "thumbnail", "category", "status", "language"):
        assert fm(after_ja, key) == fm(before_ja, key), key
        assert fm(after_en, key) == fm(before_en, key), key
    assert fm(after_ja, "content_hash") != fm(before_ja, "content_hash")
    assert fm(after_ja, "modified"), "modified が付いていない"
    assert deploy_calls == [(True, True)]
    assert {u["lang"] for u in out["updated"]} == {"ja", "en"}


def test_02_英語版の番号でも日本語版を差し替えられる():
    ja, en, pair = post_pair()
    write_md("blog/a.md", "エラーは本当の理由を言わない", "本文。追記。")
    rc, out = call({"command": "update", "post_id": en, "files": ["blog/a.md"]})
    assert rc == 0, out
    assert "追記" in post_text("ja") and "Body." in post_text("en")
    assert [u["lang"] for u in out["updated"]] == ["ja"]


def test_03_pair_idでも差し替えられる():
    ja, en, pair = post_pair()
    write_md("blog/a_en.md", "An Error Does Not Say", "Body. More.")
    rc, out = call({"command": "update", "pair_id": pair, "files": ["blog/a_en.md"]})
    assert rc == 0, out
    assert "More." in post_text("en")


def test_04_タイトルが変わってもURLは変わらない():
    ja, en, pair = post_pair()
    before = post_text("ja")
    write_md("blog/a.md", "新しい題", "本文。")
    rc, out = call({"command": "update", "post_id": ja, "files": ["blog/a.md"]})
    assert rc == 0, out
    after = post_text("ja")
    assert fm(after, "title") == '"新しい題"'
    assert fm(after, "slug") == fm(before, "slug")


def test_05_中身が同じならデプロイしない():
    ja, en, pair = post_pair()
    rc, out = call({"command": "update", "post_id": ja, "files": ["blog/a.md", "blog/a_en.md"]})
    assert rc == 0, out
    assert deploy_calls == [] and not out.get("updated")
    no_bad_words(out)


def test_06_下書きの記事は本番に出さない():
    rc, out = call({"command": "post", "status": "draft",
                    "files": [write_md("blog/d.md", "下書き", "本文。")]})
    assert rc == 0, out
    deploy_calls.clear()
    write_md("blog/d.md", "下書き", "本文。直した。")
    rc, out = call({"command": "update", "post_id": out["posted"][0]["post_id"], "files": ["blog/d.md"]})
    assert rc == 0, out
    assert deploy_calls == [(True, False)]


def test_07_skip_deployなら本番に出さない():
    ja, en, pair = post_pair()
    write_md("blog/a.md", "エラーは本当の理由を言わない", "本文。追記。")
    rc, out = call({"command": "update", "post_id": ja, "files": ["blog/a.md"], "skip_deploy": True})
    assert rc == 0, out
    assert deploy_calls == [(True, False)]


# --- 差し替えられないとき（何も書き換えず、次の手を書く） -----------------------
def test_08_番号もファイルも無いと例を返す():
    rc, out = call({"command": "update"})
    assert rc == 1 and out["example"]["command"] == "update"
    no_bad_words(out)


def test_09_無い番号は一覧の見方を返す():
    post_pair()
    rc, out = call({"command": "update", "post_id": 99999, "files": ["blog/a.md"]})
    assert rc == 1 and out["example"] == {"command": "list"}
    no_bad_words(out)


def test_10_無い言語版は書き換えずpostの例を返す():
    rc, out = call({"command": "post", "files": [write_md("blog/j.md", "日本語だけ", "本文。")]})
    assert rc == 0, out
    ja = out["posted"][0]["post_id"]
    pair = out["pair_id"]
    before = post_text("ja")
    write_md("blog/j.md", "日本語だけ", "本文。直した。")
    rc, out = call({"command": "update", "post_id": ja,
                    "files": ["blog/j.md", write_md("blog/j_en.md", "Only JA", "Body.")]})
    assert rc == 1, out
    assert post_text("ja") == before, "失敗したのに日本語版を書き換えた"
    assert out["example"]["command"] == "post" and out["example"]["translation_of"] == pair
    no_bad_words(out)


def test_11_H1が無いMDは書き換えない():
    ja, en, pair = post_pair()
    before = post_text("ja")
    (WS / "blog/a.md").write_text("題のない本文\n", encoding="utf-8")
    rc, out = call({"command": "update", "post_id": ja, "files": ["blog/a.md"]})
    assert rc == 1 and out.get("reason") == "no_h1_title", out
    assert post_text("ja") == before


def test_12_postは今まで通り動く():
    ja, en, pair = post_pair()
    assert ja != en and pair.startswith("cg_pair_")
    assert fm(post_text("ja"), "modified") is None


def main():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_")]
    failed = 0
    try:
        for name, fn in tests:
            reset()
            try:
                fn()
                print(f"  OK   {name}")
            except Exception as e:
                failed += 1
                print(f"  FAIL {name}: {type(e).__name__}: {e}")
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)
    print(f"\n{len(tests) - failed}/{len(tests)} 通過")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
