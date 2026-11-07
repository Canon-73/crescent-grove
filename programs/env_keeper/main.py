"""
env_keeper - 環境変数管理サテライト
"""
import json
import sys
import os

from _i18n import t

# 道具側で預かる名前。ログインの署名鍵・パスワードや、CG 自身の置き場所を指す名前は、
# ここからは書き換えない（外から読んだ文に混ざった指示で差し替わると、家の鍵が変わる）。
# 断るときの主語は道具。柚月の使い方は変わらない（自分の API キーは今まで通り登録できる）。
_RESERVED_PREFIXES = ("CG_AUTH_", "CG_DEV_")
_RESERVED_KEYS = {"CG_WORKSPACE", "CG_DATA_DIR", "CG_PROJECT_ROOT", "CG_LANG"}


def reject_reason(key: str, value: str) -> str:
    """受け付けられない組み合わせなら i18n キーを返す。問題なければ空文字。"""
    # Windows の環境変数は大文字小文字を区別しないので、判定は大文字に揃えてから
    upper = key.upper()
    if not upper.startswith("CG_"):
        return "env_keeper_err_prefix"
    if upper.startswith(_RESERVED_PREFIXES) or upper in _RESERVED_KEYS:
        return "env_keeper_err_reserved"
    # 改行が混ざると .env に別の行として書かれてしまう（値は1行のものだけ預かる）
    if any(ch in key for ch in "\r\n=\x00") or any(ch in value for ch in "\r\n\x00"):
        return "env_keeper_err_newline"
    return ""


def main():
    args = json.loads(sys.stdin.read())

    action = args.get("action")
    key = args.get("key")
    value = args.get("value")

    # パスの解決
    workspace = os.environ.get("CG_WORKSPACE", ".")
    base_dir = os.path.abspath(os.path.join(workspace, ".."))
    sys.path.insert(0, base_dir)
    from core.env_manager import EnvManager

    # 引数なし: 一覧と使い方
    if not action:
        keys = EnvManager.get_all_keys()
        key_names = [k["name"] for k in keys] if keys else []
        if key_names:
            key_list = "\n".join(f"  - {k}" for k in key_names)
        else:
            key_list = t("env_keeper_no_keys_yet")
        # usage 文には JSON 例の { } が含まれるので lb / rb で素通しさせる
        msg = t("env_keeper_usage", key_list=key_list, lb="{", rb="}")
        print(json.dumps({"status": "ok", "message": msg}, ensure_ascii=False))
        return

    if action == "set":
        if not key or not value:
            print(json.dumps({"status": "error", "message": t("env_keeper_err_key_value_required")}, ensure_ascii=False))
            return
        reason = reject_reason(key, value)
        if reason:
            print(json.dumps({"status": "error", "message": t(reason, key=key)}, ensure_ascii=False))
            return
        success = EnvManager.set_key(key, value)
        if success:
            # 親（サーバ）側への反映は core/tools.py が env_keeper の成功を見て行う。
            # ここで load_env() を呼ぶと .env を丸ごとこのプロセスに読み込むことになるので呼ばない
            print(json.dumps({"status": "success", "message": t("env_keeper_set_ok", key=key)}, ensure_ascii=False))
        else:
            print(json.dumps({"status": "error", "message": t("env_keeper_set_fail", key=key)}, ensure_ascii=False))
        return

    print(json.dumps({"status": "error", "message": t("env_keeper_err_unknown_action", action=action)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
