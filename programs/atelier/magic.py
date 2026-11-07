"""文字の筆（Ideogram 4）に渡す「構造化した説明（JSON）」を用意する。

Ideogram 4 は構造化 JSON の説明文で学習されたモデルで、**平文をそのまま渡すと、無害な内容でも
絵にならず灰色の画像が返ってくる**（2026-09-18 実測。日本語でも英語でも同じ）。
柚月にはいつも通りの文章で頼んでもらい、JSON への書き直しは道具の側で引き受ける。

    柚月の文章 ──▶ compose() ──▶ JSON の説明 ──▶ comfy.build_graph_ideogram()

書き直しは柚月と同じ DeepSeek Flash に頼む（OpenAI 互換の chat/completions・思考オフ）。
**会話の文脈は積まない。** 送るのは固定の指示文と柚月の文章だけ。
指示文は同じフォルダの magic_prompt.txt
（このサテライトのために書いたもの。モデル配布元のスキーマ仕様 docs/prompting.md に沿っている）。

守っていること:
  - 絵に入れる文字は柚月が書いた字のまま。LLM が勝手に足した文字は落とし、
    柚月が括弧や引用符で囲んだ文字が抜けていたら足す（一字も変えない）
  - 柚月が自分で JSON を書いてきたら、手を加えずそのまま渡す

**「文章を最小限の JSON に包むだけ」の保険は作らないこと。** 2026-09-18 に実機で試して、
日本語でも英語でも灰色の画像が返った（high_level_description と background に同じ文章を入れ、
text 要素だけ足した形）。形式ではなく「学習時の説明文らしい中身」になっていないと絵にならない。
LLM が使えないときは、その旨を柚月に伝えていつもの筆を案内する（main.py 側）。
"""
import json
import os
import re
import urllib.error
import urllib.request

import config

_HERE = os.path.dirname(os.path.abspath(__file__))

# 柚月が「この字を入れたい」と示すときに使う括り。中身を一字も変えずに text 要素にする
_QUOTE_PATTERNS = [
    r"「([^「」]{1,200})」",
    r"『([^『』]{1,200})』",
    r"“([^“”]{1,200})”",
    r"\"([^\"]{1,200})\"",
    r"(?<![A-Za-z])'([^']{1,200})'(?![A-Za-z])",
]

_ELEMENT_KEY_ORDER = ("type", "bbox", "text", "desc", "color_palette")


class MagicError(Exception):
    """書き直しができなかった（LLM が動いていない・返事が形になっていない）。"""


def parse_caption(prompt: str):
    """柚月が自分で構造化 JSON を書いてきたなら dict を返す。そうでなければ None。"""
    s = (prompt or "").strip()
    if not s.startswith("{"):
        return None
    try:
        obj = json.loads(s)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    cd = obj.get("compositional_deconstruction")
    if not isinstance(cd, dict):
        return None
    return obj


def quoted_strings(plain: str) -> list:
    """文章の中で括弧・引用符に囲まれた文字列を、出てきた順に重複なく返す。"""
    found = []
    for pat in _QUOTE_PATTERNS:
        for m in re.finditer(pat, plain or ""):
            s = m.group(1).strip()
            if s and s not in found:
                found.append(s)
    return found


def _squash(s: str) -> str:
    """照合用に空白と改行を除く（LLM が \\n で行を分けても同じ文字として扱う）。"""
    return re.sub(r"\s+", "", s or "")


def _clean_bbox(bbox):
    """bbox が [y1,x1,y2,x2]（0〜1000・y1<y2・x1<x2）の形なら整数にして返す。崩れていれば None。"""
    if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
        return None
    try:
        y1, x1, y2, x2 = [int(round(float(v))) for v in bbox]
    except (TypeError, ValueError):
        return None
    y1, x1, y2, x2 = [max(0, min(1000, v)) for v in (y1, x1, y2, x2)]
    if y2 - y1 < 10 or x2 - x1 < 10:
        return None
    return [y1, x1, y2, x2]


def _clean_palette(pal, cap: int):
    if not isinstance(pal, list):
        return None
    out = [c.upper() for c in pal if isinstance(c, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", c)][:cap]
    return out or None


def _clean_style(sd):
    """style_description を、モデルが学習したキーの並びに整える。形になっていなければ None（外すだけ）。

    写真なら aesthetics, lighting, photo, medium。それ以外は aesthetics, lighting, medium, art_style。
    最後に任意の color_palette（16 色まで）。配布元の ComfyUI ノード BuildJsonPromptIdeogram と同じ並び。
    """
    if not isinstance(sd, dict):
        return None

    def text(key):
        v = sd.get(key)
        return v.strip() if isinstance(v, str) and v.strip() else ""

    aesthetics, lighting, medium = text("aesthetics"), text("lighting"), text("medium")
    if not (aesthetics and lighting and medium):
        return None
    out = {"aesthetics": aesthetics, "lighting": lighting}
    if text("photo"):
        out["photo"] = text("photo")
        out["medium"] = medium
    else:
        out["medium"] = medium
        if text("art_style"):
            out["art_style"] = text("art_style")
    pal = _clean_palette(sd.get("color_palette"), 16)
    if pal:
        out["color_palette"] = pal
    return out


def normalize(obj, plain: str) -> dict:
    """LLM の出力を、モデルが学習した形に整える。形になっていなければ MagicError。

    - 余計なトップレベルのキー（aspect_ratio 等）は落とす
    - style_description（画風・光・色）は形を検査して通す。崩れていれば外すだけ
    - 要素のキー順を type, bbox, text, desc, color_palette に揃える（学習時の並び）
    - 崩れた bbox は外す（位置の指定が無くなるだけで、絵は描ける）
    - **柚月の文章に無い文字は落とす。囲まれていたのに抜けた文字は足す**
    """
    if not isinstance(obj, dict):
        raise MagicError("not an object")
    cd = obj.get("compositional_deconstruction")
    if not isinstance(cd, dict):
        raise MagicError("compositional_deconstruction missing")
    background = cd.get("background")
    if not isinstance(background, str) or not background.strip():
        raise MagicError("background missing")

    plain_squashed = _squash(plain)
    elements = []
    for el in cd.get("elements") or []:
        if not isinstance(el, dict):
            continue
        kind = el.get("type")
        if kind not in ("obj", "text"):
            continue
        desc = el.get("desc")
        if not isinstance(desc, str):
            desc = ""
        if kind == "text":
            text = el.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            if _squash(text) not in plain_squashed:
                continue        # 柚月が書いていない文字。勝手に足されたものは入れない
        elif not desc.strip():
            continue
        cleaned = {"type": kind}
        bbox = _clean_bbox(el.get("bbox"))
        if bbox:
            cleaned["bbox"] = bbox
        if kind == "text":
            cleaned["text"] = el["text"]
        cleaned["desc"] = desc.strip()
        pal = _clean_palette(el.get("color_palette"), 5)
        if pal:
            cleaned["color_palette"] = pal
        elements.append({k: cleaned[k] for k in _ELEMENT_KEY_ORDER if k in cleaned})

    # 囲まれていた文字が抜けていたら足す（位置は任せる）
    have = [_squash(e["text"]) for e in elements if e["type"] == "text"]
    for s in quoted_strings(plain):
        if not any(_squash(s) in h or h in _squash(s) for h in have):
            elements.append({"type": "text", "text": s,
                             "desc": "Large, crisp, clearly legible lettering, written exactly as given."})

    out = {}
    hld = obj.get("high_level_description")
    if isinstance(hld, str) and hld.strip():
        out["high_level_description"] = hld.strip()
    style = _clean_style(obj.get("style_description"))
    if style:
        # 画風と色の指定（16 進カラー）を、文章に溶かさず専用の欄で筆へ渡す
        out["style_description"] = style
    out["compositional_deconstruction"] = {"background": background.strip(), "elements": elements}
    return out


def _system_prompt() -> str:
    with open(os.path.join(_HERE, "magic_prompt.txt"), "r", encoding="utf-8") as f:
        return f.read()


def _api_key() -> str:
    for name in config.MAGIC_KEY_ENVS:
        key = os.environ.get(name, "").strip()
        if key:
            return key
    return ""


def ask_llm(plain: str, width: int, height: int) -> dict:
    """LLM に書き直しを頼み、整えた dict を返す。だめなら MagicError。"""
    user = (f"Canvas: {width}x{height} pixels (width x height).\n\n"
            f"Idea:\n{plain}")
    return normalize(chat_json(_system_prompt(), user), plain)


def chat_json(system: str, user: str, max_tokens: int = 2000) -> dict:
    """LLM に固定の指示文と依頼だけを送り、返事の JSON を dict で返す。だめなら MagicError。

    文字の筆の書き直しと、4コマの場面の英訳（comic.py）が使う。会話の文脈は積まない。
    """
    key = _api_key()
    if not key:
        raise MagicError("api key not found in " + " / ".join(config.MAGIC_KEY_ENVS))
    body = {
        "model": config.MAGIC_MODEL,
        "stream": False,
        "temperature": 0.3,
        "max_tokens": max_tokens,
        "response_format": {"type": "json_object"},
        # 思考を切る（DeepSeek V4 の指定。core/llm.py の apply_thinking と同じ形）。
        # 直すだけの仕事に思考は要らず、入れると待ち時間だけが延びる
        "thinking": {"type": "disabled"},
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
    }
    req = urllib.request.Request(
        config.MAGIC_URL.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=config.MAGIC_TIMEOUT_SEC) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        m = re.search(r"\{.*\}", content, re.S)
        if not m:
            raise MagicError("no json in reply")
        return json.loads(m.group(0))
    except MagicError:
        raise
    except urllib.error.HTTPError as e:
        # 本文にキーは含まれない。原因（残高・モデル名・認証）を追えるよう頭だけ残す
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:200]
        except Exception:
            pass
        raise MagicError(f"HTTP {e.code}: {detail}")
    except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError) as e:
        raise MagicError(f"{type(e).__name__}: {e}")


def compose(prompt: str, width: int, height: int):
    """柚月の prompt から、筆に渡す文字列を作る。(渡す文字列, どう用意したか) を返す。

    どう用意したか:
        "as_is"    … 柚月が自分で JSON を書いてきた。手を加えていない
        "composed" … LLM が書き直した
    書き直せなければ MagicError（呼び出し側が柚月に事情を伝える）。
    """
    own = parse_caption(prompt)
    if own is not None:
        return prompt.strip(), "as_is"
    # LLM の返事がたまたま形になっていないことがある（gemma4:12b の頃の通し試験で 5 回に 1 回）。
    # 一過性のつまずきで柚月に「係が応えない」と返さないよう、1 回だけやり直す
    last = None
    for _ in range(config.MAGIC_ATTEMPTS):
        try:
            obj = ask_llm(prompt, width, height)
            return json.dumps(obj, ensure_ascii=False), "composed"
        except MagicError as e:
            last = e
    raise last or MagicError("no attempt")
