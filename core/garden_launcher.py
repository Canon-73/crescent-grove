"""
garden_launcher - サーバと一緒に庭（garden/ の clawblox の世界）を起動する役。配布版と、自分の手元で庭を動かしたい人のため。

**dev（作者の母艦）はこれを使わない。** 母艦の庭はタスク CrescentGrove_Garden の見張り役（garden/garden_supervisor.py）が
常時動かしている。ここが動くのは config.yaml に `garden.launch: true` があるときだけで、dev の config.yaml には
`garden:` 自体が無いので、何もしない（`garden.enabled` が無ければ従来どおり、庭の道具の見せ方も変えない）。

設定（config.yaml の garden:。配布版の既定は dist_template/config.yaml）:
    enabled: false にすると、住人の道具に go_to_garden（庭へ出る）を出さず、庭も起動しない
    launch:  true のとき、サーバの起動時に庭（clawblox）と天気の台本を起動する
    port:    庭のポート（CG のポートと別にする。clawblox の既定 8080 は使わない）
    place:   庭の場所 {name, lat, lon, amedas_station, weather_model, tz_offset}。無ければ旭川
    home:    庭の書き込み先（data-root からの相対。既定 "garden"）

やること:
- 庭の世界を、インストール先（読み取り専用）から data-root/garden/worlds/garden へ写して、そこで動かす
  （clawblox は世界のフォルダに保存庫 .clawblox/ と renderer/dist/ を書くため）。写すのはコード（main.lua 等）と
  公開してよい素材（garden/public_assets）だけ。体（assets/player.glb）は無いときと、前に配った人形のままのときだけ置く（自分の体に差し替えたら残す）。
- 子（start_garden.py → clawblox、天気の台本）は、サーバが握るジョブ（閉じたら中を全部止める）に入れる。
  サーバが止まれば庭も止まる。落ちたら間をあけて上げ直す（3→6→…300 秒。10 分続けて動けば元に戻す）。
- 様子は data-root/garden/logs/launcher.log に残す。住人には何も見せない（インフラの異常は住人に見せない決まり）。
  庭へ出られないときは、庭モード（core/garden_mode.py）が「道具の側の不調」として返す。
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from core.paths import bundle_root, data_root
from core.time_utils import tlog

DEFAULT_PORT = 43180
DEFAULT_PLACE = {"name": "旭川", "lat": 43.7707, "lon": 142.3650, "amedas_station": "12442", "weather_model": "jma"}
# CG・母艦の庭・試験用の庭・絵の表示のポート。ここでは使わない
RESERVED_PORTS = (8080, 8280, 8281, 8290)
CREATE_NO_WINDOW = 0x08000000
CREATE_SUSPENDED = 0x00000004
FIRST_DELAY = 3
MAX_DELAY = 300
STABLE_SECONDS = 600
WEATHER_LOOP_SECONDS = 600

# 世界のうち、インストール先から毎回写し直すコード（利用者が手で直すものではない）
WORLD_CODE_FILES = ("main.lua", "API.md", "world.toml", "renderer/package.json")
WORLD_CODE_DIRS = ("renderer/src",)

# 前に配った既定の人形（中身の SHA-256）。世界にある体がこれとまったく同じなら、自分で置いた体ではないので新しい人形に替える。
# 1つ目は v0.1.16 まで: 服の部品の高さを体の高さと取り違えて、約2倍の大きさに描かれていた
OLD_DOLLS = ("69822e60b0ca3e0b82825419f95db88db478945fcfe70dcc6a5785296d59d06f",)

_started = False
_lock = threading.Lock()


# ---------------------------------------------------------------- 設定

def garden_config(config: dict) -> dict:
    g = (config or {}).get("garden")
    return g if isinstance(g, dict) else {}


def place_of(config: dict) -> dict:
    """庭の場所（足りない所は旭川の値で埋める）。時差は garden.place.tz_offset、無ければ time.tz_offset、無ければ 9"""
    raw = garden_config(config).get("place")
    raw = raw if isinstance(raw, dict) else {}
    place = dict(DEFAULT_PLACE)
    for k in ("name", "amedas_station", "weather_model"):
        if isinstance(raw.get(k), str):
            place[k] = raw[k].strip()
    for k in ("lat", "lon"):
        try:
            place[k] = float(raw[k])
        except (KeyError, TypeError, ValueError):
            pass
    tz = raw.get("tz_offset", (config.get("time") or {}).get("tz_offset", 9))
    try:
        place["tz_offset"] = float(tz)
    except (TypeError, ValueError):
        place["tz_offset"] = 9.0
    if not place["weather_model"]:
        place["weather_model"] = "jma"
    return place


def agent_name(config: dict) -> str:
    """庭に入ってよい名前。サテライト（programs/garden/_text.py:agent_name）と同じ決め方"""
    name = (((config.get("profile") or {}).get("agent") or {}).get("name") or "")
    name = name.strip() if isinstance(name, str) else ""
    return name or "柚月"


def honorific(config: dict) -> str:
    """住人から見た持ち主の呼び名。サテライト（programs/garden/_text.py:honorific）と同じ決め方"""
    h = (((config.get("profile") or {}).get("user") or {}).get("honorific") or "")
    h = h.strip() if isinstance(h, str) else ""
    return h or "ご主人様"


# ---------------------------------------------------------------- 世界を写す

def _copy_if_changed(src: Path, dst: Path) -> bool:
    if dst.exists() and dst.stat().st_size == src.stat().st_size and dst.read_bytes() == src.read_bytes():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".tmp")
    shutil.copyfile(src, tmp)
    os.replace(tmp, dst)
    return True


def _is_old_doll(body: Path) -> bool:
    """前に配った既定の人形のままか（自分で作った・手を加えた体なら False）"""
    return hashlib.sha256(body.read_bytes()).hexdigest() in OLD_DOLLS


def sync_world(src_garden: Path, world: Path, place_name: str) -> list:
    """インストール先の庭（src_garden = <bundle>/garden）から、動かす世界（world）へコードと素材を写す。写した物の一覧を返す。

    - コード（main.lua・API.md・world.toml・renderer の src と package.json）は毎回そろえる
    - 小物（public_assets/props/*.glb）と、庭に来る動物（public_assets/animals/*.glb）もそろえる。
      体（public_assets/player.glb）は、world に player.glb が無いときと、前に配った人形（OLD_DOLLS）のままのときだけ置く
    - 世界の中のほかの物（保存庫 .clawblox/・renderer/dist/・自分で置いた体・weather.json）には触らない
    """
    src_world = src_garden / "worlds" / "garden"
    done = []
    same = src_world.resolve() == world.resolve()
    if not same:
        for rel in WORLD_CODE_FILES:
            s = src_world / rel
            if s.is_file() and _copy_if_changed(s, world / rel):
                done.append(rel)
        for rel in WORLD_CODE_DIRS:
            for s in sorted((src_world / rel).rglob("*")):
                if s.is_file() and "__pycache__" not in s.parts:
                    r = s.relative_to(src_world)
                    if _copy_if_changed(s, world / r):
                        done.append(str(r).replace("\\", "/"))
        # API.md の地名を庭の場所に合わせる（写した先だけ。インストール先の元は旭川のまま）
        api = world / "API.md"
        if api.is_file() and place_name != "旭川":
            text = api.read_text(encoding="utf-8")
            new = text.replace("旭川の", f"{place_name}の" if place_name else "")
            if new != text:
                api.write_text(new, encoding="utf-8")
    assets = src_garden / "public_assets"
    for sub in ("props", "animals"):  # 動物の形が無い家では、renderer が単純な丸い形で描く
        for s in sorted((assets / sub).glob("*.glb")):
            if _copy_if_changed(s, world / "assets" / sub / s.name):
                done.append(f"assets/{sub}/{s.name}")
    body = world / "assets" / "player.glb"
    if (assets / "player.glb").is_file() and (not body.exists() or _is_old_doll(body)):
        if _copy_if_changed(assets / "player.glb", body):
            done.append("assets/player.glb")
    return done


# ---------------------------------------------------------------- ジョブ（サーバが止まったら庭も止める）

def _kill_on_close_job():
    """閉じたら中を全部止めるジョブを作って返す（Windows のみ。作れなければ None）。サーバが握り続ける"""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    class _Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class _Io(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                                                    "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _Ext(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", _Basic), ("IoInfo", _Io), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    job = k32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _Ext()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not k32.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info)):
        k32.CloseHandle(wintypes.HANDLE(job))
        return None
    return job


def _assign(job, proc) -> bool:
    if job is None or os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    return bool(k32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(int(proc._handle))))


def _resume(proc) -> bool:
    """CREATE_SUSPENDED で起動した子を動かし始める（Popen はスレッドの手綱を持たないので、プロセスごと再開する）"""
    import ctypes
    from ctypes import wintypes
    ntdll = ctypes.WinDLL("ntdll")
    return ntdll.NtResumeProcess(wintypes.HANDLE(int(proc._handle))) == 0


def _kill_tree(proc) -> None:
    if proc is None or proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                       creationflags=CREATE_NO_WINDOW)
    else:
        proc.kill()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


# ---------------------------------------------------------------- 子の見張り

class _Child:
    def __init__(self, name, args, cwd, env, out_path, job, log):
        self.name, self.args, self.cwd, self.env, self.out_path = name, args, cwd, env, out_path
        self.job, self.log = job, log
        self.proc = None
        self.started = 0.0
        self.quick_fails = 0
        self.next_start = 0.0

    def start(self):
        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        if self.out_path.exists() and self.out_path.stat().st_size > 5 * 1024 * 1024:
            os.replace(self.out_path, self.out_path.with_name(self.out_path.name + ".1"))
        with open(self.out_path, "a", encoding="utf-8") as f:
            f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} 起動 =====\n")
            f.flush()
            # 止めた状態（CREATE_SUSPENDED）で起動し、ジョブに入れてから動かす。動き出す前に入れるので、
            # 孫（clawblox・撮影用 Chrome）も必ずジョブの中に生まれ、サーバが止まれば一緒に止まる
            proc = subprocess.Popen(self.args, cwd=str(self.cwd), env=self.env, stdin=subprocess.DEVNULL,
                                    stdout=f, stderr=subprocess.STDOUT,
                                    creationflags=CREATE_NO_WINDOW | CREATE_SUSPENDED)
        if not _assign(self.job, proc) or not _resume(proc):
            # ジョブに入れられない子は動かさない（サーバが止まっても庭が残り、次の起動でポートが重なるため）
            proc.kill()
            proc.wait(timeout=10)
            raise RuntimeError("子をジョブに入れられなかったので、動かさずに止めました")
        self.proc = proc
        self.started = time.time()
        self.log(f"{self.name} を起動しました pid={self.proc.pid}")

    def check(self, now):
        if self.proc is not None:
            code = self.proc.poll()
            if code is None:
                return
            ran = now - self.started
            self.proc = None
            self.quick_fails = 0 if ran >= STABLE_SECONDS else self.quick_fails + 1
            delay = min(FIRST_DELAY * 2 ** max(self.quick_fails - 1, 0), MAX_DELAY)
            self.next_start = now + delay
            self.log(f"{self.name} が止まりました（終了コード {code}・動いていた時間 {int(ran)} 秒）。{delay} 秒後に上げ直します")
            return
        if now >= self.next_start:
            self.start()

    def stop(self):
        _kill_tree(self.proc)
        self.proc = None


class GardenRunner:
    """庭（start_garden.py）と天気の台本（garden_weather.py）を動かし続ける"""

    def __init__(self, src_garden: Path, home: Path, port: int, place: dict, allow_name: str,
                 python: str = None):
        self.src_garden = src_garden
        self.home = home
        self.world = home / "worlds" / "garden"
        self.port = port
        self.place = place
        self.allow_name = allow_name
        self.python = python or sys.executable
        self.logs = home / "logs"
        self.job = None
        self.children = []
        self._stop = threading.Event()
        self._thread = None

    def log(self, msg: str) -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        try:
            self.logs.mkdir(parents=True, exist_ok=True)
            with open(self.logs / "launcher.log", "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass
        tlog(f"[garden] {msg}")

    def _env(self) -> dict:
        bin_dir = self.src_garden / "bin"
        env = dict(os.environ)
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")  # clawblox が esbuild を探す
        env["PYTHONIOENCODING"] = "utf-8"
        env.pop("GARDEN_DEBUG", None)  # 確かめ用の行動は通さない
        tmp = self.home / "tmp"  # 撮影用 Chrome の一時フォルダ
        tmp.mkdir(parents=True, exist_ok=True)
        env["TMP"] = env["TEMP"] = str(tmp)
        env.update({
            "GARDEN_WORLD": str(self.world),
            "GARDEN_CLAWBLOX": str(bin_dir / "clawblox.exe"),
            "GARDEN_PORT": str(self.port),
            "GARDEN_LOG": str(self.logs / "garden.log"),
            "GARDEN_PROBLEMS": str(self.logs / "garden_problems.txt"),
            "GARDEN_WEATHER_HISTORY": str(self.home / "weather" / "weather_history.jsonl"),
            "GARDEN_ALLOW_NAMES": self.allow_name,
            "GARDEN_PLACE": json.dumps({"name": self.place["name"], "lat": self.place["lat"], "lon": self.place["lon"],
                                        "tz_offset_hours": self.place["tz_offset"]}, ensure_ascii=False),
            "GARDEN_LAT": str(self.place["lat"]),
            "GARDEN_LON": str(self.place["lon"]),
            "GARDEN_AMEDAS_STATION": self.place["amedas_station"],
            "GARDEN_WEATHER_MODEL": self.place["weather_model"],
            "GARDEN_TZ_OFFSET": str(self.place["tz_offset"]),
        })
        return env

    def prepare(self) -> bool:
        exe = self.src_garden / "bin" / "clawblox.exe"
        if not exe.is_file():
            self.log(f"clawblox.exe が見つからないので、庭は起動しません（{exe}。置き方は garden/README.md）")
            return False
        (self.home / "weather").mkdir(parents=True, exist_ok=True)
        done = sync_world(self.src_garden, self.world, self.place["name"])
        if done:
            self.log(f"庭の世界をそろえました（{len(done)} 件）: {', '.join(done[:8])}{' …' if len(done) > 8 else ''}")
        return True

    def start(self) -> bool:
        if not self.prepare():
            return False
        if os.name != "nt":
            self.log("庭（clawblox.exe）は Windows でだけ起動します")
            return False
        self.job = _kill_on_close_job()
        if self.job is None:
            # ジョブが無いと、サーバが止まっても庭が残り、次の起動でポートが重なる。起動しない
            self.log("ジョブを作れなかったので、庭は起動しません")
            return False
        env = self._env()
        g = self.src_garden
        self.children = [
            _Child("garden", [self.python, "-u", str(g / "start_garden.py"), "--port", str(self.port)], g, env,
                   self.logs / "start_garden.out", self.job, self.log),
            _Child("weather", [self.python, "-u", str(g / "weather" / "garden_weather.py"), "--loop", str(WEATHER_LOOP_SECONDS)],
                   g / "weather", env, self.logs / "weather.out", self.job, self.log),
        ]
        self.log(f"庭を起動します（ポート {self.port}・場所 {self.place['name'] or '(名前なし)'}・世界 {self.world}）")
        # 最初の起動はここで行い、ジョブに入れて動かせたことを確かめてから見張りに渡す。
        # 入れられなければ（＝この家では庭を安全に動かせない）全部止めて False を返し、庭の道具を隠してもらう
        try:
            for c in self.children:
                c.start()
        except Exception as e:
            self.log(f"庭を起動できなかったので、止めて庭の道具を隠します: {type(e).__name__}: {e}")
            self.stop()
            return False
        self._thread = threading.Thread(target=self._loop, name="garden-launcher", daemon=True)
        self._thread.start()
        return True

    def _loop(self):
        while not self._stop.is_set():
            now = time.time()
            for c in self.children:
                try:
                    c.check(now)
                except Exception as e:  # 起動に失敗しても見張りは続ける
                    c.proc = None
                    c.quick_fails += 1
                    c.next_start = now + min(FIRST_DELAY * 2 ** c.quick_fails, MAX_DELAY)
                    self.log(f"{c.name} を起動できませんでした: {type(e).__name__}: {e}")
            self._stop.wait(1)

    def stop(self):
        self._stop.set()
        for c in self.children:
            c.stop()


_runner = None


def _hide_garden_tools() -> None:
    """庭へ出る道具を住人に出さない（庭が無効・起動できないとき。壊れた道具を見せないため）"""
    try:
        from core import garden_mode
        garden_mode.DISABLED = True
    except ImportError:
        pass


def start_from_config(config: dict) -> "GardenRunner | None":
    """サーバの起動時に一度だけ呼ばれる（core/startup.py）。garden.launch が true のときだけ庭を起動する。

    garden.enabled が false なら、庭の道具（go_to_garden）を出さないよう庭モードに伝える。どちらも無ければ何もしない（dev）。
    起動できなかったとき（clawblox.exe が無い・ポートが重なる）も庭の道具を出さない。理由は launcher.log とサーバのログに残す。
    """
    global _started, _runner
    g = garden_config(config)
    if g.get("enabled") is False:
        _hide_garden_tools()
        return None
    if not g:
        return None  # dev（garden: が無い）。名前・地名・道具の見せ方を一切変えない
    # garden: を書いた家では、庭モードが住人に見せる文の名前と呼び名・地名を、この家のものにする
    # （自分で起動した庭へつなぐ launch: false のときも。既定の柚月・ご主人様・旭川は dev 用）
    try:
        from core import garden_mode
        garden_mode.AGENT_NAME = agent_name(config)
        garden_mode.HONORIFIC = honorific(config)
    except ImportError:
        pass
    place = place_of(config)
    os.environ["CG_GARDEN_PLACE_NAME"] = place["name"]
    if g.get("launch") is not True:
        return None
    with _lock:
        if _started:
            return _runner
        _started = True
    try:
        port = int(g.get("port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        port = DEFAULT_PORT
    server_port = (config.get("server") or {}).get("port")
    if port in RESERVED_PORTS or str(port) == str(server_port):
        tlog(f"[garden] 庭のポート {port} は CG かほかの庭と重なるので、庭は起動しません（config.yaml の garden.port を変えてください）")
        _hide_garden_tools()
        return None
    # 庭の URL を、本体（庭モード）とサテライトに渡す（サテライトには manifest の env: CG_GARDEN_ で届く）。
    # .env に別の CG_GARDEN_URL があっても、起動した庭へつなぐ（起動した所と別の所へつながないように）
    url = f"http://127.0.0.1:{port}"
    old = (os.environ.get("CG_GARDEN_URL") or "").strip()
    if old and old.rstrip("/") != url:
        tlog(f"[garden] .env の CG_GARDEN_URL（{old}）ではなく、起動した庭 {url} へつなぎます")
    os.environ["CG_GARDEN_URL"] = url
    home_rel = g.get("home") or "garden"
    home = Path(home_rel) if Path(home_rel).is_absolute() else data_root() / home_rel
    runner = GardenRunner(bundle_root() / "garden", home, port, place, agent_name(config))
    try:
        if runner.start():
            _runner = runner
    except Exception as e:
        tlog(f"[garden] 庭を起動できませんでした: {type(e).__name__}: {e}")
    if _runner is None:
        _hide_garden_tools()
    return _runner
