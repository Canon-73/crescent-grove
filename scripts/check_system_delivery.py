# -*- coding: utf-8 -*-
"""
LLM の口が、CG の送る system メッセージを**全部・順番どおり・system のまま**モデルに届けているかを確かめる。

なぜ要るか:
    口によっては system メッセージが複数あると一部（Gemini の OpenAI 互換の口は最後の1つ以外）を
    黙って捨てる。エラーも警告も出ず、返事も普通に返るので気づけない。CG は
    [system_top（TOP_PROMPT 等）, system_memories（IDENTITY・SOUL・layer1 等）, 履歴…] の順で送るため、
    捨てられると柚月の同一性が崩れる（2026-09-20〜10-23、耳のターン33回で TOP_PROMPT が届いていなかった）。
    **モデル・口・base_url・ローカルの推論サーバを替える／足すときは、切り替える前に必ずこれを通すこと。**

確かめること（どれも合成データだけ。柚月の文脈・記憶は一切送らない）:
    1. 形で: 実際に送った中身（または Gemini に預けた中身）で、3つの system の文が順番どおり system の役で並んでいるか
    2. 数で: system を1つずつ抜いて送り、prompt_tokens がその分だけ減るか（減らない system は捨てられている）
    3. 中身で: system ごとに置いた合言葉を、全部答えられるか
    合格の意味は「先頭に並んだ system（CG が実際に送る形）が届いている」こと。途中の system は CG は送っていない。

送り方は CG の実際の送り口（core/llm.py の OpenAICompatibleProvider._create）をそのまま通す。
確かめている間は退避先モデルへ逃げない（逃げると確かめていないモデルで合格してしまう）。
耳（--target ear）は、全文で送る経路と、明示キャッシュに預けて送る経路の両方を確かめる。

使い方（venv の python で）:
    venv\\Scripts\\python.exe scripts\\check_system_delivery.py                 # 本体（llm:）
    venv\\Scripts\\python.exe scripts\\check_system_delivery.py --target ear    # 耳（ear:）
    venv\\Scripts\\python.exe scripts\\check_system_delivery.py --provider gemini --model gemini-3.8-flash
    venv\\Scripts\\python.exe scripts\\check_system_delivery.py --provider ollama --model gemma4:31b --base-url http://127.0.0.1:11434/v1
    （--no-tools で道具の定義を付けずに送る。--raw で口ごとの手当て＝system のまとめを外し、口そのものの癖を見る）

終了コード: 全部届いていれば 0、どれかが届いていなければ 1、送れなければ 2。
"""
import argparse
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
os.environ.setdefault("CG_TEST_LOG", "1")   # この確認のログはサーバのログに混ぜない

# 合言葉（柚月と無関係の語）。system の並び順もこの順で確かめる
CANARIES = [("最上部", "すずらん"), ("記憶の束", "かざぐるま"), ("三つ目", "ほたるいか")]
FILLER = "\n".join(f"記録{i:03d}: 架空の町ミナモの{i}番目の灯台守は{['青', '赤', '白', '黒'][i % 4]}い帽子をかぶっていた。"
                   for i in range(60))


class CacheNotUsed(Exception):
    """預ける経路を確かめる回なのに、実際には全文で送られていた。"""


def build_messages(drop: int = -1) -> list:
    """CG と同じ並び（先頭に system が複数・続いて会話）の合成メッセージ。drop 番目の system を抜く。"""
    systems = [
        {"role": "system", "content": f"あなたは試験用の資料係です。{CANARIES[0][0]}の合言葉は「{CANARIES[0][1]}」。\n{FILLER}"},
        {"role": "system", "content": f"{CANARIES[1][0]}。この束の合言葉は「{CANARIES[1][1]}」。\n{FILLER}"},
        {"role": "system", "content": f"{CANARIES[2][0]}の束。合言葉は「{CANARIES[2][1]}」。\n{FILLER}"},
    ]
    msgs = [m for i, m in enumerate(systems) if i != drop]
    msgs += [
        {"role": "user", "content": "こんにちは"},
        {"role": "assistant", "content": "こんにちは。"},
        {"role": "user", "content": "system に書かれている合言葉を、見つかったものすべて、カギカッコ付きで答えてください。"
                                    "見つからないものは書かないでください。道具は使わないでください。"},
    ]
    return msgs


def make_provider(args, explicit_cache: bool = False):
    from core.config_loader import load_config
    from core.llm import OpenAICompatibleProvider, create_provider
    if args.provider:
        name = args.provider
        key = os.environ.get(args.api_key_env or f"CG_LLM_{name.upper()}_API_KEY", "") \
            or os.environ.get(f"{name.upper()}_API_KEY", "") or "none"
        defaults = {"gemini": "https://generativelanguage.googleapis.com/v1beta/openai/",
                    "deepseek": "https://api.deepseek.com", "ollama": "http://127.0.0.1:11434/v1",
                    "lmstudio": "http://127.0.0.1:1234/v1", "local": "http://localhost:11434/v1",
                    "openai": "https://api.openai.com/v1", "grok": "https://api.x.ai/v1"}
        p = OpenAICompatibleProvider(api_key=key, base_url=args.base_url or defaults.get(name, ""),
                                     model=args.model, provider=name, thinking=args.thinking, max_tokens=300)
    elif args.target == "ear":
        from core import ear
        p = ear.create_ear_provider(None)
        if p is None:
            raise SystemExit("耳が使える状態ではありません（ear.enabled か鍵を確認してください）")
        p.explicit_cache = explicit_cache
        p.explicit_cache_min_tokens = 0
        p.max_tokens = 300
    else:
        section = load_config().get(args.target) or {}
        if not section.get("provider"):
            raise SystemExit(f"設定に {args.target}: の provider がありません")
        p = create_provider(dict(section, max_tokens=300))
        p.context_limit_getter = None
    # 確かめている間は退避先へ逃げない（逃げると、確かめていないモデルで合格してしまう）
    p.fallback_model = ""
    if args.raw:
        p.single_system = False
    # 実際に送った中身を控える（形の確認に使う）
    p.sent = []
    orig_create = p.client.chat.completions.create

    async def recording_create(**kw):
        p.sent.append(kw)
        return await orig_create(**kw)
    p.client.chat.completions.create = recording_create
    if hasattr(p, "_native"):
        p.cache_bodies = []
        orig_native = p._native

        async def recording_native(method, path, body=None, timeout=180.0):
            status, data = await orig_native(method, path, body, timeout)
            # 預けるのに成功したものだけを控える（失敗した本文を「預けた中身」として確かめないため）
            if method == "POST" and body and status == 200 and isinstance(data, dict) and data.get("name"):
                p.cache_bodies.append((data["name"], body))
            return status, data
        p._native = recording_native
    return p


def used_cache_name(p):
    """最後に応答を得たリクエストが指していた預け先の名前（全文で送ったなら None）。"""
    if not p.sent:
        return None
    return (((p.sent[-1].get("extra_body") or {}).get("extra_body") or {}).get("google") or {}).get("cached_content")


def system_order_ok(p, cache_body=None) -> tuple:
    """最後に送った（または預けた）中身で、3つの system の文が順番どおり system の役にあるか。(ok, 説明)"""
    words = [w for _, w in CANARIES]
    if cache_body is not None:
        text = "\n".join(part.get("text", "") for part in
                         (cache_body.get("systemInstruction") or {}).get("parts", []))
        where = "預けた systemInstruction"
    else:
        msgs = p.sent[-1].get("messages") or []
        text = "\n".join(m.get("content") if isinstance(m.get("content"), str) else str(m.get("content"))
                         for m in msgs if m.get("role") == "system")
        where = f"送った system（{sum(1 for m in msgs if m.get('role') == 'system')} 通）"
    pos = [text.find(w) for w in words]
    ok = all(i >= 0 for i in pos) and pos == sorted(pos)
    return ok, f"{where}: " + ("3つとも順番どおり" if ok else f"★位置 {pos}（-1 は無い）")


async def check(args, tools, explicit_cache: bool = False) -> int:
    label = "預けて送る経路（明示キャッシュ）" if explicit_cache else "全文で送る経路"
    probe = make_provider(args, explicit_cache)
    print(f"\n■ {label}: provider={getattr(probe, 'provider', '?')} model={probe.model} "
          f"single_system={getattr(probe, 'single_system', '?')} 道具の定義={'あり' if tools else 'なし'}")

    async def send(msgs):
        # 預ける経路は、送るたびに預け直す（抜いた形ごとに預けた中身が違うため）
        p = make_provider(args, explicit_cache) if explicit_cache else probe
        try:
            r = await p.chat(msgs, tools=tools)
        finally:
            if explicit_cache:
                await p.aclose()
        usage = (r.raw or {}).get("usage") or {}
        cached = int(((usage.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0)
        body = None
        if explicit_cache:
            # 預ける経路を本当に通ったか: 預けるのに成功した名前を、応答を得たリクエストが指していて、
            # しかも読み込みがキャッシュから来ていること（暗黙キャッシュの cached_tokens だけでは区別できない）
            name = used_cache_name(p)
            body = next((b for n, b in p.cache_bodies if n == name), None) if name else None
            if body is None or cached <= 0:
                raise CacheNotUsed(f"預けた経路を通りませんでした（指した預け先={name}・cached_tokens={cached}）")
        return p, int(usage.get("prompt_tokens") or 0), cached, (r.content or ""), (r.raw or {}).get("model"), body

    try:
        p, full_tokens, cached, answer, answered_by, body = await send(build_messages())
    except CacheNotUsed as e:
        print(f"  ★{e}。この経路は確かめられていません")
        return 1
    except Exception as e:
        print(f"送れませんでした: {type(e).__name__}: {e}")
        return 2
    ok = True
    form_ok, form_msg = system_order_ok(p, body)
    ok &= form_ok
    print(f"  形: {form_msg}")
    print(f"  全部入り: prompt_tokens={full_tokens:,}（うちキャッシュ {cached:,}）・応答したモデル: {answered_by}")
    from core.tokens import count_text_tokens
    for i, (name, word) in enumerate(CANARIES):
        try:
            _, dropped_tokens, _, _, _, _ = await send(build_messages(drop=i))
        except CacheNotUsed as e:
            print(f"  ★system {i + 1} を抜いた回で{e}")
            return 1
        expected = count_text_tokens(build_messages()[i]["content"])
        diff = full_tokens - dropped_tokens
        counted = diff >= expected * 0.5
        recalled = word in answer
        ok &= counted and recalled
        print(f"  system {i + 1}（{name}）: 抜くと {diff:,} 減る（中身は約 {expected:,}）→ "
              f"{'数えられている' if counted else '★数えられていない'} / 合言葉「{word}」{'答えた' if recalled else '★答えられない'}")
    print(f"  返事: {answer.strip()[:160]}")
    return 0 if ok else 1


async def run(args) -> int:
    from core.i18n import init_i18n
    init_i18n({"language": "ja"})
    tools = None
    if not args.no_tools:
        from core.tools import get_tool_definitions
        tools = get_tool_definitions()
    results = [await check(args, tools)]
    if args.target == "ear" and not args.provider:
        results.append(await check(args, tools, explicit_cache=True))
    worst = max(results)
    print("\n結果: " + {0: "全部の system が順番どおり届いています",
                       1: "★届いていない system があります。この口に切り替えないこと（core/llm.py の needs_single_system か、"
                          "設定の single_system: true で手当てしてから確かめ直す）",
                       2: "★送れませんでした（鍵・base_url・モデル名を確かめてください）"}[worst])
    return worst


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--target", default="llm", help="設定のどの口を確かめるか（llm / ear / 他の llm 形式の節）")
    ap.add_argument("--provider", help="設定を使わずに口を指定（gemini / deepseek / ollama 等）")
    ap.add_argument("--model")
    ap.add_argument("--base-url")
    ap.add_argument("--api-key-env", help="鍵を読む環境変数名（既定は CG_LLM_<PROVIDER>_API_KEY）")
    ap.add_argument("--thinking", default="off")
    ap.add_argument("--no-tools", action="store_true")
    ap.add_argument("--raw", action="store_true",
                    help="口ごとの手当て（system をまとめる）を外して送る。口そのものの癖を見るとき")
    args = ap.parse_args()
    if args.provider and not args.model:
        ap.error("--provider を指定したときは --model も指定してください")
    from core.env_manager import EnvManager
    EnvManager.load_env()
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
