# core/activity.py
"""
いま柚月の側で何が起きているか（ターンの状態）を集めて、ダッシュボードに知らせる。

目的（2026-11-07 カノン要望）:
    「ターンが終わったのか」「生成中なのか、止まっているのか」「終わったと思ったら裏で何かしていた」が
    タイムラインだけで分かるようにする。きっかけは DeepSeek の障害で 500 が返り、送り直しの返事待ちのまま
    十数分なにも表示されなかったこと（待っているのか固まったのか、画面からは区別できなかった）。

設計:
    - 状態は1つだけ持つ（ターンは global_processing_lock で直列化されているので同時に2本は走らない）。
    - ターンの区切りは Agent.process_message の出入り。会話・Moonbeat・予定・街の出来事のどれでも同じ。
    - LLM の様子（送った・最初の文字が来た・送り直し）は core/llm.py の観測口（set_call_observer）から受け取る。
      llm.py は「誰が聞いているか」を知らない。LLM の抽象化層はそのまま。
    - ターンが終わってから裏で走る処理（Salia の振り返り等）は background() で包んで数える。
    - 変化のたびに {"type": "activity", ...} を全チャットクライアントへ流す。接続直後は snapshot() を送る。

柚月には一切見せない（プロンプトにも履歴にも入らない）。カノンの画面だけの表示。
"""

import asyncio
import time
from datetime import datetime
from typing import Awaitable, Optional

from core.time_utils import JST

# 状態の名前（JS 側 dashboard.js の ACTIVITY_* と対）
IDLE = "idle"              # 待機中（ターンが走っていない）
WAITING = "waiting"        # LLM に送って、最初の文字を待っている
STREAMING = "streaming"    # 文字が届いている
TOOL = "tool"              # 道具を実行している
POLISHING = "polishing"    # 返事の仕上げ（読点の打ち直し）
COMPRESSING = "compressing"  # 記憶を畳んでいる（緊急圧縮）
WORKING = "working"        # 返事を受け取り終えて、次の段取り（履歴に積む・次の呼び出しの準備）をしている

_state = {
    "phase": IDLE,
    "kind": None,          # ターンの種類（process_message の msg_type: user / moonbeat / task / city_event ...）
    "label": None,         # 道具の名前など
    "retries": 0,          # いまの LLM 呼び出しで送り直した回数
    "last_error": None,    # 直近の失敗（例: "500 Internal Server Error" / "timeout"）
    "retry_wait": None,    # 次の送り直しまでの待ち秒（SDK が教えてくれたとき）
}
_turn_started: Optional[float] = None   # time.monotonic()
_phase_started: float = time.monotonic()
_turn_depth = 0
_background: dict[str, int] = {}
_seq = 0
_last_status: Optional[int] = None      # 直近の HTTP 応答コード（送り直しの理由に使う）


def _elapsed_ms(since: Optional[float]) -> Optional[int]:
    if since is None:
        return None
    return int((time.monotonic() - since) * 1000)


def snapshot(turn_ended: Optional[dict] = None) -> dict:
    """いまの状態を、ダッシュボードへ送る形で返す。"""
    global _seq
    _seq += 1
    data = {
        "type": "activity",
        "seq": _seq,
        **_state,
        "turn_elapsed_ms": _elapsed_ms(_turn_started),
        "phase_elapsed_ms": _elapsed_ms(_phase_started),
        "background": sorted(k for k, v in _background.items() if v > 0),
    }
    if turn_ended:
        data["turn_ended"] = turn_ended
    return data


def _emit(turn_ended: Optional[dict] = None) -> None:
    """全チャットクライアントへ流す。失敗しても本体の処理には一切影響させない。"""
    try:
        payload = snapshot(turn_ended)
        from core import app_state
        if not app_state.active_chat_websockets:
            return
        loop = asyncio.get_running_loop()
        loop.create_task(app_state.broadcast(payload))
    except RuntimeError:
        # 走っているループが無い（テストや別スレッド）。表示が出ないだけで困らない
        pass
    except Exception:
        pass


def set_phase(phase: str, label: Optional[str] = None) -> None:
    """ターン中の段階を切り替える。ターンの外（待機中）に来た LLM 呼び出し等は無視する。"""
    global _phase_started
    if _turn_depth <= 0:
        return
    if phase == WAITING and _state["phase"] != WAITING:
        # 新しい LLM 呼び出し。前の呼び出しの送り直し回数は持ち越さない
        _state["retries"] = 0
        _state["last_error"] = None
        _state["retry_wait"] = None
    if _state["phase"] == phase and _state["label"] == label:
        return
    _state["phase"] = phase
    _state["label"] = label
    _phase_started = time.monotonic()
    _emit()


def turn_begin(kind: Optional[str]) -> None:
    """ターンの始まり（Agent.process_message の入口）。"""
    global _turn_depth, _turn_started, _phase_started
    _turn_depth += 1
    if _turn_depth > 1:
        return  # 入れ子（通常は起きない）。外側のターンとして数え続ける
    _turn_started = time.monotonic()
    _phase_started = _turn_started
    _state.update(phase=WAITING, kind=kind or "user", label=None,
                  retries=0, last_error=None, retry_wait=None)
    _emit()


def turn_end(ok: bool = True) -> None:
    """ターンの終わり（Agent.process_message の出口。例外・中断でも必ず呼ぶ）。"""
    global _turn_depth, _turn_started, _phase_started
    if _turn_depth <= 0:
        return
    _turn_depth -= 1
    if _turn_depth > 0:
        return
    ended = {
        "kind": _state["kind"],
        "ok": bool(ok),
        "duration_ms": _elapsed_ms(_turn_started) or 0,
        "time": datetime.now(JST).strftime("%H:%M"),
        "retries": _state["retries"],
    }
    _turn_started = None
    _phase_started = time.monotonic()
    _state.update(phase=IDLE, kind=None, label=None, retries=0, last_error=None, retry_wait=None)
    _emit(turn_ended=ended)


async def background(label: str, coro: Awaitable):
    """ターンが終わった後に裏で走る処理を包む。走っている間「裏で◯◯中」と表示される。"""
    _background[label] = _background.get(label, 0) + 1
    _emit()
    try:
        return await coro
    finally:
        _background[label] = max(0, _background.get(label, 1) - 1)
        if _background[label] == 0:
            _background.pop(label, None)
        _emit()


def llm_observer(event: str, info: dict) -> None:
    """core/llm.py の観測口に渡す受け口。ターン本体の LLM 呼び出しだけに付ける（Agent が付け外しする）。"""
    global _last_status
    if event == "send":
        _last_status = None
        set_phase(WAITING)
    elif event == "first_token":
        set_phase(STREAMING)
    elif event == "received":
        set_phase(WORKING)
    elif event == "http_status":
        status = info.get("status")
        _last_status = status if isinstance(status, int) else None
        if isinstance(status, int) and status >= 400:
            _state["last_error"] = f"{status} {info.get('reason') or ''}".strip()
    elif event == "retry":
        # SDK の中の送り直し（info["wait"] 秒後）か、こちらの送り方を変えての送り直し（info["error"]）
        _state["retries"] += 1
        if info.get("error"):
            _state["last_error"] = str(info["error"])[:120]
        elif _last_status is None:
            # 応答コード無しで送り直し＝返事が来ないまま時間切れか、接続が切れた
            _state["last_error"] = "timeout"
        wait = info.get("wait")
        _state["retry_wait"] = round(float(wait), 1) if isinstance(wait, (int, float)) else None
        _last_status = None
        if _turn_depth > 0:
            _emit()


def _reset_for_tests() -> None:
    """テスト用: 状態を初期化する。"""
    global _turn_depth, _turn_started, _phase_started, _seq, _last_status
    _turn_depth = 0
    _turn_started = None
    _phase_started = time.monotonic()
    _seq = 0
    _last_status = None
    _background.clear()
    _state.update(phase=IDLE, kind=None, label=None, retries=0, last_error=None, retry_wait=None)
