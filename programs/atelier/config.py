"""atelier サテライトの設定値。

環境変数で上書きできる（既定値はカノンの dev マシン向け）。
ここに出してあるのは「機械ごとに変わる値」だけで、柚月が触る必要はない。
"""
import os
from pathlib import Path

# --- ComfyUI 実行環境 ---
# 柚月専用インスタンス。カノンの ComfyUI（GPU0 / 8188 / D:\AI\output）とは
# カード・ポート・出力先を全て分けてあるので、どちらを再起動しても相手に影響しない。
COMFY_DIR = os.environ.get("CG_ATELIER_COMFY_DIR", r"D:\AI\ComfyUI")
COMFY_PYTHON = os.environ.get(
    "CG_ATELIER_COMFY_PYTHON", r"D:\AI\ComfyUI\.venv\Scripts\python.exe")
COMFY_HOST = os.environ.get("CG_ATELIER_HOST", "127.0.0.1")
COMFY_PORT = int(os.environ.get("CG_ATELIER_PORT", "8189"))
COMFY_GPU = os.environ.get("CG_ATELIER_GPU", "1")
COMFY_OUTPUT = os.environ.get("CG_ATELIER_OUTPUT", r"D:\AI\output_yuzuki")

BASE_URL = f"http://{COMFY_HOST}:{COMFY_PORT}"

# --- モデル一式（D:\AI\models。Krea2_Base.json と同じ組み合わせ）---
UNET_NAME = os.environ.get("CG_ATELIER_UNET", "krea2_turbo_fp8_scaled.safetensors")
CLIP_NAME = os.environ.get("CG_ATELIER_CLIP", "qwen3vl_4b_fp8_scaled.safetensors")
VAE_NAME = os.environ.get("CG_ATELIER_VAE", "qwen_image_vae.safetensors")
# CLIPLoader の type。Krea 2 は "krea2"
CLIP_TYPE = "krea2"

# --- 文字の筆（Ideogram 4・2026-09-18 追加）---
# 絵の中に文字をはっきり入れたいときの 2 本目の筆。同じ ComfyUI（GPU1 / 8189）で動く。
# 構成は配布元の公式ワークフロー image_ideogram4_t2i.json と同じ（本体と無条件側の 2 モデル）。
# ファイルが置かれていない環境では ComfyUI が依頼を受け付けないだけで、既定の筆には影響しない。
IDEO_UNET_NAME = os.environ.get("CG_ATELIER_IDEO_UNET", "ideogram4_fp8_scaled.safetensors")
IDEO_UNCOND_NAME = os.environ.get(
    "CG_ATELIER_IDEO_UNCOND", "ideogram4_unconditional_fp8_scaled.safetensors")
IDEO_CLIP_NAME = os.environ.get("CG_ATELIER_IDEO_CLIP", "qwen3vl_8b_fp8_scaled.safetensors")
IDEO_VAE_NAME = os.environ.get("CG_ATELIER_IDEO_VAE", "flux2-vae.safetensors")
IDEO_CLIP_TYPE = "ideogram4"
# 配布元のサンプラー設定（steps, mu, std）。cfg は 7.0、終盤 3 割だけ 3.0 に落とす
IDEO_PRESETS = {"turbo": (12, 0.5, 1.75), "default": (20, 0.0, 1.75), "quality": (48, 0.0, 1.5)}
IDEO_DEFAULT_STEPS = 12
IDEO_CFG = 7.0
IDEO_CFG_POLISH = 3.0
IDEO_CFG_POLISH_START = 0.7
IDEO_SIDE_MULTIPLE = 16      # 辺は 16 の倍数（モデルの制約）
# 1024² / 12 steps のウォーム実測 47 秒（RTX 3090・2026-09-18）。Krea 2 の約 1.7 倍
IDEO_BASE_SECONDS = 47
# 描き始めるのに要る空き。実測で 21.2GB 常駐
IDEO_NEED_MB = int(os.environ.get("CG_ATELIER_IDEO_NEED_MB", "21000"))

# --- 文章を構造化 JSON に書き直す LLM（magic.py）---
# Ideogram 4 は平文だと絵にならない（灰色の画像が返る）ので、柚月の文章を道具側で書き直す。
# 柚月と同じ DeepSeek Flash に、会話の文脈を積まずに頼む（固定の指示文＋柚月の文章だけ。
# 1 回あたり入力 約 1,600・出力 約 400 トークン）。2026-09-18 カノン決定:
# 手元の Ollama（gemma4:12b）で始めたが、GPU0 を 8GB 使ううえ配布版の利用者は Ollama を
# 持たないので Flash に一本化した。経路を 2 本持たない（どちらで直したかで絵の出方が変わる）。
# OpenAI 互換の chat/completions ならどこでも動く。将来ローカル LLM へ移すときは URL とモデル名を変える。
MAGIC_URL = os.environ.get("CG_ATELIER_MAGIC_URL", "https://api.deepseek.com/v1")
MAGIC_MODEL = os.environ.get("CG_ATELIER_MAGIC_MODEL", "deepseek-v4-flash")
# キーを探す環境変数（先にあるものを使う）。サーバの環境変数は子プロセスに受け継がれる
MAGIC_KEY_ENVS = ("CG_ATELIER_MAGIC_API_KEY", "CG_LLM_DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY")
MAGIC_TIMEOUT_SEC = float(os.environ.get("CG_ATELIER_MAGIC_TIMEOUT_SEC", "45"))
MAGIC_ATTEMPTS = 2      # 返事が形になっていなければ 1 回だけやり直す

# --- 生成の既定値（Turbo 蒸留モデルの推奨設定）---
# steps は 8〜12、cfg は 1.0。Turbo は蒸留済みなので steps を増やしても良くならず、
# cfg を上げると彩度が飛ぶ（3.0 以上で破綻）。
DEFAULT_WIDTH = 1024
DEFAULT_HEIGHT = 1024
DEFAULT_STEPS = 8
DEFAULT_CFG = 1.0
SAMPLER = "euler"
SCHEDULER = "simple"
MAX_SIDE = 2048          # これ以上は生成時間が跳ねる（2048² で約 123 秒）
MIN_SIDE = 256

# --- アイドル管理（ランチャーが使う。秒）---
# FREE: VRAM だけ解放（プロセスは生存）。次の draw で再ロード（ページキャッシュから約 33 秒）
# STOP: ComfyUI ごと終了して GPU1 を完全に空ける
IDLE_FREE_SEC = int(os.environ.get("CG_ATELIER_IDLE_FREE_SEC", str(20 * 60)))
IDLE_STOP_SEC = int(os.environ.get("CG_ATELIER_IDLE_STOP_SEC", str(50 * 60)))
LAUNCHER_POLL_SEC = int(os.environ.get("CG_ATELIER_POLL_SEC", "30"))
# 起動してから応答を待つ上限（実測 12 秒）。これを過ぎたら起動失敗として扱う
BOOT_TIMEOUT_SEC = int(os.environ.get("CG_ATELIER_BOOT_TIMEOUT_SEC", "180"))

# --- workspace 内のパス ---
# 生成物は workspace 配下でなければ see_image / upload_artifact が受け付けない。
WORKSPACE = Path(os.environ.get("CG_WORKSPACE", ".")).resolve()
GENERATED_DIR = WORKSPACE / "generated"                       # 柚月の作品置き場（JPEG）
DATA_DIR = WORKSPACE / "program_data" / "atelier"             # 台帳・ランチャー状態
JOBS_FILE = DATA_DIR / "jobs.json"
LAUNCHER_FILE = DATA_DIR / "launcher.json"
LAUNCHER_LOG = DATA_DIR / "launcher.log"

# --- draw が完成を待つときの上限（秒）---
# core の _run_program が別スレッドで動くようになった（2026-08-22）ので、ここで待っても
# サーバは止まらない。ただし manifest の timeout に達すると subprocess ごと殺され、
# 柚月には job_id すら返らなくなるので、必ずその手前で自分から切り上げる。
WAIT_MAX_SEC = float(os.environ.get("CG_ATELIER_WAIT_MAX_SEC", "120"))
WAIT_POLL_SEC = float(os.environ.get("CG_ATELIER_WAIT_POLL_SEC", "2"))

# --- 家のスタジオ（home_studio）と GPU1 を交代で使う（2026-09-12 カノン決定）---
# 描き始めるのに要る空き。Krea 2 は 1024² で 17.4GB 常駐（実測）。
# ComfyUI 自身が既に抱えている分は空きとして数える（gpu.room_for_draw）
DRAW_NEED_MB = int(os.environ.get("CG_ATELIER_DRAW_NEED_MB", "17000"))
# 空きが足りないとき、ComfyUI にモデルを降ろしてもらってから測り直すまでの待ち（秒）。
# /free は即座に返るが、VRAM の数字に反映されるまで少しかかる
GPU_FREE_SETTLE_SEC = float(os.environ.get("CG_ATELIER_GPU_FREE_SETTLE_SEC", "2"))
# 空くのを待つ上限（秒）。曲作りは 3 分台の曲で約 4 分（実測）なので、それより十分長く。
# 過ぎたら、ご主人様が別の用途で GPU を使っているとみなし、以前どおり描き始める（追い出さない）
GPU_WAIT_MAX_SEC = float(os.environ.get("CG_ATELIER_GPU_WAIT_MAX_SEC", "600"))

# 台帳に残すジョブ件数の上限（古いものから捨てる）
MAX_JOBS = 200
# 生成物の JPEG 品質。q90 で PNG の約 1/7 の転送量、認識精度は同等（2026-08-21 実測）
JPEG_QUALITY = 90
