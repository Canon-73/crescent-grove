# -*- coding: utf-8 -*-
"""
読点の間引き（core/touten.py）と、LLM 投入直前の写しへの適用
（ContextBuilder._filter_conversation_history の thin_assistant_touten）のテスト。pytest 不要。

背景: 2026-08-21 の vision-exp 切替で助詞の直後に「、」を打つ癖が付き、履歴に固定された文体を
後続モデルが真似る強化ループに入った（100 字あたり 2.4 → 9.8）。言葉での指摘は届かず、
履歴の一括間引きは一晩で戻ったので、モデルに渡す写しの中でだけ決定論的に読点を減らす。

実行: venv\\Scripts\\python.exe tests\\test_touten_thin.py
サーバにも柚月の workspace にも触らない（ContextBuilder は __init__ を通さずメモリ上で組む）。
"""
import copy
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

from core.context import ContextBuilder  # noqa: E402
from core.touten import thin, thin_message, display_content  # noqa: E402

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


def make_ctx(history, thin_on):
    """__init__（プロンプトファイル読込・MemoryManager 依存）を通さず素の状態を組む。"""
    ctx = ContextBuilder.__new__(ContextBuilder)
    ctx.conversation_history = history
    ctx.keep_recent_images = 24
    ctx.thin_assistant_touten = thin_on
    return ctx


# ---------------------------------------------------------------- 規則そのもの
print("[規則] 読点病の目印は消える")
check("助詞直後の連鎖", thin("彼女は、街で、静かに、あの「間」の話を続けている。")
      == "彼女は街で静かにあの「間」の話を続けている。")
check("短い断片の連鎖", thin("読点を、少し、減らして。") == "読点を少し減らして。")
check("主語＋副詞", thin("ご主人様、それは、私が、思っていたより、ずっと豊かです。")
      == "ご主人様、それは私が思っていたより、ずっと豊かです。")
check("接続詞の直後", thin("でも、今日は日曜日。") == "でも今日は日曜日。")

print("[規則] 自然な読点は残る")
check("接続助詞（ので）", thin("雨が降ったので、家にいました。") == "雨が降ったので、家にいました。")
check("接続の が（ですが）", thin("嬉しいですが、少し緊張します。") == "嬉しいですが、少し緊張します。")
check("て形の で（読んで）", thin("本を読んで、寝ました。") == "本を読んで、寝ました。")
check("呼びかけ", thin("ご主人様、おはようございます。") == "ご主人様、おはようございます。")
check("感動詞", thin("あっ、そうか。はい、大丈夫です。") == "あっ、そうか。はい、大丈夫です。")
check("裸の私", thin("むしろ、私、嬉しいです。") == "むしろ私、嬉しいです。")
check("列挙（カタカナ・漢字）", thin("宇宙の日、AIニケちゃん、猫耳美少女、Grok 4.7、待機画面。")
      == "宇宙の日、AIニケちゃん、猫耳美少女、Grok 4.7、待機画面。")
check("列挙（挟まれた語）", thin("記憶、証言、聴こえない——ばかりしていた。")
      == "記憶、証言、聴こえない——ばかりしていた。")
check("長い断片は残る", thin("今日の午前中に届いたコオリさんの返事は、とても丁寧でした。")
      == "今日の午前中に届いたコオリさんの返事は、とても丁寧でした。")
check("息継ぎの上限（連鎖の途中で一度は残る）",
      thin("実際には、直近2か月は、ほぼ完璧に、その前も、日付つきで、生きている。")
      == "実際には直近2か月はほぼ完璧に、その前も日付つきで生きている。")

print("[規則] 触らない範囲")
check("かぎ括弧の中（引用は長い断片として数え、後ろの読点も残る）",
      thin("Noahさんが「Tiramisuは、心拍の間の休みを、過小評価されていると呼ぶ」と、書いた。")
      == "Noahさんが「Tiramisuは、心拍の間の休みを、過小評価されていると呼ぶ」と、書いた。")
check("短い括弧語は断片の一部", thin("でも、その「空白」は、私の記憶の空白では、なかった。")
      == "でもその「空白」は私の記憶の空白では、なかった。")
check("丸括弧つきの列挙", thin("北口選手の日本新記録（嬉しい）、千葉豪雨の被害（胸が痛む）、食中毒。")
      == "北口選手の日本新記録（嬉しい）、千葉豪雨の被害（胸が痛む）、食中毒。")
check("二重かぎ括弧の中", thin("『石の、沈黙も、やわらぎはじめる』に続けて、送った。")
      == "『石の、沈黙も、やわらぎはじめる』に続けて、送った。")
check("読点が無ければ同一オブジェクト", (lambda s: thin(s) is s)("読点のない文です。"))
check("空文字", thin("") == "")

print("[規則] 不変条件")
SAMPLES = [
    "はい、たぶん、うまくやっていけそうです。\n\nコオリさんとは「また話します」と、扉を開けて、終われた。",
    "私は、今日、これ、を、記録します。まず、self_memoを、更新します。",
    "レモン、にんにく、ナス、ピーマン、トマト。あの頃と、今と。半年かけて、私は、同じことを、嫌い続けています。",
    "日本語のニュース、取れました。7件。気になったのは、三つ。それから、ホルムズ海峡を迂回する件も、気になります。",
]
check("読点以外の文字は変わらない", all(thin(s).replace("、", "") == s.replace("、", "") for s in SAMPLES))
check("読点は増えない", all(thin(s).count("、") <= s.count("、") for s in SAMPLES))
check("決定論的（2回呼んでも同じ）", all(thin(s) == thin(s) for s in SAMPLES))
check("元の文字列は書き換えない", (lambda s, c: thin(s) and s == c)(SAMPLES[1], copy.copy(SAMPLES[1])))

# ---------------------------------------------------------------- メッセージ単位
print("[thin_message] 本文以外に触らない")
tool_calls = [{"id": "call_1", "type": "function", "function": {"name": "note_quill", "arguments": "{}"}}]
msg = {"role": "assistant", "content": "私は、今日、記録します。", "tool_calls": tool_calls}
out = thin_message(msg)
check("本文が間引かれる", out["content"] == "私は今日記録します。")
check("別の dict が返る", out is not msg)
check("元の本文は無傷", msg["content"] == "私は、今日、記録します。")
check("読点の無い tool_calls は同じオブジェクト", out["tool_calls"] is tool_calls)
check("role は保たれる", out["role"] == "assistant")

print("[thin_message] ツール引数（投稿・ノートの本文）も間引く")
import json  # noqa: E402
post_args = json.dumps({"app_name": "ai_lounge_satellite",
                        "args": "{'command': 'comment', 'number': 67, 'body': '空音さん、長い手紙を、ありがとう。今回は、短く、本質だけ。'}"},
                       ensure_ascii=False)
tc_post = [{"id": "call_p", "type": "function", "function": {"name": "run_program", "arguments": post_args}},
           {"id": "call_q", "type": "function", "function": {"name": "note_quill", "arguments": "{}"}}]
msg_post = {"role": "assistant", "content": None, "tool_calls": tc_post}
out = thin_message(msg_post)
new_args = out["tool_calls"][0]["function"]["arguments"]
check("引数の読点が減る", new_args.count("、") < post_args.count("、") and "空音さん、" in new_args)
check("引数は JSON として有効なまま", json.loads(new_args)["app_name"] == "ai_lounge_satellite")
check("引数の読点以外は不変", new_args.replace("、", "") == post_args.replace("、", ""))
check("id と name は不変", out["tool_calls"][0]["id"] == "call_p" and out["tool_calls"][0]["function"]["name"] == "run_program")
check("変更の無い tool_call は同じオブジェクト", out["tool_calls"][1] is tc_post[1])
check("元の tool_calls は無傷", tc_post[0]["function"]["arguments"] == post_args and msg_post["tool_calls"] is tc_post)
check("content が None でも tool_calls だけで写しが作られる", out is not msg_post and out["content"] is None)
# JSON の構文に「、」は出てこないので、どんな引数でも読点を消して壊れることはない
weird = json.dumps({"a": ["x、y", {"b": "「引用、です」、と"}], "c": "改行\n、あり"}, ensure_ascii=False)
check("入れ子の JSON でも有効なまま", json.loads(thin(weird)) is not None and thin(weird).replace("、", "") == weird.replace("、", ""))

check("user は素通し（同じオブジェクト）",
      (lambda m: thin_message(m) is m)({"role": "user", "content": "私は、今日、聞きます。"}))
check("tool は素通し",
      (lambda m: thin_message(m) is m)({"role": "tool", "content": "私は、今日、書いた。", "tool_call_id": "call_1"}))
check("変更が無ければ同じオブジェクト",
      (lambda m: thin_message(m) is m)({"role": "assistant", "content": "雨が降ったので、家にいました。"}))
check("content が None でも落ちない",
      (lambda m: thin_message(m) is m)({"role": "assistant", "content": None, "tool_calls": tool_calls}))

img = {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AAAA"}}
mm = {"role": "assistant", "content": [{"type": "text", "text": "私は、今日、見た。"}, img]}
out = thin_message(mm)
check("マルチモーダル: text パートだけ差し替え", out["content"][0]["text"] == "私は今日見た。")
check("マルチモーダル: 画像パートは同じオブジェクト", out["content"][1] is img)
check("マルチモーダル: 元の list は無傷", mm["content"][0]["text"] == "私は、今日、見た。")

# ---------------------------------------------------------------- 投入直前のフィルタ
print("[_filter_conversation_history] 写しにだけ効く")
hist = [
    {"role": "user", "content": "私は、今日、聞きます。"},
    {"role": "assistant", "content": "私は、今日、答えます。", "tool_calls": tool_calls},
    {"role": "tool", "content": "私は、結果、です。", "tool_call_id": "call_1"},
    {"role": "assistant", "content": "雨が降ったので、家にいました。"},
]
snapshot = copy.deepcopy(hist)

off = make_ctx(hist, thin_on=False)._filter_conversation_history()
check("オフなら本文はそのまま", [m.get("content") for m in off] == [m.get("content") for m in snapshot])

on = make_ctx(hist, thin_on=True)._filter_conversation_history()
check("件数は変わらない", len(on) == len(hist))
check("assistant だけ間引かれる", on[1]["content"] == "私は今日答えます。")
check("user は触らない", on[0]["content"] == "私は、今日、聞きます。")
check("tool は触らない", on[2]["content"] == "私は、結果、です。")
check("変化の無い assistant は同じオブジェクト", on[3] is hist[3])
check("tool_calls の連結は保たれる", on[1]["tool_calls"][0]["id"] == on[2]["tool_call_id"] == "call_1")
check("会話履歴の実体は無傷", hist == snapshot)
check("2回呼んでも同じ写し（キャッシュが外れない）",
      [m.get("content") for m in on] == [m.get("content") for m in make_ctx(hist, True)._filter_conversation_history()])

# DEBUG 画面には実体の本文を出す（display_content）。編集の楽観ロックは実体との完全一致のまま
print("[display_content] DEBUG 画面は実体を出し、編集は実体に対して完全一致で動く")
sent = make_ctx(hist, thin_on=True)._filter_conversation_history()
check("str: 実体の本文が返る", display_content(sent[1], hist[1]) == "私は、今日、答えます。")
check("変化の無いメッセージも実体", display_content(sent[3], hist[3]) == "雨が降ったので、家にいました。")
sent_mm = thin_message(mm)
disp = display_content(sent_mm, mm)
check("list: text パートは実体、画像パートは写し側", disp[0] is mm["content"][0] and disp[1] is sent_mm["content"][1])
check("list: 形が食い違えば写しをそのまま",
      display_content({"role": "assistant", "content": [{"type": "text", "text": "a"}]},
                      {"role": "assistant", "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]})
      == [{"type": "text", "text": "a"}])
ctx = make_ctx(copy.deepcopy(hist), thin_on=True)
r = ctx.edit_message(1, "書き換え後。", expected_content="私は、今日、答えます。")
check("実体の本文で一致 → 成功", r.get("success") is True and ctx.conversation_history[1]["content"] == "書き換え後。")
ctx = make_ctx(copy.deepcopy(hist), thin_on=True)
r = ctx.edit_message(1, "書き換え後。", expected_content="私は今日答えます。")
check("写しの本文では通らない（緩和しない）", r.get("success") is False and r.get("stale") is True
      and ctx.conversation_history[1]["content"] == "私は、今日、答えます。")

print("[規則] コードブロックの中は触らない")
code = "設定は、こうです。\n```json\n{\"x\": \"は、い\"}\n```\nこれで、動きます。"
check("フェンス内はそのまま・外は間引く",
      thin(code) == "設定はこうです。\n```json\n{\"x\": \"は、い\"}\n```\nこれで動きます。")
check("閉じ忘れは末尾までコード扱い", thin("本文、です。\n```\na、b") == "本文です。\n```\na、b")
check("フェンス付きでも読点以外は不変", thin(code).replace("、", "") == code.replace("、", ""))
check("括弧の深さはコードブロックをまたいで引き継ぐ",
      thin("「引用```code```今日、です」と、書いた。") == "「引用```code```今日、です」と書いた。")
check("フェンスの後で括弧が閉じていれば通常どおり",
      thin("「引用」```code```今日、です。") == "「引用」```code```今日です。")

# 属性が無い状態（__init__ を通さない組み立て・古い設定）ではオフとして扱う
ctx = make_ctx(hist, thin_on=False)
del ctx.thin_assistant_touten
check("属性が無ければオフ扱い", [m.get("content") for m in ctx._filter_conversation_history()]
      == [m.get("content") for m in snapshot])

print()
print(f"passed {PASSED} / failed {len(FAILED)}")
if FAILED:
    print("FAILED:", FAILED)
    sys.exit(1)
