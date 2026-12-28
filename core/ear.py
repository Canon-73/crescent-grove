# core/ear.py
"""
耳 — 音を聴けるモデルに、そのターンの間だけ担当を替えるための部品。

何をするものか:
    住人（柚月）が「聴く」と決めたターンだけ、LLM を音の聴けるモデル（最初は Qwen3.8-Omni-Flash）に
    替える。ターンが終われば仕組みが必ず元の LLM に戻す（core/agent.py の process_message の出口）。
    住人への約束は「聴ける」ことで、モデルの名前は約束に入れない。差し替えは設定だけで済む。

ここにあるもの:
    - 設定の読み込み（config.yaml / settings.json の `ear:`。既定は無効＝何も起きない）
    - 耳用のプロバイダの生成（既存の OpenAICompatibleProvider をそのまま使う）
    - 耳のモデルの数え方でのトークン計数（トークナイザーが違えば同じ文脈でも数が変わる）
    - 音のファイルの読み込みと、履歴の中の「音の参照」の描き分け

履歴に音そのものは置かない:
    履歴に入れるのは {"type": "audio_ref", "path": ..., "turn": ...} という軽い参照だけ。
    送る直前（ContextBuilder._filter_conversation_history）に、
      - いま耳を借りているターンの参照 → 本物の音（input_audio）
      - それ以外（元の LLM へ送るとき・過去のターンの参照）→ 「ここでこの音を聴いた」という一文
    に描き分ける。こうすると状態ファイルに数 MB の base64 が残らず、途中で落ちて再起動しても
    音を受け付けない LLM に音が送られることがない（既定が「一文」なので、耳を知らない呼び出し元は安全側）。

設計と実測は docs/GEMINI_EAR_DESIGN.md。
"""

import asyncio
import base64
import hashlib
import json
import os
import time
import wave
from pathlib import Path
from typing import Optional

from core.i18n import t
from core.llm import (ImageRejectedError, OpenAICompatibleProvider,  # noqa: F401（テストが ear 経由で使う）
                      _leading_systems, _merged_offset, _system_text, create_chat_completion,
                      merge_system_messages)
from core.time_utils import tlog

# 音の参照の型名（会話履歴の content リストに入る部品）
AUDIO_REF_TYPE = "audio_ref"

# 受け付ける拡張子 → API に渡す format 名
_FORMATS = {".mp3": "mp3", ".wav": "wav"}

# 1 ファイルの上限（バイト）。base64 にすると 4/3 倍になる。
# Qwen は data-uri 1 つが 20,971,520 バイトまで（2026-09-20 実測: 14MB の wav は通り、19MB は 413）。
# 15,000,000 バイト → base64 で 20,000,000。224kbps の mp3 なら 9 分弱。
_DEFAULT_MAX_BYTES = 15_000_000

_DEFAULTS = {
    "enabled": False,
    "provider": "qwen",
    "base_url": "https://maas.qwencloudapi.com/compatible-mode/v1",
    "model": "qwen3.8-omni-flash",
    # 住人の普段と同じ思考オフ。Qwen は既定が思考ありで、思考ありの 80 万トークンでは
    # 入力検査の誤判定が出た（2026-09-20 実測）
    "thinking": "off",
    # 入力＋出力の枠の上限。Qwen3.8-Omni-Flash は入力 991,808（思考オフ）・文脈 1M。
    # 出力枠 16,384 を足して 1,000,000 に収める＝入力は 983,616 まで
    "context_limit": 1_000_000,
    "tokenizer_path": "data/tokenizer_qwen.json",
    "max_audio_bytes": _DEFAULT_MAX_BYTES,
    # 音 1 秒あたりのトークンの見積もり（Qwen の実測は約 7・Gemini は約 26〜32。設定で上書きする）
    "audio_tokens_per_second": 10,
    # 音の data の書き方。Qwen は "data:;base64,..."（data URI）、Gemini は素の base64
    "audio_data_uri": True,
    # 429（短時間のトークン量の上限）のとき、待って送り直す回数と待ち時間（秒）
    "retry_429": 2,
    "retry_429_wait": 35,
    # Gemini の明示キャッシュ（docs/GEMINI_EAR_DESIGN.md「明示キャッシュ」）。耳のターンの最初の呼び出しで
    # 文脈の頭（音の手前まで）を預け、同じターンの2回目以降を必ずキャッシュから読ませる。
    # Gemini の暗黙キャッシュは当たる保証がなく、2026-10 の実測では2回目以降の約3割が外れていた。
    # Gemini 以外では使わない（既定は無効）
    "explicit_cache": False,
    "explicit_cache_ttl": 600,          # 預ける時間の上限（秒）。ターンが終われば消すので、上限は保険
    "explicit_cache_min_tokens": 32768,  # これより短い文脈は預けない（預ける手間に見合わない）
}

_config_cache: tuple[float, dict] = (0.0, {})
_config_stamp: tuple = ()


def _config_files_stamp() -> tuple:
    """設定ファイル（config.yaml / settings.json）の更新時刻と大きさ。読み直すかどうかの判断に使う。"""
    try:
        from core.paths import config_yaml_path
        paths = [str(config_yaml_path())]
    except Exception:
        paths = ["config.yaml"]
    try:
        # 実際に load_config が読むのは data-root の settings.json（配布版は作業フォルダと別の場所）
        from core.paths import settings_path
        paths.append(str(settings_path()))
    except Exception:
        paths.append("settings.json")
    stamp = []
    for path in paths:
        try:
            st = os.stat(path)
            stamp.append((path, st.st_mtime_ns, st.st_size))
        except OSError:
            stamp.append((path, 0, 0))
    return tuple(stamp)


def load_ear_config(force: bool = False) -> dict:
    """`ear:` の設定を既定値と合わせて返す。

    道具の定義の組み立て（＝耳を使わない普段のターンも含む毎回の LLM 呼び出し）から呼ばれるので、
    設定ファイルが変わっていない限り読み直さない（更新時刻を見るだけ）。耳が無効の配布版でも、
    普段のターンに設定全体の読み込みを足さないため。
    """
    global _config_cache, _config_stamp
    now = time.monotonic()
    stamp = _config_files_stamp()
    if not force and _config_cache[1] and stamp == _config_stamp:
        return _config_cache[1]
    _config_stamp = stamp
    cfg = dict(_DEFAULTS)
    try:
        from core.config_loader import load_config
        user = load_config().get("ear") or {}
        if isinstance(user, dict):
            cfg.update({k: v for k, v in user.items() if v is not None})
    except Exception as e:
        tlog(f"[Ear] 設定を読めませんでした（無効として扱います）: {e}")
        cfg["enabled"] = False
    _config_cache = (now, cfg)
    return cfg


def _api_key(cfg: dict) -> str:
    name = str(cfg.get("provider") or "").upper()
    return os.environ.get(f"CG_LLM_{name}_API_KEY", "") or os.environ.get(f"{name}_API_KEY", "")


def is_enabled() -> bool:
    """耳が使える状態か（設定で有効、かつ鍵がある）。無効なら道具の定義にも出さない。"""
    cfg = load_ear_config()
    return bool(cfg.get("enabled")) and bool(_api_key(cfg))


# --- 耳のモデルの数え方 ---

class EarTokenCounter:
    """耳のモデルのトークナイザーでメッセージを数える。

    トークナイザーが違えば同じ文脈でもトークン数が変わる（住人の日本語は DeepSeek 比で Qwen 90%・
    ツール結果は逆に 101%。2026-09-20 実測）。元の LLM の使用率から推し量らず、必ず相手の数え方で数える。
    トークナイザーのファイルが無いときは core/tokens.py（元の LLM の数え方）で代用する。
    """

    _CACHE_MIN_LEN = 200
    _CACHE_MAX_CHARS = 20_000_000

    def __init__(self, tokenizer_path: str, audio_tokens_per_second: float = 10):
        self._path = tokenizer_path
        self._tok = None
        self._tried = False
        self._cache: dict[str, int] = {}
        self._cache_chars = 0
        self._audio_tps = float(audio_tokens_per_second or 10)

    def _ensure(self):
        if self._tried:
            return
        self._tried = True
        try:
            from tokenizers import Tokenizer
            from core.paths import resolve_path
            p = str(resolve_path(self._path))
            if os.path.isfile(p):
                self._tok = Tokenizer.from_file(p)
                tlog(f"[Ear] 耳のモデルのトークナイザーを読み込みました ({self._path})")
            else:
                tlog(f"[Ear] {self._path} が無いため、元の LLM の数え方で代用します")
        except Exception as e:
            tlog(f"[Ear] トークナイザーの読み込みに失敗（元の LLM の数え方で代用）: {e}")

    def count_text(self, text: str) -> int:
        if not text:
            return 0
        self._ensure()
        if self._tok is None:
            from core.tokens import count_text_tokens
            return count_text_tokens(text)
        if len(text) < self._CACHE_MIN_LEN:
            return len(self._tok.encode(text, add_special_tokens=False).ids)
        hit = self._cache.get(text)
        if hit is not None:
            return hit
        n = len(self._tok.encode(text, add_special_tokens=False).ids)
        if self._cache_chars + len(text) > self._CACHE_MAX_CHARS:
            self._cache.clear()
            self._cache_chars = 0
        self._cache[text] = n
        self._cache_chars += len(text)
        return n

    def count_messages(self, messages: list) -> int:
        from core.tokens import _get_tokens_per_image
        total = 0
        for m in messages:
            total += 4
            c = m.get("content")
            if isinstance(c, str):
                total += self.count_text(c)
            elif isinstance(c, list):
                for part in c:
                    if not isinstance(part, dict):
                        continue
                    kind = part.get("type")
                    if kind == "text":
                        total += self.count_text(part.get("text", ""))
                    elif kind == "image_url":
                        total += _get_tokens_per_image()
                    elif kind == "input_audio":
                        data = (part.get("input_audio") or {}).get("data") or ""
                        total += int(_AUDIO_SECONDS.get(id(data), 0) * self._audio_tps) or self._audio_by_size(data)
                    elif kind == AUDIO_REF_TYPE:
                        total += int(float(part.get("seconds") or 0) * self._audio_tps) or 2000
            for tc in m.get("tool_calls") or []:
                f = tc.get("function", {})
                total += self.count_text(f.get("name", "")) + self.count_text(f.get("arguments", ""))
        return total

    def _audio_by_size(self, data: str) -> int:
        # 長さが分からない音は大きさから見積もる（base64 2,700 文字 ≒ 2KB ≒ 1 トークン。多めに出る）
        return max(200, len(data) // 2700)


# base64 文字列（オブジェクト）→ 秒数。数えるときに長さから見積もれるようにする覚え書き
_AUDIO_SECONDS: dict[int, float] = {}


_COUNTERS: dict[tuple, "EarTokenCounter"] = {}


def _get_counter(tokenizer_path: str, audio_tps) -> "EarTokenCounter":
    """数える部品は使い回す（トークナイザーの読み込みに約1秒・数えた結果の覚え書きも持っているため）。"""
    key = (tokenizer_path, float(audio_tps or 10))
    if key not in _COUNTERS:
        _COUNTERS[key] = EarTokenCounter(tokenizer_path, audio_tps)
    return _COUNTERS[key]


def create_ear_provider(main_llm=None):
    """耳用のプロバイダを作る。使えない状態なら None。

    クラスは OpenAICompatibleProvider を少しだけ広げた EarProvider（system メッセージを1つにまとめる・
    明示キャッシュ）。温度と出力枠は元の LLM に合わせる（そのターンだけ話し方の設定が変わらないように）。
    """
    cfg = load_ear_config(force=True)
    key = _api_key(cfg)
    if not cfg.get("enabled") or not key:
        return None
    provider = EarProvider(
        api_key=key,
        base_url=str(cfg["base_url"]),
        model=str(cfg["model"]),
        temperature=float(getattr(main_llm, "temperature", 1.0) or 1.0),
        max_tokens=int(getattr(main_llm, "max_tokens", 4096) or 4096),
        provider=str(cfg.get("provider") or ""),
        thinking=str(cfg.get("thinking") or "off"),
    )
    # 耳は口に関わらず system を1つにまとめて送る（Gemini の互換の口は最後の system 以外を捨てる。core/llm.py）
    provider.single_system = True
    provider.explicit_cache = bool(cfg.get("explicit_cache"))
    provider.explicit_cache_ttl = max(60, int(cfg.get("explicit_cache_ttl") or 600))
    provider.explicit_cache_min_tokens = int(cfg.get("explicit_cache_min_tokens") or 0)
    provider.token_counter = _get_counter(str(cfg["tokenizer_path"]), cfg.get("audio_tokens_per_second", 10))
    limit = int(cfg.get("context_limit") or 0)
    provider.context_limit_getter = (lambda: limit) if limit > 0 else None
    provider.is_ear = True
    return provider


# --- 音のファイル ---

def _audio_seconds(path: Path, fmt: str) -> float:
    """音の長さ（秒）。分からなければ 0。"""
    try:
        if fmt == "wav":
            head = _wav_header(path)
            if head:
                return head["frames"] / float(head["rate"] or 1)
            with wave.open(str(path), "rb") as w:
                return w.getnframes() / float(w.getframerate() or 1)
        try:
            from mutagen import File as _MFile  # あれば使う（無くてもよい）
            mf = _MFile(str(path))
            if mf is not None and getattr(mf, "info", None):
                return float(mf.info.length or 0)
        except Exception:
            pass
        return _mp3_seconds(path)
    except Exception:
        return 0.0


def _mp3_seconds(path: Path) -> float:
    """MP3 の長さを先頭フレームのビットレートから見積もる（CBR 前提の概算。外れても支障はない）。"""
    rates = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0]
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            head = f.read(65536)
        start = 0
        if head[:3] == b"ID3" and len(head) >= 10:
            start = 10 + ((head[6] & 0x7F) << 21 | (head[7] & 0x7F) << 14 | (head[8] & 0x7F) << 7 | (head[9] & 0x7F))
            if start >= len(head) - 4:
                with open(path, "rb") as f:
                    f.seek(start)
                    head = f.read(8192)
                start_in = 0
            else:
                start_in = start
        else:
            start_in = 0
        for i in range(start_in, len(head) - 4):
            if head[i] == 0xFF and (head[i + 1] & 0xE0) == 0xE0:
                version = (head[i + 1] >> 3) & 0x03   # 3 = MPEG1
                layer = (head[i + 1] >> 1) & 0x03     # 1 = Layer III
                idx = (head[i + 2] >> 4) & 0x0F
                if version == 3 and layer == 1 and 0 < idx < 15:
                    kbps = rates[idx]
                    return max(0.0, (size - start) * 8 / (kbps * 1000.0))
        return 0.0
    except Exception:
        return 0.0


# --- WAV は MP3 にしてから耳へ渡す ---
#
# 耳のモデルへ一度に渡せる音の大きさには枠がある（max_audio_bytes。Gemini は 12MB）。WAV は無圧縮なので、
# ステレオ 44.1kHz 16bit だと約68秒で枠を超え、住人が python_lab などで作った曲を聴けなかった。
# そこで WAV は送る直前に MP3 にする（住人には何も見せない。ファイルも作らない＝メモリの中だけ）。
# 聴こえ方は変わらない: Gemini は音を内部で 16kHz 相当に落として聴き、数え方も秒数（1秒約32トークン）なので、
# 形式やビットレートで費用も変わらない。元から MP3 のものは作り直さない（劣化が重なるだけ）。
# lameenc か numpy が無い環境（配布版の古いランタイム等）では、今まで通り WAV をそのまま送る。

# 変換を試みる WAV の大きさの目安（これより大きいものは読み込まない。40分ほどのステレオ 16bit に当たる）
_WAV_CONVERT_MAX_BYTES = 450_000_000
# 使うビットレート（kbps）。高い方から試し、枠に収まる最初のものを使う
_MP3_BITRATES = (192, 160, 128, 96, 64)
# LAME が受け付ける入力の周波数。これ以外は 48kHz に直してから渡す
_LAME_RATES = (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000)
# 読む WAV の周波数の範囲（これを外れる頭は壊れているとみなし、変換しない）
_WAV_MIN_RATE = 4000
_WAV_MAX_RATE = 768000
# 変換した MP3 の覚え書き（確認の時点で作り、送る時点で使い回す。作り直しを避ける）。
# 送る側の覚え書き（_AUDIO_CACHE）と同じ数にして、1ターンに何曲か聴いても送る時点で作り直さないようにする
_MP3_CACHE: dict[tuple, bytes] = {}
_MP3_CACHE_MAX = 4


def _wav_header(path: Path) -> Optional[dict]:
    """WAV の頭を自前で読む（標準の wave は numpy が書く小数の WAV を読めないため）。

    返すもの: {"fmt": 1(整数)/3(小数), "channels", "rate", "bits", "data_offset", "data_size", "frames"}。
    読めない・知らない形なら None。
    """
    try:
        with open(path, "rb") as f:
            riff = f.read(12)
            if len(riff) < 12 or riff[:4] != b"RIFF" or riff[8:12] != b"WAVE":
                return None
            file_size = path.stat().st_size
            fmt = None
            while True:
                ch = f.read(8)
                if len(ch) < 8:
                    return None
                cid, csize = ch[:4], int.from_bytes(ch[4:8], "little")
                if cid == b"fmt ":
                    # 必要なのは頭の 26 バイトまで。申告の大きさをそのまま読むと、壊れた頭で数 GB を読もうとする
                    if csize < 16 or f.tell() + csize > file_size:
                        return None
                    body = f.read(min(csize, 64))
                    f.seek(csize - len(body), 1)
                    if len(body) < 16:
                        return None
                    tag = int.from_bytes(body[0:2], "little")
                    channels = int.from_bytes(body[2:4], "little")
                    rate = int.from_bytes(body[4:8], "little")
                    bits = int.from_bytes(body[14:16], "little")
                    if tag == 0xFFFE and len(body) >= 26:
                        tag = int.from_bytes(body[24:26], "little")   # 拡張形式は中身の種類を見る
                    fmt = {"fmt": tag, "channels": channels, "rate": rate, "bits": bits}
                    if csize % 2:
                        f.seek(1, 1)
                elif cid == b"data":
                    if not fmt or not (1 <= fmt["channels"] <= 32) or fmt["bits"] not in (8, 16, 24, 32, 64):
                        return None
                    # 音として扱える周波数だけ（1Hz のような頭だと、48kHz に直すときに数 GB の配列を作ってしまう）
                    if not (_WAV_MIN_RATE <= fmt["rate"] <= _WAV_MAX_RATE):
                        return None
                    if (fmt["fmt"], fmt["bits"]) not in ((1, 8), (1, 16), (1, 24), (1, 32), (3, 32), (3, 64)):
                        return None
                    offset = f.tell()
                    # 書き出しの途中で止まった WAV は data の大きさが実物より大きいことがあるので、実物に合わせる
                    size = min(csize, max(0, file_size - offset))
                    block = fmt["channels"] * fmt["bits"] // 8
                    return {**fmt, "data_offset": offset, "data_size": size - size % block,
                            "frames": size // block}
                else:
                    f.seek(csize + (csize % 2), 1)
    except Exception:
        return None


def _wav_to_mp3(path: Path, limit: int) -> Optional[bytes]:
    """WAV を MP3 のバイト列にする。枠（limit）に収まる最も高いビットレートを使う。

    できなければ None（呼び出し側は WAV のまま扱う）。理由はオーナー向けのログにだけ残す。
    """
    try:
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size, int(limit))
        if key in _MP3_CACHE:
            return _MP3_CACHE[key]
        head = _wav_header(path)
        if not head or head["frames"] <= 0:
            return None
        # いちばん低いビットレートでも枠に収まらない長さは、変換しても送れない。読み込む前にやめる
        # （メモリの使い方もこの長さで頭打ちになる。12MB なら約25分）
        seconds_in = head["frames"] / float(head["rate"])
        max_seconds = limit * 0.98 * 8 / (_MP3_BITRATES[-1] * 1000)
        if head["data_size"] > _WAV_CONVERT_MAX_BYTES or seconds_in > max_seconds:
            tlog(f"[Ear] {path.name} は MP3 にしても一度に渡せないので、WAV のまま扱います"
                 f"（{head['data_size']:,} バイト・{seconds_in:.0f} 秒）")
            return None
        try:
            import lameenc
            import numpy as np
        except Exception:
            return None   # 変換の道具が無い環境。今まで通り WAV で送る
        with open(path, "rb") as f:
            f.seek(head["data_offset"])
            raw = f.read(head["data_size"])
        kind, bits, ch = head["fmt"], head["bits"], head["channels"]
        if len(raw) < ch * bits // 8:
            return None
        if kind == 3:
            x = np.frombuffer(raw, dtype="<f4" if bits == 32 else "<f8").astype(np.float32)
            x = np.nan_to_num(x, nan=0.0, posinf=1.0, neginf=-1.0)
        elif bits == 8:
            x = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        elif bits == 16:
            x = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        elif bits == 24:
            # 3バイトを4バイトの上側に詰めて、右へ8ずらす（符号もそのまま付く。一時配列は元の 4/3 倍で済む）
            b = np.frombuffer(raw, dtype=np.uint8)
            b = b[: len(b) - len(b) % 3].reshape(-1, 3)
            buf = np.zeros((len(b), 4), dtype=np.uint8)
            buf[:, 1:] = b
            del b
            x = (buf.view("<i4").ravel() >> 8).astype(np.float32) / 8388608.0
            del buf
        else:
            x = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
        del raw
        x = x[: (len(x) // ch) * ch].reshape(-1, ch)
        if ch > 2:
            x = x.mean(axis=1, keepdims=True, dtype=np.float32)   # 3ch 以上は1つにまとめる（MP3 は2chまで）
        out_ch = x.shape[1]
        rate = head["rate"]
        if rate not in _LAME_RATES:
            # 48kHz に直線で補間する。一度に全部やると一時配列が何倍にも膨らむので、区切って少しずつ
            new_rate = 48000
            n = max(1, int(round(len(x) * new_rate / rate)))
            last = len(x) - 1
            y = np.empty((n, out_ch), dtype=np.float32)
            step = 1 << 20
            for s in range(0, n, step):
                pos = np.arange(s, min(n, s + step), dtype=np.float64) * (rate / new_rate)
                i0 = np.minimum(pos.astype(np.int64), last)
                i1 = np.minimum(i0 + 1, last)
                frac = (pos - i0).astype(np.float32)[:, None]
                y[s:s + len(pos)] = x[i0] * (1.0 - frac) + x[i1] * frac
            x = y
            rate = new_rate
        pcm = (np.clip(x, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
        seconds = len(x) / float(rate)
        mp3 = None
        for kbps in _MP3_BITRATES:
            # 枠に収まりそうなビットレートだけ試す（ID3 等の小さな上乗せ分として 2% 空けておく）
            if seconds * kbps * 1000 / 8 > limit * 0.98 and kbps != _MP3_BITRATES[-1]:
                continue
            enc = lameenc.Encoder()
            enc.set_bit_rate(kbps)
            enc.set_in_sample_rate(rate)
            enc.set_channels(out_ch)
            enc.set_quality(2)
            mp3 = bytes(enc.encode(pcm) + enc.flush())
            if len(mp3) <= limit:
                break
        if not mp3:
            return None
        if len(_MP3_CACHE) >= _MP3_CACHE_MAX:
            for old in list(_MP3_CACHE)[: len(_MP3_CACHE) - _MP3_CACHE_MAX + 1]:
                _MP3_CACHE.pop(old, None)
        _MP3_CACHE[key] = mp3
        return mp3
    except Exception as e:
        tlog(f"[Ear] {path.name} を MP3 にできなかったので、WAV のまま扱います: {e}")
        return None


def describe_seconds(seconds: float) -> str:
    """「3分42秒」のような長さの言い方。分からなければ空文字。"""
    s = int(round(float(seconds or 0)))
    if s <= 0:
        return ""
    if s < 60:
        return t("ear_len_sec", s=s)
    return t("ear_len_min_sec", m=s // 60, s=s % 60)


def inspect_audio(workspace_path: str, source: str,
                  honorific: str = "ユーザー") -> tuple[Optional[dict], Optional[str]]:
    """音のファイルを確かめ、(情報, None) か (None, 住人に返す文) を返す。中身はまだ読まない。

    情報: {"path": workspace からの相対パス, "format": "mp3"/"wav", "seconds": 長さ, "bytes": 大きさ}
    返す文は道具を主語にし、次に何を打てばよいかまで書く（行き止まりにしない）。
    """
    cfg = load_ear_config()
    src = (source or "").strip()
    if not src:
        return None, t("ear_err_no_source")
    if src.startswith("http://") or src.startswith("https://"):
        return None, t("ear_err_url")
    ws = Path(workspace_path).resolve()
    rel = src.replace("\\", "/")
    if rel.startswith("workspace/"):
        rel = rel[len("workspace/"):]
    p = (ws / rel).resolve()
    try:
        inside = p.is_relative_to(ws)
    except Exception:
        inside = False
    if not inside:
        return None, t("ear_err_outside", source=src)
    if not p.is_file():
        return None, t("ear_err_not_found", source=src)
    fmt = _FORMATS.get(p.suffix.lower())
    if not fmt:
        return None, t("ear_err_format", source=src)
    size = p.stat().st_size
    limit = int(cfg.get("max_audio_bytes") or _DEFAULT_MAX_BYTES)
    if fmt == "wav":
        # WAV は MP3 にして渡すので、枠と比べるのは MP3 の大きさ（作ったものは送る時点で使い回す）
        mp3 = _wav_to_mp3(p, limit)
        if mp3 is not None:
            size = len(mp3)
    if size > limit:
        # 大きさの話は住人に見せない（オーナー向けのログにだけ残す）
        tlog(f"[Ear] {src} は {size:,} バイトで、耳のモデルに一度に渡せる {limit:,} バイトに収まりません")
        return None, t("ear_err_too_big", source=src, honorific=honorific)
    rel_posix = p.relative_to(ws).as_posix()
    return {"path": rel_posix, "format": fmt, "seconds": round(_audio_seconds(p, fmt), 1), "bytes": size}, None


# 読み込んだ音の覚え書き（同じターンの中で何度も送るので、base64 を作り直さない）
_AUDIO_CACHE: dict[tuple, str] = {}
_AUDIO_CACHE_MAX = 4
# base64 文字列（オブジェクト）→ 実際に送る形式（"mp3"/"wav"）。WAV を MP3 にして送るとき、
# 履歴の参照に書いてある形式（元のファイルの形式）ではなく、こちらを API に伝える
_AUDIO_FORMAT: dict[int, str] = {}


def _load_audio_data(workspace_path: str, rel_path: str, seconds: float) -> Optional[str]:
    p = (Path(workspace_path) / rel_path)
    try:
        st = p.stat()
        cfg = load_ear_config()
        as_uri = bool(cfg.get("audio_data_uri", True))
        limit = int(cfg.get("max_audio_bytes") or _DEFAULT_MAX_BYTES)
        key = (str(p), st.st_mtime_ns, st.st_size, as_uri, limit)
        data = _AUDIO_CACHE.get(key)
        if data is None:
            raw, fmt = None, _FORMATS.get(p.suffix.lower(), "mp3")
            if fmt == "wav":
                raw = _wav_to_mp3(p, limit)
                if raw is not None:
                    fmt = "mp3"
            if raw is None:
                if st.st_size > limit:
                    # 確かめたあとにファイルが大きくなった等。送っても耳のモデルに断られるだけなので、一文に置き換える
                    tlog(f"[Ear] {rel_path} は {st.st_size:,} バイトで、耳のモデルに一度に渡せる {limit:,} バイトに収まりません")
                    return None
                raw = p.read_bytes()
            if len(raw) > limit:
                tlog(f"[Ear] {rel_path} を MP3 にしても {len(raw):,} バイトで、{limit:,} バイトに収まりません")
                return None
            data = ("data:;base64," if as_uri else "") + base64.b64encode(raw).decode("ascii")
            if len(_AUDIO_CACHE) >= _AUDIO_CACHE_MAX:
                for old in list(_AUDIO_CACHE)[: len(_AUDIO_CACHE) - _AUDIO_CACHE_MAX + 1]:
                    gone = id(_AUDIO_CACHE.pop(old))
                    _AUDIO_SECONDS.pop(gone, None)
                    _AUDIO_FORMAT.pop(gone, None)
            _AUDIO_CACHE[key] = data
            _AUDIO_FORMAT[id(data)] = fmt
        _AUDIO_SECONDS[id(data)] = float(seconds or 0)
        return data
    except Exception as e:
        tlog(f"[Ear] 音のファイルを読めませんでした（一文に置き換えて送ります）: {rel_path}: {e}")
        return None


def make_audio_ref(info: dict, turn_id: str) -> dict:
    """会話履歴に置く「音の参照」の部品。

    heard は最初 False。実際に音を載せて送り、耳のモデルから応答が返って初めて True にする
    （confirm_heard）。聴く前に保存・中断・再起動が挟まっても、聴いていないものを「聴いた」と書かないため。
    """
    return {"type": AUDIO_REF_TYPE, "path": info["path"], "format": info["format"],
            "seconds": info.get("seconds") or 0, "turn": turn_id, "heard": False}


def placeholder_text(ref: dict) -> str:
    """音の参照を一文にしたもの（元の LLM へ送るとき・過去のターンの参照・保存・圧縮の入力）。"""
    if not ref.get("heard"):
        # まだ耳のモデルに届いていない音（届く前に耳を返した・ファイルを読めなかった等）
        return t("ear_unheard_placeholder", path=ref.get("path", ""))
    length = describe_seconds(ref.get("seconds") or 0)
    if length:
        return t("ear_heard_placeholder_len", path=ref.get("path", ""), length=length)
    return t("ear_heard_placeholder", path=ref.get("path", ""))


def _same_except_audio(sent_parts: list, hist_parts: list) -> bool:
    """送った content と履歴の content が、音の位置を除いて同じ並びか。

    render_audio_refs は部品の数と順番を変えず、音の参照の位置だけを input_audio か一文に置き換える。
    だから「同じ長さで、音の参照でない位置の部品が等しい」ものが、その履歴メッセージの送信用の写し。
    """
    if len(sent_parts) != len(hist_parts):
        return False
    for sp, hp in zip(sent_parts, hist_parts):
        if isinstance(hp, dict) and hp.get("type") == AUDIO_REF_TYPE:
            continue
        if isinstance(hp, dict) and hp.get("type") == "image_url":
            # 古い画像は送信用の写しでは一文に置き換わっていることがある（_limit_recent_images）。
            # いまは画像と音を同じメッセージに入れる差し込みは無いが、入れたときに確定が漏れないように
            continue
        if sp is not hp and sp != hp:
            return False
    return True


def _sent_audio_is(sent_part: dict, ref: dict) -> bool:
    """送った音の部品が、その参照の音か。読み込んだ音の覚え書きで出所が分かるときだけ確かめる
    （分からなければ位置の一致を信じる）。頭書きがまったく同じで出所の違う音が並んだときの取り違え防止。"""
    data = (sent_part.get("input_audio") or {}).get("data")
    for (path, *_rest), cached in list(_AUDIO_CACHE.items()):
        if cached is data:
            return Path(path).as_posix().endswith("/" + str(ref.get("path", "")).lstrip("/"))
    return True


def confirm_heard(sent_messages: list, history: list, live_turn: Optional[str]) -> int:
    """耳のモデルから応答が返ったあとに呼ぶ。実際に音として送った参照だけを「聴いた」にする。

    sent_messages: 実際に送った messages。history: 会話履歴。live_turn: 耳を借りているターンの印。
    覚え書きを別に持たず、送った messages そのものと履歴を位置で突き合わせる
    （覚え書きをモジュール全体で持つと、別の呼び出し元の描画で消えたり溢れたりして、
    聴いた音が「まだ耳に届いていません」のまま残る。Codex 2巡目の指摘）。
    同じターンに同じ音を先にも渡していれば、そちらも聴いた扱いにする（音そのものは後ろの1か所で耳に届いている）。
    戻り値は「聴いた」にした参照の数。
    """
    if not live_turn:
        return 0
    sent_with_audio = [m.get("content") for m in sent_messages or []
                       if isinstance(m.get("content"), list)
                       and any(isinstance(p, dict) and p.get("type") == "input_audio" for p in m["content"])]
    if not sent_with_audio:
        return 0
    heard_paths = set()
    for h in history or []:
        hc = h.get("content")
        if not isinstance(hc, list) or not any(
                isinstance(p, dict) and p.get("type") == AUDIO_REF_TYPE and p.get("turn") == live_turn for p in hc):
            continue
        for sc in sent_with_audio:
            if not _same_except_audio(sc, hc):
                continue
            for sp, hp in zip(sc, hc):
                if (isinstance(hp, dict) and hp.get("type") == AUDIO_REF_TYPE and hp.get("turn") == live_turn
                        and isinstance(sp, dict) and sp.get("type") == "input_audio" and _sent_audio_is(sp, hp)):
                    heard_paths.add(hp.get("path"))
            break
    n = 0
    for h in history or []:
        hc = h.get("content")
        if not isinstance(hc, list):
            continue
        for p in hc:
            if (isinstance(p, dict) and p.get("type") == AUDIO_REF_TYPE and not p.get("heard")
                    and p.get("turn") == live_turn and p.get("path") in heard_paths):
                p["heard"] = True
                n += 1
    return n


def render_audio_refs(messages: list, live_turn: Optional[str], workspace_path: str) -> list:
    """メッセージの中の「音の参照」を、送り先に合わせて描き分けた写しを返す。

    live_turn が一致する参照だけを本物の音にする。それ以外はすべて一文にする
    （live_turn=None なら全部一文＝音を受け付けない LLM に安全）。
    元のリスト・元のメッセージは書き換えない。音の参照が無いメッセージは同じオブジェクトを返す。
    """
    # 同じターンに同じ音を聴き直したときは、最後の1か所だけを本物の音にする。
    # 音は1つで数 MB あり、聴き直すたびに重ねて送ると1回の送信が際限なく太るため
    # （先に聴いた箇所は「聴いた」の一文になる。音そのものは最後の箇所で耳に届いている）。
    last_live: dict[str, int] = {}
    if live_turn:
        for p in (p for m in messages if isinstance(m.get("content"), list) for p in m["content"]):
            if isinstance(p, dict) and p.get("type") == AUDIO_REF_TYPE and p.get("turn") == live_turn:
                last_live[p.get("path", "")] = id(p)
    out = None
    for i, m in enumerate(messages):
        c = m.get("content")
        if not isinstance(c, list) or not any(
                isinstance(p, dict) and p.get("type") == AUDIO_REF_TYPE for p in c):
            continue
        parts = []
        for p in c:
            if not (isinstance(p, dict) and p.get("type") == AUDIO_REF_TYPE):
                parts.append(p)
                continue
            data = None
            if live_turn and p.get("turn") == live_turn and last_live.get(p.get("path", "")) == id(p):
                data = _load_audio_data(workspace_path, p.get("path", ""), p.get("seconds") or 0)
            if data:
                parts.append({"type": "input_audio",
                              "input_audio": {"data": data,
                                              "format": _AUDIO_FORMAT.get(id(data)) or p.get("format") or "mp3"}})
            elif (live_turn and p.get("turn") == live_turn and not p.get("heard")
                  and last_live.get(p.get("path", "")) not in (None, id(p))):
                # 同じターンに同じ音をこのあとでもう一度渡している。音そのものは後ろの1か所に載る
                parts.append({"type": "text", "text": t("ear_relisten_placeholder", path=p.get("path", ""))})
            else:
                parts.append({"type": "text", "text": placeholder_text(p)})
        if out is None:
            out = list(messages)
        nm = dict(m)
        # 一文だけになったら文字列に畳む（リスト形式の content を受け付けない LLM への配慮）
        if all(isinstance(p, dict) and p.get("type") == "text" for p in parts):
            nm["content"] = "\n".join(p.get("text", "") for p in parts)
        else:
            nm["content"] = parts
        out[i] = nm
    return out if out is not None else messages


# --- 耳のプロバイダ（system をまとめる・Gemini の明示キャッシュ） ---
#
# 1. system メッセージを1つにまとめる
#    Gemini の OpenAI 互換の口は、system メッセージが複数あると**最後の1つだけ**を使い、ほかを黙って捨てる
#    （2026-10-23 実測。道具の定義があっても同じ）。CG は [system_top, system_memories, 履歴…] の順で送るので、
#    9/20〜10/23 の耳のターン33回で TOP_PROMPT・TOOL_INSTRUCTIONS・SAFETY_PROMPT が届いていなかった。
#    まとめる処理は送り口の共通部分（core/llm.py の merge_system_messages・single_system）にある。
#    耳は口に関わらず必ずまとめる（create_ear_provider で single_system=True）。
#
# 2. 明示キャッシュ（explicit_cache が有効なときだけ）
#    耳のターンの最初の呼び出しで、文脈の頭（音の入ったメッセージの手前まで）と道具の定義を Gemini に預け
#    （cachedContents）、そのターンの呼び出しはすべて「預けた頭＋残り」で送る。暗黙キャッシュと違って
#    2回目以降が必ず割引で読まれる。中身は今の送り方と同じ形に写す（互換の口との差は 8 千トークンで 1）。
#    どこかで具合が悪ければ、そのターンは今まで通り全文で送る（住人の側からは何も変わらない）。
#    ターンが終われば預けたものは消す（core/agent.py の _release_ears → schedule_close）。

class _Unconvertible(Exception):
    """Gemini の形に写せないものがあった（そのターンは全文で送る）。"""


def to_gemini_contents(messages: list) -> tuple[list, list]:
    """OpenAI 形式の messages を、Gemini の (systemInstruction の parts, contents) に写す。

    互換の口が内部でしている変換と同じ形にする（2026-10-23 に合成データで照合。トークン数の差は 1）。
      - 先頭の system → systemInstruction（merge_system_messages を通した後なので1つ）
      - user の文字 → text、画像（data URI）→ inlineData
      - assistant の文字 → text、ツール呼び出し → functionCall（仮の署名も写す）
      - assistant の中身が何も無い番（黙って返した）→ 空の文字の model の番として残す
      - tool → user の functionResponse（名前は直前のツール呼び出しから引く）
      - 同じ役が続いたら1つにまとめる（ツール結果のすぐ後の user 等）
    写せないもの（URL の画像・音・壊れた引数・対応の無いツール結果）があれば _Unconvertible を投げる。
    """
    system_parts: list = []
    contents: list = []
    names: dict = {}

    def add(role: str, parts: list):
        if not parts:
            raise _Unconvertible(f"中身の無い {role} メッセージ")
        if contents and contents[-1]["role"] == role:
            contents[-1]["parts"].extend(parts)
        else:
            contents.append({"role": role, "parts": parts})

    for m in messages:
        role = m.get("role")
        c = m.get("content")
        if role == "system":
            if contents:
                raise _Unconvertible("途中に system がある")
            text = _system_text(c)
            if text:
                system_parts.append({"text": text})
            continue
        if role == "tool":
            name = names.get(m.get("tool_call_id"))
            if not name:
                raise _Unconvertible("対応するツール呼び出しの無いツール結果")
            if not isinstance(c, str):
                raise _Unconvertible("文字でないツール結果")
            add("user", [{"functionResponse": {"name": name, "response": {"content": c}}}])
            continue
        parts = []
        if isinstance(c, str):
            if c:
                parts.append({"text": c})
        elif isinstance(c, list):
            for p in c:
                kind = p.get("type") if isinstance(p, dict) else None
                if kind == "text":
                    if p.get("text"):
                        parts.append({"text": p["text"]})
                elif kind == "image_url":
                    url = str((p.get("image_url") or {}).get("url") or "")
                    if not url.startswith("data:") or "," not in url:
                        raise _Unconvertible("data URI でない画像")
                    head, data = url.split(",", 1)
                    mime = head[5:].split(";")[0] or "image/png"
                    parts.append({"inlineData": {"mimeType": mime, "data": data}})
                else:
                    raise _Unconvertible(f"写せない部品 {kind}")
        elif c is not None:
            raise _Unconvertible("content の形が不明")
        if role == "assistant":
            calls = m.get("tool_calls") or []
            called = [((tc.get("function") or {}).get("name")) for tc in calls]
            if len(called) != len(set(called)):
                # 同じ道具を1通で並べて呼んだ形は、名前だけでは結果との対応が区別できない（いまの履歴には無い）
                raise _Unconvertible("同じ道具を1通で並べて呼んでいる")
            for tc in calls:
                fn = tc.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except (TypeError, ValueError):
                    raise _Unconvertible("ツール呼び出しの引数が JSON でない")
                if not isinstance(args, dict):
                    raise _Unconvertible("ツール呼び出しの引数が辞書でない")
                names[tc.get("id")] = fn.get("name", "")
                part = {"functionCall": {"name": fn.get("name", ""), "args": args}}
                sig = ((tc.get("extra_content") or {}).get("google") or {}).get("thought_signature")
                if sig:
                    part["thoughtSignature"] = sig
                parts.append(part)
            if not parts:
                # 中身も道具の呼び出しも無い返事（住人が黙って返した番）。互換の口は全文送りでこれを受け付けるので、
                # 空の文字の番として同じ位置に残す（素の口も受け付ける。2026-11-14 に合成データで確認）。
                # 以前はここで _Unconvertible になり、その返事が3時の圧縮で畳まれるまで耳のターンが毎回全文送りだった
                # （11/03〜11/10 の7ターン）
                parts = [{"text": ""}]
            add("model", parts)
        elif role == "user":
            add("user", parts)
        else:
            raise _Unconvertible(f"知らない役 {role}")
    return system_parts, contents


def tools_to_gemini(tools: Optional[list]) -> list:
    """OpenAI 形式の道具の定義を Gemini の tools に写す（スキーマは JSON Schema のまま渡す）。"""
    decls = []
    for tdef in tools or []:
        fn = (tdef or {}).get("function") or {}
        if not fn.get("name"):
            raise _Unconvertible("名前の無い道具の定義")
        d = {"name": fn["name"], "description": fn.get("description", "")}
        if fn.get("parameters"):
            d["parametersJsonSchema"] = fn["parameters"]
        decls.append(d)
    return [{"functionDeclarations": decls}] if decls else []


def _split_point(messages: list) -> int:
    """預ける頭の長さ。音（input_audio）の入った最初のメッセージの手前まで。音が無ければ最後の1通の手前まで。

    音のメッセージより前は、同じターンの2回目以降も変わらない（後ろに足されていくだけ）。
    音のメッセージは聴き直しで描き方が変わることがあるので、預けずに毎回送る。
    """
    for i, m in enumerate(messages):
        c = m.get("content")
        if isinstance(c, list) and any(isinstance(p, dict) and p.get("type") == "input_audio" for p in c):
            return i
    return len(messages) - 1


def _digest(head: list, tools) -> str:
    raw = json.dumps([head, tools or []], ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _is_rate_limited(e: Exception) -> bool:
    return getattr(e, "status_code", None) == 429 or "429" in str(e)[:40]


class EarProvider(OpenAICompatibleProvider):
    """耳のモデル用のプロバイダ。送る直前に system をまとめ、有効なら明示キャッシュを使う。"""

    explicit_cache = False
    explicit_cache_ttl = 600
    explicit_cache_min_tokens = 32768
    # 預けた頭の印 {"name", "k", "digest", "tokens"}。ターンごとに作り直すプロバイダなので、ターンに1つ
    _xc: Optional[dict] = None
    _xc_tried = False      # このターンで預けるのを試したか（失敗しても作り直さない）
    _xc_off = False        # このターンはもう預けたものを使わない（使って具合が悪かった）

    def _native_base(self) -> str:
        base = str(getattr(self.client, "base_url", "") or "").rstrip("/")
        if base.endswith("/openai"):
            base = base[: -len("/openai")]
        return base

    async def _native(self, method: str, path: str, body: Optional[dict] = None, timeout: float = 180.0):
        """Gemini の素の API を呼ぶ（cachedContents の作成・削除）。テストではここを差し替える。"""
        import httpx
        async with httpx.AsyncClient(timeout=timeout) as h:
            r = await h.request(method, f"{self._native_base()}/{path}",
                                headers={"x-goog-api-key": str(self.client.api_key)}, json=body)
        try:
            data = r.json()
        except ValueError:
            data = {"text": r.text[:300]}
        return r.status_code, data

    async def _create(self, **kwargs):
        if self.explicit_cache and not self._xc_off and self._is_gemini():
            # 預ける形は system をまとめた後のもの（全文で送るときも core/llm.py が同じようにまとめる）
            merged_kwargs = dict(kwargs)
            merged_kwargs["messages"] = merge_system_messages(kwargs.get("messages") or [])
            # 窓に収まるかは全文で数える（預けた分も送った分も同じ窓に入る）。預ける前に数えて、
            # 収まらないものを預けて払うことがないようにする
            self._check_context_budget(merged_kwargs)
            cached = await self._with_cache(merged_kwargs)
            if cached is not None:
                try:
                    # 思考オフを断る相手には、預けたものを使ったまま low で送り直す（core/llm.py）
                    result = await create_chat_completion(self.client, **cached)
                    if cached.get("stream"):
                        # 預けたものに関わる失敗は最初の断片より前に出る。最初の断片まで受け取ってから返し、
                        # そこで失敗したら下の全文送信へ回す（返したあとの失敗は今まで通り呼び出し側へ）
                        result = await _PrefetchedStream.start(result)
                    return result
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    if _is_rate_limited(e):
                        raise  # 待って送り直す（core/agent.py）。預けたものはそのまま使える
                    tlog(f"[Ear] 預けた文脈を使った送信がうまくいかなかったため、このターンは全文で送ります: "
                         f"{type(e).__name__}: {str(e)[:300]}")
                    self._xc_off = True
                    await self.aclose()
        # 全文で送る。system のまとめと、画像を受け付けなかったときの添字の戻しは core/llm.py が行う
        return await super()._create(**kwargs)

    async def _with_cache(self, kwargs: dict) -> Optional[dict]:
        """預けた頭を使って送る kwargs を返す。使えないときは None（全文で送る）。"""
        messages = kwargs.get("messages") or []
        tools = kwargs.get("tools")
        if self._xc is None:
            if self._xc_tried:
                return None
            self._xc_tried = True
            await self._make_cache(messages, tools)
            if self._xc is None:
                return None
        k = self._xc["k"]
        if len(messages) <= k or await asyncio.to_thread(_digest, messages[:k], tools) != self._xc["digest"]:
            # 途中で圧縮が走った等で頭が変わった。この回は全文で送る（作り直すと二重に払うので作り直さない）
            tlog("[Ear] 預けた文脈と送る内容の頭が合わないため、この回は全文で送ります")
            return None
        out = {key: v for key, v in kwargs.items() if key not in ("messages", "tools", "tool_choice")}
        out["messages"] = messages[k:]
        eb = dict(out.get("extra_body") or {})
        inner = dict(eb.get("extra_body") or {})
        google = dict(inner.get("google") or {})
        google["cached_content"] = self._xc["name"]
        inner["google"] = google
        eb["extra_body"] = inner
        out["extra_body"] = eb
        return out

    async def _make_cache(self, messages: list, tools) -> None:
        k = _split_point(messages)
        if k < 1:
            return
        head = messages[:k]
        try:
            system_parts, contents = to_gemini_contents(head)
            native_tools = tools_to_gemini(tools)
        except _Unconvertible as e:
            tlog(f"[Ear] 文脈を預ける形に写せなかったため、全文で送ります: {e}")
            return
        if not contents:
            return
        counter = getattr(self, "token_counter", None)
        expected = 0
        if counter is not None:
            expected = await asyncio.to_thread(
                lambda: counter.count_messages(head) + counter.count_text(json.dumps(tools or [], ensure_ascii=False)))
            if expected < int(self.explicit_cache_min_tokens or 0):
                return
        body = {"model": f"models/{self.model}", "contents": contents, "ttl": f"{int(self.explicit_cache_ttl)}s"}
        if system_parts:
            body["systemInstruction"] = {"parts": system_parts}
        if native_tools:
            body["tools"] = native_tools
        digest = await asyncio.to_thread(_digest, head, tools)
        started = time.monotonic()
        try:
            status, data = await self._native("POST", "cachedContents", body)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            tlog(f"[Ear] 文脈を預けられませんでした（全文で送ります）: {type(e).__name__}: {str(e)[:300]}")
            return
        if status != 200 or not isinstance(data, dict) or not data.get("name"):
            tlog(f"[Ear] 文脈を預けられませんでした（全文で送ります）: {status} {str(data)[:300]}")
            return
        self._xc = {"name": str(data["name"]), "k": k, "digest": digest,
                    "tokens": int((data.get("usageMetadata") or {}).get("totalTokenCount") or 0)}
        tokens = self._xc["tokens"]
        # 写し方が大きく狂っていないかを、こちらの数え方と突き合わせる（狂っていたら使わずに消す）
        if expected and tokens and not (0.8 <= tokens / expected <= 1.25):
            tlog(f"[Ear] 預けた文脈の大きさが見積もりと合わないため使いません（預けた {tokens:,} / 見積もり {expected:,}）")
            await self.aclose()
            return
        tlog(f"[Ear] 文脈の頭を預けました（{tokens:,} トークン・{len(head)} 通・{time.monotonic() - started:.1f} 秒）")

    def _is_gemini(self) -> bool:
        """明示キャッシュは Gemini の素の API の仕組み。設定を取り違えても他社の口には投げない。"""
        return (str(self.provider or "").lower() == "gemini" or str(self.model or "").lower().startswith("gemini"))

    async def aclose(self, retries: int = 3, wait: float = 2.0) -> None:
        """預けたものを消す。何度呼んでもよい。例外を投げない。

        使うのはすぐやめ（_xc を外す）、消すのは名前を手元に持ったまま数回試す
        （一度失敗して名前を失うと、期限まで保存の代金がかかり続けるため）。それでも消せなければ期限で消える。
        """
        xc, self._xc = self._xc, None
        if not xc:
            return
        for attempt in range(max(1, retries)):
            try:
                status, data = await self._native("DELETE", xc["name"], timeout=30.0)
                if status in (200, 404):   # 404 は既に消えている
                    return
                last = f"{status} {str(data)[:200]}"
            except asyncio.CancelledError:
                raise
            except Exception as e:
                last = f"{type(e).__name__}: {e}"
            if attempt + 1 < retries:
                await asyncio.sleep(wait * (attempt + 1))
        tlog(f"[Ear] 預けた文脈を消せませんでした（{int(self.explicit_cache_ttl)} 秒の期限で消えます）: {last}")


class _PrefetchedStream:
    """最初の断片を先に受け取ってあるストリーム。残りは元のストリームから流す（close も元へ）。"""

    def __init__(self, stream, first, done: bool):
        self._stream = stream
        self._first = first
        self._done = done

    @classmethod
    async def start(cls, stream):
        it = stream.__aiter__()
        try:
            first = await it.__anext__()
            return cls(stream, first, False)
        except StopAsyncIteration:
            return cls(stream, None, True)
        except BaseException:
            try:
                await stream.close()
            except Exception:
                pass
            raise

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        if self._done:
            return
        yield self._first
        async for chunk in self._stream:
            yield chunk

    async def close(self):
        await self._stream.close()


# 消す処理の task への参照（途中で捨てられないように持っておく）
_CLOSING: set = set()


def schedule_close(provider) -> None:
    """耳を返すときに、預けたものを消す処理を裏で走らせる（呼び出し元は同期・待たない）。"""
    closer = getattr(provider, "aclose", None)
    if closer is None or not getattr(provider, "_xc", None):
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return  # ループの外（テスト等）。期限で消える
    task = loop.create_task(closer())
    _CLOSING.add(task)
    task.add_done_callback(_CLOSING.discard)
