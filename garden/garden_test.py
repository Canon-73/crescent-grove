# garden: 試験用の庭。本番（8280）と切り離して、別のポート（既定 8290）で同じ庭をもう一つ動かす
#
#   python garden_test.py start   … 試験用の庭を起動する（前回の続きから。起動するまで待つ）
#   python garden_test.py reset   … 止めて保存庫を消し、最初の並びから起動し直す（試験を始めるたびにこれ）
#   python garden_test.py stop    … 止める（試験用の庭と、その撮影用 Chrome だけ）
#   python garden_test.py status  … 動いているか
#
# 柚月ではない AI（合成の文脈）に、サテライト経由で庭を触らせる試験のため。柚月にも本番にも何も見せない・書かない:
# - 保存庫は worlds/garden/.clawblox/local-<port>.db（clawblox はポートごとに別のファイルを使う）。本番の local-8280.db には書かない
# - 庭の出力・問題の記録・この台本の記録は test_garden/ の下（本番の garden.log・logs/garden_problems.txt・見張り役の記録には書かない）
# - 撮影用 Chrome の一時フォルダも test_garden/tmp の下にする（TMP を差し替える）。本番の見張り役はこれで見分けて、試験用を止めない
# - 天気の台本は動かさない。空は本番と同じ旭川の今の天気を、天気の台本が書いた weather.json から読んで写す（本番へは書かない）。
#   雪の溶け方に使う天気の記録（weather_history.jsonl）も読むだけ
# - 確かめ用の行動（Debug*）は通さない（GARDEN_DEBUG を外して起動する。本番と同じ）
#
# この台本（run）が庭の親になり、自分をジョブ（閉じたら中を全部止める）に入れる。止めるときはこの台本を止めれば、
# 庭も撮影用 Chrome も一緒に止まる。庭が落ちてもこの台本は上げ直さない（試験の側で気づけるように、止まったままにする）。
# 柚月の Crescent Grove（8080）・本番の庭（8280）・絵の表示（8281）のポートでは起動しない。
import ctypes
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request
from ctypes import wintypes

import psutil

HERE = os.path.dirname(os.path.abspath(__file__))
TEST = os.path.join(HERE, "test_garden")
PORT = int(os.environ.get("GARDEN_TEST_PORT") or 8290)
FORBIDDEN_PORTS = (8080, 8280, 8281)
PY = os.path.join(HERE, "venv", "Scripts", "python.exe")
DB = os.path.join(HERE, "worlds", "garden", ".clawblox", f"local-{PORT}.db")
WEATHER_JSON = os.path.join(HERE, "worlds", "garden", "assets", "weather.json")
STATE = os.path.join(TEST, "state.json")
RUNLOG = os.path.join(TEST, "runner.log")
TMP = os.path.join(TEST, "tmp")
STORE = "garden"
URL = f"http://127.0.0.1:{PORT}"
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
BOOT_WAIT = 120


def say(msg):
    print(msg, flush=True)


def log(msg):
    os.makedirs(TEST, exist_ok=True)
    with open(RUNLOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")


# ---- ジョブ（この台本が止まったら庭も撮影用 Chrome も止める。garden_supervisor.py と同じ作り） ----
class _BasicLimit(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]


class _IoCounters(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                                                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _ExtendedLimit(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _BasicLimit), ("IoInfo", _IoCounters), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


def join_kill_on_close_job():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    job = k32.CreateJobObjectW(None, None)
    if not job:
        log(f"ジョブを作れませんでした: {ctypes.get_last_error()}")
        return None
    info = _ExtendedLimit()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not k32.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info)):
        log(f"ジョブの設定に失敗しました: {ctypes.get_last_error()}")
        return None
    if not k32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(k32.GetCurrentProcess())):
        log(f"ジョブに入れられませんでした: {ctypes.get_last_error()}")
        return None
    return job


# ---- 様子 ----
def read_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def runner_proc():
    """動いている試験用の庭の台本（run）。無ければ None"""
    pid = read_state().get("runner_pid")
    if not pid:
        return None
    try:
        p = psutil.Process(pid)
        if any("garden_test.py" in a for a in p.cmdline()) and "run" in p.cmdline():
            return p
    except psutil.Error:
        pass
    return None


def answers():
    try:
        urllib.request.urlopen(URL + "/api.md", timeout=3).read(1)
        return True
    except Exception:
        return False


def is_test_port_arg(args):
    return any(a == "--port" and i + 1 < len(args) and args[i + 1] == str(PORT) for i, a in enumerate(args))


def strays():
    """試験用の庭の残り（このポートの clawblox と、一時フォルダが test_garden の下にある撮影用 Chrome）。本番の分は含めない"""
    out = []
    mark = TEST.lower()
    for q in psutil.process_iter(["name", "cmdline"]):
        try:
            name = (q.info["name"] or "").lower()
            args = q.info["cmdline"] or []
            cmd = " ".join(args).lower()
            if (name == "clawblox.exe" and is_test_port_arg(args)) or (name == "chrome.exe" and "clawblox-capture" in cmd and mark in cmd):
                out.append(q)
        except psutil.Error:
            pass
    return out


# ---- 天気を写す（本番の天気の台本が書いた weather.json → 試験用の保存庫） ----
def current_game(con):
    row = con.execute("SELECT game_id FROM data_stores WHERE store_name = ? AND key = 'boot' "
                      "ORDER BY updated_at DESC, rowid DESC LIMIT 1", (STORE,)).fetchone()
    return row[0] if row else None


def mirror_weather(game, last):
    """weather.json が変わっていれば、試験用の保存庫の今の起動へ "weather" と "weather_log" を書く。書いた weather.json の時刻を返す"""
    import start_garden  # 天気の記録の読み方・weather_log の書き方は本番と同じものを使う（記録は読むだけ）
    try:
        mtime = os.path.getmtime(WEATHER_JSON)
        if mtime == last:
            return last
        with open(WEATHER_JSON, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return last
    con = sqlite3.connect(DB, timeout=5)
    try:
        with con:
            con.execute(
                "INSERT INTO data_stores (game_id, store_name, key, value) VALUES (?, ?, 'weather', ?) "
                "ON CONFLICT (game_id, store_name, key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')",
                (game, STORE, json.dumps(data, ensure_ascii=False)))
        n = start_garden.write_weather_log(con, game)
    finally:
        con.close()
    log(f"天気を写しました（{data.get('key')}・{data.get('temp_c')}℃・天気の記録 {n} 件）")
    return mtime


# ---- 本体（start が裏で起動する） ----
def run():
    job = join_kill_on_close_job()
    os.makedirs(TMP, exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump({"runner_pid": os.getpid(), "port": PORT, "started": time.strftime("%Y-%m-%d %H:%M:%S")}, f)
    env = dict(os.environ)
    env.pop("GARDEN_DEBUG", None)  # 確かめ用の行動は通さない（本番と同じ）
    env.pop("GARDEN_WEATHER_HISTORY", None)  # 天気の記録は本番のものを読むだけ（試験用の庭は記録に足さない）
    env.pop("GARDEN_ALLOW_NAMES", None)  # 試験用の庭は誰でも入れる（ミナトなど柚月以外の名前で試すため）
    env.pop("WORLD_SPECTATOR_TOKEN", None)  # 見るだけの画面の札は本番のものを使わない（起動ごとの札）
    env.update({
        "PATH": os.path.join(HERE, "bin") + os.pathsep + env.get("PATH", ""),
        "PYTHONIOENCODING": "utf-8",
        "GARDEN_LOG": os.path.join(TEST, "garden.log"),
        "GARDEN_PROBLEMS": os.path.join(TEST, "garden_problems.txt"),
        "TMP": TMP, "TEMP": TMP,  # 撮影用 Chrome の一時フォルダを test_garden/tmp の下に（本番の見張り役が見分けるため）
    })
    out = open(os.path.join(TEST, "start_garden.out"), "a", encoding="utf-8")
    child = subprocess.Popen([PY, "-u", os.path.join(HERE, "start_garden.py"), "--port", str(PORT)], cwd=HERE, env=env,
                             stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW)
    log(f"試験用の庭を起動しました port={PORT} pid={child.pid} ジョブ={'あり' if job else 'なし'}")
    game, last = None, None
    while child.poll() is None:
        try:
            con = sqlite3.connect(DB, timeout=5) if os.path.exists(DB) else None
            if con is not None:
                try:
                    g = current_game(con)
                finally:
                    con.close()
                if g and g != game:
                    game, last = g, None  # 新しい起動には天気を書き直す
                if game:
                    last = mirror_weather(game, last)
        except Exception as e:
            log(f"天気を写せませんでした: {e}")
        time.sleep(2)
    log(f"試験用の庭が止まりました（終了コード {child.returncode}）")


# ---- 操作 ----
def start():
    if PORT in FORBIDDEN_PORTS:
        say(f"ポート {PORT} は本番か柚月のものなので、試験用の庭は起動しません")
        return 1
    if runner_proc():
        say(f"試験用の庭はもう動いています: {URL}")
        return 0
    for q in strays():  # 前の試験の残り（試験用の分だけ）
        try:
            q.kill()
        except psutil.Error:
            pass
    os.makedirs(TEST, exist_ok=True)
    t0 = time.time()
    flags = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    args = [PY, "-u", os.path.abspath(__file__), "run"]
    kw = dict(cwd=HERE, stdin=subprocess.DEVNULL, stdout=open(os.path.join(TEST, "runner.out"), "a", encoding="utf-8"),
              stderr=subprocess.STDOUT)
    try:
        # 起動した側（シェルなど）が終わっても試験用の庭が残るよう、そちらのジョブから抜けて起動する
        subprocess.Popen(args, creationflags=flags | CREATE_BREAKAWAY_FROM_JOB, **kw)
    except OSError:
        subprocess.Popen(args, creationflags=flags, **kw)
    while time.time() - t0 < BOOT_WAIT:
        if answers() and weather_ready():
            say(f"試験用の庭が起動しました（{time.time() - t0:.1f} 秒）: {URL}")
            return 0
        time.sleep(0.5)
    say(f"試験用の庭の起動を確かめられませんでした。{os.path.join(TEST, 'start_garden.out')} と {RUNLOG} を見てください")
    return 1


def weather_ready():
    """今の起動に天気が写っているか（空が出る状態か）"""
    try:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=5)
        try:
            g = current_game(con)
            return bool(g and con.execute("SELECT 1 FROM data_stores WHERE game_id = ? AND store_name = ? AND key = 'weather'",
                                          (g, STORE)).fetchone())
        finally:
            con.close()
    except sqlite3.Error:
        return False


def stop():
    p = runner_proc()
    if p:
        try:
            p.kill()  # ジョブで庭も撮影用 Chrome も止まる
            p.wait(5)
        except psutil.Error:
            pass
    time.sleep(1)
    left = strays()
    for q in left:
        try:
            q.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(left, timeout=5)
    left = strays()
    say("試験用の庭を止めました" if not left else f"まだ残っています: {[q.pid for q in left]}")
    return 0 if not left else 1


def reset():
    if PORT in FORBIDDEN_PORTS or not os.path.basename(DB).startswith(f"local-{PORT}."):
        say("試験用の庭のポートではないので、保存庫は消しません")
        return 1
    if stop():
        return 1
    removed = 0
    for f in (DB, DB + "-wal", DB + "-shm"):
        if os.path.exists(f):
            os.remove(f)
            removed += 1
    shutil.rmtree(TMP, ignore_errors=True)
    say(f"試験用の保存庫を消しました（{removed} 個のファイル）。最初の並びから起動します")
    return start()


def status():
    p = runner_proc()
    st = read_state()
    say(json.dumps({"port": PORT, "url": URL, "running": bool(p), "answers": answers(),
                    "runner_pid": p.pid if p else None, "started": st.get("started") if p else None,
                    "db": DB, "db_exists": os.path.exists(DB)}, ensure_ascii=False, indent=1))
    return 0


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    fn = {"start": start, "stop": stop, "reset": reset, "status": status, "run": run}.get(cmd)
    if not fn:
        say(__doc__ or "start / reset / stop / status")
        return 2
    return fn() or 0


if __name__ == "__main__":
    sys.exit(main())
