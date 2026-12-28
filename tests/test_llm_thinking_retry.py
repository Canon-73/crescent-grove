"""
思考オフ（reasoning_effort="none"）を断るモデルへの手当てのテスト（ネットワークに出ない）。

2026-12-18 前後から Gemini の OpenAI 互換の口は none を MINIMAL に読み替え、MINIMAL の無い
gemini-3.8-flash は 400 "Thinking level MINIMAL is not supported for this model." を返す。
core/llm.py の create_chat_completion（実際に送る直前の共通の送り口）が low で1回だけ送り直し、
low で通った (接続先, モデル) を覚えて、以後その組には最初から low で送る。
（pytest不要・venv\\Scripts\\python.exe tests\\test_llm_thinking_retry.py で直接実行）
"""
import asyncio
import inspect
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import core.llm as llm  # noqa: E402
from core.llm import OpenAICompatibleProvider, apply_thinking, create_chat_completion  # noqa: E402

passed = 0
failed = 0


def run_test(name, fn):
    global passed, failed
    llm._THINKING_NONE_REJECTED.clear()  # テストごとに覚えた組を消す
    try:
        r = fn()
        if asyncio.iscoroutine(r):
            asyncio.run(r)
        print(f"[OK] {name}")
        passed += 1
    except AssertionError as e:
        print(f"[NG] {name}: {e}")
        failed += 1
    except Exception as e:
        print(f"[NG] {name}: 予期しない例外 {type(e).__name__}: {e}")
        failed += 1


class FakeHTTPError(Exception):
    """openai の APIStatusError に似せた例外（status_code と文言だけを使う）"""
    def __init__(self, msg, status_code=400):
        super().__init__(msg)
        self.status_code = status_code


REJECT_MSG = ("Error code: 400 - [{'error': {'code': 400, 'message': 'Thinking level MINIMAL is not supported "
              "for this model. Please retry with other thinking level.', 'status': 'INVALID_ARGUMENT'}}]")
GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai/"


def make_client(base_url=GEMINI, rejects=("gemini-3.8-flash",), behavior=None):
    """rejects にあるモデルへ none を送ると 400 を返す偽の client。送った kwargs を calls に控える。
    behavior(kwargs) を渡すと、そちらで例外・戻り値を決める（None を返せば既定の動き）。"""
    calls = []

    async def create(**kwargs):
        calls.append(dict(kwargs))
        if behavior is not None:
            r = behavior(kwargs)
            if isinstance(r, Exception):
                raise r
            if r is not None:
                return r
        if kwargs.get("reasoning_effort") == "none" and kwargs.get("model") in rejects:
            raise FakeHTTPError(REJECT_MSG)
        return SimpleNamespace(model=kwargs.get("model"), effort=kwargs.get("reasoning_effort"))

    client = SimpleNamespace(base_url=base_url,
                             chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return client, calls


def efforts(calls):
    return [(c.get("model"), c.get("reasoning_effort")) for c in calls]


def make_provider(model="gemini-3.8-flash", thinking="off", fallback_model="", **kw):
    p = OpenAICompatibleProvider(api_key="dummy", base_url="http://localhost:1/v1",
                                 model=model, provider="gemini", thinking=thinking)
    p.fallback_model = fallback_model
    client, calls = make_client(**kw)
    p.client = client
    return p, calls


def kwargs_of(p, text="x"):
    return p._build_chat_kwargs([{"role": "user", "content": text}], None, None)


# --- apply_thinking は組み立てだけ（送り直しの判断は送る直前） ---

def test_apply_thinking_off_is_always_none():
    """off は覚えた組に関わらず none で組み立てる（相手が決まる前に判断しない）"""
    llm._THINKING_NONE_REJECTED.add((GEMINI.rstrip("/").lower(), "gemini-3.8-flash"))
    k = {}
    apply_thinking(k, "gemini", "gemini-3.8-flash", "off")
    assert k.get("reasoning_effort") == "none", k


def test_apply_thinking_deepseek_untouched():
    """DeepSeek（柚月の普段の口）の思考オフの送り方は変わらない"""
    k = {}
    apply_thinking(k, "deepseek", "deepseek-v4.1-flash", "off")
    assert k.get("extra_body", {}).get("thinking") == {"type": "disabled"}, k
    assert "reasoning_effort" not in k, k


# --- create_chat_completion（実際に送る直前） ---

async def test_retry_with_low_once_and_remember():
    """none を断られたら low で1回だけ送り直し、low で通った組を覚える"""
    client, calls = make_client()
    r = await create_chat_completion(client, model="gemini-3.8-flash", messages=[], reasoning_effort="none")
    assert r.effort == "low", r
    assert efforts(calls) == [("gemini-3.8-flash", "none"), ("gemini-3.8-flash", "low")], calls
    assert (GEMINI.rstrip("/"), "gemini-3.8-flash") in llm._THINKING_NONE_REJECTED, llm._THINKING_NONE_REJECTED


async def test_straight_to_low_next_time():
    """覚えた組には none を挟まず、最初から low で送る"""
    client, calls = make_client()
    await create_chat_completion(client, model="gemini-3.8-flash", messages=[], reasoning_effort="none")
    calls.clear()
    await create_chat_completion(client, model="gemini-3.8-flash", messages=[], reasoning_effort="none")
    assert efforts(calls) == [("gemini-3.8-flash", "low")], calls


async def test_other_base_url_not_affected():
    """同じモデル名でも、接続先が違えば今まで通り none を送る（覚えたことを混ぜない）"""
    client, _ = make_client()
    await create_chat_completion(client, model="gemini-3.8-flash", messages=[], reasoning_effort="none")
    proxy, calls = make_client(base_url="http://127.0.0.1:4000/v1", rejects=())
    r = await create_chat_completion(proxy, model="gemini-3.8-flash", messages=[], reasoning_effort="none")
    assert r.effort == "none" and efforts(calls) == [("gemini-3.8-flash", "none")], calls


async def test_low_also_rejected_raises_and_is_not_remembered():
    """low でも断られたら2回で止めて投げる。通らなかった組は覚えない"""
    client, calls = make_client(behavior=lambda k: FakeHTTPError(REJECT_MSG))
    try:
        await create_chat_completion(client, model="gemini-3.8-flash", messages=[], reasoning_effort="none")
        raise AssertionError("例外が上がらなかった")
    except FakeHTTPError:
        pass
    assert efforts(calls) == [("gemini-3.8-flash", "none"), ("gemini-3.8-flash", "low")], calls
    assert not llm._THINKING_NONE_REJECTED, llm._THINKING_NONE_REJECTED


async def test_other_errors_are_not_retried():
    """思考の段階と関係ない 400・文言が似ているだけの 400・ステータスの無い例外は送り直さない"""
    for err in (FakeHTTPError("Error code: 400 - invalid argument: messages"),
                FakeHTTPError("Thinking level controls are not supported with this tool"),
                FakeHTTPError("Thinking level controls are not supported with this tool; details: None"),
                FakeHTTPError("Thinking level HIGH is not supported. Allowed: MINIMAL, LOW."),
                FakeHTTPError(REJECT_MSG, status_code=429),
                RuntimeError(REJECT_MSG)):
        client, calls = make_client(behavior=lambda k, e=err: e)
        try:
            await create_chat_completion(client, model="gemini-3.8-flash", messages=[], reasoning_effort="none")
            raise AssertionError(f"例外が上がらなかった: {err!r}")
        except type(err):
            pass
        assert len(calls) == 1, (err, calls)
    assert not llm._THINKING_NONE_REJECTED


async def test_non_none_is_untouched():
    """none 以外の指定（low/high・指定なし）は1回だけ、そのまま送る"""
    for k in ({"reasoning_effort": "low"}, {"reasoning_effort": "high"}, {}):
        client, calls = make_client(behavior=lambda kw: FakeHTTPError(REJECT_MSG))
        try:
            await create_chat_completion(client, model="gemini-3.8-flash", messages=[], **k)
        except FakeHTTPError:
            pass
        assert len(calls) == 1 and calls[0].get("reasoning_effort") == k.get("reasoning_effort"), (k, calls)


async def test_none_accepted_is_unchanged():
    """none を受け付ける相手（Helium 等）には、今まで通り none の1回で済む"""
    client, calls = make_client(rejects=())
    r = await create_chat_completion(client, model="gemini-helium", messages=[], reasoning_effort="none")
    assert r.effort == "none" and len(calls) == 1, calls
    assert not llm._THINKING_NONE_REJECTED


async def test_stream_kept_on_retry():
    """ストリームの指定（stream・stream_options）は送り直しでも保つ"""
    client, calls = make_client()
    await create_chat_completion(client, model="gemini-3.8-flash", messages=[], reasoning_effort="none",
                                 stream=True, stream_options={"include_usage": True})
    assert [(c.get("stream"), c.get("stream_options")) for c in calls] == [(True, {"include_usage": True})] * 2, calls


async def test_low_adds_thinking_headroom():
    """none の代わりに low で送るときだけ、出力枠に思考の分の余白を足す（Salia の枠 50 で本文が空になった）"""
    client, calls = make_client()
    await create_chat_completion(client, model="gemini-3.8-flash", messages=[], reasoning_effort="none", max_tokens=50)
    await create_chat_completion(client, model="gemini-3.8-flash", messages=[], reasoning_effort="none", max_tokens=50)
    h = llm._LOW_THINKING_HEADROOM
    assert [c.get("max_tokens") for c in calls] == [50, 50 + h, 50 + h], calls
    calls.clear()
    await create_chat_completion(client, model="gemini-3.8-flash", messages=[], reasoning_effort="low", max_tokens=50)
    assert calls[0].get("max_tokens") == 50, "最初から low を指定したときは枠を変えない"
    calls.clear()
    await create_chat_completion(client, model="gemini-3.8-flash", messages=[], reasoning_effort="none",
                                 max_completion_tokens=100)
    assert [c.get("max_completion_tokens") for c in calls] == [100 + h], calls


async def test_low_keeps_large_cap():
    """大きい出力枠（本体の会話など）には余白を足さない（窓の関所は足す前の枠で数えているため）"""
    client, calls = make_client()
    big = llm._LOW_THINKING_SMALL_CAP
    await create_chat_completion(client, model="gemini-3.8-flash", messages=[], reasoning_effort="none", max_tokens=big)
    await create_chat_completion(client, model="gemini-3.8-flash", messages=[], reasoning_effort="none", max_tokens=16384)
    assert [c.get("max_tokens") for c in calls] == [big, big, 16384], calls


async def test_base_url_path_case_kept():
    """接続先はスキームとホストだけ大文字小文字を区別しない（パスが違えば別の接続先として覚える）"""
    rej, _ = make_client(base_url="https://Mock.invalid/A/v1/", rejects=("m",))
    await create_chat_completion(rej, model="m", messages=[], reasoning_effort="none")
    same, calls_same = make_client(base_url="https://mock.invalid/A/v1", rejects=())
    await create_chat_completion(same, model="m", messages=[], reasoning_effort="none")
    assert efforts(calls_same) == [("m", "low")], f"同じ接続先（ホストの大小・末尾の / だけ違う）は覚えたまま: {calls_same}"
    other, calls_other = make_client(base_url="https://mock.invalid/a/v1", rejects=())
    await create_chat_completion(other, model="m", messages=[], reasoning_effort="none")
    assert efforts(calls_other) == [("m", "none")], f"パスが違う接続先には混ぜない: {calls_other}"


# --- 送り口（OpenAICompatibleProvider）全体 ---

async def test_provider_retries_and_next_send_is_low():
    """送り口を通しても、1回目は none→low、2回目（簡体字の再生成などの送り直しも同じ）は最初から low"""
    p, calls = make_provider()
    await p._create(**kwargs_of(p))
    await p._create(**kwargs_of(p, "y"))
    assert efforts(calls) == [("gemini-3.8-flash", "none"), ("gemini-3.8-flash", "low"),
                              ("gemini-3.8-flash", "low")], calls


async def test_provider_fallback_remembers_actual_model():
    """本来のモデルが使えず退避先が none を断ったとき、覚えるのは退避先（本来のモデルは覚えない）"""
    def behavior(k):
        if k.get("model") == "gemini-main":
            return FakeHTTPError("Error code: 404 - model not found", status_code=404)
        return None
    p, calls = make_provider(model="gemini-main", fallback_model="gemini-3.8-flash", behavior=behavior)
    r = await p._create(**kwargs_of(p))
    assert r.model == "gemini-3.8-flash" and r.effort == "low", r
    assert efforts(calls) == [("gemini-main", "none"), ("gemini-3.8-flash", "none"), ("gemini-3.8-flash", "low")], calls
    keys = {m for _, m in llm._THINKING_NONE_REJECTED}
    assert keys == {"gemini-3.8-flash"}, keys


async def test_provider_context_exceeded_after_retry_is_wrapped():
    """low で送り直した後の「窓に収まらない」も、今まで通り ContextBudgetExceeded に包まれる"""
    def behavior(k):
        if k.get("reasoning_effort") == "low":
            return FakeHTTPError("Error code: 400 - This model's maximum context length is 1048576 tokens")
        return None
    p, calls = make_provider(behavior=behavior)
    try:
        await p._create(**kwargs_of(p))
        raise AssertionError("例外が上がらなかった")
    except llm.ContextBudgetExceeded:
        pass
    assert efforts(calls) == [("gemini-3.8-flash", "none"), ("gemini-3.8-flash", "low")], calls
    assert not llm._THINKING_NONE_REJECTED, "通らなかった組は覚えない"


async def test_provider_main_cap_untouched():
    """本体の会話の大きさの枠（既定 4096 以上）は、low に替えても枠を変えない＝関所の数えと食い違わない"""
    p, calls = make_provider()
    p.max_tokens = 8192
    await p._create(**kwargs_of(p))
    assert [c.get("max_tokens") for c in calls] == [8192, 8192], calls


# --- 直接 client を叩いていた呼び出し ---

def test_all_direct_sends_go_through_helper():
    """送り口の本体・耳の明示キャッシュ・Salia・読点の手直しが、手当てのある送り口を通る"""
    import core.ear as ear
    import core.salia as salia
    import core.touten_polish as touten
    src = inspect.getsource(llm.OpenAICompatibleProvider._create_with_fallback)
    assert "self.client.chat.completions.create(" not in src and "create_chat_completion(" in src, "送り口の本体"
    src = inspect.getsource(ear.EarProvider._create)
    assert "self.client.chat.completions.create(" not in src and "create_chat_completion(" in src, "耳の明示キャッシュ"
    for mod in (salia, touten):
        src = inspect.getsource(mod)
        assert "self.client.chat.completions.create(" not in src, f"{mod.__name__} に直接の呼び出しが残っている"
        assert "create_chat_completion" in src, f"{mod.__name__} が手当てのある送り口を使っていない"


if __name__ == "__main__":
    run_test("apply_thinking: off は常に none で組み立てる", test_apply_thinking_off_is_always_none)
    run_test("apply_thinking: DeepSeek は変わらない", test_apply_thinking_deepseek_untouched)
    run_test("送る直前: low で1回だけ送り直して覚える", test_retry_with_low_once_and_remember)
    run_test("送る直前: 覚えた組には最初から low", test_straight_to_low_next_time)
    run_test("送る直前: 接続先が違えば混ぜない", test_other_base_url_not_affected)
    run_test("送る直前: low でも断られたら2回で止めて覚えない", test_low_also_rejected_raises_and_is_not_remembered)
    run_test("送る直前: 関係ない失敗は送り直さない", test_other_errors_are_not_retried)
    run_test("送る直前: none 以外はそのまま", test_non_none_is_untouched)
    run_test("送る直前: none を受け付けるなら今まで通り", test_none_accepted_is_unchanged)
    run_test("送る直前: ストリームの指定を保つ", test_stream_kept_on_retry)
    run_test("送る直前: low のときだけ出力枠に余白を足す", test_low_adds_thinking_headroom)
    run_test("送る直前: 大きい枠には余白を足さない", test_low_keeps_large_cap)
    run_test("送る直前: 接続先のパスの大小は区別する", test_base_url_path_case_kept)
    run_test("送り口: 2回目からは最初から low", test_provider_retries_and_next_send_is_low)
    run_test("送り口: 退避先が断ったら退避先を覚える", test_provider_fallback_remembers_actual_model)
    run_test("送り口: 送り直し後の窓超えも包まれる", test_provider_context_exceeded_after_retry_is_wrapped)
    run_test("送り口: 本体の大きい枠は変えない", test_provider_main_cap_untouched)
    run_test("直接の呼び出しが全部手当てのある送り口を通る", test_all_direct_sends_go_through_helper)
    print(f"\n{passed} passed / {failed} failed")
    sys.exit(1 if failed else 0)
