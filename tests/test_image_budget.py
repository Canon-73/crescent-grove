# -*- coding: utf-8 -*-
"""
会話履歴に残す画像の頭の押さえ方（ContextBuilder._limit_recent_images）のテスト。pytest 不要。

背景: 履歴に残った画像は LLM を呼ぶたびに送り直され、DeepSeek のリクエスト本文上限 48MiB に
効く。以前は枚数（keep_recent_images）だけで押さえていたが、2026-09-12 に縮小上限を
1300x1300 相当へ上げたことで1枚が太り、高精細な画像が24枚並ぶと約45MiB に迫ると分かった。
さらに縮小に失敗すると原本がそのまま入る。そこで合計サイズの上限（_IMAGE_BYTES_BUDGET）を足した。

実行: venv\\Scripts\\python.exe tests\\test_image_budget.py
サーバにも柚月の workspace にも触らない（ContextBuilder は __init__ を通さずメモリ上で組む）。
"""
import copy
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

from core.context import ContextBuilder  # noqa: E402

PASSED = 0
FAILED = []


def check(name, cond, detail=""):
    global PASSED
    if cond:
        PASSED += 1
        print(f"  ok   {name}")
    else:
        FAILED.append(name)
        print(f"  FAIL {name} {detail}")


PH = ContextBuilder._IMAGE_PLACEHOLDER


def make_ctx(history, keep=24):
    """__init__（プロンプトファイル読込・MemoryManager 依存）を通さず素の状態を組む。"""
    ctx = ContextBuilder.__new__(ContextBuilder)
    ctx.conversation_history = history
    ctx.keep_recent_images = keep
    return ctx


def img_msg(tag, size):
    """出所の一行＋画像1枚の user メッセージ。data URL の長さ＝size。"""
    head = "data:image/jpeg;base64,"
    url = head + tag * max(0, size - len(head))
    return {"role": "user", "content": [
        {"type": "text", "text": f"[see_image結果] {tag}"},
        {"type": "image_url", "image_url": {"url": url}},
    ]}


def kept_tags(messages):
    """画像が残っているメッセージの tag を古い順に返す。"""
    out = []
    for m in messages:
        c = m.get("content")
        if isinstance(c, list) and any(isinstance(p, dict) and p.get("type") == "image_url" for p in c):
            out.append(c[0]["text"].split()[-1])
    return out


def placeholder_count(messages):
    return sum(1 for m in messages if isinstance(m.get("content"), list)
               for p in m["content"] if isinstance(p, dict) and p.get("text") == PH)


def history(*specs):
    msgs = []
    for tag, size in specs:
        msgs.append(img_msg(tag, size))
        msgs.append({"role": "assistant", "content": f"{tag} を見ました"})
    return msgs


print("[1] 枚数にもサイズにも届かなければ何も変えない")
h = history(("a", 100), ("b", 100), ("c", 100))
ctx = make_ctx(h, keep=24)
out = ctx._limit_recent_images(h, 24, max_bytes=10_000)
check("全部残る", kept_tags(out) == ["a", "b", "c"], str(kept_tags(out)))
check("同じメッセージをそのまま返す（コピーのリスト）", out is not h and all(x is y for x, y in zip(out, h)))

print("[2] 枚数の上限は従来どおり効く")
out = ctx._limit_recent_images(h, 2, max_bytes=10_000)
check("新しい2枚が残る", kept_tags(out) == ["b", "c"], str(kept_tags(out)))
check("落ちた1枚はプレースホルダ", placeholder_count(out) == 1)
out = ctx._limit_recent_images(h, 0, max_bytes=10_000)
check("keep=0 なら全部落ちる", kept_tags(out) == [] and placeholder_count(out) == 3)

print("[3] 合計サイズの上限で古い方から落ちる")
h = history(("a", 400), ("b", 400), ("c", 400), ("d", 400))
out = make_ctx(h)._limit_recent_images(h, 24, max_bytes=1000)
check("1000 に収まる新しい2枚だけ残る", kept_tags(out) == ["c", "d"], str(kept_tags(out)))
check("落ちた2枚はプレースホルダ", placeholder_count(out) == 2)
out = make_ctx(h)._limit_recent_images(h, 24, max_bytes=1200)
check("ちょうど上限と等しい合計は残る", kept_tags(out) == ["b", "c", "d"], str(kept_tags(out)))

print("[4] 境目は1つ（途中の小さい画像を拾い直さない）")
h = history(("tiny", 50), ("big", 900), ("new", 300))
out = make_ctx(h)._limit_recent_images(h, 24, max_bytes=1000)
check("big で境目になり、それより古い tiny も落ちる", kept_tags(out) == ["new"], str(kept_tags(out)))

print("[5] 一番新しい1枚だけで上限を超えるなら、それも落とす（会話は止めない）")
h = history(("old", 100), ("huge", 5000))
out = make_ctx(h)._limit_recent_images(h, 24, max_bytes=1000)
check("画像は1枚も残らない", kept_tags(out) == [], str(kept_tags(out)))
check("本文の出所の一行は残る", "[see_image結果] huge" in str(out))

print("[6] 元の履歴は書き換えない・件数は変えない")
h = history(("a", 400), ("b", 400), ("c", 400))
before = copy.deepcopy(h)
out = make_ctx(h)._limit_recent_images(h, 24, max_bytes=500)
check("元の履歴は同一内容のまま", h == before)
check("件数が同じ", len(out) == len(h))

print("[7] keep が None・負でも合計サイズでは絞る")
h = history(("a", 400), ("b", 400), ("c", 400))
check("None", kept_tags(make_ctx(h)._limit_recent_images(h, None, max_bytes=900)) == ["b", "c"])
check("-1", kept_tags(make_ctx(h)._limit_recent_images(h, -1, max_bytes=900)) == ["b", "c"])
check("None で上限にも届かなければ全部残る",
      kept_tags(make_ctx(h)._limit_recent_images(h, None, max_bytes=10_000)) == ["a", "b", "c"])

print("[8] URL 形式の画像（http）はほぼ場所を取らない")
h = [{"role": "user", "content": [{"type": "text", "text": "[see_image結果] web"},
                                  {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}]}]
h += history(("b", 950))
out = make_ctx(h)._limit_recent_images(h, 24, max_bytes=1000)
check("短い URL 画像と新しい1枚が両方残る", kept_tags(out) == ["web", "b"], str(kept_tags(out)))

print("[9] 送信用（_filter_conversation_history）と保存用（_sanitize_for_save）の両方に効く")
h = history(("a", 400), ("b", 400), ("c", 400))
ctx = make_ctx(h, keep=24)
ctx._IMAGE_BYTES_BUDGET = 900  # インスタンスでだけ小さくする（クラスの値は変えない）
sent = ctx._filter_conversation_history()
check("送信用で古い1枚が落ちる", kept_tags(sent) == ["b", "c"], str(kept_tags(sent)))
saved = ctx._sanitize_for_save(h)
check("保存用でも古い1枚が落ち、文字列に畳まれる",
      isinstance(saved[0]["content"], str) and PH in saved[0]["content"] and kept_tags(saved) == ["b", "c"],
      str(saved[0]["content"])[:80])
check("会話履歴の実体には画像が残る", kept_tags(ctx.conversation_history) == ["a", "b", "c"])

print("[10] 既定の上限は、普段の24枚では効かず、本文上限 48MiB には届かない大きさ")
budget = ContextBuilder._IMAGE_BYTES_BUDGET
illust_b64 = 345 * 1024  # 1300x1300 のイラストを JPEG q85 にして base64 化した実測（2026-09-12）
check("イラスト24枚は収まる", illust_b64 * 24 <= budget, f"{illust_b64 * 24} > {budget}")
check("本文上限の半分以下（文章部分の余白を残す）", budget <= 24 * 1024 * 1024, str(budget))
h = history(*[(f"p{i}", 1_950_000) for i in range(24)])  # 各色 0/255 ランダム画像 相当
out = make_ctx(h)._limit_recent_images(h, 24)
total = sum(len(p["image_url"]["url"]) for m in out if isinstance(m.get("content"), list)
            for p in m["content"] if isinstance(p, dict) and p.get("type") == "image_url")
check("高精細な画像24枚でも合計は既定の上限以下に収まる", total <= budget, f"{total} > {budget}")
check("そのとき新しい方から残る", kept_tags(out)[-1] == "p23" and 0 < len(kept_tags(out)) < 24,
      str(len(kept_tags(out))))

print(f"\n{PASSED} passed, {len(FAILED)} failed")
if FAILED:
    print("failed:", FAILED)
    sys.exit(1)
