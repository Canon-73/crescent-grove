# -*- coding: utf-8 -*-
"""
テストのログを、稼働中のサーバのコンソールログから分けることのテスト。pytest 不要。

背景（2026-09-20）: tlog は logs/console/<日付>.log に追記する。テストや手元の検証スクリプトも
同じファイルへ書いていたため、テストが出した `[Ear]`・「緊急圧縮」・「窓に収まりません」の行が
サーバの行と混ざり、カノンが「ずっと圧縮している」と読んで再起動をためらう原因になった。
テストのときは logs/console/tests/ へ分ける（捨てはしない。テストが落ちたときに追えるように）。

実行: venv\\Scripts\\python.exe tests\\test_console_log_split.py
ネットワークに出ない。サーバにも柚月の workspace にも触らない。
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

import core.time_utils as tu  # noqa: E402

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


def judge(env=None):
    """環境変数を差し替えて判定をやり直す（プロセス内で1回だけ覚える作りなので毎回消す）。"""
    tu._running_in_tests_cache = None
    old = os.environ.get("CG_TEST_LOG")
    if env is None:
        os.environ.pop("CG_TEST_LOG", None)
    else:
        os.environ["CG_TEST_LOG"] = env
    try:
        return tu._running_in_tests(), tu._console_log_dir()
    finally:
        os.environ.pop("CG_TEST_LOG", None)
        if old is not None:
            os.environ["CG_TEST_LOG"] = old
        tu._running_in_tests_cache = None


print("[1] このテスト自身はテストとして扱われ、サーバのログには書かない")
is_test, log_dir = judge()
check("tests/ の下から起動されたのでテスト扱い", is_test)
check("出力先は logs/console/tests", log_dir.name == "tests" and log_dir.parent.name == "console", str(log_dir))

print("[2] 環境変数で明示できる（手元の検証スクリプトはこれを使う）")
for env, expected in (("1", True), ("true", True), ("0", False), ("false", False), ("no", False)):
    is_test, log_dir = judge(env)
    check(f"CG_TEST_LOG={env} → {'テスト' if expected else 'サーバ'}扱い",
          is_test is expected and (log_dir.name == "tests") is expected, str(log_dir))

print("[3] サーバのコンソールログへは書かない")
before = {}
server_dir = tu._console_log_dir().parent if tu._running_in_tests() else tu._console_log_dir()
for f in server_dir.glob("*.log"):
    before[f] = f.stat().st_size
tu.tlog("[テスト] この行はサーバのコンソールログに出てはいけない")
grew = [str(f.name) for f, size in before.items() if f.exists() and f.stat().st_size != size]
check("サーバのコンソールログのファイルは1バイトも増えていない", not grew, str(grew))
new_files = [f.name for f in server_dir.glob("*.log") if f not in before]
check("サーバのコンソールログに新しいファイルもできていない", not new_files, str(new_files))
test_log = tu._console_log_dir() / (tu.datetime.now(tu.JST).strftime("%Y-%m-%d") + ".log")
check("テスト側のログには残っている（落ちたときに追える）",
      test_log.exists() and "この行はサーバのコンソールログに出てはいけない" in
      test_log.read_text(encoding="utf-8")[-400:])

print("[4] 判定は1回だけ行って覚える（毎行ファイルを見に行かない）")
tu._running_in_tests_cache = None
first = tu._running_in_tests()
check("2回目も同じ答え", tu._running_in_tests() is first and tu._running_in_tests_cache is first)

print(f"\n{PASSED} passed, {len(FAILED)} failed")
if FAILED:
    print("failed:", FAILED)
    sys.exit(1)
