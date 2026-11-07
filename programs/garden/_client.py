"""庭（clawblox の世界 agent\\garden\\worlds\\garden。2026-11-07 に D:\\garden_lab から移した）への道。

- 庭の URL は CG_GARDEN_URL（既定 http://127.0.0.1:8280）。試験では試験用の庭へ向ける
- session は庭のメモリにしか無く、庭が起動し直すと消える。消えていたら黙って入り直す
  （新しい体は家の前（ポーチの段の前）に家に背を向けて立つ。入り直したことは呼び出し側が一文で伝える）
- 庭の席は一つだけ（max_players=1・出る入口なし）。一度 join したら、その session を
  data/garden_satellite.json に URL ごとに持って使い回す。失くすと次の join は 400 で断られ、
  庭が起動し直すまで入れない（そのときは GardenDown としてカノン向けに記録する）
- /reset には絶対に触らない（庭の物の並びが最初に戻る）
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8280"


class GardenDown(Exception):
    """庭への道がつながらない（庭が止まっている・起動し直している途中など）。"""


class SessionLost(Exception):
    """庭が session を覚えていない（庭が起動し直した）。"""


def base_url():
    url = (os.environ.get("CG_GARDEN_URL") or "").strip() or DEFAULT_URL
    return url.rstrip("/")


def _state_path():
    data = (os.environ.get("CG_DATA_DIR") or "").strip() or "."
    return os.path.join(data, "garden_satellite.json")


def _load_state():
    try:
        with open(_state_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(d):
    path = _state_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def saved_session():
    s = (_load_state().get("sessions") or {}).get(base_url())
    return s.get("session") if isinstance(s, dict) else None


def _remember(session):
    d = _load_state()
    d.setdefault("sessions", {})[base_url()] = {"session": session, "joined": time.strftime("%Y-%m-%d %H:%M:%S")}
    _save_state(d)


def _request(method, path, session=None, body=None, timeout=15.0, raw=False):
    url = base_url() + path
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if session:
        headers["X-Session"] = session
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            payload = r.read()
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode("utf-8", "replace")
        if e.code == 401:
            raise SessionLost(detail)
        raise GardenDown(f"{method} {path} → HTTP {e.code} {detail}")
    except (urllib.error.URLError, OSError) as e:
        raise GardenDown(f"{method} {path} → {e}")
    if raw:
        return payload
    try:
        return json.loads(payload.decode("utf-8")) if payload else {}
    except ValueError as e:
        raise GardenDown(f"{method} {path} → 読めない応答 {e}")


def join(name):
    """新しく入る。庭が session を忘れているときだけ呼ぶ（呼ぶたびに庭に体が一つ増える）。"""
    q = urllib.parse.urlencode({"name": name})
    res = _request("POST", f"/join?{q}")
    session = res.get("session") if isinstance(res, dict) else None
    if not session:
        raise GardenDown(f"join → session が返らなかった {res!r}"[:300])
    _remember(session)
    return session


# 入った直後の体は空から降りてくる途中なので、落ち着くまで待ってから庭を見る
_LANDING_SEC = float(os.environ.get("CG_GARDEN_LANDING_SEC") or 4.0)


def _land():
    if _LANDING_SEC > 0:
        time.sleep(_LANDING_SEC)


class Garden:
    """一回の呼び出しの間の庭との道。session が消えていたら一度だけ黙って入り直す。"""

    def __init__(self, name):
        self.name = name
        self.rejoined = False
        self.session = saved_session()
        if not self.session:
            # 初めての入場は入り直しに数えない
            self.session = join(name)
            _land()

    def _call(self, method, path, body=None, timeout=15.0, raw=False):
        try:
            return _request(method, path, self.session, body, timeout, raw)
        except SessionLost:
            self.session = join(self.name)
            self.rejoined = True
            _land()
            return _request(method, path, self.session, body, timeout, raw)

    def observe(self):
        return self._call("GET", "/observe")

    def send(self, action_type, data):
        return self._call("POST", "/input", {"type": action_type, "data": data})

    def image(self):
        return self._call("GET", "/observe/image", timeout=60.0, raw=True)
