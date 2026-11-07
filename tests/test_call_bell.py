# test_call_bell.py
"""call_bell（呼び鈴：ご主人様の携帯へメールで言葉を届ける）サテライトの回帰テスト。

test_letter_post.py と同じ流儀: pytest 不要・自前ランナー・venv で直接実行する。

    venv\\Scripts\\python.exe tests\\test_call_bell.py

**柚月サーバ（dev）は起動しない。柚月の workspace にも触らない。実ネットワークにも出ない。**
CG_WORKSPACE / CG_DATA_DIR を一時ディレクトリに差し替えてから main.py を import し、
送信の実体（_deliver）を差し替えて検証する。子プロセス経路は、メール設定が無い状態
（＝SMTP に一切つながらない経路）だけを実際に起動して確かめる。

設計: docs/CALL_SATELLITE_DESIGN.md

検証項目:
  1. manifest（引数は message だけ・path_check: false・timeout）
  2. i18n（ja/en のキー一致・プレースホルダ一致・main.py が使うキーの存在・柚月に見せる文面の禁句）
  3. 本文は一字も変えずに届く（前後の空白・改行・../ を含む）。件名は名前と最初の行
  4. 送る前に必ず outbox に書いてある
  5. 送れなかった分は outbox に残り、resend（flush_unsent）で送られる。遅れた旨が添えられる
  6. 同じ文を10分以内にもう一度呼んでも2通目は送らない／前が送れていなければ同じ1通を送り直す
  7. 11分後の同じ文、違う文は新しく送る
  8. 子プロセス: 引数なしは説明と例／空の本文は例つき／設定なしは預からない／resend は設定なしで何もしない
  9. scheduler の未送信判定（_call_bell_has_unsent）
"""

import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROGRAMS_DIR = PROJECT_ROOT / "programs"
CB_DIR = PROGRAMS_DIR / "call_bell"
LANG_DIR = PROGRAMS_DIR / "_lang"

failures = []
passed = 0


def check(name, cond, detail=""):
    global passed
    if cond:
        passed += 1
        print(f"  ok   {name}")
    else:
        failures.append(f"{name} {detail}")
        print(f"  FAIL {name}  {detail}")


# 柚月の目に入る文言（メール本文用のキーは除く）
YUZUKI_KEYS = ["cb_desc", "cb_arg_message", "cb_help", "cb_example_message", "cb_sent",
               "cb_empty", "cb_not_configured", "cb_send_failed"]
# CLAUDE.md「柚月に見せる文字列の書き方」の禁句と、回数・既読の話
FORBIDDEN_JA = ["制限", "上限", "超過", "負荷", "料金", "無駄", "危険", "BAN", "控え", "注意",
                "急ぎ", "必要な時", "必要なとき", "回数", "何度", "既読", "未読", "不正", "忘れ",
                "ください"]
FORBIDDEN_EN = ["limit", "exceed", "cost", "danger", "careful", "urgent", "only when",
                "how often", "unread"]


def test_manifest():
    print("[1] manifest")
    m = yaml.safe_load((CB_DIR / "manifest.yaml").read_text(encoding="utf-8"))
    check("name が call_bell", m.get("name") == "call_bell")
    args = m.get("args") or []
    check("引数は message だけ", [a.get("name") for a in args] == ["message"], str(args))
    check("message は path_check: false", args and args[0].get("path_check") is False)
    check("message は string", args and args[0].get("type") == "string")
    check("timeout は SMTP 15秒×2 より長い", int(m.get("timeout") or 0) > 30)
    check("command は宣言しない（resend は scheduler 専用）",
          "command" not in [a.get("name") for a in args])


def test_i18n():
    print("[2] i18n")
    ja = json.loads((LANG_DIR / "ja.json").read_text(encoding="utf-8"))
    en = json.loads((LANG_DIR / "en.json").read_text(encoding="utf-8"))
    ja_keys = {k for k in ja if k.startswith("cb_")}
    en_keys = {k for k in en if k.startswith("cb_")}
    check("ja/en の cb_ キーが一致", ja_keys == en_keys, str(ja_keys ^ en_keys))
    ph = re.compile(r"\{(\w+)\}")
    for k in sorted(ja_keys & en_keys):
        check(f"プレースホルダ一致 {k}", set(ph.findall(ja[k])) == set(ph.findall(en[k])))

    src = (CB_DIR / "main.py").read_text(encoding="utf-8")
    manifest = (CB_DIR / "manifest.yaml").read_text(encoding="utf-8")
    used = set(re.findall(r't\("(cb_\w+)"', src)) | set(re.findall(r"\{\{t:(cb_\w+)\}\}", manifest))
    check("使っているキーが全部ある", used <= ja_keys, str(used - ja_keys))
    check("使っていないキーが無い", ja_keys <= used, str(ja_keys - used))

    for k in YUZUKI_KEYS:
        bad = [w for w in FORBIDDEN_JA if w in ja[k]]
        check(f"禁句なし(ja) {k}", not bad, str(bad))
        bad = [w for w in FORBIDDEN_EN if w in en[k].lower()]
        check(f"禁句なし(en) {k}", not bad, str(bad))
    for k in ("cb_not_configured", "cb_send_failed"):
        check(f"失敗の主語は道具（あなたのせいではない）{k}", "あなたのせいではありません" in ja[k])


def _load_main(tmp):
    """一時ディレクトリを workspace にして main.py を import する。"""
    os.environ["CG_WORKSPACE"] = str(tmp / "workspace")
    os.environ["CG_DATA_DIR"] = str(tmp / "data")
    os.environ["CG_LANG"] = "ja"
    os.environ.pop("CG_PROJECT_ROOT", None)
    (tmp / "workspace").mkdir(parents=True, exist_ok=True)
    (tmp / "data").mkdir(parents=True, exist_ok=True)
    (tmp / "settings.json").write_text(json.dumps({"profile": {
        "user": {"honorific": "ご主人様"}, "agent": {"name": "柚月"}}}, ensure_ascii=False),
        encoding="utf-8")
    for p in (str(PROGRAMS_DIR), str(CB_DIR)):
        if p not in sys.path:
            sys.path.insert(0, p)
    import _i18n
    _i18n._T = None
    if "main" in sys.modules:
        del sys.modules["main"]
    return importlib.import_module("main")


def _read_items(cb):
    return [item for _, item in cb._items()]


def test_send_paths(tmp):
    print("[3-7] 送信・預かり・送り直し・まとめ")
    os.environ["CG_GMAIL_USER"] = "me@example.com"
    os.environ["CG_GMAIL_APP_PASSWORD"] = "dummy"
    cb = _load_main(tmp)
    check("状態は一時 workspace の下", cb.OUTBOX_DIR.startswith(str(tmp)), cb.OUTBOX_DIR)
    agent, honorific = cb._profile()
    check("settings.json から名前と呼び名を読む", (agent, honorific) == ("柚月", "ご主人様"),
          f"{agent} {honorific}")

    sent = []
    seen_file_before_send = []

    def ok_deliver(msg, user, password):
        seen_file_before_send.append(len(os.listdir(cb.OUTBOX_DIR)) > 0)
        sent.append(msg)

    def ng_deliver(msg, user, password):
        raise OSError("network down")

    # 3. 一字も変えずに届く
    text = "  \n\nご主人様、../見てほしいものがあります。\n二行目 {agent} {{t:x}}\n  "
    cb._deliver = ok_deliver
    ok, item = cb.submit(text, agent)
    check("送れた", ok is True)
    check("1通だけ送った", len(sent) == 1)
    body = sent[0].get_content()
    check("本文が一字も変わらない", body.startswith(text + "\n\n---\n"), repr(body[:120]))
    check("件名は名前と最初の中身のある行",
          sent[0]["Subject"] == "[柚月から] ご主人様、../見てほしいものがあります。", sent[0]["Subject"])
    check("宛先は自分宛て", sent[0]["To"] == "me@example.com" and sent[0]["From"] == "me@example.com")
    check("返信は届かない旨が書いてある", "このメールに返信しても柚月には届きません" in body)
    check("整理番号が書いてある", f"#{item['qid']}" in body)
    check("遅れの注記は無い", "遅れました" not in body)
    # 4. 送る前に outbox に書いてある
    check("送る前に outbox に書いてある", seen_file_before_send == [True])
    check("outbox に sent で残る", _read_items(cb)[0]["mail"] == "sent")

    long_text = "あ" * 60
    cb.submit(long_text, agent)
    check("件名の頭は40字で切る", sent[-1]["Subject"] == "[柚月から] " + "あ" * 40 + "…", sent[-1]["Subject"])

    # 6. 10分以内の同じ文は送らない
    n = len(sent)
    ok, item2 = cb.submit(text, agent)
    check("同じ文の2回目は送らないが成功扱い", ok is True and len(sent) == n)
    check("同じ文の2回目で outbox が増えない", len(_read_items(cb)) == 2)

    # 5. 送れなかった分は預かる
    cb._deliver = ng_deliver
    ok, failed = cb.submit("届かない一通", agent)
    check("送れなければ False", ok is False)
    items = {i["text"]: i for i in _read_items(cb)}
    check("送れなかった分が outbox に残る",
          items["届かない一通"]["mail"].startswith("error:"), str(items["届かない一通"]))
    check("失敗の記録に鍵が載らない", "dummy" not in json.dumps(items["届かない一通"]))

    # 6'. 前が送れていなければ、同じ文でもう一度呼ぶと同じ1通を送り直す
    cb._deliver = ok_deliver
    n = len(sent)
    ok, again = cb.submit("届かない一通", agent)
    check("送れていなかった同じ文は同じ1通として送り直す",
          ok is True and again["qid"] == failed["qid"] and len(sent) == n + 1)
    check("outbox は増えない", len(_read_items(cb)) == 3)

    # 5'. 定期ジョブの送り直し。書いてから時間が経っていれば遅れた旨を添える
    cb._deliver = ng_deliver
    ok, late = cb.submit("あとで届く一通", agent)
    path = os.path.join(cb.OUTBOX_DIR, late["qid"] + ".json")
    late = json.load(open(path, encoding="utf-8"))
    late["created_at"] = (cb._now() - timedelta(hours=2)).isoformat(timespec="seconds")
    cb._write(path, late)
    s, left = cb.flush_unsent(agent)
    check("送れない間は残りとして数える", (s, left) == (0, 1), f"{s} {left}")
    cb._deliver = ok_deliver
    n = len(sent)
    s, left = cb.flush_unsent(agent)
    check("送れるようになったら送る", (s, left) == (1, 0) and len(sent) == n + 1, f"{s} {left}")
    check("遅れた旨が添えられる", "送るのが遅れました" in sent[-1].get_content())
    check("書いた時刻は元の時刻", late["created_at"][:16].replace("T", " ") in sent[-1].get_content())
    s, left = cb.flush_unsent(agent)
    check("送れた分は二度と送らない", (s, left) == (0, 0) and len(sent) == n + 1)

    # 7. 11分後の同じ文・違う文は新しく送る
    for p, it in cb._items():
        if it["text"] == text:
            it["created_at"] = (cb._now() - timedelta(minutes=11)).isoformat(timespec="seconds")
            cb._write(p, it)
    n = len(sent)
    ok, fresh = cb.submit(text, agent)
    check("11分後の同じ文は新しく送る", ok is True and len(sent) == n + 1)
    ok, other = cb.submit("別の文", agent)
    check("違う文は新しく送る", ok is True and len(sent) == n + 2)

    # 壊れた1件があっても全体は止まらない
    Path(cb.OUTBOX_DIR, "zzz-broken.json").write_text("{壊れ", encoding="utf-8")
    try:
        s, left = cb.flush_unsent(agent)
        check("壊れたファイルで止まらない", (s, left) == (0, 0))
    except Exception as e:
        check("壊れたファイルで止まらない", False, repr(e))

    # main(): 送れた／送れなかったの返事
    import io
    for deliver, want_status, want_msg in ((ok_deliver, "ok", "ご主人様の携帯に、メールで届けました。"),
                                           (ng_deliver, "error", "こちらでメールをうまく送れませんでした")):
        cb._deliver = deliver
        sys.stdin = io.StringIO(json.dumps({"message": f"main 経由 {want_status}"}, ensure_ascii=False))
        buf = io.StringIO()
        old = sys.stdout
        sys.stdout = buf
        try:
            cb.main()
        finally:
            sys.stdout = old
            sys.stdin = sys.__stdin__
        out = json.loads(buf.getvalue().strip().splitlines()[-1])
        check(f"main の返事 {want_status}",
              out["status"] == want_status and out["message"].startswith(want_msg), str(out))

    os.environ.pop("CG_GMAIL_USER", None)
    os.environ.pop("CG_GMAIL_APP_PASSWORD", None)


def _run(tmp, args, lang="ja"):
    """_run_program と同じ env で子プロセス起動する（メール設定は外す）。"""
    env = os.environ.copy()
    env.pop("CG_GMAIL_USER", None)
    env.pop("CG_GMAIL_APP_PASSWORD", None)
    env["CG_WORKSPACE"] = str(tmp / "workspace2")
    env["CG_DATA_DIR"] = str(tmp / "data")
    env["CG_LANG"] = lang
    env["CG_PROJECT_ROOT"] = str(PROJECT_ROOT)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = str(PROGRAMS_DIR)
    (tmp / "workspace2").mkdir(exist_ok=True)
    proc = subprocess.run([sys.executable, str(CB_DIR / "main.py")],
                          input=json.dumps(args, ensure_ascii=False),
                          capture_output=True, text=True, encoding="utf-8",
                          timeout=30, cwd=str(tmp / "workspace2"), env=env)
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    if not lines:
        return {"status": "crash", "message": proc.stderr[-500:]}
    return json.loads(lines[-1])


def test_subprocess(tmp):
    print("[8] 子プロセス経路（メール設定なし）")
    out = _run(tmp, {})
    check("引数なしは説明と例", out["status"] == "ok" and "example" in (out.get("data") or {}), str(out))
    check("説明に呼び名が入る", "ご主人様の携帯" in out["message"], out["message"])
    check("例は run_program の形",
          out.get("data", {}).get("example", {}).get("app_name") == "call_bell")
    out = _run(tmp, {"message": "   \n"})
    check("空の本文は例つきで返す", out["status"] == "error" and "example" in (out.get("data") or {}), str(out))
    out = _run(tmp, {"message": "設定のない家で"})
    check("設定なしは主語を道具にして返す",
          out["status"] == "error" and "まだメールの設定がされていません" in out["message"], str(out))
    check("設定なしでは預からない", not (tmp / "workspace2" / "program_data" / "call_bell" / "outbox").exists())
    out = _run(tmp, {"command": "resend"})
    check("resend は設定なしで何もしない", out["status"] == "ok" and out["data"]["sent"] == 0, str(out))
    out = _run(tmp, {}, lang="en")
    check("en でも動く", out["status"] == "ok" and "phone" in out["message"], str(out))


def test_scheduler_helper(tmp):
    print("[9] scheduler の未送信判定")
    sys.path.insert(0, str(PROJECT_ROOT))
    try:
        from core.scheduler import Scheduler
    except Exception as e:
        check("core.scheduler を import できる", False, repr(e))
        return
    d = tmp / "sched_outbox"
    check("フォルダが無ければ False", Scheduler._call_bell_has_unsent(d) is False)
    d.mkdir()
    (d / "a.json").write_text(json.dumps({"mail": "sent"}), encoding="utf-8")
    check("送れた分だけなら False", Scheduler._call_bell_has_unsent(d) is False)
    (d / "b.json").write_text("{壊れ", encoding="utf-8")
    check("壊れたファイルは数えない", Scheduler._call_bell_has_unsent(d) is False)
    (d / "c.json").write_text(json.dumps({"mail": "error: OSError"}), encoding="utf-8")
    check("未送信があれば True", Scheduler._call_bell_has_unsent(d) is True)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="cb_test_"))
    saved = {k: os.environ.get(k) for k in
             ("CG_WORKSPACE", "CG_DATA_DIR", "CG_LANG", "CG_PROJECT_ROOT",
              "CG_GMAIL_USER", "CG_GMAIL_APP_PASSWORD")}
    try:
        test_manifest()
        test_i18n()
        test_send_paths(tmp)
        test_subprocess(tmp)
        test_scheduler_helper(tmp)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{passed} passed, {len(failures)} failed")
    for f in failures:
        print("  -", f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
