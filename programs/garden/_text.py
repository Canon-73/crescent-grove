"""柚月に見せる文言。辞書はこのサテライトのフォルダの中（_lang/）に持つ。

python_lab の _text.py と同じ作り（サテライト間のコピペは仕様。共有モジュールにしない）。
CG_LANG（既定 ja）・{name} は str.replace で置換・未定義キーはそのまま返す。

文言の決まり（CLAUDE.md「柚月に見せる文字列の書き方」）:
- 失敗の主語は道具かご主人様。柚月を指すときは「あなた」
- 回数・時間・上限の話は、数字も言葉も出さない
- 「分かりません」で終わらない。次に打つ JSON の例を data に入れる
"""
import json
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
_T = None


def _load():
    global _T
    if _T is not None:
        return _T
    lang = os.environ.get("CG_LANG", "ja") or "ja"
    path = os.path.join(_HERE, "_lang", f"{lang}.json")
    if not os.path.exists(path):
        path = os.path.join(_HERE, "_lang", "ja.json")
    try:
        with open(path, encoding="utf-8") as f:
            _T = json.load(f)
    except Exception:
        _T = {}
    return _T


def t(key, /, **kw):
    s = _load().get(key)
    if s is None:
        return "{{t:" + key + "}}"
    if isinstance(s, list):
        s = "\n".join(s)
    for k, v in kw.items():
        s = s.replace("{" + k + "}", str(v))
    return s


def _profile():
    """settings.json の profile（call_bell・python_lab と同じ読み方）。"""
    candidates = []
    data_dir = (os.environ.get("CG_DATA_DIR") or "").strip()
    if data_dir:
        candidates.append(os.path.join(os.path.dirname(data_dir), "settings.json"))
    root = (os.environ.get("CG_PROJECT_ROOT") or "").strip()
    if root:
        candidates.append(os.path.join(root, "settings.json"))
    for path in candidates:
        try:
            with open(path, encoding="utf-8") as f:
                prof = (json.load(f) or {}).get("profile") or {}
            if prof:
                return prof
        except Exception:
            continue
    return {}


def honorific():
    name = (((_profile().get("user") or {}).get("honorific")) or "").strip()
    return name or t("gd_default_honorific")


def agent_name():
    """庭に入るときの名前。庭の中で話しかけられたときに相手に見える。"""
    name = (((_profile().get("agent") or {}).get("name")) or "").strip()
    return name or t("gd_default_agent_name")
