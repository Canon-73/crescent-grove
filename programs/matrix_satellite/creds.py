# -*- coding: utf-8 -*-
"""
Matrix の接続情報（.env の CG_MATRIX_*）

  CG_MATRIX_HOMESERVER    接続先（例: https://matrix-client.matrix.org）
  CG_MATRIX_USER_ID       柚月のアカウント（例: @yuzuki:matrix.org）
  CG_MATRIX_DEVICE_ID     setup_login.py が作った端末の ID
  CG_MATRIX_ACCESS_TOKEN  その端末の合言葉。**出力にもログにも絶対に載せない**

.env を os.environ より優先して読む。
稼働中のサーバは起動時の .env しか持っていないので、setup_login.py でログインした直後
（あるいは作り直した直後）に os.environ を優先すると、古い端末の情報で動いてしまう。
.env は setup_login.py が書く唯一の正なので、ファイルに揃っていればそちらを使う。
"""
import os

HOMESERVER = "CG_MATRIX_HOMESERVER"
USER = "CG_MATRIX_USER_ID"
DEVICE = "CG_MATRIX_DEVICE_ID"
TOKEN = "CG_MATRIX_ACCESS_TOKEN"
ALL_KEYS = (HOMESERVER, USER, DEVICE, TOKEN)

_HERE = os.path.dirname(os.path.abspath(__file__))


def env_file_path():
    """dev の .env（workspace の1つ上）。CG_WORKSPACE が無いときはリポジトリ直下。"""
    ws = os.environ.get("CG_WORKSPACE")
    if ws:
        return os.path.join(os.path.dirname(os.path.abspath(ws)), ".env")
    return os.path.join(os.path.dirname(os.path.dirname(_HERE)), ".env")


def _parse_env_file(path):
    """core/env_manager.py の load_env と同じ読み方（python-dotenv に依存しない）。"""
    out = {}
    if not os.path.exists(path):
        return out
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, val = line.split("=", 1)
                key, val = key.strip(), val.strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                    val = val[1:-1]
                out[key] = val
    except Exception:
        return {}
    return out


def load():
    """4つの値を返す。.env に全部揃っていればそれを、欠けていれば os.environ で補う。"""
    file_vals = _parse_env_file(env_file_path())
    vals = {}
    for k in ALL_KEYS:
        v = (file_vals.get(k) or "").strip()
        if not v:
            v = (os.environ.get(k) or "").strip()
        vals[k] = v
    return vals


def missing(vals):
    return [k for k in ALL_KEYS if not vals.get(k)]


def update_env_file(updates, path=None):
    """
    .env の該当キーを置き換え、無ければ末尾に足す（他の行には触らない）。
    setup_login.py 専用。一時ファイルに書き切ってから置き換える。
    """
    path = path or env_file_path()
    lines = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            lines = f.read().splitlines()
    done = set()
    for i, line in enumerate(lines):
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        key = s.split("=", 1)[0].strip()
        if key in updates:
            lines[i] = f"{key}={updates[key]}"
            done.add(key)
    for key, val in updates.items():
        if key not in done:
            lines.append(f"{key}={val}")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def scrub(text, vals=None):
    """文字列からアクセストークンを伏せる（最後の砦。出力の直前に通す）。"""
    if not isinstance(text, str):
        return text
    vals = vals if vals is not None else load()
    token = vals.get(TOKEN) or ""
    if len(token) >= 8 and token in text:
        text = text.replace(token, "***")
    return text
