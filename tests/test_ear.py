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


try:
    import lameenc  # noqa: F401
    _HAS_LAME = True
except Exception:
    _HAS_LAME = False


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
      and all_parts(live, "input_audio")[0]["input_audio"]["format"] == ("mp3" if _HAS_LAME else "wav"))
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
_real_create_ear = ear.create_ear_provider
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

print("[7] 耳のプロバイダ（system をまとめる・明示キャッシュ）")

print(" [7a] system をまとめる（Gemini の互換の口は最後の system しか使わない）")
_m = [{"role": "system", "content": "上"}, {"role": "system", "content": "記憶"},
      {"role": "user", "content": "やあ"}, {"role": "system", "content": "途中"}, {"role": "assistant", "content": "うん"}]
_snap = json.dumps(_m, ensure_ascii=False)
_mm = ear.merge_system_messages(_m)
check("先頭の system は1つにまとまり、順番どおり改行2つでつながる",
      _mm[0] == {"role": "system", "content": "上\n\n記憶"} and sum(1 for x in _mm if x["role"] == "system") == 1, str(_mm))
check("途中の system は user になって同じ位置に残る", _mm[2] == {"role": "user", "content": "途中"} and len(_mm) == 4, str(_mm))
check("元の messages は書き換えない", json.dumps(_m, ensure_ascii=False) == _snap)
_one = [{"role": "system", "content": "上"}, {"role": "user", "content": "やあ"}]
check("system が1つだけなら同じリストを返す", ear.merge_system_messages(_one) is _one)
check("まとめた後の添字を元に戻せる（先頭3つ→1つ）",
      ear._merged_offset(0, 3) == 0 and ear._merged_offset(1, 3) == 3 and ear._merged_offset(5, 1) == 5)

print(" [7b] Gemini の形への写し")
_SIG = {"google": {"thought_signature": "sig"}}
_conv = [
    {"role": "system", "content": "上\n\n記憶"},
    {"role": "user", "content": "やあ"},
    {"role": "user", "content": [{"type": "text", "text": "絵"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}]},
    {"role": "assistant", "content": "調べます", "reasoning_content": None,
     "tool_calls": [{"id": "c1", "type": "function", "extra_content": _SIG, "function": {"name": "look", "arguments": "{\"q\": \"灯台\"}"}}]},
    {"role": "tool", "tool_call_id": "c1", "content": "3つ"},
    {"role": "user", "content": "ありがとう"},
    {"role": "assistant", "content": None, "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "look", "arguments": ""}}]},
]
_sp, _ct = ear.to_gemini_contents(_conv)
check("system は systemInstruction へ", _sp == [{"text": "上\n\n記憶"}], str(_sp))
check("続いた user は1つにまとまり、画像は inlineData になる",
      _ct[0] == {"role": "user", "parts": [{"text": "やあ"}, {"text": "絵"}, {"inlineData": {"mimeType": "image/png", "data": "QUJD"}}]},
      str(_ct[0]))
check("ツール呼び出しは functionCall（仮の署名つき）",
      _ct[1] == {"role": "model", "parts": [{"text": "調べます"},
                                            {"functionCall": {"name": "look", "args": {"q": "灯台"}}, "thoughtSignature": "sig"}]},
      str(_ct[1]))
check("ツール結果は名前つきの functionResponse で、すぐ後の user とまとまる",
      _ct[2] == {"role": "user", "parts": [{"functionResponse": {"name": "look", "response": {"content": "3つ"}}},
                                           {"text": "ありがとう"}]}, str(_ct[2]))
check("引数が空のツール呼び出しは空の辞書", _ct[3]["parts"] == [{"functionCall": {"name": "look", "args": {}}}], str(_ct[3]))
for _label, _bad in [
    ("URL の画像", [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://x/a.png"}}]}]),
    ("音", [{"role": "user", "content": [{"type": "input_audio", "input_audio": {"data": "AA", "format": "wav"}}]}]),
    ("対応の無いツール結果", [{"role": "tool", "tool_call_id": "zz", "content": "x"}]),
    ("壊れた引数", [{"role": "assistant", "content": "", "tool_calls": [{"id": "c", "function": {"name": "a", "arguments": "{x"}}]}]),
    ("中身の無い user の発言", [{"role": "user", "content": ""}]),
    ("途中の system", [{"role": "user", "content": "a"}, {"role": "system", "content": "b"}]),
    ("同じ道具を1通で並べた呼び出し", [{"role": "assistant", "content": "", "tool_calls": [
        {"id": "a", "function": {"name": "look", "arguments": "{}"}}, {"id": "b", "function": {"name": "look", "arguments": "{}"}}]}]),
]:
    try:
        ear.to_gemini_contents(_bad)
        check(f"写せないもの（{_label}）は _Unconvertible", False)
    except ear._Unconvertible:
        check(f"写せないもの（{_label}）は _Unconvertible", True)
# 黙って返した番（中身も道具の呼び出しも無い assistant）。2026-11 の本番で、これが履歴にあるだけで
# 3時の圧縮で畳まれるまで耳のターンが毎回全文送りになっていた
_silent = [
    {"role": "user", "content": "やあ"},
    {"role": "assistant"},
    {"role": "user", "content": "庭のこと"},
    {"role": "assistant", "content": "見ます", "tool_calls": [{"id": "s1", "type": "function", "function": {"name": "look", "arguments": "{}"}}]},
    {"role": "tool", "tool_call_id": "s1", "content": "雪"},
    {"role": "assistant", "content": ""},
    {"role": "assistant", "content": [{"type": "text", "text": ""}]},
    {"role": "user", "content": "またね"},
]
try:
    _ssp, _sct = ear.to_gemini_contents(_silent)
    check("黙って返した番は空の文字の model の番として同じ位置に残る",
          [c["role"] for c in _sct] == ["user", "model", "user", "model", "user", "model", "user"]
          and _sct[1] == {"role": "model", "parts": [{"text": ""}]}
          and _sct[5] == {"role": "model", "parts": [{"text": ""}, {"text": ""}]}, str(_sct))
except ear._Unconvertible as _e:
    check("黙って返した番は空の文字の model の番として同じ位置に残る", False, str(_e))
check("写す前の履歴は書き換えない", _silent[1] == {"role": "assistant"} and _silent[5] == {"role": "assistant", "content": ""})
_tl = ear.tools_to_gemini([{"type": "function", "function": {"name": "look", "description": "d",
                                                              "parameters": {"type": "object", "properties": {}}}}])
check("道具の定義は functionDeclarations に JSON Schema のまま",
      _tl == [{"functionDeclarations": [{"name": "look", "description": "d",
                                         "parametersJsonSchema": {"type": "object", "properties": {}}}]}], str(_tl))
_aud = {"role": "user", "content": [{"type": "text", "text": "音"}, {"type": "input_audio", "input_audio": {"data": "AA", "format": "wav"}}]}
check("預ける頭は音のメッセージの手前まで", ear._split_point([{"role": "system", "content": "s"}, {"role": "user", "content": "a"}, _aud]) == 2)
check("音が無ければ最後の1通の手前まで", ear._split_point([{"role": "system", "content": "s"}, {"role": "user", "content": "a"}]) == 1)


class _FakeCompletions:
    def __init__(self):
        self.calls = []
        self.fail = []

    async def create(self, **kw):
        self.calls.append(kw)
        if self.fail:
            raise self.fail.pop(0)
        return {"ok": len(self.calls)}


class _FakeClient:
    base_url = "https://example.invalid/v1beta/openai/"
    api_key = "k"

    def __init__(self):
        self.completions = _FakeCompletions()
        self.chat = types.SimpleNamespace(completions=self.completions)


class _Status429(Exception):
    status_code = 429


def make_ear_provider(cache_status=200, cache_tokens=1000, expected=1000, explicit=True):
    p = ear.EarProvider(api_key="k", base_url="https://example.invalid/v1beta/openai/", model="gemini-test",
                        provider="gemini", thinking="off")
    p.client = _FakeClient()
    p.explicit_cache = explicit
    p.explicit_cache_min_tokens = 10
    p.token_counter = types.SimpleNamespace(count_messages=lambda ms: expected, count_text=lambda s: 0)
    p.context_limit_getter = None
    p.native_calls = []

    async def native(method, path, body=None, timeout=180.0):
        p.native_calls.append((method, path, body))
        if method == "POST":
            if cache_status != 200:
                return cache_status, {"error": "x"}
            return 200, {"name": "cachedContents/abc", "usageMetadata": {"totalTokenCount": cache_tokens}}
        return 200, {}
    p._native = native
    return p


_TOOLS = [{"type": "function", "function": {"name": "listen", "description": "d", "parameters": {"type": "object"}}}]
_TURN = [{"role": "system", "content": "上"}, {"role": "system", "content": "記憶"},
         {"role": "user", "content": "やあ"}, {"role": "assistant", "content": "うん"},
         {"role": "user", "content": "聴いて"},
         {"role": "assistant", "content": "聴きます", "tool_calls": [{"id": "c1", "type": "function", "extra_content": _SIG,
                                                                     "function": {"name": "listen", "arguments": "{}"}}]},
         {"role": "tool", "tool_call_id": "c1", "content": "listen → a.wav"},
         _aud]


def _send(p, messages, tools=_TOOLS):
    return asyncio.run(p._create(model=p.model, messages=messages, tools=tools, tool_choice="auto",
                                 max_tokens=10, reasoning_effort="none"))


print(" [7c] 明示キャッシュ: 1回目に預け、以後は預けた頭＋残りで送る")
_p = make_ear_provider()
_send(_p, list(_TURN))
_posts = [c for c in _p.native_calls if c[0] == "POST"]
_sent = _p.client.completions.calls[-1]
check("1回目に1度だけ預ける（音の手前まで・system はまとめて systemInstruction・道具も預ける）",
      len(_posts) == 1 and _posts[0][2]["systemInstruction"] == {"parts": [{"text": "上\n\n記憶"}]}
      and _posts[0][2]["tools"][0]["functionDeclarations"][0]["name"] == "listen" and _posts[0][2]["ttl"] == "600s",
      str(_posts)[:300])
check("送るのは音のメッセージから後ろだけで、道具の定義と tool_choice は送らない",
      _sent["messages"] == [_aud] and "tools" not in _sent and "tool_choice" not in _sent, str(_sent)[:300])
check("預けたものは extra_body の google.cached_content で指す（思考オフはそのまま）",
      _sent["extra_body"] == {"extra_body": {"google": {"cached_content": "cachedContents/abc"}}}
      and _sent["reasoning_effort"] == "none", str(_sent.get("extra_body")))
_more = list(_TURN) + [{"role": "assistant", "content": "きれい"}, {"role": "user", "content": "もう一言"}]
_send(_p, _more)
check("2回目は預け直さず、足された分も一緒に送る",
      len([c for c in _p.native_calls if c[0] == "POST"]) == 1 and _p.client.completions.calls[-1]["messages"] == _more[7:])

print(" [7d] 頭が変わった回は全文で送る（預け直さない）")
_changed = [dict(m) for m in _more]
_changed[2] = {"role": "user", "content": "やあ（畳まれた）"}
_send(_p, _changed)
_last = _p.client.completions.calls[-1]
check("全文（system は1つにまとめて）・道具つきで送る",
      _last["messages"][0] == {"role": "system", "content": "上\n\n記憶"} and len(_last["messages"]) == len(_changed) - 1
      and "tools" in _last and "extra_body" not in _last, str(_last)[:200])
check("預け直さない", len([c for c in _p.native_calls if c[0] == "POST"]) == 1)

print(" [7e] 預けたものを使った送信が 429 以外で失敗 → その回から全文に戻し、預けたものは消す")
_p = make_ear_provider()
_p.client.completions.fail = [RuntimeError("400 cache expired")]
_r = _send(_p, list(_TURN))
_calls = _p.client.completions.calls
check("同じ回のうちに全文で送り直して応答が返る",
      _r == {"ok": 2} and "extra_body" in _calls[0] and "extra_body" not in _calls[1] and "tools" in _calls[1], str(_calls)[:200])
check("預けたものを消し、このターンはもう使わない",
      ("DELETE", "cachedContents/abc", None) in _p.native_calls and _p._xc_off and _p._xc is None)
_send(_p, list(_TURN))
check("次の回も全文・預け直さない",
      "extra_body" not in _p.client.completions.calls[-1] and len([c for c in _p.native_calls if c[0] == "POST"]) == 1)

print(" [7f] 429 はそのまま投げる（core/agent.py が待って送り直す）。預けたものは残す")
_p = make_ear_provider()
_p.client.completions.fail = [_Status429("429 too many")]
try:
    _send(_p, list(_TURN))
    check("429 は投げる", False)
except _Status429:
    check("429 は投げる", True)
check("預けたものは残り、送り直しでそのまま使う", _p._xc is not None and not _p._xc_off)
_send(_p, list(_TURN))
check("送り直しも預けた頭で送り、預け直さない",
      "extra_body" in _p.client.completions.calls[-1] and len([c for c in _p.native_calls if c[0] == "POST"]) == 1)

print(" [7g] 預けられない・写し方が狂っている → 全文で送る")
_p = make_ear_provider(cache_status=500)
_send(_p, list(_TURN))
_send(_p, list(_TURN))
check("預けるのに失敗したら全文で送り、そのターンは試し直さない",
      all("extra_body" not in c for c in _p.client.completions.calls)
      and len([c for c in _p.native_calls if c[0] == "POST"]) == 1)
_p = make_ear_provider(cache_tokens=2000, expected=1000)
_send(_p, list(_TURN))
check("預けた大きさが見積もりと大きく違えば、使わずに消して全文で送る",
      "extra_body" not in _p.client.completions.calls[-1] and ("DELETE", "cachedContents/abc", None) in _p.native_calls)
_p = make_ear_provider(expected=5)
_send(_p, list(_TURN))
check("短い文脈は預けない", not _p.native_calls and "extra_body" not in _p.client.completions.calls[-1])
_p = make_ear_provider(explicit=False)
_send(_p, list(_TURN))
check("明示キャッシュが無効なら預けず、system だけまとめて全文で送る",
      not _p.native_calls and _p.client.completions.calls[-1]["messages"][0]["content"] == "上\n\n記憶")
_p = make_ear_provider()
_send(_p, [{"role": "system", "content": "上"}, {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://x/a.png"}}]}, _aud])
check("写せないものが頭にあれば預けずに全文で送る", not _p.native_calls and "tools" in _p.client.completions.calls[-1])

print(" [7h] 画像を受け付けなかったときの添字は、まとめる前の messages に戻して伝える（core/llm.py の共通処理）")
from core import llm as core_llm  # noqa: E402
from core.llm import ImageRejectedError  # noqa: E402
_orig_fallback = OpenAICompatibleProvider._create_with_fallback
_orig_as_rejected = core_llm._as_image_rejected


async def _raw_fail(self, **kw):
    _raw_fail.sent = kw.get("messages")
    raise RuntimeError("bad image")
OpenAICompatibleProvider._create_with_fallback = _raw_fail
core_llm._as_image_rejected = lambda e: ImageRejectedError(2, 0, e)
try:
    _p = make_ear_provider(explicit=False)
    try:
        _send(_p, list(_TURN))
        check("添字のずれを戻す", False)
    except ImageRejectedError as e:
        check("添字のずれを戻す（system 2つ→1つで 1 ずれる）", e.message_index == 3 and e.image_index == 0, str(e.message_index))
    check("全文で送るときも system は1つにまとまっている",
          sum(1 for m in _raw_fail.sent if m.get("role") == "system") == 1
          and _raw_fail.sent[0]["content"] == "上\n\n記憶", str(_raw_fail.sent[:2]))
finally:
    OpenAICompatibleProvider._create_with_fallback = _orig_fallback
    core_llm._as_image_rejected = _orig_as_rejected

print(" [7m] system をまとめるのは、最後の system 以外を捨てる口だけ（普段の DeepSeek は今まで通り）")
_ds = OpenAICompatibleProvider(api_key="k", base_url="https://example.invalid", model="deepseek-v4-flash", provider="deepseek")
_gm = OpenAICompatibleProvider(api_key="k", base_url="https://example.invalid", model="gemini-3.8-flash", provider="gemini")
_gm2 = OpenAICompatibleProvider(api_key="k", base_url="https://example.invalid", model="gemini-4-argon", provider="custom")
_forced = OpenAICompatibleProvider(api_key="k", base_url="https://example.invalid", model="x", provider="local", single_system=True)
check("DeepSeek はまとめない／Gemini（口でもモデル名でも）はまとめる／設定で個別に指定できる",
      not _ds.single_system and _gm.single_system and _gm2.single_system and _forced.single_system)
OpenAICompatibleProvider._create_with_fallback = _raw_fail
core_llm._as_image_rejected = lambda e: None
try:
    try:
        asyncio.run(_ds._create(model=_ds.model, messages=list(_TURN), max_tokens=10))
    except RuntimeError:
        pass
    check("DeepSeek には system を元の並びのまま送る（柚月の普段の文脈は変えない）", _raw_fail.sent == _TURN)
finally:
    OpenAICompatibleProvider._create_with_fallback = _orig_fallback
    core_llm._as_image_rejected = _orig_as_rejected
_fb = OpenAICompatibleProvider(api_key="k", base_url="https://example.invalid", model="some-model",
                               provider="custom", fallback_model="gemini-3.8-flash")
_fbk = _fb._fallback_kwargs({"model": "some-model", "messages": list(_TURN)})
check("退避先が Gemini なら、退避するときに system をまとめる（本来のモデルはまとめない）",
      not _fb.single_system and sum(1 for m in _fbk["messages"] if m.get("role") == "system") == 1
      and _fbk["model"] == "gemini-3.8-flash", str(_fbk["messages"][:2]))
_dfb = OpenAICompatibleProvider(api_key="k", base_url="https://example.invalid", model="deepseek-v4-flash-vision-exp",
                                provider="deepseek", fallback_model="deepseek-v4-flash")
check("DeepSeek から DeepSeek への退避は元の並びのまま",
      _dfb._fallback_kwargs({"model": "x", "messages": list(_TURN)})["messages"] == _TURN)
_cl = core_llm.create_provider({"provider": "gemini", "model": "gemini-3.8-flash", "api_key": "k"})
check("create_provider で作る本体の口が Gemini でもまとめる", _cl.single_system)

print(" [7j] Gemini 以外の口には、設定を取り違えても預けない")
_p = make_ear_provider()
_p.provider, _p.model = "qwen", "qwen3.8-omni-flash"
_send(_p, list(_TURN))
check("Gemini でなければ預けずに全文で送る", not _p.native_calls and "extra_body" not in _p.client.completions.calls[-1])

print(" [7k] 消すのに失敗しても名前を持ったまま数回試す")
_p = make_ear_provider()
_send(_p, list(_TURN))
_del = [503, 200]


async def _native_flaky(method, path, body=None, timeout=180.0):
    _p.native_calls.append((method, path, body))
    return (_del.pop(0) if _del else 200), {}
_p._native = _native_flaky
asyncio.run(_p.aclose(wait=0))
check("1回目が 503 でも同じ名前でもう一度消しに行く",
      [c for c in _p.native_calls if c[0] == "DELETE"] == [("DELETE", "cachedContents/abc", None)] * 2 and _p._xc is None,
      str(_p.native_calls))


class _FakeStream:
    def __init__(self, chunks, fail_first=None):
        self.chunks = list(chunks)
        self.fail_first = fail_first
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.fail_first is not None:
            e, self.fail_first = self.fail_first, None
            raise e
        if not self.chunks:
            raise StopAsyncIteration
        return self.chunks.pop(0)

    async def close(self):
        self.closed = True


print(" [7l] ストリームの最初の断片で失敗したら、その回から全文で送る")
_p = make_ear_provider()
_bad = _FakeStream(["x"], fail_first=RuntimeError("cache not found"))
_good = _FakeStream(["a", "b"])
_streams = [_bad, _good]


async def _create_stream(**kw):
    _p.client.completions.calls.append(kw)
    return _streams.pop(0)
_p.client.completions.create = _create_stream


async def _stream_once():
    st = await _p._create(model=_p.model, messages=list(_TURN), tools=_TOOLS, tool_choice="auto", max_tokens=10, stream=True)
    got = [c async for c in st]
    await st.close()
    return got
_got = asyncio.run(_stream_once())
_calls = _p.client.completions.calls
check("最初の断片の失敗で全文に切り替わり、全文の応答が届く",
      _got == ["a", "b"] and "extra_body" in _calls[0] and "extra_body" not in _calls[1] and _p._xc_off and _bad.closed,
      f"{_got} {[('extra_body' in c) for c in _calls]}")
_p = make_ear_provider()
_ok = _FakeStream(["a", "b", "c"])


async def _create_ok(**kw):
    _p.client.completions.calls.append(kw)
    return _ok
_p.client.completions.create = _create_ok
_got = asyncio.run(_stream_once())
check("うまくいったときは、先に受け取った断片も含めて全部そのまま流れ、close も元へ届く",
      _got == ["a", "b", "c"] and _ok.closed and "extra_body" in _p.client.completions.calls[0], str(_got))

print(" [7i] 耳を返すと預けたものを消す")
_p = make_ear_provider()
_send(_p, list(_TURN))


async def _release_and_wait():
    a = Agent.__new__(Agent)
    a._turn_llm = _p
    a._ear_turn_id = "t"
    a.context = types.SimpleNamespace(audio_live_turn="t")
    a.logger = None
    a._release_ears("turn_end")
    for _ in range(5):
        await asyncio.sleep(0)
    return a
_a = asyncio.run(_release_and_wait())
check("_release_ears で預けたものが消え、担当は戻る",
      ("DELETE", "cachedContents/abc", None) in _p.native_calls and _a._turn_llm is None and _p._xc is None)
_p2 = make_ear_provider()
ear.schedule_close(_p2)
check("預けていないとき・ループの外では何もしない（例外も出さない）", not _p2.native_calls)
_cfg_real, _key_real = ear.load_ear_config, ear._api_key
ear.load_ear_config = lambda force=False: dict(ear._DEFAULTS, enabled=True, provider="gemini", model="gemini-test",
                                               base_url="https://example.invalid/v1beta/openai/",
                                               explicit_cache=True, explicit_cache_ttl=300)
ear._api_key = lambda cfg: "k"
try:
    _made = _real_create_ear(None)
finally:
    ear.load_ear_config, ear._api_key = _cfg_real, _key_real
check("create_ear_provider は EarProvider を作り、設定の明示キャッシュを持たせる",
      isinstance(_made, ear.EarProvider) and _made.explicit_cache and _made.explicit_cache_ttl == 300
      and getattr(_made, "is_ear", False), type(_made).__name__)
check("明示キャッシュの既定は無効（Gemini 以外・配布版では何もしない）", ear._DEFAULTS["explicit_cache"] is False)

print("[8] WAV は MP3 にしてから耳へ渡す（大きい WAV・numpy が書く小数の WAV も聴ける）")
import base64 as _b64  # noqa: E402
import numpy as _np  # noqa: E402


def write_wav_raw(path: Path, data: bytes, tag: int, channels: int, rate: int, bits: int, extensible: bool = False):
    """標準の wave では書けない形（小数・24bit・拡張形式）も含めて WAV を書く。"""
    block = channels * bits // 8
    if extensible:
        fmt = (struct.pack("<HHIIHH", 0xFFFE, channels, rate, rate * block, block, bits)
               + struct.pack("<HHI", 22, bits, 0) + struct.pack("<H", tag) + b"\x00\x00\x00\x00\x10\x00\x80\x00\x00\xaa\x00\x38\x9b\x71")
    else:
        fmt = struct.pack("<HHIIHH", tag, channels, rate, rate * block, block, bits)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(data)) + data
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)


def tone(seconds, rate, channels):
    tt = _np.arange(int(seconds * rate)) / rate
    x = 0.5 * _np.sin(2 * _np.pi * 440 * tt)
    return _np.repeat(x[:, None], channels, axis=1)


def sent_audio(src):
    """inspect → 参照 → 描き分け、で実際に耳へ渡る部品を取り出す。"""
    inf, er = ear.inspect_audio(str(WS), src)
    if er:
        return inf, er, None
    r = ear.make_audio_ref(inf, "turnM")
    out = ear.render_audio_refs([{"role": "user", "content": [r]}], "turnM", str(WS))
    parts = all_parts(out, "input_audio")
    return inf, None, (parts[0]["input_audio"] if parts else None)


def is_mp3(data: str) -> bool:
    raw = _b64.b64decode(data.split(",", 1)[-1])
    return raw[:3] == b"ID3" or (raw[0] == 0xFF and (raw[1] & 0xE0) == 0xE0)


ear._config_cache = (ear.time.monotonic(), {**dict(ear.load_ear_config(force=True)), "max_audio_bytes": 12_000_000,
                                            "audio_data_uri": False})
if not _HAS_LAME:
    check("lameenc が入っていない（venv で回すこと）", False, "venv\\Scripts\\python.exe tests\\test_ear.py")
else:
    # numpy の書く形（float32・ステレオ・44.1kHz）
    write_wav_raw(WS / "lab_f32.wav", tone(3, 44100, 2).astype("<f4").tobytes(), 3, 2, 44100, 32)
    inf, er, au = sent_audio("lab_f32.wav")
    check("小数の WAV（numpy の既定）も長さが分かる（標準の wave では 0 になっていた）",
          er is None and abs(inf["seconds"] - 3.0) < 0.05, f"{inf} {er}")
    check("小数の WAV は MP3 にして渡す", au is not None and au["format"] == "mp3" and is_mp3(au["data"]), str(au)[:80])
    check("参照には元のファイルの形式が残る（履歴の意味は変えない）", inf["format"] == "wav")

    # 枠を超える大きさの WAV（16bit ステレオ 44.1kHz・80秒＝約14MB。以前は「届ける準備が整いませんでした」になっていた）
    write_wav_raw(WS / "long.wav", (tone(80, 44100, 2) * 32767).astype("<i2").tobytes(), 1, 2, 44100, 16)
    raw_size = (WS / "long.wav").stat().st_size
    inf, er, au = sent_audio("long.wav")
    check("12MB を超える WAV でも聴ける（MP3 にすると枠に収まる）",
          raw_size > 12_000_000 and er is None and au is not None and au["format"] == "mp3"
          and len(_b64.b64decode(au["data"])) < 12_000_000 and inf["bytes"] < 12_000_000, f"{raw_size} {er}")

    # 長い曲はビットレートを下げて収める（192kbps では12MBに収まらない9分の曲）
    write_wav_raw(WS / "nine_min.wav", (tone(540, 16000, 1) * 32767).astype("<i2").tobytes(), 1, 1, 16000, 16)
    inf, er, au = sent_audio("nine_min.wav")
    check("192kbps で収まらない長さはビットレートを下げて収める",
          er is None and au is not None and len(_b64.b64decode(au["data"])) <= 12_000_000, str(er))

    # いろいろな形
    for label, name, data, tag, ch, rate, bits, ext in (
            ("24bit", "b24.wav", b"".join(int(v).to_bytes(3, "little", signed=True)
                                          for v in (tone(1, 48000, 2).ravel() * 8388607).astype(int)), 1, 2, 48000, 24, False),
            ("8bit", "b8.wav", ((tone(1, 22050, 1) * 127) + 128).astype(_np.uint8).tobytes(), 1, 1, 22050, 8, False),
            ("96kHz（LAME が受け付けない周波数）", "r96.wav", (tone(1, 96000, 2) * 32767).astype("<i2").tobytes(), 1, 2, 96000, 16, False),
            ("6ch", "c6.wav", (tone(1, 44100, 6) * 32767).astype("<i2").tobytes(), 1, 6, 44100, 16, False),
            ("拡張形式の小数", "ext.wav", tone(1, 44100, 2).astype("<f4").tobytes(), 3, 2, 44100, 32, True),
            ("float64", "f64.wav", tone(1, 44100, 1).astype("<f8").tobytes(), 3, 1, 44100, 64, False)):
        write_wav_raw(WS / name, data, tag, ch, rate, bits, ext)
        inf, er, au = sent_audio(name)
        check(f"{label} の WAV も MP3 にして渡す",
              er is None and au is not None and au["format"] == "mp3" and is_mp3(au["data"])
              and abs(inf["seconds"] - 1.0) < 0.05, f"{inf} {er}")

    # 元から MP3 のものは作り直さない（劣化が重なるだけ）
    fake_mp3 = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\xff\xfb\x90\x00" + b"\x00" * 4000
    (WS / "song.mp3").write_bytes(fake_mp3)
    inf, er, au = sent_audio("song.mp3")
    check("MP3 はそのまま渡す（作り直さない）",
          er is None and au is not None and au["format"] == "mp3" and _b64.b64decode(au["data"]) == fake_mp3, str(er))

    # 壊れた WAV は落ちずに、今まで通り WAV のまま扱う
    (WS / "broken.wav").write_bytes(b"RIFF\x00\x00\x00\x00WAVEjunk")
    check("壊れた WAV でも例外を出さない（MP3 にできなければ None）",
          ear._wav_to_mp3(WS / "broken.wav", 12_000_000) is None)
    # 壊れた頭でメモリを使い果たさない（Codex 1巡目の指摘）
    write_wav_raw(WS / "hz1.wav", b"\x00\x00" * 10000, 1, 1, 1, 16)
    check("周波数 1Hz のような頭は変換しない（48kHz に直す配列で数 GB を作らない）",
          ear._wav_to_mp3(WS / "hz1.wav", 12_000_000) is None)
    _hdr = bytearray((WS / "b8.wav").read_bytes())
    _hdr[16:20] = struct.pack("<I", 0xFFFFFFFF)   # fmt の大きさを 4GB と申告
    (WS / "hugefmt.wav").write_bytes(bytes(_hdr))
    check("fmt の大きさの申告が壊れていても、その分を読もうとしない",
          ear._wav_header(WS / "hugefmt.wav") is None and ear._wav_to_mp3(WS / "hugefmt.wav", 12_000_000) is None)
    # 低い周波数の長い WAV（Codex 2巡目の指摘: 4kHz・ステレオ・1時間弱で補間の一時配列が約7GB）。
    # いちばん低いビットレートでも枠に収まらない長さは、読み込む前にやめる（頭だけ書いた小さなファイルで確かめる）
    write_wav_raw(WS / "low_long.wav", b"", 1, 2, 4000, 16)
    _ll = bytearray((WS / "low_long.wav").read_bytes())
    _ll[40:44] = struct.pack("<I", 4000 * 4 * 3599)
    (WS / "low_long.wav").write_bytes(bytes(_ll) + b"\x00" * (4000 * 4 * 3599))
    _t0 = ear.time.monotonic()
    check("枠に収まらない長さの WAV は読み込む前にやめる（すぐ返る）",
          ear._wav_to_mp3(WS / "low_long.wav", 12_000_000) is None and ear.time.monotonic() - _t0 < 2.0)
    (WS / "low_long.wav").unlink()
    write_wav_raw(WS / "low4k.wav", (tone(30, 4000, 2) * 32767).astype("<i2").tobytes(), 1, 2, 4000, 16)
    inf, er, au = sent_audio("low4k.wav")
    check("4kHz の WAV も 48kHz に直して MP3 にする（区切って補間しても長さが合う）",
          er is None and au is not None and au["format"] == "mp3" and abs(inf["seconds"] - 30.0) < 0.05, f"{inf} {er}")
    _t24 = _np.array([-8388608, -1, 0, 1, 8388607], dtype=_np.int64)
    write_wav_raw(WS / "s24.wav", b"".join(int(v).to_bytes(3, "little", signed=True) for v in _t24), 1, 1, 44100, 24)
    check("24bit の最小・最大を含む WAV も読めて MP3 にできる",
          ear._wav_header(WS / "s24.wav")["frames"] == 5 and ear._wav_to_mp3(WS / "s24.wav", 12_000_000) is not None)

    # 確かめたあとに枠が小さくなった等で、送る時点で収まらないものは送らない（耳のモデルに断られるだけなので一文にする）
    ear._AUDIO_CACHE.clear()
    _cfg8 = dict(ear._config_cache[1])
    ear._config_cache = (ear.time.monotonic(), {**_cfg8, "max_audio_bytes": 100})
    check("送る時点で枠に収まらない音は送らない（例外も出さない）",
          ear._load_audio_data(str(WS), "song.mp3", 1.0) is None
          and ear._load_audio_data(str(WS), "lab_f32.wav", 3.0) is None)
    ear._config_cache = (ear.time.monotonic(), _cfg8)
    ear._AUDIO_CACHE.clear()

    # data の大きさが実物より大きい（書き出し途中で止まった）WAV も読める分だけ扱う
    good = (tone(1, 44100, 1) * 32767).astype("<i2").tobytes()
    write_wav_raw(WS / "cut.wav", good, 1, 1, 44100, 16)
    _cut = bytearray((WS / "cut.wav").read_bytes())
    _cut[40:44] = struct.pack("<I", len(good) * 10)
    (WS / "cut.wav").write_bytes(bytes(_cut))
    inf, er, au = sent_audio("cut.wav")
    check("data の大きさが実物とずれた WAV も、ある分だけ MP3 にする",
          er is None and au is not None and au["format"] == "mp3" and abs(inf["seconds"] - 1.0) < 0.05, f"{inf} {er}")

    # 変換の道具が無い環境（配布版の古いランタイム）では、今まで通り WAV をそのまま送る
    ear._MP3_CACHE.clear()
    ear._AUDIO_CACHE.clear()
    _saved_lame = sys.modules.get("lameenc")
    sys.modules["lameenc"] = None   # import を失敗させる
    try:
        inf, er, au = sent_audio("lab_f32.wav")
        check("lameenc が無ければ WAV のまま渡す（今までの動き）",
              er is None and au is not None and au["format"] == "wav"
              and _b64.b64decode(au["data"]) == (WS / "lab_f32.wav").read_bytes(), str(er))
        inf, er, au = sent_audio("long.wav")
        check("lameenc が無ければ、大きい WAV は今まで通りオーナーへ回す",
              au is None and er and "せいではありません" in er, str(er))
    finally:
        if _saved_lame is not None:
            sys.modules["lameenc"] = _saved_lame
        else:
            sys.modules.pop("lameenc", None)
        ear._MP3_CACHE.clear()
        ear._AUDIO_CACHE.clear()

    check("変換した MP3 はファイルにしない（workspace に何も増えない）",
          not any(p.suffix == ".mp3" and p.name != "song.mp3" for p in WS.rglob("*")))
ear._config_cache = (0.0, {})

ear.is_enabled = _real_enabled
TMP.cleanup()

print(f"\n{PASSED} passed, {len(FAILED)} failed")
if FAILED:
    print("failed:", FAILED)
    sys.exit(1)
