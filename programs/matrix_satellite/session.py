# -*- coding: utf-8 -*-
"""
matrix-nio を使う部分（通信と暗号）をここに閉じ込める。

このサテライトはコマンドごとに起動して終わる。それでも Matrix から見て
**いつも同じ1台の端末**であり続けるための決まり:

- ログインはここではしない。setup_login.py がカノンの手で1回だけ行い、
  device_id とアクセストークンを .env に残す
- 毎回 restore_login で「同じ device_id・同じ鍵の保管庫」を読み込んで続きから動く
- 保管庫が無い／.env と state の device_id が食い違うときは**動かない**。
  そのまま動くと nio が同じ device_id で新しい鍵を作り、相手からは
  「同じ端末なのに身元が変わった」ように見えて暗号のやり取りが噛み合わなくなる
- 同期位置（next_batch）は nio の保管庫ではなく state.json に持つ
  （store_sync_tokens=False）。受信箱と同じ保存で進めるので、
  「位置だけ進んで受信箱が保存されない」隙間ができない

nio は既定だと通信失敗を**無限に再試行する**（max_timeouts / max_limit_exceeded が None）。
一発実行でそれをやると柚月の呼び出しが固まるので、回数を絞り、全体にも時間の枠をかける。

LLM は一切呼ばない。読む・送るための「目と腕」で、何を言うかは柚月が決める。
"""
import asyncio
import os
import re
import time
import uuid

import creds as creds_mod
import state as state_mod
from helpers import now_iso

try:
    import aiohttp
    from nio import (AsyncClient, AsyncClientConfig, JoinResponse, JoinedRoomsResponse,
                     MegolmEvent, RoomCreateResponse, RoomInviteResponse, RoomMessage,
                     RoomPreset, RoomSendResponse, RoomVisibility, SyncError)
    from nio.crypto import ENCRYPTION_ENABLED
    from nio.exceptions import EncryptionError
    from nio.store import SqliteStore
    NIO_READY = bool(ENCRYPTION_ENABLED)
    NETWORK_ERRORS = (asyncio.TimeoutError, TimeoutError, OSError, aiohttp.ClientError)
except Exception:  # 未導入・暗号部品の欠落
    NIO_READY = False
    NETWORK_ERRORS = (asyncio.TimeoutError, TimeoutError, OSError)


# 1回のコマンドで通信に使ってよい時間（manifest の timeout 120 秒に、ロック待ち30秒を足して収まる）
NETWORK_BUDGET_SEC = 80

SYNC_FILTER = {
    "presence": {"not_types": ["*"]},
    "account_data": {"not_types": ["*"]},
    "room": {
        "ephemeral": {"not_types": ["*"]},
        "account_data": {"not_types": ["*"]},
        # 見に行けない間（柚月の睡眠中など）に溜まった分も1回で拾えるように広めに取る
        "timeline": {"limit": 100},
    },
}

# 柚月から作る部屋は最初から暗号化する
ENCRYPTION_STATE = {
    "type": "m.room.encryption",
    "state_key": "",
    "content": {"algorithm": "m.megolm.v1.aes-sha2"},
}

# 鍵が届かないまま待つ期間。過ぎたら undecryptable としてカノン向けに記録する
DECRYPT_WAIT_SEC = 14 * 86400

# 1通あたり state と控えに持つ本文の長さ
BODY_KEEP = 20000


class SessionError(Exception):
    """
    柚月の操作では直せない種類の失敗。kind で文言を引き分ける（helpers.session_error_text）。

    kind: no_nio / not_setup / no_creds / device_mismatch / store_missing /
          auth / network / server
    detail はカノン向けの手がかり。トークンは絶対に入れない。
    """

    def __init__(self, kind, detail=""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind
        self.detail = str(detail)[:300]


def record_error(st, e):
    st["last_error"] = {"at": now_iso(), "kind": e.kind, "detail": e.detail}


# ------------------------------------------------------------------ 接続

def store_file_name(user_id, device_id):
    """
    鍵の保管庫のファイル名。

    nio の既定は "{user_id}_{device_id}.db" だが、Matrix の ID には ":" が入る。
    Windows で ":" を含む名前を開くと、普通のファイルではなく NTFS の代替データストリーム
    （"@yuzuki_cg" というファイルに付いた隠れた領域）になり、ファイルの置き換えは
    WinError 87 で拒否され、バックアップにも持ち越されない
    （2026-09-13、柚月の最初の送信がこれで止まった）。記号を "_" にして普通のファイルにする。
    """
    return re.sub(r"[^A-Za-z0-9._-]", "_", f"{user_id}_{device_id}") + ".db"


def store_file_path(user_id, device_id):
    return os.path.join(state_mod.store_dir(), store_file_name(user_id, device_id))


def client_config(user_id=None, device_id=None):
    kw = dict(
        encryption_enabled=True,
        store_sync_tokens=False,
        max_limit_exceeded=2,
        max_timeouts=2,
        request_timeout=30,
        # 端末の信頼状態（確認済み・無視など）もデータベースの中に持つ。
        # 既定の DefaultStore はこれを ID 入りの名前の別ファイルへ置き換え書きするので、
        # 上と同じ理由で Windows では送信の途中で落ちる
        store=SqliteStore,
    )
    if user_id and device_id:
        kw["store_name"] = store_file_name(user_id, device_id)
    return AsyncClientConfig(**kw)


def make_client(homeserver, user_id, device_id=None):
    """
    AsyncClient を作る唯一の場所。テストはここを差し替える。

    device_id が決まる前（setup_login.py のログイン時）は保管庫を開かない
    （store_path="" だと nio は保管庫を作らない）。保管庫のファイル名に device_id が要るので、
    ログインの後で device_id を付けて作り直してから開く。
    """
    if not device_id:
        return AsyncClient(homeserver, user_id, store_path="", config=client_config())
    os.makedirs(state_mod.store_dir(), exist_ok=True)
    return AsyncClient(homeserver, user_id, device_id=device_id,
                       store_path=state_mod.store_dir(),
                       config=client_config(user_id, device_id))


def check_ready(st):
    """通信せずに分かる準備状態を確かめる。整っていれば接続情報を返し、欠けていれば SessionError。"""
    if not NIO_READY:
        raise SessionError("no_nio")
    acct = st.get("account") or {}
    user_id, device_id = acct.get("user_id"), acct.get("device_id")
    if not user_id or not device_id:
        raise SessionError("not_setup")
    vals = creds_mod.load()
    miss = creds_mod.missing(vals)
    if miss:
        raise SessionError("no_creds", ",".join(miss))
    if vals[creds_mod.USER] != user_id or vals[creds_mod.DEVICE] != device_id:
        raise SessionError("device_mismatch",
                           f".env={vals[creds_mod.DEVICE]} state={device_id}")
    if not os.path.exists(store_file_path(user_id, device_id)):
        raise SessionError("store_missing")
    return vals


def open_client(st):
    vals = check_ready(st)
    client = make_client(vals[creds_mod.HOMESERVER], vals[creds_mod.USER], vals[creds_mod.DEVICE])
    client.restore_login(vals[creds_mod.USER], vals[creds_mod.DEVICE], vals[creds_mod.TOKEN])
    if getattr(client, "olm", None) is None:
        raise SessionError("store_missing", "olm not loaded")
    return client


def run(st, fn):
    """open → fn(client) → close を1本の asyncio.run で行い、全体に時間の枠をかける。"""
    async def _main():
        client = open_client(st)
        try:
            return await asyncio.wait_for(fn(client), NETWORK_BUDGET_SEC)
        except asyncio.TimeoutError:
            raise SessionError("network", "timeout")
        except NETWORK_ERRORS as e:
            raise SessionError("network", type(e).__name__)
        finally:
            try:
                await client.close()
            except Exception:
                pass
    return asyncio.run(_main())


def classify_error(resp):
    code = getattr(resp, "status_code", None) or ""
    tr = getattr(resp, "transport_response", None)
    http = getattr(tr, "status", None)
    if code in ("M_UNKNOWN_TOKEN", "M_MISSING_TOKEN") or http == 401:
        return SessionError("auth", code or http)
    if code == "M_LIMIT_EXCEEDED" or http == 429:
        return SessionError("network", "busy")
    if isinstance(http, int) and http >= 500:
        return SessionError("network", f"http {http}")
    return SessionError("server", code or http or type(resp).__name__)


async def maintain_keys(client):
    """sync_forever が毎回やっている鍵の手入れを、一発実行でも同じ順にやる。"""
    try:
        if client.outgoing_to_device_messages:
            await client.send_to_device_messages()
        if client.should_upload_keys:
            await client.keys_upload()
        if client.should_query_keys:
            await client.keys_query()
        if client.should_claim_keys:
            users = client.get_users_for_key_claiming()
            if users:
                await client.keys_claim(users)
    except NETWORK_ERRORS:
        pass  # 次のコマンドでまたやる


async def sync(client, st):
    since = st.get("next_batch") or None
    # full_state: nio は部屋の状態（誰がいるか・暗号化か）をプロセスをまたいで持たないので、
    # 毎回ぜんぶ受け取り直す。タイムラインは since 以降だけなので重くはならない。
    resp = await client.sync(timeout=0, sync_filter=SYNC_FILTER, since=since, full_state=True)
    if isinstance(resp, SyncError):
        raise classify_error(resp)
    await maintain_keys(client)
    return resp


# ------------------------------------------------------------------ 受け取り

def contact_status(client, room_id, uid):
    """その部屋に相手がいるか: joined / invited / none。"""
    room = client.rooms.get(room_id) if room_id else None
    if room is None:
        return "none"
    if uid in room.invited_users:
        return "invited"
    if uid in room.users:
        return "joined"
    return "none"


def update_room_status(client, st, contacts):
    for c in contacts:
        uid = c["user_id"]
        room_id = st["rooms"].get(uid)
        if room_id and room_id in client.rooms:
            st["room_status"][uid] = contact_status(client, room_id, uid)


def _to_item(ev, room_id, contact, event_id=None):
    source = getattr(ev, "source", None) or {}
    content = source.get("content") if isinstance(source.get("content"), dict) else {}
    kind = content.get("msgtype") or getattr(ev, "msgtype", None) or "m.text"
    body = getattr(ev, "body", None)
    if not isinstance(body, str):
        body = content.get("body") if isinstance(content.get("body"), str) else ""
    edited = False
    rel = content.get("m.relates_to") if isinstance(content.get("m.relates_to"), dict) else {}
    if rel.get("rel_type") == "m.replace":
        edited = True
        new_content = content.get("m.new_content")
        if isinstance(new_content, dict) and isinstance(new_content.get("body"), str):
            body = new_content["body"]
    return {
        "event_id": event_id or ev.event_id,
        "from": contact["name"],
        "user_id": contact["user_id"],
        "room_id": room_id,
        "ts": getattr(ev, "server_timestamp", None) or int(time.time() * 1000),
        "kind": kind,
        "body": body[:BODY_KEEP],
        "edited": edited,
    }


def _deliver(st, item):
    """受け取ったメッセージを控えに書き、受信箱に入れる（控えを先に書く）。"""
    state_mod.append_history(item["user_id"], {
        "dir": "in", "event_id": item["event_id"], "ts": item["ts"],
        "kind": item["kind"], "body": item["body"], "edited": item["edited"],
    })
    if not any(i.get("event_id") == item["event_id"] for i in st["inbox"]):
        st["inbox"].append(item)
    state_mod.remember_seen(st, item["event_id"])
    # 相手が最後に話しかけてきた部屋を、その相手とのやり取りの場所にする
    st["rooms"][item["user_id"]] = item["room_id"]
    return item


def _is_verification_request(ev):
    """
    端末・ユーザーの認証の依頼か（Element が部屋に置く m.key.verification.request）。

    これは m.room.message の形で届き、「認証を依頼しています」という機械的な代わりの本文を持つ。
    相手の言葉ではないので柚月には渡さない（2026-09-13 18:30、相互認証の依頼が
    「コオリからのメッセージ」として柚月に届いてしまった）。
    """
    source = getattr(ev, "source", None) or {}
    content = source.get("content") if isinstance(source.get("content"), dict) else {}
    return str(content.get("msgtype") or "").startswith("m.key.verification.")


def _absorb_event(ev, room_id, st, by_uid, me):
    eid = getattr(ev, "event_id", None)
    sender = getattr(ev, "sender", None)
    if not eid or eid in st["seen"]:
        return None
    if isinstance(ev, MegolmEvent):
        # 鍵がまだ届いていない。連絡先からのものだけ、生のまま持っておいて後で読む
        if sender in by_uid and not any(p.get("event_id") == eid for p in st["pending_decrypt"]):
            st["pending_decrypt"].append({
                "event_id": eid, "room_id": room_id, "sender": sender,
                "source": ev.source, "first_seen": now_iso(),
                "first_seen_ts": time.time(), "attempts": 0,
            })
        return None
    if not isinstance(ev, RoomMessage):
        return None
    state_mod.remember_seen(st, eid)
    if _is_verification_request(ev):
        return None
    if sender == me or sender not in by_uid:
        # 自分の発言・連絡先以外の相手は柚月に渡さない
        return None
    return _deliver(st, _to_item(ev, room_id, by_uid[sender]))


def absorb(client, resp, st, contacts):
    """同期の結果を state に取り込み、新しく受け取ったメッセージの一覧を返す。"""
    me = client.user_id
    by_uid = {c["user_id"]: c for c in contacts}
    had_position = bool(st.get("next_batch"))
    new = []

    rooms = getattr(resp, "rooms", None)
    invites = getattr(rooms, "invite", None) or {}
    joins = getattr(rooms, "join", None) or {}

    for room_id in invites:
        room = client.invited_rooms.get(room_id)
        inviter = getattr(room, "inviter", None) or ""
        if inviter in by_uid:
            st["pending_invites"][room_id] = inviter
        elif room_id not in st["ignored_invites"]:
            # 連絡先以外からの招待には入らない（カノン向けに記録だけ残す）
            st["ignored_invites"][room_id] = {"inviter": inviter, "at": now_iso()}

    for room_id, info in joins.items():
        st["pending_invites"].pop(room_id, None)
        st["ignored_invites"].pop(room_id, None)
        timeline = getattr(info, "timeline", None)
        if timeline is None:
            continue
        if getattr(timeline, "limited", False) and had_position:
            state_mod.push_capped(st["gaps"], {"room_id": room_id, "at": now_iso()},
                                  state_mod.GAPS_KEEP)
        for ev in timeline.events:
            item = _absorb_event(ev, room_id, st, by_uid, me)
            if item:
                new.append(item)

    nb = getattr(resp, "next_batch", None)
    if nb:
        st["next_batch"] = nb
    update_room_status(client, st, contacts)
    return new


def promote_invites(st, contacts):
    """
    連絡先に載る前に届いていた招待を、入る候補に戻す。

    招待が届いた時点で相手がまだ連絡先に無いと ignored_invites に記録される。
    サーバは同じ招待を毎回の同期で知らせ直してくれるとは限らないので、
    記録の側から拾い直す（カノンが後から連絡先に足した相手の招待に入れるように）。
    """
    uids = {c["user_id"] for c in contacts}
    for room_id, v in list(st["ignored_invites"].items()):
        inviter = (v or {}).get("inviter")
        if inviter in uids:
            st["pending_invites"][room_id] = inviter
            st["ignored_invites"].pop(room_id, None)


async def join_pending(client, st, contacts):
    """連絡先からの招待に入る（入らないと中身が読めない。返事をするのとは別のこと）。"""
    by_uid = {c["user_id"]: c for c in contacts}
    joined = False
    for room_id, inviter in list(st["pending_invites"].items()):
        if inviter not in by_uid:
            st["pending_invites"].pop(room_id, None)
            continue
        resp = await client.join(room_id)
        if isinstance(resp, JoinResponse):
            st["pending_invites"].pop(room_id, None)
            # 相手が招いてくれた部屋を、その相手とのやり取りの場所にする
            st["rooms"][inviter] = room_id
            joined = True
        elif getattr(resp, "status_code", "") in ("M_FORBIDDEN", "M_NOT_FOUND"):
            # 招待が取り消された等。次の招待を待つ
            st["pending_invites"].pop(room_id, None)
    return joined


async def retry_pending_decrypt(client, st, contacts):
    """鍵待ちだったメッセージを読み直す。読めたら受信箱へ。"""
    by_uid = {c["user_id"]: c for c in contacts}
    me = client.user_id
    new = []
    for p in list(st["pending_decrypt"]):
        ev = MegolmEvent.from_dict(p.get("source") or {})
        if not isinstance(ev, MegolmEvent):
            st["pending_decrypt"].remove(p)
            continue
        ev.room_id = p.get("room_id") or ""
        try:
            dec = client.decrypt_event(ev)
        except EncryptionError:
            dec = None
        except Exception:
            dec = None

        if dec is None:
            p["attempts"] = int(p.get("attempts") or 0) + 1
            if not p.get("key_requested"):
                p["key_requested"] = True
                try:
                    await client.request_room_key(ev)
                except Exception:
                    pass
            if time.time() - float(p.get("first_seen_ts") or time.time()) > DECRYPT_WAIT_SEC:
                state_mod.push_capped(st["undecryptable"], {
                    "event_id": p.get("event_id"), "sender": p.get("sender"),
                    "room_id": p.get("room_id"), "first_seen": p.get("first_seen"),
                    "gave_up_at": now_iso(),
                }, state_mod.UNDECRYPTABLE_KEEP)
                state_mod.remember_seen(st, p.get("event_id"))
                st["pending_decrypt"].remove(p)
            continue

        st["pending_decrypt"].remove(p)
        state_mod.remember_seen(st, p.get("event_id"))
        sender = getattr(dec, "sender", None) or p.get("sender")
        if (isinstance(dec, RoomMessage) and sender in by_uid and sender != me
                and not _is_verification_request(dec)):
            new.append(_deliver(st, _to_item(dec, p["room_id"], by_uid[sender],
                                             event_id=p.get("event_id"))))
    return new


# ------------------------------------------------------------------ 送り出し

async def ensure_room(client, st, contact):
    """
    相手とやり取りする部屋を用意する。戻り値 (room_id, joined / invited / created)。

    部屋が無ければ暗号化した1対1の部屋を作って招待する。
    作った直後はまだ同期に現れないことがあるので、作り直す前に本当に無いか確かめる
    （同じ相手に部屋を2つ作らないため）。
    """
    uid = contact["user_id"]
    room_id = st["rooms"].get(uid)
    if room_id and room_id in client.rooms:
        s = contact_status(client, room_id, uid)
        if s in ("joined", "invited"):
            st["room_status"][uid] = s
            return room_id, s
        # 相手が部屋を出ていた。同じ部屋にもう一度招く
        r = await client.room_invite(room_id, uid)
        if isinstance(r, RoomInviteResponse):
            st["room_status"][uid] = "invited"
            return room_id, "invited"
    elif room_id:
        jr = await client.joined_rooms()
        if isinstance(jr, JoinedRoomsResponse) and room_id in (jr.rooms or []):
            s = st["room_status"].get(uid)
            return room_id, s if s in ("joined", "invited") else "invited"

    resp = await client.room_create(
        visibility=RoomVisibility.private,
        is_direct=True,
        preset=RoomPreset.trusted_private_chat,
        invite=[uid],
        initial_state=[ENCRYPTION_STATE],
    )
    if not isinstance(resp, RoomCreateResponse):
        raise classify_error(resp)
    st["rooms"][uid] = resp.room_id
    st["room_status"][uid] = "invited"
    return resp.room_id, "created"


async def send_text(client, room_id, body):
    """戻り値 (成功したか, event_id または失敗の手がかり)。例外は投げない。"""
    content = {"msgtype": "m.text", "body": body}
    try:
        # 相手の端末を一台ずつ「確認済み」にする手順は持たない。未確認の端末にも鍵を配る
        resp = await client.room_send(room_id, "m.room.message", content,
                                      ignore_unverified_devices=True)
    except NETWORK_ERRORS as e:
        return False, f"network:{type(e).__name__}"
    except Exception as e:  # SendRetryError / LocalProtocolError など
        return False, f"{type(e).__name__}: {e}"[:300]
    if isinstance(resp, RoomSendResponse):
        return True, resp.event_id
    return False, str(getattr(resp, "status_code", "") or type(resp).__name__)


def record_sent(st, contact, room_id, event_id, body, queued_at=None):
    entry = {
        "dir": "out", "event_id": event_id, "ts": int(time.time() * 1000),
        "kind": "m.text", "body": body[:BODY_KEEP], "edited": False,
    }
    if queued_at:
        entry["queued_at"] = queued_at
    state_mod.append_history(contact["user_id"], entry)
    state_mod.remember_seen(st, event_id)
    st["rooms"][contact["user_id"]] = room_id


def queue(st, contact, body, reason, error=None):
    """送れなかった分を預かる。error には送れなかった手がかりを残す（カノン向け。柚月には見せない）。"""
    st["outbox"].append({
        "id": uuid.uuid4().hex,
        "user_id": contact["user_id"],
        "name": contact["name"],
        "body": body,
        "queued_at": now_iso(),
        "reason": reason,
        "attempts": 0,
        "last_error": error,
    })


async def flush_outbox(client, st, contacts):
    """
    預かっていた送信を、相手が部屋に来ていれば届ける。

    送れた1通はその場で outbox から外す（途中で時間切れになっても、
    送れた分を次回また送って二重にしないため）。
    """
    by_uid = {c["user_id"]: c for c in contacts}
    sent = []
    tried_room = set()
    for ob in list(st["outbox"]):
        uid = ob.get("user_id")
        contact = by_uid.get(uid)
        if not contact:
            continue
        room_id = st["rooms"].get(uid)
        if contact_status(client, room_id, uid) != "joined":
            if uid not in tried_room and st["room_status"].get(uid) not in ("invited",):
                tried_room.add(uid)
                try:
                    await ensure_room(client, st, contact)
                except SessionError:
                    pass
            continue
        ok, info = await send_text(client, room_id, ob.get("body") or "")
        if ok:
            st["outbox"].remove(ob)
            record_sent(st, contact, room_id, info, ob.get("body") or "",
                        queued_at=ob.get("queued_at"))
            sent.append(ob)
        else:
            ob["attempts"] = int(ob.get("attempts") or 0) + 1
            ob["last_error"] = info
    return sent


# ------------------------------------------------------------------ 1回ぶんの見回り

async def cycle(client, st, contacts):
    """同期 → 取り込み → 招待に入る → 鍵待ちを読み直す → 預かった送信を届ける。"""
    resp = await sync(client, st)
    new = absorb(client, resp, st, contacts)
    promote_invites(st, contacts)
    if st["pending_invites"]:
        if await join_pending(client, st, contacts):
            resp = await sync(client, st)
            new += absorb(client, resp, st, contacts)
    if st["pending_decrypt"]:
        new += await retry_pending_decrypt(client, st, contacts)
    sent = await flush_outbox(client, st, contacts) if st["outbox"] else []
    st["last_sync_ok"] = now_iso()
    return new, sent
