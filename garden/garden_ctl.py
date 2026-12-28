# garden: 庭の見張り役（タスク CrescentGrove_Garden）を外から操作する
#
#   python garden_ctl.py status           … 三つの様子（run/garden_status.json）とタスクの状態
#   python garden_ctl.py start            … タスクを起動する（見張り役が三つを起動する）
#   python garden_ctl.py stop             … タスクを終了する（見張り役ごと三つとも止まる）
#   python garden_ctl.py restart [debug]  … 庭だけを起動し直し、起動の印が出るまで待つ。
#                                           debug を付けると確かめ用（GARDEN_DEBUG=1・Debug* が通る）、付けなければ本番
#
# 柚月の Crescent Grove（8080）には触らない。止めるのは見張り役とその子（8280 の庭・天気の台本・8281 の絵の表示）だけ。
import json
import os
import subprocess
import sys
import time

import psutil

HERE = os.path.dirname(os.path.abspath(__file__))
RUN = os.path.join(HERE, "run")
STATUS = os.path.join(RUN, "garden_status.json")
GARDEN_LOG = os.path.join(HERE, "garden.log")
TASK = "CrescentGrove_Garden"
BOOT_MARK = "=== Garden ==="


def status():
    try:
        with open(STATUS, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def schtasks(*args):
    r = subprocess.run(["schtasks.exe", *args, "/TN", TASK], capture_output=True)
    return (r.stdout + r.stderr).decode("cp932", errors="replace").strip()


def garden_pid():
    return ((status().get("children") or {}).get("garden") or {}).get("pid")


def booted_since(t0):
    try:
        if os.path.getmtime(GARDEN_LOG) < t0:
            return False
        with open(GARDEN_LOG, encoding="utf-8", errors="replace") as f:
            return BOOT_MARK in f.read()
    except OSError:
        return False


def wait_boot(t0, old_pid, timeout=180):
    while time.time() - t0 < timeout:
        pid = garden_pid()
        if pid and pid != old_pid and booted_since(t0):
            return time.time() - t0
        time.sleep(0.5)
    return None


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "status":
        print(json.dumps(status(), ensure_ascii=False, indent=1))
        print(schtasks("/Query", "/FO", "LIST"))
    elif cmd == "start":
        t0 = time.time()
        old = garden_pid()
        print(schtasks("/Run"))
        took = wait_boot(t0, old)
        print(f"庭が起動しました（{took:.1f} 秒）" if took else "庭の起動を確かめられませんでした。logs/garden_supervisor.log を見てください")
    elif cmd == "stop":
        sup = status().get("supervisor_pid")
        print(schtasks("/End"))
        # タスクの終了で止まりきらなかったときのため、見張り役そのものも止める（ジョブで子も孫も一緒に止まる）
        if sup and psutil.pid_exists(sup):
            try:
                p = psutil.Process(sup)
                if "garden_supervisor" in " ".join(p.cmdline()):
                    p.kill()
                    print(f"見張り役 pid={sup} を止めました")
            except psutil.Error:
                pass
        time.sleep(2)
        # 試験用の庭（garden_test.py・test_garden の下）は本番と別なので、残っていても数えない
        def ours(p):
            cmd = " ".join(p.info["cmdline"] or [])
            args = p.info["cmdline"] or []
            if "garden_ctl" in cmd or "garden_test" in cmd or "test_garden" in cmd.lower():
                return False
            if any(a == "--port" and i + 1 < len(args) and args[i + 1] != "8280" for i, a in enumerate(args)):
                return False
            if (p.info["name"] or "").lower() == "clawblox.exe":
                return "8280" in (p.info["cmdline"] or [])
            return HERE.lower() in cmd.lower()
        left = [p.info["name"] for p in psutil.process_iter(["name", "cmdline"]) if ours(p)]
        print("止まりました" if not left else f"まだ残っています: {left}")
    elif cmd == "restart":
        os.makedirs(RUN, exist_ok=True)
        flag = os.path.join(RUN, "garden_debug")
        if len(sys.argv) > 2 and sys.argv[2] == "debug":
            open(flag, "w").close()
        elif os.path.exists(flag):
            os.remove(flag)
        try:
            os.remove(os.path.join(HERE, "session.txt"))
        except OSError:
            pass
        old = garden_pid()
        t0 = time.time()
        open(os.path.join(RUN, "restart_garden"), "w").close()
        took = wait_boot(t0, old)
        mode = "確かめ用（GARDEN_DEBUG=1）" if os.path.exists(flag) else "本番"
        print(f"庭を{mode}で起動し直しました（{took:.1f} 秒）" if took else "庭の起動を確かめられませんでした。logs/garden_supervisor.log を見てください")
        sys.exit(0 if took else 1)
    else:
        print(__doc__ or "status / start / stop / restart [debug]")
        sys.exit(2)


if __name__ == "__main__":
    main()
