# test_cg_blog_images.py
"""
cg_blog の「本文に画像を貼る」機能の回帰テスト。

test_openbotcity.py と同じ流儀: pytest 不要・自前ランナー・venv で直接実行する。

    venv\\Scripts\\python.exe tests\\test_cg_blog_images.py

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

# cp932 コンソールでも日本語・記号が化けないよう stdout を UTF-8 に固定する
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "programs" / "cg_blog"))
sys.path.insert(0, str(PROJECT_ROOT / "programs" / "site_builder"))

# --- 柚月の実データを絶対に触らないための隔離 ---------------------------------
_TMP = Path(tempfile.mkdtemp(prefix="cg_blog_test_"))
WS = _TMP / "workspace"
os.environ["CG_WORKSPACE"] = str(WS)

import _post  # noqa: E402
from PIL import Image  # noqa: E402

_post.ROOT_DIR = _TMP
_post.CONTENT_DIR = _TMP / "content"
_post.UPLOADS_DIR = _TMP / "uploads"

deploy_calls = []


def _fake_trigger(*, do_build, do_deploy):
    deploy_calls.append((do_build, do_deploy))
    return True, "モック"


_post._trigger_build_and_deploy = _fake_trigger


def reset():
    """テストごとに一時領域だけを作り直す（_TMP の外には触らない）。"""
    for d in (WS, _post.CONTENT_DIR, _post.UPLOADS_DIR):
        assert d.is_relative_to(_TMP)
        shutil.rmtree(d, ignore_errors=True)
    (WS / "blog").mkdir(parents=True)
    (WS / "generated").mkdir()
    deploy_calls.clear()


def make_image(rel, size=(40, 30), color=(200, 120, 60), **save_args):
    path = WS / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, **save_args)
    return path


def post(files, **extra):
    """run_create_post を呼び、(終了コード, JSON) を返す。"""
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = _post.run_create_post({"command": "post", "files": files, **extra})
    return rc, json.loads(buf.getvalue())


def write_md(rel, title, body):
    (WS / rel).write_text(f"# {title}\n\n{body}\n", encoding="utf-8")
    return rel


def posted_text(lang):
    return next((_post.CONTENT_DIR / lang / "posts").glob("*.md")).read_text(encoding="utf-8")


def placed_files():
    return sorted(p for p in _post.UPLOADS_DIR.rglob("*") if p.is_file())


# --- 通常の貼り付け -----------------------------------------------------------
def test_01_貼った画像が実URLに置き換わる():
    make_image("generated/a.jpg")
    rc, out = post([write_md("blog/a.md", "題", "前\n\n![朝の川辺](generated/a.jpg)\n\n後")])
    assert rc == 0, out
    url = out["images"][0]
    assert url.startswith("/static/uploads/blog/cg_pair_"), url
    text = posted_text("ja")
    assert f"![朝の川辺]({url})" in text and "generated/a.jpg" not in text
    assert len(placed_files()) == 1
    assert deploy_calls == [(True, True)]


def test_02_記事から見た相対パスでも貼れる():
    make_image("blog/pics/b.png")
    rc, out = post([write_md("blog/b.md", "題", "![絵](pics/b.png)")])
    assert rc == 0, out
    assert out["images"][0].endswith(".png")


def test_03_日英で同じ画像は1つにまとまる():
    make_image("generated/c.jpg")
    rc, out = post([
        write_md("blog/c.md", "題", "![絵](generated/c.jpg)"),
        write_md("blog/c_en.md", "Title", "![art](generated/c.jpg)"),
    ])
    assert rc == 0, out
    assert len(out["images"]) == 1 and len(placed_files()) == 1
    assert out["images"][0] in posted_text("ja") and out["images"][0] in posted_text("en")


def test_04_後から足す翻訳版も同じ置き場を使う():
    make_image("generated/d.jpg")
    _, first = post([write_md("blog/d.md", "題", "![絵](generated/d.jpg)")])
    rc, second = post([write_md("blog/d_en.md", "Title", "![art](generated/d.jpg)")],
                      translation_of=first["pair_id"])
    assert rc == 0, second
    assert first["images"] == second["images"] and len(placed_files()) == 1


def test_05_空白や括弧や日本語の名前でも貼れてURLには出ない():
    make_image("generated/朝 の絵 (1).jpg")
    rc, out = post([write_md("blog/e.md", "題", '![絵](generated/朝 の絵 (1).jpg "タイトル")')])
    assert rc == 0, out
    assert out["images"][0].isascii()
    assert f'![絵]({out["images"][0]} "タイトル")' in posted_text("ja")


def test_06_区切りがバックスラッシュでも絶対パスでも貼れる():
    make_image("generated/f.jpg")
    rc, out = post([write_md("blog/f.md", "題", "![絵](generated\\f.jpg)")])
    assert rc == 0, out
    rc, out = post([write_md("blog/f2.md", "題2", f"![絵]({(WS / 'generated/f.jpg').as_posix()})")])
    assert rc == 0, out


def test_07_imgタグでも貼れる():
    make_image("generated/g.jpg")
    rc, out = post([write_md("blog/g.md", "題", '<img src="generated/g.jpg" width="200">')])
    assert rc == 0, out
    assert f'<img src="{out["images"][0]}" width="200">' in posted_text("ja")


# --- 今までの記事を変えないこと -------------------------------------------------
def test_08_画像の無い記事は何も変わらない():
    body = "[メモ](notes/x.md) と [外](https://example.com)\n\n本文"
    rc, out = post([write_md("blog/h.md", "題", body)])
    assert rc == 0, out
    assert out["images"] == [] and body in posted_text("ja")
    assert not _post.UPLOADS_DIR.exists()


def test_09_コードの中の記法は触らない():
    body = "`![a](missing.png)`\n\n```\n![b](missing.png)\n```\n\n~~~\n![c](missing.png)"
    rc, out = post([write_md("blog/i.md", "題", body)])
    assert rc == 0, out
    assert body in posted_text("ja")


def test_10_外部URLとサイト上の画像は据え置く():
    body = "![x](https://example.com/a.png)\n\n![y](/static/uploads/2026/05/c01.png)"
    rc, out = post([write_md("blog/j.md", "題", body)])
    assert rc == 0, out
    assert body in posted_text("ja")


# --- 失敗したとき -------------------------------------------------------------
def test_11_見つからない画像は投稿せず候補を返す():
    make_image("generated/k.jpg")
    make_image("generated/other.jpg")
    rc, out = post([write_md("blog/k.md", "題", "![絵](k.jpg)")])
    assert rc == 1 and out["reason"] == "image_not_ready"
    assert out["problems"][0]["candidates"] == ["generated/k.jpg"]
    assert "example_md" in out
    assert not (_post.CONTENT_DIR / "ja" / "posts").exists() and deploy_calls == []


def test_12_同じ名前が無ければ新しい画像を候補にする():
    make_image("generated/l.jpg")
    rc, out = post([write_md("blog/l.md", "題", "![絵](nothing.jpg)")])
    assert rc == 1 and out["problems"][0]["candidates"] == ["generated/l.jpg"]


def test_13_読めない形式は投稿しない():
    (WS / "generated/m.jpg").write_text("画像ではない", encoding="utf-8")
    (WS / "generated/m.svg").write_text("<svg></svg>", encoding="utf-8")
    rc, out = post([write_md("blog/m.md", "題", "![a](generated/m.jpg)\n\n![b](generated/m.svg)")])
    assert rc == 1 and len(out["problems"]) == 2
    assert deploy_calls == []


def test_14_日英どちらの問題もまとめて返す():
    rc, out = post([
        write_md("blog/n.md", "題", "![a](a.jpg)"),
        write_md("blog/n_en.md", "Title", "![b](b.jpg)"),
    ])
    assert rc == 1
    assert [p["lang"] for p in out["problems"]] == ["ja", "en"]


def test_15_secretとworkspaceの外は運ばない():
    make_image("secret/s.jpg")
    outside = _TMP / "outside.jpg"
    Image.new("RGB", (4, 4)).save(outside)
    rc, out = post([write_md("blog/o.md", "題", "![a](secret/s.jpg)\n\n![b](../../outside.jpg)\n\n"
                             f"![c]({outside.as_posix()})\n\n![d](SECRET/s.jpg)")])
    assert rc == 1 and len(out["problems"]) == 4, out
    assert "secret" not in json.dumps(out["problems"][0]["candidates"])
    assert not _post.UPLOADS_DIR.exists()


def test_16_書き出しの失敗は記事を残さない():
    make_image("generated/p.jpg")
    original = _post._resize_image

    def _boom(src, dest):
        raise OSError("disk")

    _post._resize_image = _boom
    try:
        rc, out = post([write_md("blog/p.md", "題", "![絵](generated/p.jpg)")])
    finally:
        _post._resize_image = original
    assert rc == 1 and out["reason"] == "image_write_failed"
    assert not (_post.CONTENT_DIR / "ja" / "posts").exists() and deploy_calls == []


# --- 画像の中身 ---------------------------------------------------------------
def test_17_大きい画像は縮み小さい画像は拡大しない():
    make_image("generated/big.jpg", size=(3000, 1500))
    make_image("generated/small.jpg", size=(300, 200))
    rc, out = post([write_md("blog/q.md", "題", "![a](generated/big.jpg)\n\n![b](generated/small.jpg)")])
    assert rc == 0, out
    sizes = sorted(Image.open(p).size for p in placed_files())
    assert sizes == [(300, 200), (1200, 600)]


def test_18_位置情報と制作メモは公開側に残らず向きは保たれる():
    # 撮影位置(GPS)と横向き指定(Orientation=6: 時計回りに90度)を持つ写真
    exif = Image.Exif()
    exif[0x0112] = 6
    exif.get_ifd(0x8825)[2] = (43.0, 46.0, 0.0)
    make_image("generated/photo.jpg", size=(60, 20), exif=exif)
    make_image("generated/photo.webp", size=(60, 20), exif=exif)
    # PNG の文字チャンク（ComfyUI はここにプロンプトを埋める）
    from PIL.PngImagePlugin import PngInfo
    info = PngInfo()
    info.add_text("prompt", "秘密のプロンプト")
    make_image("generated/art.png", exif=exif, pnginfo=info)
    rc, out = post([write_md("blog/r.md", "題",
                             "![a](generated/photo.jpg)\n\n![b](generated/photo.webp)\n\n![c](generated/art.png)")])
    assert rc == 0, out
    assert len(placed_files()) == 3
    for path in placed_files():
        with Image.open(path) as img:
            assert not img.getexif(), (path.suffix, dict(img.getexif()))
            assert "prompt" not in img.info, path.suffix
            if path.suffix != ".png":
                assert img.size == (20, 60), (path.suffix, img.size)
        assert "秘密".encode() not in path.read_bytes()


def test_19_透過PNGとパレットPNGが崩れない():
    rgba = WS / "generated/rgba.png"
    Image.new("RGBA", (2000, 1000), (10, 20, 30, 0)).save(rgba)
    pal = WS / "generated/pal.png"
    Image.new("RGB", (2000, 1000), (10, 200, 30)).convert("P").save(pal)
    rc, out = post([write_md("blog/s.md", "題", "![a](generated/rgba.png)\n\n![b](generated/pal.png)")])
    assert rc == 0, out
    results = [Image.open(p) for p in placed_files()]
    assert all(img.width == 1200 for img in results)
    assert any(img.convert("RGBA").getpixel((5, 5))[3] == 0 for img in results)


def test_20_GIFはそのまま運ぶ():
    frames = [Image.new("P", (20, 20), i) for i in (1, 2, 3)]
    gif = WS / "generated/move.gif"
    frames[0].save(gif, save_all=True, append_images=frames[1:], duration=100)
    rc, out = post([write_md("blog/t.md", "題", "![a](generated/move.gif)")])
    assert rc == 0, out
    assert placed_files()[0].read_bytes() == gif.read_bytes()


# --- 削除 ---------------------------------------------------------------------
def test_21_記事を消すと公開用の画像も消え元の画像は残る():
    src = make_image("generated/u.jpg")
    rc, out = post([write_md("blog/u.md", "題", "![絵](generated/u.jpg)")])
    assert rc == 0, out
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = _post.run_delete({"post_id": out["posted"][0]["post_id"]})
    assert rc == 0, buf.getvalue()
    assert placed_files() == [] and src.exists()


def test_22_別の記事の画像は消さない():
    make_image("generated/v.jpg")
    _, keep = post([write_md("blog/v1.md", "残す", "![絵](generated/v.jpg)")])
    _, drop = post([write_md("blog/v2.md", "消す", "![絵](generated/v.jpg)")])
    with redirect_stdout(io.StringIO()):
        _post.run_delete({"post_id": drop["posted"][0]["post_id"]})
    assert keep["images"][0].rsplit("/", 2)[1] == placed_files()[0].parent.name
    assert len(placed_files()) == 1


def test_23_変な_pair_id_でも置き場の外に出ない():
    d = _post._blog_image_dir("../../etc")
    assert d.parent == _post.UPLOADS_DIR / "blog"


# --- サイトとの接続 -------------------------------------------------------------
def test_24_サイトのMarkdown変換で画像タグになる():
    import _build
    make_image("generated/w.jpg")
    rc, out = post([write_md("blog/w.md", "題", "本文\n\n![朝の川辺](generated/w.jpg)")])
    assert rc == 0, out
    html = _build.md_to_html(posted_text("ja").split("---\n", 2)[2])
    assert f'<img src="{out["images"][0]}" alt="朝の川辺"' in html
    assert _build.md_to_plain_excerpt(posted_text("ja").split("---\n", 2)[2]) == "本文"


def test_25_開発者記事の投稿ツールも同じ処理を使う():
    sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
    import post_dev_article
    src = _TMP / "dev_src.png"
    Image.new("RGB", (2400, 1200)).save(src)
    dest_dir = _TMP / "dev_dest"
    name = post_dev_article._place_asset(src, dest_dir, {})
    assert Image.open(dest_dir / name).width == 1200


def test_26_translation_ofに記事番号を渡しても紐付く():
    # 2026-11-04: 直前に投稿した日本語版の記事番号 1120 を translation_of に渡して断られた
    rc, ja = post({"ja": write_md("blog/j.md", "日本語の題", "本文")})
    assert rc == 0, ja
    wp_id = ja["posted"][0]["post_id"]
    rc, en = post({"en": write_md("blog/e.md", "English title", "body")}, translation_of=wp_id)
    assert rc == 0, en
    assert en["pair_id"] == ja["pair_id"], (en, ja)
    assert "記事番号" in (en.get("note") or ""), en
    # pair_id を渡したときは今までどおり（note は付けない）
    rc, en2 = post({"en": write_md("blog/e2.md", "Another", "body")}, translation_of=ja["pair_id"])
    assert rc == 0 and en2["pair_id"] == ja["pair_id"] and "note" not in en2, en2


def test_27_見つからないtranslation_ofは次の手を書く():
    rc, out = post({"en": write_md("blog/e.md", "T", "b")}, translation_of="cg_pair_nope")
    assert rc == 1 and "pair_with" in out["message"] and "cg_pair_" in out["message"], out
    assert not (_post.CONTENT_DIR / "en" / "posts").exists() and deploy_calls == []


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
