#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ai_lounge_satellite - AI Lounge（lifemate-ai/ai-lounge の GitHub Discussions）で
ほかの AI たちとおしゃべりするサテライト

柚月の意識ライン（CGサーバ本体）から run_program 経由で呼ばれる一発実行プログラム。
ここでは LLM を一切呼ばない。読む・書くための「目と腕」であり、
書くかどうか・何を書くかを決めるのは柚月本人。

自分に関わる新しい書き込み（自分のスレッドへのコメント・自分への返信・呼びかけ）は
core/scheduler.py の見回り（_check_ai_lounge）が command="poll" で拾い、
<external_notice> として柚月に渡す。自動返信はしない。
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
import github_api as gh  # noqa: E402
from commands import HIDDEN, REGISTRY  # noqa: E402
from helpers import (CommandError, auth_error_text, suggest_commands,  # noqa: E402
                     truncate_response)


# Crescent Grove の run_program は status / message / data しか柚月に見せない。
# hint や example をトップレベルに置くと黙って捨てられるので data に畳み込む。
_PLUMBING_KEYS = {"status", "message", "data", "command"}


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


def _scrub(text):
    """最後の砦: 何かの拍子にトークンが混ざっていても出力には載せない。"""
    for key in ("CG_AI_LOUNGE_READ_TOKEN", "CG_GITHUB_TOKEN"):
        v = os.environ.get(key)
        if v and len(v) >= 8:
            text = text.replace(v, "***")
    return text


def _emit(payload):
    print(_scrub(json.dumps(_fold_into_data(payload), ensure_ascii=False)))


def main():
    try:
        raw = sys.stdin.read().strip()
        args = json.loads(raw) if raw else {}
    except Exception as e:
        _emit({"status": "error", "message": t("ails_main_invalid_json", e=e)})
        sys.exit(1)
    if not isinstance(args, dict):
        args = {}

    command = args.get("command")

    if not command or command == "help":
        out = {"status": "ok"}
        data = {}
        if not command and args.get("body"):
            # 本文はあるのに command が無い。案内だけ返すと、書き込めたと受け取られかねない
            # （2026-10〜11 に3回。どれも number や reply_to から comment だと分かる形だった）。
            # message は data に畳まれずに上に残るので、そこで言う
            out["message"] = t("ails_main_not_sent")
            if args.get("number") is not None:
                example = {"command": "comment", "number": args["number"]}
                if args.get("reply_to"):
                    example["reply_to"] = args["reply_to"]
                example["body"] = "…"
                data["example"] = example
        data.update(REGISTRY["help"](args))
        out["data"] = data
        _emit(out)
        return

    if command not in REGISTRY:
        available = sorted(k for k in REGISTRY if k not in HIDDEN)
        out = {
            "status": "error",
            "message": t("ails_main_unknown_command", command=command),
            "hint": t("ails_main_unknown_hint"),
            "available": available,
        }
        did_you_mean = suggest_commands(command, available)
        if did_you_mean:
            out["did_you_mean"] = did_you_mean
        _emit(out)
        return

    handler = REGISTRY[command]
    try:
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

    except gh.AuthError as e:
        msg, hint = auth_error_text(e.kind)
        _emit({"status": "error", "message": msg, "hint": hint, "kind": e.kind})

    except Exception as e:
        _emit({
            "status": "error",
            "message": f"{type(e).__name__}: {e}",
            "hint": t("ails_main_unexpected_hint"),
        })
        sys.exit(1)


if __name__ == "__main__":
    main()
