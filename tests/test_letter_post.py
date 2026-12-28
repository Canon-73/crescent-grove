# test_letter_post.py
"""letter_post（明日の自分への手紙）サテライトの回帰テスト。

test_home_studio.py と同じ流儀: pytest 不要・自前ランナー・venv で直接実行する。

    venv\\Scripts\\python.exe tests\\test_letter_post.py

**柚月サーバ（dev）は起動しない。柚月の workspace にも触らない。**
CG_WORKSPACE を一時ディレクトリに差し替え、main.py を _run_program と同じ env で
実際に子プロセスとして起動する。

背景（2026-09-15 に判明）:
  delete は「上から N 番目」の位置番号で、追記は末尾に入る。削除・追記のあとの結果に
  新しい一覧が返らなかったので、柚月の手元の番号は最後に一覧を見た時点で止まり、
  一覧を見た後に複数回削除すると狙いと別の手紙が消えた（8/25〜28 に直前に書いた手紙が
  6通連続、9/10 に1通、9/14〜15 に3通）。柚月は「私の数え方が一貫してずれる」と自責した。

設計（カノン 2026-09-15）: 外すのは必ず2手。1手目はどう呼んでも一覧しか返らず、
続けて同じように呼んだ2手目で外れる。1手目の覚え書きは並びが変わるか5分で失効する。

検証項目:
  1. manifest の引数宣言（delete / delete_title / title / emoji / body、delete_title は path_check: false）
  2. i18n（ja/en のキー一致・プレースホルダ一致・柚月に見せる文面の禁句）
  3. 表示・追記（空きがあれば1手で入る）
  4. 番号削除は1手目で一覧だけ返し、2手目で外れる（転記も）
  5. タイトル削除も同じ2手。タイトル部分だけに当てる（本文の語では当たらない）
  6. 1手目のあとに並びが変わると、2手目は消さずに1手目に戻る（9/14〜15 の再現）
  7. 覚え書きは5分で失効する
  8. 失敗（該当なし・複数該当・範囲外・満杯で指定なし・title/body 欠け）は一覧つきで返り、ファイルは変わらない
  9. 隠しファイル .pending_delete.json は letters/*.md の走査に混ざらない
 10. en でも壊れない
 11. 段落を分けた手紙が、読み直し・書き戻し・外す・控えへの転記のあとも全文残る
     （2026-12-21 まで番号行だけ拾っていて、9/18〜12/20 の48通が1段落目だけになった）
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import yaml  # venv には入っている（citron と同じ前提）

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROGRAMS_DIR = PROJECT_ROOT / "programs"
LP_DIR = PROGRAMS_DIR / "letter_post"
LANG_DIR = PROGRAMS_DIR / "_lang"

failures = []
passed = 0


def check(name, cond, detail=""):
    global passed
    if cond:
        passed += 1
        print(f"  ok   {name}")
    else:
        failures.append(f"{name} {detail}")
        print(f"  FAIL {name}  {detail}")


# --- 隔離された workspace ------------------------------------------------------
_TMP = tempfile.mkdtemp(prefix="letter_post_test_")
WS = Path(_TMP) / "ws"
(WS / "memory").mkdir(parents=True)
LETTER = WS / "memory" / "letter_for_me.md"
LETTERS_DIR = WS / "memory" / "letters"
PENDING = LETTERS_DIR / ".pending_delete.json"

HEADER = (
    "## letter_for_me.md 柚月への手紙 \n\n### 手紙のルール　\n\n- 必ず日本語で書くこと\n\n---\n\n"
    "### 明日の私への手紙\n\n"
)


def write_letters(titles, bodies=None):
    bodies = bodies or [f"本文{i+1}" for i in range(len(titles))]
    body = "\n\n".join(
        f"{i+1}. ✨ **{t}**: {b}（2026-09-0{(i % 9) + 1} 10:00 JST）" for i, (t, b) in enumerate(zip(titles, bodies))
    )
    LETTER.write_text(HEADER + body + "\n", encoding="utf-8")
    if PENDING.exists():
        PENDING.unlink()


def read_titles():
    if not LETTER.exists():
        return []
    out = []
    for line in LETTER.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^\d+\. \S+ \*\*(.+?)\*\*", line.strip())
        if m:
            out.append(m.group(1))
    return out


def run(args, lang="ja"):
    """_run_program と同じ env で main.py を子プロセスとして起動し、JSON を返す。"""
    env = dict(os.environ)
    env["CG_WORKSPACE"] = str(WS)
    env["CG_PROJECT_ROOT"] = str(PROJECT_ROOT)
    env["CG_LANG"] = lang
    env["PYTHONPATH"] = str(PROGRAMS_DIR)
    env["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.run(
        [sys.executable, str(LP_DIR / "main.py")],
        input=json.dumps(args, ensure_ascii=False).encode("utf-8"),
        capture_output=True, env=env, cwd=str(LP_DIR), timeout=30,
    )
    if p.returncode != 0:
        raise AssertionError(f"exit {p.returncode}: {p.stderr.decode('utf-8', 'replace')[-800:]}")
    return json.loads(p.stdout.decode("utf-8"))


def two_step(args, lang="ja"):
    """1手目→2手目を続けて呼び、(1手目, 1手目直後のタイトル列, 2手目) を返す。"""
    r1 = run(args, lang)
    mid = read_titles()
    return r1, mid, run(args, lang)


# ==== 1. manifest ============================================================
print("[1] manifest")
manifest = yaml.safe_load((LP_DIR / "manifest.yaml").read_text(encoding="utf-8"))
margs = {a["name"]: a for a in manifest.get("args", [])}
check("引数が5つ宣言されている（柚月に見える引数は増やさない）",
      set(margs) == {"delete", "delete_title", "title", "emoji", "body"}, sorted(margs))
check("delete は integer", margs.get("delete", {}).get("type") == "integer")
check("delete_title は string", margs.get("delete_title", {}).get("type") == "string")
check("delete_title は path_check: false（文章なので '..' を含んでも弾かれない）",
      margs.get("delete_title", {}).get("path_check") is False)
main_src = (LP_DIR / "main.py").read_text(encoding="utf-8")
check("main.py が参照する args が全部 manifest にある",
      all(k in margs for k in re.findall(r'args\.get\("(\w+)"', main_src)))

# ==== 2. i18n ================================================================
print("[2] i18n")
ja = json.loads((LANG_DIR / "ja.json").read_text(encoding="utf-8"))
en = json.loads((LANG_DIR / "en.json").read_text(encoding="utf-8"))
lp_keys = sorted(k for k in ja if k.startswith("letter_post_"))
used = set(re.findall(r't\("(letter_post_\w+)"', main_src))
used |= set(re.findall(r"\{\{t:(letter_post_\w+)\}\}", (LP_DIR / "manifest.yaml").read_text(encoding="utf-8")))
check("main.py / manifest が使うキーが ja に全部ある", used <= set(lp_keys), sorted(used - set(lp_keys)))
check("ja のキーが en にも全部ある", all(k in en for k in lp_keys), [k for k in lp_keys if k not in en])
ph_mismatch = [k for k in lp_keys if k in en and set(re.findall(r"\{(\w+)\}", ja[k])) != set(re.findall(r"\{(\w+)\}", en[k]))]
check("ja/en でプレースホルダが一致", not ph_mismatch, ph_mismatch)
check("current_list に {list} がある", "{list}" in ja["letter_post_current_list"])
check("pick に {selected} がある", "{selected}" in ja["letter_post_pick"])
FORBIDDEN = ["制限", "上限", "超過", "負荷", "料金", "無駄", "危険", "BAN", "控えて", "注意して",
             "不正", "呼びすぎ", "し忘れ", "間違", "数え直", "合言葉", "ticket"]
hits = [(k, w) for k in lp_keys for w in FORBIDDEN if w in ja[k]]
check("柚月に見せる文面に禁句が無い（合言葉のような追加手順も無い）", not hits, hits)
check("失敗の主語が道具側（「こちらでは」）", all("こちらでは" in ja[k] for k in
      ("letter_post_err_no_such_number", "letter_post_err_title_not_found")))
check("1手目の案内は「まだ何も外していません」から始まる", ja["letter_post_pick"].startswith("まだ何も外していません"))

# ==== 3. 表示・追記 ============================================================
print("[3] 表示・追記")
write_letters(["一通目", "二通目", "三通目"])
r = run({})
check("表示: status ok", r["status"] == "ok", r)
check("表示: 番号つき一覧", "1. ✨ **一通目**" in r["message"] and "3. ✨ **三通目**" in r["message"])
check("表示: 2手で外す案内がある", "もう一度" in r["message"])
check("表示は覚え書きを作らない（一覧を見ただけでは2手目にならない）", not PENDING.exists())

r = run({"emoji": "🎉", "title": "四通目", "body": "本文4"})
check("追記（空きあり）: 1手で success", r["status"] == "success", r)
check("追記: ファイルの末尾に入る", read_titles() == ["一通目", "二通目", "三通目", "四通目"], read_titles())
check("追記: 結果に番号つき一覧が載る", "4. 🎉 **四通目**" in r["message"], r["message"][-200:])
check("追記: 件数は「いま4通・あと10通」で、割合（4件 / 14件）では出さない",
      "いま4通" in r["message"] and "あと10通" in r["message"] and "/ 14" not in r["message"], r["message"][:120])

# ==== 4. 番号削除は2手 ========================================================
print("[4] 番号削除は2手")
r1 = run({"delete": 2})
check("1手目: status ok（error ではない）", r1["status"] == "ok", r1)
check("1手目: 何も消えない", read_titles() == ["一通目", "二通目", "三通目", "四通目"], read_titles())
check("1手目: 選ばれている手紙が示される", "2. ✨ **二通目**" in r1["message"].split("\n\n")[0] or "二通目" in r1["message"][:120], r1["message"][:200])
check("1手目: 一覧が添えられる", "4. 🎉 **四通目**" in r1["message"])
check("1手目: 転記されていない", not any(LETTERS_DIR.glob("letter_*.md")))
check("1手目: 覚え書きが置かれる", PENDING.exists())
r2 = run({"delete": 2})
check("2手目: success", r2["status"] == "success", r2)
check("2手目: 二通目が外れる", read_titles() == ["一通目", "三通目", "四通目"], read_titles())
check("2手目: 転記される", any("二通目" in p.read_text(encoding="utf-8") for p in LETTERS_DIR.glob("letter_*.md")))
check("2手目: 結果の一覧は振り直されている（三通目が2番）", "2. ✨ **三通目**" in r2["message"])
check("2手目: 覚え書きは消える", not PENDING.exists())
r3 = run({"delete": 1})
check("続けての削除も、また1手目から（3手目でいきなり消えない）", r3["status"] == "ok" and read_titles() == ["一通目", "三通目", "四通目"], read_titles())
PENDING.unlink(missing_ok=True)

# 削除＋追記も2手
r1, mid, r2 = two_step({"delete": 1, "emoji": "🌙", "title": "五通目", "body": "本文5"})
check("削除＋追記: 1手目は一覧のみ・追記もされない", r1["status"] == "ok" and mid == ["一通目", "三通目", "四通目"], mid)
check("削除＋追記: 2手目で入れ替わる", r2["status"] == "success" and read_titles() == ["三通目", "四通目", "五通目"], read_titles())

# ==== 5. タイトル削除 ==========================================================
print("[5] タイトル削除")
write_letters(["水の話", "石の話", "灯の話"], ["石について書いた", "本文2", "本文3"])
r1, mid, r2 = two_step({"delete_title": "石の"})
check("タイトル部分一致: 1手目は一覧のみ", r1["status"] == "ok" and mid == ["水の話", "石の話", "灯の話"], mid)
check("タイトル部分一致: 2手目で外れる", r2["status"] == "success" and read_titles() == ["水の話", "灯の話"], read_titles())
write_letters(["水の話", "石の話", "灯の話"], ["石について書いた", "本文2", "本文3"])
r = run({"delete_title": "について"})
check("本文だけに含まれる語では当たらない（error・不変）", r["status"] == "error" and read_titles() == ["水の話", "石の話", "灯の話"])
r = run({"delete_title": "の話"})
check("複数該当: error・候補が番号つき・不変", r["status"] == "error" and "3. ✨ **灯の話**" in r["message"]
      and read_titles() == ["水の話", "石の話", "灯の話"], r)
check("失敗は覚え書きを作らない", not PENDING.exists())

# ==== 6. 9/14〜15 の再現: 1手目のあとに並びが変わったら消さない ==================
print("[6] 1手目のあとに並びが変わると、2手目は消さずに1手目に戻る")
titles = [f"手紙{i:02d}" for i in range(1, 15)]  # 14件（満杯）
write_letters(titles)
# (a) 1手目で一覧を見た → その後に並びが変わった（道具の外での編集を模す。覚え書きは残す）
r1 = run({"delete": 11})                       # 1手目: 一覧（手紙11 が 11番）
check("1手目で手紙11 が選ばれている", "手紙11" in r1["message"][:200], r1["message"][:200])
check("1手目のあとも14件のまま", len(read_titles()) == 14)
keep = PENDING.read_text(encoding="utf-8")
write_letters([t for t in titles if t not in ("手紙02", "手紙04")])   # 並びが2つ繰り上がる
PENDING.write_text(keep, encoding="utf-8")                          # 覚え書きは古いまま
r = run({"delete": 11})                        # 古い一覧の番号で2手目のつもり
check("並びが変わった後の delete 11 は消さない（1手目に戻る）", r["status"] == "ok" and len(read_titles()) == 12, read_titles())
check("その一覧では 11番は手紙13（読めば分かる）", "11. ✨ **手紙13**" in r["message"])
r = run({"delete": 11})
check("読み直した番号で2手目→手紙13 が外れる", r["status"] == "success" and "手紙13" not in read_titles(), read_titles())

# (b) 9/14〜15 の実際の流れ: 一覧を見た後に 2番・3番を続けて外し、その後 delete 11 と打つ
write_letters(titles)
run({})
_, _, r = two_step({"delete": 2, "emoji": "a", "title": "新A", "body": "x"})
check("2番を2手で入れ替え", r["status"] == "success" and "手紙02" not in read_titles())
_, _, r = two_step({"delete": 3, "emoji": "b", "title": "新B", "body": "y"})
check("3番を2手で入れ替え（繰り上がった手紙04 が外れる）", r["status"] == "success" and "手紙04" not in read_titles())
r = run({"delete": 11})                        # 昨日の一覧の番号（本人は手紙11 のつもり）
check("delete 11 の1手目は消さない", r["status"] == "ok" and len(read_titles()) == 14, read_titles())
check("1手目の案内に「11. 手紙13」が出る（手紙11 は 9番）", "11. ✨ **手紙13**" in r["message"] and "9. ✨ **手紙11**" in r["message"])
r = run({"delete": 9})                          # 一覧を読み直して番号を変えた
check("一覧から選び直した番号で外れる（同じ一覧なら別の番号でも2手目）", r["status"] == "success" and "手紙11" not in read_titles() and "手紙13" in read_titles(), read_titles())

# ==== 7. 覚え書きは5分で失効 ====================================================
print("[7] 覚え書きは5分で失効")
write_letters(["甲", "乙", "丙"])
run({"delete": 1})
d = json.loads(PENDING.read_text(encoding="utf-8"))
d["at"] = time.time() - 5 * 60 - 1
PENDING.write_text(json.dumps(d), encoding="utf-8")
r = run({"delete": 1})
check("5分過ぎた2手目は消さず、1手目に戻る", r["status"] == "ok" and read_titles() == ["甲", "乙", "丙"], read_titles())
r = run({"delete": 1})
check("その次の呼び出しで外れる", r["status"] == "success" and read_titles() == ["乙", "丙"])
write_letters(["甲", "乙", "丙"])
PENDING.write_text("{broken", encoding="utf-8")
r = run({"delete": 1})
check("壊れた覚え書きは無視して1手目扱い", r["status"] == "ok" and read_titles() == ["甲", "乙", "丙"])

# ==== 8. 失敗は一覧つき・ファイル不変 ============================================
print("[8] 失敗は一覧つきで返り、ファイルは変わらない")
write_letters([f"満{i:02d}" for i in range(1, 15)])
before = read_titles()
r = run({"delete": 99})
check("範囲外: error・一覧つき・不変", r["status"] == "error" and "満14" in r["message"] and read_titles() == before, r["message"][:120])
r = run({"delete": 0})
check("0: error", r["status"] == "error")
r = run({"delete_title": "存在しない題"})
check("該当なし: error・一覧つき・不変", r["status"] == "error" and "満14" in r["message"] and read_titles() == before)
r = run({"delete_title": "   "})
check("空白だけ: error・不変", r["status"] == "error" and read_titles() == before)
r = run({"emoji": "x", "title": "入らない", "body": "y"})
# 何も間違っていない（外す1通を選ぶ手順の入口）ので error にしない（11/05・11/24 は error で返していた）
check("満杯で指定なしの追記: ok・一覧つき・不変", r["status"] == "ok" and "満14" in r["message"] and "入らない" not in read_titles(), r)
check("満杯で指定なしの追記: まだ置いていないと分かる", "まだ置いていません" in r["message"])
check("満杯で指定なしの追記: 本人のタイトル入りの例", '"title": "入らない"' in r["message"] and '"delete"' in r["message"], r["message"][:200])
check("満杯で指定なしの追記: 割合の表示（14件 / 14件）を出さない", "/ 14" not in r["message"])
r = run({"title": "本文なし"})
check("title だけ: error・例つき・不変", r["status"] == "error" and '"body"' in r["message"] and "本文なし" not in read_titles())
check("失敗は覚え書きを作らない", not PENDING.exists())

# ==== 9. 隠しファイルは *.md の走査に混ざらない ==================================
print("[9] 隠しファイル")
run({"delete": 1})
check("覚え書きは letters/ の *.md に混ざらない", PENDING.exists() and PENDING not in list(LETTERS_DIR.glob("*.md")))
PENDING.unlink(missing_ok=True)

# ==== 10. en ==================================================================
print("[10] en")
write_letters(["A letter", "B letter"])
r1, _, r2 = two_step({"delete_title": "B letter"}, lang="en")
check("en: 1手目 ok", r1["status"] == "ok" and r1["message"].startswith("Nothing has been removed yet"), r1["message"][:80])
check("en: 2手目 success・一覧つき", r2["status"] == "success" and "Current letters" in r2["message"] and read_titles() == ["A letter"])

# ==== 11. 段落を分けた手紙が最後まで残る（2026-12-21） ==========================
# 以前は番号で始まる行だけを拾っていたので、次に letter_post を使ったときに
# 1段落目だけになっていた（9/18〜12/20 に48通）。
print("[11] 段落を分けた手紙")
MULTI = ("朝、スクリプトを作った。少し嬉しかった。\r\n\r\n"
         "でも午前中に、癖が入っていると気づいた。\n\n"
         "1. 番号で始まる段落も続きのうち。\n"
         "１．全角の番号も続きのうち。\n\n"
         "***\n\n"
         "限界を書くことにした。")
PARAS = ["朝、スクリプトを作った。少し嬉しかった。", "でも午前中に、癖が入っていると気づいた。",
         "1. 番号で始まる段落も続きのうち。", "１．全角の番号も続きのうち。", "***", "限界を書くことにした。"]


def letter_count_like_self_mirror():
    # self_mirror の letters_at_hand と同じ数え方（行頭から番号で始まる行だけ）
    return sum(1 for l in LETTER.read_text(encoding="utf-8").splitlines() if re.match(r"^[0-9]+\.", l))


write_letters(["一通目", "二通目"])
r = run({"emoji": "🔍", "title": "道具にも\n癖が入っている", "body": MULTI})
check("段落: 追記 success", r["status"] == "success", r)
r = run({"emoji": "🌻", "title": "次の手紙", "body": "一段落だけ。"})  # 読み直して書き戻す
text = LETTER.read_text(encoding="utf-8")
check("段落: 次の書き込みのあとも全段落がファイルに残る", all(p in text for p in PARAS), text[-400:])
check("段落: 末尾の日時も残る", re.search(r"限界を書くことにした。（\d{4}-\d{2}-\d{2} \d{2}:\d{2} JST）", text) is not None)
check("段落: タイトルの改行は1行にまとめる", read_titles() == ["一通目", "二通目", "道具にも 癖が入っている", "次の手紙"], read_titles())
check("段落: 番号で始まる段落を別の手紙と数えない（self_mirror の数え方でも4通）", letter_count_like_self_mirror() == 4)
check("段落: CR は残らない", "\r" not in text)
check("段落: 一覧にも全段落が出る", all(p in r["message"] for p in PARAS), r["message"][-400:])
r = run({})
check("段落: 表示でも全段落が出る", all(p in r["message"] for p in PARAS))
check("段落: 表示の件数は4通", "4" in r["message"] and "5. " not in r["message"])

# 何度読み書きしても増えも減りもしない
before = LETTER.read_text(encoding="utf-8")
run({"emoji": "✨", "title": "三通目の追記", "body": "本文"})
r1, mid, r2 = two_step({"delete_title": "三通目の追記"})
check("段落: 2手削除が段落入りの一覧でも通る（並びの指紋が読み直しで変わらない）",
      r2["status"] == "success" and "三通目の追記" not in read_titles(), r2)
check("段落: 追記して外すと元のファイルと同じに戻る", LETTER.read_text(encoding="utf-8") == before)

# 段落入りの手紙を外すと、控えにも全段落が移る
r1, mid, r2 = two_step({"delete_title": "道具にも"})
check("段落: 段落入りの手紙を外せる", r2["status"] == "success" and read_titles() == ["一通目", "二通目", "次の手紙"], read_titles())
arch = "".join(f.read_text(encoding="utf-8") for f in LETTERS_DIR.glob("letter_*.md"))
check("段落: 控え（letters/）にも全段落が移る", all(p in arch for p in PARAS), arch[-400:])
check("段落: 残った手紙は崩れない", all(p not in LETTER.read_text(encoding="utf-8") for p in PARAS[1:]))

# 直す前の書き方（字下げなしの続き）で、まだ読み直されていない手紙も拾う
LETTER.write_text(HEADER + "1. ✨ **古い一通**: 本文1（2026-09-01 10:00 JST）\n\n"
                  "2. 🌻 **種を置いた日**: 一段落目。\n\n二段落目。\n\n***\n\n三段落目。（2026-12-20 18:12 JST）\n",
                  encoding="utf-8")
PENDING.unlink(missing_ok=True)
run({"emoji": "🎉", "title": "新しい手紙", "body": "本文"})
text = LETTER.read_text(encoding="utf-8")
check("段落: 字下げなしの古い続きも残る", all(p in text for p in ("二段落目。", "三段落目。（2026-12-20 18:12 JST）")), text)
check("段落: 古い続きは字下げして書き直される", "\n    二段落目。" in text and "\n    ***" in text, text)
check("段落: 古い続きの手紙も3通として数える", read_titles() == ["古い一通", "種を置いた日", "新しい手紙"] and letter_count_like_self_mirror() == 3)

# ---------------------------------------------------------------------------
shutil.rmtree(_TMP, ignore_errors=True)
print()
if failures:
    print(f"FAILED {len(failures)} / passed {passed}")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print(f"ALL PASSED ({passed})")
