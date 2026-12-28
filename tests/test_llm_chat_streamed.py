"""
OpenAICompatibleProvider.chat_streamed テスト
モックのストリームチャンク列を流し、LLMResponse が非ストリーミング版と
同等に組み立てられること（content / tool_calls / usage / reasoning）を検証する。
（pytest不要・python tests/test_llm_chat_streamed.py で直接実行）
"""
import asyncio
import os
import sys
from types import SimpleNamespace

# tests/ から見て1段上がリポジトリルート
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.llm import OpenAICompatibleProvider

passed = 0
failed = 0


def run_test(name, fn):
    global passed, failed
    try:
        asyncio.run(fn())
        print(f"[OK] {name}")
        passed += 1
    except AssertionError as e:
        print(f"[NG] {name}: {e}")
        failed += 1
    except Exception as e:
        print(f"[NG] {name}: 予期しない例外 {type(e).__name__}: {e}")
        failed += 1


# --- OpenAI SDK のストリームチャンクを模倣するヘルパー ---

def text_chunk(text, reasoning=None):
    delta = SimpleNamespace(content=text, tool_calls=None, reasoning_content=reasoning)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)], usage=None)


def tool_chunk(index, id=None, name=None, arguments=None):
    fn = SimpleNamespace(name=name, arguments=arguments)
    tc = SimpleNamespace(index=index, id=id, function=fn)
    delta = SimpleNamespace(content=None, tool_calls=[tc], reasoning_content=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)], usage=None)


class FakeUsage:
    prompt_tokens = 100
    completion_tokens = 20
    total_tokens = 120
    prompt_tokens_details = None

    def model_dump(self):
        return {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}


def finish_chunk(reason):
    # 終端チャンク: delta は空で finish_reason だけが載る
    delta = SimpleNamespace(content=None, tool_calls=None, reasoning_content=None)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=reason)], usage=None)


def usage_chunk():
    # usage は choices が空の最終チャンクに載ってくる
    return SimpleNamespace(choices=[], usage=FakeUsage())


class FakeStream:
    """async for で回せて close() できる疑似ストリーム"""
    def __init__(self, chunks):
        self._chunks = list(chunks)
        self.closed = False

    def __aiter__(self):
        self._it = iter(self._chunks)
        return self

    async def __anext__(self):
        try:
            return next(self._it)
        except StopIteration:
            raise StopAsyncIteration

    async def close(self):
        self.closed = True


def make_provider(streams):
    """create() が呼ばれるたびに streams から1つ返すプロバイダを作る"""
    provider = OpenAICompatibleProvider(api_key="dummy", base_url="http://localhost:1/v1",
                                        model="test-model", provider="deepseek")
    queue = list(streams)
    calls = []

    async def fake_create(**kwargs):
        calls.append(kwargs)
        return queue.pop(0)

    provider.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=fake_create)))
    provider._calls = calls
    return provider


async def test_text_streaming():
    """テキストが delta 単位で on_delta に届き、完全な content が返る"""
    stream = FakeStream([text_chunk("こん"), text_chunk("にちは"), text_chunk("！"), usage_chunk()])
    provider = make_provider([stream])
    deltas = []

    async def on_delta(t):
        deltas.append(t)

    resp = await provider.chat_streamed([{"role": "user", "content": "hi"}], on_delta=on_delta)
    assert deltas == ["こん", "にちは", "！"], f"deltas={deltas!r}"
    assert resp.content == "こんにちは！", f"content={resp.content!r}"
    assert resp.tool_calls == [], f"tool_calls={resp.tool_calls!r}"
    assert resp.raw["usage"]["total_tokens"] == 120, f"usage={resp.raw['usage']!r}"
    assert stream.closed, "ストリームが close されていない"
    assert provider._calls[0]["stream"] is True
    assert provider._calls[0]["stream_options"] == {"include_usage": True}


async def test_tool_call_accumulation():
    """index毎の部分JSON連結で tool_calls が正しく組み立てられる"""
    stream = FakeStream([
        text_chunk("確認しますね。"),
        tool_chunk(0, id="call_1", name="read_file", arguments=""),
        tool_chunk(0, arguments='{"pa'),
        tool_chunk(0, arguments='th": "SOUL'),
        tool_chunk(0, arguments='.md"}'),
        tool_chunk(1, id="call_2", name="list_files", arguments='{"directory": "/"}'),
        usage_chunk(),
    ])
    provider = make_provider([stream])
    resp = await provider.chat_streamed([{"role": "user", "content": "x"}])
    assert resp.content == "確認しますね。", f"content={resp.content!r}"
    assert len(resp.tool_calls) == 2, f"tool_calls={resp.tool_calls!r}"
    assert resp.tool_calls[0].id == "call_1"
    assert resp.tool_calls[0].name == "read_file"
    assert resp.tool_calls[0].arguments == {"path": "SOUL.md"}, resp.tool_calls[0].arguments
    assert resp.tool_calls[1].arguments == {"directory": "/"}, resp.tool_calls[1].arguments


async def test_broken_tool_json():
    """壊れたツール引数JSONは chat() と同じく __parse_error__ に落ちる"""
    stream = FakeStream([tool_chunk(0, id="c", name="f", arguments='{"a": '), usage_chunk()])
    provider = make_provider([stream])
    resp = await provider.chat_streamed([{"role": "user", "content": "x"}])
    assert "__parse_error__" in resp.tool_calls[0].arguments, resp.tool_calls[0].arguments
    assert resp.tool_calls[0].arguments["raw_arguments"] == '{"a": '


async def test_truncated_tool_json_by_length():
    """max_tokens 打ち切り（finish_reason=length）は __finish_reason__ で区別できる"""
    stream = FakeStream([
        tool_chunk(0, id="c", name="write_file", arguments='{"path": "a.md", "content": "長い本文の途中'),
        finish_chunk("length"),
        usage_chunk(),
    ])
    provider = make_provider([stream])
    resp = await provider.chat_streamed([{"role": "user", "content": "x"}])
    args = resp.tool_calls[0].arguments
    assert "__parse_error__" in args, args
    assert args["__finish_reason__"] == "length", args
    assert args["raw_arguments"].endswith("途中"), args


async def test_broken_tool_json_finish_reason_not_length():
    """正常終了（tool_calls）なのに JSON が壊れている場合は length 扱いにしない"""
    stream = FakeStream([
        tool_chunk(0, id="c", name="f", arguments='{"a": '),
        finish_chunk("tool_calls"),
        usage_chunk(),
    ])
    provider = make_provider([stream])
    resp = await provider.chat_streamed([{"role": "user", "content": "x"}])
    args = resp.tool_calls[0].arguments
    assert "__parse_error__" in args, args
    assert args["__finish_reason__"] == "tool_calls", args


async def test_finish_reason_reset_on_chinese_retry():
    """簡体字で破棄した試行の finish_reason=length が、再生成後の正常応答に残らない"""
    bad = FakeStream([text_chunk("这个时间对说为还经从动两长"), finish_chunk("length"), usage_chunk()])
    good = FakeStream([
        tool_chunk(0, id="c", name="f", arguments='{"a": '),
        finish_chunk("tool_calls"),
        usage_chunk(),
    ])
    provider = make_provider([bad, good])
    resp = await provider.chat_streamed([{"role": "user", "content": "x"}])
    args = resp.tool_calls[0].arguments
    assert args.get("__finish_reason__") == "tool_calls", args


async def test_chat_nonstream_truncated_tool_json():
    """非ストリーミングの chat() でも finish_reason=length を拾う"""
    fn = SimpleNamespace(name="write_file", arguments='{"content": "途中で切れ')
    tc = SimpleNamespace(id="c", function=fn)
    msg = SimpleNamespace(content=None, tool_calls=[tc], reasoning_content=None)
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=msg, finish_reason="length")],
        usage=FakeUsage(),
        model_dump=lambda: {},
    )
    provider = make_provider([])

    async def fake_create(**kwargs):
        return response
    provider._create = fake_create
    resp = await provider.chat([{"role": "user", "content": "x"}])
    args = resp.tool_calls[0].arguments
    assert "__parse_error__" in args, args
    assert args["__finish_reason__"] == "length", args


async def test_agent_message_wording():
    """柚月へ返す文言に、柚月を責める語・禁止語が含まれない"""
    from core.agent import broken_tool_args_message
    raw = '{"content": "' + "あ" * 2000
    for fr in ("length", "tool_calls", None):
        args = {"__parse_error__": "Unterminated string", "raw_arguments": raw, "__finish_reason__": fr}
        msg = broken_tool_args_message("write_file", args, "柚月")
        assert "柚月のせいではありません" in msg, msg
        for ng in ("不正", "エスケープ", "再度実行", "制限", "上限", "超過", "注意", "控え"):
            assert ng not in msg, f"禁止語 {ng!r} が含まれる: {msg}"
        assert "insert" in msg and '"command"' in msg, msg
        assert raw not in msg, "全文が履歴へ戻っている"
        assert "届いた部分の末尾" in msg, msg
    assert "途中まで" in broken_tool_args_message("f", {"__finish_reason__": "length", "raw_arguments": ""}, "柚月")

    # 短い呼び出しが壊れたとき（2026-11-26 の add_preference）は、write_file の案内ではなく全文と場所を返す
    short = '{"app_name": "add_preference", "args": {"section": "嫌い", "text": "仮設橋2本だけ」}}'
    msg = broken_tool_args_message("run_program", {
        "__parse_error__": "Unterminated string starting at: line 1 column 66 (char 65)",
        "raw_arguments": short, "__finish_reason__": "tool_calls"}, "柚月")
    assert "柚月のせいではありません" in msg, msg
    assert short in msg, "短い引数は全文を見せる"
    assert "write_file" not in msg and "insert" not in msg, msg
    assert "66文字目" in msg, msg
    assert "もう一度送って" in msg, msg
    for ng in ("不正", "エスケープ", "再度実行", "制限", "上限", "超過", "注意", "控え"):
        assert ng not in msg, f"禁止語 {ng!r} が含まれる: {msg}"
    # 短くても max_tokens で切れたときは従来どおり分けて届ける案内
    msg = broken_tool_args_message("run_program", {"raw_arguments": short, "__finish_reason__": "length"}, "柚月")
    assert "insert" in msg, msg


async def test_reasoning_content():
    """reasoning_content（thinking）が蓄積されて返る"""
    stream = FakeStream([
        text_chunk(None, reasoning="まず考"),
        text_chunk(None, reasoning="える"),
        text_chunk("答えです"),
        usage_chunk(),
    ])
    provider = make_provider([stream])
    deltas = []

    async def on_delta(t):
        deltas.append(t)

    resp = await provider.chat_streamed([{"role": "user", "content": "x"}], on_delta=on_delta)
    assert resp.reasoning_content == "まず考える", resp.reasoning_content
    assert resp.content == "答えです"
    assert deltas == ["答えです"], f"reasoningがdeltaに混ざった: {deltas!r}"


async def test_chinese_retry_resets_stream():
    """簡体字応答は on_stream_reset を呼んで再生成される"""
    bad = FakeStream([text_chunk("这个时间对说为还经从动两长"), usage_chunk()])
    good = FakeStream([text_chunk("日本語の応答です"), usage_chunk()])
    provider = make_provider([bad, good])
    resets = []

    async def on_reset():
        resets.append(True)

    messages = [{"role": "user", "content": "x"}]
    resp = await provider.chat_streamed(messages, on_stream_reset=on_reset)
    assert resp.content == "日本語の応答です", resp.content
    assert len(resets) == 1, f"resets={resets!r}"
    assert any("[SYSTEM] 日本語で" in (m.get("content") or "") for m in messages), \
        "再生成用システムメッセージが追加されていない"


def _history_with_image_and_tool_call():
    """画像つき（content がリスト）とツール呼び出し（content が None）を含む履歴"""
    return [
        {"role": "user", "content": [
            {"type": "text", "text": "この絵を見て"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        ]},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
        {"role": "user", "content": "x"},
    ]


def _has_retry_notice(messages):
    return any(isinstance(m.get("content"), str) and m["content"].startswith("[SYSTEM] 日本語で")
               for m in messages)


async def test_chinese_retry_with_image_history_streamed():
    """画像つき履歴でも、簡体字の再生成が AttributeError で落ちずに走る（9/6・9/12 の事故）"""
    bad = FakeStream([text_chunk("这个时间对说为还经从动两长"), usage_chunk()])
    good = FakeStream([text_chunk("日本語の応答です"), usage_chunk()])
    provider = make_provider([bad, good])
    messages = _history_with_image_and_tool_call()
    resp = await provider.chat_streamed(messages)
    assert resp.content == "日本語の応答です", resp.content
    assert _has_retry_notice(messages), "再生成用システムメッセージが追加されていない"


async def test_chinese_retry_with_image_history_chat():
    """非ストリーミングの chat() でも、画像つき履歴で簡体字の再生成が落ちない"""
    def make_response(text):
        msg = SimpleNamespace(content=text, tool_calls=None, reasoning_content=None)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=msg, finish_reason="stop")],
            usage=FakeUsage(),
            model_dump=lambda: {},
        )
    responses = [make_response("这个时间对说为还经从动两长"), make_response("日本語の応答です")]
    provider = make_provider([])

    async def fake_create(**kwargs):
        return responses.pop(0)
    provider._create = fake_create
    messages = _history_with_image_and_tool_call()
    resp = await provider.chat(messages)
    assert resp.content == "日本語の応答です", resp.content
    assert _has_retry_notice(messages), "再生成用システムメッセージが追加されていない"


async def test_chinese_retry_with_tool_call_history_only():
    """画像なし・ツール呼び出し（content が None）だけの履歴でも、簡体字の再生成が落ちない"""
    bad = FakeStream([text_chunk("这个时间对说为还经从动两长"), usage_chunk()])
    good = FakeStream([text_chunk("日本語の応答です"), usage_chunk()])
    provider = make_provider([bad, good])
    messages = [m for m in _history_with_image_and_tool_call() if not isinstance(m.get("content"), list)]
    assert any(m.get("content") is None for m in messages)
    resp = await provider.chat_streamed(messages)
    assert resp.content == "日本語の応答です", resp.content
    assert _has_retry_notice(messages), "再生成用システムメッセージが追加されていない"


async def test_japanese_kanji_not_counted_as_simplified():
    """日本語と同じ字（声・将）を簡体字と数えない（9/12 声の話で再生成が5回続いた）"""
    from core.llm import _count_simplified
    text = ("あそこのAI達はまず声を持ってるけど、自分の声を聴けるLLMは少ない。"
            "声はユーザーのためだけにある。将来、耳を持つかもしれない。声、声、声。")
    assert _count_simplified(text) == 0, _count_simplified(text)
    # 本物の簡体字は今まで通り数える
    assert _count_simplified("这个时间对说") >= 5
    # 「你」は日本語で使わないので数える（声・将を外した分の見逃しを補う）
    assert _count_simplified("我将用你的声音") == 1


async def test_fallback_to_chat_on_stream_failure():
    """ストリーム開始に失敗したら chat() にフォールバックする"""
    provider = make_provider([])

    async def failing_create(**kwargs):
        raise RuntimeError("stream not supported")

    provider.client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=failing_create)))

    from core.llm import LLMResponse

    async def fake_chat(messages, tools=None, frequency_penalty_override=None):
        return LLMResponse(content="フォールバック応答", tool_calls=[], raw={"usage": {}})

    provider.chat = fake_chat
    resp = await provider.chat_streamed([{"role": "user", "content": "x"}])
    assert resp.content == "フォールバック応答", resp.content


async def test_base_class_fallback():
    """基底クラスのデフォルト実装: chat()の全文が1回だけon_deltaに渡る"""
    from core.llm import UnconfiguredProvider
    provider = UnconfiguredProvider()
    deltas = []

    async def on_delta(t):
        deltas.append(t)

    resp = await provider.chat_streamed([{"role": "user", "content": "x"}], on_delta=on_delta)
    assert len(deltas) == 1 and deltas[0] == resp.content, f"deltas={deltas!r}"


if __name__ == "__main__":
    run_test("テキストストリーミング", test_text_streaming)
    run_test("ツール呼び出しの組み立て", test_tool_call_accumulation)
    run_test("壊れたツールJSON", test_broken_tool_json)
    run_test("ツール引数 length 打ち切り", test_truncated_tool_json_by_length)
    run_test("ツール引数 壊れ(length以外)", test_broken_tool_json_finish_reason_not_length)
    run_test("簡体字再生成で finish_reason 初期化", test_finish_reason_reset_on_chinese_retry)
    run_test("chat() 非ストリームの length", test_chat_nonstream_truncated_tool_json)
    run_test("柚月への文言", test_agent_message_wording)
    run_test("reasoning_content蓄積", test_reasoning_content)
    run_test("簡体字リトライ+reset", test_chinese_retry_resets_stream)
    run_test("簡体字リトライ 画像つき履歴(stream)", test_chinese_retry_with_image_history_streamed)
    run_test("簡体字リトライ 画像つき履歴(chat)", test_chinese_retry_with_image_history_chat)
    run_test("簡体字リトライ ツール呼び出し履歴のみ", test_chinese_retry_with_tool_call_history_only)
    run_test("日本語の字(声・将)を簡体字と数えない", test_japanese_kanji_not_counted_as_simplified)
    run_test("chat()フォールバック", test_fallback_to_chat_on_stream_failure)
    run_test("基底クラスのフォールバック", test_base_class_fallback)
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
