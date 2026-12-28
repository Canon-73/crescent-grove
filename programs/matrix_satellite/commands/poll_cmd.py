"""
poll / ack: core/scheduler.py の見回り専用（柚月の help には出さない）

poll … Matrix を見に行き、まだ柚月に届けていないメッセージと、その知らせの本文を返す
ack  … 知らせが柚月に渡った event_id を受信箱から外す

柚月に渡ったと確かめてから外す（ack）ので、受け渡しが失敗しても次の見回りでまた届く。
知らせの文面はここで作る（サーバを再起動しなくても文言を直せるように）。
通信の失敗は data.error に入れて返すだけで、柚月には見せない（scheduler がログに残す）。
"""
import session
import state as state_mod
from helpers import build_notice, previous_incoming_ts

HIDDEN = {"poll", "ack"}


def cmd_poll(args):
    cfg = state_mod.load_config()
    contacts = cfg["contacts"]
    st = state_mod.load_state()
    res = {"poll_interval_min": cfg["poll_interval_min"], "new": [], "sent_from_queue": 0}
    if cfg["problems"]:
        res["config_problems"] = cfg["problems"]
    if not (st["account"] or {}).get("device_id"):
        res["skipped"] = "not_setup"
        return res
    if not contacts:
        res["skipped"] = "no_contacts"
        return res

    box = {}

    async def work(client):
        _new, sent = await session.cycle(client, st, contacts)
        box["sent"] = sent

    try:
        session.run(st, work)
    except session.SessionError as e:
        session.record_error(st, e)
        res["error"] = e.kind
        res["detail"] = e.detail
    state_mod.save_state(st)

    res["sent_from_queue"] = len(box.get("sent") or [])
    res["diag"] = {
        "outbox": len(st["outbox"]),
        "pending_decrypt": len(st["pending_decrypt"]),
        "undecryptable": len(st["undecryptable"]),
        "ignored_invites": len(st["ignored_invites"]),
        "gaps": len(st["gaps"]),
    }
    errors = [o["last_error"] for o in st["outbox"] if o.get("last_error")]
    if errors:
        # 預かった送信が届かない理由（scheduler が変化した時だけログに残す）
        res["diag"]["outbox_errors"] = errors[-3:]

    if cfg["hold_notices"]:
        # カノンが柚月に話す前など、知らせだけ止めている。受け取った分は受信箱に残り、
        # config.json の hold_notices を外すと、次の見回りでまとめて届く
        res["held"] = len(st["inbox"])
        return res

    # 今回拾った分だけでなく、send / read の同期で先に拾われていた未配達分も一緒に届ける
    items = list(st["inbox"])
    res["new"] = [{"event_id": i.get("event_id"), "from": i.get("from")} for i in items]
    if items:
        # 相手ごとに「前に届いたのはいつか」を控えから引いて、知らせに1行添える
        prev_in = {}
        for uid in {i.get("user_id") for i in items if i.get("user_id")}:
            mine = [i for i in items if i.get("user_id") == uid]
            try:
                ts = previous_incoming_ts(state_mod.read_history(uid, 0), mine)
            except Exception:
                ts = None  # 控えが読めなくても知らせ自体は届ける
            if ts is not None:
                prev_in[uid] = ts
        res["notice_text"] = build_notice(items, prev_in)
    return res


def cmd_ack(args):
    ids = args.get("event_ids")
    if isinstance(ids, str):
        ids = [s.strip() for s in ids.split(",") if s.strip()]
    if not isinstance(ids, list):
        ids = []
    wanted = {str(i) for i in ids}
    st = state_mod.load_state()
    before = len(st["inbox"])
    st["inbox"] = [i for i in st["inbox"] if i.get("event_id") not in wanted]
    removed = before - len(st["inbox"])
    if removed:
        state_mod.save_state(st)
    return {"acked": removed}


COMMANDS = {
    "poll": cmd_poll,
    "ack": cmd_ack,
}
