"""GPU1 の空きを見る。main.py と launcher.py の両方から使う。

GPU1 は家のスタジオ（home_studio）と交代で使う（2026-09-12 カノン決定）。
曲を作っている間は Krea 2 が載りきらないので、描き始めずに待つ判断に使う。
home_studio のコードは import しない（サテライト同士を結び付けない）。見るのは VRAM の数字だけ。
"""
import os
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


def room_for_draw(comfy_mod, free_fn=None, need_mb=None):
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
    return free_after >= need, free_after
