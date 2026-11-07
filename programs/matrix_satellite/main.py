#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
matrix_satellite - Matrix で連絡先の相手とメッセージをやり取りするサテライト

柚月の意識ライン（CGサーバ本体）から run_program 経由で呼ばれる一発実行プログラム。
ここでは LLM を一切呼ばない。読む・送るための「目と腕」であり、
返すかどうか・いつ・何を返すかを決めるのは柚月本人。

相手から届いたものは core/scheduler.py の見回り（_check_matrix_inbox）が
command="poll" で拾い、<external_notice> として柚月に渡す。自動返信はしない。
"""
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

# cp932 コンソールから直接叩かれても日本語出力で落ちないようにする
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from _i18n import t  # noqa: E402
from commands import HIDDEN, REGISTRY  # noqa: E402
from commands.help_cmd import cmd_help  # noqa: E402
from helpers import (CommandError, session_error_text, suggest_commands,  # noqa: E402
                     truncate_response)
import creds  # noqa: E402
import session  # noqa: E402
import state  # noqa: E402


# Crescent Grove の run_program は status / message / data しか柚月に見せない。
# hint や example をトップレベルに置くと黙って捨てられるので data に畳み込む。
_PLUMBING_KEYS = {"status", "message", "data", "command"}

# ロックを待つ秒数。scheduler の poll は待たずに次回へ回す
LOCK_WAIT = {"poll": 5, "ack": 20}
DEFAULT_LOCK_WAIT = 30


def _fold_into_data(payload):
    extra = {k: payload.pop(k) for k in list(payload) if k not in _PLUMBING_KEYS}
    if not extra:
        return payload
    data = payload.get("data")
    if isinstance(data, dict):
        for k, v in extra.items():
            data.setdefault(k, v)
    elif data is None:
        payload["data"] = extra
    else:
        payload["data"] = {"_detail": extra, "result": data}
    return payload


def _emit(payload):
    text = json.dumps(_fold_into_data(payload), ensure_ascii=False)
    # 最後の砦: 何かの拍子にトークンが混ざっていても出力には載せない
    print(creds.scrub(text))


def main():
    try:
        raw = sys.stdin.read().strip()
        args = json.loads(raw) if raw else {}
    except Exception as e:
        _emit({"status": "error", "message": t("mxsat_main_invalid_json", e=e)})
        sys.exit(1)
    if not isinstance(args, dict):
        args = {}

    command = args.get("command")

    if not command or command == "help":
        _emit({"status": "ok", "data": cmd_help(args)})
        return

    if command not in REGISTRY:
        available = sorted(k for k in REGISTRY if k not in HIDDEN)
        out = {
            "status": "error",
            "message": t("mxsat_main_unknown_command", command=command),
            "hint": t("mxsat_main_unknown_hint"),
            "available": available,
        }
        did_you_mean = suggest_commands(command, available)
        if did_you_mean:
            out["did_you_mean"] = did_you_mean
        _emit(out)
        return

    handler = REGISTRY[command]

    try:
        with state.matrix_lock(timeout=LOCK_WAIT.get(command, DEFAULT_LOCK_WAIT)):
            result = handler(args)
        if command not in HIDDEN:
            result = truncate_response(result)
        _emit({"status": "ok", "command": command, "data": result})

    except CommandError as e:
        out = {"status": "error", "message": e.message}
        if e.hint:
            out["hint"] = e.hint
        if e.example:
            out["example"] = e.example
        out.update(e.extra)
        _emit(out)

    except state.LockBusy:
        _emit({
            "status": "error",
            "message": t("mxsat_lock_busy"),
            "hint": t("mxsat_lock_busy_hint"),
        })

    except session.SessionError as e:
        msg, hint = session_error_text(e.kind)
        _emit({"status": "error", "message": msg, "hint": hint})

    except Exception as e:
        _emit({
            "status": "error",
            "message": f"{type(e).__name__}: {e}",
            "hint": t("mxsat_main_unexpected_hint"),
        })
        sys.exit(1)


if __name__ == "__main__":
    main()
