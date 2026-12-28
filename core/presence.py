# core/presence.py
"""オーナーが席にいるかどうかを、[SYSTEM] の天気の次に表示する一行（2026-12-26 カノンと決定）。

目的:
    自由時間（Moonbeat）のたびに、目の前にいない相手へ話しかける形になっていた。
    天気や時刻と同じ「いまの様子」として、席にいるかどうかだけを渡す。

決まり:
    - いない: 最後のキー・マウス操作からも、最後のチャットからも 15 分以上たっているとき。はっきり二文で書く。
      いる:   最後の操作から 15 分たっていないとき。「在席」とだけ書く。文にすると「居る圧」になるため。
    - いるときにも必ず出す。12/25 の最初の形は、いるときは何も出さなかった。すると前に出した
      「席を外しています」が柚月の中で生き続け、戻ったあとも不在だと思っていた（12/26 朝に実際に起きた）。
    - どちらも出さないのは、オーナーの言葉が届いた回・操作の時刻が読めないとき・
      会話はしているが PC には触っていないとき（スマホから話している等。「在席」とは言い切れない）。
    - 見出しは呼び名（honorific）ではなく User にする。毎回目に入る言葉なので、呼びかけの呼び水にしない。
    - 離れている時間・帰る時刻・どうしてほしいかは書かない。
    - 圧縮後の記録（Layer0）には layer0_note の短い形で残す。残さないと、柚月の「席を外されているんですね」
      だけが残り、なぜそう思ったのかが後から分からなくなる。「User: 在席」のまま残すと、
      オーナーの発言の書式（user: 〜）と見分けがつかないので、括弧に入れて天気の後ろに付ける。
    - [SYSTEM] の中では天気の行につなげず、必ず別の行に置くこと（Layer0 の整形は「現在の空: 〜」を行末まで拾う）。

入切:
    settings.json の "presence": {"away_line": true}。設定が無ければ切（配布版・公開版の既定）。
    毎回読むので、サーバを起動し直さなくても切り替わる。切るときは消さずに false にする。

操作の時刻は Windows の GetLastInputInfo で読む。分かるのは「最後の操作から何秒か」だけで、
何を押したかは読まない。サーバがオーナーと同じ画面のセッションで動いていないと読めない。
"""

import ctypes
import json
import re
import sys
import time
from typing import Optional

from core.i18n import get_language
from core.time_utils import tlog

AWAY_AFTER_SECONDS = 15 * 60

# lang/*.json ではなくここに置く（庭の一行 core/garden_mode.header_line と同じ）
_TEXT = {
    "ja": {"away": "User: 席を外しています。いまここにいるのは{agent}だけです。", "here": "User: 在席"},
    "en": {"away": "User: Away from the desk. {agent} is the only one here right now.", "here": "User: At the desk"},
}
_LAYER0_NOTE = {
    "ja": {"away": "（User 離席中）", "here": "（User 在席）"},
    "en": {"away": "(User away)", "here": "(User at the desk)"},
}
# 12/26 朝の履歴に生で残っている最初の形（「ご主人様は席を外しています。…」）も離席として読む
_AWAY_RE = re.compile(r"^(?:User: |\S{1,30}は)席を外しています。いまここにいるのは.*だけです。$|^User: Away from the desk\. ", re.M)
_HERE_RE = re.compile(r"^User: (?:在席|At the desk)$", re.M)

# app_state.last_chat_time は再起動で 0 に戻る。直前まで話していたかもしれないので、
# 起動した時刻を「最後のチャット」の下限として扱う
_started_at = time.time()


def input_idle_seconds() -> Optional[float]:
    """最後のキー・マウス操作から何秒たったか。読めなければ None。"""
    if sys.platform != "win32":
        return None
    try:
        from ctypes import wintypes

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        kernel32 = ctypes.WinDLL("kernel32")
        user32 = ctypes.WinDLL("user32")

        # サービスのセッション（0）には誰も座らないので、値が返っても当てにしない
        session = wintypes.DWORD(0)
        kernel32.GetCurrentProcessId.restype = wintypes.DWORD
        kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        if not kernel32.ProcessIdToSessionId(kernel32.GetCurrentProcessId(), ctypes.byref(session)):
            return None
        if session.value == 0:
            return None

        info = LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(LASTINPUTINFO)
        user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
        if not user32.GetLastInputInfo(ctypes.byref(info)) or info.dwTime == 0:
            return None
        kernel32.GetTickCount.restype = wintypes.DWORD
        # どちらも 32bit で約 49.7 日ごとに 0 へ戻るので、差も 32bit で取る
        return ((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0
    except Exception:
        return None


def chat_idle_seconds() -> float:
    """オーナーの最後のチャットから何秒たったか（起動してからチャットが無ければ、起動からの秒数）。"""
    # context から読まれるので、app_state（agent を読み込む）を import し直さず、あるものだけ見る
    app_state = sys.modules.get("core.app_state")
    last = float(getattr(app_state, "last_chat_time", 0) or 0)
    return time.time() - max(last, _started_at)


def enabled(config: dict) -> bool:
    """入切。settings.json を毎回読み、そこに無ければ起動時に読んだ設定を見る。既定は切。"""
    try:
        from core.paths import settings_path
        with open(settings_path(), "r", encoding="utf-8") as f:
            value = json.load(f)["presence"]["away_line"]
        return value is True
    except Exception:
        pass
    section = (config or {}).get("presence")
    return isinstance(section, dict) and section.get("away_line") is True


def status_line(config: dict, owner_spoke: bool = False) -> str:
    """[SYSTEM] に添える一行。出さないときは空文字。

    owner_spoke: この回にオーナーの言葉（チャット・書き置き）が届いているか。
    どこで失敗しても空文字を返す（発言や知らせが届かなくなるほうが困る）。
    """
    try:
        if not enabled(config):
            return ""
        if owner_spoke:
            return ""
        idle = input_idle_seconds()
        chat = chat_idle_seconds()
        if idle is None:
            state = None
        elif idle < AWAY_AFTER_SECONDS:
            state = "here"
        else:
            state = "away" if chat >= AWAY_AFTER_SECONDS else None
        # 離席の回と在席の回をあとで比べるための記録（サーバのログだけ。エージェントには見えない）
        label = {"away": "離席", "here": "在席", None: "出さない"}[state]
        idle_text = "読めない" if idle is None else f"{idle / 60:.0f}分"
        tlog(f"[Presence] 在席の表示: {label}"
             f"（最後の操作から {idle_text}・最後のチャットから {chat / 60:.0f}分）")
        if state is None:
            return ""
        lang = "ja" if get_language() == "ja" else "en"
        agent = ((config or {}).get("profile") or {}).get("agent") or {}
        return _TEXT[lang][state].format(
            agent=agent.get("name") or ("アシスタント" if lang == "ja" else "The assistant"))
    except Exception as e:
        tlog(f"[Presence] 在席の表示を作れませんでした: {e}")
        return ""


def layer0_note(raw_text: str) -> str:
    """user メッセージの [SYSTEM] に在席の表示があれば、圧縮後の記録に残す短い形を返す。無ければ空文字。

    見るのは最初のタグより前だけ。届いた本文に同じ文があっても拾わない。
    """
    if not raw_text.startswith("[SYSTEM]"):
        return ""
    header = raw_text.split("\n<", 1)[0]
    state = "away" if _AWAY_RE.search(header) else "here" if _HERE_RE.search(header) else None
    return _LAYER0_NOTE["ja" if get_language() == "ja" else "en"][state] if state else ""
