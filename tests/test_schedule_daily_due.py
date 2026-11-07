# -*- coding: utf-8 -*-
r"""
daily スケジュールの実行判定（Scheduler._daily_due）のテスト

実行: venv\Scripts\python.exe tests\test_schedule_daily_due.py
（pytest 不要・自前ランナー。サーバにも workspace/schedule.json にも触らない）

確かめること:
  - 予定時刻を過ぎ、今日まだ実行していなければ実行する（遅延実行の拾い上げも含む）
  - 今日すでに実行していれば実行しない
  - 登録した日のうちに予定時刻がもう過ぎていたものは、今日は実行しない（初回は翌日）
    → 2026-10-06 に 15:04 登録の 07:05 のベルがその場で「480分遅れ」で鳴った件
  - created_at の無い古い定義は従来どおり
  - schedule_task の応答が「最初に届くのは明日」を添える
"""
import asyncio
import os
import sys
from datetime import datetime

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("CG_TEST_LOG", "1")

from core.i18n import init_i18n  # noqa: E402
init_i18n({"language": "ja"})
from core.scheduler import Scheduler, JST  # noqa: E402
from core import tools  # noqa: E402

passed = 0
failed = 0


def check(cond, label, detail=None):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ok   {label}")
    else:
        failed += 1
        print(f"  FAIL {label}")
        if detail is not None:
            print(f"       {detail}")


def at(hhmm, day="2026-10-06"):
    return datetime.strptime(f"{day} {hhmm}", "%Y-%m-%d %H:%M").replace(tzinfo=JST)


def test_daily_due():
    due = Scheduler._daily_due
    base = {"schedule_type": "daily", "time": "07:05", "last_run": None}

    check(due(dict(base), at("07:05")) == (True, 0), "予定時刻ちょうどに実行")
    check(due(dict(base), at("07:06")) == (True, 1), "分をまたいでも実行（遅れ1分）")
    check(due(dict(base), at("07:04")) == (False, 0), "予定時刻前は実行しない")
    check(due(dict(base, last_run="2026-10-06 07:05"), at("07:30")) == (False, 0),
          "今日すでに実行していれば実行しない")
    check(due(dict(base, last_run="2026-10-05 07:05"), at("15:05")) == (True, 480),
          "昨日が最後なら、遅れていても今日の分を実行する（サーバ停止からの拾い上げ）")

    # 2026-10-06 の件: 15:04 に登録した 07:05 のベル
    reg = dict(base, created_at="2026-10-06 15:04")
    check(due(reg, at("15:05")) == (False, 0), "今日登録・予定時刻は過ぎていた → 今日は鳴らない")
    check(due(reg, at("07:05", day="2026-10-07")) == (True, 0), "その翌日の予定時刻には鳴る")
    check(due(dict(base, created_at="2026-10-06 06:50"), at("07:05")) == (True, 0),
          "今日登録でも予定時刻より前に登録していれば、今日から鳴る")
    check(due(dict(base, created_at="2026-10-05 15:04"), at("15:05")) == (True, 480),
          "昨日登録なら当日登録扱いにならず、遅延実行として拾う")
    check(due(dict(base, created_at="壊れた値"), at("15:05")) == (True, 480),
          "created_at の形が崩れていれば従来どおり")
    check(due(dict(base, time="7:5", created_at="2026-10-06 15:04"), at("15:05")) == (False, 0),
          "時刻がゼロ埋めでなくても判定できる")
    check(due(dict(base, time="xx:yy"), at("15:05")) == (False, 0), "時刻が不正なら実行しない")


def test_add_schedule_records_created_at(tmpdir):
    sched = Scheduler(os.path.join(tmpdir, "schedule.json"), memory=None)
    s = sched.add_schedule("窓の記録（毎朝のベル）", "daily", "07:05", "tasks/window_log.md")
    now = datetime.now(JST)
    check((s.get("created_at") or "").startswith(now.strftime("%Y-%m-%d")),
          "add_schedule が created_at（今日の日付）を記録する", s.get("created_at"))
    check(s.get("last_run") is None, "last_run は None のまま（実行済みの印を偽装しない）")


def test_schedule_task_reply_mentions_tomorrow(tmpdir):
    class Ctx:
        scheduler = Scheduler(os.path.join(tmpdir, "schedule2.json"), memory=None)

    now = datetime.now(JST)
    # 1分前の時刻で登録 → 今日の分は過ぎている
    past = (now.hour * 60 + now.minute - 1) % (24 * 60)
    past_str = f"{past // 60:02d}:{past % 60:02d}"
    msg = asyncio.run(tools._tool_schedule_task(Ctx, {
        "name": "t", "schedule_type": "daily", "time": past_str, "task_file": "tasks/t.md"}))
    check("明日" in msg and past_str in msg, "過ぎた時刻の daily 登録には「最初に届くのは明日」を添える", msg)
    check("遅れ" not in msg and "停止" not in msg, "応答に遅延や停止の言葉は入らない", msg)

    # 1時間先（日またぎ回避のため 23 時台は 1 分先）の登録には添えない
    fut = (now.hour * 60 + now.minute + (60 if now.hour < 23 else 1)) % (24 * 60)
    fut_str = f"{fut // 60:02d}:{fut % 60:02d}"
    msg2 = asyncio.run(tools._tool_schedule_task(Ctx, {
        "name": "t2", "schedule_type": "daily", "time": fut_str, "task_file": "tasks/t.md"}))
    check("明日" not in msg2, "まだ来ていない時刻の登録には何も添えない", msg2)

    # once / interval は従来どおり
    msg3 = asyncio.run(tools._tool_schedule_task(Ctx, {
        "name": "t3", "schedule_type": "once", "time": "2026-01-01 00:00", "task_file": "tasks/t.md"}))
    check("明日" not in msg3, "once には添えない", msg3)


def main():
    import tempfile
    tmpdir = tempfile.mkdtemp(prefix="cg_sched_test_")
    tests = [
        ("test_daily_due", lambda: test_daily_due()),
        ("test_add_schedule_records_created_at", lambda: test_add_schedule_records_created_at(tmpdir)),
        ("test_schedule_task_reply_mentions_tomorrow", lambda: test_schedule_task_reply_mentions_tomorrow(tmpdir)),
    ]
    global failed
    for name, fn in tests:
        print(f"- {name}")
        try:
            fn()
        except Exception:
            failed += 1
            import traceback
            traceback.print_exc()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
