"""
garden - 家の前の庭へ出る道具（庭の本体は agent\\garden の clawblox の世界。2026-11-07 に D:\\garden_lab から移した。見張り役 CrescentGrove_Garden が常時起動）

庭は「この機械は遊んでいるのか？」の、見て分かる遊びの場として作った（記録は memory の garden-idea）。
このサテライトがすること:
- 庭の観察（約4.6万トークン）を短い文にして返す。見回す＝全一覧・行動のたび＝結果と動いた物だけ
- 庭に出たとき（enter）は、毎回 StepOut で家の前に家に背を向けて立ち直し（家から出てくる形）、
  全一覧に目の高さの景色の絵を添える（撮れなければ文だけ。どちらも 2026-11-07 カノン決定）
- 行動はいつも庭の Actions（まとめて送る）で送り、並びが終わるまで待って結果を返す
- 庭が起動し直して session が消えていたら、黙って入り直して一文だけ添える
- 庭への道が切れたら、カノン向けの記録に書き、柚月には「あなたのせいではない」と伝える

command:
    enter / look / act / view / help
    柚月はこの command を直接打たない。本体（core/garden_mode.py）の道具が読み替えて呼ぶ:
    go_to_garden → enter / garden_look → look / garden_act → act / garden_view → view / garden_help → help
    （leave_garden は本体だけで処理する）。だから柚月が読む文言・例は、command 名ではなく道具名で書く。
"""
import datetime
import io
import json
import os
import sys
import time

import _client as G
import _look as V
import _record as R
from _text import agent_name, honorific, t

_COMMANDS = ("enter", "look", "act", "view", "help")
_VIEW_MODES = ("eyes", "behind", "front")

# 並びの終わりを待つ長さ。manifest の timeout（150秒）より確実に手前で切り上げる
_WAIT_SEC = float(os.environ.get("CG_GARDEN_WAIT_SEC") or 110)
_POLL_SEC = 0.4


# 庭の様子の文は message に入れる（run_program は data を JSON にして見せるので、改行が \n のまま届くため）
def _out(obj, code=0):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.flush()
    sys.exit(code)


# 例は柚月が打つ道具の形で書く（本体 core/garden_mode.py が、庭の道具 garden_* をこの command に読み替えて呼ぶ。
# 柚月には command 名も run_program の形も見せない）
def _examples():
    return {
        "見回す": {"garden_look": {}},
        "積む": {"garden_act": {"actions": [
            {"do": "Pickup", "name": "Block_6"}, {"do": "Place", "on": "Block_2"}]}},
        "投げる": {"garden_act": {"actions": [
            {"do": "Pickup", "name": "Ball_1"}, {"do": "Throw", "at": "Block_5", "speed": 7}, {"do": "Wait", "seconds": 2}]}},
        "登る": {"garden_act": {"actions": [{"do": "Climb", "name": "Bench_1"}]}},
        "模様替え": {"garden_act": {"actions": [{"do": "Relocate", "name": "Bench_1", "to": [-10, 0, -12], "turn": 90}]}},
        "物置から出す": {"garden_act": {"actions": [
            {"do": "TakeOut", "what": "Block", "color": "Mint"}, {"do": "Place", "beside": "Bench_1"}]}},
        "物置にしまう": {"garden_act": {"actions": [{"do": "PutAway"}]}},
        "景色の絵": {"garden_view": {"mode": "eyes"}},
    }


def _err(message, **data):
    data.setdefault("examples", _examples())
    _out({"status": "error", "message": message, "data": data})


def _down(detail):
    logged = R.problem("garden_down", detail)
    _out({"status": "error",
          "message": t("gd_down", honorific=honorific()) if logged else t("gd_down_unlogged"),
          "data": {"examples": {"庭に出る（家の道具）": {"go_to_garden": {}}}}})


# ---------------------------------------------------------------- 引数

def _normalize_steps(raw):
    """actions を庭の Actions の手の並びにする。まっさらな AI が書きそうな形はできるだけ受け取る。"""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            _err(t("gd_need_actions"))
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        _err(t("gd_need_actions"))
    steps = []
    for i, s in enumerate(raw, 1):
        if isinstance(s, str) and s.strip():
            s = {"do": s.strip()}
        if not isinstance(s, dict):
            _err(t("gd_bad_step", index=i))
        s = dict(s)
        # 庭の生の形 {"type": ..., "data": {...}} や {"action": ...} も受け取る
        if "do" not in s:
            for alias in ("type", "action"):
                if isinstance(s.get(alias), str):
                    s["do"] = s.pop(alias)
                    break
        if isinstance(s.get("data"), dict):
            data = s.pop("data")
            for k, v in data.items():
                s.setdefault(k, v)
        if not isinstance(s.get("do"), str) or not s["do"].strip():
            _err(t("gd_bad_step", index=i))
        s["do"] = s["do"].strip()
        steps.append(s)
    return steps


# ---------------------------------------------------------------- 返事

def _you_line(obs):
    line = f"{t('gd_label_you')}: {V._p(V.body_pos(obs))}"
    facing = V.facing(obs)
    if facing:
        line += f"・{facing}"
    h = V.holding(obs)
    if h:
        line += f"／{t('gd_label_holding')}: {h}"
    return line


def _overview_text(obs, head):
    parts = [head] if head else []
    sky = V.sky(obs)
    if sky:
        parts.append(f"{t('gd_label_sky')}: {sky}")
    parts.append(_you_line(obs))
    parts.append(f"{t('gd_label_things')}:\n" + V.overview(obs, t("gd_fence_line")))
    return "\n".join(parts)


def _notice(before, after):
    """行動の間に届いた庭からの知らせ。庭が NoticeId（知らせごとに増える数）を出していればそれで見分ける
    （同じ文の知らせが続いても二度目を出せるように）。無ければ文が変わったかで見る。"""
    pb, pa = V.player_attrs(before), V.player_attrs(after)
    na = (pa.get("NoticeText") or "").strip()
    if not na:
        return ""
    if pa.get("NoticeId") is not None:
        return na if pa.get("NoticeId") != pb.get("NoticeId") else ""
    return na if na != (pb.get("NoticeText") or "").strip() else ""


# 投げた物の行方は、Throw の手が終わったあと少しして知らせで届く（庭は5秒で見切る）
_THROW_NOTICE_WAIT = float(os.environ.get("CG_GARDEN_THROW_NOTICE_SEC") or 6.0)


def _wait_throw_notice(garden, before, after, steps):
    """並びに Throw があり、まだ知らせが届いていなければ、届くまで少し待つ。"""
    if not any(str(s.get("do")).lower() == "throw" for s in steps) or _notice(before, after):
        return after
    if V.player_attrs(after).get("NoticeId") is None and V.player_attrs(before).get("NoticeId") is None:
        # 庭が NoticeId を出す前は見分けがつかないので、届くまでの時間だけ待って見る
        time.sleep(min(_THROW_NOTICE_WAIT, 5.5))
        return garden.observe()
    deadline = time.monotonic() + _THROW_NOTICE_WAIT
    while time.monotonic() < deadline:
        time.sleep(_POLL_SEC)
        after = garden.observe()
        if _notice(before, after):
            break
    return after


def _rejoin_note(garden):
    if garden.rejoined:
        R.log("session が消えていたので入り直した")
        return t("gd_rejoined") + "\n"
    return ""


# ---------------------------------------------------------------- コマンド

def _place_no():
    """庭の場所の地名＋「の」。既定は旭川。配布版は core/garden_launcher.py が CG_GARDEN_PLACE_NAME で渡す（空なら地名を付けない）"""
    name = os.environ.get("CG_GARDEN_PLACE_NAME")
    name = "旭川" if name is None else name.strip()
    return f"{name}の" if name else ""


def cmd_help(_args):
    _out({"status": "ok", "data": {"help": t("gd_help", place_no=_place_no()), "examples": _examples()}})


# StepOut のあと体が落ち着くまで（庭の側は足もとより少し上に立たせ直す）
_STEP_OUT_SETTLE_SEC = 0.6


def _step_out(garden):
    """庭に出る＝家から出てくる形にする（2026-11-07 カノン「家の前に立って家に背を向けてるべき」）。
    庭の側の StepOut で、家の前（ポーチの段の前）に家に背を向けて立ち直す。持っている物はそのまま。
    StepOut を知らない庭（起動し直す前の古い庭）でも止まらないよう、結果では止めずに、
    体の LastActionResult が SteppedOut になったかだけを見る。家の前に出られたら True。"""
    garden.send("StepOut", {})
    time.sleep(_STEP_OUT_SETTLE_SEC)
    return V.player_attrs(garden.observe()).get("LastActionResult") == "SteppedOut"


def cmd_enter(_args):
    had = G.saved_session() is not None
    garden = G.Garden(agent_name())
    stepped = _step_out(garden)
    obs = garden.observe()
    R.resolve("garden_down")
    if garden.rejoined:
        head = _rejoin_note(garden).rstrip()
    elif stepped:
        head = t("gd_entered")
    elif had:
        head = t("gd_already_in")
    else:
        head = t("gd_entered_here")
    text = _overview_text(obs, head)
    # 庭に出たときは、目の高さの景色の絵も添える（2026-11-07 カノン「庭に出たときは見えるべき」）。
    # 前回の見え方が behind / front のままでも、出たときは目の高さに戻す。
    # 撮れなかったときは文だけで ok を返す（庭には出られるように）。不調はカノン向けの記録にだけ残す
    try:
        garden.send("View", {"mode": "eyes"})
        time.sleep(0.3)
        rel = _save_view(garden.image())
    except Exception as e:
        R.problem("view", f"enter の絵: {type(e).__name__}: {e}")
        _out({"status": "ok", "message": text})
    R.resolve("view")
    _out({"status": "ok", "message": text, "image": rel, "image_question": t("gd_image_question")})


def cmd_look(args):
    garden = G.Garden(agent_name())
    obs = garden.observe()
    R.resolve("garden_down")
    _out({"status": "ok", "message": _overview_text(obs, _rejoin_note(garden).rstrip())})


def _wait_done(garden, prev_id, prev_result, started):
    """並びが終わるまで待つ。(観察, 終わったか) を返す。"""
    obs = None
    while True:
        obs = garden.observe()
        at = V.player_attrs(obs)
        running = bool(at.get("ActionsRunning"))
        aid = at.get("ActionsId")
        res = str(at.get("LastActionResult") or "")
        if not running:
            if aid != prev_id:
                return obs, True
            # 並びとして始まらずに断られた（形の読み取れない並びなど）
            if res.startswith("ActionsFailed") and res != prev_result:
                return obs, True
            if time.monotonic() - started > 3.0:
                return obs, True
        if time.monotonic() - started > _WAIT_SEC:
            return obs, False
        time.sleep(_POLL_SEC)


def cmd_act(args):
    steps = _normalize_steps(args.get("actions"))
    garden = G.Garden(agent_name())
    before = garden.observe()
    at = V.player_attrs(before)
    prev_id, prev_result = at.get("ActionsId"), str(at.get("LastActionResult") or "")
    started = time.monotonic()
    garden.send("Actions", {"actions": steps})
    after, done = _wait_done(garden, prev_id, prev_result, started)
    if done:
        after = _wait_throw_notice(garden, before, after, steps)
    R.resolve("garden_down")

    lines = []
    note = _rejoin_note(garden)
    if note:
        lines.append(note.rstrip())
    report = V.actions_report(after) if done else None
    data = {}
    if not done:
        lines.append(f"{t('gd_label_result')}: {t('gd_still_running')}")
    else:
        text = (report or {}).get("text") or V.player_attrs(after).get("LastActionText") or ""
        results = V.as_list((report or {}).get("results"))
        # 一手だけ送ってその手が終わったときは、「並べた 1 手を、すべて終えました。」ではなく、その手の文を見せる
        # （雪だるまにならない理由・雪玉の直径など、手の文にしか書いていないことがあるため）
        if report and report.get("ok") and len(steps) == 1 and results and isinstance(results[0], dict) \
                and results[0].get("text"):
            text = results[0]["text"]
        lines.append(f"{t('gd_label_result')}: {text}")
        if report and len(steps) > 1 and results:
            per = [f"{r.get('index')}. {r.get('do')}: {r.get('text')}" for r in results
                   if isinstance(r, dict) and r.get("text")]
            if per:
                lines.append(f"{t('gd_label_steps')}:\n" + "\n".join(per))
        remaining = V.as_list((report or {}).get("remaining"))
        if remaining:
            data["remaining"] = remaining
    sky = V.sky(after)
    if sky:
        lines.append(f"{t('gd_label_sky')}: {sky}")
    notice = _notice(before, after)
    if notice:
        lines.append(f"{t('gd_label_notice')}: {notice}")
    shed_steps = {str(st.get("do", "")).lower() for st in steps}
    mv = V.moved(before, after, shed_steps) if not garden.rejoined else []
    lines.append(f"{t('gd_label_moved')}: " + ("、".join(mv) if mv else t("gd_nothing_moved")))
    lines.append(_you_line(after))
    out = {"status": "ok", "message": "\n".join(lines)}
    if data:
        out["data"] = data
    _out(out)


def _views_dir():
    ws = (os.environ.get("CG_WORKSPACE") or ".").strip()
    return os.path.join(ws, "garden", "views")


def cmd_view(args):
    mode = args.get("mode")
    if mode is not None and mode not in _VIEW_MODES:
        _err(t("gd_bad_mode"))
    garden = G.Garden(agent_name())
    if mode:
        garden.send("View", {"mode": mode})
        time.sleep(0.3)
    try:
        png = garden.image()
    except G.GardenDown as e:
        logged = R.problem("view", str(e))
        _out({"status": "error", "message": t("gd_view_failed", honorific=honorific()) if logged
              else t("gd_view_failed_unlogged")})
    R.resolve("garden_down")
    R.resolve("view")
    obs = garden.observe()
    cur = V.player_attrs(obs).get("CameraView") or mode or "eyes"
    rel = _save_view(png)
    head = _rejoin_note(garden).rstrip()
    text = "\n".join(x for x in (head, t("gd_view_text", mode=cur), _you_line(obs)) if x)
    _out({"status": "ok", "message": text, "image": rel, "image_question": t("gd_image_question")})


def _save_view(png):
    """絵は workspace/garden/views/ に新しいファイルとして残す（自動では消さない）。JPEG にして小さくする。
    workspace からの相対パスを返す。"""
    os.makedirs(_views_dir(), exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
    rel = f"garden/views/{stamp}.jpg"
    path = os.path.join(_views_dir(), f"{stamp}.jpg")
    try:
        from PIL import Image
        Image.open(io.BytesIO(png)).convert("RGB").save(path, "JPEG", quality=88)
    except Exception:
        rel = f"garden/views/{stamp}.png"
        path = os.path.join(_views_dir(), f"{stamp}.png")
        with open(path, "wb") as f:
            f.write(png)
    return rel


def main():
    try:
        raw = sys.stdin.read().strip()
        args = json.loads(raw) if raw else {}
    except ValueError:
        args = {}
    if not isinstance(args, dict):
        args = {}
    command = (args.get("command") or "help")
    if not isinstance(command, str) or command.strip() not in _COMMANDS:
        _err(t("gd_unknown_command", command=command))
    command = command.strip()
    handler = {"enter": cmd_enter, "look": cmd_look, "act": cmd_act, "view": cmd_view, "help": cmd_help}[command]
    try:
        handler(args)
    except G.GardenDown as e:
        _down(str(e))
    except G.SessionLost as e:
        # 入り直した直後の session まで断られた（庭が起動し直している途中など）
        _down(f"入り直しても session が通らなかった: {e}")


if __name__ == "__main__":
    main()
