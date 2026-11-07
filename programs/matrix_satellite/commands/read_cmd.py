"""read: 届いたメッセージと、これまでのやり取りを読む"""
from _i18n import t

import session
import state as state_mod
from helpers import (CommandError, contact_view, fmt_iso, history_view, item_view,
                     resolve_contact, session_error_text)

DEFAULT_LIMIT = 20


def _limit(value):
    try:
        n = int(value)
    except (TypeError, ValueError):
        return DEFAULT_LIMIT
    return min(max(n, 1), 200)


def cmd_read(args):
    contacts = state_mod.load_config()["contacts"]
    if not contacts:
        return {"new": [], "note": t("mxsat_no_contacts"),
                "what_happens_next": t("mxsat_no_contacts_hint")}

    name = str(args.get("name") or "").strip()
    contact = None
    if name:
        contact = resolve_contact(name, contacts)
        if contact is None:
            raise CommandError(t("mxsat_err_unknown_contact", name=name),
                               hint=t("mxsat_err_unknown_contact_hint"),
                               example={"command": "read", "name": contacts[0]["name"]},
                               contacts=[c["name"] for c in contacts])
    limit = _limit(args.get("limit"))

    st = state_mod.load_state()
    note = None
    try:
        session.run(st, lambda client: session.cycle(client, st, contacts))
    except session.SessionError as e:
        # 最新を確かめられなくても、手元に届いている分は見せる（行き止まりにしない）
        session.record_error(st, e)
        msg, hint = session_error_text(e.kind)
        note = t("mxsat_read_offline_note", reason=msg, next=hint)

    targets = [contact] if contact else contacts
    uids = {c["user_id"] for c in targets}
    new = [i for i in st["inbox"] if i.get("user_id") in uids]
    # 柚月が自分で読んだ分は、scheduler から改めて知らせない
    st["inbox"] = [i for i in st["inbox"] if i.get("user_id") not in uids]
    state_mod.save_state(st)

    res = {}
    if contact:
        new_ids = {i.get("event_id") for i in new}
        # 控えは消さないが、認証の依頼（機械的な文面）は柚月に見せない。
        # 2026-09-13 18:30 の1行は、受け取り側で除外する前に控えに入ってしまったもの
        hist = [h for h in state_mod.read_history(contact["user_id"], 0)
                if h.get("event_id") not in new_ids
                and not str(h.get("kind") or "").startswith("m.key.verification.")][-limit:]
        res["with"] = contact["name"]
        if contact.get("about"):
            res["about"] = contact["about"]
        res["recent"] = [history_view(h, contact["name"]) for h in hist]
        if not hist and not new:
            res["recent_note"] = t("mxsat_read_no_history", name=contact["name"])

    res["new"] = [item_view(i) for i in new]
    if not new:
        res["nothing_new"] = t("mxsat_read_nothing_new")

    if contact:
        waiting = [o for o in st["outbox"] if o.get("user_id") == contact["user_id"]]
        if waiting:
            res["waiting_to_send"] = [{"queued_at": fmt_iso(o.get("queued_at")),
                                       "text": o.get("body")} for o in waiting]
            res["waiting_note"] = t("mxsat_waiting_note", name=contact["name"])
        res["how_to_send"] = {"command": "send", "name": contact["name"],
                              "message": t("mxsat_placeholder_message")}
    else:
        res["contacts"] = [contact_view(c, st) for c in contacts]
        res["how_to_read_one"] = {"command": "read", "name": contacts[0]["name"]}

    if note:
        res["note"] = note
    return res


COMMANDS = {
    "read": cmd_read,
}
