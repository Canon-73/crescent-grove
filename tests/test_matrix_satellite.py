# -*- coding: utf-8 -*-
"""
matrix_satellite テスト

実ネットワークには一切出ない（session.make_client を偽の nio クライアントに差し替える）。
柚月の state も .env も触らない（CG_WORKSPACE を一時ディレクトリに差し替え、
.env もその隣の一時ファイルを読ませる）。
実行: venv\\Scripts\\python.exe tests\\test_matrix_satellite.py
（pytest 不要・自前ランナー）

実アカウントでの送受信は、このテストでは確かめていない（アカウント作成後に行う）。
「同じ端末であり続けるか」だけは、本物の nio の鍵の保管庫で確かめる
（test_real_nio_same_device_identity）。
"""
import asyncio
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

TEST_ROOT = tempfile.mkdtemp(prefix="mxsat_test_")
TEST_WS = os.path.join(TEST_ROOT, "workspace")
os.makedirs(TEST_WS, exist_ok=True)
os.environ["CG_WORKSPACE"] = TEST_WS
os.environ["CG_LANG"] = "ja"
for _k in [k for k in os.environ if k.startswith("CG_MATRIX_")]:
    os.environ.pop(_k)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAT_DIR = os.path.join(REPO_ROOT, "programs", "matrix_satellite")
PROGRAMS_DIR = os.path.dirname(SAT_DIR)
MAIN_PY = os.path.join(SAT_DIR, "main.py")

sys.path.insert(0, PROGRAMS_DIR)
sys.path.insert(0, SAT_DIR)

import creds  # noqa: E402
import helpers  # noqa: E402
import session  # noqa: E402
import state  # noqa: E402
from commands import HIDDEN, REGISTRY  # noqa: E402
from helpers import CommandError  # noqa: E402
from nio import (JoinResponse, JoinedRoomsResponse, MegolmEvent,  # noqa: E402
                 RoomCreateResponse, RoomInviteResponse, RoomMessageText,
                 RoomSendResponse, SyncError)
from nio.exceptions import EncryptionError  # noqa: E402

REAL_MAKE_CLIENT = session.make_client

ME = "@yuzuki_test:matrix.org"
KOORI = "@koori_test:matrix.org"
STRANGER = "@stranger:example.org"
DEVICE = "YUZUKITESTDEV"
TOKEN = "syt_FAKE_access_token_should_never_leak_0123456789"

passed = 0
failed = 0


def check(cond, name, detail=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ok   {name}")
    else:
        failed += 1
        print(f"  FAIL {name} {detail}")


# ------------------------------------------------------------------ 偽の nio

class NS:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class FakeRoom:
    def __init__(self, room_id, joined, invited):
        self.room_id = room_id
        self.users = {u: NS(invited=False) for u in joined}
        self.users.update({u: NS(invited=True) for u in invited})
        self.invited_users = {u: self.users[u] for u in invited}


class World:
    """偽の Matrix サーバ側の状態。"""

    def __init__(self):
        self.rooms = {}          # 柚月が入っている部屋 room_id → {"joined": set, "invited": set}
        self.hidden_rooms = {}   # 作ったが、まだ同期に現れない部屋
        self.invites = {}        # 柚月への招待 room_id → inviter
        self.timeline = []       # 次の同期で返す {room_id: [events]} の列
        self.decryptable = {}    # event_id → 復号後のイベント
        self.nb = 0
        self.sync_since = []
        self.sync_error = None   # SyncError を返す／例外を投げる
        self.send_fail = None
        self.create_visible = True
        self.sent, self.creates, self.joins = [], [], []
        self.invite_calls, self.key_requests, self.logins = [], [], []
        self.clients = []


class FakeClient:
    def __init__(self, world):
        self.w = world
        self.user_id = ME
        self.olm = None
        self.rooms = {}
        self.invited_rooms = {}
        self.outgoing_to_device_messages = []
        self.should_upload_keys = False
        self.should_query_keys = False
        self.should_claim_keys = False
        self.closed = False
        world.clients.append(self)

    def restore_login(self, user_id, device_id, access_token):
        self.w.logins.append((user_id, device_id, access_token))
        self.olm = object()

    async def sync(self, timeout=0, sync_filter=None, since=None, full_state=None):
        w = self.w
        w.sync_since.append(since)
        if isinstance(w.sync_error, BaseException):
            raise w.sync_error
        if w.sync_error is not None:
            return w.sync_error
        w.nb += 1
        join = {rid: [] for rid in w.rooms}
        if w.timeline:
            for rid, evs in w.timeline.pop(0).items():
                join.setdefault(rid, []).extend(evs)
        self.rooms = {rid: FakeRoom(rid, r["joined"], r["invited"]) for rid, r in w.rooms.items()}
        self.invited_rooms = {rid: NS(inviter=inv) for rid, inv in w.invites.items()}
        return NS(
            next_batch=f"nb{w.nb}",
            rooms=NS(
                join={rid: NS(timeline=NS(events=evs, limited=False)) for rid, evs in join.items()},
                invite={rid: NS() for rid in w.invites},
            ),
        )

    async def join(self, room_id):
        w = self.w
        w.joins.append(room_id)
        inviter = w.invites.pop(room_id, None)
        w.rooms[room_id] = {"joined": {ME, inviter} if inviter else {ME}, "invited": set()}
        return JoinResponse(room_id)

    async def room_create(self, **kw):
        w = self.w
        w.creates.append(kw)
        rid = f"!created{len(w.creates)}:matrix.org"
        entry = {"joined": {ME}, "invited": set(kw.get("invite") or [])}
        (w.rooms if w.create_visible else w.hidden_rooms)[rid] = entry
        return RoomCreateResponse(rid)

    async def room_invite(self, room_id, user_id):
        self.w.invite_calls.append((room_id, user_id))
        self.w.rooms[room_id]["invited"].add(user_id)
        return RoomInviteResponse()

    async def joined_rooms(self):
        return JoinedRoomsResponse(list(self.w.rooms) + list(self.w.hidden_rooms))

    async def room_send(self, room_id, message_type, content, tx_id=None,
                        ignore_unverified_devices=False):
        w = self.w
        if w.send_fail:
            raise w.send_fail
        w.sent.append({"room_id": room_id, "type": message_type, "content": content,
                       "ignore_unverified_devices": ignore_unverified_devices})
        return RoomSendResponse(f"$sent{len(w.sent)}", room_id)

    def decrypt_event(self, ev):
        dec = self.w.decryptable.get(ev.event_id)
        if dec is None:
            raise EncryptionError("no key")
        return dec

    async def request_room_key(self, ev):
        self.w.key_requests.append(ev.event_id)

    async def send_to_device_messages(self):
        return []

    def get_users_for_key_claiming(self):
        return {}

    async def close(self):
        self.closed = True


# ------------------------------------------------------------------ 準備

def text_event(eid, sender, body, extra_content=None):
    content = {"msgtype": "m.text", "body": body}
    if extra_content:
        content.update(extra_content)
    return RoomMessageText.from_dict({
        "event_id": eid, "sender": sender, "origin_server_ts": 1757660000000,
        "type": "m.room.message", "content": content,
    })


def megolm_event(eid, sender):
    return MegolmEvent.from_dict({
        "event_id": eid, "sender": sender, "origin_server_ts": 1757660000000,
        "type": "m.room.encrypted",
        "content": {"algorithm": "m.megolm.v1.aes-sha2", "sender_key": "SENDERKEY",
                    "ciphertext": "CIPHERTEXT", "session_id": "SESSIONID",
                    "device_id": "KOORIDEV"},
    })


ENV_PATH = os.path.join(TEST_ROOT, ".env")


def write_env(device=DEVICE, extra_lines=()):
    with open(ENV_PATH, "w", encoding="utf-8") as f:
        for line in extra_lines:
            f.write(line + "\n")
        f.write("CG_MATRIX_HOMESERVER=https://matrix-client.matrix.org\n")
        f.write(f"CG_MATRIX_USER_ID={ME}\n")
        f.write(f"CG_MATRIX_DEVICE_ID={device}\n")
        f.write(f"CG_MATRIX_ACCESS_TOKEN={TOKEN}\n")


def reset(setup=True, contacts=True):
    shutil.rmtree(state.data_dir(), ignore_errors=True)
    if os.path.exists(ENV_PATH):
        os.remove(ENV_PATH)
    world = World()
    session.make_client = lambda homeserver, user_id, device_id=None: FakeClient(world)
    os.makedirs(state.data_dir(), exist_ok=True)
    if setup:
        write_env()
        st = state.default_state()
        st["account"] = {"user_id": ME, "device_id": DEVICE,
                         "homeserver": "https://matrix-client.matrix.org",
                         "device_name": "Crescent Grove", "setup_at": helpers.now_iso()}
        state.save_state(st)
        os.makedirs(state.store_dir(), exist_ok=True)
        open(session.store_file_path(ME, DEVICE), "wb").close()
    if contacts:
        with open(state.config_path(), "w", encoding="utf-8") as f:
            json.dump({"contacts": [{"name": "コオリ", "user_id": KOORI, "about": "テスト用の相手"}],
                       "poll_interval_min": 7}, f, ensure_ascii=False)
    return world


def dm_room(world, rid="!dm:matrix.org", koori_joined=True):
    world.rooms[rid] = {"joined": {ME, KOORI} if koori_joined else {ME},
                        "invited": set() if koori_joined else {KOORI}}
    return rid


def run(cmd, **args):
    args["command"] = cmd
    return REGISTRY[cmd](args)


def command_error(fn):
    try:
        fn()
    except CommandError as e:
        return e
    return None


def cli(payload):
    env = os.environ.copy()
    env["PYTHONPATH"] = PROGRAMS_DIR
    env["CG_WORKSPACE"] = TEST_WS
    env["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.run([sys.executable, MAIN_PY], input=json.dumps(payload, ensure_ascii=False),
                       capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)
    lines = [ln for ln in p.stdout.splitlines() if ln.strip()]
    return json.loads(lines[-1]) if lines else {"_stderr": p.stderr}


# ------------------------------------------------------------------ tests

def test_help():
    reset()
    h = run("help")
    check([c["name"] for c in h["contacts"]] == ["コオリ"], "help に連絡先が出る")
    cmds = [c["command"] for c in h["commands"]]
    check(set(cmds) == {"send", "read", "status"}, "help に出るのは send/read/status", cmds)
    check(h["commands"][0]["example"]["name"] == "コオリ", "例の name が実在の連絡先")
    check(HIDDEN == {"poll", "ack"}, "poll/ack は隠しコマンド")


def test_not_setup_no_network():
    world = reset(setup=False)
    e = command_error(lambda: run("send", name="コオリ", message="こんにちは"))
    check(e is not None and "柚月のせいではありません" in e.message, "未セットアップの send は柚月を責めずに止まる",
          e and e.message)
    check(e is not None and "setup_login.py" in (e.hint or ""), "次に何が起きるか（ご主人様の作業）を書く")
    r = run("read")
    check("note" in r and r["new"] == [], "未セットアップの read は行き止まりにせず note を返す")
    p = run("poll")
    check(p.get("skipped") == "not_setup", "poll は not_setup で静かに休む")
    check(world.logins == [] and world.clients == [], "通信も端末の読み込みもしない")


def test_device_mismatch_refuses():
    world = reset()
    write_env(device="SOMEOTHERDEV")
    e = command_error(lambda: run("send", name="コオリ", message="hi"))
    check(e is not None and e.message == helpers.session_error_text("device_mismatch")[0],
          "device_id が食い違うと動かない")
    check(world.logins == [], "食い違ったまま端末を開かない（新しい鍵を作らない）")


def test_store_missing_refuses():
    world = reset()
    os.remove(session.store_file_path(ME, DEVICE))
    e = command_error(lambda: run("send", name="コオリ", message="hi"))
    check(e is not None and e.message == helpers.session_error_text("store_missing")[0],
          "鍵の保管庫が無いと動かない")
    check(world.logins == [], "保管庫が無いまま端末を開かない")


def test_env_file_wins_over_process_env():
    reset()
    os.environ["CG_MATRIX_DEVICE_ID"] = "STALEDEVICE"
    try:
        vals = creds.load()
        check(vals[creds.DEVICE] == DEVICE, ".env を os.environ より優先（再起動前の古い値で動かない）")
    finally:
        os.environ.pop("CG_MATRIX_DEVICE_ID", None)
    os.remove(ENV_PATH)
    os.environ["CG_MATRIX_ACCESS_TOKEN"] = "from_process_env"
    try:
        check(creds.load()[creds.TOKEN] == "from_process_env", ".env に無ければ os.environ で補う")
    finally:
        os.environ.pop("CG_MATRIX_ACCESS_TOKEN", None)
    write_env(extra_lines=["CG_OTHER_KEY=keepme", "# comment"])
    creds.update_env_file({creds.DEVICE: "NEWDEV", "CG_MATRIX_NEWKEY": "x"}, path=ENV_PATH)
    text = open(ENV_PATH, encoding="utf-8").read()
    check("CG_OTHER_KEY=keepme" in text and "# comment" in text, "update_env_file は他の行に触らない")
    check("CG_MATRIX_DEVICE_ID=NEWDEV" in text and text.count("CG_MATRIX_DEVICE_ID") == 1,
          "既存キーは置き換え（重複させない）")
    check("CG_MATRIX_NEWKEY=x" in text, "無いキーは足す")


def test_poll_receives_contact_message():
    world = reset()
    rid = dm_room(world)
    world.timeline.append({rid: [
        text_event("$k1", KOORI, "はじめまして、コオリです"),
        text_event("$s1", STRANGER, "知らない人からの宣伝"),
        text_event("$m1", ME, "自分の発言"),
    ]})
    p = run("poll")
    check([i["event_id"] for i in p["new"]] == ["$k1"], "連絡先からのものだけ受け取る", p["new"])
    n = p.get("notice_text") or ""
    check("[Matrix]" in n and "コオリ" in n and "はじめまして、コオリです" in n, "知らせに発信元と本文")
    check('send に name="コオリ"' in n, "知らせに返し方（send の書き方）")
    check("あなたが決めていい" in n, "返すかどうかは柚月が決める、と添える")
    check("宣伝" not in n, "連絡先以外の本文は知らせに入らない")
    check(p["poll_interval_min"] == 7, "間隔は config.json から")
    hist = state.read_history(KOORI)
    check(len(hist) == 1 and hist[0]["dir"] == "in", "控えに1行")
    check(state.load_state()["next_batch"] == "nb1", "同期位置が state に保存される")
    check(all(c.closed for c in world.clients), "クライアントを閉じる")


def test_no_duplicate_delivery():
    world = reset()
    rid = dm_room(world)
    ev = text_event("$k1", KOORI, "一通目")
    world.timeline.append({rid: [ev]})
    run("poll")
    # 同じイベントがもう一度同期に乗ってきた（位置の保存前に落ちた等）
    world.timeline.append({rid: [ev]})
    p = run("poll")
    check(len(p["new"]) == 1, "未配達のまま二重にならない", p["new"])
    a = run("ack", event_ids=["$k1"])
    check(a["acked"] == 1, "ack で受信箱から外れる")
    world.timeline.append({rid: [ev]})
    p = run("poll")
    check(p["new"] == [] and "notice_text" not in p, "届けた後に同じものが来ても再び知らせない")
    check(world.sync_since[-1] == "nb2", "前回の同期位置から続ける", world.sync_since)
    check(len(state.read_history(KOORI)) == 1, "控えも重複しない")


def test_read_takes_inbox():
    world = reset()
    rid = dm_room(world)
    world.timeline.append({rid: [text_event("$k1", KOORI, "こんばんは")]})
    run("poll")
    r = run("read", name="コオリさん")
    check([x["text"] for x in r["new"]] == ["こんばんは"], "敬称付きの name でも読める")
    check(r["recent"] == [], "new と同じものを recent に重ねない")
    check(state.load_state()["inbox"] == [], "柚月が自分で読んだ分は受信箱から外れる")
    p = run("poll")
    check(p["new"] == [], "読んだ分を scheduler が改めて知らせない")
    r2 = run("read", name="コオリ")
    check([x["text"] for x in r2["recent"]] == ["こんばんは"], "次の read では recent に並ぶ")
    check("nothing_new" in r2, "新着が無いことを明示")
    r3 = run("read")
    check(r3["contacts"][0]["room"].startswith("同じ部屋"), "名前なしの read は連絡先ごとの様子")


def test_send_joined_room():
    world = reset()
    rid = dm_room(world)
    world.timeline.append({rid: [text_event("$k1", KOORI, "よろしく")]})
    run("poll")
    run("ack", event_ids=["$k1"])
    r = run("send", name="コオリ", message="よろしくお願いします")
    check(len(world.sent) == 1 and world.sent[0]["room_id"] == rid, "相手のいる部屋へ送る")
    check(world.sent[0]["ignore_unverified_devices"] is True, "未確認の端末にも鍵を配る")
    check(world.sent[0]["content"] == {"msgtype": "m.text", "body": "よろしくお願いします"}, "本文そのまま")
    check(r["result"] == "コオリに送りました。", "送れたと伝える", r)
    hist = state.read_history(KOORI)
    check(hist[-1]["dir"] == "out" and hist[-1]["body"] == "よろしくお願いします", "送った分も控えに残る")
    check(world.creates == [], "部屋を新しく作らない")


def test_send_creates_encrypted_room_and_queues():
    world = reset()
    r = run("send", name="コオリ", message="はじめまして、柚月です")
    check(len(world.creates) == 1, "部屋が無ければ作る")
    kw = world.creates[0]
    check(kw.get("is_direct") is True and kw.get("invite") == [KOORI], "1対1で相手を招待")
    check(any(s.get("type") == "m.room.encryption" for s in kw.get("initial_state") or []),
          "最初から暗号化した部屋")
    check(world.sent == [], "相手が入る前には送らない")
    st = state.load_state()
    check(len(st["outbox"]) == 1, "道具側で預かる")
    check("預か" in r["result"] and "招待" in r["result"], "預かったことを伝える", r["result"])

    p = run("poll")
    check(world.sent == [] and len(state.load_state()["outbox"]) == 1, "招待中のままなら送らない")
    check(len(world.creates) == 1, "見回りで部屋を作り直さない")

    rid = state.load_state()["rooms"][KOORI]
    world.rooms[rid]["invited"].discard(KOORI)
    world.rooms[rid]["joined"].add(KOORI)
    p = run("poll")
    check(len(world.sent) == 1 and world.sent[0]["content"]["body"] == "はじめまして、柚月です",
          "相手が入ったら預かった分を届ける")
    check(p["sent_from_queue"] == 1 and state.load_state()["outbox"] == [], "届けたら預かりから外す")
    run("poll")
    check(len(world.sent) == 1, "二重に送らない")


def test_send_failure_reason_is_kept():
    world = reset()
    rid = dm_room(world)
    st = state.load_state()
    st["rooms"][KOORI] = rid   # コオリとのやり取りはこの部屋（相手も入っている）
    state.save_state(st)
    world.send_fail = RuntimeError("boom")
    r = run("send", name="コオリ", message="届くかな")
    st = state.load_state()
    check(len(st["outbox"]) == 1 and "RuntimeError: boom" in (st["outbox"][0].get("last_error") or ""),
          "送れなかった理由を預かり分に残す（カノン向け）", st["outbox"])
    check("RuntimeError" not in json.dumps(r, ensure_ascii=False), "理由は柚月への返事には出さない")
    p = run("poll")
    check("outbox_errors" in p["diag"], "見回りの診断にも理由が出る", p["diag"])
    world.send_fail = None
    p = run("poll")
    check(p["sent_from_queue"] == 1 and "outbox_errors" not in p["diag"], "直れば届けて、理由も消える", p)


def test_no_duplicate_room_before_sync_shows_it():
    world = reset()
    world.create_visible = False
    run("send", name="コオリ", message="1通目")
    run("send", name="コオリ", message="2通目")
    check(len(world.creates) == 1, "作った部屋が同期に現れる前でも、部屋を2つ作らない", world.creates)
    check(len(state.load_state()["outbox"]) == 2, "どちらも預かる")


def test_invites():
    world = reset()
    world.invites = {"!inv:matrix.org": KOORI, "!spam:example.org": STRANGER}
    run("poll")
    check(world.joins == ["!inv:matrix.org"], "連絡先からの招待にだけ入る", world.joins)
    st = state.load_state()
    check("!spam:example.org" in st["ignored_invites"], "連絡先以外の招待は記録だけ（カノン向け）")
    check(st["rooms"].get(KOORI) == "!inv:matrix.org", "相手が招いた部屋をやり取りの場所にする")
    check(st["pending_invites"] == {}, "入れた招待は保留から外す")


def test_invite_recorded_before_contact_added():
    world = reset()
    st = state.load_state()
    # 連絡先に載る前に届いた招待（記録だけされている）。サーバは同じ招待を知らせ直さない想定
    st["ignored_invites"]["!early:matrix.org"] = {"inviter": KOORI, "at": helpers.now_iso()}
    state.save_state(st)
    run("poll")
    check(world.joins == ["!early:matrix.org"], "後から連絡先に足した相手の招待にも入る", world.joins)
    st = state.load_state()
    check(st["ignored_invites"] == {} and st["rooms"].get(KOORI) == "!early:matrix.org",
          "記録から外れ、その部屋がやり取りの場所になる")


def test_hold_notices():
    world = reset()
    rid = dm_room(world)
    with open(state.config_path(), "w", encoding="utf-8") as f:
        json.dump({"contacts": [{"name": "コオリ", "user_id": KOORI}], "hold_notices": True}, f,
                  ensure_ascii=False)
    world.timeline.append({rid: [text_event("$h1", KOORI, "止めている間に届いた分")]})
    p = run("poll")
    check(p["new"] == [] and "notice_text" not in p and p.get("held") == 1,
          "hold_notices の間は知らせを出さず、受信箱に貯める", p)
    check(len(state.load_state()["inbox"]) == 1, "受け取った分は消えない")
    with open(state.config_path(), "w", encoding="utf-8") as f:
        json.dump({"contacts": [{"name": "コオリ", "user_id": KOORI}]}, f, ensure_ascii=False)
    p = run("poll")
    check([i["event_id"] for i in p["new"]] == ["$h1"] and "止めている間に届いた分" in p.get("notice_text", ""),
          "スイッチを外した次の見回りで、貯めた分がまとめて届く", p)


def test_verification_request_not_delivered():
    from nio import Event, RoomMessage
    world = reset()
    rid = dm_room(world)
    req = Event.parse_event({
        "event_id": "$v1", "sender": KOORI, "origin_server_ts": 1757660000000, "type": "m.room.message",
        "content": {"msgtype": "m.key.verification.request", "to": ME, "from_device": "KOORIDEV",
                    "methods": ["m.sas.v1"],
                    "body": "koori is requesting to verify your key, but your client does not support in-chat key verification."},
    })
    check(isinstance(req, RoomMessage), "前提: 認証の依頼は RoomMessage として届く", type(req).__name__)
    world.timeline.append({rid: [req, text_event("$k9", KOORI, "こんにちは")]})
    p = run("poll")
    check([i["event_id"] for i in p["new"]] == ["$k9"], "認証の依頼は柚月に渡さず、普通の言葉だけ届く", p["new"])
    check("verify" not in (p.get("notice_text") or ""), "知らせに認証の依頼文が混ざらない")
    check(all(h["event_id"] != "$v1" for h in state.read_history(KOORI)), "控えにも残さない")
    # 除外する前に控えに入ってしまった分（実際に 2026-09-13 に起きた）は read で見せない
    state.append_history(KOORI, {"dir": "in", "event_id": "$old", "ts": 1757660000000,
                                 "kind": "m.key.verification.request", "body": "is requesting to verify", "edited": False})
    r = run("read", name="コオリ")
    check(all("verify" not in x["text"] for x in r["recent"] + r["new"]), "控えに残った認証の依頼も read に出さない", r)


def test_notice_previous_gap():
    """日をまたいで間が空いた相手には、前に届いた日と何日ぶりかを1行添える（2026-12-17）。"""
    day = 24 * 3600 * 1000
    t_new = 1757660000000            # 2025-09-12 15:53 JST
    world = reset()
    rid = dm_room(world)
    # 初めての相手からの1通目には添えない
    world.timeline.append({rid: [text_event("$k1", KOORI, "はじめまして")]})
    n = run("poll").get("notice_text") or ""
    check("日ぶり" not in n and "前に" not in n, "初めての便りには前回の行を付けない", n)
    run("ack", event_ids=["$k1"])

    world = reset()
    rid = dm_room(world)
    # 78日前にコオリから、そのあと柚月が送り、認証の依頼が混ざっていた
    state.append_history(KOORI, {"dir": "in", "event_id": "$old", "ts": t_new - 78 * day,
                                 "kind": "m.text", "body": "まえの便り", "edited": False})
    state.append_history(KOORI, {"dir": "out", "event_id": "$mine", "ts": t_new - 30 * day,
                                 "kind": "m.text", "body": "柚月から", "edited": False})
    state.append_history(KOORI, {"dir": "in", "event_id": "$ver", "ts": t_new - 10 * day,
                                 "kind": "m.key.verification.request", "body": "verify", "edited": False})
    ev2 = RoomMessageText.from_dict({
        "event_id": "$k2", "sender": KOORI, "origin_server_ts": t_new + 60000,
        "type": "m.room.message", "content": {"msgtype": "m.text", "body": "続き"}})
    world.timeline.append({rid: [text_event("$k1", KOORI, "久しぶり"), ev2]})
    p = run("poll")
    n = p.get("notice_text") or ""
    expect = helpers.fmt_ms(t_new - 78 * day)
    check(f"前にコオリから届いたのは {expect} で、78日ぶりの便りです。" in n,
          "前回コオリから届いた日と日数（自分の送信・認証の依頼は数えない）", n)
    check(n.count("日ぶり") == 1, "同じ相手には最初の1通の下に1回だけ", n)
    lines = n.splitlines()
    i = next((k for k, ln in enumerate(lines) if "日ぶり" in ln), -1)
    check(i > 0 and "コオリ（" in lines[i - 1] and "久しぶり" in lines[i + 1],
          "見出しと本文のあいだに入る", lines)
    run("ack", event_ids=["$k1", "$k2"])

    # 同じ日のうちの返事には添えない
    ev3 = RoomMessageText.from_dict({
        "event_id": "$k3", "sender": KOORI, "origin_server_ts": t_new + 600000,
        "type": "m.room.message", "content": {"msgtype": "m.text", "body": "もう一言"}})
    world.timeline.append({rid: [ev3]})
    n = run("poll").get("notice_text") or ""
    check("もう一言" in n and "日ぶり" not in n, "同じ日のやり取りには付けない", n)

    # 控えが読めなくても知らせ自体は届く
    real = state.read_history
    state.read_history = lambda *a, **k: (_ for _ in ()).throw(OSError("boom"))
    try:
        p = run("poll")
        check("もう一言" in (p.get("notice_text") or ""), "控えが読めなくても知らせは届く", p)
    finally:
        state.read_history = real


def test_undecryptable_then_decrypted():
    world = reset()
    rid = dm_room(world)
    world.timeline.append({rid: [megolm_event("$e1", KOORI)]})
    p = run("poll")
    check(p["new"] == [] and "notice_text" not in p, "鍵が届く前は知らせない（柚月に見せない）")
    st = state.load_state()
    check(len(st["pending_decrypt"]) == 1, "生のまま鍵待ちに持つ")
    check(world.key_requests == ["$e1"], "鍵を相手に求める")
    check(p["diag"]["pending_decrypt"] == 1, "診断値はカノン向けに返す")
    run("poll")
    check(world.key_requests == ["$e1"], "鍵の要求を毎回くり返さない")
    world.decryptable["$e1"] = text_event("$e1", KOORI, "暗号の中身")
    p = run("poll")
    check([i["event_id"] for i in p["new"]] == ["$e1"], "鍵が届いたら読めて届く", p["new"])
    check(state.load_state()["pending_decrypt"] == [], "鍵待ちから外れる")


def test_undecryptable_gives_up_quietly():
    world = reset()
    rid = dm_room(world)
    world.timeline.append({rid: [megolm_event("$e1", KOORI)]})
    run("poll")
    st = state.load_state()
    st["pending_decrypt"][0]["first_seen_ts"] = time.time() - session.DECRYPT_WAIT_SEC - 10
    state.save_state(st)
    p = run("poll")
    st = state.load_state()
    check(st["pending_decrypt"] == [] and len(st["undecryptable"]) == 1, "長く待っても読めなければ記録へ移す")
    check("notice_text" not in p, "柚月には知らせない")


def test_ignores_unknown_and_edits():
    world = reset()
    rid = dm_room(world)
    world.timeline.append({rid: [text_event("$k2", KOORI, "* 直した", {
        "m.new_content": {"msgtype": "m.text", "body": "直した後の本文"},
        "m.relates_to": {"rel_type": "m.replace", "event_id": "$k1"},
    })]})
    run("poll")
    item = state.load_state()["inbox"][0]
    check(item["edited"] is True and item["body"] == "直した後の本文", "書き直しは新しい本文で届く")
    check(helpers.item_text(item).startswith("（書き直されたメッセージ）"), "書き直しだと分かる")


def test_auth_error_queues_without_blame_and_no_token_leak():
    world = reset()
    dm_room(world)
    world.sync_error = SyncError("Invalid macaroon passed.", "M_UNKNOWN_TOKEN")
    r = run("send", name="コオリ", message="届くかな")
    check(len(state.load_state()["outbox"]) == 1, "接続切れでも預かる")
    check("柚月のせいではありません" in r["result"], "柚月を責めない", r["result"])
    check(state.load_state()["last_error"]["kind"] == "auth", "カノン向けに種類を記録")
    p = run("poll")
    check(p.get("error") == "auth" and "notice_text" not in p, "poll は error を返すだけで知らせない")
    dumped = json.dumps([r, p], ensure_ascii=False) + open(state.state_path(), encoding="utf-8").read()
    check(TOKEN not in dumped, "トークンが出力にも state にも載らない")
    check(creds.scrub(f"x {TOKEN} y") == "x *** y", "scrub が伏せる")


def test_network_error_read_shows_local():
    world = reset()
    rid = dm_room(world)
    world.timeline.append({rid: [text_event("$k1", KOORI, "先に届いていた分")]})
    run("poll")
    world.sync_error = asyncio.TimeoutError()
    r = run("read", name="コオリ")
    check([x["text"] for x in r["new"]] == ["先に届いていた分"], "つながらなくても手元の分は読める")
    check("note" in r and "柚月のせいではありません" in r["note"], "つながらなかったことを責めずに添える")
    world.sync_error = OSError("connection reset")
    r2 = run("send", name="コオリ", message="あとで届けて")
    check("預か" in r2["result"], "通信断の send は預かる", r2)


def test_command_errors():
    reset()
    e = command_error(lambda: run("send", name="ノア", message="hi"))
    check(e is not None and e.extra.get("contacts") == ["コオリ"] and e.example["name"] == "コオリ",
          "知らない相手には連絡先一覧と実行例")
    e = command_error(lambda: run("send", message="hi"))
    check(e is not None and e.example and e.example.get("command") == "send", "name が無い時も実行例")
    e = command_error(lambda: run("send", name="コオリ"))
    check(e is not None and e.example.get("name") == "コオリ", "message が無い時も実行例")
    import commands.send_cmd as send_cmd
    e = command_error(lambda: run("send", name="コオリ", message="あ" * (send_cmd.MAX_MESSAGE_CHARS + 1)))
    check(e is not None and "分けて" in (e.hint or ""), "長すぎる本文は分け方を案内")
    reset(contacts=False)
    e = command_error(lambda: run("send", name="コオリ", message="hi"))
    check(e is not None and "ご主人様" in (e.hint or ""), "連絡先が空ならご主人様の作業だと伝える")
    check(run("poll").get("skipped") == "no_contacts", "連絡先が空なら poll は休む")


def test_state_backup_and_history_dedupe():
    reset()
    st = state.load_state()
    st["inbox"] = [{"event_id": "$x"}]
    state.save_state(st)
    state.save_state(st)
    with open(state.state_path(), "w", encoding="utf-8") as f:
        f.write("{broken")
    check(state.load_state()["inbox"] == [{"event_id": "$x"}], "壊れた state は .bak から戻る")
    state.append_history(KOORI, {"dir": "in", "event_id": "$d", "body": "a"})
    state.append_history(KOORI, {"dir": "in", "event_id": "$d", "body": "a"})
    check(len(state.read_history(KOORI)) == 1, "控えの重複行は読むときにまとめる")


def test_lock_busy():
    reset()
    holder = open(state.lock_path(), "a+")
    try:
        check(state._try_lock(holder), "ロックを取れる")
        try:
            with state.matrix_lock(timeout=0.3):
                got = True
        except state.LockBusy:
            got = False
        check(got is False, "使用中なら LockBusy")
    finally:
        state._unlock(holder)
        holder.close()


def test_manifest_and_args():
    import yaml
    m = yaml.safe_load(open(os.path.join(SAT_DIR, "manifest.yaml"), encoding="utf-8"))
    names = {a["name"] for a in m["args"]}
    used = set()
    for path in glob.glob(os.path.join(SAT_DIR, "commands", "*.py")):
        if path.endswith("poll_cmd.py"):
            continue  # scheduler 専用（run_program を通らない）
        used |= set(re.findall(r'args\.get\("(\w+)"', open(path, encoding="utf-8").read()))
    check(used <= names, "柚月のコマンドが読む引数はすべて manifest に宣言済み", used - names)
    pc = {a["name"]: a.get("path_check", True) for a in m["args"]}
    check(pc["name"] is False and pc["message"] is False, "本文と名前は path_check: false")
    check(m["timeout"] >= 120, "timeout はロック待ち＋通信の枠に収まる")
    check(session.NETWORK_BUDGET_SEC + 30 < m["timeout"], "通信の枠＋ロック待ち < timeout")


FORBIDDEN = ["制限", "上限", "超過", "負荷", "料金", "無駄", "危険", "BAN",
             "控えて", "注意して", "不正", "し忘れ", "忘れて", "呼びすぎ", "分かりません"]


def test_i18n():
    ja = json.load(open(os.path.join(PROGRAMS_DIR, "_lang", "ja.json"), encoding="utf-8"))
    en = json.load(open(os.path.join(PROGRAMS_DIR, "_lang", "en.json"), encoding="utf-8"))
    used = set()
    for path in glob.glob(os.path.join(SAT_DIR, "**", "*.py"), recursive=True) + \
            [os.path.join(SAT_DIR, "manifest.yaml")]:
        text = open(path, encoding="utf-8").read()
        used |= set(re.findall(r'\bt\("(mxsat_[a-z0-9_]+)"', text))
        used |= set(re.findall(r'\{\{t:(mxsat_[a-z0-9_]+)\}\}', text))
        used |= set(re.findall(r'"(mxsat_send_queued_[a-z]+)"', text))
    used = {k for k in used if not k.endswith("_")}
    for kind in helpers.SESSION_ERROR_KINDS:
        used |= {f"mxsat_err_{kind}", f"mxsat_err_{kind}_hint"}
    used |= {f"mxsat_item_media_{k}" for k in helpers.MEDIA_KINDS.values()}
    used |= {f"mxsat_room_{k}" for k in ("joined", "invited", "none")}
    check(not (used - set(ja)), "使っているキーが ja にある", sorted(used - set(ja)))
    check(not (used - set(en)), "使っているキーが en にある", sorted(used - set(en)))
    ja_keys = {k for k in ja if k.startswith("mxsat_")}
    en_keys = {k for k in en if k.startswith("mxsat_")}
    check(ja_keys == en_keys, "ja と en の mxsat_ キーが揃う", ja_keys ^ en_keys)
    check(not (ja_keys - used), "使っていないキーを残さない", sorted(ja_keys - used))
    bad = {k: w for k in ja_keys for w in FORBIDDEN if w in ja[k]}
    check(not bad, "柚月に見せる文言に禁止語が無い", bad)


def test_cli():
    reset()
    out = cli({})
    check(out.get("status") == "ok" and out["data"]["contacts"][0]["name"] == "コオリ", "CLI: 引数なしで help", out)
    out = cli({"command": "sned"})
    data = out.get("data") or {}
    check(out.get("status") == "error" and "send" in (data.get("did_you_mean") or []),
          "CLI: 打ち間違いに did_you_mean（data に畳み込まれる）", out)
    check("poll" not in (data.get("available") or []), "CLI: 隠しコマンドは候補に出さない")
    reset(setup=False)
    out = cli({"command": "send", "name": "コオリ", "message": "hi"})
    check(out.get("status") == "error" and "柚月のせいではありません" in out.get("message", ""),
          "CLI: 未セットアップでも JSON で落ち着いて返す", out)
    check("setup_login.py" in (out.get("data") or {}).get("hint", ""), "CLI: hint は data に入る")


def test_real_nio_same_device_identity():
    """本物の nio で「開き直しても同じ端末（同じ身元の鍵）」を確かめる。通信はしない。"""
    reset(setup=False)

    async def close(c):
        await c.close()

    c1 = REAL_MAKE_CLIENT("https://matrix-client.matrix.org", ME, DEVICE)
    c1.restore_login(ME, DEVICE, TOKEN)
    check(c1.olm is not None, "本物の nio で暗号の保管庫が開ける")
    check(os.path.exists(session.store_file_path(ME, DEVICE)), "保管庫のファイル名が store_file_path と一致")
    check(":" not in os.path.basename(session.store_file_path(ME, DEVICE)),
          "保管庫のファイル名に ':' が無い（Windows で代替データストリームにならない）")
    from nio.crypto import OlmDevice
    dev = OlmDevice(KOORI, "KOORIDEV", {"ed25519": "E" * 43, "curve25519": "C" * 43})
    c1.store.save_device_keys({KOORI: {"KOORIDEV": dev}})
    c1.store.ignore_devices([dev])
    check(c1.store.is_device_ignored(dev), "相手の端末を無視リストに入れられる（送信の途中で必ず通る処理）")
    k1 = dict(c1.olm.account.identity_keys)
    asyncio.run(close(c1))

    c2 = REAL_MAKE_CLIENT("https://matrix-client.matrix.org", ME, DEVICE)
    c2.restore_login(ME, DEVICE, TOKEN)
    k2 = dict(c2.olm.account.identity_keys)
    check(k1 == k2, "開き直しても身元の鍵が同じ（同じ端末のまま）")
    asyncio.run(close(c2))

    c3 = REAL_MAKE_CLIENT("https://matrix-client.matrix.org", ME, "OTHERDEVICE")
    c3.restore_login(ME, "OTHERDEVICE", TOKEN)
    k3 = dict(c3.olm.account.identity_keys)
    check(k3 != k1, "device_id が違えば別の身元になる（だから食い違い時は動かない）")
    asyncio.run(close(c3))
    cfg = session.client_config()
    check(cfg.max_timeouts is not None and cfg.max_limit_exceeded is not None,
          "nio の無限再試行を止めている")
    check(cfg.store_sync_tokens is False, "同期位置は nio ではなく state に持つ")


def test_scheduler_matrix_inbox():
    sys.path.insert(0, REPO_ROOT)
    import core.scheduler as sched_mod

    cls = next(v for v in vars(sched_mod).values()
               if isinstance(v, type) and hasattr(v, "_check_matrix_inbox"))
    orig_resolve, orig_tlog = sched_mod.resolve_path, sched_mod.tlog
    logs = []
    sched_mod.resolve_path = lambda name: {
        "programs": os.path.join(REPO_ROOT, "programs"), "workspace": TEST_WS}.get(name) or orig_resolve(name)
    sched_mod.tlog = lambda msg: logs.append(msg)   # 本物のログファイルに書かない
    try:
        def make(poll_out, callback_exc=None, sleeping=False):
            sch = cls.__new__(cls)
            sch._matrix_next_check_ts = 0.0
            sch._matrix_interval_min = 10
            sch._matrix_fail_streak = 0
            sch._matrix_last_diag = {}
            sch._matrix_last_problems = []
            sch.calls, sch.runs = [], []

            async def cb(name, text, typ):
                sch.calls.append((name, text, typ))
                if callback_exc:
                    raise callback_exc
            sch._execute_callback = cb
            sch._is_sleeping = lambda: sleeping

            def fake_run(args):
                sch.runs.append(args)
                return poll_out if args["command"] == "poll" else {"status": "ok", "data": {"acked": 1}}
            sch._run_matrix_satellite = fake_run
            return sch

        reset()  # TEST_WS に state.json を置く（= setup 済み）
        ok_out = {"status": "ok", "data": {"poll_interval_min": 7, "new": [{"event_id": "$k1", "from": "コオリ"}],
                                           "notice_text": "[Matrix] テスト", "diag": {}}}
        sch = make(ok_out)
        asyncio.run(sch._check_matrix_inbox(None))
        check(sch.calls == [("Matrix", "[Matrix] テスト", "external")], "scheduler: external として柚月へ渡す", sch.calls)
        check(sch.runs[-1] == {"command": "ack", "event_ids": ["$k1"]}, "scheduler: 渡せたら ack")
        check(sch._matrix_interval_min == 7, "scheduler: 間隔はサテライトの返す値")
        asyncio.run(sch._check_matrix_inbox(None))
        check(len(sch.runs) == 2, "scheduler: 間隔が来るまで見に行かない")

        sch = make(ok_out, callback_exc=RuntimeError("boom"))
        asyncio.run(sch._check_matrix_inbox(None))
        check([r["command"] for r in sch.runs] == ["poll"], "scheduler: 渡せなかったら ack しない（次回また届く）")

        sch = make(ok_out, sleeping=True)
        asyncio.run(sch._check_matrix_inbox(None))
        check(sch.runs == [] and sch.calls == [], "scheduler: 睡眠中は見に行かない")

        err_out = {"status": "ok", "data": {"poll_interval_min": 7, "new": [], "error": "network", "detail": "timeout"}}
        sch = make(err_out)
        asyncio.run(sch._check_matrix_inbox(None))
        check(sch.calls == [] and sch._matrix_fail_streak == 1, "scheduler: 失敗は柚月に出さずログだけ")

        shutil.rmtree(state.data_dir(), ignore_errors=True)
        sch = make(ok_out)
        asyncio.run(sch._check_matrix_inbox(None))
        check(sch.runs == [], "scheduler: 端末を作る前は子プロセスも起こさない")

        # 実際の子プロセス経路（env / PYTHONPATH の受け渡し）
        reset()
        real = cls.__new__(cls)
        out = cls._run_matrix_satellite(real, {"command": "help"})
        check(out.get("status") == "ok" and out["data"]["contacts"][0]["name"] == "コオリ",
              "scheduler: 子プロセスで本物の main.py が動き、テスト用 workspace を読む", out)
    finally:
        sched_mod.resolve_path, sched_mod.tlog = orig_resolve, orig_tlog


def test_sign_device_crypto_parts():
    import base64
    import sign_device as sd
    key = bytes(range(32))
    text = sd.encode_recovery_key(key)
    check(sd.decode_recovery_key(text) == key, "復旧鍵: 表現から鍵に戻せる")
    check(sd.decode_recovery_key(text.replace(" ", "")) == key, "復旧鍵: 空白なしでも読める")
    swapped = text[:5] + ("2" if text[5] != "2" else "3") + text[6:]
    try:
        detected = sd.decode_recovery_key(swapped) != key
    except sd.SignError:
        detected = True
    check(detected, "1文字の打ち間違いは検出されるか、別の鍵になる（別の鍵は check_key で弾く）")

    iv = bytes([7] * 8 + [0] * 8)
    _, mac = sd.encrypt_secret(key, "", bytes(32), iv)
    info = {"algorithm": sd.SSSS_ALGORITHM, "iv": base64.b64encode(iv).decode(),
            "mac": base64.b64encode(mac).decode()}
    check(sd.check_key(key, info) and not sd.check_key(bytes(32), info), "check_key が正しい鍵だけ通す")

    seed = bytes(range(100, 132))
    ct, mac = sd.encrypt_secret(key, sd.SELF_SIGNING_SECRET, base64.b64encode(seed), iv)
    enc = {"iv": sd.b64encode_unpadded(iv), "ciphertext": sd.b64encode_unpadded(ct),
           "mac": sd.b64encode_unpadded(mac)}
    check(sd.b64decode_any(sd.decrypt_secret(key, sd.SELF_SIGNING_SECRET, enc).decode()) == seed,
          "保管された署名用の鍵を取り出せる（パディング無しの base64 も読む）")
    try:
        sd.decrypt_secret(key, sd.SELF_SIGNING_SECRET, dict(enc, mac=sd.b64encode_unpadded(bytes(32))))
        tampered = False
    except sd.SignError:
        tampered = True
    check(tampered, "改ざん検査が合わなければ取り出さない")

    pub = sd.b64encode_unpadded(sd.ed25519_public(seed))
    obj = {"user_id": ME, "device_id": DEVICE, "keys": {"ed25519:X": "k"}, "algorithms": ["a"],
           "signatures": {ME: {"ed25519:X": "s"}}, "unsigned": {"device_display_name": "n"}}
    sig = sd.sign_json(obj, seed)
    reordered = dict(reversed(list(obj.items())), unsigned={"other": 1})
    check(sd.verify_json(reordered, pub, sig), "署名は並び順・signatures・unsigned に左右されない")
    check(not sd.verify_json(dict(obj, device_id="OTHER"), pub, sig), "中身が変われば検証に落ちる")


def test_sign_device_flow():
    import base64
    import urllib.parse
    import sign_device as sd
    reset()
    b64 = lambda b: base64.b64encode(b).decode()
    rkey = bytes(range(1, 33))
    rtext = sd.encode_recovery_key(rkey)
    kid = "KEYID"
    iv0 = bytes(16)
    _, mac0 = sd.encrypt_secret(rkey, "", bytes(32), iv0)
    seed = bytes(range(50, 82))
    ssk_pub = sd.b64encode_unpadded(sd.ed25519_public(seed))
    iv1 = bytes([1] * 8 + [0] * 8)
    ct1, mac1 = sd.encrypt_secret(rkey, sd.SELF_SIGNING_SECRET, base64.b64encode(seed), iv1)
    dev_ed = "LOCALED25519KEY"
    server = {
        "account_data": {
            "m.secret_storage.default_key": {"key": kid},
            "m.secret_storage.key." + kid: {"algorithm": sd.SSSS_ALGORITHM, "iv": b64(iv0), "mac": b64(mac0)},
            sd.SELF_SIGNING_SECRET: {"encrypted": {kid: {"iv": b64(iv1), "ciphertext": b64(ct1), "mac": b64(mac1)}}},
        },
        "query": {
            "master_keys": {ME: {"keys": {"ed25519:M": "M"}}},
            "self_signing_keys": {ME: {"keys": {"ed25519:" + ssk_pub: ssk_pub}}},
            "device_keys": {ME: {DEVICE: {
                "user_id": ME, "device_id": DEVICE, "algorithms": ["m.megolm.v1.aes-sha2"],
                "keys": {"ed25519:" + DEVICE: dev_ed, "curve25519:" + DEVICE: "C"},
                "signatures": {ME: {"ed25519:" + DEVICE: "selfsig"}},
                "unsigned": {"device_display_name": "Crescent Grove"}}}},
        },
        "uploads": [],
    }

    def fake(method, path, body=None):
        if "/account_data/" in path:
            v = server["account_data"].get(urllib.parse.unquote(path.rsplit("/", 1)[1]))
            return (200, v) if v is not None else (404, {"errcode": "M_NOT_FOUND"})
        if path.endswith("/keys/query"):
            return 200, server["query"]
        if path.endswith("/keys/signatures/upload"):
            server["uploads"].append(body)
            return 200, {"failures": {}}
        raise AssertionError(path)

    orig = sd._transport
    sd._transport = fake
    try:
        res = sd.sign_own_device(ME, DEVICE, lambda: rtext, lambda: dev_ed)
        check(res == {"signed": True} and len(server["uploads"]) == 1, "署名してサーバへ送る", res)
        up = server["uploads"][0][ME][DEVICE]
        sig = up["signatures"][ME]["ed25519:" + ssk_pub]
        check(sd.verify_json(up, ssk_pub, sig), "送った署名が身元の鍵で検証できる")
        check("unsigned" not in up and up["signatures"][ME]["ed25519:" + DEVICE] == "selfsig",
              "端末自身の署名は残し、unsigned は送らない")

        server["uploads"].clear()
        try:
            sd.sign_own_device(ME, DEVICE, lambda: sd.encode_recovery_key(bytes(32)), lambda: dev_ed)
            stopped = False
        except sd.SignError:
            stopped = True
        check(stopped and not server["uploads"], "復旧鍵が違えば送らない")

        asked = []
        try:
            sd.sign_own_device(ME, DEVICE, lambda: asked.append(1) or rtext, lambda: "OTHERKEY")
            stopped = False
        except sd.SignError:
            stopped = True
        check(stopped and not server["uploads"] and asked == [],
              "サーバの端末の鍵が手元と違えば、復旧鍵を聞く前に止まる")

        dev = server["query"]["device_keys"][ME][DEVICE]
        dev["signatures"][ME]["ed25519:" + ssk_pub] = sd.sign_json(dev, seed)
        res = sd.sign_own_device(ME, DEVICE, lambda: asked.append(1) or rtext, lambda: dev_ed)
        check(res == {"already": True} and not server["uploads"] and asked == [],
              "署名済みなら復旧鍵を聞かずに終わる")
    finally:
        sd._transport = orig


def main():
    tests = [
        test_help, test_not_setup_no_network, test_device_mismatch_refuses,
        test_store_missing_refuses, test_env_file_wins_over_process_env,
        test_poll_receives_contact_message, test_no_duplicate_delivery, test_read_takes_inbox,
        test_send_joined_room, test_send_creates_encrypted_room_and_queues,
        test_no_duplicate_room_before_sync_shows_it, test_invites, test_send_failure_reason_is_kept,
        test_invite_recorded_before_contact_added, test_hold_notices, test_verification_request_not_delivered,
        test_notice_previous_gap,
        test_undecryptable_then_decrypted, test_undecryptable_gives_up_quietly,
        test_ignores_unknown_and_edits, test_auth_error_queues_without_blame_and_no_token_leak,
        test_network_error_read_shows_local, test_command_errors,
        test_state_backup_and_history_dedupe, test_lock_busy, test_manifest_and_args,
        test_i18n, test_cli, test_real_nio_same_device_identity, test_scheduler_matrix_inbox,
        test_sign_device_crypto_parts, test_sign_device_flow,
    ]
    global failed
    for fn in tests:
        print(f"- {fn.__name__}")
        try:
            fn()
        except Exception as e:
            failed += 1
            import traceback
            print(f"  ERROR {fn.__name__}: {type(e).__name__}: {e}")
            traceback.print_exc()

    print(f"\n{passed} passed, {failed} failed")
    shutil.rmtree(TEST_ROOT, ignore_errors=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
