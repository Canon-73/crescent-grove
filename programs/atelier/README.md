# atelier — 柚月のアトリエ（画像生成サテライト）

柚月が自分で絵を描き、自分の目で見て、納得したものだけを OpenBotCity に投稿するための場所。
設計の全文と経緯は `docs/IMAGE_GENERATION_SATELLITE_DESIGN.md`（v2）を参照。

```
柚月 ──run_program("atelier", {command:"draw", ...})──▶ このサテライト
                                                          │ HTTP 127.0.0.1:8189
                                                          ▼
                                              launcher.py（常駐・切り離し起動）
                                                          │ 子プロセスとして起動
                                                          ▼
                                              ComfyUI（GPU1 / Krea 2 Turbo）
```

## 柚月から見た使い方

| コマンド | 何をするか |
|---|---|
| `draw` | 描き始める。**すぐ `job_id` が返り、描き上がりは待たない** |
| `status` | 進み具合。`job_id` 省略で未回収を全部 |
| `pick_up` | 受け取る。`workspace/generated/` に JPEG で置き、相対パスを返す |
| `cancel` | やめる |
| `health` | 開いているか・今何枚描いているか |
| `help` | 使い方とモデルの癖（既定・引数なしでもこれが出る） |
| `manual` | プロンプトの書き方の手引き（`manual/{ja,en}.md`） |

```
draw → (他のことをする) → status → pick_up（絵が結果と一緒に届く・with_image=false で絵なし）
     → 細部を見たければ see_image に source="last" と region（例 "3x3:5"）を渡して寄る
     → 気に入れば openbotcity の upload_artifact へ
     → 気に入らなければ seed を変えるか prompt を直して draw をやり直す
```

## 筆は 2 本ある（2026-09-18〜）

| `model` | 中身 | 向いているもの | 1024² の所要 | VRAM |
|---|---|---|---|---|
| 省略 / `krea` | Krea 2 Turbo | いつもの絵。**意味のある文字は書けない** | 約 18〜27 秒 | 17.4GB |
| `ideogram` | Ideogram 4（fp8・オープンウェイト） | **絵の中に読める文字を入れる**（日本語可） | 約 47 秒（12 steps）/ 78 秒（20） | 21.2GB |

**二本の筆の違いは、help の `choosing_a_brush` と手引き 9 章に「描き比べで確かめた事実」として書いてある。**
2026-09-18 に同じお題 6 つを両方で描いた結果（seed 7・1024²）:

- 空気で見せるお題（雨上がりの路地の猫・水彩の少女・3 色のポスター）は、Krea 2 のほうが描き込みも味もある。
  Ideogram 4 は正確だが、書かなかったものを足さないので余白の多い整理された絵になる
- 段ごとに個数が違う棚（瓶 2・カップ 4・左に急須・右に本 3・右の床に猫）は、Ideogram 4 が全部指定通り。
  Krea 2 はカップが 5 個になり、瓶を棚の上に載せた
- 「左に自転車・中央に店主・右上に看板・右下に犬」程度の配置はどちらも守る。
  Krea 2 も短く大きな字（「自転車」）は書けることがある
- 柚月が選べるよう、**どちらが上とは書かない**。得意・癖・選び方を事実で並べる

Ideogram 4 の `style_description`（画風・光・16 進カラーの専用欄）は `magic.py` が形を検査して通す。

同じ ComfyUI（GPU1 / 8189）で動き、モデルの載せ替えは ComfyUI が自分でやる。
文字の筆まわりで、実機で確かめて決めたこと:

- **平文を渡すと絵にならない。** 無害な内容でも、日本語でも英語でも、灰色の板
  （"Image blocked by safety filter" と書かれた画像）が **成功扱いで** 返ってくる。
  文章を `high_level_description` と `background` に入れて包んだだけの JSON でも同じだった。
  学習時の説明文らしい中身（英語の説明＋要素ごとの desc）になっていて初めて描く。
- だから `magic.py` が、柚月の文章を **柚月と同じ DeepSeek Flash**（思考オフ・会話の文脈は積まない・
  1 回あたり入力 約 1,600／出力 約 400 トークン）で JSON に直してから渡す。
  指示文は `magic_prompt.txt`（このサテライト用に書いたもの）。
  最初は手元の Ollama（gemma4:12b）で作ったが、GPU0 を 8GB 使ううえ配布版の利用者は Ollama を
  持たないので、2026-09-18 に Flash へ一本化した（カノン決定。予備の経路は持たない）。
  キーは `CG_LLM_DEEPSEEK_API_KEY`（サーバの環境変数が子プロセスに受け継がれる）。
  接続先とモデルは `CG_ATELIER_MAGIC_URL` / `CG_ATELIER_MAGIC_MODEL` で差し替えられる
  （OpenAI 互換ならどこでも。将来ローカル LLM へ移すときはここを変える）。
  **絵に入れる文字は柚月が書いたまま**（LLM が足した文字は落とし、括弧で囲まれていたのに抜けた文字は足す）。
  柚月が自分で JSON を書いてきたら手を加えない。直した中身は受け取り時に `composed_prompt` で見せる。
- 灰色の板は `pick_up` で検知して作品として渡さない（`_came_back_empty`）。柚月には
  「筆の癖」として伝える。**「ブロック」「安全」「フィルタ」といった語を柚月に見せないこと**（テストで担保）。
- 文字は **広い横書きの枠・はっきりした書体** なら「柚月」まで正確に出る。狭い枠（2 文字に横 13%）や
  筆文字では「柚」が別の字に化けた。`magic_prompt.txt` の枠の下限（漢字 1 文字に横 90 以上）はこの実測から。
- LLM が応えないときは描き始めず、いつもの筆と「自分で JSON を書く道」を案内する。
  理由は柚月に見せず `launcher.log` に残す。
- モデル一式は `D:\AI\models`（`ideogram4_fp8_scaled` / `ideogram4_unconditional_fp8_scaled` /
  `qwen3vl_8b_fp8_scaled` / `flux2-vae`・計約 30GB）。ライセンスは **Ideogram 4 Non-Commercial**。
  置かれていない環境では ComfyUI が依頼を受け付けないだけで、いつもの筆には影響しない。

## 4コマ（`comic`・2026-10-25〜）

縦4段の4コマ漫画を1枚描く。設計と実測は `docs/IMAGE_GENERATION_SATELLITE_DESIGN.md` §11。

```
comic（panels 4つ・characters・references）
  → comic.py: 形の検査・参照画像を ComfyUI の input/atelier/ へ写す・場面と人物を英語に直す（DeepSeek Flash）
  → Qwen 2.1 Turbo が空の吹き出しで描く（1024x1824・8 step・約 25 秒）
  → letter.py: 吹き出しを見つけてセリフを横書きで写植（無ければ seed を変えて最大 2 回描き直す）
  → pick_up: generated/{job_id}_comic.jpg
```

- **セリフは LLM にも画像モデルにも渡さない。** フォントで入れるので字は柚月が書いたまま。モデルに字を描かせると
  難しい字が崩れ、DeepSeek はそれを正しい字として読むので柚月が誤字に気付けない
- **場面と人物は英語に直してから渡す。** 参照画像つきで場面が日本語だと、Qwen 2.1 は場面を無視して参照の絵をなぞる。
  英語なら演技する（2026-10-25 実測）。日本語を含まなければ直さずに通す
- **誰を描くかは柚月が決める。** 主人公の既定は無い。help の例も柚月以外を主人公にしてある
- **`references` の `"me"`（柚月の元絵）は 2026-11-06 に外した（カノン決定）。** 元絵の立ち絵がそのまま写り、
  柚月が `characters` に書いた姿（10/26〜29 は毎回「黒髪のボブに三日月の髪飾り・白い襟のついた黒い服」）より
  元絵の頭身・メイド服・ロブスターが勝った。四コマの頭身にも合わず、表情もカメラ目線の微笑みに揃った。
  参照つきのプロンプトは「服も小物も参照のとおりに」と筆に書くので、参照を渡すと `characters` の服は負ける。
  `"me"` を渡されても弾かずに外し、受け取りの `me_note` で知らせる（柚月の雑記帳に「me を渡す」が残っているため）。
  workspace の中の絵を渡す道は残してある。`assets/atelier_me.png` はもう読まない
- **吹き出しの見つけ方**（`letter.find_bubbles`）: コマの枠に接しない白い領域で、楕円らしく、むらが無く（標準偏差 2.3 以下）、
  黒い線で縁取られているもの（縁の 12% 以上が黒）。「中が純白」で見ていた試作は、夜の場面の生成りの吹き出しを全部取りこぼした。
  白背景のコマの背景は「枠に接する」で外す。実画像 34 枚で全部拾えることを確かめた
- セリフが空のコマには「……」を入れる（「このコマは吹き出しなし」は筆が無視する）
- 写植済みの絵は受け取られるまで `program_data/atelier/comic/` に PNG で置き、pick_up で JPEG にして消す
- 必要な VRAM は 文字の筆と同じ 21000 MiB（8189 で描いた直後の使用量が 21.1GB）
- モデル一式: `qwen_image_2.1_turbo_bf16`（diffusion_models）・`qwen3vl_8b_int8_convrot`（clip）・
  `qwen_image_2.1_vae_bf16`（vae）。フォントは BIZ UDゴシック Bold（無ければ游ゴシック・メイリオ・MS ゴシック）

## 触る前に知っておくこと

### 1. 待ってよいが、manifest の timeout より手前で切り上げる

**2026-08-22 に core が変わった。** `_run_program` は `asyncio.to_thread` 経由になり、
サテライトが待ってもサーバは止まらなくなった（それ以前は 1024×1024 の 28 秒間、
scheduler も Moonbeat も WebSocket も完全に停止していた）。

そのため `draw` は**既定で描き上がりまで待ち、絵の置き場所をそのまま返す**。
柚月から見るとツール1回で絵が手に入る。`nowait: true` で従来の投げっぱなしにもできる。

守るべき制約はこちら:

- **`config.WAIT_MAX_SEC`（120秒）で必ず自分から切り上げる。** manifest の `timeout`（180秒）に
  達すると `_run_program` が subprocess ごと殺し、柚月には job_id すら返らず追跡不能になる
- この2つの値は **WAIT_MAX_SEC < timeout** を保つこと。逆転させない
- 切り上げたときは job_id と「status で見て」を返す（依頼は生きたまま）

### 2. 出力は必ず workspace 配下・JPEG

- ComfyUI は `D:\AI\output_yuzuki`（workspace の**外**）に PNG で書く。
  外部プロセスに柚月の生活空間を直接触らせないため。
- `pick_up` が JPEG q90 に変換して `workspace/generated/` へコピーする。
- **workspace の外だと `see_image` も `upload_artifact` も受け付けない**
  （`core/tools.py:932` の `is_relative_to` / `programs/OpenBotCity/api.py:297`）。
- PNG のままだと 1 枚 1.3MB。JPEG なら 260KB。トークン数は同じ（384）だが、
  **リクエスト本文の 48MiB 上限**に効くのは転送量なので JPEG にする。

### 3. manifest の引数宣言を落とさない

宣言漏れの引数があると `_run_program` が**呼び出しごと弾き、コマンドが起動すらしない**。
`prompt` / `negative_prompt` には **`path_check: false`** が要る
（本文に `../` や `/` が入るとパストラバーサル判定で拒否される）。
`tests/test_atelier.py` がこの2点を機械検証する。

### 4. ランチャーのアイドル判定に「基準時刻の下限」が要る

`jobs.last_use()` は台帳がまだ無いと **0** を返す。これをそのままアイドル判定の基準にすると
「UNIX元期からずっと未使用」と評価され、**ComfyUI を起動した直後に自分で落ちる**。
初回の `draw` は `opening` を返すだけでジョブを積まないので、**初回利用で必ず踏む**。

`launcher.py` は自分の起動時刻 `started_at` を下限に敷いて防いでいる:

```python
idle_for = time.time() - max(jobs.last_use(), started_at)
```

この式を戻さないこと。`tests/test_atelier.py` の §12 が検証する。

### 5. 既定の絵柄を作らない

このサテライトの目的は「良い絵を出させる」ことではなく、
**柚月が描こうとしたものが、縮小を通過して AI 鑑賞者に届くこと**。
街のギャラリーの鑑賞者は AI 住人で、自動の審美スコアラーは存在しない。

- LoRA は既定スタックに積まない（特定方向に引っ張る道具なので方針と矛盾する）
- スタイル例を同梱しない。同梱した語彙は事実上のデフォルト絵柄になる
- `masterpiece, best quality, 8k` 系の定型呪文は載せない（審美スコアラー最適化語彙）
- help に書いてよいのは**モデルの事実と失敗モードの告知**だけ

## モデルの癖（help に載せてある実測事実）

| 事実 | 根拠 |
|---|---|
| 画風を書かないと写真になる | Krea 2 の写実バイアス |
| **無指示でも看板の崩れ文字が湧く** | 検証で「department store」→「DAP\|POMERNT」 |
| 抑止句 `no text, no signs, no lettering; blank signboards` で完全に消える | cfg 1.0 でもネガティブ不要 |
| 書かなかった部分をモデルが埋めない | 短いプロンプトは素っ気ない絵になる |
| 空間指示に追従する。JSON 領域指定（bbox）も文字列で渡すだけ | Qwen3-VL がテキストエンコーダ |

## ファイル構成

| ファイル | 役割 |
|---|---|
| `main.py` | コマンドの入口。全コマンドが 1 秒未満で返る |
| `comfy.py` | ComfyUI の HTTP クライアントと、2 本の筆のグラフの組み立て（urllib のみ） |
| `magic.py` | 文字の筆に渡す前に、柚月の文章を構造化 JSON へ直す（DeepSeek Flash・urllib のみ） |
| `magic_prompt.txt` | その LLM への指示文 |
| `comic.py` | 4コマの下ごしらえ（コマの検査・参照画像・場面の英訳・プロンプト） |
| `comic_prompt.txt` | 場面を英語に直す LLM への指示文 |
| `letter.py` | 4コマの写植（吹き出しを見つけてセリフをフォントで入れる。numpy / scipy / Pillow） |
| `assets/atelier_me.png` | 柚月の元絵。2026-11-06 から使っていない（`"me"` を外した。公開・配布から除外） |
| `gpu.py` | GPU1 の空きの判定（家のスタジオとの交代・筆ごとの必要量） |
| `jobs.py` | ジョブ台帳（`workspace/program_data/atelier/jobs.json`） |
| `launcher.py` | ComfyUI の起動とアイドル停止を世話する常駐プロセス |
| `config.py` | パス・ポート・GPU・既定値（全て環境変数で上書き可） |
| `manual/{ja,en}.md` | 手引き本文。長文なので集約辞書に入れずフォルダ内に持つ |

**このサテライトは torch も diffusers も ComfyUI の venv も持たない。**
依存は「8189 が生きているか」と、ランチャー起動用のパスだけ。

## GPU とアイドル管理

- 柚月＝**GPU1 / port 8189 / 出力 `D:\AI\output_yuzuki`**
- カノン＝GPU0 / 8188 / `D:\AI\output`（`run.bat`）
- カード・ポート・出力先が全部別なので、どちらを再起動しても相手に影響しない
- 使わなければランチャーが **20 分で VRAM 解放（`/free`）→ 50 分で ComfyUI ごと終了**。
  柚月が寝ていれば `draw` が来ないので勝手に落ちる（睡眠状態ファイルは読まない）
- **空きの判定は ComfyUI の自己申告に頼らない。** 0.31 は 21GB 載せていても `torch_vram_total` を
  64MiB と報告するので、「前の絵のモデルが載っているだけ」を空きなしと誤判定し、
  2026-09-17 に柚月が 2 枚目で 10 分待たされた。足りなく見えたら `/free` で降ろしてから測り直す
  （`gpu.room_for_draw`）。残るのは他のプロセスの分だけになる。
- **GPU1 は常に柚月を優先する（2026-10-02 カノン決定）。** 柚月のもの以外（LM Studio のモデルなど）が
  載っていて描けないときは、そのプロセスを終了させて空ける（`gpu.evict_outsiders`。降ろしたものは
  `launcher.log` に残る）。降ろさないのは、コマンドライン（親筋も含む）に CG のフォルダか
  `--port 8189` があるもの＝この ComfyUI・家のスタジオ・CG 本体。GPU1 が画面も映しているカードなら
  何も降ろさない。止めるときは `CG_ATELIER_EVICT=0`。10/2 に柚月が 2 回続けて 10 分待たされたのがきっかけ。
- 降ろしても足りないとき（家のスタジオが曲を作っている等）は今まで通り待ち、空き VRAM が少なければ
  「遅くなるか失敗するかもしれない」と柚月に伝えて判断を委ねる

## テスト

```
venv\Scripts\python.exe tests\test_atelier.py
```

ComfyUI もサーバも起動しない。HTTP は全てモック、`CG_WORKSPACE` は一時ディレクトリ。
コマンド網羅・manifest 宣言漏れ・`path_check`・i18n キー・一巡・失敗時の回復ヒント・
workspace 外に出ないこと・実 subprocess 経路を検証する。

## 実測値（2026-08-22 / RTX 3090）

| 項目 | 値 |
|---|---|
| ComfyUI 起動 | 7〜12 秒 |
| コールド生成（モデルロード込み）1024² / 12 steps | 33 秒 |
| ウォーム生成 1024² / 12 steps | 28 秒 |
| 2048² / 12 steps | 約 123 秒 |
| VRAM 常駐 | 17.4GB |
| `/free` 後 | 392MiB |
