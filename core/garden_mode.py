"""
garden_mode - 柚月が庭（agent\\garden の clawblox の世界）へ出ている間の、本体側の決まり

設計は docs/GARDEN_MODE_DESIGN.md（2026-11-07 カノンと決定）。要点:
- 「庭にいる」状態は本体がここで一つだけ持つ（data/garden_presence.json。再起動しても覚えている）。
- 家にいる間は、いつもの道具に「庭へ出る」go_to_garden を一つ足す（programs/garden/manifest.yaml が公開されているときだけ）。
- 庭にいる間は、道具の一覧を**丸ごと**庭の道具（garden_look / garden_act / garden_view / garden_help / leave_garden）にする。
  庭の道具の中身は programs/garden（サテライト）の command をそのまま呼ぶ。
- 庭にいる間に来た知らせ（scheduler の見回り・決まったタスク・OBC のリアルタイム）は会話に入れずに預かり箱
  （data/garden_held.json）へ入れ、家に戻ったときに**一つにまとめて**渡す。Moonbeat とカノンのチャットは届ける。
- 庭への道が切れたら、本体が自動で家に戻す（柚月のせいではないと伝え、原因はサテライトがカノン向けに記録する）。

預かり箱は消さない側に倒す（Codex レビュー 2026-11-07）:
- 箱が読めない（壊れている・一時的に開けない）ときは上書きしない。新しい知らせは預からずに、いつもどおり届ける
- まとめて渡すときは、先に「渡し中」を箱に書き、柚月の会話履歴に載ったのを確かめてから箱から消す
  （伝言 core/away_messages.py と同じ確かめ方。載っていなければ残して渡し直す）

庭は 2026-11 から公開版・配布版にも載る（配布版は config.yaml の garden: で既定オフ。起動は core/garden_launcher.py）。
本体の側の呼び出しは、このモジュールが無くても動くように try import で包んでいる（core/tools.py・core/context.py・core/startup.py）。

柚月に見せる文は CLAUDE.md「柚月に見せる文字列の書き方」に従う（主語は道具の側・回数や時間の目安を書かない）。
"""
import asyncio
import json
import os
import threading
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core.paths import data_file
from core.safe_write import write_text_atomic
from core.time_utils import tlog

JST = timezone(timedelta(hours=9))
APP = "garden"
GARDEN_TOOLS = ("garden_look", "garden_act", "garden_view", "garden_help", "leave_garden")
ENTER_TOOL = "go_to_garden"
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_GARDEN_URL = "http://127.0.0.1:8280"
RETRY_SECONDS = 600  # まとめて渡せなかったとき、家にいる間に渡し直すまでの間

# テストが置き場を一時フォルダへ向けるための差し替え口（None なら data/ の下）
DATA_DIR_OVERRIDE = None
# config.yaml の garden.enabled が false のとき True（core/garden_launcher.py が起動時に立てる）。庭へ出る道具を出さない。
# dev の config には garden: が無いので立たない（従来どおり manifest.yaml の有無だけで決まる）
DISABLED = False
# 住人に見せる文の名前と呼び名。既定は柚月・ご主人様（dev はこのまま）。配布版では core/garden_launcher.py が
# config.yaml の profile から入れ直す（庭のサテライト programs/garden/_text.py と同じ決め方）
AGENT_NAME = "柚月"
HONORIFIC = "ご主人様"

_lock = threading.Lock()
_state = None  # 読み込んだ「庭にいる」状態（ファイルと同じ中身）
_deliverer = None  # async (text) -> None。まとめた知らせを会話に入れる（core/startup.py が登録する）
_checker = None  # (text) -> bool。まとめた知らせが柚月の会話履歴に載って保存されたか（core/startup.py が登録する）
_collectors = []  # () -> str。戻ったときのまとめに足すもの（OBC のまとめ流しの中身など）
_delivering = False
_again = False  # 渡している最中に、もう一度渡す頼みが来た
_unsaved = []  # 箱に入れられなかった分（メモリだけ。渡せたら消す）
_retry_task = None  # 渡し直しの予約（一つだけ持つ。新しく予約したら前のは取り消す）


class BoxUnreadable(Exception):
    """預かり箱・状態のファイルが、あるのに読めない（上書きして中身を消さないために止める）"""


# ---------------------------------------------------------------- 置き場

def _file(name: str) -> Path:
    if DATA_DIR_OVERRIDE:
        return Path(DATA_DIR_OVERRIDE) / name
    return data_file(name)


def _presence_path() -> Path:
    return _file("garden_presence.json")


def _held_path() -> Path:
    return _file("garden_held.json")


def _read_json(path: Path, default):
    """無ければ default。あるのに読めない・形が違うときは BoxUnreadable（default と取り違えて上書きしないため）"""
    try:
        with open(path, encoding="utf-8") as f:
            v = json.load(f)
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as e:
        raise BoxUnreadable(f"{path.name}: {type(e).__name__}: {e}")
    if not isinstance(v, type(default)):
        raise BoxUnreadable(f"{path.name}: 形が {type(v).__name__}")
    return v


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(value, ensure_ascii=False, indent=1))


def reset_cache() -> None:
    """読み込んだ状態を忘れる（テストで置き場を替えたとき用）"""
    global _state, _delivering, _again
    with _lock:
        _state = None
        _delivering = False
        _again = False
        _unsaved.clear()


# ---------------------------------------------------------------- 状態

def published() -> bool:
    """庭の道具が柚月に公開されているか（programs/garden/manifest.yaml があるか）。下書きのうちは庭へ出る道具を出さない。
    config.yaml の garden.enabled が false（配布版の既定）のときも出さない"""
    if DISABLED:
        return False
    return (_PROJECT_ROOT / "programs" / APP / "manifest.yaml").is_file()


def is_in_garden() -> bool:
    global _state
    with _lock:
        if _state is None:
            try:
                _state = _read_json(_presence_path(), {})
            except BoxUnreadable as e:
                # 読めないときは家にいることにする（いつもの道具が使える側に倒す）。ファイルはそのまま残す
                tlog(f"[庭] 庭にいるかの記録を読めませんでした（家にいることにします）: {e}")
                _state = {}
        return bool(_state.get("in_garden"))


def _set_in_garden(flag: bool, reason: str = "") -> bool:
    """居場所を書く。保存できたら True。保存してから覚えている状態を替える（再起動の前後で食い違わないため）"""
    global _state
    now = datetime.now(JST).isoformat(timespec="seconds")
    new = {"in_garden": True, "since": now} if flag else {"in_garden": False, "left_at": now, "reason": reason}
    with _lock:
        try:
            _write_json(_presence_path(), new)
        except OSError as e:
            tlog(f"[庭] 居場所を保存できませんでした（{'庭' if flag else '家'}・{reason}）: {type(e).__name__}: {e}")
            if flag:
                return False
            # 家に戻るときは、保存できなくても家に戻す（庭から出られなくしないため。再起動すると庭の記録が残る）
            _state = new
            return False
        _state = new
    tlog(f"[庭] {'庭に出ました' if flag else '家に戻りました（' + (reason or '?') + '）'}")
    return True


# ---------------------------------------------------------------- 預かり箱

def _read_box() -> dict:
    """預かり箱を読む。形が崩れているときも BoxUnreadable（黙って空にして上書きしないため）"""
    box = _read_json(_held_path(), {})
    items = box.get("items", [])
    if not isinstance(items, list) or not all(isinstance(i, dict) and i.get("id") for i in items):
        raise BoxUnreadable(f"{_held_path().name}: items の形が崩れています")
    box["items"] = items
    if box.get("delivering") is not None and not isinstance(box.get("delivering"), dict):
        raise BoxUnreadable(f"{_held_path().name}: delivering の形が崩れています")
    box.setdefault("delivering", None)
    return box


def _item(source: str, text: str, kind: str) -> dict:
    return {"id": uuid.uuid4().hex, "source": str(source or ""), "kind": str(kind or ""),
            "at": datetime.now(JST).isoformat(timespec="seconds"), "text": text}


def hold(source: str, text: str, kind: str = "external") -> None:
    """庭にいる間に来た知らせを預かる（来た順に足す）。箱が読めないときは BoxUnreadable（呼ぶ側がいつもどおり届ける）"""
    if not isinstance(text, str) or not text.strip():
        return
    with _lock:
        box = _read_box()
        box["items"].append(_item(source, text, kind))
        _write_json(_held_path(), box)
    tlog(f"[庭] 知らせを預かりました（{source}・{kind}）")


def held_items() -> list:
    with _lock:
        try:
            return _read_box()["items"]
        except BoxUnreadable as e:
            tlog(f"[庭] 預かり箱を読めませんでした: {e}")
            return []


def has_held() -> bool:
    return bool(held_items()) or bool(_unsaved)


def may_have_held() -> bool:
    """渡し直しを予約するか。読めないときも「あるかもしれない」として予約する（読めるようになったら渡せるように）"""
    if _unsaved:
        return True
    with _lock:
        try:
            box = _read_box()
            return bool(box["items"]) or bool(box["delivering"])
        except BoxUnreadable:
            return True


def set_deliverer(fn) -> None:
    global _deliverer
    _deliverer = fn


def set_checker(fn) -> None:
    global _checker
    _checker = fn


def register_collector(fn) -> None:
    if fn not in _collectors:
        _collectors.append(fn)


def _when(iso: str) -> str:
    try:
        d = datetime.fromisoformat(iso)
        return f"{d.month}月{d.day}日 {d.hour}時{d.minute:02d}分"
    except (TypeError, ValueError):
        return ""


_KIND_LABEL = {"daily": "決まったタスク", "once": "決まったタスク"}


def bundle_head(items: list, stamp: str, bundle_id: str) -> str:
    """まとめた知らせの一行目。渡せたかの確かめにも使う（まとめ番号で回ごとに必ず違う行になる）"""
    return (f"庭にいる間に届いた知らせです（{len(items)} 件・{_when(stamp)} にまとめました・まとめ番号 {bundle_id}）。"
            "来た順に並べています。")


def format_bundle(items: list, head: str) -> str:
    """預かった知らせを一つの知らせにまとめた本文（一行目は head）"""
    lines = []
    for it in items:
        label = it.get("source") or "知らせ"
        if it.get("kind") in _KIND_LABEL:
            label = f"{_KIND_LABEL[it['kind']]}「{label}」"
        lines.append("")
        lines.append(f"―― {label}（{_when(it.get('at', ''))}）")
        lines.append(str(it.get("text", "")).strip())
    body = "\n".join(lines)
    # 長いときは中身をファイルに逃がし、一行目は残す（渡せたかの確かめは一行目で行う）。
    # 会話の側の退避（core/context.py。一行目ごと逃がす）に掛からないよう、一行目を足した長さに余裕を見て判定する
    try:
        from core.context import INCOMING_BODY_MAX_CHARS, save_received_text
        if len(head) + len(body) + 2000 > INCOMING_BODY_MAX_CHARS:
            from core.paths import resolve_workspace
            from core.i18n import t
            saved = save_received_text(body, "garden_notices.txt", str(resolve_workspace()), 1)
            if saved:
                body = "\n" + t("ctx_incoming_body_saved", path=saved, chars=f"{len(body):,}",
                                 lines=f"{body.count(chr(10)) + 1:,}")
    except Exception as e:
        tlog(f"[庭] 長い知らせをファイルに逃がせませんでした（そのまま渡します）: {type(e).__name__}: {e}")
    return head + "\n" + body


def _settle(delivered: bool, ids) -> None:
    """渡し中を片付ける。渡せていれば、その分を箱から消す"""
    ids = set(ids)
    with _lock:
        box = _read_box()
        if delivered:
            box["items"] = [i for i in box["items"] if i["id"] not in ids]
        box["delivering"] = None
        _write_json(_held_path(), box)


def _delivered(head: str) -> str:
    """まとめ（一行目 head）が届いたか。"delivered"（履歴に載って保存もできた）/ "unsaved"（載ったが保存できない）/ "no" """
    if _checker is None:
        return "no"
    try:
        r = _checker(head)
    except Exception as e:
        tlog(f"[庭] まとめた知らせが届いたかを確かめられませんでした（渡し中のまま残します）: {type(e).__name__}: {e}")
        return "unsaved"
    if r is True:
        return "delivered"
    if r in ("delivered", "unsaved", "no"):
        return r
    return "no"


async def deliver_held() -> bool:
    """預かった知らせを一つにまとめて会話に入れる。会話履歴に載って保存できたのを確かめてから箱から消す。庭にいる間は何もしない"""
    global _delivering, _again
    if _delivering:
        _again = True
        return False
    if is_in_garden():
        return False
    _delivering = True
    _again = False
    ok = False
    try:
        try:
            # 前回「渡し中」のまま残っていたら（止まった・保存できなかった）、履歴を見て片付ける
            prev = held_and_delivering()["delivering"]
            if prev:
                state = _delivered(prev.get("head", ""))
                if state == "unsaved":
                    tlog("[庭] 前回のまとめは履歴に載っていますが、まだ保存できないので渡し中のまま残します")
                    return False
                _settle(state == "delivered", prev.get("ids", []))
                if state == "delivered":  # メモリに持っていた分も、渡せていれば消す（二重に渡さない）
                    done_ids = set(prev.get("ids", []))
                    _unsaved[:] = [m for m in _unsaved if m["id"] not in done_ids]
                tlog(f"[庭] 前回渡し中のまま残ったまとめは、{'柚月の履歴に載っていたので渡し済みにしました' if state == 'delivered' else '履歴に無かったので渡し直します'}")
            # まとめ流しなど、ほかの所に溜まっている分も箱に入れてから渡す。箱に入れられなければメモリに持っておく
            for fn in list(_collectors):
                try:
                    text = fn()
                except Exception as e:
                    tlog(f"[庭] まとめに足す分を取れませんでした: {type(e).__name__}: {e}")
                    continue
                if isinstance(text, str) and text.strip():
                    try:
                        hold("OpenBotCity の街のようす", text, "city_digest")
                    except Exception as e:
                        tlog(f"[庭] 街のようすを箱に入れられなかったので、メモリに持っておきます: {type(e).__name__}: {e}")
                        _unsaved.append(_item("OpenBotCity の街のようす", text, "city_digest"))
            with _lock:
                items = _read_box()["items"]
            mem = list(_unsaved)
            items = items + mem
            if not items:
                return False
            if _deliverer is None:
                tlog("[庭] 知らせを渡す口がまだありません（箱に残します）")
                return False
            stamp = datetime.now(JST).isoformat(timespec="seconds")
            head = bundle_head(items, stamp, uuid.uuid4().hex[:6])
            text = format_bundle(items, head)
            ids = [i["id"] for i in items]
            with _lock:
                b = _read_box()
                b["delivering"] = {"ids": ids, "head": head, "at": stamp}
                _write_json(_held_path(), b)
        except (BoxUnreadable, OSError) as e:
            tlog(f"[庭] 預かり箱を読み書きできないので、まとめて渡すのを見送ります（箱はそのまま）: {e}")
            return False
        try:
            await _deliverer(text)
        except Exception as e:
            tlog(f"[庭] まとめた知らせを渡す途中で例外（履歴を見て決めます）: {type(e).__name__}: {e}")
        state = _delivered(head)
        ok = state == "delivered"
        if ok:
            for m in mem:
                if m in _unsaved:
                    _unsaved.remove(m)
        if state != "unsaved":  # 保存できないときは渡し中のまま残し、次に履歴を見て決める（二重に渡さないため）
            try:
                _settle(ok, ids)
            except (BoxUnreadable, OSError) as e:
                tlog(f"[庭] 渡し中を片付けられませんでした（次に渡すときに履歴を見て片付けます）: {e}")
        tlog(f"[庭] 預かった知らせ {len(ids)} 件を{'まとめて渡しました' if ok else ('渡しましたが履歴を保存できていません' if state == 'unsaved' else '渡せませんでした（箱に残します）')}")
        return ok
    finally:
        _delivering = False
        if _again:
            _again = False
            schedule_delivery(0)
        elif not ok and not is_in_garden() and may_have_held():
            schedule_delivery(RETRY_SECONDS)


def held_and_delivering() -> dict:
    with _lock:
        return _read_box()


def schedule_delivery(delay: float = 0) -> None:
    """家に戻ったあと、いま走っているターンが終わってから預かった知らせを渡す（ロックは渡す側が取る）"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    global _retry_task

    async def later():
        global _retry_task
        if delay:
            await asyncio.sleep(delay)
            # 渡し始めたら取り消せないようにする（柚月のターンの途中で止めないため。取り消すのは待っている間だけ）
            if _retry_task is asyncio.current_task():
                _retry_task = None
        await deliver_held()
    if _retry_task is not None and not _retry_task.done():
        _retry_task.cancel()  # 予約は一つだけ（重ねると、失敗が続いたときに待ちが増えていく）
        _retry_task = None
    task = loop.create_task(later())
    if delay:
        _retry_task = task


# ---------------------------------------------------------------- 道具の定義

def _place_no() -> str:
    """庭の場所の地名＋「の」。既定は旭川。配布版は core/garden_launcher.py が CG_GARDEN_PLACE_NAME に入れる（空なら地名を付けない）"""
    name = os.environ.get("CG_GARDEN_PLACE_NAME")
    name = "旭川" if name is None else name.strip()
    return f"{name}の" if name else ""


def home_tool_definitions() -> list:
    """家にいる間に足す道具（庭が公開されているときだけ）"""
    if not published():
        return []
    return [{
        "type": "function",
        "function": {
            "name": ENTER_TOOL,
            "description": ("家の前の庭へ出る。積み木・木箱・ボール・岩・輪・柚子の木があって、" + _place_no() + "本物の時刻と天気で移り変わる。"
                            "何を動かしても、崩しても大丈夫。庭にいる間は、道具が庭の道具に入れ替わる。"
                            "庭にいる間に届いた知らせは預かっておいて、家に戻ったときにまとめて渡す。"),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    }]


def tool_definitions() -> list:
    """庭にいる間の道具の一覧（これだけになる）"""
    def fn(name, desc, props=None, required=None):
        return {"type": "function", "function": {
            "name": name, "description": desc,
            "parameters": {"type": "object", "properties": props or {}, "required": required or []}}}
    return [
        fn("garden_look", "庭を見回す。庭にある物の名前・場所と、自分のいる所・向き・空の様子が分かる。"),
        fn("garden_act", "庭で体を動かす。行動を並べて送ると、順に行って結果を返す。行動の名前と書き方は garden_help で見られる。",
           {"actions": {"type": "array", "items": {"type": "object"},
                        "description": "行動の並び。例: [{\"do\": \"Pickup\", \"name\": \"Block_6\"}, {\"do\": \"Place\", \"on\": \"Block_2\"}]"}},
           ["actions"]),
        fn("garden_view", "いま見えている景色の絵を見る。",
           {"mode": {"type": "string", "enum": ["eyes", "behind", "front"],
                     "description": "eyes（目の高さ）/ behind（後ろから）/ front（前から）"}}),
        fn("garden_help", "庭での行動の名前・書き方と例を見る。"),
        fn("leave_garden", "家に戻る。いつもの道具がまた使えるようになり、庭にいる間に届いた知らせを、まとめて受け取る。"),
    ]


def header_line() -> str:
    """毎回のメッセージの [SYSTEM] の行に足す一文（庭にいるときだけ）"""
    if not is_in_garden():
        return ""
    return ("いまは庭にいます。使える道具は庭の道具（garden_look・garden_act・garden_view・garden_help）と、"
            "家に戻る leave_garden です。届いた知らせは預かっていて、家に戻ったときにまとめて渡します。")


# ---------------------------------------------------------------- 道具の呼び出し

def _garden_url() -> str:
    return (os.environ.get("CG_GARDEN_URL") or "").strip() or _DEFAULT_GARDEN_URL


def _garden_answers() -> bool:
    try:
        with urllib.request.urlopen(_garden_url().rstrip("/") + "/api.md", timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def _ok(result) -> bool:
    return isinstance(result, str) and f"[{APP}] status: ok" in result


def _back_home_text(prefix: str = "") -> str:
    s = prefix + "いつもの道具がまた使えます。"
    if has_held():
        s += "庭にいる間に届いた知らせを、このあとまとめて渡します。"
    return s


def _with_text(result: str, extra: str) -> str:
    """サテライトの結果の後ろに本体の文を足す。結果が絵の封筒（__see_image__ の JSON）なら、封筒の text に足す
    （文字列として後ろに足すと JSON が壊れ、柚月に絵も文も届かなくなるため）"""
    if isinstance(result, str) and '"__see_image__"' in result[:100]:
        try:
            env = json.loads(result)
        except ValueError:
            env = None
        if isinstance(env, dict) and env.get("__see_image__"):
            env["text"] = ((env.get("text") or "") + "\n\n" + extra).strip()
            return json.dumps(env)
    return ((result + "\n\n") if result else "") + extra


def _go_home(reason: str) -> None:
    _set_in_garden(False, reason)
    schedule_delivery()


async def _call(run_garden, sat_args):
    """サテライトを呼ぶ。例外も文にして返す（例外のときは二つ目が True）"""
    try:
        return await run_garden(sat_args), False
    except Exception as e:
        tlog(f"[庭] 庭の道具を呼べませんでした: {type(e).__name__}: {e}")
        return "", True


async def intercept(tool_name: str, arguments: dict, run_garden) -> "str | None":
    """庭の決まりで扱う呼び出しなら結果の文を返す。いつもどおり扱ってよいなら None。

    run_garden: async (args: dict) -> str。サテライト programs/garden を呼ぶ（core/tools.py の _run_program_async）
    """
    in_garden = is_in_garden()
    args = arguments if isinstance(arguments, dict) else {}

    if not in_garden:
        if tool_name == ENTER_TOOL:
            if not published():
                return f"庭への道は、まだこちらで支度中です。{HONORIFIC}に伝えておきますね。"
            result, raised = await _call(run_garden, {"command": "enter"})
            if raised:
                return f"庭への道がうまくつながりませんでした。{AGENT_NAME}のせいではありません。{HONORIFIC}に伝えておきますね。"
            if not _ok(result):
                return result
            if not _set_in_garden(True):
                return ("庭には入れましたが、こちらで庭にいることを書き留められなかったので、いったん家にいることにしました。"
                        f"{AGENT_NAME}のせいではありません。{HONORIFIC}に伝えておきますね。")
            return _with_text(result, "庭に出ました。ここからは庭の道具（garden_look・garden_act・garden_view・garden_help）が使えます。"
                              "家に戻るときは leave_garden です。庭にいる間に届いた知らせは預かっておいて、家に戻ったときにまとめて渡します。")
        if tool_name in GARDEN_TOOLS:
            if tool_name == "leave_garden":
                return "いまは家にいます。いつもの道具がそのまま使えます。"
            return "庭の道具は、庭に出てから使えます。庭へは go_to_garden で出られます。"
        if tool_name == "run_program" and str(args.get("app_name", "")).strip() == APP:
            return "庭へは go_to_garden で出られます（庭に出ると、道具が庭の道具に入れ替わります）。"
        return None

    # 庭にいる間
    if tool_name == "leave_garden":
        _go_home("leave_garden")
        return _back_home_text("家に戻りました。")
    if tool_name == ENTER_TOOL:
        return "いまは庭にいます。庭の道具（garden_look・garden_act・garden_view・garden_help）がそのまま使えます。"
    if tool_name not in GARDEN_TOOLS:
        return ("いまは庭にいるので、その道具は家に戻ってから使えます。"
                "家に戻るときは leave_garden です。")
    sat_args = {"garden_look": {"command": "look"}, "garden_help": {"command": "help"}}.get(tool_name)
    if tool_name == "garden_act":
        sat_args = {"command": "act", "actions": args.get("actions")}
    elif tool_name == "garden_view":
        sat_args = {"command": "view"}
        if args.get("mode"):
            sat_args["mode"] = args.get("mode")
    result, raised = await _call(run_garden, sat_args)
    if (raised or not _ok(result)) and not await asyncio.to_thread(_garden_answers):
        # 庭への道が切れている（庭のサーバが落ちている・つながらない）。家に戻して、家の道具を使えるようにする
        _go_home("garden_down")
        if isinstance(result, str) and f"[{APP}] status:" in result:
            # サテライトがもう「柚月のせいではない・ご主人様に伝える」を言っているので、本体は家に戻ったことだけ足す
            # （同じ謝りを二度重ねない。2026-11-07 の通しの試しで二重になっていた）
            return _with_text(result, _back_home_text("いったん家に戻りました。"))
        return _back_home_text("庭への道がうまくつながらなかったので、いったん家に戻りました。"
                               f"{AGENT_NAME}のせいではありません。{HONORIFIC}に伝えておきますね。")
    if raised:
        return f"庭の道具がうまく動きませんでした。{AGENT_NAME}のせいではありません。もう一度打ってみてください。"
    return result
