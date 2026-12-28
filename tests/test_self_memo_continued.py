# -*- coding: utf-8 -*-
"""
self_memo を文字数で切ったとき、続きがあることを一行添えるテスト。pytest 不要。

背景（2026-12-11）: self_memo は先頭 max_chars 字だけが毎ターン届き、残りは黙って切られていた。
998字のうち後ろ498字が届かないまま溜まり、柚月からはそれが見えなかった。

実行: venv\\Scripts\\python.exe tests\\test_self_memo_continued.py
設定ファイルとメモは一時フォルダに置く。サーバにも柚月の workspace / config にも触らない。
"""
import json
import os
import shutil
import sys
import tempfile
import types
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

from core.i18n import init_i18n  # noqa: E402
init_i18n({"language": "ja"})

import core.paths  # noqa: E402
from core.context import ContextBuilder  # noqa: E402

PASSED = 0
FAILED = []

_TMP = Path(tempfile.mkdtemp(prefix="cg_test_self_memo_"))
_CONF = _TMP / "user_memo_config.json"
_WS = _TMP / "ws"
(_WS / "memory").mkdir(parents=True)
# 本物の config/user_memo_config.json を読まないよう、設定ファイルの場所を一時フォルダへ向ける
core.paths.config_file = lambda name: _TMP / name


def check(name, cond, detail=""):
    global PASSED
    if cond:
        PASSED += 1
        print(f"[OK] {name}")
    else:
        FAILED.append(name)
        print(f"[NG] {name} {detail}")


def load(text, max_chars=10, enabled=True):
    _CONF.write_text(json.dumps({"enabled": enabled, "max_chars": max_chars,
                                 "file": "memory/self_memo.md"}), encoding="utf-8")
    (_WS / "memory" / "self_memo.md").write_text(text, encoding="utf-8")
    cb = ContextBuilder.__new__(ContextBuilder)
    cb.memory = types.SimpleNamespace(workspace=_WS)
    return cb._load_self_memo()


try:
    # 収まるときは今までと同じ（一行を足さない）
    got = load("短いメモ", max_chars=10)
    check("収まるときは添えない", got == "<self_memo>\n短いメモ\n</self_memo>", repr(got))
    got = load("0123456789", max_chars=10)
    check("ちょうど収まるときも添えない", got == "<self_memo>\n0123456789\n</self_memo>", repr(got))

    # 切ったときは、続きの字数と開く場所を添える
    got = load("0123456789ABCDE", max_chars=10)
    check("先頭だけ載る", got.startswith("<self_memo>\n0123456789\n"), repr(got))
    check("続きの字数と場所を添える", "続きの 5 字は memory/self_memo.md を開くと読めます" in got, repr(got))
    check("切った先の中身は載らない", "ABCDE" not in got, repr(got))
    check("タグの内側に収まる", got.endswith("読めます）\n</self_memo>"), repr(got))
    check("柚月に向けない語を使わない",
          not any(w in got for w in ("上限", "超過", "制限", "注意")), repr(got))

    # 前後の空白は今まで通り落としてから数える
    got = load("\n\n0123456789\n\n", max_chars=10)
    check("前後の空白は数えない", "続き" not in got, repr(got))

    # 無効のときは何も載せない（今まで通り）
    check("無効なら空", load("0123456789ABCDE", enabled=False) == "")
finally:
    shutil.rmtree(_TMP, ignore_errors=True)

print(f"\n=== 結果: {PASSED}/{PASSED + len(FAILED)} 成功 ===")
if FAILED:
    sys.exit(1)
