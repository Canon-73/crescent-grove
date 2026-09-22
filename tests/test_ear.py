# -*- coding: utf-8 -*-
"""
耳（core/ear.py・ターン限定のバックエンド切り替え）のテスト。pytest 不要。

住人が「聴く」と決めたターンだけ、会話の LLM を音の聴けるモデルに替える。ターンが終われば
仕組みが必ず普段の LLM に戻す。設計と実測は docs/GEMINI_EAR_DESIGN.md。

確かめること:
  - どの出口（通常終了・耳の失敗・例外）でも担当が普段の LLM に戻ること
  - 音（input_audio）が耳のモデルにだけ送られ、普段の LLM へは一切行かないこと
  - 履歴と保存用の写しに音そのもの（base64）が残らないこと
  - 耳のモデルの窓に収まらないときは既存の圧縮を先に走らせ、それでも駄目なら借りないこと
  - 耳のモデルの数え方の違いでスタミナが不当に減らないこと
  - 住人が読む文字列が住人を責めず、行き止まりにしないこと

実行: venv\\Scripts\\python.exe tests\\test_ear.py
ネットワークに出ない（LLM は差し替える）。サーバにも柚月の workspace にも触らない（一時フォルダを使う）。
"""
import asyncio
import json
import math
import os
import struct
import sys
import tempfile
import types
import wave
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

from core.i18n import init_i18n, t  # noqa: E402
init_i18n({"language": "ja"})

from core import ear  # noqa: E402
from core import tools as core_tools  # noqa: E402
from core.agent import Agent  # noqa: E402
from core.context import ContextBuilder  # noqa: E402
from core.llm import LLMResponse, ToolCall, OpenAICompatibleProvider, ContextBudgetExceeded, apply_thinking  # noqa: E402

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


# 住人の行動を止めてしまう語（CLAUDE.md「柚月に見せる文字列の書き方」）
BAD_WORDS = ("制限", "上限", "超過", "負荷", "料金", "無駄", "危険", "BAN", "控えて", "注意して",
             "不正", "できません", "してはいけ", "呼びすぎ", "忘れ", "間違", "エラー", "失敗")

TMP = tempfile.TemporaryDirectory()
WS = Path(TMP.name) / "workspace"
(WS / "generated").mkdir(parents=True)


def write_wav(path: Path, seconds: float = 1.0):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        for i in range(int(8000 * seconds)):
            w.writeframes(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / 8000))))


write_wav(WS / "generated" / "a.wav", 2.0)
(WS / "generated" / "note.txt").write_text("x", encoding="utf-8")
(Path(TMP.name) / "outside.wav").write_bytes(b"RIFF")


def all_parts(messages, kind):
    return [p for m in messages if isinstance(m.get("content"), list)
            for p in m["content"] if isinstance(p, dict) and p.get("type") == kind]


print("[1] 音のファイルの確認（inspect_audio）")
info, err = ear.inspect_audio(str(WS), "generated/a.wav")
check("wav を受け付け、相対パス・形式・長さが分かる",
      err is None and info["path"] == "generated/a.wav" and info["format"] == "wav" and abs(info["seconds"] - 2.0) < 0.1,
      f"{info} {err}")
info2, err2 = ear.inspect_audio(str(WS), "workspace/generated/a.wav")
check("workspace/ から書いても同じファイルを指す", err2 is None and info2["path"] == "generated/a.wav", f"{info2} {err2}")
for label, src in (("空", ""), ("URL", "https://example.com/a.mp3"), ("外の場所", "../outside.wav"),
                   ("無いファイル", "generated/none.mp3"), ("違う形式", "generated/note.txt")):
    i, e = ear.inspect_audio(str(WS), src)
    check(f"{label}: 音を渡さず文を返す", i is None and isinstance(e, str) and e and not e.startswith("{{t:"), str(e)[:60])
    check(f"{label}: 住人を責めない・行動を止める語が無い", not any(w in e for w in BAD_WORDS), e)
    check(f"{label}: 次の一手が書いてある（行き止まりにしない）",
          ("例:" in e) or ("list_files" in e) or ("source" in e), e)
big_cfg = dict(ear.load_ear_config(force=True))
ear._config_cache = (ear.time.monotonic(), {**big_cfg, "max_audio_bytes": 10})
i, e = ear.inspect_audio(str(WS), "generated/a.wav", honorific="ご主人様")
check("大きすぎるときは住人のせいではないと言い、オーナーへ回す",
      i is None and "せいではありません" in e and "ご主人様に伝えて" in e and not any(w in e for w in BAD_WORDS), e)
check("大きさ・許容量の話を住人に見せない（ログ側にだけ残す）",
      not any(w in e for w in ("大きさ", "大きい", "超え", "運べる", "MB", "バイト", "サイズ")), e)
ear._config_cache = (0.0, {})


print("[2] 履歴の中の音の参照の描き分け（render_audio_refs）")
ref = ear.make_audio_ref(info, "turnA")
check("参照は最初「まだ聴いていない」で作られる", ref.get("heard") is False)
ref["heard"] = True   # ここから下は「聴いたあと」の描き分けを見る
hist = [{"role": "user", "content": "こんにちは"},
        {"role": "user", "content": [{"type": "text", "text": "[listen結果] x"}, ref]}]
live = ear.render_audio_refs(hist, "turnA", str(WS))
check("借りているターンの参照は本物の音になる",
      len(all_parts(live, "input_audio")) == 1
      and len(all_parts(live, "input_audio")[0]["input_audio"]["data"]) > 1000
      and all_parts(live, "input_audio")[0]["input_audio"]["format"] == "wav")
_cfg_now = dict(ear.load_ear_config(force=True))
for _flag, _label in ((True, "data URI つき（Qwen）"), (False, "素の base64（Gemini。data URI つきは 400 で弾かれる）")):
    ear._config_cache = (ear.time.monotonic(), {**_cfg_now, "audio_data_uri": _flag})
    _d = all_parts(ear.render_audio_refs(hist, "turnA", str(WS)), "input_audio")[0]["input_audio"]["data"]
    check(f"音の data の書き方は設定で決まる: {_label}", _d.startswith("data:;base64,") == _flag, _d[:20])
ear._config_cache = (0.0, {})
check("元の履歴は書き換えない", hist[1]["content"][1] is ref and ref["type"] == ear.AUDIO_REF_TYPE)
check("音の参照が無いメッセージは同じオブジェクトのまま", live[0] is hist[0])
for label, turn in (("借りていないとき（既定）", None), ("別のターンのとき", "turnB")):
    out = ear.render_audio_refs(hist, turn, str(WS))
    check(f"{label}: 音は送られず一文になる",
          not all_parts(out, "input_audio") and isinstance(out[1]["content"], str)
          and "generated/a.wav" in out[1]["content"] and "聴きました" in out[1]["content"], str(out[1]["content"])[:80])
check("音の参照が1つも無ければ同じリストを返す", ear.render_audio_refs(hist[:1], "turnA", str(WS)) is hist[:1] or
      ear.render_audio_refs([hist[0]], None, str(WS))[0] is hist[0])
ref_unheard = ear.make_audio_ref(info, "turnA")
out = ear.render_audio_refs([{"role": "user", "content": [{"type": "text", "text": "h"}, ref_unheard]}], None, str(WS))
check("まだ耳のモデルに届いていない音は「聴いた」と書かない",
      "まだ耳に届いていません" in out[0]["content"] and "聴きました" not in out[0]["content"], out[0]["content"])
gone = ear.make_audio_ref(dict(info, path="generated/gone.wav"), "turnA")
gone_hist = [{"role": "user", "content": [{"type": "text", "text": "h"}, gone]}]
out = ear.render_audio_refs(gone_hist, "turnA", str(WS))
check("ファイルを読めなければ落ちずに一文になり、「聴いた」とは書かない",
      isinstance(out[0]["content"], str) and "聴きました" not in out[0]["content"], str(out[0]["content"]))
check("読めなかった音は、応答が返っても「聴いた」にならない",
      ear.confirm_heard(out, gone_hist, "turnA") == 0 and gone["heard"] is False)
fresh = ear.make_audio_ref(info, "turnA")
other = ear.make_audio_ref(info, "turnB")
fh = [{"role": "user", "content": [{"type": "text", "text": "今のターン"}, fresh]},
      {"role": "user", "content": [{"type": "text", "text": "別のターン"}, other]}]
sent = ear.render_audio_refs(fh, "turnA", str(WS))
check("送っただけではまだ「聴いた」にならない", fresh["heard"] is False)
n_heard = ear.confirm_heard(sent, fh, "turnA")
check("応答が返ると、実際に音として送った参照だけが「聴いた」になる",
      n_heard == 1 and fresh["heard"] is True and other["heard"] is False, f"{n_heard} {fresh} {other}")
check("別の messages（音を載せていない写し）では確定しない",
      ear.confirm_heard(ear.render_audio_refs(fh, None, str(WS)), fh, "turnA") == 0)
many = [ear.make_audio_ref(info, "turnA") for _ in range(3)]
mh = [{"role": "user", "content": [{"type": "text", "text": f"音{k}"}, r]} for k, r in enumerate(many)]
for k, r in enumerate(many):   # 別々の音として扱わせる（同じ音だと最後の1か所だけが音になる）
    r["path"] = f"generated/a{k}.wav"
    write_wav(WS / "generated" / f"a{k}.wav", 0.2)
for _ in range(100):           # 送らない写しを何度作っても（DEBUG 表示・計数・別の呼び出し元）
    ear.render_audio_refs(mh, "turnA", str(WS))
sent_many = ear.render_audio_refs(mh, "turnA", str(WS))
for _ in range(100):           # 送ったあとに写しが何度作られても
    ear.render_audio_refs(mh, "turnA", str(WS))
check("写しが何百回作られても、送った音は全部「聴いた」になる（覚え書きの溢れで取りこぼさない）",
      ear.confirm_heard(sent_many, mh, "turnA") == 3 and all(r["heard"] for r in many), str([r["heard"] for r in many]))
mix_ref = ear.make_audio_ref(dict(info, path="generated/a0.wav"), "turnA")
mix_hist = [{"role": "user", "content": [{"type": "text", "text": "絵と音"},
                                         {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}, mix_ref]}]
mix_sent = ear.render_audio_refs(
    [{"role": "user", "content": [mix_hist[0]["content"][0], {"type": "text", "text": "[画像は省略]"}, mix_ref]}], "turnA", str(WS))
check("画像と音が同じメッセージにあり、画像が一文に置き換わっていても、聴いた音は確定する",
      ear.confirm_heard(mix_sent, mix_hist, "turnA") == 1 and mix_ref["heard"] is True)
same_a = ear.make_audio_ref(dict(info, path="generated/gone.wav"), "turnA")   # 読めない音
same_b = ear.make_audio_ref(dict(info, path="generated/a1.wav"), "turnA")     # 送れる音
same_hist = [{"role": "user", "content": [{"type": "text", "text": "同じ頭書き"}, same_a]},
             {"role": "user", "content": [{"type": "text", "text": "同じ頭書き"}, same_b]}]
same_sent = ear.render_audio_refs(same_hist, "turnA", str(WS))
ear.confirm_heard(same_sent, same_hist, "turnA")
check("頭書きがまったく同じでも、読めなかった音は「聴いた」にならない（出所で確かめる）",
      same_a["heard"] is False and same_b["heard"] is True, f"{same_a['heard']} {same_b['heard']}")
check("耳を借りていない（turn の印が無い）なら何も確定しない",
      ear.confirm_heard(sent, [{"role": "user", "content": [{"type": "text", "text": "今のターン"},
                                                           ear.make_audio_ref(info, "turnA")]}], None) == 0)
ref_a1, ref_a2 = ear.make_audio_ref(info, "turnA"), ear.make_audio_ref(info, "turnA")
ref_a1["heard"] = True
twice = [{"role": "user", "content": [{"type": "text", "text": "1回目"}, ref_a1]},
         {"role": "assistant", "content": "もう一度聴きます"},
         {"role": "user", "content": [{"type": "text", "text": "2回目"}, ref_a2]}]
out = ear.render_audio_refs(twice, "turnA", str(WS))
check("同じ音を聴き直しても、本物の音として送るのは最後の1か所だけ（送信が際限なく太らない）",
      len(all_parts(out, "input_audio")) == 1 and isinstance(out[0]["content"], str)
      and "聴きました" in out[0]["content"] and isinstance(out[2]["content"], list), str([type(m["content"]) for m in out]))
ref_b1, ref_b2 = ear.make_audio_ref(info, "turnA"), ear.make_audio_ref(info, "turnA")
twice2 = [{"role": "user", "content": [{"type": "text", "text": "1回目"}, ref_b1]},
          {"role": "user", "content": [{"type": "text", "text": "2回目"}, ref_b2]}]
out = ear.render_audio_refs(twice2, "turnA", str(WS))
check("まだ聴く前に同じ音を2回渡したとき、先の箇所は「このあとに添えてある」と書く（聴いたとも届いていないとも書かない）",
      isinstance(out[0]["content"], str) and "このあとにもう一度添えて" in out[0]["content"], str(out[0]["content"]))
check("応答が返れば、同じターンの同じ音は両方「聴いた」になる",
      ear.confirm_heard(out, twice2, "turnA") == 2 and ref_b1["heard"] and ref_b2["heard"])
for key in ("ear_heard_placeholder", "ear_heard_placeholder_len", "ear_unheard_placeholder", "ear_relisten_placeholder"):
    s = t(key, path="p", length="1秒")
    check(f"{key}: 辞書にあり、行動を止める語が無い", not s.startswith("{{t:") and not any(w in s for w in BAD_WORDS), s)


print("[3] ContextBuilder: 既定は音を送らない／保存用の写しに音が入らない")


class FakeMemory:
    workspace = WS


def make_real_ctx(history):
    ctx = ContextBuilder.__new__(ContextBuilder)
    ctx.system_top = "TOP"
    ctx.system_memories = "MEM"
    ctx.system_bottom = ""
    ctx._summary_view = ""
    ctx.summary_layer1 = ""
    ctx.summary_layer2 = ""
    ctx._pending_prefill = ""
    ctx._pending_vital_prompt = ""
    ctx._pending_system_notice = ""
    ctx.conversation_history = history
    ctx.keep_recent_images = 24
    ctx.tools_tokens = 0
    ctx.max_tokens = 1_000_000
    ctx.memory = FakeMemory()
    ctx.config = {"llm": {"streaming": False}}
    return ctx


ctx = make_real_ctx([{"role": "user", "content": [{"type": "text", "text": "[listen結果] x"}, dict(ref)]}])
ctx_pending = make_real_ctx([{"role": "user", "content": [{"type": "text", "text": "[listen結果] x"},
                                                        ear.make_audio_ref(info, "turnA")]}])
dumped_pending = json.dumps(ctx_pending._sanitize_for_save(ctx_pending.conversation_history), ensure_ascii=False)
check("聴く前に保存が挟まっても「聴いた」とは保存されない（再起動しても事実と食い違わない）",
      "まだ耳に届いていません" in dumped_pending and "聴きました" not in dumped_pending, dumped_pending[:160])
check("要約・圧縮の入力用の本文には聴いた記録が入る",
      "自分の耳で聴きました" in ContextBuilder._get_text_with_audio_notes(ctx.conversation_history[0]["content"])
      and "まだ耳に届いていません" in ContextBuilder._get_text_with_audio_notes(ctx_pending.conversation_history[0]["content"]))
check("DEBUG の編集欄・ターン境界の判定に使う本文には混ぜない（保存で一文が本文に入って二重にならない）",
      ContextBuilder._get_text_from_content(ctx.conversation_history[0]["content"]) == "[listen結果] x")
sent = ctx.build_messages()
check("audio_live_turn が無ければ build_messages は音を送らない",
      not all_parts(sent, "input_audio") and not all_parts(sent, ear.AUDIO_REF_TYPE))
ctx.audio_live_turn = "turnA"
check("audio_live_turn が立っている間だけ音が載る", len(all_parts(ctx.build_messages(), "input_audio")) == 1)
ctx.audio_live_turn = None
saved = ctx._sanitize_for_save(ctx.conversation_history)
dumped = json.dumps(saved, ensure_ascii=False)
check("保存用の写しは一文だけ（base64 も参照も入らない）",
      "base64" not in dumped and ear.AUDIO_REF_TYPE not in dumped and "聴きました" in dumped, dumped[:120])
ctx_nomem = make_real_ctx([{"role": "user", "content": "x"}])
del ctx_nomem.memory
check("memory を持たない ContextBuilder でも落ちない", ctx_nomem.build_messages()[-1]["content"] == "x")


print("[4] 数え方（耳のモデルのトークナイザー・送信口の関所）")
c = ear.EarTokenCounter("data/__no_such_tokenizer__.json")
check("トークナイザーが無ければ普段の数え方で代用する", c.count_text("こんにちは、世界") > 0)
msgs = [{"role": "user", "content": [{"type": "text", "text": "あ" * 300}, dict(ref)]},
        {"role": "assistant", "content": None, "tool_calls": [{"function": {"name": "listen", "arguments": "{}"}}]}]
n = c.count_messages(msgs)
check("音の参照は長さから見積もる（2秒×10＝20）", n >= 20 + 4 + 4, str(n))
qwen_tok = Path(__file__).resolve().parent.parent / "data" / "tokenizer_qwen.json"
if qwen_tok.is_file():
    cq = ear.EarTokenCounter("data/tokenizer_qwen.json")
    a, b = cq.count_text("柚月は星の種の歌を聴いた。" * 40), cq.count_text("柚月は星の種の歌を聴いた。" * 40)
    check("Qwen のトークナイザーで数えられ、2回目は覚え書きから同じ数が出る", a == b and a > 100, f"{a} {b}")
else:
    print("  skip data/tokenizer_qwen.json が無いので Qwen での計数は飛ばす")


class CountingCounter:
    def __init__(self, n):
        self.n = n
        self.calls = 0

    def count_messages(self, messages):
        self.calls += 1
        return self.n

    def count_text(self, text):
        return 0


p = OpenAICompatibleProvider(api_key="dummy", base_url="http://127.0.0.1:9/v1", model="m", provider="qwen", thinking="off")
p.context_limit_getter = lambda: 1000
p.token_counter = CountingCounter(5000)
try:
    p._check_context_budget({"messages": [], "max_tokens": 10})
    raised = None
except ContextBudgetExceeded as e:
    raised = e
check("関所は token_counter があればそちらで数える", raised is not None and raised.needed == 5010 and p.token_counter.calls == 1,
      repr(raised))
p.token_counter = CountingCounter(10)
p._check_context_budget({"messages": [], "max_tokens": 10})
check("収まるなら通す", True)
kw = {}
apply_thinking(kw, "qwen", "qwen3.8-omni-flash", "off")
check("プロバイダ qwen の思考オフは reasoning_effort=none", kw.get("reasoning_effort") == "none", str(kw))
kw = {}
apply_thinking(kw, "ollama", "qwen3:8b", "off")
check("ローカルで動かす qwen 系には何も足さない（従来どおり）", kw == {}, str(kw))


print("[4b] 耳が無効でも、普段のターンに設定全体の読み込みを足さない")
from core import config_loader  # noqa: E402
_real_load = config_loader.load_config
_loads = {"n": 0}


def _counting_load():
    _loads["n"] += 1
    return _real_load()


config_loader.load_config = _counting_load
ear.load_ear_config(force=True)
_loads["n"] = 0
for _ in range(50):
    ear.is_enabled()
check("設定ファイルが変わっていなければ読み直さない（50回呼んで0回）", _loads["n"] == 0, str(_loads["n"]))
config_loader.load_config = _real_load
from core.paths import settings_path, config_yaml_path  # noqa: E402
watched = [pth for pth, _m, _s in ear._config_files_stamp()]
check("読み直すかどうかの判断は、実際に読まれる設定ファイル（data-root 基準）を見る",
      watched == [str(config_yaml_path()), str(settings_path())], str(watched))


print("[5] 道具の定義と文言")
_real_enabled = ear.is_enabled
ear.is_enabled = lambda: False
check("耳が無効なら道具の定義に出ない（配布版の既定）", core_tools._build_ear_tool_definitions() == [])
ear.is_enabled = lambda: True
defs = core_tools._build_ear_tool_definitions()
names = [d["function"]["name"] for d in defs]
for _gone in ("tool_open_ears_desc", "ear_borrowed", "ear_already_borrowed"):
    check(f"使われなくなった辞書キー {_gone} は消してある", t(_gone).startswith("{{t:"), t(_gone)[:30])
check("有効なら道具は listen だけ（先にひらく open_ears・borrow_ears は定義に出さない）", names == ["listen"], str(names))
check("外した名前（open_ears・borrow_ears）は、呼ばれたら同じ案内を返す（履歴に残る呼び出し・覚えていて呼んだ場合のため）",
      core_tools._TOOL_HANDLERS.get("borrow_ears") is core_tools._TOOL_HANDLERS.get("open_ears")
      and core_tools._TOOL_HANDLERS.get("open_ears") is core_tools._tool_open_ears_retired)
_retired = asyncio.run(core_tools._tool_open_ears_retired(None, {}))
check("外した名前の案内: listen と JSON の例があり、責めず、行動を止める語が無い",
      "listen" in _retired and '{"source"' in _retired and not any(w in _retired for w in BAD_WORDS)
      and "借" not in _retired, _retired)
check("listen の説明は、指せばその場で耳がひらくことと、ターンの終わりに休むことを書く",
      "その場で耳がひらいて" in defs[0]["function"]["description"]
      and "耳は自然に休みます" in defs[0]["function"]["description"], defs[0]["function"]["description"])
check("柚月が読む耳の文言に「借」の字が無い（耳は柚月自身の耳）",
      not any("借" in d["function"]["description"] for d in defs)
      and not any("借" in t(k, honorific="ご主人様", path="p", length="1秒", source="s")
                  for k in ("ear_open_not_needed", "ear_unavailable", "ear_failed_notice",
                            "ear_listen_result", "ear_heard_placeholder", "ear_unheard_placeholder")))
for d in defs:
    desc = d["function"]["description"]
    check(f"{d['function']['name']}: 説明が辞書にあり、行動を止める語が無い",
          desc and not desc.startswith("{{t:") and not any(w in desc for w in BAD_WORDS), desc)
    check(f"{d['function']['name']}: 回数・費用・モデル名を書いていない",
          not any(w in desc for w in ("回まで", "円", "ドル", "Qwen", "Gemini", "DeepSeek", "トークン")), desc)
check("listen の説明は「正確に聴き取れる」と盛らない", "正確" not in defs[0]["function"]["description"])
check("listen の説明に JSON の例がある", '{"source"' in defs[0]["function"]["description"])
for key in ("ear_open_not_needed", "ear_unavailable", "ear_failed_notice", "ear_listen_result"):
    s = t(key, honorific="ご主人様")
    check(f"{key}: 辞書にあり、行動を止める語が無い", not s.startswith("{{t:") and not any(w in s for w in BAD_WORDS), s)
for key in ("ear_unavailable", "ear_failed_notice"):
    s = t(key, honorific="ご主人様")
    check(f"{key}: 住人のせいではないと明示し、オーナーへ回す", "せいではありません" in s and "ご主人様に伝えて" in s, s)


print("[6] ツールループ全体（本物の process_message・LLM だけ差し替え）")


class FakeLock:
    interrupt_flag = False


class FakeLogger:
    def __init__(self):
        self.events = []

    def log_full_event(self, event_type, data):
        self.events.append((event_type, data))

    def log_assistant_message(self, text, **_kw):
        self.events.append(("assistant_message", text))

    def log_user_message(self, text, **_kw):
        self.events.append(("user_message", text))

    def log_tool_call(self, name, args):
        self.events.append(("tool_call", name))

    def log_tool_result(self, name, result):
        self.events.append(("tool_result", (name, result)))

    def log_system_notice(self, kind, text):
        self.events.append(("system_notice", (kind, text)))

    async def log_chat_exchange(self, *a, **k):
        pass

    def names(self):
        return [e[0] for e in self.events]


class FakeVital:
    def __init__(self):
        self.data = {"stamina": 500, "energy": 50, "_last_prompt_tokens": 900_000}
        self.usages = []
        self.desire_manager = None

    def update_stamina(self):
        pass

    def get_vital_prompt(self):
        return ""

    def add_token_usage(self, usage):
        self.usages.append(dict(usage))


class FakeLLM:
    """呼ばれるたびに script を順に返す（例外なら投げる）。受け取った messages を控える。"""
    temperature = 1.0
    max_tokens = 16384

    def __init__(self, model, script):
        self.model = model
        self.script = list(script)
        self.received = []
        self.token_counter = CountingCounter(100)
        self.context_limit_getter = lambda: 1_000_000

    async def chat(self, messages, tools=None, frequency_penalty_override=None):
        self.received.append(messages)
        b = self.script.pop(0)
        if isinstance(b, BaseException):
            raise b
        return b


def call(name, args, cid="c1"):
    return LLMResponse(content=None, tool_calls=[ToolCall(id=cid, name=name, arguments=args)],
                       raw={"usage": {"prompt_tokens": 810_000, "completion_tokens": 20}}, reasoning_content=None)


def say(text, prompt=810_000):
    return LLMResponse(content=text, tool_calls=[], raw={"usage": {"prompt_tokens": prompt, "completion_tokens": 30}},
                       reasoning_content=None)


def make_agent(main_script, ear_script, counter=None):
    ctx = make_real_ctx([])
    ctx.save_state = lambda: None
    ctx.reload_memories = lambda: None
    ctx.needs_emergency_compression = lambda: False
    ctx.get_token_count = lambda: 1000

    def add_user_message(content, image=None, msg_type="user", images=None, files=None):
        ctx.conversation_history.append({"role": "user", "content": f"<{msg_type}>\n{content}\n</{msg_type}>"})
    ctx.add_user_message = add_user_message

    agent = Agent.__new__(Agent)
    agent.context = ctx
    agent.llm = FakeLLM("main-model", main_script)
    agent.logger = FakeLogger()
    agent.processing_lock = FakeLock()
    agent.honorific = "ご主人様"
    agent.agent_name = "柚月"
    agent.vital_manager = FakeVital()
    agent.salia = None
    agent.scheduler = None
    agent.rag_db = None
    agent.secret_manager = None
    agent.memory = FakeMemory()
    agent.compressed = 0

    async def noop(*a, **k):
        pass

    async def fake_compress(force=False):
        agent.compressed += 1

    async def maybe_fire(user_message, msg_type):
        return user_message, False

    agent._update_debug_context = noop
    agent._compress_if_needed = fake_compress
    agent._maybe_fire_user_flashback = maybe_fire
    agent._read_salia_flag = lambda name: False
    agent.refresh_summary_view_if_stale = lambda: None
    ear_llm = FakeLLM("ear-model", ear_script)
    if counter is not None:
        ear_llm.token_counter = counter
    ear.create_ear_provider = lambda main_llm=None: ear_llm
    return agent, ctx, ear_llm


system_msgs = []


async def on_system(s):
    system_msgs.append(s)


def run(agent, text="曲を聴いてみたい"):
    return asyncio.run(agent.process_message(text, on_system_message=on_system))


print(" [6a] listen → もう一度 listen → 感想（通常終了）")
agent, ctx, ear_llm = make_agent(
    [call("listen", {"source": "generated/a.wav"})],
    [call("listen", {"source": "generated/a.wav"}, "c2"), say("静かな音でした。")])
out = run(agent)
check("最終応答が返る", out == "静かな音でした。", repr(out))
check("普段の LLM は1回（listen を呼ぶまで）、耳のモデルは2回呼ばれた",
      len(agent.llm.received) == 1 and len(ear_llm.received) == 2,
      f"{len(agent.llm.received)} {len(ear_llm.received)}")
check("普段の LLM へは音が一切行っていない", not any(all_parts(m, "input_audio") for m in agent.llm.received))
check("耳のモデルの1回目から音が載っている（音が届く時点で替わる）", len(all_parts(ear_llm.received[0], "input_audio")) == 1)
check("聴き直しても、本物の音として送るのは1か所だけ", len(all_parts(ear_llm.received[1], "input_audio")) == 1)
check("ターンが終わると担当が戻る", agent._turn_llm is None and ctx.audio_live_turn is None and agent._ear_turn_id is None)
check("履歴に音そのものは残らない", "base64" not in json.dumps(ctx.conversation_history, ensure_ascii=False))
check("次のターンの組み立てでは一文になる",
      not all_parts(ctx.build_messages(), "input_audio")
      and any(isinstance(m.get("content"), str) and "自分の耳で聴きました" in m["content"] for m in ctx.build_messages()))
ev = agent.logger.names()
check("担当の記録が残る（替えたのは1回だけ・耳の呼び出し2回・返した）",
      ev.count("ear_borrowed") == 1 and ev.count("ear_call") == 2 and ev.count("ear_released") == 1, str(ev))
check("普段の LLM の呼び出しは llm_usage のまま", ev.count("llm_usage") == 1)
check("カノン向けの画面表示が出る", any("耳をひらいています" in s for s in system_msgs), str(system_msgs))
ear_usages = agent.vital_manager.usages[1:]
check("耳の呼び出しでは入力側を前回の値のままにする（スタミナが不当に減らない）",
      ear_usages and all(u["prompt_tokens"] == 900_000 for u in ear_usages), str(agent.vital_manager.usages))
check("listen の結果の本文に封筒の JSON が漏れない", "__hear_audio__" not in json.dumps(ctx.conversation_history))
check("ログの listen 結果は出所だけ", ("tool_result", ("listen", "listen → generated/a.wav")) in agent.logger.events)

print(" [6a2] 外した名前（open_ears・borrow_ears）が呼ばれても、耳は替えずに listen を案内する")
for _old in ("open_ears", "borrow_ears"):
    agent, ctx, ear_llm = make_agent([call(_old, {}), say("listen で聴きます。")], [say("x")])
    out = run(agent)
    tool_msgs = [m for m in ctx.conversation_history if m.get("role") == "tool"]
    check(f"{_old}: 耳のモデルは呼ばれない（音が無いのに費用がかからない）",
          len(ear_llm.received) == 0 and "ear_borrowed" not in agent.logger.names() and agent._turn_llm is None,
          f"{len(ear_llm.received)} {agent.logger.names()}")
    check(f"{_old}: 結果は listen の案内", tool_msgs and "listen" in tool_msgs[0]["content"], str(tool_msgs))

print(" [6b] listen を呼ぶと、その場で耳がひらいて聴ける")
agent, ctx, ear_llm = make_agent([call("listen", {"source": "generated/a.wav"})], [say("聴こえました。")])
out = run(agent)
check("借りてから聴ける", out == "聴こえました。" and len(ear_llm.received) == 1
      and len(all_parts(ear_llm.received[0], "input_audio")) == 1, repr(out))
check("ターンが終わると担当が戻る", agent._turn_llm is None and ctx.audio_live_turn is None)

print(" [6c] 耳のモデルが応答を返さない → 耳を返して普段の LLM で続ける")
agent, ctx, ear_llm = make_agent(
    [call("listen", {"source": "generated/a.wav"}), say("また今度、聴いてみますね。")],
    [RuntimeError("data_inspection_failed")])
out = run(agent)
check("ターンは落ちずに普段の LLM の応答で終わる", out == "また今度、聴いてみますね。", repr(out))
check("送り直しは普段の LLM へ・音は載らない",
      len(agent.llm.received) == 2 and not all_parts(agent.llm.received[1], "input_audio"))
notice = [m["content"] for m in ctx.conversation_history
          if m.get("role") == "user" and isinstance(m.get("content"), str) and "<system_notice>" in m["content"]]
check("住人には、自分のせいではないこととオーナーへ回すことが伝わる",
      notice and "せいではありません" in notice[-1] and "ご主人様に伝えて" in notice[-1], str(notice))
flat = json.dumps(agent.llm.received[1], ensure_ascii=False)
check("届かなかった音は「聴いた」ではなく「まだ耳に届いていません」になる",
      "まだ耳に届いていません" in flat and "自分の耳で聴きました" not in flat, flat[-300:])
check("担当の記録に失敗と返却が残る", "ear_failed" in agent.logger.names() and "ear_released" in agent.logger.names())
check("担当が戻っている", agent._turn_llm is None and ctx.audio_live_turn is None)

print(" [6d] 途中で例外が飛んでも担当は戻る")
agent, ctx, ear_llm = make_agent([call("listen", {"source": "generated/a.wav"})], [say("x")])


async def boom(*a, **k):
    raise ValueError("boom")


agent._add_tool_result_with_notice_orig = agent._add_tool_result_with_notice
calls_seen = {"n": 0}


def exploding_add(tc, result, loop_idx, last_valid_text):
    agent._add_tool_result_with_notice_orig(tc, result, loop_idx, last_valid_text)
    raise ValueError("boom")


agent._add_tool_result_with_notice = exploding_add
try:
    run(agent)
    raised = None
except ValueError as e:
    raised = e
check("例外はそのまま上へ", raised is not None)
check("それでも担当は戻っている", agent._turn_llm is None and ctx.audio_live_turn is None)

print(" [6e] 耳のモデルの窓に収まらない → 既存の圧縮を先に走らせる")


class ShrinkingCounter(CountingCounter):
    """最初は窓を超え、圧縮が走ったあとは収まる。"""

    def __init__(self, agent_ref):
        super().__init__(0)
        self.agent_ref = agent_ref

    def count_messages(self, messages):
        self.calls += 1
        return 2_000_000 if self.agent_ref["a"].compressed == 0 else 500_000


holder = {}
agent, ctx, ear_llm = make_agent([call("listen", {"source": "generated/a.wav"})], [say("聴く用意ができました。")],
                                 counter=ShrinkingCounter(holder))
holder["a"] = agent
out = run(agent)
check("圧縮が1回走ってから借りられる", agent.compressed >= 1 and len(ear_llm.received) == 1 and out == "聴く用意ができました。",
      f"compressed={agent.compressed} ear={len(ear_llm.received)} out={out!r}")

print(" [6f] 畳んでも収まらない → 借りずに普段の LLM で続ける")
agent, ctx, ear_llm = make_agent([call("listen", {"source": "generated/a.wav"}), say("今日はやめておきますね。")], [say("x")],
                                 counter=CountingCounter(2_000_000))
out = run(agent)
check("耳のモデルは呼ばれない", len(ear_llm.received) == 0 and out == "今日はやめておきますね。", repr(out))
tool_msgs = [m for m in ctx.conversation_history if m.get("role") == "tool"]
check("住人に数字・窓・使用率を見せない",
      not any(ch.isdigit() for ch in tool_msgs[0]["content"]) and "窓" not in tool_msgs[0]["content"]
      and "せいではありません" in tool_msgs[0]["content"], tool_msgs[0]["content"])
check("カノン側のログには理由が残る", "ear_declined" in agent.logger.names())

print(" [6g] 耳が使えない状態で listen → 音を渡さず文を返す")
ear.is_enabled = lambda: False
agent, ctx, ear_llm = make_agent([call("listen", {"source": "generated/a.wav"}), say("わかりました。")], [say("x")])
out = run(agent)
tool_msgs = [m for m in ctx.conversation_history if m.get("role") == "tool"]
check("耳のモデルは呼ばれず、住人のせいではないと伝わる",
      len(ear_llm.received) == 0 and "せいではありません" in tool_msgs[0]["content"], tool_msgs[0]["content"])

ear.is_enabled = _real_enabled
TMP.cleanup()

print(f"\n{PASSED} passed, {len(FAILED)} failed")
if FAILED:
    print("failed:", FAILED)
    sys.exit(1)
