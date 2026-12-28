#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""柚月の端末に「本人の署名」を付ける（カノンが手で実行する。柚月は触らない）。

run_program からは呼ばれない（manifest にも載せない）。

    venv\\Scripts\\python.exe programs\\matrix_satellite\\sign_device.py           署名する（復旧鍵を入力）
    venv\\Scripts\\python.exe programs\\matrix_satellite\\sign_device.py --check   いまの署名の状態を見るだけ

なぜ要るか:
Element 系のクライアントは「持ち主が確認していない端末」からの暗号を受け取らない設定にできる
（コオリさん側はこの設定。2026-09-13 に判明）。持ち主の確認とは、アカウントの身元の鍵
（クロス署名）で端末に署名しておくこと。nio にはこの機能が無いので、ここで行う。

やること:
  1. サーバに登録されている柚月の端末の鍵が、手元の鍵の保管庫と一致するか確かめる
     （一致しなければ、復旧鍵を聞く前に止まる）
  2. 復旧鍵を入力してもらい、サーバの記録（m.secret_storage.key.*）と照らして正しいか確かめる
  3. 復旧鍵で、サーバに暗号化して置かれている「端末に署名する鍵」（m.cross_signing.self_signing）を取り出す
  4. 取り出した鍵の公開部分が、サーバに登録された身元の鍵と一致するか確かめる
  5. 端末の鍵に署名し、手元で検証してからサーバへ送る（/keys/signatures/upload）

前提: Element で柚月のアカウントの「復旧」（Get recovery key）を設定済みであること。
復旧鍵も、取り出した署名用の鍵も、画面にもファイルにも残さない。
"""
import argparse
import asyncio
import base64
import getpass
import hashlib
import hmac
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
os.environ.setdefault("CG_WORKSPACE", os.path.join(_ROOT, "workspace"))
sys.path.insert(0, os.path.dirname(_HERE))
sys.path.insert(0, _HERE)

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from Crypto.Cipher import AES  # noqa: E402
from Crypto.Hash import SHA256  # noqa: E402
from Crypto.Protocol.KDF import HKDF  # noqa: E402
from Crypto.PublicKey import ECC  # noqa: E402
from Crypto.Signature import eddsa  # noqa: E402

import creds  # noqa: E402
import session  # noqa: E402
import state  # noqa: E402

B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
SSSS_ALGORITHM = "m.secret_storage.v1.aes-hmac-sha2"
SELF_SIGNING_SECRET = "m.cross_signing.self_signing"
_UA = "CrescentGrove-MatrixSatellite/1.0"


class SignError(Exception):
    """署名しないで止まる理由（カノン向けの日本語）。"""


# ------------------------------------------------------------------ 暗号の部品

def b64decode_any(s):
    """パディングの有無どちらでも読む（仕様上どちらもありうる）。"""
    s = s.strip()
    return base64.b64decode(s + "=" * (-len(s) % 4))


def b64encode_unpadded(b):
    return base64.b64encode(b).decode("ascii").rstrip("=")


def decode_recovery_key(text):
    """
    復旧鍵（仕様の「暗号鍵の共通表現」）から32バイトの鍵を取り出す。
    base58 で [0x8B, 0x01] + 鍵32バイト + パリティ1バイト（それまでの全バイトの XOR）。空白は無視する。
    """
    s = "".join(text.split())
    if not s:
        raise SignError("復旧鍵が空です。")
    num = 0
    for ch in s:
        i = B58_ALPHABET.find(ch)
        if i < 0:
            raise SignError("復旧鍵に使われない文字が入っています（打ち間違いの可能性）。")
        num = num * 58 + i
    raw = num.to_bytes((num.bit_length() + 7) // 8, "big") if num else b""
    raw = b"\x00" * (len(s) - len(s.lstrip("1"))) + raw
    if len(raw) != 35 or raw[:2] != b"\x8b\x01":
        raise SignError("復旧鍵の形になっていません（長さか先頭が合いません）。")
    parity = 0
    for b in raw:
        parity ^= b
    if parity != 0:
        raise SignError("復旧鍵の検査用の値が合いません（打ち間違いの可能性）。")
    return raw[2:34]


def encode_recovery_key(key):
    """decode_recovery_key の逆（テスト用）。"""
    raw = b"\x8b\x01" + key
    parity = 0
    for b in raw:
        parity ^= b
    raw += bytes([parity])
    num = int.from_bytes(raw, "big")
    s = ""
    while num:
        num, r = divmod(num, 58)
        s = B58_ALPHABET[r] + s
    s = "1" * (len(raw) - len(raw.lstrip(b"\x00"))) + s
    return " ".join(s[i:i + 4] for i in range(0, len(s), 4))


def _derive(key, name):
    """HKDF-SHA256（salt は 0 が32バイト、info は秘密の名前）で AES 鍵と MAC 鍵を作る。"""
    aes_key, mac_key = HKDF(key, 32, b"\x00" * 32, SHA256, num_keys=2,
                            context=name.encode("utf-8"))
    return aes_key, mac_key


def _aes_ctr(key, iv, data):
    return AES.new(key, AES.MODE_CTR, nonce=b"", initial_value=iv).encrypt(data)


def encrypt_secret(key, name, plaintext, iv):
    """m.secret_storage.v1.aes-hmac-sha2 の暗号化（鍵の検査値の計算とテストに使う）。"""
    aes_key, mac_key = _derive(key, name)
    ciphertext = _aes_ctr(aes_key, iv, plaintext)
    mac = hmac.new(mac_key, ciphertext, hashlib.sha256).digest()
    return ciphertext, mac


def check_key(key, key_info):
    """復旧鍵が m.secret_storage.key.* の記録と合うか（0 が32バイトを名前 "" で暗号化した MAC と比べる）。"""
    iv = b64decode_any(key_info["iv"])
    _, mac = encrypt_secret(key, "", b"\x00" * 32, iv)
    return hmac.compare_digest(mac, b64decode_any(key_info["mac"]))


def decrypt_secret(key, name, encrypted):
    aes_key, mac_key = _derive(key, name)
    ciphertext = b64decode_any(encrypted["ciphertext"])
    mac = hmac.new(mac_key, ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(mac, b64decode_any(encrypted["mac"])):
        raise SignError("保管されている署名用の鍵を、この復旧鍵では開けませんでした（改ざん検査が合いません）。")
    return _aes_ctr(aes_key, b64decode_any(encrypted["iv"]), ciphertext)


def canonical_json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def ed25519_public(seed):
    return ECC.construct(curve="Ed25519", seed=seed).public_key().export_key(format="raw")


def sign_json(obj, seed):
    """仕様の Signing JSON: signatures と unsigned を除いた正準 JSON に Ed25519 で署名する。"""
    body = {k: v for k, v in obj.items() if k not in ("signatures", "unsigned")}
    sig = eddsa.new(ECC.construct(curve="Ed25519", seed=seed), "rfc8032").sign(canonical_json(body))
    return b64encode_unpadded(sig)


def verify_json(obj, public_b64, signature_b64):
    body = {k: v for k, v in obj.items() if k not in ("signatures", "unsigned")}
    pub = eddsa.import_public_key(b64decode_any(public_b64))
    try:
        eddsa.new(pub, "rfc8032").verify(canonical_json(body), b64decode_any(signature_b64))
        return True
    except ValueError:
        return False


# ------------------------------------------------------------------ サーバとのやり取り

_VALS = {}


def _transport(method, path, body=None):
    """HTTP を行う唯一の場所。テストはここを差し替える。戻り値 (status, dict)。"""
    url = _VALS[creds.HOMESERVER] + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": "Bearer " + _VALS[creds.TOKEN],
        "Content-Type": "application/json",
        "User-Agent": _UA,
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")
        except Exception:
            return e.code, {}


def _q(s):
    return urllib.parse.quote(s, safe="")


def get_account_data(user_id, event_type):
    status, data = _transport("GET", f"/_matrix/client/v3/user/{_q(user_id)}/account_data/{_q(event_type)}")
    if status == 404:
        return None
    if status != 200:
        raise SignError(f"サーバから記録を読めませんでした（{event_type}: HTTP {status} {data.get('errcode', '')}）。")
    return data


def query_keys(user_id):
    status, data = _transport("POST", "/_matrix/client/v3/keys/query", {"device_keys": {user_id: []}})
    if status != 200:
        raise SignError(f"サーバから鍵の情報を読めませんでした（HTTP {status} {data.get('errcode', '')}）。")
    return data


def _single_key(key_obj):
    keys = list((key_obj or {}).get("keys", {}).values())
    return keys[0] if len(keys) == 1 else None


def owner_signed(query, user_id, device_id):
    ssk_pub = _single_key(query.get("self_signing_keys", {}).get(user_id))
    dev = (query.get("device_keys", {}).get(user_id) or {}).get(device_id) or {}
    sig = ((dev.get("signatures") or {}).get(user_id) or {}).get(f"ed25519:{ssk_pub}") if ssk_pub else None
    return bool(sig and verify_json(dev, ssk_pub, sig))


# ------------------------------------------------------------------ 本体

def sign_own_device(user_id, device_id, ask_recovery_key, local_ed25519):
    """
    端末に本人の署名を付ける。戻り値 {"signed": True} / {"already": True}。止まるときは SignError。

    ask_recovery_key: 復旧鍵の文字列を返す関数（サーバ側の確認が済んでから呼ぶ）
    local_ed25519:    手元の鍵の保管庫にある、この端末の ed25519 公開鍵を返す関数
    """
    query = query_keys(user_id)
    ssk_pub = _single_key(query.get("self_signing_keys", {}).get(user_id))
    if not query.get("master_keys", {}).get(user_id) or not ssk_pub:
        raise SignError("柚月のアカウントに身元の鍵がまだありません。Element で「Get recovery key」まで済んでいるか確かめてください。")
    device = (query.get("device_keys", {}).get(user_id) or {}).get(device_id)
    if not device:
        raise SignError(f"サーバに端末 {device_id} が見つかりません。")

    server_ed = (device.get("keys") or {}).get(f"ed25519:{device_id}")
    if not server_ed or server_ed != local_ed25519():
        raise SignError("サーバにある端末の鍵が、手元の鍵の保管庫と一致しません。念のため署名しません。")

    if owner_signed(query, user_id, device_id):
        return {"already": True}

    default = get_account_data(user_id, "m.secret_storage.default_key")
    key_id = (default or {}).get("key")
    if not key_id:
        raise SignError("復旧の設定がサーバに見つかりません。Element で「Get recovery key」まで済んでいるか確かめてください。")
    key_info = get_account_data(user_id, f"m.secret_storage.key.{key_id}") or {}
    if key_info.get("algorithm") != SSSS_ALGORITHM:
        raise SignError(f"復旧の方式がこのスクリプトの対応外です（{key_info.get('algorithm')}）。")
    stored = get_account_data(user_id, SELF_SIGNING_SECRET) or {}
    encrypted = (stored.get("encrypted") or {}).get(key_id)
    if not encrypted:
        raise SignError("署名用の鍵が、復旧鍵で開ける形でサーバに保管されていません。")

    key = decode_recovery_key(ask_recovery_key())
    if key_info.get("iv") and key_info.get("mac") and not check_key(key, key_info):
        raise SignError("復旧鍵が合いません。控えた復旧鍵をもう一度確かめてください。")
    seed = b64decode_any(decrypt_secret(key, SELF_SIGNING_SECRET, encrypted).decode("ascii"))
    key = None
    if len(seed) != 32 or b64encode_unpadded(ed25519_public(seed)) != ssk_pub:
        raise SignError("取り出した署名用の鍵が、登録されている身元の鍵と一致しません。署名しません。")

    signature = sign_json(device, seed)
    seed = None
    signed = {k: v for k, v in device.items() if k != "unsigned"}
    sigs = {u: dict(v) for u, v in (device.get("signatures") or {}).items()}
    sigs.setdefault(user_id, {})[f"ed25519:{ssk_pub}"] = signature
    signed["signatures"] = sigs
    if not verify_json(signed, ssk_pub, signature):
        raise SignError("作った署名を手元で検証できませんでした。送りません。")

    status, resp = _transport("POST", "/_matrix/client/v3/keys/signatures/upload",
                              {user_id: {device_id: signed}})
    if status != 200 or resp.get("failures"):
        raise SignError(f"サーバが署名を受け付けませんでした（HTTP {status} {json.dumps(resp.get('failures') or resp, ensure_ascii=False)[:300]}）。")
    return {"signed": True}


def local_identity(st):
    """手元の鍵の保管庫から、この端末の ed25519 公開鍵を読む（通信しない）。"""
    with state.matrix_lock(timeout=30):
        client = session.open_client(st)
        try:
            return client.olm.account.identity_keys["ed25519"]
        finally:
            asyncio.run(client.close())


def print_report(user_id):
    query = query_keys(user_id)
    has_master = bool(query.get("master_keys", {}).get(user_id))
    has_ssk = bool(_single_key(query.get("self_signing_keys", {}).get(user_id)))
    print("身元の鍵       :", "あり" if has_master else "なし")
    print("端末に署名する鍵:", "あり" if has_ssk else "なし")
    for dev_id, dev in (query.get("device_keys", {}).get(user_id) or {}).items():
        name = (dev.get("unsigned") or {}).get("device_display_name")
        mark = "あり" if owner_signed(query, user_id, dev_id) else "なし"
        print(f"  端末 {dev_id}「{name}」本人の署名: {mark}")


def main():
    ap = argparse.ArgumentParser(description="柚月の端末に本人の署名を付ける")
    ap.add_argument("--check", action="store_true", help="いまの署名の状態を見るだけ")
    args = ap.parse_args()

    vals = creds.load()
    miss = creds.missing(vals)
    if miss:
        print("NG: .env に Matrix の接続情報が足りません:", ", ".join(miss))
        return 1
    _VALS.update(vals)
    st = state.load_state()
    acct = st["account"] or {}
    user_id, device_id = acct.get("user_id"), acct.get("device_id")
    if not user_id or not device_id:
        print("NG: 端末がまだ作られていません（setup_login.py を先に実行）。")
        return 1

    try:
        if args.check:
            print_report(user_id)
            return 0
        print("サーバの記録と手元の鍵を確かめています…")
        result = sign_own_device(
            user_id, device_id,
            ask_recovery_key=lambda: getpass.getpass("復旧鍵（画面には出ません。空白はあってもなくても大丈夫）: "),
            local_ed25519=lambda: local_identity(st),
        )
    except SignError as e:
        print("NG:", e)
        return 1
    except session.SessionError as e:
        print("NG: 手元の鍵の保管庫を開けませんでした:", e.kind, e.detail)
        return 1

    if result.get("already"):
        print("OK: この端末には、もう本人の署名が付いています。")
    else:
        print("OK: 端末「" + (acct.get("device_name") or device_id) + "」に本人の署名を付けました。")
    print("")
    print_report(user_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
