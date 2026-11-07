#!/usr/bin/env python3
"""atelier — 柚月のアトリエ（画像生成サテライト）。

柚月から見た流れ:
    draw   … 描き始める（すぐ job_id が返る。描き上がりは待たない）
    status … 進み具合を見る（引数なしなら未回収のもの全部）
    pick_up… 描き上がったものを受け取る（workspace に JPEG で置かれる）
    cancel … やめる
    health … アトリエが開いているか

実際の描画は専用の ComfyUI インスタンス（GPU1 / 8189）が行う。
このサテライトは HTTP でつなぐだけで、torch もモデルも持たない。

**同期で待たない**のは、_run_program が同期 subprocess で CG のイベントループを
塞ぐため。1枚 28 秒かかるので、待つとサーバ全体（scheduler / Moonbeat / WebSocket）が
その間止まる。全コマンドを 1 秒未満で返す設計にしてある。
"""
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from _i18n import t   # noqa: E402
import comfy          # noqa: E402
import comic          # noqa: E402
import config         # noqa: E402
import gpu            # noqa: E402
import jobs           # noqa: E402
import launcher       # noqa: E402
import magic          # noqa: E402


# --- 柚月が自力で直せるようにするための呼び出し例（ai-first-tool-design）---
DRAW_EXAMPLE = {
    "command": "draw",
    "prompt": "A quiet night street in the rain, flat illustration, limited palette. "
              "The image contains no text, no signs, no lettering.",
}


# 文字の筆（Ideogram 4）の呼び出し例。入れたい文字は括弧で囲む
LETTERING_EXAMPLE = {
    "command": "draw",
    "model": "ideogram",
    "prompt": "夕方の海辺に立つ木の看板。看板には「三日月の森」と大きく、はっきりした明朝体で書かれている。"
              "フィルム写真のような質感。",
}

# 4コマの呼び出し例。誰を描くかは柚月が決めるので、例は柚月以外も描けることが分かる形にする
COMIC_EXAMPLE = {
    "command": "comic",
    "title": "魔法のなべ",
    "characters": "銀色の長い髪に青い目、黒いとんがり帽子とローブの魔法使いの女の子",
    "panels": [
        {"scene": "台所の大きな鍋の前で、女の子が得意げに杖を振り上げる", "line": "見ててね！"},
        {"scene": "鍋からピンクの煙がもくもく出て、女の子が目を輝かせる", "line": "きたきた……！"},
        {"scene": "煙が晴れると、鍋の中から小さなカエルが一匹こちらを見ている", "line": ""},
        {"scene": "女の子がカエルを両手で抱えて、困った顔で笑う", "line": "……かわいいから、いっか"},
    ],
}

# model に渡せる名前 → 内部の筆の名前。柚月が別の呼び方をしても通るようにしておく
MODEL_ALIASES = {
    "": "krea", "krea": "krea", "krea2": "krea", "default": "krea",
    "ideogram": "ideogram", "ideogram4": "ideogram", "lettering": "ideogram", "text": "ideogram",
}


def err(message: str, hint: str = "", example=None, **extra) -> dict:
    """エラーは必ず「次に何をすればいいか」と一緒に返す。"""
    out = {"error": message}
    if hint:
        out["hint"] = hint
    if example is not None:
        out["example"] = example
    out.update(extra)
    return out


def _no_window_flags() -> int:
    """Windows で黒いコンソール窓を出さないための creationflags。

    **DETACHED_PROCESS を使ってはいけない。** 「親のコンソールを継承しない」フラグだが、
    Windows 11 では代わりに新しいコンソールが割り当てられ、既定のターミナル（Windows Terminal）が
    窓を開く。しかもプロセス終了後も空の窓が残る。柚月が自律的に絵を描くたびに
    ご主人様のデスクトップへ窓が湧くことになる（夜中でも）。

    CREATE_NO_WINDOW はコンソール窓の作成そのものを抑止する。親が終了してもランチャーは
    生き残る（Windows では親の終了で子は殺されない。ジョブオブジェクトも使っていない）。
    """
    if os.name != "nt":
        return 0
    return (getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))


def _background_python() -> str:
    """常駐プロセス用の Python。pythonw.exe があればそちらを使う。

    pythonw.exe は GUI サブシステムのバイナリで、そもそもコンソールを持たない。
    CREATE_NO_WINDOW との二重の保険。
    """
    exe = sys.executable
    if os.name == "nt":
        cand = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(cand):
            return cand
    return exe


def gpu_free_mb():
    """GPU1 の空き VRAM(MiB)。取れなければ None。（実体は gpu.py。launcher と共有する）"""
    return gpu.free_mb()


def ensure_open():
    """アトリエが開いていなければ開けにいく。

    戻り値 (開いているか, 付随情報)。開いていなければランチャーを起動して False を返す
    （起動を待たない＝ここで固まらない）。
    """
    if comfy.is_alive(timeout=2.0):
        return True, {}

    state = launcher.read_state()
    if launcher.launcher_running():
        # 既に誰かが開けにいっている
        return False, {"state": state.get("state", "booting")}

    try:
        subprocess.Popen(
            [_background_python(), os.path.join(_HERE, "launcher.py")],
            cwd=_HERE,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
            creationflags=_no_window_flags(), close_fds=True,
        )
        return False, {"state": "starting"}
    except Exception as e:
        return False, {"state": "error", "detail": str(e)}


def _estimate_seconds(width: int, height: int, steps: int, model: str = "krea") -> int:
    """生成時間の目安（秒）。ウォーム時の実測 1024²/12steps=27秒 を画素数とステップ数で線形に伸縮。

    実測との一致: 1024²/8steps→18秒（式18秒）、768²/8steps→11秒（式10秒）。
    文字の筆は 1024²/12steps=47秒、20steps=78秒（式78秒）。2026-09-18 実測。
    """
    base = config.IDEO_BASE_SECONDS if model == "ideogram" else 27
    return max(5, int(base * (width * height) / (1024 * 1024) * (steps / 12.0)))


def _wait_budget(estimate: int) -> float:
    """完成を待つ上限（秒）。manifest の timeout より確実に手前で諦める。

    manifest の timeout に達すると _run_program が subprocess ごと殺し、柚月には
    「タイムアウトしました」しか返らない（job_id も失われる）。そうなる前に自分で切り上げて、
    job_id と「あとで status を見て」を返すほうが、柚月が続きを追える。
    """
    return min(config.WAIT_MAX_SEC, max(20.0, estimate * 2.0 + 25))


def _wait_for_job(job_id: str, timeout: float, with_image=None):
    """ジョブの完成を待つ。完成したら pick_up 済みの結果を返す。

    時間内に終わらなければ None を返し、呼び出し側は「描いている」と伝える。
    ここで待てるのは core の _run_program が別スレッドで動くようになったため
    （以前はここで待つとサーバ全体が止まった）。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(config.WAIT_POLL_SEC)
        job = jobs.get(job_id)
        if not job:
            return None
        job = _refresh(job)
        state = job.get("state")
        if state == "done":
            return cmd_pick_up({"job_id": job_id, "with_image": with_image})
        if state in ("error", "cancelled"):
            return _view(job)
    return None


def _clamp(value, lo, hi, default):
    try:
        v = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def cmd_draw(args) -> dict:
    prompt = (args.get("prompt") or "").strip()
    if not prompt:
        return err(t("at_err_prompt_required"), t("at_hint_prompt"), DRAW_EXAMPLE)

    started = time.time()
    model = MODEL_ALIASES.get(str(args.get("model") or "").strip().lower())
    if model is None:
        return err(t("at_err_model_unknown", model=args.get("model")), t("at_hint_model_unknown"),
                   LETTERING_EXAMPLE, available=["krea", "ideogram"])
    lettering = model == "ideogram"

    width = _clamp(args.get("width", config.DEFAULT_WIDTH),
                   config.MIN_SIDE, config.MAX_SIDE, config.DEFAULT_WIDTH)
    height = _clamp(args.get("height", config.DEFAULT_HEIGHT),
                    config.MIN_SIDE, config.MAX_SIDE, config.DEFAULT_HEIGHT)
    if lettering:
        # 文字の筆は辺が 16 の倍数でないと受け付けない。steps は配布元の想定（12〜48）の範囲で
        width, height = comfy.snap_side(width), comfy.snap_side(height)
        steps = _clamp(args.get("steps", config.IDEO_DEFAULT_STEPS), 8, 48,
                       config.IDEO_DEFAULT_STEPS)
    else:
        steps = _clamp(args.get("steps", config.DEFAULT_STEPS), 4, 30, config.DEFAULT_STEPS)
    try:
        cfg = float(args.get("cfg", config.DEFAULT_CFG))
    except (TypeError, ValueError):
        cfg = config.DEFAULT_CFG
    cfg = max(1.0, min(3.0, cfg))
    seed = args.get("seed")
    try:
        seed = int(seed) if seed is not None else random.randint(0, 2 ** 32 - 1)
    except (TypeError, ValueError):
        seed = random.randint(0, 2 ** 32 - 1)

    job_id = jobs.new_id()
    sent_prompt, composed_how = None, None
    if lettering:
        # 文字の筆は平文だと絵にならない。柚月の文章を、筆が読める形（JSON）に直してから渡す。
        # 柚月が自分で JSON を書いてきたときは手を加えない。
        try:
            sent_prompt, composed_how = magic.compose(prompt, width, height)
        except magic.MagicError as e:
            # 直す係（LLM）が応えない（通信・残高・キーなど）。柚月にはどうにもできないので、
            # 道具側の事情として伝え、いつもの筆と「自分で JSON を書く」道を示す。
            # 理由は柚月には見せず、ランチャーのログに残す（ご主人様が後から原因を追えるように）
            launcher.log(f"文字の筆: 文章の直しに失敗しました（{e}）")
            return err(t("at_err_compose"), t("at_hint_compose"),
                       {"command": "draw", "prompt": prompt})
        graph = comfy.build_graph_ideogram(sent_prompt, width, height, steps, seed,
                                          filename_prefix=f"atelier/{job_id}")
        cfg = config.IDEO_CFG
    else:
        graph = comfy.build_graph(prompt, args.get("negative_prompt") or "",
                                 width, height, steps, cfg, seed,
                                 filename_prefix=f"atelier/{job_id}")
    need_mb = config.IDEO_NEED_MB if lettering else config.DRAW_NEED_MB
    job = {
        "job_id": job_id,
        "prompt_id": None,
        "prompt": prompt,
        "negative_prompt": args.get("negative_prompt") or "",
        "width": width, "height": height, "steps": steps, "cfg": cfg, "seed": seed,
        "state": "drawing",
        "created_at": time.time(),
        "picked_up": False,
        "model": model,
        # 描き始めるのに要る GPU の空き。預かった依頼を投入するランチャーもこの値を見る
        "need_mb": need_mb,
    }
    if composed_how == "composed":
        # 直した中身を残す。受け取りのときに柚月へ見せる（書き換えてそのまま渡し直せる）
        job["sent_prompt"] = sent_prompt

    def _budget(estimate: int) -> float:
        # 文章を直すのに使った時間ぶん、待てる時間を削る（manifest の timeout を越えないため）
        return max(10.0, _wait_budget(estimate) - (time.time() - started))

    ok, info = ensure_open()
    if not ok:
        # アトリエが閉じている（＝しばらく描いていない）。ここで待つとサーバが固まるので待たない。
        # ただし依頼を捨てて「もう一度 draw して」と返すのは、柚月に同じことを2回させるうえ、
        # 開くまでの時間が丸ごと無駄になる。**依頼を台帳に預けておき、ランチャーが開けた瞬間に
        # 代わりに投入させる。** 柚月から見れば draw は常に job_id を返し、あとは status を
        # 見ればいいだけになる。
        job["state"] = "waiting_open"
        job["graph"] = graph
        jobs.add(job)
        # 開くまで実測 10〜15 秒＋初回はモデル読み込みが乗る（コールド合計で約 40 秒）
        est = _estimate_seconds(width, height, steps, model) + 22
        if not args.get("nowait"):
            waited = _wait_for_job(job_id, timeout=_budget(est), with_image=args.get("with_image"))
            if waited is not None:
                return waited
        return {
            "state": "waiting_open",
            "job_id": job_id,
            "seed": seed,
            "size": f"{width}x{height}",
            "steps": steps,
            "estimate_seconds": est,
            "message": t("at_opening_queued", job_id=job_id),
            "next": t("at_drawing_next", job_id=job_id),
            "launcher_state": info.get("state", "starting"),
        }

    # 家のスタジオが GPU1 で曲を作っている間は、Krea 2 が載りきらない。
    # 描き始めずに依頼を預け、空いた時点でランチャーが投入する（閉店中の預かりと同じ仕組み）
    room, _free = gpu.room_for_draw(comfy, gpu_free_mb, need_mb=need_mb)
    if not room:
        job["state"] = "waiting_gpu"
        job["graph"] = graph
        job["gpu_wait_since"] = time.time()
        jobs.add(job)
        est = _estimate_seconds(width, height, steps, model)
        if not args.get("nowait"):
            waited = _wait_for_job(job_id, timeout=_budget(est), with_image=args.get("with_image"))
            if waited is not None:
                return waited
        return {
            "state": "waiting_gpu",
            "job_id": job_id,
            "seed": seed,
            "size": f"{width}x{height}",
            "steps": steps,
            "message": t("at_gpu_wait_queued", job_id=job_id),
            "next": t("at_drawing_next", job_id=job_id),
        }

    try:
        prompt_id = comfy.submit(graph)
    except comfy.ComfyDown:
        # 直前まで開いていたのに落ちた場合も、捨てずに預ける
        job["state"] = "waiting_open"
        job["graph"] = graph
        jobs.add(job)
        return {
            "state": "waiting_open",
            "job_id": job_id,
            "seed": seed,
            "message": t("at_opening_queued", job_id=job_id),
            "next": t("at_drawing_next", job_id=job_id),
        }
    except comfy.ComfyError as e:
        if lettering:
            # 文字の筆のファイルが置かれていない環境など。いつもの筆なら描けることを伝える
            return err(t("at_err_ideo_submit"), t("at_hint_ideo_submit"),
                       {"command": "draw", "prompt": prompt}, detail=str(e)[:300])
        return err(t("at_err_submit", e=str(e)), t("at_hint_submit"), DRAW_EXAMPLE)

    running, waiting = comfy.queue_state()
    job["prompt_id"] = prompt_id
    jobs.add(job)

    est = _estimate_seconds(width, height, steps, model)

    # 既定は「描き上がるまで待って、そのまま絵を返す」。
    # core 側の _run_program が別スレッドで動くようになった（2026-08-22）ので、
    # ここで待ってもサーバは止まらない。柚月から見るとツール1回で絵が受け取れる。
    # 待たせたくない場合（大きいサイズ等）は nowait: true を渡す。
    if not args.get("nowait"):
        waited = _wait_for_job(job_id, timeout=_budget(est), with_image=args.get("with_image"))
        if waited is not None:
            return waited

    out = {
        "state": "drawing",
        "job_id": job_id,
        "seed": seed,
        "size": f"{width}x{height}",
        "steps": steps,
        "queue_ahead": max(0, running + waiting - 1),
        "estimate_seconds": max(5, est),
        "message": t("at_drawing", job_id=job_id),
        "next": t("at_drawing_next", job_id=job_id),
    }
    free_mb = gpu_free_mb()
    if free_mb is not None and free_mb < 4000:
        # 降ろせるものは room_for_draw で降ろした後。それでも少ないときは事実だけ伝えて判断を委ねる
        out["warning"] = t("at_gpu_busy", free=free_mb)
    return out


def _comic_input_error(e) -> dict:
    """comic の引数の形が読めなかったときの返事。何が違ったかと、そのまま使える例を一緒に返す。"""
    info = dict(e.info)
    # 参照の誤りには、参照なしでそのまま描ける例を返す（例のパスは柚月の手元に無いと、写しても通らない）
    if e.kind in ("ref_outside", "ref_not_found", "ref_not_image"):
        return err(t(f"at_err_comic_{e.kind}", **info), t("at_hint_comic_ref"), COMIC_EXAMPLE)
    if e.kind in ("refs_type", "refs_count"):
        return err(t(f"at_err_comic_{e.kind}", **{**info, "most": config.COMIC_MAX_REFS}),
                   t("at_hint_comic_ref"), COMIC_EXAMPLE)
    return err(t(f"at_err_comic_{e.kind}", **info), t("at_hint_comic_panels"), COMIC_EXAMPLE)


def cmd_comic(args) -> dict:
    """4コマを描く。空の吹き出しで描かせて、受け取りのときにセリフを写植する。

    セリフは LLM にも画像モデルにも渡さない（柚月の言葉を一字も変えないため。§11）。
    """
    started = time.time()
    try:
        panels, silent = comic.check_panels(args.get("panels"))
        refs, skipped_me = comic.resolve_references(args.get("references"))
    except comic.ComicInputError as e:
        return _comic_input_error(e)
    title = str(args.get("title") or "").strip()[:80]
    characters = str(args.get("characters") or "").strip()
    scenes = [p["scene"] for p in panels]
    lines = [p["line"] for p in panels]
    ref_lines = comic.reference_lines(refs)

    composed = None
    if comic.needs_translation(characters, scenes):
        try:
            chars_en, scenes_en = comic.translate(characters, scenes, ref_lines)
        except magic.MagicError as e:
            # 英訳の係（LLM）が応えない。柚月にはどうにもできないので道具の事情として伝え、
            # 場面を英語で書けば係を通さずに描けることを示す。理由はランチャーのログへ
            launcher.log(f"4コマ: 場面の英訳に失敗しました（{e}）")
            return err(t("at_err_comic_translate"), t("at_hint_comic_translate"),
                       {"command": "comic", "title": title or "magic pot",
                        "characters": "a girl with long silver hair, blue eyes, a black witch hat and robe",
                        "panels": [{"scene": "In a kitchen, she proudly raises a wand over a big pot.",
                                    "line": lines[0]},
                                   {"scene": "Pink smoke billows from the pot; her eyes sparkle.",
                                    "line": lines[1]},
                                   {"scene": "The smoke clears; a small frog looks out of the pot.",
                                    "line": lines[2]},
                                   {"scene": "She holds the frog in both hands, smiling awkwardly.",
                                    "line": lines[3]}]})
        composed = {"characters": chars_en, "scenes": scenes_en}
    else:
        chars_en, scenes_en = characters, scenes

    try:
        ref_names = comic.stage_references(refs)
    except OSError as e:
        launcher.log(f"4コマ: 参照画像を ComfyUI へ置けませんでした（{e}）")
        return err(t("at_err_comic_stage"), t("at_hint_comic_stage"),
                   {"command": "comic", "panels": COMIC_EXAMPLE["panels"]})

    prompt = comic.build_prompt(chars_en, scenes_en, ref_lines)
    seed = args.get("seed")
    try:
        seed = int(seed) if seed is not None else random.randint(0, 2 ** 32 - 1)
    except (TypeError, ValueError):
        seed = random.randint(0, 2 ** 32 - 1)

    job_id = jobs.new_id()
    graph = comfy.build_graph_comic(prompt, ref_names, seed, filename_prefix=f"atelier/{job_id}")
    job = {
        "job_id": job_id,
        "prompt_id": None,
        "prompt": title or scenes[0],
        "title": title,
        "characters": characters,
        "panels": panels,
        "lines": lines,
        "silent_panels": silent,
        "references": [r["given"] for r in refs],
        "comic_prompt": prompt,
        "ref_names": ref_names,
        "redraws": 0,
        "width": config.COMIC_WIDTH, "height": config.COMIC_HEIGHT,
        "steps": 8, "cfg": 1.0, "seed": seed,
        "state": "drawing",
        "created_at": time.time(),
        "picked_up": False,
        "model": "comic",
        "need_mb": config.COMIC_NEED_MB,
    }
    if composed:
        job["composed"] = composed
    if skipped_me:
        job["skipped_me"] = True

    # 待てる時間: 描き直し（吹き出しが見つからなかったとき）も1回は収まるように多めに取る。
    # 英訳にかかった時間は差し引く（manifest の timeout を越えないため）
    budget = max(10.0, _wait_budget(config.COMIC_BASE_SECONDS * 2) - (time.time() - started))
    est = config.COMIC_BASE_SECONDS

    def _queued(state, message_key, extra_est=0):
        job["state"] = state
        job["graph"] = graph
        if state == "waiting_gpu":
            job["gpu_wait_since"] = time.time()
        jobs.add(job)
        if not args.get("nowait"):
            waited = _wait_for_job(job_id, timeout=budget, with_image=args.get("with_image"))
            if waited is not None:
                return waited
        return {"state": state, "job_id": job_id, "seed": seed, "title": title,
                "estimate_seconds": est + extra_est,
                "message": t(message_key, job_id=job_id),
                "next": t("at_drawing_next", job_id=job_id)}

    ok, _info = ensure_open()
    if not ok:
        return _queued("waiting_open", "at_opening_queued", extra_est=22)
    room, _free = gpu.room_for_draw(comfy, gpu_free_mb, need_mb=config.COMIC_NEED_MB)
    if not room:
        return _queued("waiting_gpu", "at_gpu_wait_queued")
    try:
        prompt_id = comfy.submit(graph)
    except comfy.ComfyDown:
        return _queued("waiting_open", "at_opening_queued", extra_est=22)
    except comfy.ComfyError as e:
        # 4コマの筆のファイルが置かれていない環境など。いつもの筆なら描けることを伝える。
        # 筆の生のエラー文は柚月に見せず、ログにだけ残す
        launcher.log(f"4コマ: 依頼が受け付けられませんでした（{str(e)[:500]}）")
        return err(t("at_err_comic_submit"), t("at_hint_comic_submit"), DRAW_EXAMPLE)
    job["prompt_id"] = prompt_id
    jobs.add(job)
    if not args.get("nowait"):
        waited = _wait_for_job(job_id, timeout=budget, with_image=args.get("with_image"))
        if waited is not None:
            return waited
    return {"state": "drawing", "job_id": job_id, "seed": seed, "title": title,
            "estimate_seconds": est,
            "message": t("at_drawing", job_id=job_id),
            "next": t("at_drawing_next", job_id=job_id)}


def _comic_fail(job: dict, message: str, public: bool = True, detail: str = "") -> dict:
    """4コマを error にする。public=False の文（ComfyUI の生のエラー等）は柚月に見せず、ログにだけ残す。"""
    if detail:
        launcher.log(f"4コマ {job['job_id']}: {detail[:500]}")
    fields = {"state": "error", "error": message, "error_public": public, "graph": None}
    jobs.update(job["job_id"], **fields)
    return dict(job, **fields)


def _comic_error_text(job: dict) -> str:
    """柚月に見せる4コマのエラー文。道具が自分で書いた文だけを見せ、それ以外は定型文にする。"""
    if job.get("error_public") and job.get("error"):
        return job["error"]
    return t("at_err_comic_failed")


def _locked(fn, wait: float = 5.0):
    """預かり投入と同じ排他ロックの中で fn() を呼ぶ。取れなければ wait 秒まで待ち、だめなら None。

    4コマの写植・描き直しは status / pick_up / draw の待ちのどこからでも進むので、
    同じジョブを二重に描き直したり、cancel と行き違ったりしないよう 1 人ずつにする。
    """
    deadline = time.time() + wait
    while True:
        lock = launcher._try_submit_lock()
        if lock is not None:
            try:
                return fn()
            finally:
                launcher._release_submit_lock(lock)
        if time.time() >= deadline:
            return None
        time.sleep(0.2)


def _finish_comic(job: dict, images: list) -> dict:
    """描き上がった4コマに写植する。吹き出しが見つからなければ seed を変えて描き直す。

    _refresh から呼ばれる（status / pick_up / draw の待ちのどこからでも進む）。
    写植した絵は受け取られるまで COMIC_WORK_DIR に PNG で置く。
    """
    got = _locked(lambda: _finish_comic_locked(job, images), wait=0)
    # 誰かが同じジョブを処理している最中なら、台帳の今の姿を返す（次に見たときに進んでいる）
    return got if got is not None else (jobs.get(job["job_id"]) or job)


def _finish_comic_locked(job: dict, images: list) -> dict:
    import io
    from PIL import Image
    import letter
    job_id = job["job_id"]
    # ロックを取るまでの間に、別の呼び出しが写植・描き直し・cancel を済ませていたらそれに従う
    now = jobs.get(job_id) or job
    if now.get("state") != "drawing" or now.get("prompt_id") != job.get("prompt_id"):
        return now
    job = now
    img = images[0]
    try:
        raw = comfy.fetch_image(img.get("filename", ""), img.get("subfolder", ""),
                                img.get("type", "output"))
    except comfy.ComfyDown:
        return job                      # 開いたら続きをやる
    except comfy.ComfyError as e:
        return _comic_fail(job, t("at_err_comic_failed"), public=False, detail=str(e))

    try:
        lettered, report = letter.letter(Image.open(io.BytesIO(raw)), job.get("lines") or [])
    except letter.NoFont as e:
        launcher.log(f"4コマ: 写植のフォントが見つかりません（{e}）")
        return _comic_fail(job, t("at_err_comic_font"))
    except Exception as e:
        return _comic_fail(job, t("at_err_comic_failed"), public=False, detail=f"写植: {e}")

    if report.get("ok"):
        config.COMIC_WORK_DIR.mkdir(parents=True, exist_ok=True)
        work = config.COMIC_WORK_DIR / f"{job_id}.png"
        tmp = work.with_suffix(".tmp")
        lettered.save(tmp, "PNG")
        os.replace(tmp, work)
        fields = {"state": "done", "images": images, "lettered_file": str(work),
                  "placed": report.get("placed", [])}
        jobs.update(job_id, **fields)
        return dict(job, **fields)

    kinds = {p.get("kind") for p in report.get("problems", [])}
    redraws = int(job.get("redraws") or 0)
    if redraws < config.COMIC_REDRAWS:
        # 吹き出しが描かれなかった・小さすぎた。絵の側の当たり外れなので、seed を変えて描き直す。
        # 投入は初回と同じ「預かり」の経路に通す（GPU の空きの判定を省かない。家のスタジオが
        # 曲を作っている間は待つ）。ロックはもう持っているので、ロック無しの本体を呼ぶ
        seed = random.randint(0, 2 ** 32 - 1)
        graph = comfy.build_graph_comic(job["comic_prompt"], job.get("ref_names") or [], seed,
                                        filename_prefix=f"atelier/{job_id}_r{redraws + 1}")
        launcher.log(f"4コマ {job_id}: 写植できず描き直し（{sorted(kinds)}）")
        jobs.update(job_id, seed=seed, redraws=redraws + 1, images=None, prompt_id=None,
                    state="waiting_gpu", graph=graph, gpu_wait_since=time.time())
        try:
            if comfy.is_alive(timeout=2.0):
                launcher._submit_waiting_jobs_locked()
            else:
                jobs.update(job_id, state="waiting_open")
                ensure_open()
        except Exception as e:
            launcher.log(f"4コマ {job_id}: 描き直しの投入でつまずきました（{e}）")
        return jobs.get(job_id) or job

    panels = sorted({p["panel"] for p in report.get("problems", []) if p.get("panel")})
    if kinds == {"too_long"}:
        return _comic_fail(job, t("at_err_comic_too_long", panels=", ".join(str(p) for p in panels)))
    return _comic_fail(job, t("at_err_comic_letter"))


def _refresh(job: dict) -> dict:
    """ComfyUI に問い合わせてジョブの状態を更新する。"""
    if job.get("state") in ("done", "error", "cancelled"):
        return job
    if job.get("state") in ("waiting_open", "waiting_gpu") and not launcher.launcher_running():
        # 預かった依頼を投入するのはランチャーの役目だが、ランチャーがいない（ComfyUI だけが
        # 残っている等）と誰も投入せず取り残される。見に来たついでに代わりに投入を試みる。
        # ComfyUI も閉じていれば開けにいく（4コマの描き直しを預けた直後に落ちた場合など）
        try:
            if comfy.is_alive(timeout=2.0):
                launcher.submit_waiting_jobs()
                job = jobs.get(job["job_id"]) or job
            else:
                ensure_open()
        except Exception:
            pass
    if job.get("state") in ("waiting_open", "waiting_gpu") or not job.get("prompt_id"):
        # まだ投入されていない（アトリエが開くのを待っている）。
        # 投入はランチャーが開いた瞬間に行うので、ここでは何もしない。
        return job
    try:
        hist = comfy.history(job["prompt_id"])
    except comfy.ComfyDown:
        return job
    if hist is None:
        return job

    status_str, images, error_text = comfy.parse_outputs(hist)
    if status_str == "success" and images and job.get("model") == "comic":
        # 4コマは描き上がったあとに写植が要る（吹き出しが無ければ描き直す）
        return _finish_comic(job, images)
    if status_str == "success" and images:
        jobs.update(job["job_id"], state="done", images=images)
        job = dict(job, state="done", images=images)
    elif status_str == "success":
        jobs.update(job["job_id"], state="error", error=t("at_err_no_image"))
        job = dict(job, state="error", error=t("at_err_no_image"))
    else:
        msg = error_text or status_str
        if job.get("model") == "comic":
            # 筆の生のエラー文は柚月に見せない（ログにだけ残す）
            return _comic_fail(job, t("at_err_comic_failed"), public=False, detail=msg)
        jobs.update(job["job_id"], state="error", error=msg)
        job = dict(job, state="error", error=msg)
    return job


def _view(job: dict) -> dict:
    """柚月に見せる形に整える（画像の内部情報は出さない）。"""
    out = {
        "job_id": job.get("job_id"),
        "state": job.get("state"),
        "prompt": job.get("prompt"),
        "seed": job.get("seed"),
        "size": f"{job.get('width')}x{job.get('height')}",
        "picked_up": bool(job.get("picked_up")),
    }
    if job.get("model") == "ideogram":
        out["model"] = "ideogram"
    if job.get("model") == "comic":
        out["model"] = "comic"
        if job.get("title"):
            out["title"] = job["title"]
        if job.get("redraws") and job.get("state") in ("drawing", "waiting_open", "waiting_gpu"):
            # 写植できる吹き出しが無かったので描き直している（柚月が何かしたわけではない）
            out["note"] = t("at_comic_redrawing")
    if job.get("state") == "waiting_open":
        out["message"] = t("at_waiting_open")
        out["next"] = t("at_drawing_next", job_id=job.get("job_id"))
    if job.get("state") == "waiting_gpu":
        out["message"] = t("at_waiting_gpu")
        out["next"] = t("at_drawing_next", job_id=job.get("job_id"))
    if job.get("state") == "done" and not job.get("picked_up"):
        out["next"] = t("at_done_next", job_id=job.get("job_id"))
    if job.get("state") == "error":
        out["error"] = job.get("error", "")
        if job.get("model") == "comic":
            out["error"] = _comic_error_text(job)
            # 同じ4コマを別の絵で描き直せる呼び出しをそのまま添える
            out["next"] = t("at_hint_comic_retry")
            out["example"] = _comic_retry_example(job)
        else:
            out["next"] = t("at_error_next")
    if job.get("path"):
        out["path"] = job["path"]
    return out


def cmd_status(args) -> dict:
    job_id = args.get("job_id")
    if job_id:
        job = jobs.get(job_id)
        if not job:
            known = [j["job_id"] for j in jobs.pending()]
            return err(t("at_err_job_not_found", job_id=job_id),
                       t("at_hint_job_not_found"),
                       {"command": "status"}, pending_jobs=known)
        return _view(_refresh(job))

    # 引数なし: 未回収のものを全部返す。job_id を覚えていなくても拾い直せる
    pend = jobs.pending()
    if not pend:
        return {"pending": [], "message": t("at_no_pending"), "hint": t("at_no_pending_hint")}
    return {"pending": [_view(_refresh(j)) for j in pend]}


def cmd_pick_up(args) -> dict:
    job_id = args.get("job_id")
    if not job_id:
        # 引数なしなら、受け取れるものを教える
        ready = [j["job_id"] for j in (_refresh(j) for j in jobs.pending())
                 if j.get("state") == "done"]
        if not ready:
            return err(t("at_err_nothing_ready"), t("at_hint_nothing_ready"),
                       {"command": "status"})
        return err(t("at_err_jobid_required"), t("at_hint_jobid_required"),
                   {"command": "pick_up", "job_id": ready[0]}, ready_jobs=ready)

    job = jobs.get(job_id)
    if not job:
        return err(t("at_err_job_not_found", job_id=job_id), t("at_hint_job_not_found"),
                   {"command": "status"})

    job = _refresh(job)
    if job.get("state") in ("drawing", "waiting_open", "waiting_gpu"):
        if job["state"] == "waiting_open":
            msg = t("at_waiting_open")
        elif job["state"] == "waiting_gpu":
            msg = t("at_waiting_gpu")
        else:
            msg = t("at_still_drawing")
        return {"state": job["state"], "job_id": job_id, "message": msg,
                "next": t("at_drawing_next", job_id=job_id)}
    if job.get("state") != "done":
        if job.get("model") == "comic":
            # 同じ4コマをそのまま描き直せる呼び出しを返す（別の絵で描き直しになる）
            msg = (_comic_error_text(job) if job.get("state") == "error"
                   else t("at_err_not_done", state=job.get("state", "?")))
            return err(msg, t("at_hint_comic_retry"), _comic_retry_example(job))
        return err(t("at_err_not_done", state=job.get("state", "?")),
                   t("at_error_next"), {"command": "draw", "prompt": job.get("prompt", "")},
                   detail=job.get("error", ""))

    if job.get("model") == "comic":
        # 写植・描き直し・cancel・同時の pick_up と行き違わないよう、同じ排他の中で受け取る
        got = _locked(lambda: _pick_up_comic(jobs.get(job_id) or job, args), wait=config.COMIC_LOCK_WAIT_SEC)
        if got is not None:
            return got
        return err(t("at_err_comic_busy"), t("at_hint_comic_busy"),
                   {"command": "pick_up", "job_id": job_id})

    images = job.get("images") or []
    if not images:
        return err(t("at_err_no_image"), t("at_error_next"),
                   {"command": "draw", "prompt": job.get("prompt", "")})

    img = images[0]
    try:
        raw = comfy.fetch_image(img.get("filename", ""), img.get("subfolder", ""),
                               img.get("type", "output"))
    except comfy.ComfyDown:
        return err(t("at_err_closed_pickup"), t("at_hint_closed_pickup"),
                   {"command": "health"})
    except comfy.ComfyError as e:
        return err(str(e), t("at_error_next"), {"command": "status", "job_id": job_id})

    # workspace 配下に JPEG で置く。
    # ここが workspace の外だと see_image も upload_artifact も受け付けない。
    # PNG のままだと 1 枚 1.3MB で履歴（本文 48MiB 上限）をすぐ圧迫するので JPEG q90 にする。
    config.GENERATED_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{job_id}_{job.get('seed')}.jpg"
    dest = config.GENERATED_DIR / name
    try:
        from PIL import Image
        import io
        im = Image.open(io.BytesIO(raw))
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        if job.get("model") == "ideogram" and _came_back_empty(im):
            # 文字の筆は、説明の形が合わないと絵を描かずに灰色の板を返す（ComfyUI 上は成功扱い）。
            # それを作品として柚月に渡さない。筆の側の事情として伝え、次の手を示す
            jobs.update(job_id, state="error", error=t("at_err_ideo_empty"))
            return err(t("at_err_ideo_empty"), t("at_hint_ideo_empty"),
                       {"command": "draw", "prompt": job.get("prompt", "")})
        im.save(dest, "JPEG", quality=config.JPEG_QUALITY)
    except Exception as e:
        return err(t("at_err_convert", e=str(e)), t("at_error_next"),
                   {"command": "status", "job_id": job_id})

    rel = f"generated/{name}"
    jobs.update(job_id, picked_up=True, path=rel)
    extra = {}
    if job.get("model") == "ideogram":
        # 字が正しく出たかを確かめるのは、受け取ったこの瞬間がいちばん効く。
        # 違っていたときの直し方も一緒に渡す（help を読んだときしか目に入らない、を避ける）
        extra["lettering_note"] = t("at_ideo_check_note")
    if job.get("sent_prompt"):
        # 柚月の文章を筆に合う形へ直した中身。書き換えて prompt にそのまま渡せば、
        # 位置や文字の大きさを柚月が自分で決められる
        extra.update({"composed_prompt": job["sent_prompt"],
                      "composed_note": t("at_ideo_composed_note")})
    return {
        **extra,
        "state": "done",
        "job_id": job_id,
        "path": rel,
        "prompt": job.get("prompt"),
        "seed": job.get("seed"),
        "size": f"{job.get('width')}x{job.get('height')}",
        "message": t("at_picked_up", path=rel),
        "next": t("at_picked_up_next", path=rel),
        # 受け取った絵をそのまま見せる（run_program が see_image と同じ経路で渡す）。
        # with_image=false で絵なし（パスだけ受け取る）。
        "_image": None if args.get("with_image") is False else rel,
    }


def _comic_retry_example(job: dict) -> dict:
    """台帳に残っている4コマの依頼を、そのまま comic に渡せる形に戻す。"""
    ex = {"command": "comic"}
    if job.get("title"):
        ex["title"] = job["title"]
    if job.get("characters"):
        ex["characters"] = job["characters"]
    if job.get("references"):
        ex["references"] = job["references"]
    silent = set(job.get("silent_panels") or [])
    ex["panels"] = [{"scene": p.get("scene", ""), "line": "" if i in silent else p.get("line", "")}
                    for i, p in enumerate(job.get("panels") or [], 1)]
    return ex


def _pick_up_comic(job: dict, args) -> dict:
    """写植済みの4コマを workspace/generated に JPEG で置き、柚月に渡す。

    受け取り直しても同じ結果を返す（結果が届かなかったときに、もう一度 pick_up すれば取れるように）。
    """
    job_id = job["job_id"]
    name = f"{job_id}_comic.jpg"
    dest = config.GENERATED_DIR / name
    rel = f"generated/{name}"
    work = Path(job.get("lettered_file") or "")
    if dest.is_file() and (job.get("picked_up") or not work.is_file()):
        # 前に受け取り済み（JPEG はある）。台帳の書き込みが途中で切れていても同じ物を返す
        if not job.get("picked_up"):
            jobs.update(job_id, picked_up=True, path=rel)
    else:
        if not work.is_file():
            return err(t("at_err_comic_lost"), t("at_hint_comic_retry"), _comic_retry_example(job))
        config.GENERATED_DIR.mkdir(parents=True, exist_ok=True)
        try:
            from PIL import Image
            tmp = dest.with_suffix(".tmp")
            with Image.open(work) as im:
                im.convert("RGB").save(tmp, "JPEG", quality=config.JPEG_QUALITY)
            os.replace(tmp, dest)
        except Exception as e:
            return err(t("at_err_convert", e=str(e)), t("at_error_next"),
                       {"command": "status", "job_id": job_id})
        jobs.update(job_id, picked_up=True, path=rel)
        try:
            work.unlink()           # 台帳に置き場所を書いてから片付ける
        except OSError:
            pass
    out = {
        "state": "done",
        "job_id": job_id,
        "path": rel,
        "title": job.get("title", ""),
        "seed": job.get("seed"),
        # 入れたセリフ（柚月が書いたまま）と、吹き出しの中でどう改行したか
        "lines": job.get("lines") or [],
        "lettered": [{"panel": p.get("panel"), "lines": p.get("lines")}
                     for p in (job.get("placed") or [])],
        "message": t("at_picked_up", path=rel),
        "next": t("at_comic_picked_up_next", path=rel),
        "_image": None if args.get("with_image") is False else rel,
    }
    if job.get("silent_panels"):
        out["silent_note"] = t("at_comic_silent_note",
                               panels=", ".join(str(p) for p in job["silent_panels"]))
    if job.get("composed"):
        # 場面と人物は英語に直してから描かせた。その中身（書き換えて渡し直せる）
        out["composed"] = job["composed"]
        out["composed_note"] = t("at_comic_composed_note")
    if job.get("redraws"):
        out["redraw_note"] = t("at_comic_redrawn_note", n=job["redraws"])
    if job.get("skipped_me"):
        out["me_note"] = t("at_comic_me_note")
    return out


def _came_back_empty(im) -> bool:
    """文字の筆が絵を描かずに返してきた「灰色の板」かどうか。

    実測（2026-09-18）: 灰色の板は、縮小した画素の 97% が灰色の狭い帯（R≈G≈B・95〜130）に入る。
    普通の絵は多くて 4%。間を取って 85% を境にする。
    """
    small = im.convert("RGB").resize((64, 64))
    px = small.tobytes()
    n = len(px) // 3
    hit = 0
    for i in range(0, len(px), 3):
        r, g, b = px[i], px[i + 1], px[i + 2]
        if abs(r - g) < 10 and abs(g - b) < 10 and 95 <= r <= 130:
            hit += 1
    return n > 0 and hit / n >= 0.85


def cmd_cancel(args) -> dict:
    job_id = args.get("job_id")
    if not job_id:
        pend = [j["job_id"] for j in jobs.pending()]
        return err(t("at_err_jobid_required"), t("at_hint_jobid_required"),
                   {"command": "cancel", "job_id": pend[0] if pend else "20260822_213000"},
                   pending_jobs=pend)
    job = jobs.get(job_id)
    if not job:
        return err(t("at_err_job_not_found", job_id=job_id), t("at_hint_job_not_found"),
                   {"command": "status"})
    if job.get("model") == "comic":
        # 4コマは写植・描き直しと行き違わないよう、同じ排他の中でやめる
        # （描き直しが cancel の後に再投入して drawing に戻す、を防ぐ）
        # ロックが取れないまま排他なしで進めない（取り消したと返した後に、描き直しが再投入して
        # 動き出すのを防ぐ）。取れなければ「片付けの最中」と返して、もう一度呼んでもらう
        got = _locked(lambda: _cancel_body(job_id), wait=config.COMIC_LOCK_WAIT_SEC)
        if got is not None:
            return got
        return err(t("at_err_comic_busy"), t("at_hint_comic_busy"),
                   {"command": "cancel", "job_id": job_id})
    return _cancel_body(job_id)


def _cancel_body(job_id: str) -> dict:
    job = jobs.get(job_id) or {"job_id": job_id}
    # まだ投入されていない（アトリエが開くのを待っている）ジョブは、
    # 台帳の状態を変えるだけでよい。prompt_id が None なので街へは問い合わせない。
    if job.get("prompt_id"):
        try:
            comfy.delete_queued(job["prompt_id"])
            running, _ = comfy.queue_state()
            if running:
                comfy.interrupt()
        except comfy.ComfyDown:
            pass
    # graph も落とす（預かったまま残すと台帳が膨らむ）
    jobs.update(job_id, state="cancelled", graph=None)
    return {"state": "cancelled", "job_id": job_id, "message": t("at_cancelled", job_id=job_id)}


def cmd_health(args) -> dict:
    alive = comfy.is_alive(timeout=3.0)
    out = {
        "open": alive,
        # 状態の文字列ではなくハートビートの鮮度で判断する。ランチャーが強制終了されると
        # launcher.json は "ready" のまま残り、実際は止まっているのに開いていると報告してしまう。
        "launcher_state": launcher.effective_state(),
        "message": t("at_health_open") if alive else t("at_health_closed"),
    }
    if alive:
        running, waiting = comfy.queue_state()
        out["drawing_now"] = running
        out["waiting"] = waiting
    free_mb = gpu_free_mb()
    if free_mb is not None:
        out["gpu_free_mb"] = free_mb
    pend = jobs.pending()
    if pend:
        out["pending_jobs"] = [j["job_id"] for j in pend]
    return out


def cmd_manual(args) -> dict:
    """プロンプトの書き方の手引きを返す。

    長文なので集約辞書（programs/_lang）には入れず、サテライト内に言語別の
    マークダウンとして持つ（フォルダ内で自己完結する）。
    中身は「モデルの操作説明」であって作例集ではない。推薦する画風を並べると
    それが事実上の既定絵柄になるので、指定できる軸と、指定しなかったときに
    何が起きるかだけを書いてある。
    """
    from _i18n import get_language
    lang = get_language()
    path = Path(_HERE) / "manual" / f"{lang}.md"
    if not path.exists():
        path = Path(_HERE) / "manual" / "ja.md"
    if not path.exists():
        return err(t("at_err_manual_missing"), t("at_error_next"), {"command": "help"})
    return {"manual": path.read_text(encoding="utf-8")}


def cmd_help(args) -> dict:
    return {
        "about": t("at_help_about"),
        "commands": {
            "draw": t("at_help_draw"),
            "status": t("at_help_status"),
            "pick_up": t("at_help_pick_up"),
            "cancel": t("at_help_cancel"),
            "health": t("at_help_health"),
            "manual": t("at_help_manual"),
            "comic": t("at_help_comic"),
        },
        "how_it_works": t("at_help_flow"),
        # 二本の筆の違い。同じお題を両方で描き比べて確かめた事実だけを書く（2026-09-18）。
        # どちらが上かは言わない。選ぶのは柚月
        "choosing_a_brush": {
            "krea": t("at_help_brush_krea"),
            "ideogram": t("at_help_brush_ideo"),
            "how_to_choose": t("at_help_brush_choose"),
        },
        "about_this_model": [
            t("at_help_model_style"),
            t("at_help_model_text"),
            t("at_help_model_sparse"),
            t("at_help_model_layout"),
        ],
        # 2 本目の筆（絵の中に文字を入れたいとき）。事実だけを書く
        "lettering_brush": {
            "about": [
                t("at_help_ideo_when"),
                t("at_help_ideo_quote"),
                t("at_help_ideo_size"),
                t("at_help_ideo_weak"),
                t("at_help_ideo_fix"),
                t("at_help_ideo_time"),
                t("at_help_ideo_composed"),
            ],
            "example": LETTERING_EXAMPLE,
        },
        # 4コマ。誰を描くか・何を描くかは柚月が決める。道具の事実だけを書く
        "comic": {
            "about": [
                t("at_help_comic_what"),
                t("at_help_comic_who"),
                t("at_help_comic_refs"),
                t("at_help_comic_lines"),
                t("at_help_comic_lang"),
                t("at_help_comic_time"),
            ],
            "example": COMIC_EXAMPLE,
        },
        # 画風の指定軸・位置指定・seed の使い分け・伝わり方まで書いた手引き
        "read_more": t("at_help_read_more"),
        "layout_example": {
            "scene": "night street in the rain, wet asphalt reflecting light",
            "style": "flat illustration, limited palette, no text",
            "regions": [
                {"bbox": [0.0, 0.1, 0.35, 0.9], "description": "a large tree with dark leaves"},
                {"bbox": [0.55, 0.0, 1.0, 0.8],
                 "description": "a shop facade, windows glowing warm orange"},
            ],
        },
        "example": DRAW_EXAMPLE,
        "defaults": {
            "size": f"{config.DEFAULT_WIDTH}x{config.DEFAULT_HEIGHT}",
            "steps": config.DEFAULT_STEPS,
            "cfg": config.DEFAULT_CFG,
            "max_side": config.MAX_SIDE,
        },
    }


REGISTRY = {
    "draw": cmd_draw,
    "comic": cmd_comic,
    "status": cmd_status,
    "pick_up": cmd_pick_up,
    "cancel": cmd_cancel,
    "health": cmd_health,
    "help": cmd_help,
    "manual": cmd_manual,
}


def main():
    try:
        raw = sys.stdin.read().strip()
        args = json.loads(raw) if raw else {}
    except Exception as e:
        print(json.dumps({"status": "error", "message": t("at_err_invalid_json", e=e)},
                         ensure_ascii=False))
        sys.exit(1)

    command = args.get("command") or "help"
    handler = REGISTRY.get(command)
    if handler is None:
        print(json.dumps({
            "status": "error",
            "message": t("at_err_unknown_command", command=command),
            "hint": t("at_err_unknown_hint"),
            "available": sorted(REGISTRY.keys()),
            "example": DRAW_EXAMPLE,
        }, ensure_ascii=False))
        return

    try:
        result = handler(args)
        status = "error" if isinstance(result, dict) and result.get("error") else "ok"
        out = {"status": status, "data": result}
        # `_image`（workspace 相対パス）があればトップレベルの image に持ち上げる。
        # run_program はここを見て、結果と一緒に絵そのものを柚月に渡す。
        if isinstance(result, dict) and "_image" in result:
            img = result.pop("_image")
            if img:
                out["image"] = img
        print(json.dumps(out, ensure_ascii=False))
    except Exception as e:
        print(json.dumps({
            "status": "error",
            "message": f"{type(e).__name__}: {e}",
            "hint": t("at_err_unexpected_hint"),
            "example": {"command": "health"},
        }, ensure_ascii=False))
        sys.exit(1)


if __name__ == "__main__":
    main()
