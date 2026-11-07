"""カノン向けの記録。柚月の目には入らない。

- logs/garden.log … 入り直し・つながらなかったことなどを1行ずつ追記する
- logs/garden_problem.json … 道具の不調を「キー」ごとに持つ。同じキーの道がまた通ったら消す
  毎日 12:30 の番犬（scripts/backup_watchdog.ps1）が読んで、赤い窓でカノンに知らせる
- 柚月を起こす通知はしない
"""
import json
import os
import time


def _logs_dir():
    data = (os.environ.get("CG_DATA_DIR") or "").strip()
    root = os.path.dirname(data) if data else (os.environ.get("CG_PROJECT_ROOT") or ".")
    return os.path.join(root, "logs")


def log_path():
    return os.path.join(_logs_dir(), "garden.log")


def problem_path():
    return os.path.join(_logs_dir(), "garden_problem.json")


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def log(msg):
    """記録に1行足す。失敗しても道具の動きは止めない。"""
    try:
        os.makedirs(_logs_dir(), exist_ok=True)
        with open(log_path(), "a", encoding="utf-8") as f:
            f.write(f"[{_now()}] {msg}\n")
    except OSError:
        pass


def _read():
    try:
        with open(problem_path(), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(d):
    path = problem_path()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def problem(key, message):
    """問題を記録する。書けたら True（柚月に「ご主人様に伝えておきますね」と言ってよいのはこのときだけ）。"""
    log(f"問題 {key}: {message}")
    try:
        os.makedirs(_logs_dir(), exist_ok=True)
        d = _read()
        item = d.get(key) if isinstance(d.get(key), dict) else {}
        d[key] = {"message": message, "first": item.get("first") or _now(), "last": _now()}
        _write(d)
        return True
    except OSError:
        return False


def resolve(key):
    """同じキーの道がまた通ったら、その問題を消す。"""
    d = _read()
    if key not in d:
        return
    d.pop(key, None)
    try:
        if d:
            _write(d)
        else:
            os.remove(problem_path())
        log(f"解決 {key}")
    except OSError:
        pass
