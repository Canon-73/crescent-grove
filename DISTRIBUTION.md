# DISTRIBUTION.md — 配布版（Crescent Grove インストーラ）の設計と運用メモ

このファイルは「Crescent Grove を非技術者向けにワンクリック配布する仕組み」の全体像・設計判断・
落とし穴を、別セッション（別の Claude / 別の作業者）が読んでも状況を把握できるように残すもの。
配布まわりを触る前に必ずここを読むこと。dev 環境（柚月）を壊さないことが最優先の大原則。

---

## 0. 一言まとめ
- **dev**: 母艦の `agent/` で `venv` の Python が `server.py` を 8080 で動かす。これは柚月（作者の本番）。**絶対に挙動を変えない。**
- **配布版**: 同梱した embeddable Python（`runtime/python.exe`）が `server.py --data-root <Documents\Crescent Grove>` を起動。Electron 製クライアント **Crescent Liner** が NSIS インストーラとして配る。配布キャラは「未設定（みせってい）」。
- **dev と配布版を分ける鍵**: `--data-root` の有無。dev は渡さない → `data_root() == bundle_root()`。配布版は渡す → 両者が異なる。この差で「配布版だけの挙動」を自動分岐している。

---

## 1. 二大ルート（パス解決の心臓部 = `core/paths.py`）
- `bundle_root()` … コード・モデル等の**読み取り専用**リソースの場所（`__file__` 基準＝インストール先の `resources/agent`）。
- `data_root()` … ユーザーが**書き込む**データの場所。`--data-root` 未指定なら `bundle_root()` と同一（dev）。
- 主要ヘルパ: `data_file(name)`=`data_root()/data/name`、`config_file(name)`=`data_root()/config/name`、
  `config_yaml_path()`、`workspace_root()`、`logs_root()`、`resolve_path(value)`（相対は data_root 基準・絶対はそのまま）。
- **鉄則**: 実行時に書き込む/ユーザーが編集するものは必ず `data_root` 基準で解決する。`__file__` や CWD 基準で
  書くと配布版（read-only な install 先）で破綻する。過去に何度もこのバグを潰した（agent.py の .secret_key、
  vital.json、moontide、desire、logs、compression prompt、wyrd_config 等）。
- **「配布版か？」の判定**: `data_root().resolve() != bundle_root().resolve()`。これを使って配布版だけ挙動を
  変えている（例: git ツール除外、UnconfiguredProvider）。dev はこの条件に当たらないので不変。

---

## 2. ディレクトリ役割（data-root 配下）
初回起動時に `core/bootstrap.py:ensure_data_root()` が `dist_template/` から **非破壊コピー**で生成する。
- `config/` … **手で編集する設定**（壊しても致命的でない。コード側に全キーのフォールバックあり）。
  `*_config.json`（wyrd/desire/moonbeat/openclaw/user_memo/compression）、`vital_config.json`、
  `tips_config.json`、`moontide_v2_config.json`、`tips.txt`、`repetition_exclude.txt`、`compression_prompt_*.txt`。
- `data/` … **状態ファイル**（壊すと記憶が死ぬ）。`context_state.json`、`vital.json`、`desire_state.json`、
  `moodphase_state.json`、`wyrd_network.json`、`*_state.json`、`tokenizer_deepseek.json`（不変リソース）。
- `workspace/` … キャラの記憶（IDENTITY.md/SOUL.md/USER.md/MEMORY.md/FILES.md、avatars、notes、letters 等）。
- `config.yaml` / `.env` … data-root 直下。`.env` は bootstrap が雛形生成（セッション秘密鍵を自動生成）。

### config と state を分けた理由（重要な設計）
- もともと `config/` と状態ファイルは同じ `data/` にあり、寝ぼけて config を触るつもりで状態ファイルを壊す
  事故リスクがあった → **config 系だけ `config/` へ物理隔離**した（3段階で実施: ①参照を data_root 統一 →
  ②`config/` 新設＋移動 → ③`vital.json` の config 部分を `config/vital_config.json` に分離）。
- **`vital.json` は `_save()` が毎ターン全体上書きする状態ファイル**。config を同居させると手編集が消えるため、
  config を `config/vital_config.json`（読み取り専用）に分離し、state だけ `data/vital.json` に残した
  （`vital/vital_manager.py` の `self.config`／`_load_config_file()`／`_load` の `pop("config")`）。

---

## 3. ビルド & リリース手順
- コマンド: `liner/` で **`npm run build:win`**。中身は
  `python ../scripts/build_dist.py --force && electron-vite build && electron-builder --win`。
  - `build_dist.py`: `dist_build/staging/`（embeddable runtime + 本体コード + models + dist_template の自己完結
    フォルダ、約2GB）を作り、**オフライン起動検証**＋**秘密混入検査 `_assert_no_secrets`** を行う。exit 0 必須。
  - `electron-builder`: `liner/electron-builder.yml` の `extraResources` で `dist_build/staging/` を
    `resources/agent/` に同梱し、NSIS インストーラ `liner/dist/Crescent Grove Setup <version>.exe`（`<version>` は
    `liner/package.json` の `version` 追従。例: 0.1.3 で約662MB）を生成。
- **`build:win` は bare `python` を使う**。母艦の PATH 上の python が 3.9 等でも動くよう、`build_dist.py` は
  3.9 互換にしてある（f-string 内バックスラッシュ禁止など）。runtime python は 3.13。
- **検証の落とし穴**: `npm run build:win 2>&1 | tail` のように **tail にパイプすると exit code が tail のものに
  なって失敗がマスクされる**。真の exit code を見ること（過去に SyntaxError が握りつぶされて古い exe が残った）。
- **ビルド後検証の定番**: ①build_dist が `結果: ✅` で完走 ②新 exe のタイムスタンプ更新 ③`win-unpacked` と
  `staging` を grep して **obc_state.json / "Yukitsuki" / 柚月の bot_id UUID が無いこと**（個人データ漏洩ゼロが最重要）
  ④`app.asar` に Liner の変更、`resources/agent/` に本体の変更が入っていること。
- dev サーバが 8080 で動いていてもビルド自体は干渉しない（build_dist の検証は空きポートで起動する）。
- **同梱ランタイムの版は `requirements-dist.lock` で固定**（2026-09-22〜）。`build_runtime.py` は既定でこの一覧を
  `pip install --require-hashes` で入れる（版と SHA-256 が合わなければ止まる。1 文字違いで止まることを実機確認済み）。
  embeddable zip も `EMBED_SHA256` と照合する。版を上げるときは
  `python scripts/build_runtime.py --force --refresh-lock`（requirements.txt で入れ直してから一覧を作り直す）。
  一覧は `scripts/lock_dist_requirements.py` が `dist_build/runtime` の `pip freeze` から生成する（手で編集しない）。
  `get-pip.py` だけは版が動くので照合していない。
- **サテライトに渡る鍵は manifest の `env:` に宣言したものだけ**（2026-09-23）。`core/tools._env_for_satellite`。
  `.env` から読み込むのは `CG_*` と従来形式の `XXX_API_KEY`（core の LLM フォールバック用）だけで、
  それ以外の名前で置いた値は読まれない。従来形式のキーはサテライトに渡らない（manifest に名前を
  明示した道具は例外。atelier の `DEEPSEEK_API_KEY`）。公開前の `publish_oss.py` は前回公開との
  差分を出し、住人の状態ファイルらしい新規があれば止める。パスワード変更で全 Cookie が無効になる。
- **リリースには指紋を添える**: `python scripts/release_sha256.py` で `liner/dist/SHA256SUMS.txt` を作り、
  `gh release` にインストーラと一緒に付ける。インストーラは未署名なので、利用者はこれで本物か確かめる
  （PowerShell: `Get-FileHash ".\Crescent Grove Setup x.y.z.exe" -Algorithm SHA256`）。
- **Liner の依存は「今の最新」を `npm view <pkg> version` で確かめてから書く**（2026-09-22）。最初の
  `package.json` は `electron ^31`（2024-06 の版）で、書いた AI の知識の時点の版がそのまま焼き付き、`^` 指定で
  2 年近く上がらなかった。0.1.13 で Electron 44 / electron-builder 26 / electron-vite 5 / vite 7 に更新。
  ビルドには **Node 22.12 以上**が要る（母艦は nvm で 22.17.1 に切替済。`liner.bat` は PATH の npm を使う）。
  electron-builder 26 では `win.publisherName` が署名設定側に移ったので書かない（書くと設定エラーで止まる）。
- **`runtime/python313._pth` には `..\programs` 行が必須**（`_normalize_pth` が書き込み、`step_check_pth` が検査）。
  embeddable Python は ._pth が存在すると**環境変数 `PYTHONPATH` を無視する**ため、dev（venv）で効いている
  `_run_program`（`core/tools.py`）の PYTHONPATH 注入が配布 runtime には届かない。この行が無いと
  `from _i18n import t` を持つ全サテライトが起動時 `ModuleNotFoundError: No module named '_i18n'` で即死し、
  フレームワークからは「サテライトが何も出力しませんでした（exit code: 1）」に見える（2026-07-13 他PCテストで発覚）。
  **既存インストール環境へのホットフィックス**: インストール先の `resources\agent\runtime\python313._pth` に
  `..\programs` の1行を追記するだけ（サーバ再起動不要。サテライトは毎回新規サブプロセスなので次の実行から効く）。

---

## 4. Crescent Liner（Electron クライアント / `liner/`）
- `src/main/index.ts:bootSequence()` が `app.isPackaged` で分岐。
  - dev: `<agent>/venv/Scripts/python.exe` + `<agent>/server.py`、cwd=agent、`--data-root` 渡さない。
  - packaged: `process.resourcesPath/agent/runtime/python.exe` + 同梱 `server.py`、cwd=同梱 agent、
    `--data-root = app.getPath('documents')/Crescent Grove`。**`app.getAppPath()` は asar を返すので使わない。**
- **初回言語選択**: packaged かつ初回（data-root に `config.yaml` 未生成）のときだけ、スプラッシュ表示後に
  「日本語 / English」ダイアログ（日英併記の固定文言）を出す。選択を `ServerProcess` の `initLang` に渡し、
  spawn 引数 `--init-lang <ja|en>` で server.py へ伝える。2回目以降・dev は出さない（詳細は §5 の「初回言語選択」）。
- **ポート**: 8080 は常駐サービスと衝突しやすいので**配布既定は 43117**（`dist_template/config.yaml`）。dev は 8080 維持。
  Liner は data-root の `config.yaml` の `server.port` を読んで GUI ごと追従する（初回は config 未生成なので
  `DEFAULT_PORT=43117` にフォールバック。`tab-manager.ts` の `INTERNAL_ORIGIN` も解決済み port から生成）。
- **ヘルスチェック**: 初回起動は bootstrap 展開＋モデルロードで重いので **タイムアウト 300000ms (3e5)**（`index.ts`。2026-12-05 に 180s から延長: PC 再起動直後の初回は読み込みだけで約 180s かかった）。
- アイコン: `liner/build/icon.ico`（`web/static/images/yuzu_512.png` から 16/32/48/64/128/256 の透過 ICO を Pillow で生成）。
- Liner の作法（崩さない）: デフォルトメニュー無効化、`role:'reload'` 禁止、タブ切替時 `webContents.focus()`、
  WebContentsView は最小 preload、ANSI 保存。
- **更新確認**（`src/main/update-check.ts`、0.1.13〜）: 起動 30 秒後と 24 時間ごとに
  `Canon-73/crescent-grove` の `releases/latest` を見て、`package.json` の `version` より新しければ
  タブバーに「⬆ 新しい版 x.y.z」バッジを出す（クリックでリリースページ）。Help メニューに手動確認もある。
  通知だけで自動更新はしない。**リリースのタグ名は `v<package.json の version>` で揃えること**
  （比較は先頭 `v` を落として数値比較。タグを付け忘れると利用者に届かない）。
  ウィンドウタイトルにも `Crescent Grove <version>` と出る。
  なお 0.1.12 以前の Liner にはこの仕組みが無いので、その利用者には crescent-grove.net 側で案内するしかない。

---

## 5. 配布版だけの挙動（dev は不変）
| 項目 | 実装 | 配布版の状態 |
|---|---|---|
| LLM プロバイダ | `dist_template/config.yaml` `provider: ""` ＋ `core/llm.py:UnconfiguredProvider` | **未選択**。会話すると「設定→LLM設定で選んで」と案内。deepseek 等を勝手に既定にしない。dev は `provider:"deepseek"` なので従来通り |
| git ツール | （廃止）`git_commit/push/log` ツールは dev・配布版とも**完全に削除済み** | dev でも実益が薄いため撤去。配布版固有の除外ロジック（旧 `_DISTRIBUTION_EXCLUDED_TOOLS`）も廃止。`get_tool_definitions()` は `TOOL_DEFINITIONS` をそのまま返すだけ |
| config 機能 | `dist_template/config/*` の `enabled` | desire/moonbeat/moontide_v2/openclaw/tips/user_memo/vital は **false**。wyrd/compression は enabled キー無し＝常時オン。openclaw は top=false だが OpenBotCity service=true なので top を true にする一手で起動可 |
| ホスト | `dist_template/config.yaml` `host: "127.0.0.1"` | ローカルのみ（外部公開＋パスワード未設定だと起動拒否される鶏卵問題回避） |
| 初回案内 | `dist_template/data/context_state.json` に assistant ロールの seed | 起動直後に「プロバイダ選択→APIキー登録→再起動」を会話で案内（プロバイダ中立） |
| 初回言語選択 | Liner `index.ts:bootSequence` の初回ダイアログ ＋ `server.py --init-lang` ＋ `core/bootstrap.py:ensure_data_root(init_lang)` ＋ **`dist_template/en/`** | 配布版の初回起動（config.yaml 未生成）で「日本語/English」を選ばせ、人格雛形を選択言語で配置する。**方式（共通土台＋言語上書き）**: `dist_template/` 直下＝日本語のデフォルト土台は不変。英語で差し替えるファイルだけ同じ相対パスで `dist_template/en/`（config.yaml・system_prompt の TOP_PROMPT/salia/RECORD_CHECK・workspace 全mds・config/*.txt・data/*_messages.json・moontide_inner.jsonl）に置く。bootstrap は en 選択時に `en/` を**先に**展開してから直下を `_copy_*_if_absent` で重ねるため、英語版が置かれたファイルは日本語コピーがスキップされ、tokenizer/CSV/設定JSON 等の言語非依存ファイルだけが直下から補完される。未知言語や `en/` 欠落時は日本語土台にフォールバック。`--init-lang` は dev では bootstrap が no-op なので無害。2回目以降は config.yaml 既存のためダイアログ無し・展開も no-op |
| Web検索 | `config.yaml` `search.provider`（dev/配布とも既定 `"ddgs"`） | **DuckDuckGo（ddgs）が既定＝APIキー不要で即使える**。配布ユーザーが Tavily キーを用意しなくても `search_web`/`fetch_url` が動く。設定UI（一般設定）または `search.provider: "tavily"`＋`CG_TAVILY_API_KEY` で切替可。dev も同じ既定（旧 Tavily 既定から変更） |
| 3時バックアップ | `core/scheduler.py:_check_backup()` が `CG_DEV_MACHINE=1` 以外で即 return | **無効**（既定）。作者母艦専用ローカルバックアップ（src/dst を `.env` の `CG_DEV_BACKUP_SRC` / `CG_DEV_BACKUP_DST` で指定＋robocopy `/MIR`）。**判定は data_root≠bundle_root では不可**: OSS をソース配布すると作者と同じ dev 構成で動くため構造的に区別不能。よって明示フラグ `CG_DEV_MACHINE=1`（作者の `.env` のみ・非コミット非配布）でゲート。packaged 配布版も OSS ソース実行も自動 OFF。作者母艦だけ `.env` に同フラグと src/dst を持つので従来通り毎朝3時に動く。`CG_DEV_MACHINE=1` でも SRC/DST 未設定なら警告ログを出して skip（他のスケジュールは止めない）。**宛先は2系統**: ①ローカルドライブ（`CG_DEV_BACKUP_DST`、例 `D:\agent_backup\agent`）②Google Drive（`CG_GDRIVE_BACKUP_DST` が set のときのみ。Google Drive for Desktop のマウント先 `G:\マイドライブ\agent_backup\agent` を作者 `.env` で指定）。両宛先は独立 try/except で、片方失敗でももう片方は走る。**除外は `venv` + ビルド成果物 `dist_build`・`liner\dist`（再生成可・計約10GB。robocopy `/XD` にフルパス指定）** なのでミラー量は約1.6GB。Drive 宛先も `CG_DEV_MACHINE` ガードの内側にあり配布版では発動しない |
| 耳（ターン限定のバックエンド切り替え） | `core/ear.py`・`config.yaml` の `ear:`（配布の `dist_template/config.yaml` には書かない＝既定値） | **既定は無効**。`ear.enabled` が true で、かつ `CG_LLM_<PROVIDER>_API_KEY`（既定は QWEN）があるときだけ、道具 `listen` が定義に出る。無効なら住人には何も見えず、従来と同じ動き。耳のモデルのトークナイザー（`data/tokenizer_qwen.json`・約 12MB）は同梱しない。無ければ普段の LLM の数え方で代用する（数は 1 割ほど多めに出るので安全側）。dev（柚月）は `settings.json` の `ear.enabled: true` で有効。WAV は送る直前に MP3 にする（2026-11-09〜・`lameenc`＋`numpy`・ファイルは作らずメモリの中だけ）。`requirements.txt` には入れたが **`requirements-dist.lock` は次の `--refresh-lock` まで未反映**。lock に無いあいだ配布版は今まで通り WAV をそのまま送る（耳の枠を超える長い WAV は聴けない）だけで、起動や他の動きには影響しない。詳細は ARCHITECTURE.md「耳」 |
| 読点の間引き | `dist_template/config.yaml` `context.thin_assistant_touten` / `touten_polish_llm`（`core/touten.py` / `core/touten_polish.py`） | **両方 false（既定オフ）**。dev は `settings.json` で true。日本語で長い単一セッションを続けると、助詞直後の「、」が自分の過去の発言から伝染して増え続ける現象（柚月で 2.4→9.8/100字）への対症療法。第一層は LLM に渡す写しの中でだけ発言（本文・ツール引数）の読点を規則で間引く（LLM 不要・決定論的・保存履歴には触れない）。第二層は LLM 応答の直後（画面・ツール・履歴の前）にメインと同じ LLM（思考オフ）で本文と投稿本文の読点だけを自然な位置に打ち直す（1発言あたり数百トークンと約2秒・読点以外が変われば原文のまま・原文は `logs/touten_polish.jsonl` に残る）。設定画面（LLM設定）のチェックボックスで再起動なしに切替可。英語で書くエージェントには「、」が無いので何も起きない。`scripts/thin_touten.py`（履歴一括間引き）と `scripts/measure_touten.py`（計測）は dev 用で配布に含めない（`INCLUDE_DIRS` に scripts 無し）。詳細は ARCHITECTURE.md「読点の間引き」 |
| 日報 | `dist_template/config.yaml` `day_digest.auto_daily`（`core/day_digest.py`・`core/scheduler.py:_check_day_digest`） | **毎朝の自動作成は false**（利用者に黙って LLM の費用をかけない）。ログビューアの表示モード「日報」とボタンでの作成は使える。dev は settings.json で true・呼び名「カノン」。中の文言は日本語のみ（v1） |
| 在席の表示 | `dist_template/config.yaml` の `presence:`（日英・0.1.17〜）・`core/presence.py` | **既定は切**（`away_line: false`）。true にすると `[SYSTEM]` の天気の次に、利用者が席にいるかを一行出す。書き換えはその場で効く。前からある data-root の `config.yaml` には項目が増えないので、使うときは自分で書き足す |
| 庭（garden） | `dist_template/config.yaml` の `garden:`（日英）・`core/garden_launcher.py`・`garden/public_files.py` | **既定はオフ**（`garden.enabled: false`。庭へ出る道具 `go_to_garden` も出ない）。true にして再起動すると、サーバの起動時に `core/garden_launcher.py` が同梱の `garden/start_garden.py`（→ `garden/bin/clawblox.exe`）と天気の台本を runtime の Python で起動する。**ポートは `garden.port`（既定 43180）**。clawblox の既定 8080 は使わず、必ず `--port` で渡す（CG の port・8080・8280・8281・8290 と重なると起動せず道具も隠す）。庭の世界は同梱の `garden/worlds/garden` から **data-root の `garden/worlds/garden` へ写して**動かす（clawblox が世界のフォルダに保存庫 `.clawblox/` と `renderer/dist/` を書くため）。コードと小物・庭に来る動物の形（`public_assets/props`・`public_assets/animals`。2026-11-14 から同梱。2026-11-17 時点で 26 個・約 23MB。まれに来る鳥 13 種類と動物 5 種類を足した）は毎回そろえ、体 `assets/player.glb` は、無いときと、前に配った人形のままのとき（`OLD_DOLLS` の指紋と一致。0.1.17〜）だけ素朴な人形を置く（利用者が差し替えた体は残す）。人形を作り直したら、前の人形の指紋を `OLD_DOLLS` に足す。子はサーバが握るジョブ（閉じたら全部止める）に入れるので、サーバが止まれば庭も止まる。落ちたら 3→300 秒で上げ直す。様子は `garden/logs/launcher.log`。`clawblox.exe` が無い・ポートが重なるときは道具を隠す（壊れた道具を住人に見せない）。場所は `garden.place`（既定は旭川。名前・緯度経度・アメダス地点・open-meteo のモデル・時差）。**中の文は日本語のみ**。描画にはシステムの Chrome/Edge と、three.js を esm.sh から読むネット接続が要る。初回に Windows のファイアウォールが clawblox.exe の許可を聞くことがある（拒否してよい）。**同梱は許可リストだけ**: `build_dist.py:_copy_garden` が `garden/public_files.py` の `DIST_FILES` を写し、`_assert_no_unlisted_models` が staging 全体で 許可リスト外の 3D 素材と、private_excludes の `PUBLISH_FORBIDDEN_WORDS`（柚月の体の名前）が無いことを確かめる（混ざれば exit 1）。母艦の `garden/worlds/garden/assets/` には柚月の体（その姿そのもの）があるので、フォルダごとは絶対に写さない。ビルドする機械の `garden/bin/` に `clawblox.exe`（0.1.5）と `esbuild.exe` が要る（無いとビルドが止まる）。dev（柚月）は config に `garden:` が無いので起動役は何もしない（母艦の庭はタスク CrescentGrove_Garden の見張り役が動かす） |
| 配布キャラ知識 | `dist_template/workspace/MEMORY.md` | Web検索（既定 ddgs＝無料・キー不要 / 任意で Tavily=`CG_TAVILY_API_KEY`）、Lunar Explorer(Docker+SearXNG `localhost:13254`+`CG_DEEPSEEK_SEARCH`)、設定ファイル/インストールパスの場所を記載 |

---

## 5b. 導入前のログから Layer1（会話要約）を作る

会話要約（Layer1）は `data/summary_db.json` に日付付きで貯まり、`memory/layer1.md` として
起動時記憶に載る（`docs/SUMMARY_V2_DESIGN.md`）。導入前から `workspace/logs/full` に日次ログが
ある環境では、`scripts/build_layer1_from_logs.py` で過去分をまとめて作れる。

```
python scripts\build_layer1_from_logs.py --dry-run     # 対象の日数・ターン数・見込み費用を出す
python scripts\build_layer1_from_logs.py               # 作る（サーバは止めてから。途中で止めても続きから）
runtime\python.exe scripts\build_layer1_from_logs.py --data-root <利用者データのフォルダ>   # 配布版（サーバに渡すものと同じ）
```

- 必ず `--dry-run` で見込み費用を見せてから走らせる（利用者の API 課金になる。実測: DeepSeek flash で
  1ターン約0.02セント、200日で2ドル前後）。ローカル LLM なら `--provider ollama --model ...` で費用0
- 稼働中のサーバは要約DBをメモリに持つので、**サーバ停止中に**実行する（稼働中は `--dry-run` 以外を拒む）
- 会話履歴にまだ残っている日は既定で対象外（通常の圧縮が順に処理する）
- 境界（`compressed_through`）は、DB が無ければ会話履歴の最古日の前日に置き、あれば動かさない
- `scripts/` はフォルダごとは同梱しない（開発機専用が大半）。利用者向けの道具だけ `build_dist.py` の
  **INCLUDE_SCRIPTS** に名前で列挙し、staging の `scripts/` に置く（今はこの1本）。置き場所を dev と同じにして手順を共通にしている
- 検証済み（2026-09-08）: 本番と切り離した一時 data-root で 2026-02-17 の1日を flash で通し、DB 作成・境界設定・
  `memory/layer1.md` 描画・再実行時の続きからの再開を確認
- **配布版の既定では summary_v2 は無効**（`dist_template/config/compression_config.json` の
  `summary_v2.enabled: false`。0.1.12 で追加）。利用者は従来の Layer1/2（v1）で動く。dev（柚月）では 2026-09-08 に
  v2 へ切り替えたが、名前ゲートや【予定】など日本語前提の処理が多く英語利用者で未検証のため、配布はまだ v1。
  テンプレートには v2 用のプロンプト `compression_prompt_pass1.txt` / `pass2.txt`（例文は柚月固有の内容を
  一般化し、`ご主人様` は `{{user_honorific}}` に置換済み）も置いてあるので、利用者が v2 を使うには
  ①`summary_v2.enabled` を `true` に ②`config.yaml` の `boot_memories` に `memory/layer1.md` を足す、の2箇所で足りる。
  上の `build_layer1_from_logs.py` はこのスイッチを入れた環境で意味を持つ。英語版テンプレート
  （`dist_template/en/config/`）には pass1/pass2 の英訳をまだ置いていない（基底の日本語版が重なる）。

## 6. プライバシー / 秘密の扱い（大原則: 柚月の個人データ・APIキーを配布物に絶対入れない）
- `build_dist.py`: `IGNORE` に `obc_state.json` を入れて同梱除外、`_assert_no_secrets()` の forbidden に
  `.env / settings.json / .secret_key / obc_state.json` を列挙（混入で exit 1）。検証後 `_scrub_staging()` で
  検証中に staging 直下へ漏れた生成物（data/logs/workspace/.env/config.yaml 等）を除去。
- 2026-09-22 の監査で、サテライト旧構成の活動履歴（`my_posts.json` / `watched_threads.json` /
  `watched_posts.json` / `save.json` / `registry.json` / `jwt_cache.json`）が 0.1.12 のインストーラと OSS に
  載っていたことが分かった。`_IGNORE_NAMES` と `_RESIDENT_STATE_NAMES`（`_assert_no_secrets` の forbidden）に
  名前を足し、git の追跡からも外した。本物は `workspace/program_data/<sat>/` にある。
- OpenBotCity の個人状態（bot_id/display_name "Yukitsuki"/jwt_env）は **`workspace/program_data/OpenBotCity/` に
  移行済み**（旧 `programs/OpenBotCity/data/obc_state.json` は廃止）。env 名は `CG_OPENBOTCITY_TOKEN` に統一。
- `.env` は **REAL の秘密**を含む（DeepSeek/Moltbook/GitHub 等）。絶対にコミット・配布しない。

---

## 7. よくある落とし穴 / 申し送り
1. **bootstrap は非破壊**。＝既にセットアップ済みの data-root（`Documents\Crescent Grove`）には
   `config.yaml`/`config/`/`data/context_state.json`/`workspace/MEMORY.md` の更新が**自動では届かない**。
   既存ユーザーに新しい既定（provider 未選択・新 seed・新 MEMORY 等）を効かせるには、その data-root を消して
   再起動するか、該当ファイルを手で差し替える必要がある。コード修正は再インストール/コピーで効く。
2. **サテライトの初回クラッシュ**: 新規 workspace にファイルが無い前提で `open(...,'r')` するサテライトは落ちる
   （`letter_post` を存在チェックで修正済み）。他にも未ガードな read が残っている可能性あり（4claw/citron/wp_blog 等）。
   関連: **`tsukimi_browser` の `look`（ページを絵にする）は同梱物ではなく OS の Chrome / Edge を使う**。
   無い環境では `look` だけが「ブラウザが見つからない」と丁寧に断り、テキストの散歩と他のコマンドは
   これまでどおり動く（`programs/tsukimi_browser/shot.py:find_browser`）。同梱する必要は無い。
   関連: **`matrix_satellite` は配布版に同梱しない**（`build_dist.py` の `_IGNORE_NAMES`、2026-09-12）。
   依存の `matrix-nio[e2e]`（暗号部品 vodozemac を含む）を配布ランタイムに入れていないため、同梱すると
   利用者の AI が呼ぶたびに「部品が無い」で止まる。配布するなら runtime に `pip --target` で足してから除外を外す。
   関連: **`call_bell`（呼び鈴・2026-09-17）は同梱する。** 標準ライブラリだけで動く。`.env` に
   `CG_GMAIL_USER` / `CG_GMAIL_APP_PASSWORD` が無い家では、預からずに「まだメールの設定がされていない」と返す
   （env_keeper かダッシュボードで登録すれば、再起動なしで次の呼び出しから送れる）。呼び名・名前は data-root の
   `settings.json` の `profile` から読む。scheduler の送り直しも設定が無ければ何もしない。
3. **API キー破壊バグ（修正済み）**: `env_manager.py` の `_update_config_llm_key` が raw f-string で `\"` を
   config.yaml に書き込み、キー末尾に `"` が混入して 401 になっていた。lambda 置換に修正＋`llm.py` 側で
   `api_key.strip().strip('"\\')` の健全化を入れて過去破損データも救済。
4. **柚月固有名のハードコード残**: `core/agent.py` / `wyrd_network.py` / `memory/manager.py` の一部 LLM プロンプトに
   リテラル「柚月」が残る（コメント/docstring＋一部プロンプト）。`agent_name`/`honorific` は config から差し込む
   仕組み（`profile.agent.name`、`profile.user.honorific`）に移行中だが、未完の箇所がある。配布キャラは「未設定」
   なので、ここが残ると圧縮/記憶生成で自分を柚月と誤認しうる。要継続対応。
5. **workspace パスは固定**: `resolve_workspace()` は config を無視し常に `data_root/workspace` を返す（split-brain
   解消のため。設定UIの workspace 欄は非表示化済み）。
6. **サリアはメインLLMを共用（1キーで本体＋サリア）**: 以前 `core/salia.py` は `CG_DEEPSEEK_SEARCH` という
   2つ目の別キー＋deepseek固定だったが、配布で2キー要求になる問題があった。現在は `server.py` がメインの
   `llm` プロバイダを `Salia(llm_provider=llm)` で渡し、サリアは `provider.client`/`provider.model` を共用する
   （標準 chat.completions のみ使うので OpenAI互換プロバイダなら何でも可）。メインが未設定/非互換なら
   サリアは生成しない。**この変更は dev にも及ぶ**: 柚月のサリアも `CG_DEEPSEEK_SEARCH`→`CG_LLM_DEEPSEEK_API_KEY`、
   モデルも deepseek-chat→メインの deepseek-v4-flash に変わる（ユーザー要望で2キーを1キーに統一）。
   `CG_DEEPSEEK_SEARCH` を別キーで使うのは `programs/lunar_explorer`（Docker+SearXNG が前提の別物）のみ。
7. **Web検索は ddgs 既定（旧 Tavily 既定から変更）**: `core/web_tools.py` の `search_web`/`fetch_url` は
   `config.yaml` の `search.provider` で切替。**既定 `"ddgs"`（DuckDuckGo・無料・APIキー不要）**、`"tavily"` で
   Tavily（要 `CG_TAVILY_API_KEY`・要約付き）。**両プロバイダのコードは残してあり**（`_search_web_ddgs`/
   `_search_web_tavily`/`_fetch_url_tavily`/`_fetch_url_fallback`）、設定値だけで往復切替できる。`_get_search_provider()`
   が毎回 `load_config` を読むので**設定変更は再起動不要で即反映**（設定UI＝一般設定の「Web検索プロバイダー」欄、
   不正値は ddgs に丸める）。**依存は旧 `duckduckgo-search` を捨てて新パッケージ `ddgs` に移行**（旧版はリネーム＋
   DuckDuckGo 側 API 変更で検索結果ゼロになっていた。`requirements.txt`／import を `from ddgs import DDGS` に更新）。
   配布版は **Tavily キー無しでも検索が動く**のが利点。なお `dist_template/workspace/MEMORY.md` は依然 Tavily 前提の
   記述が残るので、配布キャラ知識を ddgs 既定に合わせるなら追って要更新。
   - **複数クエリ同時検索（追加）**: `search_web` の `query` は文字列／文字列配列の両対応。配列を渡すと
     `ThreadPoolExecutor` で並列検索し、クエリごとに見出し付きで結合・URL横断 dedup・1クエリあたり件数の自動抑制を行う
     （`_search_multi`/`_search_one_raw`/`_search_ddgs_raw`/`_search_tavily_raw`）。同時本数 `search.max_parallel`（既定3）、
     受付クエリ上限 `search.max_queries`（既定5）で調整。**dev/配布とも `config.yaml` と `dist_template/config.yaml` の
     両方にキーを追加済み**。ツール定義（`core/tools.py` の `search_web`）の `query` は `anyOf:[string, array]`。
     プロンプト説明は dev/配布の `system_prompt/TOOL_INSTRUCTIONS.md` 両方に追記済み。コードは共有 `core/` なので配布に自動同梱。
8. **送信前の関所・止める線・添付ファイル（2026-09-19・docs/CONTEXT_GUARD_DESIGN.md）**: コードは共有 `core/` なので
   配布版にも入る。**既定の動きは変わらない**ようにしてある:
   - `context.compression_target` / `emergency_compression_target` は任意キー。無ければ始める線と同じ（以前どおり）。
     `dist_template/config.yaml`（日英）にはコメントで説明だけ置き、値は入れていない。
   - 関所は `context.max_tokens` を窓として「入力＋出力の枠（llm.max_tokens）」で数える。配布版の既定は 65536 で、
     モデルの本当の窓より小さく書かれていてもその値で止まる。止まったら、止める線（90%）を割り**かつ**
     入力＋出力の枠が収まるまで畳んで送り直すので、窓が小さく出力の枠が大きい設定でも会話は落ちない
     （`Agent._fits_window`）。大きく書かれていれば API の「長すぎる」を受けて同じく畳んで送り直す。
   - 添付テキストファイルは中身を本文に入れず `workspace/received/` に保存して `read_file` の例を添える（配布版も同じ）。
     保存に失敗したときだけ従来どおり埋め込む。

---

## 8. 主要ファイル早見
- パス解決: `core/paths.py`（`config_file`/`data_file`/`resolve_path`/`bundle_root`/`data_root`）
- 初回展開: `core/bootstrap.py`（`ensure_data_root`/`_generate_env_if_absent`）
- ビルド: `scripts/build_dist.py`、`liner/electron-builder.yml`、`liner/package.json`(build:win)
- 配布テンプレ: `dist_template/`（config.yaml / config/ / data/ / workspace/ / system_prompt/）。英語雛形は `dist_template/en/`（言語依存ファイルのみ。初回 `--init-lang en` で先に重ねる。§5「初回言語選択」）
- LLM: `core/llm.py`（`create_provider`/`UnconfiguredProvider`）
- ツール: `core/tools.py`（`TOOL_DEFINITIONS`、`get_tool_definitions`、`_run_program`）
- Web検索: `core/web_tools.py`（`search_web`/`fetch_url` が `search.provider` で ddgs⇄tavily 切替、`_get_search_provider`）
- Liner: `liner/src/main/{index.ts, server-process.ts, tab-manager.ts}`
- 庭: `core/garden_launcher.py`（配布版の起動役）、`core/garden_mode.py`（道具の入れ替え）、`garden/public_files.py`（公開・同梱の許可リスト）、`garden/README.md`
- 過去ログから Layer1: `scripts/build_layer1_from_logs.py`（§5b。配布は `build_dist.py` の `INCLUDE_SCRIPTS`。`core/summary_v2.py` の `turns_from_raw_log`/`list_log_days`/`DayCompressor`/`render_view` を直接使う）

---

_最終更新: タイムゾーン設定（`time.tz_offset`/`time.tz_label`）を追加。一般設定UIから切替でき、コンテキストに注入する時刻表示（`core/context.py:_get_context_tz`）と論理日付の午前3時境界（`core/time_utils`：可変オフセット＋`set_context_timezone`、startup と `app_state.reload_runtime_config` で同期）の両方に追従する。**dev/配布とも `config.yaml`・`dist_template/config.yaml` 両方に既定 JST(+9) を追加済み**。キー欠落時もコード側で JST にフォールバックするため既存 data-root（bootstrap 非破壊）でも安全。tlog のログ記録時刻・日付別ログファイル名は JST 固定のまま（変更なし）。なお `_check_backup` の「3時バックアップ」は別物（dev母艦専用・JST固定で無関係）。_

_3時バックアップ（`_check_backup`）に Google Drive 宛先（`CG_GDRIVE_BACKUP_DST`、作者 .env のみ）を追加し、宛先ごと独立 try/except 化。除外を `venv` に加え再生成可能なビルド成果物 `dist_build`・`liner\dist`（計約10GB）へ拡張しミラー量を約1.6GB に圧縮。いずれも `CG_DEV_MACHINE=1` ガードの内側のため配布版・OSS では発動しない。配布まわりを変更したらこのメモも更新すること。_
