#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""柚月の Matrix 端末を1台だけ作る（カノンが手で実行する。柚月は触らない）。

run_program からは呼ばれない（manifest にも載せない）。

    venv\\Scripts\\python.exe programs\\matrix_satellite\\setup_login.py            初回のログイン
    venv\\Scripts\\python.exe programs\\matrix_satellite\\setup_login.py --status   いまの状態を見る（通信しない）
    venv\\Scripts\\python.exe programs\\matrix_satellite\\setup_login.py --relogin  端末を作り直す（最終手段）

なぜログインをここだけに閉じ込めるか:
Matrix はログインのたびに新しい「端末」を作る。暗号化された部屋では相手が端末ごとに
鍵を配るので、コマンドのたびにログインすると、相手から見て柚月の端末が無限に増える。
ここで1回だけログインし、以後サテライトは同じ device_id と鍵の保管庫で続きから動く。

パスワードは保存しない（ログインに1回使って捨てる）。
"""
import argparse
import asyncio
import getpass
import json
import os
import sys
import urllib.parse
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
# state.py はパスを CG_WORKSPACE から組み立てる。手で叩いたときは dev の workspace を指す
os.environ.setdefault("CG_WORKSPACE", os.path.join(_ROOT, "workspace"))
sys.path.insert(0, os.path.dirname(_HERE))
sys.path.insert(0, _HERE)

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import creds  # noqa: E402
import session  # noqa: E402
import state  # noqa: E402
from helpers import fmt_iso, now_iso  # noqa: E402

DEFAULT_SERVER = "matrix.org"
DEFAULT_DEVICE_NAME = "Crescent Grove"
_UA = "CrescentGrove-MatrixSatellite/1.0"


def discover_homeserver(server):
    """matrix.org のような名前から、実際に繋ぐ URL を .well-known で引く。"""
    if server.startswith(("http://", "https://")):
        return server.rstrip("/")
    url = f"https://{server}/.well-known/matrix/client"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": _UA})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
        base = ((data or {}).get("m.homeserver") or {}).get("base_url")
        if base:
            return base.rstrip("/")
    except Exception:
        pass
    return f"https://{server}"


def full_user_id(text, server):
    s = text.strip()
    if s.startswith("@") and ":" in s:
        return s
    return "@" + s.lstrip("@") + ":" + server


def logout_old_device(homeserver, token):
    """作り直しのとき、古い端末をサーバからログアウトさせる（相手の端末一覧から消える）。"""
    try:
        req = urllib.request.Request(
            homeserver + "/_matrix/client/v3/logout", data=b"{}", method="POST",
            headers={"Authorization": "Bearer " + token,
                     "Content-Type": "application/json", "User-Agent": _UA})
        with urllib.request.urlopen(req, timeout=15):
            return True
    except Exception:
        return False


async def do_login(homeserver, user_id, password, device_name):
    from nio import LoginResponse

    # ログインは保管庫を開かないクライアントで行う（保管庫のファイル名に device_id が要るため）
    login_client = session.make_client(homeserver, user_id)
    try:
        resp = await login_client.login(password, device_name=device_name)
    finally:
        await login_client.close()
    if not isinstance(resp, LoginResponse):
        return None, (f"ログインできませんでした: {getattr(resp, 'status_code', '')} "
                      f"{getattr(resp, 'message', '')}")

    client = session.make_client(homeserver, resp.user_id, resp.device_id)
    try:
        client.restore_login(resp.user_id, resp.device_id, resp.access_token)
        if client.olm is None:
            return None, "暗号の保管庫を開けませんでした（matrix-nio の暗号部品が入っていない可能性）"
        next_batch = ""
        try:
            sync_resp = await asyncio.wait_for(
                client.sync(timeout=0, sync_filter=session.SYNC_FILTER, full_state=True), 60)
            next_batch = getattr(sync_resp, "next_batch", "") or ""
        except Exception:
            pass  # 初回同期は後のコマンドでもできる
        await session.maintain_keys(client)
        return {
            "user_id": resp.user_id,
            "device_id": resp.device_id,
            "access_token": resp.access_token,
            "next_batch": next_batch,
            "keys_uploaded": not client.should_upload_keys,
        }, None
    finally:
        await client.close()


def print_status():
    st = state.load_state()
    cfg = state.load_config()
    vals = creds.load()
    acct = st["account"] or {}
    print("アカウント :", acct.get("user_id") or "（まだログインしていません）")
    print("端末ID     :", acct.get("device_id") or "-", "／ 端末名:", acct.get("device_name") or "-")
    miss = creds.missing(vals)
    print(".env       :", "揃っています" if not miss else "足りません: " + ", ".join(miss))
    try:
        session.check_ready(st)
        print("準備       : OK")
    except session.SessionError as e:
        print("準備       : NG", e.kind, e.detail)
    print("最後に同期 :", fmt_iso(st.get("last_sync_ok")) or "まだ")
    if st.get("last_error"):
        le = st["last_error"]
        print("直近の失敗 :", fmt_iso(le.get("at")), le.get("kind"), le.get("detail"))
    print("連絡先     :", state.config_path())
    for c in cfg["contacts"]:
        print(f"  - {c['name']}  {c['user_id']}  部屋={st['room_status'].get(c['user_id'], 'none')}"
              f"  room_id={st['rooms'].get(c['user_id'], '-')}")
    if not cfg["contacts"]:
        print("  （まだ誰もいません）")
    for p in cfg["problems"]:
        print("  ※", p)
    print("柚月に未配達:", len(st["inbox"]), "／ 送信待ち:", len(st["outbox"]))
    print("鍵待ち     :", len(st["pending_decrypt"]), "／ 読めずに諦めた:", len(st["undecryptable"]))
    for u in st["undecryptable"][-5:]:
        print("  -", u.get("first_seen"), u.get("sender"), u.get("event_id"))
    if st["ignored_invites"]:
        print("連絡先以外からの招待（入っていません）:")
        for rid, v in st["ignored_invites"].items():
            print("  -", fmt_iso(v.get("at")), v.get("inviter"), rid)
    if st["gaps"]:
        print("同期の隙間の疑い:", len(st["gaps"]), "回（最後:", fmt_iso(st["gaps"][-1].get("at")), "）")


def main():
    ap = argparse.ArgumentParser(description="柚月の Matrix 端末を作る")
    ap.add_argument("--status", action="store_true", help="いまの状態を見る（通信しない）")
    ap.add_argument("--relogin", action="store_true", help="端末を作り直す（最終手段）")
    args = ap.parse_args()

    if args.status:
        print_status()
        return 0

    if not session.NIO_READY:
        print("NG: matrix-nio（暗号つき）が入っていません。次を実行してから、もう一度どうぞ:")
        print('  venv\\Scripts\\python.exe -m pip install "matrix-nio[e2e]==0.26.0"')
        return 1

    try:
        with state.matrix_lock(timeout=30):
            return _login_flow(args)
    except state.LockBusy:
        print("NG: いま柚月側で Matrix を使っています。少し待ってからもう一度どうぞ。")
        return 1


def _login_flow(args):
    st = state.load_state()
    acct = st["account"] or {}
    vals = creds.load()

    if acct.get("device_id") and not args.relogin:
        print("すでに端末があります:", acct.get("user_id"), "/", acct.get("device_id"))
        print("  同じ端末で続けるので、ログインし直す必要はありません。")
        print("  状態を見る      : venv\\Scripts\\python.exe programs\\matrix_satellite\\setup_login.py --status")
        print("  端末を作り直す  : ... setup_login.py --relogin")
        print("  （作り直すと、相手からは新しい端末に見えます。古い端末宛の暗号は新しい端末では読めません）")
        return 1

    if args.relogin and acct.get("device_id"):
        print("端末を作り直します。いまの端末:", acct.get("device_id"))
        print("  相手からは新しい端末に見えるので、相手側で確認が要ることがあります。")
        if input("作り直すなら yes と入力: ").strip() != "yes":
            print("やめました。")
            return 1

    server = input(f"サーバ名 [{DEFAULT_SERVER}]: ").strip() or DEFAULT_SERVER
    homeserver = discover_homeserver(server)
    print("  接続先:", homeserver)
    server_name = urllib.parse.urlparse(server).netloc if "://" in server else server

    who = input("柚月のアカウント（@名前:サーバ または 名前だけ）: ").strip()
    if not who:
        print("NG: アカウントが空です。")
        return 1
    user_id = full_user_id(who, server_name)
    device_name = (input(f"端末名（相手の端末一覧に出る名前） [{DEFAULT_DEVICE_NAME}]: ").strip()
                   or DEFAULT_DEVICE_NAME)
    password = getpass.getpass("パスワード（画面には出ません）: ")
    if not password:
        print("NG: パスワードが空です。")
        return 1

    print("ログインしています…")
    result, err = asyncio.run(do_login(homeserver, user_id, password, device_name))
    password = None
    if err:
        print("NG:", err)
        return 1

    old_token = vals.get(creds.TOKEN) if args.relogin else ""
    old_hs = vals.get(creds.HOMESERVER)
    if old_token and old_hs and vals.get(creds.DEVICE) != result["device_id"]:
        ok = logout_old_device(old_hs, old_token)
        print("  古い端末のログアウト:", "OK" if ok else "できませんでした（Element の設定画面から消せます）")

    creds.update_env_file({
        creds.HOMESERVER: homeserver,
        creds.USER: result["user_id"],
        creds.DEVICE: result["device_id"],
        creds.TOKEN: result["access_token"],
    })

    st = state.load_state()
    st["account"] = {
        "user_id": result["user_id"],
        "device_id": result["device_id"],
        "homeserver": homeserver,
        "device_name": device_name,
        "setup_at": now_iso(),
    }
    if result["next_batch"]:
        st["next_batch"] = result["next_batch"]
    if args.relogin and st["pending_decrypt"]:
        # 古い端末宛の暗号は新しい端末の鍵では読めない。カノン向けの記録へ移す
        for p in st["pending_decrypt"]:
            state.push_capped(st["undecryptable"], {
                "event_id": p.get("event_id"), "sender": p.get("sender"),
                "room_id": p.get("room_id"), "first_seen": p.get("first_seen"),
                "gave_up_at": now_iso(), "reason": "relogin",
            }, state.UNDECRYPTABLE_KEEP)
        st["pending_decrypt"] = []
    state.save_state(st)
    created = state.ensure_config_template()

    print("")
    print("OK: 端末を作りました。")
    print("  アカウント :", result["user_id"], "（相手に伝える ID）")
    print("  端末ID     :", result["device_id"])
    print("  端末名     :", device_name)
    print("  鍵の登録   :", "済み" if result["keys_uploaded"] else "次のコマンドで行います")
    print("  .env に CG_MATRIX_HOMESERVER / USER_ID / DEVICE_ID / ACCESS_TOKEN を書きました")
    print("")
    print("次にやること:")
    print("  連絡先を書く:", state.config_path(), "（雛形を置きました）" if created else "")
    print("  状態の確認  : venv\\Scripts\\python.exe programs\\matrix_satellite\\setup_login.py --status")
    print("  鍵の保管庫  :", state.store_dir(), "← 消すと別の端末になるので消さないこと")
    return 0


if __name__ == "__main__":
    sys.exit(main())
