# test_tool_result_clip.py
"""
ツール結果1件の切り詰め幅（core/agent.py: tool_result_char_limit / clip_tool_result）。

実行: venv\\Scripts\\python.exe tests\\test_tool_result_clip.py
（pytest 不要・自前ランナー。柚月サーバは起動しない）

背景: 2026-09-10 に moltbook の get_post が 56万字（13.5万トークン）を返し、
残量連動の幅（残りトークン×3×0.8 文字）をすり抜けて 75.9万→92.6万トークンに
跳ね、緊急圧縮が2回発動した。以後は絶対幅 TOOL_RESULT_MAX_CHARS も掛ける。
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

# 一時保管（tool_spill）は data_root 配下に書くので、本物の data/ を汚さないよう一時ディレクトリへ向ける
import tempfile
TEST_DATA_ROOT = tempfile.mkdtemp(prefix="cg_spill_test_")
from core.paths import set_data_root  # noqa: E402
set_data_root(TEST_DATA_ROOT)

from core.i18n import init_i18n, t  # noqa: E402
init_i18n({"language": "ja"})
from core.agent import (TOOL_RESULT_MAX_CHARS, TOOL_RESULT_MIN_CHARS,  # noqa: E402
                        tool_result_char_limit, clip_tool_result)

passed = 0
failed = 0


def check(cond, name, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ok   {name}")
    else:
        failed += 1
        print(f"  FAIL {name} {detail}")


MAX_TOKENS = 1_000_000

print("[1] 幅の計算")
# 事故当時: 75.9万トークン使用 → 残り 24.1万 → 旧式なら 57.8万字まで通していた
lim = tool_result_char_limit(759_000, MAX_TOKENS)
check(lim == TOOL_RESULT_MAX_CHARS, f"残量が多いときは絶対幅 {TOOL_RESULT_MAX_CHARS:,} 字で止まる", str(lim))
check(TOOL_RESULT_MAX_CHARS <= 100_000, "絶対幅は 10万字（85%→90% の余白 5万トークンの半分程度）以下")
# 残量が少ないときは残量連動が効く
lim = tool_result_char_limit(990_000, MAX_TOKENS)
check(lim == max(TOOL_RESULT_MIN_CHARS, int(10_000 * 3 * 0.8)), "残量が少ないときは残量連動", str(lim))
# 残量ゼロ・マイナスでも最低幅
check(tool_result_char_limit(1_000_000, MAX_TOKENS) == TOOL_RESULT_MIN_CHARS, "残量ゼロで最低幅")
check(tool_result_char_limit(1_200_000, MAX_TOKENS) == TOOL_RESULT_MIN_CHARS, "残量マイナスでも最低幅（負にならない）")

print("[2] 切り詰め")
small = "a" * 1000
check(clip_tool_result(small, 759_000, MAX_TOKENS) == small, "幅以内はそのまま")
giant = "b" * 562_403
out = clip_tool_result(giant, 759_000, MAX_TOKENS)
check(len(out) < 90_000, f"56万字の事故が {len(out):,} 字に収まる")
head = t("agent_tool_result_clipped_head", shown=f"{TOOL_RESULT_MAX_CHARS:,}", total=f"{len(giant):,}")
check(out.startswith(head) and "{{t:" not in head, "先頭に「途中までで全部ではない」と全体・載せた文字数が付く")
check("562,403" in head and "80,000" in head, "全体の文字数と載せた文字数が数字で入る")
check(out[len(head):].startswith("b" * TOOL_RESULT_MAX_CHARS), "本文の先頭は保たれる")
note = out[len(head) + TOOL_RESULT_MAX_CHARS:]
check("{{t:" not in note and "続き" in note, "末尾に続きの説明が付く（i18n 解決済み）")
check("read_more" in note, "道具が分からなくても、保管した全文を read_more で読めると案内する")
for w in ("上限", "制限", "超過", "控え", "注意", "無駄", "負荷"):
    check(w not in head, f"先頭の一言に「{w}」が無い")

print("[2b] 一時保管と read_more")
import asyncio
import re as _re
import core.tools as tools
spill_dir = os.path.join(TEST_DATA_ROOT, "data", "tool_spill")
m = _re.search(r'id="([0-9a-f]{6})"', out)
check(m is not None, "省いた結果の案内に保管 id が入る", out[-300:])
spill_id = m.group(1) if m else ""
check(os.path.exists(os.path.join(spill_dir, f"{spill_id}.txt")), "切る前の全文が data/tool_spill に保管される")
check(open(os.path.join(spill_dir, f"{spill_id}.txt"), encoding="utf-8").read() == giant, "保管した全文は元と同じ")
check(os.path.join(REPO_ROOT, "data") not in spill_dir, "保管先は data_root 配下（本物の data/ ではない）")
# read_more で続きが読める（1行の巨大テキストなので start_line=1 で全文 → また省かれて同じ id が案内される）
more = asyncio.run(tools._tool_read_more(None, {"id": spill_id}))
check(more == giant, "read_more は保管した全文を返す")
again = clip_tool_result(more, 759_000, MAX_TOKENS, tool_name="read_more", arguments={"id": spill_id})
check(f'id="{spill_id}"' in again[-300:], "read_more の結果が省かれても同じ id が案内される（保管し直さない）")
check(len(os.listdir(spill_dir)) == 1, "read_more の結果は保管し直さない")
# 複数行のテキスト: 案内された start_line から read_more すると、切れた行から続く
lines_text = "\n".join(f"line {i}" for i in range(1, 20001))
out_l = clip_tool_result(lines_text, 759_000, MAX_TOKENS, tool_name="read_file", arguments={"path": "memory/layer1.md"})
m2 = _re.search(r'id="([0-9a-f]{6})" と start_line=(\d+)', out_l)
check(m2 is not None, "read_file の省略も read_more で案内される", out_l[-300:])
sid2, nl = m2.group(1), int(m2.group(2))
rest = asyncio.run(tools._tool_read_more(None, {"id": sid2, "start_line": nl}))
check(rest.split("\n", 1)[1].startswith(f"line {nl}\n"), f"start_line={nl} から続きが読める（切れた行を含む）", rest[:120])
check(rest.endswith("line 20000") and "全 20000 行" in rest, "最後まで読める")
# 無い id は、直し方つきで伝える
missing = asyncio.run(tools._tool_read_more(None, {"id": "zzzzzz"}))
check("zzzzzz" in missing and "もう一度" in missing, "無い id は元の道具を呼び直す案内になる", missing)
check("{{t:" not in asyncio.run(tools._tool_read_more(None, {"id": "../x"})), "パス文字の id は弾く")
# 掃除: SPILL_KEEP 件を超えた古いものから消える
for _ in range(tools.SPILL_KEEP + 5):
    clip_tool_result("q" * 100_000, 759_000, MAX_TOKENS, tool_name="fetch_url", arguments={"url": "u"})
check(len(os.listdir(spill_dir)) <= tools.SPILL_KEEP, f"保管は {tools.SPILL_KEEP} 件まで（{len(os.listdir(spill_dir))} 件）")

print("[3] 道具ごとの続きの読み方")
# read_file: 載せた分の最後の行番号から読み直せる
lines_text = "\n".join(f"line {i}" for i in range(1, 20001))  # 約 20 万字
out = clip_tool_result(lines_text, 759_000, MAX_TOKENS, tool_name="read_file", arguments={"path": "memory/layer1.md"})
shown_body = out[len(t("agent_tool_result_clipped_head", shown=f"{TOOL_RESULT_MAX_CHARS:,}", total=f"{len(lines_text):,}")):][:TOOL_RESULT_MAX_CHARS]
next_line = shown_body.count("\n") + 1
check(f"start_line={next_line}" in out and "read_more" in out, f"read_file の省略は read_more の start_line={next_line} で続きを案内する")
check("20000 行" in out, "全体の行数を伝える", out[-200:])
# start_line=5001 から読んで省かれた場合も、案内先は新しく保管した結果（1行目から数える）なので、
# 保管の中の行番号になる。以前は元のファイルの 5000 を足していて、保管を大きく読み飛ばしていた
# （2026-09-19 Codex 指摘で直した）
out2 = clip_tool_result(lines_text, 759_000, MAX_TOKENS, tool_name="read_file", arguments={"path": "x", "start_line": 5001})
check(f"start_line={next_line}" in out2 and "read_more" in out2,
      "start_line 指定から読んだときも、案内は保管の中の行番号（元ファイルの番号を足さない）")
# run_program: read_more に加えて、その道具の cursor も添える
out3 = clip_tool_result("x" * 100_000, 759_000, MAX_TOKENS, tool_name="run_program", arguments={"app_name": "moltbook"})
check("read_more" in out3[-400:] and "moltbook" in out3[-400:] and "cursor" in out3[-400:], "サテライトは read_more と limit / cursor の両方を案内する")
# fetch_url: read_more に加えて tsukimi_browser
out4 = clip_tool_result("x" * 100_000, 759_000, MAX_TOKENS, tool_name="fetch_url", arguments={"url": "https://example.com"})
check("read_more" in out4[-400:] and "tsukimi_browser" in out4[-400:], "Web 取得は read_more と tsukimi_browser の両方を案内する")
# 保管に失敗したときは、手段の有無を正直に言う
_orig_spill = tools.spill_tool_result
import core.agent as agent_mod
agent_mod.spill_tool_result = lambda text: None
out5 = clip_tool_result("x" * 100_000, 759_000, MAX_TOKENS, tool_name="recall", arguments={})
check("read_more" not in out5[-300:] and "手段が無い" in out5[-300:], "保管できず手段も無い道具では、無いと正直に言う")
out6 = clip_tool_result(lines_text, 759_000, MAX_TOKENS, tool_name="read_file", arguments={"path": "x"})
check("read_file" in out6[-300:] and "start_line=" in out6[-300:], "保管できなくても read_file は行範囲で案内する")
out7 = clip_tool_result("c" * 100_000, 759_000, MAX_TOKENS, tool_name="read_file", arguments={"path": "x"})
check("read_file" in out7[-300:] and "start_char=80001" in out7[-300:],
      "保管できず改行の無い1行でも、read_file の文字の位置で案内する")
agent_mod.spill_tool_result = _orig_spill

print("[4] read_file の行範囲")
import core.tools as tools
text = "\n".join(f"L{i}" for i in range(1, 11)) + "\n"
check(tools._read_file_range(text, "f.md", None, None) == text, "範囲指定なしはそのまま")
r = tools._read_file_range(text, "f.md", 3, 5)
check(r.endswith("L3\nL4\nL5\n") and "3〜5" in r and "全 10 行" in r, "3〜5 行目を見出しつきで返す", r)
r = tools._read_file_range(text, "f.md", 8, None)
check(r.endswith("L8\nL9\nL10\n") and "8〜10" in r, "end_line 省略は最後まで")
r = tools._read_file_range(text, "f.md", "4", "4")
check(r.endswith("L4\n"), "文字列の数字も受ける")
r = tools._read_file_range(text, "f.md", 11, None)
check("全 10 行" in r and "start_line" in r, "範囲外の開始行は、直し方つきで伝える", r)
r = tools._read_file_range(text, "f.md", 0, 200)
check(r.endswith(text) and "1〜10" in r, "範囲外の端は丸める")
for w in ("上限", "制限", "超過", "控え", "注意", "無駄", "負荷"):
    check(w not in note, f"一言に「{w}」が無い（柚月に節制を求めない）")
check("続き" in note and "start_char=80001" in note,
      "改行の無い1行の途中で切れたら、文字の位置で続きを案内する（行では同じ所を読み続けてしまう）")
check("生ログ" not in note and "log_search" not in note, "生ログに全文が残るという約束をしない（生ログには柚月が読んだ形＝省略後が残る）")

print()
print(f"passed={passed} failed={failed}")
sys.exit(1 if failed else 0)
