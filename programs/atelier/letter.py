"""4コマ（comic）の写植。空の吹き出しで描かせた絵に、セリフをフォントで入れる。

モデルに字を描かせない理由（2026-10-25 実測。docs/IMAGE_GENERATION_SATELLITE_DESIGN.md §11-3）:
  - 難しい字は必ず崩れる（蝋・鬱、「こぼした」→「こぱした」）
  - DeepSeek は崩れた字を意図された字として読むので、柚月が自分の誤字に気付けない
フォントで入れれば誤字は原理的に起きない。

やっていること:
  - 吹き出し = 画像の端に触れない純白の連結領域で、楕円らしいもの（窓や白い服は拾わない）
  - コマ = ほぼ全行が白の行（コマの間の白帯）で区切る
  - コマごとに一番大きい吹き出しへ、そのコマのセリフを入れる
  - 行数ごとに自然な改行を決め（動的計画法）、吹き出しに収まる一番大きい文字で組む

カノン側の試作（D:\\AI\\yonkoma_test\\yonkoma_letter.py）をこのサテライトに持ってきたもの
（サテライト間・外部と共有モジュールにしない）。柚月の4コマは横書き前提（2026-10-25 カノン決定）なので
既定は横書き。縦書きの組み方（回転・ずらし・縦中横）も残してある。
依存は numpy / scipy / Pillow（CG の venv にある）。
"""
import math
import os

import numpy as np
import scipy.ndimage as nd
from PIL import Image, ImageDraw, ImageFont

# Windows 標準のフォントから、あるものを使う（先頭が第一候補）
FONT_CANDIDATES = [
    os.environ.get("CG_ATELIER_COMIC_FONT", ""),
    r"C:\Windows\Fonts\BIZ-UDGothicB.ttc",
    r"C:\Windows\Fonts\YuGothB.ttc",
    r"C:\Windows\Fonts\meiryob.ttc",
    r"C:\Windows\Fonts\msgothic.ttc",
]

ROTATE = set("ー－―—〜～…‥（）「」『』【】［］〈〉《》＜＞＝-=~()[]")
SMALL = set("ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶ")
COMMA = set("、。，．")
NO_START = SMALL | COMMA | set("ー〜～…‥！？!?」』）】")
TO_FULL = {"!": "！", "?": "？", "~": "〜", "-": "ー", " ": "　"}
PARTICLE = set("はがをにでともへやの")
PUNCT = COMMA | set("…‥！？!?」』）")


class NoFont(Exception):
    """使える日本語フォントが見つからない。"""


def font_path() -> str:
    for p in FONT_CANDIDATES:
        if p and os.path.exists(p):
            return p
    raise NoFont("no Japanese font found: " + " / ".join(p for p in FONT_CANDIDATES if p))


def cells_of(text, vertical=False):
    """文字列をマス（1マス = 1文字 か、2文字までの数字・!? の組）に分ける。改行は "\\n" のマス。

    **横書きでは字を一切変えない。** 「／」（と文字どおりの \\n）を改行として読むだけで、半角英数・記号・「...」は
    書かれたまま1文字ずつ置く（半角の数字と !? が2つ続くときだけ1マスに並べる。字は同じ）。
    縦書きのときだけ、縦組みのために半角を全角にし、「-」を「ー」、「...」を「…」にする（試作の組み方）。
    """
    text = text.replace("／", "\n").replace("\\n", "\n")
    if vertical:
        text = text.replace("...", "…")
    out, i = [], 0
    while i < len(text):
        c = text[i]
        if c == "\n":
            out.append("\n")
            i += 1
            continue
        if c.isdigit() and c.isascii():
            j = i
            while j < len(text) and text[j].isdigit() and text[j].isascii():
                j += 1
            run = text[i:j]
            if len(run) <= 2:
                out.append(("tcy", run))
            else:
                out += [chr(ord(d) + 0xFEE0) for d in run] if vertical else list(run)
            i = j
            continue
        if c in "!?" if not vertical else c in "!?！？":
            j = i
            while j < len(text) and (text[j] in "!?" if not vertical else text[j] in "!?！？"):
                j += 1
            run = text[i:j]
            if vertical:
                run = run.replace("！", "!").replace("？", "?")
            while len(run) >= 2:  # 2つずつ1マスに
                out.append(("tcy", run[:2]))
                run = run[2:]
            if run:
                out.append(TO_FULL[run] if vertical else run)
            i = j
            continue
        if vertical:
            if c.isascii() and c.isalpha():
                c = chr(ord(c) + 0xFEE0)
            c = TO_FULL.get(c, c)
        out.append(c)
        i += 1
    return out


def first_char(cell):
    return cell[1][0] if isinstance(cell, tuple) else cell


def kind(cell):
    if isinstance(cell, tuple):
        return "num" if cell[1][0].isdigit() else "punct"
    c = cell
    if c in PUNCT:
        return "punct"
    if "゠" <= c <= "ヿ":
        return "kata"
    if "぀" <= c <= "ゟ":
        return "hira"
    if "一" <= c <= "鿿" or c in "々〆" or "０" <= c <= "９":
        return "kanji"
    return "other"


def break_cost(a, b):
    """a と b の間で改行するコスト。大きいほど切りたくない。"""
    if first_char(b) in NO_START:
        return math.inf
    ka, kb = kind(a), kind(b)
    if ka == "punct":
        return 0
    if ka == "hira" and kb in ("kanji", "kata", "num"):
        return 1
    if ka == "kata" and kb in ("kanji", "hira", "num"):
        return 1 if kb != "hira" else 4
    if ka == "hira" and kb == "hira":
        return 1.5 if a in PARTICLE else 6
    if ka == kb:  # カタカナ語・漢字語・数字の途中
        return 8
    if ka in ("kanji", "num") and kb == "hira":  # 送り仮名の手前
        return 6
    return 4


def split_segment(seg, n):
    """1つの区切りを n 行に割る（動的計画法: 改行コスト＋行の長さのばらつき）。"""
    L = len(seg)
    if n > L:
        return None, math.inf
    avg = L / n
    INF = math.inf
    best = [[INF] * (L + 1) for _ in range(n + 1)]
    back = [[0] * (L + 1) for _ in range(n + 1)]
    best[0][0] = 0
    for k in range(1, n + 1):
        for j in range(k, L + 1):
            for i in range(k - 1, j):
                if best[k - 1][i] == INF:
                    continue
                bc = 0 if i == 0 else break_cost(seg[i - 1], seg[i])
                c = best[k - 1][i] + bc + 0.2 * (j - i - avg) ** 2
                if c < best[k][j]:
                    best[k][j], back[k][j] = c, i
    if best[n][L] == INF:
        return None, INF
    cols, j = [], L
    for k in range(n, 0, -1):
        i = back[k][j]
        cols.append(seg[i:j])
        j = i
    return cols[::-1], best[n][L]


def wrap(cells, n_lines):
    """n_lines 行に割る。指定の改行は必ず守る。戻り値は (行のリスト, コスト)。"""
    segs, cur = [], []
    for c in cells:
        if c == "\n":
            segs.append(cur)
            cur = []
        else:
            cur.append(c)
    segs.append(cur)
    segs = [s for s in segs if s]
    if not segs or n_lines < len(segs):
        return None, math.inf
    # 残りの行数を、長い区切りから順に配る
    alloc = [1] * len(segs)
    for _ in range(n_lines - len(segs)):
        k = max(range(len(segs)), key=lambda k: len(segs[k]) / alloc[k])
        alloc[k] += 1
    lines, cost = [], 0
    for seg, n in zip(segs, alloc):
        part, c = split_segment(seg, n)
        if part is None:
            return None, math.inf
        lines += part
        cost += c
    return lines, cost


def glyph(font, ch, size, rotate):
    tile = Image.new("L", (size * 2, size * 2), 0)
    ImageDraw.Draw(tile).text((size, size), ch, font=font, fill=255, anchor="mm")
    return tile.rotate(-90) if rotate else tile


def draw_cell(img, cell, cx, cy, size, font, font_half, vertical):
    dx = dy = 0
    if isinstance(cell, tuple):  # 数字・!? の組（横書きでは半角2文字を1マスに）
        tile = Image.new("L", (size * 2, size * 2), 0)
        ImageDraw.Draw(tile).text((size, size), cell[1], font=font_half, fill=255, anchor="mm")
    else:
        tile = glyph(font, cell, size, vertical and cell in ROTATE)
        if vertical and cell in SMALL:
            dx, dy = size * 0.08, -size * 0.1
        elif vertical and cell in COMMA:
            dx, dy = size * 0.55, -size * 0.55
    ink = Image.new("RGB", tile.size, (0, 0, 0))
    img.paste(ink, (int(cx - size + dx), int(cy - size + dy)), tile)


def layout(lines, size, vertical):
    """文字の塊の幅・高さと、行の送り・1文字の送り。"""
    line_pitch, char_pitch = size * 1.3, size * 1.04
    long_side = max(len(c) for c in lines) * char_pitch
    short_side = (len(lines) - 1) * line_pitch + size
    if vertical:
        return short_side, long_side, line_pitch, char_pitch
    return long_side, short_side, line_pitch, char_pitch


def _panel_rows(white, dark):
    """コマ = 白帯（ほぼ全部白で、枠線の黒も無い行）が続く所で区切る。各コマの (上, 下, 左, 右) を返す。

    白い背景のコマでは、コマの中にも「ほぼ白」の行がある（頭の上の余白など）。
    コマの中の行には左右の枠線の黒が必ずあるので、黒が無いことも白帯の条件にする。
    """
    H, W = white.shape
    gutter_row = (white.mean(1) >= 0.95) & (dark.sum(1) <= 2)
    panels, start = [], None
    for y in range(H + 1):
        if y < H and not gutter_row[y]:
            start = y if start is None else start
        elif start is not None:
            if y - start > H * 0.08:
                # 左右の端は、そのコマの高さの範囲でほぼ白でない列の両端（コマの枠線）
                cols = np.nonzero(white[start:y].mean(0) < 0.95)[0]
                left, right = (int(cols[0]), int(cols[-1]) + 1) if len(cols) else (0, W)
                panels.append((start, y, left, right))
            start = None
    return panels


# 吹き出しはコマの枠から離れている。枠に接する白い領域は、白い背景（参照の元絵の白背景を
# 引き継いだコマなど）なので吹き出しとして扱わない。2026-10-25、白背景のコマで背景を
# 「一番大きい吹き出し」と取り違えて、セリフが背景の真ん中に入ったのを受けて足した
EDGE_MARGIN = 8


def find_bubbles(rgb):
    """(ラベル画像, コマの範囲, 吹き出しのリスト) を返す。コマの範囲は (上, 下, 左, 右)。"""
    a = np.asarray(rgb).astype(np.int16)
    H, W = a.shape[:2]
    white = a.min(2) >= 235
    panels = _panel_rows(white, a.max(2) < 128)
    dark = a.max(2) < 110
    lab, n = nd.label(white)
    objs = nd.find_objects(lab)
    sizes = nd.sum(white, lab, range(1, n + 1))
    bubbles = []
    for i, s in enumerate(objs):
        y0, y1, x0, x1 = s[0].start, s[0].stop, s[1].start, s[1].stop
        if y0 == 0 or x0 == 0 or y1 == H or x1 == W:  # 白帯・外周の余白
            continue
        home = [p for p in panels if p[0] <= (y0 + y1) / 2 < p[1]]
        if not home:
            continue
        py0, py1, px0, px1 = home[0]
        m = EDGE_MARGIN
        if y0 <= py0 + m or y1 >= py1 - m or x0 <= px0 + m or x1 >= px1 - m:
            continue        # コマの枠に接している＝白い背景
        area = sizes[i]
        if area < W * H * 0.004:
            continue
        ell = area / (math.pi / 4 * (y1 - y0) * (x1 - x0))
        if not 0.75 <= ell <= 1.2:
            continue
        # 吹き出しかどうかは「黒い線で縁取られた、むらの無い白」で見分ける。
        # 試作は「中が純白（248 以上）」で見ていたが、夜の場面などで筆が生成り（247 前後）の
        # 吹き出しを描くと全部取りこぼし、描けている絵を捨てて描き直していた（2026-10-25 実機）。
        # 実測: 縁の黒の割合は 吹き出し 0.24〜0.88（細い線ほど低い）／窓 0.00〜0.01。
        # むら（標準偏差）は 吹き出し 2.03 以下／窓 2.37 以上。境はどちらも間を取った
        px = a[s][lab[s] == i + 1].astype(np.float32)
        if px.std(0).mean() > 2.3:
            continue
        sl = (slice(max(0, y0 - 8), min(H, y1 + 8)), slice(max(0, x0 - 8), min(W, x1 + 8)))
        region = lab[sl] == i + 1
        ring = nd.binary_dilation(region, iterations=6) & ~region
        if not ring.any() or dark[sl][ring].mean() < 0.12:
            continue
        bubbles.append({"label": i + 1, "box": (x0, y0, x1, y1), "area": int(area)})
    return lab, panels, bubbles


def fit(mask, text_cells, img_w, vertical):
    """行数ごとに一番自然な改行を決め、吹き出しに収まる一番大きい文字サイズを探す。

    評価 = 文字サイズ - 改行の不自然さ - 行数（大きく・自然に・少ない行で）。収まらなければ None。
    """
    dist = nd.distance_transform_edt(mask)
    core = dist >= dist.max() * 0.5
    cy, cx = nd.center_of_mass(core)
    n_cells = sum(1 for c in text_cells if c != "\n")
    smax, smin = int(img_w * 0.05), int(img_w * 0.016)
    best = None
    for n_lines in range(1, min(n_cells, 6) + 1):
        lines, cost = wrap(text_cells, n_lines)
        if lines is None:
            continue
        for size in range(smax, smin - 1, -1):
            w, h, _, _ = layout(lines, size, vertical)
            x0, y0 = int(cx - w / 2), int(cy - h / 2)
            x1, y1 = int(cx + w / 2) + 1, int(cy + h / 2) + 1
            if x0 < 0 or y0 < 0 or y1 > mask.shape[0] or x1 > mask.shape[1]:
                continue
            if dist[y0:y1, x0:x1].min() >= size * 0.35 + 4:
                score = size - 1.5 * cost - (n_lines - 1)
                if best is None or score > best["score"]:
                    best = {"size": size, "lines": lines, "center": (cx, cy), "score": score}
                break
    return best


def _text_of(line):
    return "".join(c if isinstance(c, str) else c[1] for c in line)


def letter(img, lines, vertical=False, font_file=None):
    """img（PIL）の各コマの吹き出しに lines を入れる。(写植した画像, 報告) を返す。

    報告の problems は柚月への伝え方を分けるための種類つき:
      panels    … コマが lines の数だけ見つからない（描き直せば直ることが多い）
      no_bubble … そのコマに吹き出しが見つからない（同上）
      too_long  … 吹き出しにセリフが収まらない（描き直しても同じことが多い）
    """
    img = img.convert("RGB").copy()
    font_file = font_file or font_path()
    lab, panels, bubbles = find_bubbles(img)
    report = {"panels": len(panels), "bubbles": len(bubbles), "placed": [], "problems": []}
    if len(panels) != len(lines):
        report["problems"].append({"kind": "panels", "found": len(panels)})
        report["ok"] = False
        return img, report
    for k, (py0, py1, _px0, _px1) in enumerate(panels):
        cells = cells_of(lines[k], vertical)
        if not [c for c in cells if c != "\n"]:
            continue
        inside = [b for b in bubbles if py0 <= (b["box"][1] + b["box"][3]) / 2 < py1]
        if not inside:
            report["problems"].append({"kind": "no_bubble", "panel": k + 1})
            continue
        b = max(inside, key=lambda b: b["area"])
        x0, y0, x1, y1 = b["box"]
        mask = lab[y0:y1, x0:x1] == b["label"]
        f = fit(mask, cells, img.width, vertical)
        if f is None:
            report["problems"].append({"kind": "too_long", "panel": k + 1})
            continue
        size, rows = f["size"], f["lines"]
        font = ImageFont.truetype(font_file, size)
        font_half = ImageFont.truetype(font_file, int(size * 0.92))
        w, h, line_p, char_p = layout(rows, size, vertical)
        cx, cy = f["center"][0] + x0, f["center"][1] + y0
        if vertical:  # 右の列から、列の頭をそろえる
            right, top = cx + w / 2 - size / 2, cy - h / 2 + char_p / 2
            for ci, col in enumerate(rows):
                for ri, cell in enumerate(col):
                    draw_cell(img, cell, right - ci * line_p, top + ri * char_p, size,
                              font, font_half, True)
        else:  # 上の行から、行ごとに中央ぞろえ
            top = cy - h / 2 + size / 2
            for ri, row in enumerate(rows):
                left = cx - len(row) * char_p / 2 + char_p / 2
                for ci, cell in enumerate(row):
                    draw_cell(img, cell, left + ci * char_p, top + ri * line_p, size,
                              font, font_half, False)
        report["placed"].append({"panel": k + 1, "size": size,
                                 "lines": [_text_of(r) for r in rows]})
    report["ok"] = not report["problems"]
    return img, report
