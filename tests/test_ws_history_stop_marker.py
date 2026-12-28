# -*- coding: utf-8 -*-
"""
ダッシュボード接続時の履歴再構築（core/routes/ws.py）で差し込む ⏸ の目印のテスト。pytest 不要。

背景（2026-09-16）: 「⏸ ご主人様の発言が届いたので、裏の処理はここで止まりました」が
画面にやたら出ていた。原因は履歴再構築の判定で、通知の user 本文の後に柚月の返事
（assistant）があってもフラグを倒さず、次のご主人様の発言に ⏸ を付けていたこと。
実データ（2330 メッセージ）で旧判定は 144 個、正しくは 0 個だった。

⏸ を付けてよいのは「通知の本文 → （柚月の本文なし） → 別の user」の並びだけ
（agent.py の _stopped_by_owner は履歴に何も足さないので、この並びが止まった跡になる）。
ツール呼び出しだけの assistant と tool 結果はまたいでよい（作業途中で止まった跡）。

実行: venv/Scripts/python.exe tests/test_ws_history_stop_marker.py
ネットワークに出ない。柚月の context_state.json は読まない（一時ファイルに差し替える）。
サーバの lifespan は走らせない（global_agent はフェイク）。
"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

from fastapi.testclient import TestClient  # noqa: E402

import server  # noqa: E402
from core import app_state, auth  # noqa: E402
from core.i18n import init_i18n, t  # noqa: E402
init_i18n({"language": "ja"})
import core.routes.ws as ws_mod  # noqa: E402

PASSED = 0
FAILED = []


def check(name, cond, detail=""):
    global PASSED
    if cond:
        PASSED += 1
        print(f"  ok   {name}")
    else:
        FAILED.append(name)
        print(f"  FAIL {name} {detail}")


MARK = t("agent_interrupted_bg_marker", honorific="ご主人様")

SYS = "[SYSTEM] 現在時刻\n2026年09月16日(火) 10:00:00\n"
NOTICE = {"role": "user",
          "content": SYS + "<external_notice>\n[AI Lounge] 新しい書き込みがあります。\n</external_notice>"}
TASK = {"role": "user", "content": SYS + "<task_notice>\nタスク名: 朝の見回り\n</task_notice>"}


def user(text):
    return {"role": "user", "content": SYS + f"<user_message>{text}</user_message>"}


def yz(text):
    return {"role": "assistant", "content": text}


TOOL_CALL = {"role": "assistant", "content": None,
             "tool_calls": [{"id": "c1", "type": "function",
                             "function": {"name": "read_file", "arguments": "{\"path\": \"x\"}"}}]}
TOOL_RESULT = {"role": "tool", "tool_call_id": "c1", "content": "..."}


# --- フェイクの global_agent（履歴送信の後で触られる最小限） ---
class _FakeCtx:
    def get_token_usage(self):
        return {"used": 0, "max": 1}


class _FakeAgent:
    honorific = "ご主人様"
    agent_name = "test"
    context = _FakeCtx()

    async def _update_debug_context(self):
        return None


_tmpdir = tempfile.mkdtemp(prefix="cg_ws_hist_")
_state_path = Path(_tmpdir) / "context_state.json"
_orig_data_file = ws_mod.data_file
_orig_agent = app_state.global_agent


def _fake_data_file(name):
    if name == "context_state.json":
        return _state_path
    return _orig_data_file(name)


def fetch_items(history):
    """履歴を一時ファイルに書き、/ws に接続して history_batch の items を返す。"""
    _state_path.write_text(json.dumps({"conversation_history": history}, ensure_ascii=False),
                           encoding="utf-8")
    client = TestClient(server.app)
    client.cookies.set(auth.get_cookie_name(), auth.create_session_token())
    with client.websocket_connect("/ws", headers={"origin": "http://localhost:8080"}) as ws:
        first = ws.receive_json()
        assert first["type"] == "history_start", first
        batch = ws.receive_json()
        assert batch["type"] == "history_batch", batch
        end = ws.receive_json()
        assert end["type"] == "history_end", end
        return batch["items"]


def marks(items):
    return [i for i in items if i.get("kind") == "intermediate" and i.get("content") == MARK]


try:
    ws_mod.data_file = _fake_data_file
    app_state.global_agent = _FakeAgent()

    print("[1] 通知 → 柚月の返事 → ご主人様の発言（普通の並び）: ⏸ は付かない")
    items = fetch_items([NOTICE, yz("読みました。あとで返しますね。"), user("おはよう"), yz("おはようございます")])
    check("⏸ なし", marks(items) == [], str(items))
    check("通知は 📨 の目印として出る", any(i.get("kind") == "intermediate" and "📨" in i.get("content", "")
                                        for i in items), str(items))

    print("[2] 通知 → ご主人様の発言（柚月の本文なし）: 止まった跡なので ⏸ が1つ")
    items = fetch_items([NOTICE, user("柚月、ちょっといい？"), yz("はい")])
    check("⏸ が1つ", len(marks(items)) == 1, str(items))
    idx = [i.get("content") for i in items].index(MARK)
    check("⏸ はご主人様の発言の直前", items[idx + 1].get("role") == "user", str(items))

    print("[3] 通知 → ツール呼び出しだけ → tool 結果 → ご主人様の発言: 作業途中で止まった跡なので ⏸")
    items = fetch_items([NOTICE, TOOL_CALL, TOOL_RESULT, user("ただいま"), yz("おかえりなさい")])
    check("⏸ が1つ", len(marks(items)) == 1, str(items))

    print("[4] 通知 → ツール → 柚月の本文 → ご主人様の発言: 返事が出ているので ⏸ なし")
    items = fetch_items([NOTICE, TOOL_CALL, TOOL_RESULT, yz("確認しました"), user("ありがとう")])
    check("⏸ なし", marks(items) == [], str(items))

    print("[5] 通知が続けて2通 → 柚月の返事: 通知同士の間には ⏸ を付けない（1通目に黙っただけ）")
    items = fetch_items([NOTICE, TASK, yz("両方読みました"), user("うん")])
    check("⏸ なし", marks(items) == [], str(items))
    check("📨 と 📅 の目印は両方出る",
          sum(1 for i in items if i.get("kind") == "intermediate") == 2, str(items))

    print("[5b] 通知が2通 → 返事なしでご主人様の発言: 2通目の直後で止まった跡なので ⏸ が1つ")
    items = fetch_items([NOTICE, TASK, user("柚月？"), yz("はい")])
    check("⏸ が1つ", len(marks(items)) == 1, str(items))
    check("⏸ は 📅 の後・ご主人様の発言の前",
          [i.get("content") for i in items].index(MARK) == 2 and items[3].get("role") == "user", str(items))

    print("[5c] 文言は辞書から引けている（{{t:...}} のままではない）")
    check("MARK が翻訳済み", MARK.startswith("⏸") and "{{t:" not in MARK, MARK)

    print("[6] 通知 → 返事 → 発言 × 何度も繰り返す（今回の実例の形）: ⏸ は一度も出ない")
    hist = []
    for k in range(20):
        hist += [NOTICE, yz(f"返事 {k}"), user(f"発言 {k}"), yz(f"応答 {k}")]
    items = fetch_items(hist)
    check("⏸ なし", marks(items) == [], f"{len(marks(items))} 個")

finally:
    ws_mod.data_file = _orig_data_file
    app_state.global_agent = _orig_agent

print()
print(f"passed={PASSED} failed={len(FAILED)}")
if FAILED:
    for n in FAILED:
        print(f"  - {n}")
    sys.exit(1)
