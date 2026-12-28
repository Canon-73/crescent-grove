# LLM thinking モード ＋ サリア個別LLM 設計

最終更新: 2026-06（フル対応で実装着手）。各社 thinking/reasoning API は変化が速いので、実装/改修時はこの表を最新化すること。

## 各社の現行 thinking/reasoning 仕様（2026年・調査済み）
| プロバイダ | パラメータ | 値 | 落とし穴 |
|---|---|---|---|
| **DeepSeek V4** | `extra_body={"thinking":{"type":"enabled"/"disabled"}}`（既定 enabled）＋ `reasoning_effort` | `high`/`max`（low/medium→high, xhigh→max） | thinking時 temperature/top_p/penalties 無効。disabled時 reasoning_effort 不可。**★ツール使用＋thinking時、assistant の `reasoning_content` を以降の全ターンの API 送信に含めないと 400**（ツール無しなら不要・無視） |
| **OpenAI (GPT-5.5)** | `reasoning_effort` | none/low/medium(既定)/high/xhigh | 非reasoningモデルに送ると error |
| **Claude (4.7/4.8)** | `thinking:{type:"adaptive"}` ＋ `effort` | low/medium/high / `type:"disabled"` | 旧 budget_tokens は新モデルで 400。ネイティブAPI（OpenAI互換でない） |
| **Gemini 3** | `thinking_level`（互換層は `reasoning_effort`→thinking_level 自動マップ） | low/medium/high（互換: low→low, medium→high, high→high） | Flashは無効化可、Proは完全停止不可あり。**★2026-12-18 前後から互換層は none を MINIMAL に読み替え、MINIMAL の無い gemini-3.8-flash は 400**（下の節） |
| **xAI Grok 4.3** | `reasoning_effort` | none/low(既定)/high | 旧 grok-4 は非対応＝送るとerror |

## 2026-12-19: Gemini が思考オフ（none）を断るようになった件
- **何が起きたか**: Gemini の OpenAI 互換の口は 2026-12-17 まで `reasoning_effort: "none"` を本当の思考オフとして扱っていた
  （柚月の耳の呼び出し 171 回のうち 169 回が思考 0 トークン。`logs/llm_usage.log` の total−in−out で照合）。
  12/18 前後（Gemini Helium の公開と同じ頃）から none を MINIMAL に読み替えるようになり、MINIMAL の無い `gemini-3.8-flash` は
  `400 Thinking level MINIMAL is not supported for this model.` を返す。素の口で `thinkingBudget: 0` を送っても 79 トークン考える＝
  **3.8 Flash も Helium も、思考ゼロにする手段はもう無い**。他のライブラリ（LiteLLM・Vercel AI SDK 等）も low に寄せて手当てしている。
- **手当て（core/llm.py の `create_chat_completion`）**: 実際に送る直前の共通の送り口。送り口の本体（`_create_with_fallback` の4か所）・
  耳の明示キャッシュ経路・Salia・読点の手直しが全部これを通る。
  - none を断られたら low で1回だけ送り直す。low で通った (接続先, モデル名) を覚え、以後その組には最初から low で送る（プロセスの間だけ）。
    接続先はスキームとホストだけ大文字小文字を区別しない。判定は status 400 かつ `thinking level (minimal|none) is not supported`。
  - none の代わりに low で送るとき、出力枠が 2048 未満なら 512 を足す。Gemini は思考も出力枠から使うので、Salia の枠 50 では
    思考 47 トークンで本文が空（finish_reason=length）になった。大きい枠（本体の会話・耳）には足さない（窓の関所は足す前の枠で数えるため）。
  - apply_thinking は今まで通り off を none で組み立てる（相手が決まる前に判断しない＝退避先・再生成の送り直しでも本当の相手で判断する）。
  - 意図的に残したこと: HTTP 200 のあとの SSE で断られる形には効かない（未観測）／本体の枠を 2047 などにすると余白で窓の境目を超えうる／
    URL のクエリで振り分けるプロキシは同じ接続先として覚える／Salia の独白（枠 150）は最大 662 トークンまで書ける。
  - テストは `tests/test_llm_thinking_retry.py`（オフライン 18 件）。Codex 3巡で収束。
- **柚月**: 普段の DeepSeek は reasoning_effort を送らないので何も変わらない（Codex が送信本文のバイト一致を確認）。
  耳は settings.json で `ear.thinking: "low"` にした（12/19・docs/GEMINI_EAR_DESIGN.md）。low は none を通らないので、この手当ても通らない。
- **思考が柚月の記憶に残らない点**: low は「必要なら考える」設定で、考えた分は履歴に残らない。試験（聴き取り・感想）では思考 0 だったが保証はない。
  考えた回は `llm_usage.log` の total−in−out で数えられる。思考の要約を履歴に残すかは未決。

## 統一抽象 `thinking ∈ {auto, off, low, medium, high}`
- `auto`=何も送らない（モデル既定）。`off`=各社の disable/none。`low/medium/high`=各社 effort にマップ（DeepSeekは high/max のみなので丸め、Grokは none/low/high 中心）。
- 非対応 provider×model には送らない（gpt-4o, 旧grok-4 等）。

## 設定スキーマ
```yaml
llm:
  provider/model/...   # 既存
  thinking: "auto"     # 新設
salia:
  enabled: true
  model: null          # null=メイン追従
  thinking: null       # null=メイン追従
```

## ★最重要: DeepSeek の reasoning_content 戻し（フル対応の核）
本アプリはツール多用。DeepSeek thinking ON では、**ツール呼び出しを含む assistant メッセージの `reasoning_content` を会話履歴に保持し、次以降の API messages に含める**必要がある（欠けると 400）。
- llm.chat の戻り `LLMResponse.reasoning_content` を、agent が conversation_history の assistant メッセージに保持。
- messages 構築時に assistant メッセージへ `reasoning_content` を付与して送る。
- `_sanitize_for_save`（context.py）は reasoning_content を保持（画像のみ除去）。
- 他社（reasoning_content を返さない/不要）では付与しないか無害。

## 実装範囲
- `core/llm.py`: モデル名推測（flash/pro）廃止、`apply_thinking()` 新設、`self.thinking` 適用、reasoning_content 取得。
- `core/context.py` / `core/agent.py`: assistant メッセージに reasoning_content を保持＋API送信に含める（DeepSeek 400 対策）。
- `core/salia.py`: 自前 model＋thinking。
- `server.py`: `LLMConfigReq` に thinking/salia_model/salia_thinking、update/get_llm_config 対応。
- `config.yaml`/`dist_template/config.yaml`: スキーマ。dev は柚月の希望に合わせ `llm.thinking` を明示（旧: flash名でthinking OFF）。
- `web/settings_llm.html`: main の thinking ドロップダウン＋サリア「メインと同じ」セクション。

## dev 影響
- 旧: `deepseek-v4-flash` 名推測で thinking OFF。新: 設定 `llm.thinking`。柚月は thinking を使う場面があるので auto/任意。移行時に dev config の `llm.thinking` を明示すること。

## 出典（2026調査）
- DeepSeek: https://api-docs.deepseek.com/guides/thinking_mode
- Claude: https://platform.claude.com/docs/en/build-with-claude/extended-thinking
- OpenAI: https://developers.openai.com/api/docs/models/gpt-5.5
- Gemini: https://ai.google.dev/gemini-api/docs/thinking
- Grok: https://docs.x.ai/developers/model-capabilities/text/reasoning
