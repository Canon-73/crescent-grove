"""柚月の会話履歴（assistant 発話）の読点を規則で間引く（検算・一括適用用の CLI）。

規則本体は core/touten.py（LLM 投入直前の常時間引きと同じもの）。ここはその検算と、
稼働中サーバの履歴へ一括で当てるための道具。

背景: 8/21 の vision-exp 切替で助詞直後の「、」が増え、履歴に固定された文体を
現行モデルが真似る強化ループに入った。柚月本人の許可（2026-09-13 17:57）のもと、
会話コンテキスト内の柚月の発話から読点だけを間引く。読点以外には触らない。
2026-09-13 に 1,596 件へ適用（密度 5.25 → 3.24）。一晩で効いたが翌日には戻ったので、
恒久策は core/touten.py を _filter_conversation_history で常時かける方式（settings.json の
context.thin_assistant_touten）。この CLI は検算と、必要なら保存済み履歴を揃えるために残す。

触らないもの: user/tool メッセージ、記憶ファイル、logs/full の原文、要約層。

使い方:
    python -X utf8 scripts/thin_touten.py --calibrate           # logs/full で日別の前後密度
    python -X utf8 scripts/thin_touten.py --sample 2026-09-13   # その日の変換例を表示
    python -X utf8 scripts/thin_touten.py --plan                # 履歴ファイルで件数と密度を試算
    venv\\Scripts\\python.exe -X utf8 scripts/thin_touten.py --apply   # 稼働中サーバへ WS で適用

--apply は DEBUG 用 WebSocket の edit_message（楽観ロック付き・柚月のターンと排他）を 1 件ずつ送る。
1 件ごとに履歴の保存とトークン再計算が走るので約 3 秒/件かかる（1,557 件で 84 分）。
"""
import glob
import json
import os
import re
import shutil
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from core.touten import thin  # noqa: E402

LOG_DIR = os.path.join(ROOT, "workspace", "logs", "full")
STATE = os.path.join(ROOT, "data", "context_state.json")
JA = re.compile(r"[ぁ-んァ-ン一-龥ー]")


def density(s: str) -> float:
    ja = len(JA.findall(s))
    return 100 * s.count("、") / ja if ja else 0.0


def _day_texts(day: str) -> list[str]:
    p = os.path.join(LOG_DIR, f"{day}_full.jsonl")
    out = []
    with open(p, encoding="utf-8") as f:
        for line in f:
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            if d.get("type") == "assistant_message" and d.get("content"):
                out.append(d["content"])
    return out


def calibrate() -> None:
    days = ["2026-06-14", "2026-06-15", "2026-06-16", "2026-07-10", "2026-08-10",
            "2026-08-25", "2026-09-05", "2026-09-10", "2026-09-12", "2026-09-13"]
    print("日付         前     後   消した割合")
    for day in days:
        before = "".join(_day_texts(day))
        after = "".join(thin(t) for t in _day_texts(day))
        b, a = before.count("、"), after.count("、")
        print(f"{day}  {density(before):5.2f}  {density(after):5.2f}  {100*(b-a)/max(b,1):5.1f}%")


def sample(day: str, n: int = 6) -> None:
    texts = [t for t in _day_texts(day) if len(t) > 150]
    step = max(1, len(texts) // n)
    for t in texts[::step][:n]:
        print("--- 前 ---")
        print(t[:400])
        print("--- 後 ---")
        print(thin(t)[:400])
        print()


def _text_of(content) -> str:
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return content or ""


def plan(state_path: str = STATE) -> list[tuple[int, str, str]]:
    """履歴ファイルから (index, 現本文, 間引き後本文) の一覧を作る。変更の無いものは含めない。"""
    d = json.load(open(state_path, encoding="utf-8"))
    h = d["conversation_history"]
    edits = []
    for i, m in enumerate(h):
        if m.get("role") != "assistant":
            continue
        text = _text_of(m.get("content"))
        if not text:
            continue
        new = thin(text)
        if new != text:
            assert new.replace("、", "") == text.replace("、", ""), "読点以外が変わった"
            edits.append((i, text, new))
    return edits


def _print_plan(edits, state_path: str = STATE) -> None:
    d = json.load(open(state_path, encoding="utf-8"))
    h = d["conversation_history"]
    before = "".join(_text_of(m.get("content")) for m in h if m.get("role") == "assistant")
    after_map = {i: new for i, _, new in edits}
    after = "".join(after_map.get(i, _text_of(m.get("content"))) for i, m in enumerate(h)
                    if m.get("role") == "assistant")
    print(f"履歴メッセージ数: {len(h)}  編集対象: {len(edits)} 件")
    print(f"読点: {before.count('、')} → {after.count('、')}   密度: {density(before):.2f} → {density(after):.2f}")


def apply(edits) -> None:
    """稼働中サーバの /ws/debug へ edit_message を1件ずつ送る（楽観ロック付き）。"""
    from dotenv import load_dotenv  # type: ignore
    load_dotenv(os.path.join(ROOT, ".env"))
    from core import auth  # type: ignore
    import websocket  # websocket-client

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = os.path.join(ROOT, "data", f"context_state.before_thin_touten_{stamp}.json")
    shutil.copy2(STATE, backup)
    print("バックアップ:", backup)

    cookie = f"{auth.get_cookie_name()}={auth.create_session_token()}"
    ws = websocket.create_connection("ws://127.0.0.1:8080/ws/debug", cookie=cookie, timeout=60)
    # 接続直後にデバッグ情報が1本届くことがある
    ws.settimeout(3)
    try:
        ws.recv()
    except Exception:
        pass
    ws.settimeout(60)

    ok = stale = fail = 0
    import time
    t0 = time.time()
    for n, (idx, old, new) in enumerate(edits, 1):
        if n % 50 == 0 or n == 1:
            print(f"  {n}/{len(edits)} 件目 idx={idx} 経過 {time.time()-t0:.0f}s", flush=True)
        ws.send(json.dumps({"type": "edit_message", "history_idx": idx,
                            "new_content": new, "expected_content": old}, ensure_ascii=False))
        while True:
            r = json.loads(ws.recv())
            if r.get("type") == "edit_result":
                break
        if r.get("success"):
            ok += 1
        elif r.get("stale"):
            stale += 1
            print(f"  skip(stale) idx={idx}: {r.get('message')}")
        else:
            fail += 1
            print(f"  FAIL idx={idx}: {r.get('message')}")
    ws.close()
    print(f"適用 {ok} 件 / 不一致で見送り {stale} 件 / 失敗 {fail} 件")


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--calibrate" in args:
        calibrate()
    elif "--sample" in args:
        sample(args[args.index("--sample") + 1])
    elif "--plan" in args:
        _print_plan(plan())
    elif "--apply" in args:
        e = plan()
        _print_plan(e)
        apply(e)
    else:
        print(__doc__)
