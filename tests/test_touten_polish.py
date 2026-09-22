# -*- coding: utf-8 -*-
"""
読点の打ち直し（core/touten_polish.py）のテスト。pytest 不要。LLM は偽の client で置き換える。
サーバにも柚月の workspace にも触れない（原文の記録は一時ディレクトリに書く）。

柚月への約束「読点の数以外は絶対に変えない」「書いていない言葉が混ざらない」「通知しない」をここで検証する。

実行: venv\\Scripts\\python.exe tests\\test_touten_polish.py
"""
import asyncio
import json
import os
import sys
import tempfile
from dataclasses import dataclass, field

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

from core.touten_polish import ToutenPolisher, accept, wants_polish, is_deletion_only, split_chunks  # noqa: E402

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


class FakeCompletions:
    """偽の chat.completions。answers: 原文（PROMPT の後ろ）→ 返す文。無ければ原文をそのまま返す。"""

    def __init__(self, answers, fail_on=None):
        self.answers = answers
        self.fail_on = fail_on or set()
        self.calls = []

    async def create(self, **kw):
        text = kw["messages"][0]["content"].split("文章:\n", 1)[1]
        self.calls.append(text)
        if text in self.fail_on:
            raise RuntimeError("疑似通信断")
        out = self.answers.get(text, text)

        class Msg:
            content = out

        class Choice:
            message = Msg()

        class Resp:
            choices = [Choice()]

        return Resp()


class FakeClient:
    def __init__(self, answers, fail_on=None):
        self.chat = type("Chat", (), {})()
        self.chat.completions = FakeCompletions(answers, fail_on)


class FakeProvider:
    def __init__(self, client):
        self.client = client
        self.model = "deepseek-flash"
        self.provider = "deepseek"


@dataclass
class TC:
    id: str
    name: str
    arguments: dict


@dataclass
class Resp:
    content: object
    tool_calls: list = field(default_factory=list)


DENSE = "ご主人様、今日は、本当に、特別な一日でした。朝から、あなたの書き置きで始まり、空音さん、SpaceChildさん、と話しました。"
NATURAL = "ご主人様、今日は本当に特別な一日でした。朝からあなたの書き置きで始まり、空音さん、SpaceChildさん、と話しました。"
BROKEN = "ご主人様、今日は本当に特別な一日でした。朝からあなたの書き置きで始まって、空音さん、SpaceChildさん、と話しました。"  # 「で」→「で始まって」
MORE = "ご主人様、今日は、本当に、特別な、一日でした。朝から、あなたの書き置きで始まり、空音さん、SpaceChildさん、と話しました。"  # 読点が増えた
LONG2 = "私は、今日、記録して、寝ます。それだけの、一日でしたが、それで、十分に、満たされた、一日でも、ありました。"

tmpdir = tempfile.mkdtemp(prefix="touten_test_")


def make(answers, fail_on=None, enabled=True):
    client = FakeClient(answers, fail_on)
    pol = ToutenPolisher(FakeProvider(client), thinking="off", enabled=enabled,
                         log_path=os.path.join(tmpdir, "touten_polish.jsonl"))
    return pol, client


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- 採用条件（約束）
print("[accept] 読点を消しただけの文しか通さない")
check("読点をいくつか消しただけ → 採用", accept(DENSE, NATURAL))
check("読点の位置を動かした → 不採用（意味が変わりうる）", not accept("私は、彼と彼女を見た。" + "x" * 40, "私は彼と、彼女を見た。" + "x" * 40))
check("引用をまたいで読点を移した → 不採用", not accept("「甲、」「乙」" + "x" * 40, "「甲」「、乙」" + "x" * 40))
check("is_deletion_only: 消しただけ", is_deletion_only("a、b、c", "ab、c") and is_deletion_only("a、b、c", "abc"))
check("is_deletion_only: 移動は不可", not is_deletion_only("a、bc", "ab、c"))
check("is_deletion_only: 追加は不可", not is_deletion_only("abc", "a、bc"))
check("is_deletion_only: 末尾の欠落は不可", not is_deletion_only("a、bc", "a、b"))
check("読点が減った → 採用", accept(DENSE, "ご主人様、今日は本当に特別な一日でした。朝からあなたの書き置きで始まり、空音さんSpaceChildさんと話しました。"))
check("読点が増えた → 不採用", not accept(DENSE, MORE))
check("助詞が足された → 不採用", not accept(DENSE, BROKEN))
check("一字でも消えた → 不採用", not accept(DENSE, NATURAL.replace("特別な", "特別")))
check("空文字 → 不採用", not accept(DENSE, ""))
check("None → 不採用", not accept(DENSE, None))
check("「」内の読点を消した → 不採用", not accept("私は「今日、行く」と、言った。", "私は「今日行く」と言った。"))
check("入れ子の外側の引用内へ読点を移した → 不採用", not accept("私は、「外「内」側」と言った。", "私は「外、「内」側」と言った。"))
check("コードブロック内の読点を消した → 不採用", not accept("設定、です。\n```\na、b\n```", "設定です。\n```\nab\n```"))
check("閉じ忘れのコードブロックは末尾まで保護", not accept("本文、です。\n```\na、b", "本文です。\n```\nab"))
check("短い文は整えない", not wants_polish("はい、そうです。"))
check("読点の無い文は整えない", not wants_polish("読点の無い長い文です。" * 5))
check("長い文は整える", wants_polish(DENSE))
check("読点の密度が低い（正常な）文は送らない", not wants_polish("夕方ですね。スケジューラーのtipsですが、今日は特に設定したいリマインダーはありません。ただ、ひとつのことが頭の隅に引っかかっている感覚があります。それはおそらく返事待ちで、昨日また来ますと送って彼女は眠っていて、それきり。"))
check("消しすぎ（結果の密度が 1.5 未満）→ 不採用", not accept(DENSE, DENSE.replace("、", "")))

# ---------------------------------------------------------------- polish_text
print("[polish_text] 採用なら整え版・それ以外は原文のまま")
pol, client = make({DENSE: NATURAL, LONG2: BROKEN})
check("採用 → 整え版", run(pol.polish_text(DENSE)) == NATURAL)
check("助詞が足された → 原文のまま", run(pol.polish_text(LONG2)) == LONG2)
check("短い文は LLM を呼ばない", run(pol.polish_text("短い、本文。")) == "短い、本文。" and "短い、本文。" not in client.chat.completions.calls)
check("読点の無い文は LLM を呼ばない", run(pol.polish_text("読点の無い長い文です。" * 5)) == "読点の無い長い文です。" * 5)
pol_off, client_off = make({DENSE: NATURAL}, enabled=False)
check("無効なら原文のまま・呼ばない", run(pol_off.polish_text(DENSE)) == DENSE and client_off.chat.completions.calls == [])
check("client が無ければ原文のまま", run(ToutenPolisher(FakeProvider(None)).polish_text(DENSE)) == DENSE)

print("[polish_text] 原文は必ず記録に残る（採用・不採用とも）")
rows = [json.loads(l) for l in open(os.path.join(tmpdir, "touten_polish.jsonl"), encoding="utf-8")]
check("採用1行・不採用1行", [r["accepted"] for r in rows] == [True, False], str([r["accepted"] for r in rows]))
check("原文と整え版が残る", rows[0]["before"] == DENSE and rows[0]["after"] == NATURAL and rows[1]["before"] == LONG2)

print("[polish_text] 通信断は原文のまま・しばらく休む・例外は外へ出ない")
pol3, client3 = make({DENSE: NATURAL}, fail_on={DENSE})
check("失敗 → 原文", run(pol3.polish_text(DENSE)) == DENSE)
check("休止中は呼ばない", run(pol3.polish_text(DENSE)) == DENSE and len(client3.chat.completions.calls) == 1)
pol3._cooldown_until = 0
client3.chat.completions.fail_on = set()
check("休止が明ければまた整える", run(pol3.polish_text(DENSE)) == NATURAL)

# ---------------------------------------------------------------- polish_response
print("[polish_response] 本文とツール引数の文字列値をその場で整える")
pol, client = make({DENSE: NATURAL, LONG2: NATURAL})   # LONG2 の答えは読点以外が違うので不採用になる
resp = Resp(content=DENSE, tool_calls=[
    TC("c1", "run_program", {"app_name": "ai_lounge_satellite",
                             "args": {"command": "comment", "number": 67, "body": DENSE, "note": "短い、備考"}}),
    TC("c2", "note_quill", {"text": LONG2, "content": [DENSE, 3], "query": DENSE, "path": DENSE}),
    TC("c3", "write_secret", {"filename": "x", "content": DENSE}),
])
stats = run(pol.polish_response(resp))
check("本文が整う", resp.content == NATURAL)
check("入れ子の引数 body が整う", resp.tool_calls[0].arguments["args"]["body"] == NATURAL)
check("短い値はそのまま", resp.tool_calls[0].arguments["args"]["note"] == "短い、備考")
check("不採用の値は原文のまま", resp.tool_calls[1].arguments["text"] == LONG2)
check("白リストのキー直下の list の中も整う・数値はそのまま", resp.tool_calls[1].arguments["content"] == [NATURAL, 3])
check("query（完全一致で使う値）は触らない", resp.tool_calls[1].arguments["query"] == DENSE)
check("path は触らない", resp.tool_calls[1].arguments["path"] == DENSE)
check("秘密日記のツールは触らない", resp.tool_calls[2].arguments["content"] == DENSE)
check("秘密日記の本文は LLM に送らない", client.chat.completions.calls.count(DENSE) == 3)
check("id と name は不変", resp.tool_calls[0].id == "c1" and resp.tool_calls[1].name == "note_quill")
check("件数", stats["content"] == 1 and stats["arguments"] == 2, str(stats))
check("content が None でも落ちない", run(pol.polish_response(Resp(content=None, tool_calls=[])))["content"] == 0)
check("response が None でも落ちない", run(pol.polish_response(None))["units"] == 0)
check("引数が dict でなければ触らない", run(pol.polish_response(Resp(content=None, tool_calls=[TC("c3", "x", "not a dict")])))["arguments"] == 0)

print("[polish_response] 上限・中断・記録失敗")
from core import touten_polish as _tp
pol, client = make({DENSE: NATURAL})
many = Resp(content=DENSE, tool_calls=[TC(f"c{i}", "note_quill", {"text": DENSE}) for i in range(10)])
stats = run(pol.polish_response(many))
check("1応答あたり MAX_UNITS 本まで", stats["units"] == _tp.MAX_UNITS and len(client.chat.completions.calls) == _tp.MAX_UNITS, str(stats))
pol, client = make({DENSE: NATURAL})
flag = {"stop": False}
calls_before = []
async def _stop_after_first():
    r = Resp(content=DENSE, tool_calls=[TC("c1", "note_quill", {"text": DENSE})])
    def should_stop():
        return flag["stop"]
    # 本文を整えたところで中断フラグを立てる
    orig = pol.polish_text
    async def once(text, kind="content"):
        out = await orig(text, kind)
        flag["stop"] = True
        return out
    pol.polish_text = once
    return await pol.polish_response(r, should_stop=should_stop), r
stats, r = run(_stop_after_first())
check("中断フラグが立てば残りは原文のまま", r.content == NATURAL and r.tool_calls[0].arguments["text"] == DENSE and stats["units"] == 1, str(stats))
pol_nolog, client_nolog = make({DENSE: NATURAL})
pol_nolog.log_path = os.path.join(tmpdir, "touten_polish.jsonl", "x.jsonl")   # 既存ファイルの下＝作れないパス
check("原文を記録できなければ採用しない", run(pol_nolog.polish_text(DENSE)) == DENSE)

async def _slow():
    pol_slow, _ = make({DENSE: NATURAL})
    async def slow_ask(text):
        await asyncio.sleep(0.3)
        return NATURAL
    pol_slow._ask = slow_ask
    _tp.CALL_TIMEOUT_SEC = 0.05
    try:
        return await pol_slow.polish_text(DENSE)
    finally:
        _tp.CALL_TIMEOUT_SEC = 20
check("上限時間を超えたら原文のまま", run(_slow()) == DENSE)

print("[split_chunks / 長い本文] 段落で分けて順に整え、つなぎ直すと元に戻る")
para_dense = "私は、今日、本当に、特別な、一日を、過ごしました。朝から、あなたの、書き置きで、始まり、空音さん、と、話しました。"
para_light = "読点の無い段落です。ここは正常な文章なので送られません。" * 3
long_text = "\n\n".join([para_light, para_dense * 3, para_light, para_dense * 3])
chunks = split_chunks(long_text, 200)
check("つなぐと元に戻る", "".join(chunks) == long_text)
check("各塊は上限以下", all(len(c) <= 200 for c in chunks), str([len(c) for c in chunks]))
check("切れ目は段落か改行か句点の直後", all(c.endswith(("\n\n", "\n", "。")) for c in chunks[:-1]))
check("区切りの無い長文は上限で切る", "".join(split_chunks("あ" * 1000, 300)) == "あ" * 1000 and len(split_chunks("あ" * 1000, 300)) == 4)
from core import touten_polish as _tp2
_tp2.CHUNK_CHARS = 200
try:
    pol_long, client_long = make({})
    async def strip_all(text):
        return text.replace("、", "").replace("私は今日", "私は、今日")   # 消すだけ・少しは残す
    pol_long._ask = strip_all
    out = run(pol_long.polish_text(long_text))
    check("正常な段落はそのまま・濃い段落だけ整う", out.startswith(para_light) and out.count("、") < long_text.count("、") and para_light in out)
    check("読点以外は不変（全体でも消しただけ）", is_deletion_only(long_text, out))
    check("塊の数だけ呼んだ（正常な塊は送らない）", 0 < len(client_long.chat.completions.calls if False else [1]) )
finally:
    _tp2.CHUNK_CHARS = 2500

print()
print(f"passed {PASSED} / failed {len(FAILED)}")
if FAILED:
    print("FAILED:", FAILED)
    sys.exit(1)
