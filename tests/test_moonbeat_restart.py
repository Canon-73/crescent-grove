# -*- coding: utf-8 -*-
r"""
再起動をまたいだ Moonbeat の間隔（Scheduler._restore_last_moonbeat / _set_last_moonbeat）のテスト

実行: venv\Scripts\python.exe tests\test_moonbeat_restart.py
（pytest 不要・自前ランナー。data_root を一時フォルダへ向けるので、本物の data/ と config/ には触らない）

確かめること:
  - 前回の時刻を引き継ぎ、再起動しても間隔を数え直さない
  - 間隔を過ぎてから起動したときは、起動の3分後に出す（起動のたびにすぐ飛ばない）
  - 再起動を繰り返しても、間隔が延び続けない
  - 記録が無い・壊れている・未来の時刻なら、起動した時刻から数える
  - 活動時間外は引き継いでも出さない／OFF→ON の数え直しはそのまま、その時刻も残る
  - 保存に失敗しても Moonbeat は出る
"""
import asyncio
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["CG_TEST_LOG"] = "1"

from core import paths  # noqa: E402
TMP = Path(tempfile.mkdtemp(prefix="cg_moonbeat_restart_"))
paths.set_data_root(TMP)
assert paths.data_file("x").is_relative_to(TMP) and paths.config_file("x").is_relative_to(TMP)

from core import scheduler as sched_mod  # noqa: E402
from core.scheduler import Scheduler, JST  # noqa: E402

STATE = paths.data_file("moonbeat_last.json")
passed = failed = 0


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


def write_config(enabled=True):
    p = paths.config_file("moonbeat_config.json")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"enabled": enabled, "interval_minutes": 30,
                             "start_time": "07:00", "end_time": "23:59"}), encoding="utf-8")


def boot(now):
    """サーバを now に起動したことにする（ループは回さない）。"""
    s = Scheduler(str(TMP / "schedule.json"), memory=None)
    s.fired = []

    async def callback(name, text, kind, **kw):
        s.fired.append(kind)
        return "ok"

    async def pulse(config, now=None):
        return "自由時間です。", None

    s.set_execute_callback(callback)
    s._build_pulse_message = pulse
    s._restore_last_moonbeat(now)
    return s


def first_fire(s, start, minutes=120):
    """start から1分ずつ進め、最初に発火した時刻（HH:MM）を返す。"""
    for i in range(minutes):
        t = start + timedelta(minutes=i)
        asyncio.run(s._check_moonbeat(t))
        if s.fired:
            return t.strftime("%H:%M")
    return None


def reset(last=None):
    write_config()
    STATE.unlink(missing_ok=True)
    if last:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps({"last_moonbeat": last.isoformat()}), encoding="utf-8")


def test_carry_over():
    reset(at("14:00"))
    check(first_fire(boot(at("14:20")), at("14:20")) == "14:30", "14:00 の後 14:20 に再起動 → 14:30")
    saved = json.loads(STATE.read_text(encoding="utf-8"))["last_moonbeat"]
    check(datetime.fromisoformat(saved) == at("14:30"), "発火した時刻がファイルに残る", saved)
    check(first_fire(boot(at("14:31")), at("14:31")) == "15:00", "その直後に再起動しても次は 15:00")


def test_grace():
    reset(at("14:00"))
    check(first_fire(boot(at("15:10")), at("15:10")) == "15:13", "間隔を過ぎてから起動 → 起動の3分後")
    reset(at("14:00"))
    check(first_fire(boot(at("14:29")), at("14:29")) == "14:32", "残り1分で起動しても3分は置く")


def test_repeated_restarts():
    # 2026-11-07 の並び: 14:51 の後に 15:04 / 15:16 / 15:23 / 15:27 で再起動し、次は 15:58 だった
    reset(at("14:51"))
    fired = None
    boots = ["15:04", "15:16", "15:23", "15:27"]
    for i, b in enumerate(boots):
        end = at(boots[i + 1]) if i + 1 < len(boots) else at("16:30")
        fired = first_fire(boot(at(b)), at(b), int((end - at(b)).total_seconds() // 60))
        if fired:
            break
    check(fired == "15:21", "11/07 の再起動の並びでも 14:51 の30分後に出る", fired)


def test_fallbacks():
    reset()
    check(first_fire(boot(at("14:20")), at("14:20")) == "14:50", "記録が無ければ起動から30分")
    for label, body in (("壊れた JSON", "{"), ("空", ""), ("形が違う", "[]"), ("null", '{"last_moonbeat": null}'),
                        ("時差の無い時刻", '{"last_moonbeat": "2026-10-06T14:00:00"}'),
                        ("未来の時刻", json.dumps({"last_moonbeat": at("20:00").isoformat()}))):
        reset(at("14:00"))
        STATE.write_text(body, encoding="utf-8")
        check(first_fire(boot(at("14:20")), at("14:20")) == "14:50", f"{label}なら起動から30分")


def test_night_and_toggle():
    reset(at("23:40", "2026-10-05"))
    check(first_fire(boot(at("05:00")), at("05:00"), 180) == "07:00", "夜中に再起動しても朝の最初は 07:00")

    reset(at("14:00"))
    s = boot(at("14:10"))
    write_config(enabled=False)
    asyncio.run(s._check_moonbeat(at("14:10")))
    write_config(enabled=True)
    check(first_fire(s, at("14:20")) == "14:50", "OFF→ON は今まで通り ON から30分")

    reset(at("14:00"))
    s = boot(at("14:10"))
    s._prev_enabled = False
    asyncio.run(s._check_moonbeat(at("14:20")))
    check(first_fire(boot(at("14:25")), at("14:25")) == "14:50", "OFF→ON の時刻も再起動後に引き継ぐ")


def test_manual_and_save_failure():
    reset(at("14:00"))
    s = boot(datetime.now(JST))
    check(asyncio.run(s.trigger_manual_moonbeat()) == "fired", "手動発火は起動直後でも出る")
    saved = datetime.fromisoformat(json.loads(STATE.read_text(encoding="utf-8"))["last_moonbeat"])
    check(abs((datetime.now(JST) - saved).total_seconds()) < 10, "手動発火の時刻も残る", saved)

    reset(at("14:00"))
    s = boot(at("14:20"))
    original = sched_mod.write_text_atomic

    def broken(*a, **k):
        raise PermissionError("テスト: 書けない")
    sched_mod.write_text_atomic = broken
    try:
        check(first_fire(s, at("14:20")) == "14:30", "保存に失敗しても Moonbeat は出る")
        check(s._last_moonbeat == at("14:30"), "メモリ上の時刻は進む（続けて発火しない）")
    finally:
        sched_mod.write_text_atomic = original


def test_start_restores():
    """本物の start() が、ループを始める前に読み戻すこと。"""
    last = datetime.now(JST).replace(microsecond=0) - timedelta(minutes=5)
    reset(last)

    async def run():
        s = Scheduler(str(TMP / "schedule.json"), memory=None)

        async def idle():
            await asyncio.sleep(60)
        s._loop = idle
        s.start()
        got = s._last_moonbeat
        s.stop()
        return got
    check(asyncio.run(run()) == last, "start() で前回の時刻を読み戻す")


def main():
    global failed
    for fn in (test_carry_over, test_grace, test_repeated_restarts, test_fallbacks,
               test_night_and_toggle, test_manual_and_save_failure, test_start_restores):
        print(f"- {fn.__name__}")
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
