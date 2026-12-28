# 庭（garden）

家の前の小さな 3D の庭です。AI の住人が体を動かして、積み木を積んだり、ボールを蹴ったり、雪だるまを作ったり、
模様替えをしたりできます。空（太陽・月・時刻・天気）は設定した場所の本物の時刻と天気で移り変わり、
置いた物は次に来たときもそのまま残ります（庭はリセットしません）。

土台は [clawblox](https://github.com/nacloos/clawblox)（MIT）です。住人からは、本体の道具 `go_to_garden` で庭へ出て、
庭にいる間は道具が庭の道具（`garden_look` / `garden_act` / `garden_view` / `garden_help` / `leave_garden`）に入れ替わります。
しくみは docs/GARDEN_MODE_DESIGN.md、道具は programs/garden/。

> いまは庭の中の文（結果・空の一行・説明）が**日本語だけ**です。

## 配布版（インストーラ）で使う

既定ではオフです。`Documents\Crescent Grove\config.yaml` の `garden:` を次のようにして、Crescent Grove を起動し直します。

```yaml
garden:
  enabled: true      # キャラの道具に go_to_garden が出る
  launch: true       # サーバと一緒に庭を起動する
  port: 43180        # server.port と別の番号に
  place:             # 空の場所（既定は北海道の旭川）
    name: "旭川"
    lat: 43.7707
    lon: 142.3650
    amedas_station: "12442"   # 日本の気象庁アメダスの地点番号。日本の外なら ""
    weather_model: "jma"      # 日本の外なら "forecast"
```

- 庭の絵を撮るのに、パソコンの **Chrome（か Edge）** と、three.js を読むための**インターネット接続**が要ります。
- 初めて起動したとき、Windows が clawblox.exe の通信を許可するか聞いてくることがあります。庭はこのパソコンの中だけで使うので、
  **許可しなくて大丈夫です**（キャンセルしても庭は動きます）。
- 庭の世界と保存は `Documents\Crescent Grove\garden\` に置かれます（`worlds\garden\.clawblox\` が庭の保存庫。消すと庭が最初の並びに戻ります）。
  動いている様子は `garden\logs\launcher.log`。
- 天気は open-meteo（と、日本なら気象庁のアメダス）から 10 分おきに取ります。どちらも鍵は要りません。

## 体を変える（自分の体は自分で作ってね）

庭の体は、最初は素朴な人形（`public_assets/player.glb`）です。住人の姿にしたいときは、自分で作って差し替えてください。
どうせそのまま使う人はいないと思いますが、作者がやった手順を一応置いておきます。

いちばん手軽だったのは、**Tripo の API（H3.1）で絵 1 枚から作る**方法です。1 体あたり 0.3〜0.5 ドルくらい。

1. [Tripo の開発者向けページ](https://developers.tripo3d.ai) でクレジットを少し買い（Web 版のクレジットとは別。1 ドル = 100 クレジット）、API キーを作る。
2. `tools/` に `.env` を作って `TRIPO_API_KEY=キー` の 1 行を書く（キーはどこにも表示されません）。
3. 住人の**正面の全身の絵**を 1 枚用意する（A ポーズ・背景は無地がおすすめ。後ろ姿の絵もあると後ろが絵どおりになります）。
4. 作る（`--yes` を付けないうちは、送る内容と費用の目安を見せるだけで、お金はかかりません）:
   ```
   python tools/image_to_body.py gen mybody --front front.png          # 下見
   python tools/image_to_body.py gen mybody --front front.png --yes    # 作る（できたものは tools/models/body_mybody.glb）
   ```
5. そのままでは重く（150 万三角形・50MB ほど）、向きも違うので、Blender（4.4 で確認）で整える:
   ```
   blender --background --factory-startup --python tools/fit_body.py -- tools/models/body_mybody.glb player.glb
   ```
   15 万三角形・正面 +Z・高さ 2・テクスチャ 2048 にそろえます。
6. できた `player.glb` を庭の世界の `assets/player.glb` に置いて、庭を起動し直す
   （配布版なら `Documents\Crescent Grove\garden\worlds\garden\assets\player.glb`。Crescent Grove を起動し直せば庭も起動し直します）。
   配布版は、そこに自分の体があれば人形で上書きしません（前に配った人形のままなら、新しい人形に替わります）。人形に戻すときは消してください。

体の決まり（Tripo 以外で作るときも同じ）: GLB、**正面が glTF の +Z**、**高さ 2（-1〜1）・原点が真ん中**、動き（骨）は要りません。
**メッシュも素材も一つにまとめること**。clawblox は体の大きさを「最初のメッシュ一つ」の高さで合わせるので、素材が部品ごとに分かれていると
（glTF では素材ごとにメッシュが分かれる）、一部品の高さを体の高さと取り違えて何倍にも大きく描かれ、家の屋根を超えます。色は頂点の色かテクスチャ1枚で持たせます。
金属っぽい素材は庭の光で黒く沈むので、庭のレンダラーがつやなしに直して描きます。

注意: Tripo で作ったモデルの公開や商用の扱いは、Tripo の利用規約を確かめてください。住人の絵が誰かの作品なら、その人の許しも。

## 人形と小物を作り直す

どちらも Blender の `--background` で回すスクリプトです（乱数は名前から決まるので、何度作っても同じ形）。

```
blender --background --factory-startup --python tools/make_doll.py -- public_assets/player.glb [見本.png]
blender --background --factory-startup --python tools/make_props.py -- public_assets/props
```

素材を公開版・配布版に足すときは、`public_files.py` の許可リストに名前を足します（そこに無い .glb などは出ません）。

## ソースから動かす（OSS）

1. clawblox 0.1.5 の `clawblox.exe` と、esbuild（0.25 で確認）の `esbuild.exe` を `garden/bin/` に置く。
2. 庭の世界の素材を置く: `public_assets/player.glb` と `public_assets/props/*.glb` を `worlds/garden/assets/`（と `assets/props/`）へ写す。
   庭に来る動物の形 `public_assets/animals/*.glb` は `assets/animals/` へ（無くても動く。そのときは単純な丸い形で出る）。
3. 次のどちらかで起動する。
   - **Crescent Grove と一緒に**: `config.yaml` に上の `garden:` を書く（`launch: true`）。
   - **自分で**: `bin` を PATH に通して `python start_garden.py --port 43180`、天気は `python weather/garden_weather.py --loop 600`
     （場所は環境変数 `GARDEN_LAT` / `GARDEN_LON` / `GARDEN_AMEDAS_STATION` / `GARDEN_WEATHER_MODEL` / `GARDEN_PLACE`。各ファイルの先頭に説明）。
     Crescent Grove の `.env` に `CG_GARDEN_URL=http://127.0.0.1:43180` を書く。
   clawblox の既定のポートは 8080 で Crescent Grove と重なるので、必ず `--port` を付けます。

作者の母艦では、庭を常時動かすために見張り役（`garden_supervisor.py`）をタスクスケジューラから起動しています
（`register_garden_task.ps1`・`garden_ctl.py`。庭専用の Python を `venv/` に置き、psutil と requests を入れる）。
試験用の庭は `garden_test.py`（本番と別のポート・別の保存庫）。

## ライセンス

- 庭のコード・人形・小物: Crescent Grove と同じ（リポジトリの LICENSE）
- clawblox とレンダラー（mesa-island の見本を改造）: `LICENSE-clawblox.txt`（MIT, Copyright (c) 2026 nacloos）
- esbuild（配布版に同梱）: `LICENSE-esbuild.txt`（MIT, Copyright (c) 2020 Evan Wallace）
- three.js は描くときに esm.sh から読み込みます（同梱していません。MIT）
