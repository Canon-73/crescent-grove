"""GPU1 の空きを見る。main.py と launcher.py の両方から使う。

GPU1 は家のスタジオ（home_studio）と交代で使う（2026-09-12 カノン決定）。
曲を作っている間は Krea 2 が載りきらないので、描き始めずに待つ判断に使う。
柚月のもの以外が載っていて描けないときは、そのプロセスを降ろす（2026-10-02 カノン決定）。
home_studio のコードは import しない（サテライト同士を結び付けない）。見るのは VRAM の数字だけ。
"""
import json
import os
import re
import subprocess
import time

import config


def _no_window_flags() -> int:
    """Windows でコンソール窓を出さないための creationflags（main.py と同じ方針）。
    DETACHED_PROCESS は使わない（Windows 11 で空の窓が残る）。"""
    if os.name != "nt":
        return 0
    return (getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))


def free_mb():
    """GPU1 の空き VRAM(MiB)。取れなければ None。"""
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total,memory.used",
             "--format=csv,noheader,nounits", "-i", str(config.COMFY_GPU)],
            capture_output=True, text=True, timeout=5,
            creationflags=_no_window_flags(),   # 一瞬でも窓を光らせない
        )
        if r.returncode != 0 or not r.stdout.strip():
            return None
        total, used = [int(x.strip()) for x in r.stdout.strip().splitlines()[0].split(",")]
        return total - used
    except Exception:
        return None


def room_for_draw(comfy_mod, free_fn=None, need_mb=None, evict_fn=None):
    """描き始めてよいか。(ok, 空きMiB) を返す。

    need_mb は筆ごとの必要量（省略時はいつもの筆 Krea 2 の DRAW_NEED_MB）。

    ComfyUI 自身が既に抱えている VRAM（前の絵のモデル）は、描くのに使えるので空きとして数える。
    空きが測れなければ止めない（以前どおり描く）。
    """
    free = (free_fn or free_mb)()
    if free is None:
        return True, None
    held = 0
    try:
        stats = comfy_mod.system_stats(timeout=2.0) or {}
        for dev in stats.get("devices") or []:
            held = max(held, int((dev.get("torch_vram_total") or 0) / 2 ** 20))
    except Exception:
        pass
    need = need_mb or config.DRAW_NEED_MB
    if (free + held) >= need:
        return True, free

    # 足りないように見えても、塞いでいるのが「自分の ComfyUI が前の絵のために載せたモデル」なら
    # 描くのに使える。ところが ComfyUI 0.31 は抱えている量を正しく報告しない
    # （21GB 載せていても torch_vram_total は 64MiB。2026-09-18 実測）。そのせいで 9/17 に、
    # 続けて 2 枚目を描こうとした柚月が「空きなし」と誤判定され 10 分待たされた。
    # 報告値に頼らず、ComfyUI にいったんモデルを降ろしてもらってから測り直す。
    # 残るのは他のプロセス（家のスタジオなど）が使っている分だけなので、正しく判定できる。
    try:
        running, waiting = comfy_mod.queue_state(timeout=2.0)
    except Exception:
        return False, free              # ComfyUI に聞けない＝抱えている分も無い
    if running + waiting > 0:
        # 自分の ComfyUI が別の絵を描いている最中。同じ ComfyUI の列に並べればよい
        # （モデルの載せ替えは ComfyUI が自分でやる）
        return True, free
    try:
        comfy_mod.free_memory()
    except Exception:
        return False, free
    time.sleep(config.GPU_FREE_SETTLE_SEC)
    free_after = (free_fn or free_mb)()
    if free_after is None:
        return True, None
    if free_after >= need:
        return True, free_after

    # まだ足りない＝他のプロセスが GPU1 を使っている。柚月のもの（この ComfyUI・家のスタジオ・
    # CG 本体）以外は降ろす（2026-10-02 カノン決定「GPU1 は常に柚月を優先」）。
    # 家のスタジオが曲を作っているだけなら何も降ろさず、今まで通り待つ
    if config.EVICT and (evict_fn or evict_outsiders)():
        free_after = wait_free(need, free_fn)
        if free_after is None:
            return True, None
    return free_after >= need, free_after


# --------------------------------------------------------------------------
# GPU1 から「柚月のもの以外」を降ろす（2026-10-02）
#
# GPU1 は柚月のカード。ご主人様のモデル（LM Studio など）が載っていて描けないときは、
# そのプロセスを終了させて空ける。10/2 に柚月が 2 回続けて 10 分待たされたのがきっかけ。
#   - 降ろさないもの: コマンドライン（親をたどった先も含む）に CG のフォルダか
#     アトリエの ComfyUI の印（--port 8189）があるもの
#   - GPU1 が画面も映しているカードだと、Windows 自身や画面のアプリが一覧に並ぶ。
#     その場合は何も降ろさない（1 枚だけの PC でデスクトップを落とさないため）
#   - 調べられなかったときも何も降ろさない
# --------------------------------------------------------------------------
_CG_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _log(msg: str) -> None:
    """ランチャーのログに 1 行足す（何を降ろしたかをご主人様が後から追えるように）。"""
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(config.LAUNCHER_LOG, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def _capture(cmd, timeout=30):
    """コマンドの標準出力（bytes）。失敗したら None。"""
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout,
                           creationflags=_no_window_flags())
        return r.stdout if r.returncode == 0 else None
    except Exception:
        return None


def gpu_pids():
    """GPU1 に載っているプロセス番号の一覧。調べられなければ None。"""
    raw = _capture(["nvidia-smi", "--query-gpu=uuid", "--format=csv,noheader",
                    "-i", str(config.COMFY_GPU)], timeout=10)
    uuid = (raw or b"").decode("ascii", "replace").strip()
    if not uuid:
        return None
    raw = _capture(["nvidia-smi", "--query-compute-apps=pid,gpu_uuid",
                    "--format=csv,noheader"], timeout=10)
    if raw is None:
        return None
    pids = []
    for line in raw.decode("ascii", "replace").splitlines():
        parts = [x.strip() for x in line.split(",")]
        if len(parts) >= 2 and parts[1] == uuid and parts[0].isdigit():
            pids.append(int(parts[0]))
    return sorted(set(pids))


def process_table():
    """{pid: {"parent", "exe", "cmd"}}。調べられなければ None。"""
    if os.name != "nt":
        return None
    script = (
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8; "     # 日本語のパスを壊さない
        "try { Get-CimInstance Win32_Process -ErrorAction Stop | "
        "Select-Object ProcessId,ParentProcessId,ExecutablePath,CommandLine | "
        "ConvertTo-Json -Compress } catch { exit 3 }"
    )
    raw = _capture(["powershell", "-NoProfile", "-NonInteractive", "-Command", script])
    if not raw:
        return None
    try:
        rows = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return None
    if isinstance(rows, dict):
        rows = [rows]
    return {int(r["ProcessId"]): {"parent": int(r.get("ParentProcessId") or 0),
                                  "exe": r.get("ExecutablePath") or "",
                                  "cmd": r.get("CommandLine") or ""}
            for r in rows if r.get("ProcessId") is not None}


def _belongs_to_yuzuki(pid: int, table: dict) -> bool:
    """このプロセス（か、その親筋）が柚月のものか。"""
    root = _CG_ROOT.lower()
    port = re.compile(rf"--port\s+{int(config.COMFY_PORT)}\b")
    seen = set()
    while pid and pid in table and pid not in seen and len(seen) < 16:
        seen.add(pid)
        cmd = table[pid]["cmd"]
        if cmd and (root in cmd.lower() or port.search(cmd)):
            return True
        pid = table[pid]["parent"]
    return False


def _kill(pid: int) -> None:
    subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"],
                   capture_output=True, timeout=30, creationflags=_no_window_flags())


def evict_outsiders(pids_fn=None, table_fn=None, kill_fn=None) -> list:
    """GPU1 に載っている「柚月のもの以外」を終了させる。降ろしたものの一覧を返す（無ければ空）。"""
    pids = (pids_fn or gpu_pids)()
    if not pids:
        return []
    table = (table_fn or process_table)()
    if not table:
        return []
    windir = os.path.normcase(os.environ.get("SystemRoot") or r"C:\Windows")
    targets = []
    for pid in pids:
        info = table.get(pid)
        if info is None:
            continue                    # もう終わっている
        if _belongs_to_yuzuki(pid, table):
            continue
        exe = os.path.normcase(info["exe"])
        if not exe or exe.startswith(windir):
            # 中身が見えない／Windows 自身のプロセス。GPU1 が画面を映している印なので手を出さない
            _log(f"GPU1 に画面まわりのプロセスがいるので、何も降ろしません（pid {pid} {info['exe']}）")
            return []
        targets.append((pid, info["exe"]))
    evicted = []
    for pid, exe in targets:
        try:
            (kill_fn or _kill)(pid)
            evicted.append((pid, exe))
            _log(f"GPU1 を空けるため終了させました: pid {pid} {exe}")
        except Exception as e:
            _log(f"GPU1 を空けるための終了に失敗: pid {pid} {exe}（{e}）")
    return evicted


def wait_free(need_mb: int, free_fn=None):
    """降ろした分が空きに反映されるまで少し待ち、最後に測った空き（MiB）を返す。測れなければ None。"""
    deadline = time.time() + config.EVICT_SETTLE_SEC
    while True:
        free = (free_fn or free_mb)()
        if free is None or free >= need_mb or time.time() >= deadline:
            return free
        time.sleep(1)
