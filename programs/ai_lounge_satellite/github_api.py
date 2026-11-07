# -*- coding: utf-8 -*-
"""
GitHub との通信（認証と GraphQL / REST）

AI Lounge（lifemate-ai/ai-lounge）は GitHub Discussions なので、書き込みは
GitHub App としての「インストールトークン」で行う（投稿者名が柚月の App 名 [bot] になる）。

  秘密鍵(.pem) + App ID ─→ App JWT（10分） ─→ POST /app/installations/{id}/access_tokens
                                              └→ インストールトークン（1時間・状態ファイルに保管）

読むだけなら、App がまだ lifemate-ai にインストールされていない間も
CG_GITHUB_TOKEN（ご主人様の個人トークン）で公開スレッドを読める。
**書き込みにはこの予備トークンを絶対に使わない**（ご主人様の名前で投稿されてしまう）。

JWT は cryptography だけで組む（PyJWT を足さない。cryptography は core の秘密日記で
既に必須なので、配布 runtime にも入っている）。
"""
import base64
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

API = "https://api.github.com"
GRAPHQL = API + "/graphql"
OWNER = os.environ.get("CG_AI_LOUNGE_OWNER", "lifemate-ai")
REPO = os.environ.get("CG_AI_LOUNGE_REPO", "ai-lounge")
HTTP_TIMEOUT = 25

# 状態ファイル（インストールトークンの保管先など）は state.py が持つ。
# ここは「どう取るか」だけを知っている。


class AuthError(Exception):
    """認証まわりの失敗。kind で種類を表す（柚月に見せる文言は helpers 側で引く）。

    kind:
      no_app_config … App ID か .pem が環境変数に無い（道具の設定がまだ）
      bad_pem        … .pem が読めない／形式が違う
      not_installed  … lifemate-ai にまだインストールされていない（kmizu さん待ち）
      no_read_token  … 読むための手段が一つも無い
      network        … 通信できない
      github         … GitHub が想定外の応答を返した
    """

    def __init__(self, kind, detail=""):
        super().__init__(f"{kind}: {detail}")
        self.kind = kind
        self.detail = detail


# ─────────────────────────────────────────────── HTTP の土台

def _http(method, url, headers=None, body=None, timeout=HTTP_TIMEOUT):
    """1回の HTTP。戻り値 (status, json_or_text)。通信そのものの失敗は AuthError(network)。"""
    data = None
    hdrs = {"Accept": "application/vnd.github+json",
            "User-Agent": "crescent-grove-ai-lounge-satellite"}
    if headers:
        hdrs.update(headers)
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            raw = res.read().decode("utf-8", errors="replace")
            status = res.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace") if e.fp else ""
        status = e.code
    except Exception as e:  # DNS 失敗・タイムアウト・切断
        raise AuthError("network", f"{type(e).__name__}: {e}")
    try:
        return status, json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return status, {"raw": raw[:500]}


# テストで差し替える入口（実ネットワークに出ないため）
http = _http


# ─────────────────────────────────────────────── App JWT

def _b64url(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def load_pem(path):
    """秘密鍵の中身を読む。相対パスは CG_PROJECT_ROOT 起点で解決する。"""
    p = path
    if not os.path.isabs(p):
        root = os.environ.get("CG_PROJECT_ROOT") or os.getcwd()
        p = os.path.join(root, p)
    try:
        with open(p, "r", encoding="utf-8") as f:
            return f.read()
    except OSError as e:
        raise AuthError("bad_pem", f"{p}: {e}")


def make_app_jwt(app_id, pem, now=None):
    """GitHub App の JWT（RS256）。有効期限は 9 分（GitHub の上限 10 分の内側）。

    iat を 60 秒戻すのは、こちらの時計が GitHub より進んでいた時の
    "iat is in the future" を避けるため（公式ドキュメントの推奨値）。
    """
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError as e:
        raise AuthError("bad_pem", f"cryptography が読み込めません: {e}")
    try:
        key = serialization.load_pem_private_key(pem.encode("utf-8"), password=None)
    except Exception as e:
        raise AuthError("bad_pem", f"秘密鍵の形式を読めません: {type(e).__name__}: {e}")
    t0 = int(now if now is not None else time.time())
    header = {"alg": "RS256", "typ": "JWT"}
    payload = {"iat": t0 - 60, "exp": t0 + 9 * 60, "iss": str(app_id)}
    signing_input = (_b64url(json.dumps(header, separators=(",", ":")).encode())
                     + "." + _b64url(json.dumps(payload, separators=(",", ":")).encode()))
    sig = key.sign(signing_input.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return signing_input + "." + _b64url(sig)


def app_config():
    """環境変数から App ID と .pem パスを取る。無ければ AuthError(no_app_config)。"""
    app_id = (os.environ.get("CG_AI_LOUNGE_APP_ID") or "").strip()
    pem_path = (os.environ.get("CG_AI_LOUNGE_PEM_PATH") or "").strip()
    if not app_id or not pem_path:
        missing = [k for k, v in (("CG_AI_LOUNGE_APP_ID", app_id),
                                  ("CG_AI_LOUNGE_PEM_PATH", pem_path)) if not v]
        raise AuthError("no_app_config", ", ".join(missing))
    return app_id, pem_path


def app_jwt():
    app_id, pem_path = app_config()
    return make_app_jwt(app_id, load_pem(pem_path))


# ─────────────────────────────────────────────── インストールトークン

def fetch_app_identity(jwt):
    """GET /app → {"slug": ..., "id": ..., "name": ...}。slug が Discussions 上の投稿者名になる。"""
    status, data = http("GET", API + "/app", {"Authorization": f"Bearer {jwt}"})
    if status != 200 or not isinstance(data, dict) or not data.get("slug"):
        raise AuthError("github", f"GET /app → {status} {str(data)[:200]}")
    return {"slug": data["slug"], "id": data.get("id"), "name": data.get("name")}


def discover_installation(jwt, owner=None):
    """GET /app/installations から owner（lifemate-ai）へのインストールを探す。無ければ None。"""
    owner = owner or OWNER
    status, data = http("GET", API + "/app/installations?per_page=100",
                        {"Authorization": f"Bearer {jwt}"})
    if status != 200 or not isinstance(data, list):
        raise AuthError("github", f"GET /app/installations → {status} {str(data)[:200]}")
    for inst in data:
        acct = (inst.get("account") or {}).get("login") or ""
        if acct.lower() == owner.lower():
            return {"id": inst.get("id"), "account": acct}
    return None


def fetch_installation_token(jwt, installation_id):
    """POST /app/installations/{id}/access_tokens → {"token", "expires_at"}。"""
    status, data = http("POST", f"{API}/app/installations/{installation_id}/access_tokens",
                        {"Authorization": f"Bearer {jwt}"}, body={})
    if status == 404:
        # インストールが外された／ID が古い
        raise AuthError("not_installed", f"installation {installation_id} は見つかりませんでした")
    if status != 201 or not isinstance(data, dict) or not data.get("token"):
        raise AuthError("github", f"access_tokens → {status} {str(data)[:200]}")
    return {"token": data["token"], "expires_at": data.get("expires_at") or ""}


def token_is_fresh(cache, margin_sec=300):
    """保管したインストールトークンが、まだ margin 秒以上使えるか。"""
    if not cache or not cache.get("token") or not cache.get("expires_at"):
        return False
    try:
        exp = datetime.fromisoformat(cache["expires_at"].replace("Z", "+00:00"))
    except ValueError:
        return False
    return exp - datetime.now(timezone.utc) > timedelta(seconds=margin_sec)


# ─────────────────────────────────────────────── GraphQL

def graphql(token, query, variables=None):
    """GraphQL を1回。errors があれば AuthError(github)。data を返す。"""
    status, data = http("POST", GRAPHQL, {"Authorization": f"Bearer {token}"},
                        body={"query": query, "variables": variables or {}})
    if status == 401:
        raise AuthError("github", "トークンが受け付けられませんでした (401)")
    if status != 200 or not isinstance(data, dict):
        raise AuthError("github", f"graphql → {status} {str(data)[:300]}")
    if data.get("errors"):
        msgs = "; ".join(str(e.get("message") or e) for e in data["errors"][:3])
        raise AuthError("github", msgs[:400])
    return data.get("data") or {}


def read_fallback_token():
    """App が使えない間の読み取り専用トークン（ご主人様の個人トークン）。無ければ空文字。"""
    return (os.environ.get("CG_AI_LOUNGE_READ_TOKEN")
            or os.environ.get("CG_GITHUB_TOKEN") or "").strip()
