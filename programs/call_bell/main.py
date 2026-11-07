"""
call_bell - 呼び鈴。ご主人様の携帯に、メールで言葉を届けるサテライト

設計: docs/CALL_SATELLITE_DESIGN.md（2026-09-17 カノン決定）

柚月が自分で決めたときに、ご主人様へ言葉を届ける手段。本文は柚月が書き、
この道具は一字も変えずに運ぶ（配達人であって編集者ではない）。

守ること:
- **先に outbox へ書いてから送る。** メールが送れなくても言葉は消えない
  （programs/x_satellite/relay.py と同じ流儀。送信部分はそこからコピーした）
- 送れなかったことは柚月に隠さない（「届いた」と思い込ませない）。ただし主語は道具
- 送れなかった分は、scheduler の定期ジョブ（_check_call_bell_outbox）が
  command="resend" で送り直す。この command は manifest に宣言していないので、
  run_program からは呼べない（柚月の目に入らない裏口）
- 回数の目安・既読・未読の話は柚月に見せない。同じ文の連打は道具側で1通にまとめる
- メールの設定が無い家（配布版の初期状態など）では預からない。あとで設定したときに
  古い言葉が突然届かないようにするため

必要な環境変数（.env / env_keeper）:
    CG_GMAIL_USER          … 送信元 Gmail アドレス（宛先も同じ＝自分宛）
    CG_GMAIL_APP_PASSWORD  … Google の「アプリパスワード」（16桁）
"""
import json
import os
import smtplib
import sys
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

from _i18n import t

JST = timezone(timedelta(hours=9))

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465          # SSL 直結（STARTTLS の 587 より単純）
SMTP_TIMEOUT = 15        # manifest の timeout(45) を圧迫しない長さに保つ

# 同じ文がこの時間内にもう一度来たら、新しく送らずに前の1通として扱う
DEDUP_SECONDS = 10 * 60
# 件名に載せる本文の頭の長さ
SUBJECT_HEAD_MAX = 40
# 書いてから送るまでにこれ以上かかったら、メールに「遅れた」と書き添える
LATE_SECONDS = 5 * 60

_PROG_DIR = os.path.dirname(os.path.abspath(__file__))
_WS = os.environ.get("CG_WORKSPACE", _PROG_DIR)
STATE_DIR = os.path.join(_WS, "program_data", "call_bell")
OUTBOX_DIR = os.path.join(STATE_DIR, "outbox")


def _example(honorific):
    return {"app_name": "call_bell",
            "args": {"message": t("cb_example_message", honorific=honorific)}}


def _env(name):
    return (os.environ.get(name) or "").strip()


def configured():
    return bool(_env("CG_GMAIL_USER") and _env("CG_GMAIL_APP_PASSWORD"))


def _now():
    return datetime.now(JST)


def _profile():
    """(エージェント名, ユーザーの呼び名) を settings.json の profile から読む。

    settings.json は data-root 直下にある（dev はリポジトリ直下、配布版は data-root）。
    CG_DATA_DIR は <data-root>/data なので、その親を見る。読めなければ既定の呼び名。
    """
    candidates = []
    data_dir = _env("CG_DATA_DIR")
    if data_dir:
        candidates.append(os.path.join(os.path.dirname(data_dir), "settings.json"))
    root = _env("CG_PROJECT_ROOT")
    if root:
        candidates.append(os.path.join(root, "settings.json"))
    agent = honorific = ""
    for path in candidates:
        try:
            with open(path, encoding="utf-8") as f:
                prof = (json.load(f) or {}).get("profile") or {}
            agent = ((prof.get("agent") or {}).get("name") or "").strip()
            honorific = ((prof.get("user") or {}).get("honorific") or "").strip()
            break
        except Exception:
            continue
    return (agent or t("cb_default_agent"), honorific or t("cb_default_honorific"))


# ---------------------------------------------------------------- outbox

def _write(path, item):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(item, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _items():
    """outbox の [(path, item), ...] を古い順に返す。壊れた1件で全体を止めない。"""
    out = []
    try:
        names = sorted(os.listdir(OUTBOX_DIR))
    except FileNotFoundError:
        return out
    for name in names:
        if not name.endswith(".json"):
            continue
        path = os.path.join(OUTBOX_DIR, name)
        try:
            with open(path, encoding="utf-8") as f:
                item = json.load(f)
        except Exception:
            continue
        if isinstance(item, dict):
            out.append((path, item))
    return out


def _parse_time(s):
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


# ---------------------------------------------------------------- メール

def _subject(item, agent):
    head = ""
    for line in item["text"].splitlines():
        if line.strip():
            head = line.strip()
            break
    if len(head) > SUBJECT_HEAD_MAX:
        head = head[:SUBJECT_HEAD_MAX] + "…"
    return t("cb_mail_subject", agent=agent, head=head)


def _build_mail(item, user, agent, sent_at):
    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = user
    msg["Subject"] = _subject(item, agent)

    created = _parse_time(item.get("created_at"))
    lines = [
        item["text"],
        "",
        "---",
        t("cb_mail_written", agent=agent,
          time=(created or sent_at).strftime("%Y-%m-%d %H:%M")),
    ]
    if created and (sent_at - created).total_seconds() > LATE_SECONDS:
        lines.append(t("cb_mail_late", time=sent_at.strftime("%Y-%m-%d %H:%M")))
    lines.append(t("cb_mail_qid", qid=item["qid"]))
    lines.append(t("cb_mail_reply_note", agent=agent))
    msg.set_content("\n".join(lines) + "\n")
    return msg


def _deliver(msg, user, password):
    """SMTP 送信の実体。テストではここを差し替える（実ネットワークに出ない）。"""
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT) as server:
        server.login(user, password)
        server.send_message(msg)


def _try_send(path, item, agent):
    """1件送る。結果を outbox に書き戻し、送れたら True。"""
    user = _env("CG_GMAIL_USER")
    password = _env("CG_GMAIL_APP_PASSWORD")
    sent_at = _now()
    item["attempts"] = int(item.get("attempts") or 0) + 1
    try:
        if not user or not password:
            raise RuntimeError("not_configured")
        _deliver(_build_mail(item, user, agent, sent_at), user, password)
    except Exception as e:
        # 鍵が漏れないよう、型と短い説明だけ残す（relay.py と同じ流儀）
        item["mail"] = f"error: {type(e).__name__}"
        item["last_error_at"] = sent_at.isoformat(timespec="seconds")
        _write(path, item)
        return False
    item["mail"] = "sent"
    item["sent_at"] = sent_at.isoformat(timespec="seconds")
    _write(path, item)
    return True


def flush_unsent(agent, skip_path=None):
    """未送信を古い順に送り直す。戻り値: (送れた数, 残った数)。"""
    sent = left = 0
    for path, item in _items():
        if item.get("mail") == "sent" or path == skip_path:
            continue
        if not isinstance(item.get("text"), str) or not item.get("qid"):
            continue
        if _try_send(path, item, agent):
            sent += 1
        else:
            left += 1
    return sent, left


def submit(text, agent):
    """1通受け付ける。戻り値: (送れたか, item)。

    同じ文が DEDUP_SECONDS 以内に来ていたら、新しく作らずにその1通として扱う
    （送れていればそのまま成功、送れていなければもう一度送ってみる）。
    """
    now = _now()
    for path, item in reversed(_items()):
        if item.get("text") != text:
            continue
        created = _parse_time(item.get("created_at"))
        if not created or (now - created).total_seconds() > DEDUP_SECONDS:
            continue
        if item.get("mail") == "sent":
            return True, item
        return _try_send(path, item, agent), item

    os.makedirs(OUTBOX_DIR, exist_ok=True)
    qid = now.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
    item = {
        "qid": qid,
        "created_at": now.isoformat(timespec="seconds"),
        "text": text,
        "mail": "unsent",
        "attempts": 0,
    }
    path = os.path.join(OUTBOX_DIR, qid + ".json")
    _write(path, item)          # **必ず先に書く**
    return _try_send(path, item, agent), item


# ---------------------------------------------------------------- 入出力

def _out(status, message, data=None):
    obj = {"status": status, "message": message}
    if data is not None:
        obj["data"] = data
    print(json.dumps(obj, ensure_ascii=False))


def main():
    try:
        raw = sys.stdin.read().strip()
        args = json.loads(raw) if raw else {}
    except Exception:
        args = {}
    if not isinstance(args, dict):
        args = {}

    agent, honorific = _profile()

    # scheduler 専用の裏口（manifest に無いので run_program からは届かない）
    if args.get("command") == "resend":
        if not configured():
            _out("ok", "not_configured", {"sent": 0, "pending": 0})
            return
        sent, left = flush_unsent(agent)
        _out("ok", "resend", {"sent": sent, "pending": left})
        return

    message = args.get("message")
    if message is None:
        _out("ok", t("cb_help", honorific=honorific), {"example": _example(honorific)})
        return
    if not isinstance(message, str):
        message = json.dumps(message, ensure_ascii=False)
    if not message.strip():
        _out("error", t("cb_empty"), {"example": _example(honorific)})
        return

    if not configured():
        _out("error", t("cb_not_configured", honorific=honorific))
        return

    ok, item = submit(message, agent)
    # 前に送れなかった分も、ついでに送ってみる（定期ジョブが動く前の保険）
    flush_unsent(agent, skip_path=os.path.join(OUTBOX_DIR, item["qid"] + ".json"))

    if ok:
        _out("ok", t("cb_sent", honorific=honorific),
             {"sent_at": item.get("sent_at")})
    else:
        _out("error", t("cb_send_failed", honorific=honorific))


if __name__ == "__main__":
    main()
