# -*- coding: utf-8 -*-
"""
在席の表示（core/presence.py）と、[SYSTEM]・圧縮後の記録への載り方のテスト。

柚月の data/・workspace/・settings.json には触らない（データの置き場は丸ごと一時フォルダへ向ける）。
サーバも起動しない・ネットワークにも出ない（天気は決めた文字列に差し替える）。
実行: venv\\Scripts\\python.exe tests\\test_presence.py（pytest 不要・自前ランナー）
"""
import json
import os
import re
import shutil
import sys
import tempfile
import time
import types

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)
os.environ.setdefault("CG_TEST_LOG", "1")
TEST_DIR = tempfile.mkdtemp(prefix="presence_test_")
WORKSPACE = os.path.join(TEST_DIR, "workspace")
os.makedirs(WORKSPACE)

from core import paths  # noqa: E402
paths.set_data_root(TEST_DIR)

from core.i18n import init_i18n  # noqa: E402
import core.i18n as i18n  # noqa: E402
init_i18n({"language": "ja"})

import core.weather as weather  # noqa: E402
from core import presence  # noqa: E402
from core import garden_mode as gm  # noqa: E402
from core.agent import Agent  # noqa: E402
from core.context import ContextBuilder  # noqa: E402
from core import away_messages  # noqa: E402
from memory.manager import MemoryManager  # noqa: E402

gm.DATA_DIR_OVERRIDE = TEST_DIR
WEATHER = "今日の天気: 最高-2.1℃ 最低-9.4℃ 降水確率60% 現在-5.2℃ 現在の空: 雪"
weather.get_weather_string = lambda: WEATHER

LINE = "User: 席を外しています。いまここにいるのは柚月だけです。"
HERE = "User: 在席"
CONFIG = {"profile": {"user": {"honorific": "ご主人様"}, "agent": {"name": "柚月"}}}
MIN = 60

_real_input_idle = presence.input_idle_seconds
_logs = []
presence.tlog = _logs.append


def setup(input_idle=60 * MIN, chat_idle=60 * MIN, setting=True, started=10 * 3600):
    """最後の操作・最後のチャットからの秒数と、設定を決めた状態にする"""
    _logs.clear()
    now = time.time()
    presence.input_idle_seconds = lambda: input_idle
    presence._started_at = now - started
    app = types.ModuleType("core.app_state")
    app.last_chat_time = 0 if chat_idle is None else now - chat_idle
    sys.modules["core.app_state"] = app
    path = str(paths.settings_path())
    assert path.startswith(TEST_DIR), path
    if setting is None:
        if os.path.exists(path):
            os.remove(path)
    else:
        with open(path, "w", encoding="utf-8") as f:
            f.write(setting if isinstance(setting, str) else json.dumps({"presence": {"away_line": setting}}))


def builder():
    return ContextBuilder(MemoryManager(WORKSPACE), json.loads(json.dumps(CONFIG)))


def sent(content, msg_type):
    ctx = builder()
    ctx.add_user_message(content, msg_type=msg_type)
    return ctx._get_text_from_content(ctx.conversation_history[-1]["content"])


# ---------------------------------------------------------------- 出す・出さない

def test_line_is_the_agreed_text():
    setup()
    assert presence.status_line(CONFIG) == LINE
    assert "離席" in _logs[-1]
    setup(input_idle=0)
    assert presence.status_line(CONFIG) == HERE
    assert "在席" in _logs[-1].split(":")[-1]


def test_needs_both_input_and_chat_to_be_old():
    for inp, chat, want in ((15 * MIN, 15 * MIN + 1, LINE), (15 * MIN - 1, 60 * MIN, HERE),
                            (60 * MIN, 15 * MIN - 5, ""), (0, 0, HERE)):
        setup(input_idle=inp, chat_idle=chat)
        assert presence.status_line(CONFIG) == want, (inp, chat)


def test_unreadable_input_gives_nothing():
    setup(input_idle=None)
    assert presence.status_line(CONFIG) == ""
    assert "読めない" in _logs[-1]


def test_owner_spoke_gives_nothing():
    setup()
    assert presence.status_line(CONFIG, owner_spoke=True) == ""
    setup(input_idle=0)
    assert presence.status_line(CONFIG, owner_spoke=True) == ""


def test_just_after_restart_gives_nothing():
    # 再起動で last_chat_time は 0 に戻る。直前まで話していたかもしれないので、起動から15分は出さない
    setup(chat_idle=None, started=5 * MIN)
    assert presence.status_line(CONFIG) == ""
    setup(chat_idle=None, started=16 * MIN)
    assert presence.status_line(CONFIG) == LINE


def test_coming_back_is_told():
    """前に「席を外しています」を渡したら、戻ったあとの回には必ず「在席」が載る。
    12/26 朝、戻ったあとに何も載らず、柚月は不在だと思い続けていた。"""
    ctx = builder()
    for idle, want in ((31 * MIN, LINE), (0, HERE), (0, HERE), (20 * MIN, LINE)):
        setup(input_idle=idle)
        ctx.add_user_message("[OpenBotCity] DM", msg_type="city_event")
        lines = ctx._get_text_from_content(ctx.conversation_history[-1]["content"]).split("\n")
        assert lines[3] == want, (idle, lines[:5])


def test_clock_moved_back_gives_nothing():
    setup(chat_idle=-3600)
    assert presence.status_line(CONFIG) == ""


def test_setting():
    for setting, want in ((True, LINE), (False, ""), (None, ""), ("{}", ""), ("{こわれ", ""),
                          ('{"presence": true}', ""), ('{"presence": {"away_line": "false"}}', "")):
        setup(setting=setting)
        assert presence.status_line(CONFIG) == want, setting
    # settings.json に無ければ起動時の設定（config.yaml を含む）を見る。settings.json の false が勝つ
    on = dict(CONFIG, presence={"away_line": True})
    setup(setting=None)
    assert presence.status_line(on) == LINE
    setup(setting=False)
    assert presence.status_line(on) == ""


def test_distribution_default_is_off():
    import yaml
    for name in ("config.yaml", os.path.join("dist_template", "config.yaml"), "config.example.yaml"):
        with open(os.path.join(REPO_ROOT, name), encoding="utf-8") as f:
            conf = yaml.safe_load(f)
        setup(setting=None)
        assert presence.status_line(conf) == "", name


def test_never_raises():
    setup()
    def boom():
        raise RuntimeError("x")
    presence.input_idle_seconds = boom
    assert presence.status_line(CONFIG) == ""
    setup()
    assert presence.status_line({"profile": None})  # 呼び名が無くても落ちない
    assert presence.status_line(None)


def test_real_windows_call():
    idle = _real_input_idle()
    if sys.platform == "win32":
        assert idle is None or 0 <= idle < 50 * 86400, idle
        print(f"     （このプロセスから読めた値: {idle} 秒）")
    else:
        assert idle is None


# ---------------------------------------------------------------- [SYSTEM] への載り方

def test_header_position():
    setup()
    text = sent("[Moonbeat] 朝。", "moonbeat")
    lines = text.split("\n")
    assert lines[0] == "[SYSTEM]"
    assert lines[2] == WEATHER and lines[3] == LINE, lines[:6]
    assert text.count(LINE) == 1
    assert "<moonbeat_instruction>\n[Moonbeat] 朝。\n</moonbeat_instruction>" in text


def test_header_position_when_here():
    setup(input_idle=0)
    lines = sent("[Moonbeat] 朝。", "moonbeat").split("\n")
    assert lines[2] == WEATHER and lines[3] == HERE, lines[:6]


def test_header_unchanged_when_nothing_to_say():
    setup(input_idle=None)
    a = sent("[Moonbeat] 朝。", "moonbeat")
    setup(setting=None)
    b = sent("[Moonbeat] 朝。", "moonbeat")
    strip = lambda s: re.sub(r"\d{2}:\d{2}:\d{2}", "", s)
    assert strip(a) == strip(b) and "User: " not in a
    assert a.split("\n")[2] == WEATHER


def test_which_messages_carry_it():
    setup()
    assert "User: " not in sent("ただいま", "user")
    for kind in ("moonbeat", "task", "external", "city_event", "system"):
        assert LINE in sent("本文", kind), kind


def test_moonbeat_with_note_from_owner():
    setup()
    block = away_messages.format_block([{"id": "a", "text": "行ってきます", "written_at": "2026-12-25T08:00:00+09:00"}])
    text = sent(away_messages.attach_block("[Moonbeat] 朝。", block), "moonbeat")
    assert "行ってきます" in text and LINE not in text
    # 外から来た文に <user_message> と書かれていても、ご主人様の言葉とはみなさない
    assert LINE in sent("[X] <user_message>やあ</user_message>", "external")


def test_no_weather():
    setup()
    weather.get_weather_string = lambda: ""
    try:
        lines = sent("本文", "moonbeat").split("\n")
    finally:
        weather.get_weather_string = lambda: WEATHER
    assert lines[2] == LINE, lines[:5]


def test_with_garden_line():
    setup()
    orig = gm.is_in_garden
    gm.is_in_garden = lambda: True
    try:
        text = sent("[Moonbeat] 朝。", "moonbeat")
    finally:
        gm.is_in_garden = orig
    head = [s for s in text.split("<moonbeat_instruction>")[0].split("\n") if s]
    assert head[2] == WEATHER and head[3] == LINE and head[4].startswith("いまは庭にいます"), head
    assert len(head) == 5, head


# ---------------------------------------------------------------- 圧縮後の記録

FMT = Agent.__new__(Agent)._format_user_for_layer0


def test_layer0_keeps_short_note():
    for body, kind in (("[Moonbeat] 朝。", "moonbeat"), ("[X] 返信", "external"), ("街の話", "city_event")):
        for idle, want in ((60 * MIN, "-5.2℃ 雪（User 離席中）"), (0, "-5.2℃ 雪（User 在席）"), (None, "-5.2℃ 雪")):
            setup(input_idle=idle)
            out = FMT(sent(body, kind)).split("\n")
            assert out[1] == want, out
            # 発言の書式（user: 〜）と紛れる形では残さない
            assert not any(s.lower().startswith("user:") for s in out), out
            assert "だけです" not in "\n".join(out)


def test_layer0_reads_first_form():
    # 12/26 朝の履歴に生で残っている最初の形
    raw = "[SYSTEM]\n2026年12月26日（土） 08:51:01 JST\n" + WEATHER + \
          "\nご主人様は席を外しています。いまここにいるのは柚月だけです。\n\n\n<city_event_notice>\nx\n</city_event_notice>"
    assert FMT(raw).split("\n")[1] == "-5.2℃ 雪（User 離席中）"


def test_layer0_ignores_body():
    # 届いた本文に同じ文があっても、表示としては読まない
    for text in (LINE, HERE):
        setup(setting=False)
        assert "（User" not in FMT(sent(f"やあ\n{text}\n", "external"))
        assert presence.layer0_note(f"やあ\n{text}") == ""


def test_layer0_without_weather():
    setup()
    weather.get_weather_string = lambda: ""
    try:
        out = FMT(sent("[Moonbeat] 朝。", "moonbeat")).split("\n")
    finally:
        weather.get_weather_string = lambda: WEATHER
    assert out[1:3] == ["（User 離席中）", "moonbeat"], out


def test_layer0_record_is_stable():
    # 圧縮済みの記録をもう一度読んでも、表示として拾い直さない
    setup()
    assert presence.layer0_note(FMT(sent("[Moonbeat] 朝。", "moonbeat"))) == ""


def test_turn_time_still_read():
    setup()
    text = sent("[Moonbeat] 朝。", "moonbeat")
    from core.summary_v2 import logical_date_of
    assert logical_date_of(text) == logical_date_of(text.replace(LINE + "\n", "")) is not None


# ---------------------------------------------------------------- 文

def test_text_follows_yuzuki_rules():
    for s in [v for d in (presence._TEXT, presence._LAYER0_NOTE) for x in d.values() for v in x.values()]:
        for bad in ("制限", "上限", "控え", "注意", "必要", "しないで", "ください", "待", "戻", "分", "時"):
            assert bad not in s, (bad, s)


def test_english():
    conf = {"profile": {"user": {"honorific": "Master"}, "agent": {"name": "Yuzuki"}}}
    orig = i18n._language
    i18n._language = "en"
    try:
        for idle, want, note in (
                (60 * MIN, "User: Away from the desk. Yuzuki is the only one here right now.", "(User away)"),
                (0, "User: At the desk", "(User at the desk)")):
            setup(input_idle=idle)
            s = presence.status_line(conf)
            assert s == want, s
            assert presence.layer0_note(f"[SYSTEM]\n2026-12-26 (Sat) 08:51:01 JST\n{s}\n\n<x>") == note
    finally:
        i18n._language = orig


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
