"""status: 連絡先ごとの様子（通信しない）"""
from _i18n import t

import session
import state as state_mod
from helpers import contact_view, fmt_iso, session_error_text


def cmd_status(args):
    contacts = state_mod.load_config()["contacts"]
    st = state_mod.load_state()
    res = {"me": (st["account"] or {}).get("user_id") or None}
    try:
        session.check_ready(st)
        res["ready"] = True
    except session.SessionError as e:
        res["ready"] = False
        msg, hint = session_error_text(e.kind)
        res["not_ready"] = msg
        res["what_happens_next"] = hint

    if contacts:
        res["contacts"] = [contact_view(c, st) for c in contacts]
    else:
        res["contacts"] = []
        res["contacts_note"] = t("mxsat_no_contacts")

    res["last_checked"] = fmt_iso(st.get("last_sync_ok")) or t("mxsat_status_not_checked_yet")
    res["arrival_note"] = t("mxsat_help_note_arrival")
    first = contacts[0]["name"] if contacts else t("mxsat_placeholder_name")
    res["examples"] = [
        {"command": "read", "name": first},
        {"command": "send", "name": first, "message": t("mxsat_placeholder_message")},
    ]
    return res


COMMANDS = {
    "status": cmd_status,
}
