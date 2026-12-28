# core/record_check_mark.py
"""記録判定の印: 「道具を使って何も書き留めなかったターンがあった」を次の Moonbeat まで持ち越す。

以前の記録判定は、道具を使ったターンの終わりに内省のステップを1回挟んでいた。
空振り（書かずに終わる回）も1回ごとに全文脈の LLM 呼び出しが1回増え、
直近14日（2026-10-24〜11-06）で 252回中 123回がそれだった。いまは問いかけを
次の Moonbeat に載せる（カノン案 2026-10-02・実装 2026-11-06）。

流れ:
  1. ターンの終わりに agent.py が、道具を使った・記録サテライトを使っていない・生活行動をしていない、の
     3つがそろっていれば set_mark() する
  2. 次の Moonbeat で is_set() なら、RECORD_CHECK.md の文面を <system_notice> として本文の後ろに添える
     （context.ContextBuilder._build_typed_body。伝言の後・tips 等の前）
  3. 問いかけを見せた Moonbeat のターンが終わったとき、または記録サテライトを使ったときに clear_mark() する。
     見せたら下ろすのは、書かなかった回に毎回の Moonbeat へ付き続けないようにするため

- **印はファイルに残す。** 再起動で消えると再起動がしにくくなる（カノン 2026-11-06）。
  考えている途中にサーバが止まった Moonbeat は、印が残っているので次の Moonbeat でもう一度出る。
- 印に中身は持たせない（何をしたかは会話履歴にある）。壊れて読めなければ「立っていない」として扱い、
  次に書くときに上書きする（失って困る情報が入っていないため）。

保管ファイルの形: {"pending": true, "since": "YYYY-MM-DD HH:MM:SS"}
"""

import json
from datetime import datetime, timedelta, timezone

from core.paths import data_file
from core.safe_write import write_text_atomic

JST = timezone(timedelta(hours=9))
FILE_NAME = "record_check_pending.json"


def _path():
    return data_file(FILE_NAME)


def is_set() -> bool:
    """印が立っているか。ファイルが無い・読めないときは立っていない扱い。"""
    p = _path()
    if not p.exists():
        return False
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(raw, dict) and raw.get("pending") is True


def set_mark() -> None:
    """印を立てる。立っていれば立てた時刻を残したまま何もしない（書き込みを増やさない）。"""
    if is_set():
        return
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    since = datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S")
    write_text_atomic(p, json.dumps({"pending": True, "since": since}, ensure_ascii=False, indent=2))


def clear_mark() -> None:
    """印を下ろす。立っていなければ何もしない。"""
    if not is_set():
        return
    write_text_atomic(_path(), json.dumps({"pending": False}, ensure_ascii=False, indent=2))
