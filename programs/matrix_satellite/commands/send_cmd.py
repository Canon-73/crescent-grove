"""send: 連絡先の相手にメッセージを送る"""
from _i18n import t

import session
import state as state_mod
from helpers import CommandError, resolve_contact, session_error_text

# Matrix の1イベントは 65,536 バイトに収める決まり。日本語は JSON で1字6バイトになり、
# 暗号化で base64 分さらに膨らむので、字数で余裕を持って持つ。
MAX_MESSAGE_CHARS = 5000

# 送れなかったとき、道具側で預かって後で届ける種類の失敗
_QUEUE_ON = ("network", "server", "auth")

_QUEUED_TEXT = {
    "created": "mxsat_send_queued_created",
    "invited": "mxsat_send_queued_invited",
    "auth": "mxsat_send_queued_auth",
}


def _example(name):
    return {"command": "send", "name": name, "message": t("mxsat_placeholder_message")}


def cmd_send(args):
    contacts = state_mod.load_config()["contacts"]
    if not contacts:
        raise CommandError(t("mxsat_no_contacts"), hint=t("mxsat_no_contacts_hint"))
    first = contacts[0]["name"]
    names = [c["name"] for c in contacts]

    name = str(args.get("name") or "").strip()
    raw = args.get("message")
    message = raw if isinstance(raw, str) else ("" if raw is None else str(raw))

    if not name:
        raise CommandError(t("mxsat_send_need_name"), hint=t("mxsat_send_need_name_hint"),
                           example=_example(first), contacts=names)
    contact = resolve_contact(name, contacts)
    if contact is None:
        raise CommandError(t("mxsat_err_unknown_contact", name=name),
                           hint=t("mxsat_err_unknown_contact_hint"),
                           example=_example(first), contacts=names)
    if not message.strip():
        raise CommandError(t("mxsat_send_need_message"), example=_example(contact["name"]))
    if len(message) > MAX_MESSAGE_CHARS:
        raise CommandError(t("mxsat_send_split", n=len(message), size=MAX_MESSAGE_CHARS),
                           hint=t("mxsat_send_split_hint"), example=_example(contact["name"]))

    st = state_mod.load_state()
    box = {}

    async def work(client):
        await session.cycle(client, st, contacts)
        room_id, room_state = await session.ensure_room(client, st, contact)
        if room_state == "joined":
            ok, info = await session.send_text(client, room_id, message)
            if ok:
                session.record_sent(st, contact, room_id, info, message)
                box["sent"] = True
                return
            box["send_error"] = info
            reason = "network"
        else:
            reason = room_state
        session.queue(st, contact, message, reason=reason, error=box.get("send_error"))
        box["queued"] = reason

    try:
        session.run(st, work)
    except session.SessionError as e:
        session.record_error(st, e)
        if not box.get("sent") and not box.get("queued"):
            if e.kind not in _QUEUE_ON:
                # 端末の準備そのものが整っていない。預かっても届く当てが無いので正直に返す
                state_mod.save_state(st)
                msg, hint = session_error_text(e.kind)
                raise CommandError(msg, hint=hint)
            session.queue(st, contact, message, reason=e.kind)
            box["queued"] = e.kind

    state_mod.save_state(st)

    res = {"to": contact["name"]}
    if box.get("sent"):
        res["result"] = t("mxsat_send_sent", name=contact["name"])
    else:
        key = _QUEUED_TEXT.get(box.get("queued"), "mxsat_send_queued_later")
        res["result"] = t(key, name=contact["name"])
    unread = sum(1 for i in st["inbox"] if i.get("user_id") == contact["user_id"])
    if unread:
        res["unread_from_them"] = unread
        res["read_hint"] = t("mxsat_send_unread_hint", name=contact["name"], n=unread)
        res["read_example"] = {"command": "read", "name": contact["name"]}
    return res


COMMANDS = {
    "send": cmd_send,
}
