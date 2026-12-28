# -*- coding: utf-8 -*-
"""
庭へ出ている間の本体側の決まり（core/garden_mode.py）のテスト。設計は docs/GARDEN_MODE_DESIGN.md。

本物の庭（agent\\garden）にも LLM にも出ない（サテライトの呼び出しは偽物に差し替える）。
置き場（data/garden_presence.json・data/garden_held.json）は一時フォルダへ向けるので、本物の data/ は触らない。
実行: venv\\Scripts\\python.exe tests\\test_garden_mode.py（pytest 不要・自前ランナー）
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

os.environ.setdefault("CG_TEST_LOG", "1")  # テストの記録をサーバのコンソールログに混ぜない
TEST_DIR = tempfile.mkdtemp(prefix="garden_mode_test_")

from core import garden_mode as gm  # noqa: E402
import core.tools as tools  # noqa: E402

gm.DATA_DIR_OVERRIDE = TEST_DIR
_published = {"v": True}
gm.published = lambda: _published["v"]
_answers = {"v": True}
gm._garden_answers = lambda: _answers["v"]

OK = "[garden] status: ok\n庭の様子です。"
ERR = "[garden] status: error\n庭への道がうまくつながりませんでした。"


class FakeGarden:
    """programs/garden の代わり。呼ばれた引数を覚えて、決めた答えを返す"""
    def __init__(self, answer=OK):
        self.answer = answer
        self.calls = []

    async def __call__(self, args):
        self.calls.append(args)
        return self.answer


def fresh():
    """置き場を空にして、家にいる状態から始める"""
    for f in os.listdir(TEST_DIR):
        os.remove(os.path.join(TEST_DIR, f))
    gm.reset_cache()
    gm._collectors.clear()
    gm.set_deliverer(None)
    gm.set_checker(None)
    _published["v"] = True
    _answers["v"] = True


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def names(defs):
    return [d["function"]["name"] for d in defs]


# ---------------------------------------------------------------- テスト

def test_home_tools_have_enter_only_when_published():
    fresh()
    n = names(tools.get_tool_definitions())
    assert "go_to_garden" in n, n
    assert not any(x in n for x in gm.GARDEN_TOOLS), n
    assert "read_file" in n
    _published["v"] = False
    n = names(tools.get_tool_definitions())
    assert "go_to_garden" not in n


def test_enter_swaps_tools_entirely():
    fresh()
    g = FakeGarden()
    r = run(gm.intercept("go_to_garden", {}, g))
    assert g.calls == [{"command": "enter"}], g.calls
    assert "庭に出ました" in r and "まとめて渡します" in r
    assert gm.is_in_garden()
    assert sorted(names(tools.get_tool_definitions())) == sorted(gm.GARDEN_TOOLS)
    saved = json.load(open(os.path.join(TEST_DIR, "garden_presence.json"), encoding="utf-8"))
    assert saved["in_garden"] is True and saved.get("since")


def test_enter_failure_stays_home():
    fresh()
    r = run(gm.intercept("go_to_garden", {}, FakeGarden(ERR)))
    assert r == ERR
    assert not gm.is_in_garden()


def test_enter_when_not_published():
    fresh()
    _published["v"] = False
    g = FakeGarden()
    r = run(gm.intercept("go_to_garden", {}, g))
    assert g.calls == [] and not gm.is_in_garden()
    assert "ご主人様に伝えておきますね" in r


def test_state_survives_restart():
    fresh()
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    gm.reset_cache()  # 再起動の代わり（ファイルから読み直す）
    assert gm.is_in_garden()


def test_home_tools_blocked_in_garden():
    fresh()
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    g = FakeGarden()
    for name, args in (("read_file", {"path": "x"}), ("run_program", {"app_name": "OpenBotCity"}), ("schedule_task", {})):
        r = run(gm.intercept(name, args, g))
        assert r and "家に戻ってから使えます" in r and "leave_garden" in r, (name, r)
    assert g.calls == []
    r = run(gm.intercept("go_to_garden", {}, g))
    assert "いまは庭にいます" in r and g.calls == []


def test_agent_lets_garden_answer_home_tools():
    """庭にいる間の家の道具と leave_garden は、本体の手前の見張り（記憶の介入・雑記帳の1ターン1回・体力）を通さず
    庭の決まりに答えさせる（2026-11-08 朝、庭で呼んだ note_quill が雑記帳の見張りに先に断られていた）"""
    from core.agent import Agent
    fresh()
    alone = Agent._garden_answers_alone
    assert not alone("run_program") and not alone("go_to_garden") and not alone("leave_garden")  # 家にいる間はいつもどおり
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    for n in ("run_program", "read_file", "go_to_garden", "leave_garden"):
        assert alone(n), n
    for n in ("garden_look", "garden_act", "garden_view", "garden_help"):
        assert not alone(n), n
    # 雑記帳の見張りの断り文に「上限」の書き方を戻さない
    src = open(os.path.join(REPO_ROOT, "core", "agent.py"), encoding="utf-8").read()
    i = src.index("elif _is_note_quill and note_quill_used_this_turn:")
    block = src[i:src.index("elif (_is_life_action", i)]
    assert "次の返事でもう一度送れば" in block, block
    for bad in ("1回まで", "上限", "制限"):
        assert bad not in block.split("result = (", 1)[1], bad


def test_garden_tools_blocked_at_home():
    fresh()
    g = FakeGarden()
    r = run(gm.intercept("garden_act", {"actions": []}, g))
    assert "go_to_garden" in r and g.calls == []
    assert run(gm.intercept("leave_garden", {}, g)).startswith("いまは家にいます")
    r = run(gm.intercept("run_program", {"app_name": "garden", "args": {"command": "enter"}}, g))
    assert "go_to_garden" in r and g.calls == []
    # いつもの道具は素通し（None）
    assert run(gm.intercept("read_file", {"path": "x"}, g)) is None


def test_garden_tools_call_satellite():
    fresh()
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    g = FakeGarden()
    acts = [{"do": "Pickup", "name": "Block_6"}]
    run(gm.intercept("garden_look", {}, g))
    run(gm.intercept("garden_act", {"actions": acts}, g))
    run(gm.intercept("garden_view", {"mode": "behind"}, g))
    run(gm.intercept("garden_view", {}, g))
    run(gm.intercept("garden_help", {}, g))
    assert g.calls == [{"command": "look"}, {"command": "act", "actions": acts},
                       {"command": "view", "mode": "behind"}, {"command": "view"}, {"command": "help"}], g.calls


def test_leave_hides_body_in_garden():
    """leave_garden で庭の体を隠してもらう（2026-11-11 カノン「庭に居ない時でも柚月のモデルが残ったまま」）。
    庭の側がうまく受け取れなくても、家には戻る"""
    fresh()
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    g = FakeGarden()
    r = run(gm.intercept("leave_garden", {}, g))
    assert g.calls == [{"command": "leave"}], g.calls
    assert r.startswith("家に戻りました") and not gm.is_in_garden(), r

    class Raising:
        async def __call__(self, args):
            raise RuntimeError("down")
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    r = run(gm.intercept("leave_garden", {}, Raising()))
    assert r.startswith("家に戻りました") and not gm.is_in_garden(), r
    r = run(gm.intercept("go_to_garden", {}, FakeGarden()))
    run(gm.intercept("leave_garden", {}, FakeGarden(ERR)))
    assert not gm.is_in_garden()


def test_hold_and_deliver_in_one_bundle():
    fresh()
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    gm.hold("X", "[X] @someone から返信", "external")
    gm.hold("OpenBotCity", "[city_event:dm_message] Koori: こんにちは", "city_event")
    gm.hold("朝の日記", "日記を書く時間です", "daily")
    gm.register_collector(lambda: "広場で誰かが歌っている")
    got = []

    async def deliver(text):
        got.append(text)
    gm.set_deliverer(deliver)
    gm.set_checker(lambda head: any(head in t for t in got))

    async def scenario():
        # 庭にいる間は渡さない
        assert await gm.deliver_held() is False and got == []
        r = await gm.intercept("leave_garden", {}, FakeGarden())
        assert "家に戻りました" in r and "このあとまとめて渡します" in r, r
        assert not gm.is_in_garden()
        await asyncio.sleep(0.05)  # 戻ったあとに予約した渡しが走る
    run(scenario())
    assert len(got) == 1, got
    b = got[0]
    assert "（4 件・" in b, b
    for s in ("@someone から返信", "Koori: こんにちは", "決まったタスク「朝の日記」", "広場で誰かが歌っている"):
        assert s in b, (s, b)
    assert b.index("@someone") < b.index("Koori") < b.index("朝の日記")
    assert gm.held_items() == []
    assert "家に戻ったとき" not in gm.header_line()


def test_deliver_failure_keeps_box():
    fresh()
    gm.hold("X", "返信", "external")

    async def broken(text):
        raise RuntimeError("渡す途中で止まった")
    gm.set_deliverer(broken)
    assert run(gm.deliver_held()) is False
    assert len(gm.held_items()) == 1


def test_not_in_history_keeps_box():
    """渡す口が例外なく戻っても、柚月の履歴に載っていなければ箱から消さない（停止ボタンで巻き戻ったときなど）"""
    fresh()
    gm.hold("X", "返信", "external")

    async def deliver(text):
        return ""
    gm.set_deliverer(deliver)
    gm.set_checker(lambda head: False)
    gm.RETRY_SECONDS = 3600
    assert run(gm.deliver_held()) is False
    assert len(gm.held_items()) == 1
    assert gm.held_and_delivering()["delivering"] is None


def test_delivered_despite_exception_is_not_resent():
    """履歴には載ったが、その後で例外になった（画面への通知で失敗など）。二重に届けないよう箱から消す"""
    fresh()
    gm.hold("X", "返信", "external")
    got = []

    async def deliver(text):
        got.append(text)
        raise RuntimeError("画面への通知で失敗")
    gm.set_deliverer(deliver)
    gm.set_checker(lambda head: any(head in t for t in got))
    assert run(gm.deliver_held()) is True
    assert gm.held_items() == []


def test_crash_while_delivering_is_settled_from_history():
    """渡し中のまま止まった。次に渡すとき、履歴に載っていれば渡し済みにして、二重に届けない"""
    fresh()
    gm.hold("X", "前の返信", "external")
    item = gm.held_items()[0]
    box = gm.held_and_delivering()
    box["delivering"] = {"ids": [item["id"]], "head": "前のまとめの一行目", "at": ""}
    with open(os.path.join(TEST_DIR, "garden_held.json"), "w", encoding="utf-8") as f:
        json.dump(box, f, ensure_ascii=False)
    got = []

    async def deliver(text):
        got.append(text)
    gm.set_deliverer(deliver)
    gm.set_checker(lambda head: head == "前のまとめの一行目")
    assert run(gm.deliver_held()) is False  # 前の分は片付いて、渡す物が残っていない
    assert got == [] and gm.held_items() == []


def test_leave_again_while_delivering_delivers_the_rest():
    """まとめ A を渡している間に、庭へ出て B を預かり、また家に戻った。A を渡した後に B も渡す"""
    fresh()
    gm.hold("X", "A の知らせ", "external")
    got = []
    gate = {}

    async def deliver(text):
        got.append(text)
        if len(got) == 1:
            await gate["ev"].wait()
    gm.set_deliverer(deliver)
    gm.set_checker(lambda head: any(head in t for t in got))

    async def scenario():
        gate["ev"] = asyncio.Event()
        gm.schedule_delivery()
        await asyncio.sleep(0.05)  # A を渡している途中
        await gm.intercept("go_to_garden", {}, FakeGarden())
        gm.hold("X", "B の知らせ", "external")
        await gm.intercept("leave_garden", {}, FakeGarden())
        await asyncio.sleep(0.05)
        gate["ev"].set()
        for _ in range(20):
            await asyncio.sleep(0.05)
    run(scenario())
    assert len(got) == 2, got
    assert "A の知らせ" in got[0] and "B の知らせ" in got[1] and "A の知らせ" not in got[1]
    assert gm.held_items() == []


def test_unreadable_box_is_not_overwritten():
    """箱が壊れていて読めないときは、上書きして中身を消さない。新しい知らせは預からずに、いつもどおり届ける"""
    fresh()
    p = os.path.join(TEST_DIR, "garden_held.json")
    with open(p, "w", encoding="utf-8") as f:
        f.write('{"items": [{"id": "a", "text": "大事な知らせ"')  # 書きかけ
    before = open(p, encoding="utf-8").read()
    try:
        gm.hold("X", "新しい知らせ", "external")
        raise AssertionError("読めない箱に書き足した")
    except gm.BoxUnreadable:
        pass
    assert open(p, encoding="utf-8").read() == before
    import core.startup as st
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    assert st._hold_if_in_garden("X", "新しい知らせ", "external") is False  # 預からない＝いつもどおり届ける
    assert open(p, encoding="utf-8").read() == before
    run(gm.intercept("leave_garden", {}, FakeGarden()))
    assert run(gm.deliver_held()) is False
    assert open(p, encoding="utf-8").read() == before


def test_presence_write_failure():
    """居場所を保存できないとき: 庭へ出るのはやめる／家に戻るのは止めない"""
    fresh()
    orig = gm._write_json

    def broken(path, value):
        if path.name == "garden_presence.json":
            raise OSError("書けない")
        return orig(path, value)
    gm._write_json = broken
    try:
        r = run(gm.intercept("go_to_garden", {}, FakeGarden()))
        assert not gm.is_in_garden() and "柚月のせいではありません" in r
    finally:
        gm._write_json = orig
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    gm._write_json = broken
    try:
        r = run(gm.intercept("leave_garden", {}, FakeGarden()))
        assert not gm.is_in_garden() and "家に戻りました" in r
    finally:
        gm._write_json = orig


def test_garden_call_raising():
    """サテライトを呼べない（例外）。庭が答えなければ家に戻す・答えていれば庭のまま"""
    fresh()
    run(gm.intercept("go_to_garden", {}, FakeGarden()))

    async def boom(args):
        raise RuntimeError("起動できない")
    _answers["v"] = True
    r = run(gm.intercept("garden_look", {}, boom))
    assert gm.is_in_garden() and "柚月のせいではありません" in r
    _answers["v"] = False
    r = run(gm.intercept("garden_look", {}, boom))
    assert not gm.is_in_garden() and "家に戻りました" in r and "ご主人様に伝えておきますね" in r


def test_enter_raising_stays_home():
    fresh()

    async def boom(args):
        raise RuntimeError("起動できない")
    r = run(gm.intercept("go_to_garden", {}, boom))
    assert not gm.is_in_garden() and "柚月のせいではありません" in r


def test_bundle_heads_are_unique():
    """同じ分・同じ件数のまとめでも、一行目は必ず違う（別のまとめの履歴を、渡せた証拠と取り違えない）"""
    fresh()
    items = [{"id": "a", "source": "X", "kind": "external", "at": "2026-11-07T10:00:00+09:00", "text": "x"}]
    seen = set()
    for _ in range(50):
        got = []

        async def deliver(text):
            got.append(text)
        gm.set_deliverer(deliver)
        gm.set_checker(lambda head: False)
        gm.RETRY_SECONDS = 3600
        gm.hold("X", "x", "external")
        run(gm.deliver_held())
        head = got[0].split("\n", 1)[0]
        assert head not in seen
        seen.add(head)
        fresh()


def test_unsaved_history_is_not_resent():
    """履歴には載ったが保存できなかった。渡し中のまま残し、次は履歴を見て片付ける（同じ知らせを二度入れない）"""
    fresh()
    gm.hold("X", "返信", "external")
    got = []
    saved = {"ok": False}

    async def deliver(text):
        got.append(text)

    def checker(head):
        if not any(head in t for t in got):
            return "no"
        return "delivered" if saved["ok"] else "unsaved"
    gm.set_deliverer(deliver)
    gm.set_checker(checker)
    gm.RETRY_SECONDS = 3600
    assert run(gm.deliver_held()) is False
    assert gm.held_and_delivering()["delivering"] is not None and len(gm.held_items()) == 1
    assert run(gm.deliver_held()) is False  # まだ保存できない。渡し直さない
    assert len(got) == 1
    saved["ok"] = True
    run(gm.deliver_held())
    assert len(got) == 1, "同じまとめを二度入れた"
    assert gm.held_items() == [] and gm.held_and_delivering()["delivering"] is None


def test_broken_shape_box_is_not_overwritten():
    """JSON としては読めるが形が崩れた箱も、上書きしない"""
    fresh()
    p = os.path.join(TEST_DIR, "garden_held.json")
    for broken in ('{"items": {"id": "old", "text": "知らせ"}}', '{"items": [{"text": "id の無い知らせ"}]}', '[1, 2]'):
        with open(p, "w", encoding="utf-8") as f:
            f.write(broken)
        try:
            gm.hold("X", "新しい知らせ", "external")
            raise AssertionError("形の崩れた箱に書き足した: " + broken)
        except gm.BoxUnreadable:
            pass
        assert open(p, encoding="utf-8").read() == broken


def test_collected_text_survives_box_write_failure():
    """取り出した街のようすを箱に入れられなかったら、メモリに持っておき、渡せるまで捨てない"""
    fresh()
    gm.register_collector(lambda: "広場のざわめき")
    orig = gm._write_json
    got = []

    async def deliver(text):
        got.append(text)
    gm.set_deliverer(deliver)
    gm.set_checker(lambda head: any(head in t for t in got))
    calls = {"n": 0}

    def broken(path, value):
        calls["n"] += 1
        if calls["n"] == 1:  # 街のようすを箱に入れるときだけ失敗
            raise OSError("書けない")
        return orig(path, value)
    gm._write_json = broken
    try:
        assert run(gm.deliver_held()) is True
    finally:
        gm._write_json = orig
    assert "広場のざわめき" in got[0]
    assert not gm._unsaved


def test_unreadable_box_keeps_retry_scheduled():
    """箱が一時的に読めなくても、渡し直しの予約は途切れない"""
    fresh()
    p = os.path.join(TEST_DIR, "garden_held.json")
    with open(p, "w", encoding="utf-8") as f:
        f.write("{壊れている")
    scheduled = []
    orig = gm.schedule_delivery
    gm.schedule_delivery = lambda delay=0: scheduled.append(delay)

    async def deliver(text):
        pass
    gm.set_deliverer(deliver)
    try:
        run(gm.deliver_held())
    finally:
        gm.schedule_delivery = orig
    assert scheduled == [gm.RETRY_SECONDS], scheduled


def test_long_bundle_keeps_head_out_of_file():
    """本文が長いときは中身だけファイルに逃がし、一行目（渡せたかの確かめに使う）は残す。会話の側の退避の境目より手前で逃がす"""
    fresh()
    import core.context as cx
    saved = []
    orig = cx.save_received_text
    cx.save_received_text = lambda body, name, ws, n: (saved.append(body) or "received/garden_notices.txt")
    try:
        limit = cx.INCOMING_BODY_MAX_CHARS
        items = [{"id": "a", "source": "X", "kind": "external", "at": "", "text": "あ" * (limit - 60)}]
        head = gm.bundle_head(items, "2026-11-07T10:00:00+09:00", "abc123")
        text = gm.format_bundle(items, head)
        assert text.startswith(head + "\n") and saved, "一行目を足すと境目を超えるのに逃がしていない"
        assert len(text) < limit
        saved.clear()
        small = gm.format_bundle([dict(items[0], text="短い")], head)
        assert not saved and "短い" in small
    finally:
        cx.save_received_text = orig


def test_unsaved_memory_item_not_resent_after_recovery():
    """メモリに持っていた街のようすが「載ったが保存できない」になり、次に保存できた。メモリから消して二重に渡さない"""
    fresh()
    gm.register_collector(lambda: "広場のざわめき")
    orig = gm._write_json
    got = []
    saved = {"ok": False}

    async def deliver(text):
        got.append(text)

    def checker(head):
        if not any(head in t for t in got):
            return "no"
        return "delivered" if saved["ok"] else "unsaved"
    gm.set_deliverer(deliver)
    gm.set_checker(checker)
    gm.RETRY_SECONDS = 3600
    calls = {"n": 0}

    def broken(path, value):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("書けない")
        return orig(path, value)
    gm._write_json = broken
    try:
        run(gm.deliver_held())
    finally:
        gm._write_json = orig
    gm._collectors.clear()
    saved["ok"] = True
    run(gm.deliver_held())
    run(gm.deliver_held())
    assert len(got) == 1, got
    assert not gm._unsaved and gm.held_items() == []


def test_startup_schedules_when_box_unreadable():
    """家にいて箱が読めなくても「あるかもしれない」として渡す予約を作る（起動時の判定に使う）"""
    fresh()
    with open(os.path.join(TEST_DIR, "garden_held.json"), "w", encoding="utf-8") as f:
        f.write("{壊れている")
    assert gm.may_have_held() is True
    fresh()
    assert gm.may_have_held() is False
    src = open(os.path.join(REPO_ROOT, "core", "startup.py"), encoding="utf-8").read()
    assert "_gm.may_have_held()" in src


def test_only_one_retry_waits():
    """渡し直しの予約は一つだけ（重ねない）。渡し始めた予約は取り消さない"""
    fresh()

    async def scenario():
        gm.schedule_delivery(3600)
        first = gm._retry_task
        gm.schedule_delivery(3600)
        await asyncio.sleep(0)
        assert first.cancelled() or first.cancelling(), "前の予約が残っている"
        assert gm._retry_task is not first and not gm._retry_task.done()
        gm._retry_task.cancel()
    run(scenario())


def test_leave_without_held_says_nothing_about_notices():
    fresh()
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    r = run(gm.intercept("leave_garden", {}, FakeGarden()))
    assert "家に戻りました" in r and "知らせ" not in r


def test_garden_down_returns_home():
    fresh()
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    _answers["v"] = False
    down = "[garden] status: error\nいま、庭への道がつながっていません。あなたのせいではないので、ご主人様に伝えておきますね。"
    r = run(gm.intercept("garden_look", {}, FakeGarden(down)))
    assert not gm.is_in_garden()
    # サテライトの文はそのまま。本体は家に戻ったことだけ足し、同じ謝りを重ねない
    assert r.startswith(down) and "いったん家に戻りました" in r and "いつもの道具" in r, r
    assert r.count("伝えておきますね") == 1 and "柚月のせいではありません" not in r, r


def test_enter_with_picture_keeps_envelope():
    """庭に出たときにサテライトが絵を添えても（see_image の封筒）、本体の文は封筒の text に入り、JSON は壊れない"""
    import json
    fresh()
    env = json.dumps({"__see_image__": True, "image_url": "data:image/jpeg;base64,AAAA", "question": "庭の様子です",
                      "source": "garden/views/x.jpg", "text": OK})
    r = run(gm.intercept("go_to_garden", {}, FakeGarden(env)))
    assert gm.is_in_garden()
    assert r.startswith('{"__see_image__"'), r[:60]
    d = json.loads(r)
    assert d["image_url"] == "data:image/jpeg;base64,AAAA" and d["source"] == "garden/views/x.jpg"
    assert d["text"].startswith(OK) and "庭に出ました" in d["text"] and "leave_garden" in d["text"], d["text"]


def test_garden_down_without_satellite_text():
    """サテライトの文が無い（呼び出しが例外）ときは、本体が「柚月のせいではない」まで言う"""
    fresh()
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    _answers["v"] = False

    async def boom(args):
        raise RuntimeError("down")
    r = run(gm.intercept("garden_look", {}, boom))
    assert not gm.is_in_garden()
    assert "柚月のせいではありません" in r and "いつもの道具" in r, r


def test_garden_error_but_answering_stays():
    fresh()
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    _answers["v"] = True
    r = run(gm.intercept("garden_act", {"actions": "?"}, FakeGarden(ERR)))
    assert gm.is_in_garden() and r == ERR


def test_header_line():
    fresh()
    assert gm.header_line() == ""
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    line = gm.header_line()
    assert "いまは庭にいます" in line and "leave_garden" in line


def test_texts_follow_yuzuki_rules():
    """柚月に見せる文に、引き下がらせる語を入れない（CLAUDE.md「柚月に見せる文字列の書き方」）"""
    fresh()
    texts = [gm.header_line()]
    for d in gm.tool_definitions() + gm.home_tool_definitions():
        texts.append(d["function"]["description"])
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    texts.append(gm.header_line())
    texts.append(run(gm.intercept("read_file", {}, FakeGarden())))
    gm.hold("X", "x", "external")
    texts.append(run(gm.intercept("leave_garden", {}, FakeGarden())))
    texts.append(run(gm.intercept("garden_look", {}, FakeGarden())))
    for bad in ("制限", "上限", "超過", "負荷", "料金", "無駄", "危険", "控えて", "注意して", "分かりません", "回まで"):
        for s in texts:
            assert bad not in s, (bad, s)


def test_execute_tool_routes_through_garden():
    fresh()
    calls = []

    async def fake_run(app, args, ws):
        calls.append((app, args))
        return OK
    orig = tools._run_program_async
    tools._run_program_async = fake_run
    try:
        class Mem:
            workspace = TEST_DIR
        r = run(tools.execute_tool(Mem(), "go_to_garden", {}))
        assert gm.is_in_garden() and calls == [("garden", {"command": "enter"})], calls
        r = run(tools.execute_tool(Mem(), "read_file", {"path": "IDENTITY.md"}))
        assert "家に戻ってから使えます" in r
        run(tools.execute_tool(Mem(), "garden_look", {}))
        assert calls[-1] == ("garden", {"command": "look"})
    finally:
        tools._run_program_async = orig


def test_context_tool_tokens_follow_mode():
    fresh()
    from core.context import ContextBuilder
    ctx = object.__new__(ContextBuilder)
    ctx.tools_tokens = 999999
    ctx._tools_tokens_in_garden = False
    ctx._refresh_tools_tokens()
    assert ctx.tools_tokens == 999999  # 家のまま（数え直さない）
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    ctx._refresh_tools_tokens()
    garden_tokens = ctx.tools_tokens
    assert 0 < garden_tokens < 5000, garden_tokens
    run(gm.intercept("leave_garden", {}, FakeGarden()))
    ctx._refresh_tools_tokens()
    assert ctx.tools_tokens > garden_tokens


def test_context_recounts_after_failure():
    """数え直しが一度失敗しても、次の呼び出しで数え直す（古い値のまま固まらない）"""
    fresh()
    import core.context as cx
    ctx = object.__new__(cx.ContextBuilder)
    ctx.tools_tokens = 999999
    ctx._tools_tokens_in_garden = False
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    orig = cx.count_text_tokens

    def broken(text):
        raise RuntimeError("数えられない")
    cx.count_text_tokens = broken
    try:
        ctx._refresh_tools_tokens()
    finally:
        cx.count_text_tokens = orig
    assert ctx.tools_tokens == 999999
    ctx._refresh_tools_tokens()
    assert ctx.tools_tokens < 999999


def test_startup_hold_helper():
    fresh()
    import core.startup as st
    assert st._hold_if_in_garden("X", "返信", "external") is False
    assert gm.held_items() == []
    run(gm.intercept("go_to_garden", {}, FakeGarden()))
    assert st._hold_if_in_garden("X", "返信", "external") is True
    assert st._in_garden()
    assert [i["source"] for i in gm.held_items()] == ["X"]


def main():
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
    failed = 0
    for n, f in tests:
        try:
            f()
            print(f"ok   {n}")
        except Exception as e:
            failed += 1
            import traceback
            print(f"FAIL {n}: {type(e).__name__}: {e}")
            traceback.print_exc()
    shutil.rmtree(TEST_DIR, ignore_errors=True)
    print(f"\n{len(tests) - failed}/{len(tests)} 通りました")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
