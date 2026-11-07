"""help: 使い方と連絡先"""
from _i18n import t

import state as state_mod


def cmd_help(args):
    contacts = state_mod.load_config()["contacts"]
    first = contacts[0]["name"] if contacts else t("mxsat_placeholder_name")
    res = {"intro": t("mxsat_help_intro")}
    if contacts:
        res["contacts"] = [
            dict({"name": c["name"]}, **({"about": c["about"]} if c.get("about") else {}))
            for c in contacts
        ]
    else:
        res["contacts"] = []
        res["contacts_note"] = t("mxsat_no_contacts")
    res["commands"] = [
        {"command": "send", "desc": t("mxsat_help_cmd_send"),
         "example": {"command": "send", "name": first,
                     "message": t("mxsat_placeholder_message")}},
        {"command": "read", "desc": t("mxsat_help_cmd_read"),
         "example": {"command": "read"},
         "one_person_example": {"command": "read", "name": first}},
        {"command": "status", "desc": t("mxsat_help_cmd_status"),
         "example": {"command": "status"}},
    ]
    res["notes"] = [
        t("mxsat_help_note_arrival"),
        t("mxsat_help_note_yours"),
        t("mxsat_help_note_queue"),
        t("mxsat_help_note_private"),
    ]
    return res


COMMANDS = {
    "help": cmd_help,
}
