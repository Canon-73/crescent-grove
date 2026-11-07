"""
通知マーカー（📅 スケジュール実行 / 📨 外部通知 / 🌙 Moonbeat / 🌐 OpenClaw）を UI へ流す順番の回帰テスト。

実行: venv\\Scripts\\python.exe tests\\test_notice_marker_order.py
（pytest 不要・自前ランナー。柚月サーバは起動しない・ネットワークに出ない。
 core/startup.py を import せず、ソースを ast で読むだけ）

背景: スケジュール経路（X・Matrix・AI Lounge・home_studio・OpenBotCity の通知もここを通る）で、
マーカーの broadcast が process_message の「後」にあった。ライブ表示では
「ステップ1 → ステップ2 → 📅マーカー → 最終応答」の順に並び、何への反応か読めなくなるうえ、
ストリーム済みの最終応答の吹き出しをマーカー文で上書きしていた。
リロード時の履歴組み立て（core/routes/ws.py）は正しい順なので、リロードすると直って見える。
一度直したのに再発したので、ここで順番を固定する（2026-09-13）。
"""
import ast
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STARTUP = os.path.join(REPO_ROOT, "core", "startup.py")

# マーカー文の目印（broadcast の content に含まれる文字列）
MARKERS = {
    "スケジュール（daily/once）": "スケジュール実行",
    # 外部通知（X・Matrix・AI Lounge・home_studio・OpenBotCity）は同じ broadcast の中で
    # external_marker() に分岐する（core/notice_marker.py）。📅 と呼ばないことを固定する
    "外部通知（external）": "external_marker(",
    "Moonbeat": "🌙 [Moonbeat]",
    "OpenClaw city_event": "🌐 [OpenClaw:",
    # 周囲の話をまとめて渡すターン。以前は画面へ何も流しておらず、柚月が動いていても
    # リロードするまで表示が増えなかった（2026-10-02）。マーカーごと消えたらここで落ちる。
    "OpenClaw 周囲の話（まとめ）": "CITY_DIGEST_MARKER",
}


def _read_startup():
    with open(STARTUP, encoding="utf-8") as f:
        return f.read()


def _broadcast_payload(node):
    """app_state.broadcast({...}) の辞書を返す。それ以外は None。"""
    if not isinstance(node, ast.Call):
        return None
    f = node.func
    if not (isinstance(f, ast.Attribute) and f.attr == "broadcast"):
        return None
    if not node.args or not isinstance(node.args[0], ast.Dict):
        return None
    return node.args[0]


def _dict_get(d, key):
    for k, v in zip(d.keys, d.values):
        if isinstance(k, ast.Constant) and k.value == key:
            return v
    return None


def _src(node, text):
    return ast.get_source_segment(text, node) or ""


def _events(text):
    """ソース全体から (行, 種別, 詳細) を行順に並べる。
    種別: marker / process / response"""
    tree = ast.parse(text)
    out = []
    for node in ast.walk(tree):
        payload = _broadcast_payload(node)
        if payload is not None:
            typ = _dict_get(payload, "type")
            typ = typ.value if isinstance(typ, ast.Constant) else None
            content = _dict_get(payload, "content")
            content_src = _src(content, text) if content is not None else ""
            if typ == "intermediate":
                for label, needle in MARKERS.items():
                    if needle in content_src:
                        out.append((node.lineno, "marker", label))
            elif typ == "response":
                out.append((node.lineno, "response", ""))
            continue
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "process_message"):
            out.append((node.lineno, "process", ""))
    out.sort()
    return out


def test_each_marker_comes_before_its_processing():
    text = _read_startup()
    events = _events(text)
    for label in MARKERS:
        hits = [i for i, e in enumerate(events) if e[1] == "marker" and e[2] == label]
        assert hits, f"{label} のマーカー broadcast が core/startup.py に見つからない"
        for i in hits:
            # マーカーの次に来るのは process_message でなければならない。
            # 先に response が来る＝マーカーが処理の後ろに流れている（再発）。
            nxt = next((e for e in events[i + 1:] if e[1] in ("process", "response")), None)
            assert nxt is not None, f"{label}: マーカーの後に処理が無い（{events[i][0]}行）"
            assert nxt[1] == "process", (
                f"{label}: マーカー（{events[i][0]}行）が process_message より後ろにある。"
                f"次に来ているのは {nxt[1]}（{nxt[0]}行）")


def test_schedule_marker_keeps_turn_time():
    """時刻を落とすとマーカーの吹き出しが「今」の時刻に化ける。"""
    text = _read_startup()
    tree = ast.parse(text)
    found = False
    for node in ast.walk(tree):
        payload = _broadcast_payload(node)
        if payload is None:
            continue
        content = _dict_get(payload, "content")
        if content is not None and "スケジュール実行" in _src(content, text):
            found = True
            assert _dict_get(payload, "time") is not None, "スケジュールのマーカーに time が無い"
    assert found


def test_external_marker_is_headline_not_schedule():
    """外部通知のマーカーは「📨 通知の1行目」で、スケジュール実行とは呼ばない。"""
    sys.path.insert(0, REPO_ROOT)
    from core.notice_marker import external_marker, EXTERNAL_MARKER_PREFIX
    body = "[X] 自分宛ての返信が届いています。\n\n@someone（誰か）\n「こんにちは」"
    m = external_marker(body, "X")
    assert m == EXTERNAL_MARKER_PREFIX + "[X] 自分宛ての返信が届いています。", m
    assert "スケジュール実行" not in m
    # 本文が空なら発信元名で埋める（何も出ないよりまし）
    assert external_marker("", "Matrix") == EXTERNAL_MARKER_PREFIX + "[Matrix]"
    # 先頭の空行は飛ばす・長い行は切る
    assert external_marker("\n\n" + "あ" * 100, "X").endswith("…")
    assert len(external_marker("あ" * 100, "X")) == len(EXTERNAL_MARKER_PREFIX) + 60


def test_external_marker_in_startup_and_ws_share_helper():
    """ライブ表示（startup.py）とリロード（ws.py）が同じ helper を使い、文言がずれない。"""
    for rel in ("core/startup.py", "core/routes/ws.py"):
        with open(os.path.join(REPO_ROOT, rel), encoding="utf-8") as f:
            src = f.read()
        assert "from core.notice_marker import external_marker" in src, f"{rel}: helper を import していない"
        assert "external_marker(" in src, f"{rel}: helper を使っていない"


def main():
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except AssertionError as e:
            failed += 1
            print(f"  FAIL {name}: {e}")
        except Exception as e:
            failed += 1
            print(f"  ERR  {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
