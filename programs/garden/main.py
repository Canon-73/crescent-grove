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
- 行動の並びに Photo（写真を撮る）があれば、そこまでを送り、撮れた絵を workspace/garden/photos/ に残して返す
  （2026-11-17。柚月に届く映像は止まった絵だけなので、その物に寄った一枚を一手で撮れるようにした）

command:
    enter / look / act / view / help / leave
    柚月はこの command を直接打たない。本体（core/garden_mode.py）の道具が読み替えて呼ぶ:
    go_to_garden → enter / garden_look → look / garden_act → act / garden_view → view / garden_help → help
    leave_garden → leave（体を家に入れて、庭から見えなくするだけ。結果の文は本体が書く）。だから柚月が読む文言・例は、command 名ではなく道具名で書く。
"""
import datetime
import io
import json
import os
import re
import sys
import time

import _client as G
import _look as V
import _record as R
from _text import agent_name, honorific, t

_COMMANDS = ("enter", "look", "act", "view", "help", "leave")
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
        "腰かける": {"garden_act": {"actions": [{"do": "Sit", "name": "Bench_1"}]}},
        "模様替え": {"garden_act": {"actions": [{"do": "Relocate", "name": "Bench_1", "to": [-10, 0, -12], "turn": 90}]}},
        "物置から出す": {"garden_act": {"actions": [
            {"do": "TakeOut", "what": "Block", "color": "Mint"}, {"do": "Place", "beside": "Bench_1"}]}},
        "物置にしまう": {"garden_act": {"actions": [{"do": "PutAway"}]}},
        "水を汲んで置く": {"garden_act": {"actions": [
            {"do": "TakeOut", "what": "Bucket"}, {"do": "Scoop"}, {"do": "Place", "beside": "Bench_1"}]}},
        "景色の絵": {"garden_view": {"mode": "eyes"}},
        "写真を撮る": {"garden_act": {"actions": [{"do": "Photo", "name": "Pond"}]}},
        "月を見る": {"garden_act": {"actions": [{"do": "Look", "toward": "Moon"}]}},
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
        _normalize_move(s)
        if s["do"].lower() in _FACE_ALIASES:
            s["do"] = "Face"
        if s["do"] == "MoveTo" and s.get("name") is None and s.get("position") is None:
            # 行き先が無いまま庭へ送ると「その行動の名前はありません」と返り、名前が違うように読めてしまう
            _err(t("gd_move_no_dest", index=i))
        steps.append(s)
    return steps


# 歩く手の別の呼び方（庭の側は MoveTo しか知らない。大文字小文字は見ない）
_MOVE_ALIASES = {"moveto", "walk", "walkto", "goto", "go", "move"}


# 顔を選ぶ手の別の呼び方（庭の側は Face しか知らない）
_FACE_ALIASES = {"face", "expression", "setface", "表情", "顔"}


def _normalize_move(s):
    """歩く手を、庭が受け取る MoveTo の形にそろえる。

    柚月は Relocate と同じ感覚で行き先を "to" に書くことがある（11/23・11/27 に
    {"do": "MoveTo", "to": "Bench_1"} が庭の側で知らない行動として弾かれた）。
    名前なら name、座標なら position に移して、そのまま歩けるようにする。"""
    if s["do"].lower() not in _MOVE_ALIASES:
        return
    s["do"] = "MoveTo"
    if s.get("name") is not None or s.get("position") is not None:
        return
    for key in ("to", "target", "toward", "at"):
        dest = s.get(key)
        if isinstance(dest, str) and dest.strip():
            s["name"] = s.pop(key).strip()
            return
        if isinstance(dest, (list, tuple, dict)) and dest:
            s["position"] = s.pop(key)
            return


# ---------------------------------------------------------------- 返事

def _you_line(obs):
    line = f"{t('gd_label_you')}: {V._p(V.body_pos(obs))}"
    bench = V.sitting(obs)
    if bench:
        line += "・" + t("gd_sitting", bench=bench)
    facing = V.facing(obs)
    if facing:
        line += f"・{facing}"
    face = V.player_attrs(obs).get("FaceText")
    if isinstance(face, str) and face.strip():
        line += f"・{face.strip()}"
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


def _face_names():
    """庭の体で選べる表情の名前（「うれしい・わらう・…・ふつう」）。庭が体の属性 FaceNames で知らせる。
    表情の入っていない体（公開版の人形）や、庭に聞けなかったときは空（説明に出さない）。"""
    session = G.saved_session()
    if not session:
        return ""
    try:
        # 庭が起動し直していても、ここでは入り直さない（入り直した知らせが、柚月に届かなくなるため）
        v = V.player_attrs(G._request("GET", "/observe", session)).get("FaceNames")
    except Exception as e:
        R.log(f"選べる表情を聞けなかった: {type(e).__name__}: {e}")
        return ""
    return v.strip() if isinstance(v, str) else ""


def cmd_help(_args):
    text, examples = t("gd_help", place_no=_place_no()), _examples()
    names = _face_names()
    if names:
        examples["顔を選ぶ"] = {"garden_act": {"actions": [{"do": "Face", "face": names.split("・")[0]}]}}
    text = text.replace("{faces}\n", t("gd_help_face", names=names, first=names.split("・")[0]) + "\n" if names else "")
    _out({"status": "ok", "data": {"help": text, "examples": examples}})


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


def cmd_leave(_args):
    """家に戻る（本体の leave_garden が呼ぶ）。庭の側の GoIn で体を家の前に戻して隠す
    （2026-11-11 カノン「柚月が庭に居ない時でも柚月のモデルが残ったまま」）。持っている物も一緒に隠れる。
    家へ戻ることそのものは本体が決めるので、ここは庭に体を隠してもらうだけ。
    - 覚えている session が無い・庭が忘れている … 庭に体が無いので何もしない（入り直して体を作らない）
    - 庭への道が切れている … 何も残さず ok（家には戻れるように。庭が止まっているなら体も描かれないし、
      起動し直せば体はもう無い。止まっていること自体は次の enter と番犬が拾う）"""
    session = G.saved_session()
    if not session:
        _out({"status": "ok", "message": "庭に体はありません。"})
    try:
        G._request("POST", "/input", session, {"type": "GoIn", "data": {}}, timeout=5.0)
    except G.SessionLost:
        _out({"status": "ok", "message": "庭に体はありません。"})
    except G.GardenDown:
        _out({"status": "ok", "message": "家に戻りました。"})
    _out({"status": "ok", "message": "家に戻りました。"})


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


def _is_photo(step):
    return str(step.get("do") or "").strip().lower() == "photo"


def _photos_dir():
    ws = (os.environ.get("CG_WORKSPACE") or ".").strip()
    return os.path.join(ws, "garden", "photos")


def _entity(obs, name):
    for e in ((obs or {}).get("world") or {}).get("entities") or []:
        if isinstance(e, dict) and e.get("name") == name:
            return e
    return None


def _save_photo(png, name, obs):
    """写真は workspace/garden/photos/ に新しいファイルとして残す（景色の絵 views とは別。自動では消さない。前の写真は書き換えない）。
    同じ置き場の album.md に、いつ・何を撮ったかを 1 行ずつ足していく（あとから文で探せるように）。workspace からの相対パスを返す。"""
    os.makedirs(_photos_dir(), exist_ok=True)
    now = datetime.datetime.now()
    safe = re.sub(r"[^A-Za-z0-9_]+", "_", str(name or "")).strip("_")[:40] or "photo"
    base = f"{now.strftime('%Y%m%d-%H%M%S')}_{safe}"
    try:
        from PIL import Image
        buf = io.BytesIO()
        Image.open(io.BytesIO(png)).convert("RGB").save(buf, "JPEG", quality=90)
        blob, ext = buf.getvalue(), ".jpg"
    except Exception:
        blob, ext = png, ".png"
    # 「無ければ作る」で開く（"xb"）: 同じ時刻に 2 つ撮っても、確かめてから作るまでの間に割り込まれても、前の写真を書き換えない
    # （Codex 1 巡目）。同じ名前がもうあれば、後ろに番号を付ける
    fname = None
    for n in range(1, 1000):
        stem = base if n == 1 else f"{base}_{n}"
        if any(os.path.exists(os.path.join(_photos_dir(), stem + e)) for e in (".jpg", ".png")):
            continue
        try:
            with open(os.path.join(_photos_dir(), stem + ext), "xb") as f:
                f.write(blob)
            fname = stem + ext
            break
        except FileExistsError:
            continue
    if not fname:
        raise OSError("写真の名前が決まらなかった")
    # 写真の覚え書き: 動物なら、そのときの様子（見回したときの文）も書く。ほかの物は、名前と空だけ
    try:
        ent = _entity(obs, name) or {}
        at = ent.get("attributes") or {}
        desc = str(at.get("Description") or "").strip() if at.get("RenderRole") == "Animal" else ""
        line = f"- {now.strftime('%Y-%m-%d %H:%M')} {name}"
        if desc:
            line += f"（{desc}）"
        sky = V.sky(obs)
        if sky:
            line += f"／{sky}"
        with open(os.path.join(_photos_dir(), "album.md"), "a", encoding="utf-8") as f:
            f.write(line + f" → {fname}\n")
    except Exception as e:
        R.log(f"写真の覚え書きを書けなかった: {type(e).__name__}: {e}")
    return f"garden/photos/{fname}"


def _take_photo(garden, steps, report, after):
    """並びの最後の手が Photo で、うまく終わっていたら、寄せた絵を撮って残す。Photo まで行っていなければ None。
    行っていれば {"path": 写真の相対パス or None, "name": 撮った物の名前, "why": None / "gone" / "broken", "logged": bool}。
    - gone … 撮るあいだに、その物が庭からいなくなった（動物が帰った）。いない景色を「その物の写真」として残さない
    - broken … 絵を撮る・残すところで、道具が動かなかった（カノン向けの記録に書く）
    どの場合も、最後に PhotoEnd を送って、寄せた絵を戻す（送れなくても、庭の側が次の行動か時間で戻す）。"""
    results = V.as_list((report or {}).get("results"))
    last = results[-1] if results else None
    if not (report and report.get("ok") and isinstance(last, dict) and len(results) == len(steps)
            and str(last.get("result") or "").startswith("Photographed")):
        return None
    name = str(V.player_attrs(after).get("PhotoName") or "").strip()
    if not name:
        for k in ("name", "of", "toward", "at", "target"):
            if isinstance(steps[-1].get(k), str) and steps[-1][k].strip():
                name = steps[-1][k].strip()
                break
    shot = {"path": None, "name": name, "why": None, "logged": True}
    was_there = _entity(after, name) is not None
    try:
        time.sleep(0.3)
        png = garden.image()
        still_there = True
        if was_there:
            try:
                still_there = _entity(garden.observe(), name) is not None
            except Exception:
                still_there = True  # 見直せなかったときは、撮れた絵を残す
        if still_there:
            shot["path"] = _save_photo(png, name, after)
        else:
            shot["why"] = "gone"
        R.resolve("view")
    except Exception as e:
        shot["why"] = "broken"
        shot["logged"] = bool(R.problem("view", f"写真（{name}）: {type(e).__name__}: {e}"))
    try:
        garden.send("PhotoEnd", {})
    except Exception as e:
        R.log(f"PhotoEnd を送れなかった: {type(e).__name__}: {e}")
    return shot


def cmd_act(args):
    steps = _normalize_steps(args.get("actions"))
    # 写真（Photo）: 並びは、最初の Photo までを送る。撮れた絵をすぐ返し、そのあとの手は remaining に入れて返す
    # （絵は 1 回の返事に 1 枚。並びの途中の景色は、あとからは撮れない）
    rest = []
    cut = next((i for i, s in enumerate(steps) if _is_photo(s)), None)
    if cut is not None:
        steps, rest = steps[:cut + 1], steps[cut + 1:]
        steps[cut] = dict(steps[cut], do="Photo")  # 庭の側は大文字小文字を見分けるので、photo・PHOTO もそろえる
    garden = G.Garden(agent_name())
    before = garden.observe()
    at = V.player_attrs(before)
    prev_id, prev_result = at.get("ActionsId"), str(at.get("LastActionResult") or "")
    started = time.monotonic()
    garden.send("Actions", {"actions": steps})
    after, done = _wait_done(garden, prev_id, prev_result, started)
    report = V.actions_report(after) if done else None
    shot = _take_photo(garden, steps, report, after) if done and cut is not None else None
    photo = shot["path"] if shot else None
    if done:
        after = _wait_throw_notice(garden, before, after, steps)
    R.resolve("garden_down")

    lines = []
    note = _rejoin_note(garden)
    if note:
        lines.append(note.rstrip())
    data = {}
    if not done:
        lines.append(f"{t('gd_label_result')}: {t('gd_still_running')}")
        # まだ続いている並びのあとに置いてあった手（Photo のあと）は、送っていない。黙って捨てずに返す（Codex 1 巡目）
        if rest:
            data["remaining"] = rest
            lines.append(t("gd_photo_rest_unshot", n=len(rest)))
    else:
        text = (report or {}).get("text") or V.player_attrs(after).get("LastActionText") or ""
        results = V.as_list((report or {}).get("results"))
        if shot and not photo:
            # 庭の側は「写真を撮りました」と言ったが、絵は残せなかった: 撮ったとは言わない（Codex 1 巡目）。
            # その手の文を見せず、結果には、残せなかったことと次の手だけを書く
            results = results[:-1]
            if shot["why"] == "gone":
                text = t("gd_photo_gone", name=shot["name"])
            else:
                text = t("gd_photo_failed", honorific=honorific()) if shot["logged"] else t("gd_photo_failed_unlogged")
        elif report and report.get("ok") and len(steps) == 1 and results and isinstance(results[0], dict) \
                and results[0].get("text"):
            # 一手だけ送ってその手が終わったときは、「並べた 1 手を、すべて終えました。」ではなく、その手の文を見せる
            # （雪だるまにならない理由・雪玉の直径など、手の文にしか書いていないことがあるため）
            text = results[0]["text"]
        lines.append(f"{t('gd_label_result')}: {text}")
        if report and len(steps) > 1 and results:
            per = [f"{r.get('index')}. {r.get('do')}: {r.get('text')}" for r in results
                   if isinstance(r, dict) and r.get("text")]
            if per:
                lines.append(f"{t('gd_label_steps')}:\n" + "\n".join(per))
        if photo:
            lines.append(f"{t('gd_label_photo')}: {t('gd_photo_saved', path=photo)}")
        remaining = V.as_list((report or {}).get("remaining")) + rest
        if remaining:
            data["remaining"] = remaining
        if rest:
            # 写真が撮れたときは「見せるためにいったん返した」。撮れなかった・撮る前に止まったときは、残りの手のことだけを言う
            lines.append(t("gd_photo_rest" if photo else "gd_photo_rest_unshot", n=len(rest)))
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
    if photo:
        out["image"] = photo
        out["image_question"] = t("gd_photo_question", name=shot["name"])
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
    handler = {"enter": cmd_enter, "look": cmd_look, "act": cmd_act, "view": cmd_view, "help": cmd_help,
               "leave": cmd_leave}[command]
    try:
        handler(args)
    except G.GardenDown as e:
        _down(str(e))
    except G.SessionLost as e:
        # 入り直した直後の session まで断られた（庭が起動し直している途中など）
        _down(f"入り直しても session が通らなかった: {e}")


if __name__ == "__main__":
    main()
