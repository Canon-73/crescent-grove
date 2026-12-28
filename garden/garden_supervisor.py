# garden: 庭の見張り役。庭（start_garden.py → clawblox）・天気の台本・絵の表示（viewer）の三つを動かし続ける
#
# タスクスケジューラの CrescentGrove_Garden（ログオン時）から pythonw.exe で起動される。窓は一つも出さない:
# 子はすべて CREATE_NO_WINDOW で起動し、start_garden.py も clawblox を同じ印で起動する。
# 自分自身をジョブ（閉じたら中を全部止める）に入れるので、見張り役が止まると子も孫（clawblox・撮影用 Chrome）も一緒に止まる。
# タスクを終了すれば三つとも止まる、という形にするため。
#
# 落ちた子は間をあけて上げ直す。続けて落ちるときは間を 3 → 6 → 12 … 300 秒まで延ばし、10 分続けて動けば元に戻す。
# 上げ直したことと理由は logs/garden_supervisor.log に残す。柚月には何も見せない（インフラの異常は柚月に見せない決まり）。
#
# 外からの合図（garden_ctl.sh が置く）:
#   run/restart_garden  … 庭だけを今すぐ起動し直す（間は延ばさない）
#   run/garden_debug    … これがあるあいだ、庭を GARDEN_DEBUG=1（確かめ用の行動 Debug* を通す）で起動する
#
# 庭へ渡すもの（本番だけ。試験用の庭 garden_test.py には渡さない）:
#   WORLD_SPECTATOR_TOKEN … 見るだけの画面の札。run/spectator_token.txt に一度だけ作って使い回す（起動し直しても URL が変わらない）。
#                           開く URL は「庭を見る.url」に書く（ダブルクリックでブラウザが開く）
#
# 庭の保存庫の写し: 1時間おきに、本番の保存庫（worlds/garden/.clawblox/local-8280.db）を SQLite の複写の機能で
# 書きかけの無い写しにして、天気の記録と一緒に CG の data/garden_save/ に置く。毎朝3時の日付ごとの控え
# （core/backup_snapshot.py。workspace/ と data/ を写す）とミラーに、柚月が庭に残したもの（積んだ物・模様替えの並び・
# 物置の中身・雪だるま）が乗るように。動いている保存庫をそのまま写すと、書きかけの状態を写すおそれがあるため
#   GARDEN_ALLOW_NAMES    … 庭に入ってよい名前（柚月の名前。CG の settings.json の profile.agent.name）。席は一つなので、
#                           見るだけの画面のチャットなど、ほかの名前の join で柚月の席が取られないように（main.lua が外す）
import ctypes
import json
import logging
import logging.handlers
import msvcrt
import os
import subprocess
import sys
import time
import urllib.request
import uuid
from ctypes import wintypes

import psutil

HERE = os.path.dirname(os.path.abspath(__file__))
LOGS = os.path.join(HERE, "logs")
RUN = os.path.join(HERE, "run")
PY = os.path.join(HERE, "venv", "Scripts", "python.exe")  # 庭専用の Python（psutil・requests 入り。CG の venv とは別）
PORT = 8280
RESTART_REQUEST = os.path.join(RUN, "restart_garden")
DEBUG_FLAG = os.path.join(RUN, "garden_debug")
STATUS = os.path.join(RUN, "garden_status.json")
CREATE_NO_WINDOW = 0x08000000
GARDEN_DB = os.path.join(HERE, "worlds", "garden", ".clawblox", "local-8280.db")
WEATHER_HISTORY = os.path.join(HERE, "weather", "weather_history.jsonl")
SAVE_DIR = os.path.join(os.path.dirname(HERE), "data", "garden_save")  # CG の data/ の下
SAVE_EVERY = 3600
SPECTATOR_TOKEN = os.path.join(RUN, "spectator_token.txt")
SPECTATE_URL_FILE = os.path.join(HERE, "庭を見る.url")
CG_SETTINGS = os.path.join(os.path.dirname(HERE), "settings.json")  # CG の settings.json（garden/ の一つ上が CG の置き場）
DEFAULT_AGENT_NAME = "柚月"
TEST_MARK = "test_garden"  # 試験用の庭（garden_test.py）の置き場の名前。これを含むプロセスは本番の側で止めない

FIRST_DELAY = 3
MAX_DELAY = 300
STABLE_SECONDS = 600
OUT_MAX_BYTES = 5 * 1024 * 1024
# 庭が生きていても応答しないときのため、ときどき api.md を取ってみる。起動直後は待つ。続けて答えなければ起動し直す
PROBE_URL = f"http://127.0.0.1:{PORT}/api.md"
PROBE_AFTER = 90
PROBE_EVERY = 30
PROBE_FAILS = 3

CHILDREN = {
    "garden": {"args": [PY, "-u", "start_garden.py", "--port", str(PORT)], "cwd": HERE, "out": "start_garden.out"},
    "weather": {"args": [PY, "-u", "garden_weather.py", "--loop", "600"], "cwd": os.path.join(HERE, "weather"), "out": "weather.out"},
    "viewer": {"args": [PY, "-u", "viewer_server.py"], "cwd": HERE, "out": "viewer.out"},
}
# 絵の表示（体のビューア）は作者の工房用で、公開版には入っていない。無ければ動かさない
if not os.path.exists(os.path.join(HERE, "viewer_server.py")):
    CHILDREN.pop("viewer")

log = logging.getLogger("garden_supervisor")


def setup_log():
    os.makedirs(LOGS, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(os.path.join(LOGS, "garden_supervisor.log"), maxBytes=1024 * 1024, backupCount=3, encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(h)
    log.setLevel(logging.INFO)


def single_instance():
    """二つ目の見張り役は起動しない（ロックを握ったまま返す。握れなければ None）"""
    os.makedirs(RUN, exist_ok=True)
    f = open(os.path.join(RUN, "garden_supervisor.lock"), "a+")
    try:
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        f.close()
        return None
    return f


# ---- ジョブ（見張り役が止まったら子も孫も止める） ----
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
        log.info("ジョブを作れませんでした（見張り役が止まっても子が残ることがあります）: %s", ctypes.get_last_error())
        return None
    info = _ExtendedLimit()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not k32.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info)):
        log.info("ジョブの設定に失敗しました: %s", ctypes.get_last_error())
        return None
    if not k32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(k32.GetCurrentProcess())):
        log.info("見張り役をジョブに入れられませんでした（見張り役が止まっても子が残ることがあります）: %s", ctypes.get_last_error())
        return None
    return job  # 閉じると中が全部止まるので、見張り役が生きているあいだ握り続ける


# ---- 子の起動と停止 ----
def kill_tree(pid):
    try:
        p = psutil.Process(pid)
        procs = p.children(recursive=True) + [p]
    except psutil.Error:
        return
    for q in procs:
        try:
            q.kill()
        except psutil.Error:
            pass
    psutil.wait_procs(procs, timeout=5)


def is_port_arg(args, port):
    """起動引数に --port <port> がそのまま入っているか（8280 と 8290 などを取り違えないよう、文字の一部では見ない）"""
    return any(a == "--port" and i + 1 < len(args) and args[i + 1] == str(port) for i, a in enumerate(args))


def kill_stray_garden():
    """8280 の clawblox と、その撮影用 Chrome が残っていたら止める（前の起動の残り。ポートの取り合いを防ぐ）。
    試験用の庭（garden_test.py）の分は拾わない: 試験用の撮影用 Chrome は一時フォルダが test_garden の下にあるので見分けられる"""
    killed = []
    for q in psutil.process_iter(["name", "cmdline"]):
        try:
            name = (q.info["name"] or "").lower()
            args = q.info["cmdline"] or []
            cmd = " ".join(args)
            if (name == "clawblox.exe" and is_port_arg(args, PORT)) or (
                    name == "chrome.exe" and "clawblox-capture" in cmd and TEST_MARK not in cmd.lower()):
                q.kill()
                killed.append(name)
        except psutil.Error:
            pass
    if killed:
        names = sorted(set(killed))
        log.info("前の起動の残りを止めました（%s）", "・".join(f"{n} {killed.count(n)} 個" for n in names))


def spectator_token():
    """見るだけの画面の札（一度作ったら変えない）。開く URL のファイルも、無ければ・違えば書き直す"""
    os.makedirs(RUN, exist_ok=True)
    token = None
    try:
        with open(SPECTATOR_TOKEN, encoding="utf-8") as f:
            token = f.read().strip() or None
    except OSError:
        pass
    if not token:
        token = str(uuid.uuid4())
        with open(SPECTATOR_TOKEN, "w", encoding="utf-8") as f:
            f.write(token + "\n")
        log.info("見るだけの画面の札を作りました（%s）", SPECTATOR_TOKEN)
    body = f"[InternetShortcut]\r\nURL=http://127.0.0.1:{PORT}/?spectator_token={token}\r\n"
    try:
        with open(SPECTATE_URL_FILE, encoding="ascii") as f:
            same = f.read() == body
    except (OSError, ValueError):
        same = False
    if not same:
        with open(SPECTATE_URL_FILE, "w", encoding="ascii", newline="") as f:
            f.write(body)
    return token


def agent_name():
    """庭に入ってよい名前（柚月の名前）。CG の settings.json を読むだけ。読めなければ「柚月」"""
    try:
        with open(CG_SETTINGS, encoding="utf-8") as f:
            name = json.load(f).get("profile", {}).get("agent", {}).get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    except (OSError, ValueError, AttributeError):
        pass
    return DEFAULT_AGENT_NAME


def save_copy():
    """本番の保存庫と天気の記録の写しを data/garden_save へ置く（置き換えは一度に。写しの途中で止まっても前の写しが残る）"""
    import shutil
    import sqlite3
    if not os.path.exists(GARDEN_DB):
        return
    os.makedirs(SAVE_DIR, exist_ok=True)
    dst = os.path.join(SAVE_DIR, "local-8280.db")
    tmp = dst + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    src = sqlite3.connect(f"file:{GARDEN_DB}?mode=ro", uri=True, timeout=10)
    out = sqlite3.connect(tmp)
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    os.replace(tmp, dst)
    if os.path.exists(WEATHER_HISTORY):
        shutil.copyfile(WEATHER_HISTORY, os.path.join(SAVE_DIR, "weather_history.jsonl.tmp"))
        os.replace(os.path.join(SAVE_DIR, "weather_history.jsonl.tmp"), os.path.join(SAVE_DIR, "weather_history.jsonl"))


def tail(path, n=5):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return [l.rstrip() for l in f.readlines()[-n:] if l.strip()]
    except OSError:
        return []


class Child:
    def __init__(self, name, spec):
        self.name, self.spec = name, spec
        self.proc = None
        self.started = 0.0
        self.delay = FIRST_DELAY
        self.next_start = 0.0
        self.restarts = 0
        self.quick_fails = 0
        self.last_reason = ""
        self.last_probe = 0.0
        self.probe_fails = 0

    def out_path(self):
        return os.path.join(LOGS, self.spec["out"])

    def start(self):
        env = dict(os.environ)
        env["PATH"] = os.path.join(HERE, "bin") + os.pathsep + env.get("PATH", "")  # clawblox が esbuild を探す
        env["PYTHONIOENCODING"] = "utf-8"
        env.pop("GARDEN_DEBUG", None)
        if self.name == "garden":
            kill_stray_garden()
            if os.path.exists(DEBUG_FLAG):
                env["GARDEN_DEBUG"] = "1"
            try:
                env["WORLD_SPECTATOR_TOKEN"] = spectator_token()
            except Exception as e:
                log.info("見るだけの画面の札を用意できませんでした（起動ごとの札になります）: %s", e)
            env["GARDEN_ALLOW_NAMES"] = agent_name()
        out = self.out_path()
        if os.path.exists(out) and os.path.getsize(out) > OUT_MAX_BYTES:
            os.replace(out, out + ".1")
        f = open(out, "a", encoding="utf-8")
        f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} 起動 =====\n")
        f.flush()
        try:
            self.proc = subprocess.Popen(self.spec["args"], cwd=self.spec["cwd"], env=env, stdin=subprocess.DEVNULL,
                                         stdout=f, stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW)
        finally:
            f.close()
        self.started = time.time()
        debug = "（確かめ用 GARDEN_DEBUG=1）" if env.get("GARDEN_DEBUG") == "1" else ""
        log.info("%s を起動しました pid=%s%s", self.name, self.proc.pid, debug)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            kill_tree(self.proc.pid)
        if self.name == "garden":
            kill_stray_garden()
        self.proc = None

    def check(self, now):
        if self.proc is not None:
            code = self.proc.poll()
            if code is None:
                if self.name == "garden":
                    self.probe(now)
                return
            ran = now - self.started
            self.proc = None
            # 続けて落ちるたびに間を倍に延ばす。しばらく動けていたなら元の間に戻す
            self.quick_fails = 0 if ran >= STABLE_SECONDS else self.quick_fails + 1
            self.delay = min(FIRST_DELAY * 2 ** max(self.quick_fails - 1, 0), MAX_DELAY)
            self.next_start = now + self.delay
            self.restarts += 1
            self.last_reason = f"終了コード {code}・動いていた時間 {int(ran)} 秒"
            log.info("%s が止まりました（%s）。%s 秒後に上げ直します", self.name, self.last_reason, self.delay)
            for line in tail(self.out_path()):
                log.info("  %s の最後の出力: %s", self.name, line)
            if self.name == "garden":
                for line in tail(os.path.join(HERE, "garden.log")):
                    log.info("  garden.log の最後: %s", line)
            return
        if now >= self.next_start:
            self.start()

    def probe(self, now):
        if now - self.started < PROBE_AFTER or now - self.last_probe < PROBE_EVERY:
            return
        self.last_probe = now
        try:
            with urllib.request.urlopen(PROBE_URL, timeout=5) as r:
                r.read(1)
            self.probe_fails = 0
            return
        except Exception as e:
            self.probe_fails += 1
            log.info("garden の 8280 が応答しません（%s 回目）: %s", self.probe_fails, e)
        if self.probe_fails >= PROBE_FAILS:
            self.probe_fails = 0
            self.restarts += 1
            self.restart_now(f"8280 が {PROBE_FAILS} 回続けて応答しなかった")

    def restart_now(self, reason):
        log.info("%s を起動し直します（%s）", self.name, reason)
        self.stop()
        self.quick_fails = 0
        self.delay = FIRST_DELAY
        self.next_start = 0.0
        self.last_reason = reason

    def status(self):
        alive = self.proc is not None and self.proc.poll() is None
        return {"running": alive, "pid": self.proc.pid if alive else None,
                "since": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.started)) if alive else None,
                "restarts": self.restarts, "last_reason": self.last_reason,
                "next_start_in": None if alive else max(0, int(self.next_start - time.time()))}


def main():
    setup_log()
    lock = single_instance()
    if lock is None:
        log.info("見張り役はもう動いているので、こちらは起動しません")
        return
    job = join_kill_on_close_job()
    log.info("見張り役を起動しました pid=%s ジョブ=%s", os.getpid(), "あり" if job else "なし")
    children = {n: Child(n, s) for n, s in CHILDREN.items()}
    last_status = 0.0
    last_save = time.time() - SAVE_EVERY + 120  # 起動の2分後に最初の写しを作る
    while True:
        try:
            now = time.time()
            if os.path.exists(RESTART_REQUEST):
                try:
                    os.remove(RESTART_REQUEST)
                except OSError:
                    pass
                children["garden"].restart_now("頼まれた起動し直し" + ("・確かめ用" if os.path.exists(DEBUG_FLAG) else ""))
            for c in children.values():
                c.check(now)
            if now - last_status >= 5:
                last_status = now
                data = {"supervisor_pid": os.getpid(), "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
                        "children": {n: c.status() for n, c in children.items()}}
                tmp = STATUS + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=1)
                os.replace(tmp, STATUS)
            if now - last_save >= SAVE_EVERY:
                last_save = now
                try:
                    save_copy()
                except Exception as e:
                    log.info("庭の保存庫の写しを作れませんでした（次の回にまた作ります）: %s", e)
        except Exception as e:  # 見張り役自身は何があっても止まらない
            log.exception("見張りの途中でつまずきました（続けます）: %s", e)
        time.sleep(1)


if __name__ == "__main__":
    main()
