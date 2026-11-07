"""4コマ（comic）の下ごしらえ: コマの検査・参照画像の用意・場面の英訳・プロンプトの組み立て。

    柚月の panels / characters / references
        ──▶ check_panels / resolve_references（形の検査。ここで直せないものは柚月へ JSON 例つきで返す）
        ──▶ stage_references（参照画像を ComfyUI の input フォルダへ写す）
        ──▶ translate（場面と登場人物を英語へ。セリフは渡さない）
        ──▶ build_prompt ──▶ comfy.build_graph_comic

場面を英語に直す理由（2026-10-25 実測。設計書 §11-3）: 参照画像つきで場面が日本語だと、
Qwen 2.1 は場面をほぼ無視して参照の絵をなぞる（白背景の立ち絵が4コマ並ぶ）。英語なら演技する。
誰を描くか・何を描くかは柚月が決める。道具は主人公や画風を足さない。
"""
import hashlib
import json
import os
import re
import shutil
from pathlib import Path

import config
import magic

_HERE = os.path.dirname(os.path.abspath(__file__))

# 柚月の元絵（"me"）は 2026-11-06 にカノンが外した。元絵の立ち絵（頭身・メイド服・ロブスター）が
# 柚月が characters に書いた姿より強く出て、四コマにも合わなかったため。
# 柚月の雑記帳には「references に me を渡す」が残っているので、呼び方を見分けて外し、受け取りで知らせる
ME_ALIASES = {"me", "self", "myself", "自分", "わたし", "私", "柚月"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
# 日本語（かな・漢字）を含むか。含まなければ英訳を飛ばしてそのまま使う
_JA = re.compile(r"[぀-ヿ㐀-鿿ｦ-ﾟ]")
_TAG = re.compile(r"<image(\d+)>")
# セリフが空のコマに入れる文字（吹き出しは空にできないので、黙るコマの定番の形にする）
SILENT_LINE = "……"


class ComicInputError(Exception):
    """柚月の渡した形に、道具が読めないところがある。kind で伝え方を分ける。"""

    def __init__(self, kind: str, **info):
        super().__init__(kind)
        self.kind = kind
        self.info = info


def _as_text(v) -> str:
    return v.strip() if isinstance(v, str) else ""


def check_panels(panels):
    """panels を [{"scene", "line"}, ×4] に整える。セリフが空のコマは「……」にする。

    戻り値 (整えたコマ, 「……」を入れたコマ番号のリスト)。形が違えば ComicInputError。
    文字列で渡されたら JSON として読んでみる（型の取り違えを許す）。
    """
    if isinstance(panels, str):
        try:
            panels = json.loads(panels)
        except ValueError:
            raise ComicInputError("panels_type")
    if not isinstance(panels, list):
        raise ComicInputError("panels_type")
    if len(panels) != 4:
        raise ComicInputError("panels_count", got=len(panels))
    out, silent = [], []
    for i, p in enumerate(panels, 1):
        if isinstance(p, str):
            # 場面だけを文字列で並べてきた（セリフなし）
            p = {"scene": p}
        if not isinstance(p, dict):
            raise ComicInputError("panels_type")
        scene = _as_text(p.get("scene"))
        if not scene:
            raise ComicInputError("scene_missing", panel=i)
        line = _as_text(p.get("line"))
        # 改行の指定（「／」と文字どおりの \n）と空白しか無いセリフは、写植すると何も残らないので空と同じに扱う
        if not re.sub(r"[／\s]|\\n", "", line):
            line = SILENT_LINE
            silent.append(i)
        out.append({"scene": scene, "line": line})
    return out, silent


def resolve_references(refs):
    """references を ([{"path", "name", "given"}], "me" を外したか) に整える。

    書き方は workspace 内の絵のパス。{"image": ..., "name": ...} で名前も付けられる。
    "me"（とその呼び方）は弾かずに外す（ME_ALIASES の注記）。
    workspace の外・見つからない・絵でないものは ComicInputError（see_image と同じく workspace の中だけ）。
    """
    if refs in (None, "", []):
        return [], False
    if isinstance(refs, str):
        try:
            parsed = json.loads(refs)
            refs = parsed if isinstance(parsed, list) else [refs]
        except ValueError:
            refs = [refs]
    if not isinstance(refs, list):
        raise ComicInputError("refs_type")
    if len(refs) > config.COMIC_MAX_REFS:
        raise ComicInputError("refs_count", got=len(refs), most=config.COMIC_MAX_REFS)
    out = []
    skipped_me = False
    for r in refs:
        name = ""
        if isinstance(r, dict):
            name = _as_text(r.get("name"))
            r = r.get("image")
        given = _as_text(r)
        if not given:
            raise ComicInputError("refs_type")
        if given.lower() in ME_ALIASES:
            skipped_me = True
            continue
        ws = config.WORKSPACE
        p = Path(given)
        p = (p if p.is_absolute() else ws / p).resolve()
        try:
            p.relative_to(ws)
        except ValueError:
            raise ComicInputError("ref_outside", ref=given)
        if not p.is_file():
            raise ComicInputError("ref_not_found", ref=given)
        if p.suffix.lower() not in IMAGE_SUFFIXES:
            raise ComicInputError("ref_not_image", ref=given)
        out.append({"path": p, "name": name, "given": given})
    return out, skipped_me


def stage_references(resolved) -> list:
    """参照画像を ComfyUI の input/atelier/ へ写し、LoadImage に渡す名前のリストを返す。

    名前は中身のハッシュ（同じ絵は同じ名前・上書きしても中身は同じ）。
    """
    if not resolved:
        return []
    config.COMIC_INPUT_DIR.mkdir(parents=True, exist_ok=True)
    names = []
    for r in resolved:
        data = Path(r["path"]).read_bytes()
        digest = hashlib.sha1(data).hexdigest()[:16]
        fname = f"ref_{digest}{Path(r['path']).suffix.lower()}"
        dest = config.COMIC_INPUT_DIR / fname
        if not dest.exists():
            tmp = dest.with_suffix(dest.suffix + ".tmp")
            shutil.copyfile(r["path"], tmp)
            os.replace(tmp, dest)
        names.append(f"{config.COMIC_INPUT_DIR.name}/{fname}")
    return names


def reference_lines(resolved) -> list:
    """英訳係と画像モデルに渡す「<imageN> は誰か」の行。"""
    lines = []
    for i, r in enumerate(resolved, 1):
        if r["name"]:
            lines.append(f"<image{i}>: {r['name']}")
        else:
            lines.append(f"<image{i}>: the character shown in this reference image")
    return lines


def needs_translation(characters: str, scenes: list) -> bool:
    return bool(_JA.search(characters or "")) or any(_JA.search(s) for s in scenes)


def _clean_tags(text: str, n_refs: int) -> str:
    """英訳係が書いた <imageN> のうち、存在しない番号を外す。"""
    return _TAG.sub(lambda m: m.group(0) if 1 <= int(m.group(1)) <= n_refs else "", text)


def translate(characters: str, scenes: list, ref_lines: list):
    """場面と登場人物を英語にする。(characters_en, scenes_en) を返す。だめなら magic.MagicError。

    セリフは渡さない（絵に字が混ざらないように・柚月の言葉を LLM に触らせないように）。
    """
    with open(os.path.join(_HERE, "comic_prompt.txt"), "r", encoding="utf-8") as f:
        system = f.read()
    user = json.dumps({"references": ref_lines, "characters": characters, "scenes": scenes},
                      ensure_ascii=False)
    last = None
    for _ in range(config.MAGIC_ATTEMPTS):
        try:
            obj = magic.chat_json(system, user, max_tokens=1500)
            got = obj.get("scenes") if isinstance(obj, dict) else None
            if not (isinstance(got, list) and len(got) == 4
                    and all(isinstance(s, str) and s.strip() for s in got)):
                raise magic.MagicError("scenes not four strings")
            chars = obj.get("characters") if isinstance(obj.get("characters"), str) else ""
            n = len(ref_lines)
            return _clean_tags(chars.strip(), n), [_clean_tags(s.strip(), n) for s in got]
        except magic.MagicError as e:
            last = e
    raise last or magic.MagicError("no attempt")


def build_prompt(characters_en: str, scenes_en: list, ref_lines: list) -> str:
    """画像モデルに渡す英語のプロンプト。

    吹き出しは「横長の楕円で空」と全コマに書く（横書き前提・写植で文字を入れる）。
    コマに吹き出しを出さない指示は効かない（日英とも無視された）ので、全コマに出す。
    """
    head = ("A Japanese four-panel comic strip (yonkoma manga) in full-color anime style. Exactly four "
            "panels of equal size, stacked vertically from top to bottom in a single column, each panel a "
            "wide rectangle outlined with a thin black border and separated by white gutters.")
    parts = [head]
    if ref_lines:
        tags = " and ".join(f"<image{i}>" for i in range(1, len(ref_lines) + 1))
        parts.append(f"The reference images {tags} only show what the characters look like. Keep each "
                     "character's face, hair, clothes and accessories exactly as in their reference image, "
                     "in the same anime art style. Do not copy the poses, framing or backgrounds of the "
                     "reference images; draw new scenes where the characters act out each panel as described.")
        parts.append("Reference images: " + "; ".join(ref_lines) + ".")
    if characters_en:
        parts.append("Characters: " + characters_en)
    names = ["Panel 1 (top)", "Panel 2", "Panel 3", "Panel 4 (bottom)"]
    for name, scene in zip(names, scenes_en):
        parts.append(f"{name}: {scene} One empty wide horizontal oval white speech bubble with no text "
                     "inside.")
    parts.append("There is no text, no letters and no sound effects anywhere in the image; "
                 "all speech bubbles are blank.")
    return "\n".join(parts)
