"""ComfyUI の HTTP API クライアントと、Krea 2 用グラフの組み立て。

標準ライブラリ（urllib）だけで書く。サテライトは torch も diffusers も
ComfyUI の venv も持たない ＝ 依存は「ポートが生きているか」だけ。
"""
import json
import socket
import urllib.error
import urllib.parse
import urllib.request

import config


class ComfyDown(Exception):
    """ComfyUI に繋がらない（起動していない / 起動途中）。"""


class ComfyError(Exception):
    """ComfyUI が応答したが、内容がエラー。"""


def _request(method: str, path: str, body=None, timeout: float = 10.0):
    """ComfyUI に HTTP リクエストを投げ、(status, bytes) を返す。

    繋がらない場合は ComfyDown を投げる（＝起動していない、で扱う）。
    """
    url = config.BASE_URL + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        # 応答はあるのでダウンではない。本文をそのまま上に渡す
        return e.code, e.read()
    except (urllib.error.URLError, socket.timeout, ConnectionError, OSError) as e:
        raise ComfyDown(str(e))


def _json_request(method: str, path: str, body=None, timeout: float = 10.0):
    """レスポンス本文を JSON として読む。本文が空なら None を返す。

    注意: POST /free は 200 を返すが本文が空。JSON 解析すると落ちるのでここで吸収する。
    """
    status, raw = _request(method, path, body, timeout)
    if not raw:
        return status, None
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, None


def is_alive(timeout: float = 2.0) -> bool:
    """インスタンスが応答するか。"""
    try:
        status, _ = _request("GET", "/system_stats", timeout=timeout)
        return status == 200
    except ComfyDown:
        return False


def system_stats(timeout: float = 3.0):
    status, data = _json_request("GET", "/system_stats", timeout=timeout)
    return data


def queue_state(timeout: float = 3.0):
    """(実行中の件数, 待機中の件数) を返す。"""
    status, data = _json_request("GET", "/queue", timeout=timeout)
    if not isinstance(data, dict):
        return 0, 0
    return len(data.get("queue_running") or []), len(data.get("queue_pending") or [])


def free_memory(timeout: float = 10.0):
    """VRAM を解放する（プロセスは生かしたまま）。本文は空で返る。"""
    _request("POST", "/free", {"unload_models": True, "free_memory": True}, timeout=timeout)


def submit(graph: dict, client_id: str = "atelier", timeout: float = 15.0) -> str:
    """グラフを投入し prompt_id を返す。実測 0.03 秒で返る（生成完了は待たない）。"""
    status, data = _json_request("POST", "/prompt", {"prompt": graph, "client_id": client_id},
                                 timeout=timeout)
    if not isinstance(data, dict) or not data.get("prompt_id"):
        raise ComfyError(f"投入に失敗しました (HTTP {status}): {json.dumps(data, ensure_ascii=False)[:400]}")
    node_errors = data.get("node_errors")
    if node_errors:
        raise ComfyError(f"グラフが受け付けられませんでした: {json.dumps(node_errors, ensure_ascii=False)[:400]}")
    return data["prompt_id"]


def history(prompt_id: str, timeout: float = 10.0):
    """完了していれば履歴 dict、未完了なら None を返す。"""
    status, data = _json_request("GET", f"/history/{urllib.parse.quote(prompt_id)}",
                                 timeout=timeout)
    if not isinstance(data, dict) or prompt_id not in data:
        return None
    return data[prompt_id]


def interrupt(timeout: float = 5.0):
    """実行中のジョブを中断する。"""
    _request("POST", "/interrupt", {}, timeout=timeout)


def delete_queued(prompt_id: str, timeout: float = 5.0):
    """待機中のジョブを待ち行列から削除する。"""
    _request("POST", "/queue", {"delete": [prompt_id]}, timeout=timeout)


def fetch_image(filename: str, subfolder: str, ftype: str = "output",
                timeout: float = 30.0) -> bytes:
    """生成された画像のバイト列を取得する。"""
    qs = urllib.parse.urlencode({"filename": filename, "subfolder": subfolder or "", "type": ftype})
    status, raw = _request("GET", f"/view?{qs}", timeout=timeout)
    if status != 200 or not raw:
        raise ComfyError(f"画像の取得に失敗しました (HTTP {status})")
    return raw


def parse_outputs(hist: dict):
    """履歴から (状態, 画像リスト, エラー文) を取り出す。

    状態は "success" / "error" / その他（ComfyUI の status_str をそのまま）。
    """
    status = (hist.get("status") or {})
    status_str = status.get("status_str") or "unknown"
    images = []
    for node_out in (hist.get("outputs") or {}).values():
        for img in (node_out.get("images") or []):
            images.append(img)
    error_text = ""
    for m in (status.get("messages") or []):
        # messages は ["execution_error", {...}] 形式のペア
        if isinstance(m, (list, tuple)) and len(m) >= 2 and m[0] in ("execution_error", "execution_interrupted"):
            error_text = json.dumps(m[1], ensure_ascii=False)[:600]
    return status_str, images, error_text


def build_graph(prompt: str, negative: str, width: int, height: int,
                steps: int, cfg: float, seed: int, filename_prefix: str) -> dict:
    """Krea 2 の API 形式グラフを組み立てる。

    Krea2_Base.json（動作実績のあるワークフロー）と同じ構成:
        UNETLoader → KSampler → VAEDecode → SaveImage
        CLIPLoader → CLIPTextEncode ↗
        VAELoader  ───────────────↗

    prompt は自然文でも JSON 領域指定でも、そのまま CLIPTextEncode に渡すだけでよい
    （テキストエンコーダの Qwen3-VL が文字列として解釈する）。別コードパスは不要。
    """
    return {
        "1": {"class_type": "UNETLoader",
              "inputs": {"unet_name": config.UNET_NAME, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader",
              "inputs": {"clip_name": config.CLIP_NAME, "type": config.CLIP_TYPE,
                         "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": config.VAE_NAME}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": negative or "", "clip": ["2", 0]}},
        "7": {"class_type": "EmptyLatentImage",
              "inputs": {"width": width, "height": height, "batch_size": 1}},
        "8": {"class_type": "KSampler",
              "inputs": {"seed": seed, "steps": steps, "cfg": cfg,
                         "sampler_name": config.SAMPLER, "scheduler": config.SCHEDULER,
                         "denoise": 1.0,
                         "model": ["1", 0], "positive": ["5", 0], "negative": ["6", 0],
                         "latent_image": ["7", 0]}},
        "9": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}},
        "10": {"class_type": "SaveImage",
               "inputs": {"filename_prefix": filename_prefix, "images": ["9", 0]}},
    }


def build_graph_comic(prompt: str, ref_names: list, seed: int, filename_prefix: str) -> dict:
    """4コマ（Qwen 2.1 Turbo）の API 形式グラフを組み立てる。

    カノン側で動作を確かめた構成（D:\\AI\\yonkoma_test\\yonkoma_ref.py、2026-10-25）:
        UNETLoader → QwenImage21Cache → CFGGuider(cfg 1.0) ┐
        CLIPLoader ─┬→ TextEncodeQwenImage21 ───────────────┘→ SamplerCustomAdvanced(euler・8 step)
        VAELoader ──┘     ↑ images.image_1..N ← LoadImage（参照）
    参照は TextEncodeQwenImage21 の images.image_N（autogrow）に並べ、プロンプトで <imageN> と呼ぶ。
    ref_names は ComfyUI の input フォルダからの相対名（"atelier/xxx.png"）。
    """
    graph = {
        "1": {"class_type": "UNETLoader",
              "inputs": {"unet_name": config.COMIC_UNET_NAME, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader",
              "inputs": {"clip_name": config.COMIC_CLIP_NAME, "type": config.COMIC_CLIP_TYPE,
                         "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": config.COMIC_VAE_NAME}},
        "4": {"class_type": "TextEncodeQwenImage21",
              "inputs": {"clip": ["2", 0], "vae": ["3", 0], "prompt": prompt, "negative_prompt": "",
                         "resolution": config.COMIC_REF_RESOLUTION}},
        "5": {"class_type": "QwenImage21Cache",
              "inputs": {"model": ["1", 0], "device": "auto", "dtype": "default"}},
        "6": {"class_type": "CFGGuider",
              "inputs": {"model": ["5", 0], "positive": ["4", 0], "negative": ["4", 1], "cfg": 1.0}},
        "7": {"class_type": "EmptyLatentImage",
              "inputs": {"width": config.COMIC_WIDTH, "height": config.COMIC_HEIGHT, "batch_size": 1}},
        "8": {"class_type": "ManualSigmas", "inputs": {"sigmas": config.COMIC_SIGMAS}},
        "9": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "10": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
        "11": {"class_type": "SamplerCustomAdvanced",
               "inputs": {"noise": ["10", 0], "guider": ["6", 0], "sampler": ["9", 0],
                          "sigmas": ["8", 0], "latent_image": ["7", 0]}},
        "12": {"class_type": "VAEDecode", "inputs": {"samples": ["11", 0], "vae": ["3", 0]}},
        "13": {"class_type": "SaveImage",
               "inputs": {"filename_prefix": filename_prefix, "images": ["12", 0]}},
    }
    for i, name in enumerate(ref_names, 1):
        nid = str(50 + i)
        graph[nid] = {"class_type": "LoadImage", "inputs": {"image": name}}
        graph["4"]["inputs"][f"images.image_{i}"] = [nid, 0]
    return graph


def snap_side(value: int) -> int:
    """文字の筆（Ideogram 4）の辺の長さを、モデルの制約（16 の倍数）に合わせて切り上げる。"""
    m = config.IDEO_SIDE_MULTIPLE
    return max(config.MIN_SIDE, min(config.MAX_SIDE, ((int(value) + m - 1) // m) * m))


def ideogram_schedule(steps: int):
    """steps から配布元のサンプラー設定 (steps, mu, std) を選ぶ。

    配布元が用意しているのは 12 / 20 / 48 の 3 段階。mu と std は段階ごとの値なので、
    間の steps が来たら近い段階の値を使う（steps 自体は渡された数をそのまま使う）。
    """
    turbo, default, quality = (config.IDEO_PRESETS[k] for k in ("turbo", "default", "quality"))
    if steps <= (turbo[0] + default[0]) // 2:
        return steps, turbo[1], turbo[2]
    if steps <= (default[0] + quality[0]) // 2:
        return steps, default[1], default[2]
    return steps, quality[1], quality[2]


def build_graph_ideogram(caption: str, width: int, height: int, steps: int,
                         seed: int, filename_prefix: str) -> dict:
    """文字の筆（Ideogram 4）の API 形式グラフを組み立てる。

    配布元の公式ワークフロー image_ideogram4_t2i.json と同じ構成（2026-09-18 に実機で確認）:
        UNETLoader(本体) → CFGOverride(終盤だけ cfg 3.0) ┐
        UNETLoader(無条件側) ────────────────────────────┼→ DualModelGuider(cfg 7.0)
        CLIPLoader(ideogram4) → CLIPTextEncode → ZeroOut ┘         │
        Ideogram4Scheduler ＋ euler ＋ EmptyFlux2LatentImage → SamplerCustomAdvanced → VAEDecode

    caption は構造化 JSON の文字列（magic.compose が用意する）。
    **平文を渡すと絵にならず灰色の画像が返る**ので、必ず JSON にしてから渡すこと。
    negative prompt は無い（無条件側は文章を落として走るモデルで、否定文を受け取らない）。
    """
    steps, mu, std = ideogram_schedule(steps)
    return {
        "1": {"class_type": "UNETLoader",
              "inputs": {"unet_name": config.IDEO_UNET_NAME, "weight_dtype": "default"}},
        "2": {"class_type": "UNETLoader",
              "inputs": {"unet_name": config.IDEO_UNCOND_NAME, "weight_dtype": "default"}},
        "3": {"class_type": "CLIPLoader",
              "inputs": {"clip_name": config.IDEO_CLIP_NAME, "type": config.IDEO_CLIP_TYPE,
                         "device": "default"}},
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": config.IDEO_VAE_NAME}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"text": caption, "clip": ["3", 0]}},
        "6": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["5", 0]}},
        "7": {"class_type": "CFGOverride",
              "inputs": {"model": ["1", 0], "cfg": config.IDEO_CFG_POLISH,
                         "start_percent": config.IDEO_CFG_POLISH_START, "end_percent": 1.0}},
        "8": {"class_type": "DualModelGuider",
              "inputs": {"model": ["7", 0], "model_negative": ["2", 0],
                         "positive": ["5", 0], "negative": ["6", 0], "cfg": config.IDEO_CFG}},
        "9": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "10": {"class_type": "Ideogram4Scheduler",
               "inputs": {"steps": steps, "width": width, "height": height,
                          "mu": mu, "std": std}},
        "11": {"class_type": "EmptyFlux2LatentImage",
               "inputs": {"width": width, "height": height, "batch_size": 1}},
        "12": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
        "13": {"class_type": "SamplerCustomAdvanced",
               "inputs": {"noise": ["12", 0], "guider": ["8", 0], "sampler": ["9", 0],
                          "sigmas": ["10", 0], "latent_image": ["11", 0]}},
        "14": {"class_type": "VAEDecode", "inputs": {"samples": ["13", 0], "vae": ["4", 0]}},
        "15": {"class_type": "SaveImage",
               "inputs": {"filename_prefix": filename_prefix, "images": ["14", 0]}},
    }
