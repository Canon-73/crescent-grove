# core/away_messages.py
"""伝言: ご主人様が書き置きし、次の Moonbeat に載せて柚月へ渡す文章の保管と受け渡し。

流れ:
  1. ダッシュボードの「伝言」から add() で data/away_messages.json の pending に置く
  2. 次の Moonbeat（core/startup.py の moonbeat 分岐）で begin_delivery() し、pending を
     「渡し中（delivering）」へ移す。attach_block() でパルス本文の直後に <user_message> として差し込む
  3. 処理後に was_delivered() で柚月の会話履歴に載ったかを確かめる。載っていれば会話履歴を
     ディスクへ保存でき次第 finish_delivery(delivered=True)（保存できなければ渡し中のまま残す）。載っていなければ
     finish_delivery(delivered=False) で pending の先頭へ戻し、次の Moonbeat で渡す

設計の要点:
- **睡眠中かどうかはここで見ない。** Moonbeat は睡眠中スキップされるので、夜に書いた伝言は
  起床後の最初の Moonbeat に自然に載る。起きている時に書けば次の Moonbeat に載るだけ。
- **<moonbeat_instruction> の内側に入れない。** Layer0 圧縮で Moonbeat 本文は "moonbeat" の一語に
  潰されるため、内側に入れると伝言が柚月の記憶から消え、返事だけが残る。
  <user_message> なら Layer0 後も "user: 〜" として残る（agent._format_user_for_layer0）。
  本文タグの外へ出すのは context.ContextBuilder._extract_moonbeat_note（moonbeat のときだけ）。
- **取り出した時点では消さない。** 柚月の会話履歴がディスクに書かれるのは応答が返った後なので、
  取り出した瞬間に消すと、柚月が考えている最中にサーバを止めたとき伝言がどこにも残らない。
  取り出した分は「渡し中」として保管ファイルに残し、確定は履歴を保存してから行う。
  確定できずに残った「渡し中」（サーバ停止など）は、次の begin_delivery() が柚月の履歴を見て
  「載っていれば渡し済み／無ければ pending に戻して渡し直す」を決める。
- 停止ボタンや画像ターンのエラーでターンが巻き戻った分も pending に戻り、次の Moonbeat で渡す。
- 柚月に見せる前置きは事実（誰が・いつ書いたか）だけ。返事を促す言葉は書かない。
- **「[伝言] …書き置きしていきました」が付くのは寝起きに届くときだけ**（カノン決定 2026-10-23）。
  眠っている間（または眠る前）に書かれ、起きて最初の Moonbeat で渡るものが「伝言」。
  起きている間に書いたもの（柚月の問いかけへの返事など）は、書いた時刻だけを添えて渡す
  （チャットで返すとそこから新しいターンが生まれるので、次の Moonbeat に並べて返すための使い方）。
  寝起きかどうかは、core/startup.py の Moonbeat が眠り（sleep / nap）の終わりを見つけた時点で
  mark_waking_notes() を呼び、そのとき待っている伝言（と渡し中のもの）に "note": True を書き込んで決める。
  印は伝言そのものに付けて保管ファイルに残すので、寝起きの回に渡せず渡し直しになっても、
  サーバを再起動しても消えない（Codex 指摘・2026-10-23）。境界は予定の起床時刻ではなく
  「眠りの終わりを見つけた時刻」。それまでに書かれたものは柚月から見て眠っている間の書き置き。

保管ファイルの形:
  {"pending": [{"id", "text", "written_at", "note"?}, ...],
   "delivering": null | {"id", "started_at", "entries": [...], "block": "<user_message>..."}}
"""

from core.safe_write import write_text_atomic
import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone

from core.i18n import t
from core.paths import data_file

JST = timezone(timedelta(hours=9))
FILE_NAME = "away_messages.json"

# パルス本文の後ろに付く付加ブロック（scheduler._build_pulse_message が連結する）。
# 伝言はこれらより前、パルス本文の直後に差し込む（context 側はこの並びを前提に伝言を見分ける）。
_APPENDIX_START_RE = re.compile(r'\n*<(?:flashback|note_fragment|picture_memory|tips)>')
_BLOCK_RE = re.compile(r'<user_message>\s*(.*?)\s*</user_message>', re.DOTALL)


class AwayMessagesUnreadable(Exception):
    """保管ファイルが読めない。上書きすると伝言が消えるので、書き込みも止める。"""


def _path():
    return data_file(FILE_NAME)


def _valid_entries(items) -> list:
    return [e for e in items if isinstance(e, dict) and e.get("id") and e.get("text")]


def _read() -> dict:
    """保管ファイルを読む。無ければ空。壊れていれば例外（上書きしない）。"""
    p = _path()
    if not p.exists():
        return {"pending": [], "delivering": None}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise AwayMessagesUnreadable(f"{p}: {e}") from e
    if isinstance(raw, list):
        # 最初の実装の形（待っている伝言だけのリスト）。まだ世に出ていないが、読めるようにしておく
        return {"pending": _valid_entries(raw), "delivering": None}
    if not isinstance(raw, dict):
        raise AwayMessagesUnreadable(f"{p}: 想定していない形です")
    pending = raw.get("pending") or []
    delivering = raw.get("delivering")
    delivering_ok = delivering is None or (
        isinstance(delivering, dict)
        and isinstance(delivering.get("entries"), list)
        and isinstance(delivering.get("block"), str))
    if not isinstance(pending, list) or not delivering_ok:
        raise AwayMessagesUnreadable(f"{p}: 想定していない形です")
    return {"pending": _valid_entries(pending), "delivering": delivering}


def _write(state: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(p, json.dumps(state, ensure_ascii=False, indent=2))


def load() -> list:
    """画面に出す一覧。渡し中のものを先に "delivering": True を付けて並べ、続けて待っている伝言を書いた順に。"""
    state = _read()
    out = []
    if state["delivering"]:
        out += [dict(e, delivering=True) for e in _valid_entries(state["delivering"]["entries"])]
    out += state["pending"]
    return out


def _spill_if_oversized(body: str) -> str:
    """8万字（core/context.py INCOMING_BODY_MAX_CHARS）を超える伝言は、預かる時点で中身を
    workspace/received/ に保存し、伝言としては置き場所と開き方の文を預かる（2026-09-19）。

    発言を組み立てる側で中身を差し替えると、was_delivered が「預かった伝言のブロックが
    発言に入っているか」で確かめているため、渡ったと分からず Moonbeat のたびに送り直しになる。
    預かる時点で差し替えれば、預かったものと渡すものが一致する。
    保存できなければそのまま預かる（届かなくなるのを避ける。窓を超えれば送信口の関所が止める）。
    """
    try:
        from core.context import INCOMING_BODY_MAX_CHARS, save_received_text
        if len(body) <= INCOMING_BODY_MAX_CHARS:
            return body
        from core.paths import resolve_workspace
        from core.i18n import t
        saved = save_received_text(body, "away_message.txt", str(resolve_workspace()), 1)
        if not saved:
            return body
        lines = body.count("\n") + 1
        return t("ctx_incoming_body_saved", path=saved, chars=f"{len(body):,}", lines=f"{lines:,}")
    except Exception:
        return body


def add(text: str) -> dict:
    """伝言を1件置く。前後の空白だけ落とし、中の改行はそのまま残す。空なら ValueError。"""
    body = (text or "").strip()
    if not body:
        raise ValueError("empty")
    body = _spill_if_oversized(body)
    state = _read()
    entry = {
        "id": uuid.uuid4().hex[:12],
        "text": body,
        "written_at": datetime.now(JST).isoformat(timespec="seconds"),
    }
    state["pending"].append(entry)
    _write(state)
    return entry


def remove(entry_id: str) -> bool:
    """まだ渡していない伝言を取り消す。渡し中のもの・見つからないものは False。"""
    state = _read()
    kept = [e for e in state["pending"] if e.get("id") != entry_id]
    if len(kept) == len(state["pending"]):
        return False
    state["pending"] = kept
    _write(state)
    return True


def _merge_back(entries: list, pending: list) -> list:
    """渡せなかった伝言を pending の先頭（書いた順）に戻す。同じ id は二重にしない。"""
    ids = {e.get("id") for e in pending}
    return [e for e in _valid_entries(entries) if e.get("id") not in ids] + pending


def begin_delivery(history: list, get_text, save_history):
    """待っている伝言をまとめて「渡し中」にして返す。

    前回確定できなかった「渡し中」が残っていれば、先に柚月の会話履歴（history 全体）を見て片付ける。
    履歴に載っていた場合も、save_history() で会話履歴をディスクへ書けたときだけ渡し済みにする
    （メモリ上の履歴にしか無いまま消すと、その後の停止で伝言がどこにも残らない）。

    Args:
        save_history: 柚月の会話履歴を保存し、保存できたら True を返す関数

    Returns:
        (delivery, recovered)
        delivery: {"id", "started_at", "entries", "block"}。渡すものが無ければ None
        recovered: 前回の「渡し中」の扱い。None（無かった）/ "delivered"（履歴に載っていたので渡し済みにした）/
                   "returned"（載っていなかったので今回の分に含めて渡し直す）/
                   "unsaved"（履歴に載っていたが保存できなかった。渡し中のまま残し、この回は何も載せない）
    """
    state = _read()
    recovered = None
    stale = state["delivering"]
    if stale:
        if was_delivered(history, stale["block"], get_text, max_user_messages=None):
            if not save_history():
                return None, "unsaved"
            recovered = "delivered"
        else:
            state["pending"] = _merge_back(stale["entries"], state["pending"])
            recovered = "returned"
        state["delivering"] = None
    if not state["pending"]:
        if recovered:
            _write(state)
        return None, recovered
    entries = state["pending"]
    delivery = {
        "id": uuid.uuid4().hex[:12],
        "started_at": datetime.now(JST).isoformat(timespec="seconds"),
        "entries": entries,
        "block": format_block(entries),
    }
    state["pending"] = []
    state["delivering"] = delivery
    _write(state)
    return delivery, recovered


def finish_delivery(delivery: dict, delivered: bool) -> None:
    """「渡し中」を確定する。delivered=False なら pending の先頭へ戻す。

    保管ファイルの渡し中が別のもの（または無い）なら何もしない（二重に確定しない）。
    """
    state = _read()
    cur = state["delivering"]
    if not cur or cur.get("id") != delivery.get("id"):
        return
    if not delivered:
        state["pending"] = _merge_back(cur["entries"], state["pending"])
    state["delivering"] = None
    _write(state)


def _when(entry: dict) -> str:
    try:
        dt = datetime.fromisoformat(entry["written_at"])
    except (KeyError, TypeError, ValueError):
        return ""
    return t("away_message_when", month=dt.month, day=dt.day, time=dt.strftime("%H:%M"))


def mark_waking_notes() -> int:
    """眠りの終わりを見つけたときに呼ぶ。いま待っている伝言と渡し中の伝言に "note": True を付ける。

    ここまでに書かれた伝言は、柚月から見れば眠っている間（か眠る前）の書き置きで、起きて最初の
    Moonbeat に届く。印は保管ファイルに残すので、その回に渡せず渡し直しになっても失われない。
    渡し中のブロック（block）は作り直さない（was_delivered が一字一句の一致で確かめているため）。
    印を付けた件数を返す。保管ファイルが読めなければ例外（呼び出し側でログに残す）。
    """
    state = _read()
    n = 0
    for e in state["pending"]:
        if not e.get("note"):
            e["note"] = True
            n += 1
    if state["delivering"]:
        for e in state["delivering"].get("entries") or []:
            if isinstance(e, dict) and not e.get("note"):
                e["note"] = True
                n += 1
    if n:
        _write(state)
    return n


def format_block(entries: list) -> str:
    """柚月に渡す <user_message> ブロック。前置きは「誰が・いつ書いたか」だけ。

    寝起きに届く伝言（"note": True・mark_waking_notes が付ける）は
    「[伝言] ご主人様が◯時に書き置きしていきました。」、それ以外（起きている間に書いた返事など）は
    「ご主人様（◯時）」だけにする。
    """
    parts = []
    for e in entries:
        key = "away_message_header" if e.get("note") else "away_message_reply_header"
        parts.append(t(key, when=_when(e)) + "\n" + e["text"])
    return "<user_message>\n" + "\n\n".join(parts) + "\n</user_message>"


def attach_block(pulse: str, block: str) -> str:
    """パルス本文の直後（フラッシュバック等の付加ブロックより前）に伝言ブロックを差し込む。

    Raw ログ（logs/full）はこの文字列をそのまま記録するので、先頭は "[Moonbeat]" のまま保つ
    （ログビューアや scripts/restore_layer0_verbatim.py が先頭で Moonbeat を見分けている）。
    """
    m = _APPENDIX_START_RE.search(pulse)
    if m:
        return pulse[:m.start()] + "\n\n" + block + pulse[m.start():]
    return pulse + "\n\n" + block


def block_text(block: str) -> str:
    """ブロックの中身（画面の吹き出し用・Layer0 後の形との照合用）。"""
    m = _BLOCK_RE.search(block)
    return m.group(1) if m else block


def was_delivered(history: list, block: str, get_text, max_user_messages=20) -> bool:
    """柚月の会話履歴に、この伝言ブロックが載っているか。

    生のまま（一字一句同じブロック）か、Layer0 圧縮後の形（"user: " + 中身）のどちらかで探す。
    max_user_messages は末尾からさかのぼる user ロールの件数（ツールを多用した長いターンでも
    ターン先頭に届くよう user ロールだけで数える）。None なら履歴全体を見る。
    """
    layer0_form = "user: " + block_text(block).strip()
    seen = 0
    for msg in reversed(history):
        if msg.get("role") != "user":
            continue
        seen += 1
        try:
            text = get_text(msg.get("content", ""))
        except Exception:
            text = ""
        if block in text or layer0_form in text:
            return True
        if max_user_messages is not None and seen >= max_user_messages:
            break
    return False
