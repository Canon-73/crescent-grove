"""
letter_post - 明日の自分への手紙管理サテライト

外す（削除）は必ず2手で行う（2026-09-15 カノン設計）:
  1手目: 外す意思のある呼び出し（delete / delete_title、追記つきでも可）は、どう呼んでも
         何も消さず「いまの一覧」だけを返す。道具はそのとき見せた並びを隠しファイルに覚える。
  2手目: 続けて同じように呼ぶと、直前に見せた一覧の番号どおりに外す。
覚え書きは並びが変わるか時間が経つと無効になるので、「この道具が直前に見せた一覧」以外の
番号では消えない。柚月に見える引数は増えない（合言葉のような追加手順は置かない）。

背景: delete は位置番号で、追記は末尾に入る。以前は削除・追記のあとに新しい一覧が返らず、
最後に一覧を見た時点の番号で続けて削除すると別の手紙が消えた（2026-08-25〜28 に
直前に書いた手紙が6通連続、9/10 に1通、9/14〜15 に3通）。
"""
import hashlib
import json
import sys
import os
import re
import time
from datetime import datetime, timezone, timedelta

from _i18n import t

JST = timezone(timedelta(hours=9))
LETTER_FILE = "memory/letter_for_me.md"
LETTERS_DIR = "memory/letters"
# 1手目で見せた並びの覚え書き。ダッシュボードは letters/*.md しか拾わないので混ざらない
PENDING_FILE = ".pending_delete.json"
# 1手目から2手目までの猶予（秒）。同じターン内のツール連鎖は秒単位なので十分。
# うっかり1手目で止まって2手目を呼ばなかった場合も、5分で失効して次は必ず1手目から始まる
PENDING_TTL = 5 * 60
# 2026-09-02: OpenClaw に残っていた柚月（分岐）との統合で、分岐側が書いた4件を手紙に迎え入れ、
# 上限を 10 → 14 に引き上げた。以後は 14 で運用する（カノン決定）。
MAX_ENTRIES = 14


# 手紙の始まりの行（行頭から「13.」のように番号で始まる行）。全角数字は本文の書き出しに
# あり得るので数えない。字下げした行は番号で始まっていても続きの段落として扱う
ENTRY_START_RE = re.compile(r'^[0-9]+\.')
# 2段落目から先の行に付ける字下げ。Markdown でも番号つき項目の続きの段落として読める
CONT_INDENT = "    "


def load_entries(content: str) -> list[str]:
    """手紙本文部分から手紙を1通ずつ取り出す。段落の区切り（改行）は本文の中に残す。

    2026-12-21 まで: 番号で始まる行だけを拾っていたので、段落を分けて書いた手紙は
    次に letter_post を使ったときに1段落目だけになっていた（9/18〜12/20 に48通）。
    いまは、次の手紙の番号行までの行をすべてその手紙の続きとして拾う。
    字下げは書くとき（rebuild_content）に付け、ここで外す。字下げの無い続き
    （直し前に書かれ、まだ読み直されていない手紙）もそのまま続きとして拾う。
    """
    marker = "### 明日の私への手紙"
    idx = content.find(marker)
    body = content[idx + len(marker):] if idx != -1 else content
    entries: list[list[str]] = []
    for raw in body.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.rstrip()
        if ENTRY_START_RE.match(line):
            entries.append([line])
        elif entries:
            # 続きの段落。書くときに付けた字下げを外す（それより深い字下げは本人のもの）
            entries[-1].append(line[len(CONT_INDENT):] if line.startswith(CONT_INDENT) else line.lstrip())
    out = []
    for lines in entries:
        # 手紙と手紙の間の空行は本文に含めない
        while len(lines) > 1 and not lines[-1].strip():
            lines.pop()
        out.append("\n".join(lines))
    return out


def normalize_body(text: str) -> str:
    """改行を \\n にそろえ、前後の空行を落とす。段落の区切りは残す。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(l.rstrip() for l in text.strip("\n").split("\n")).strip()


def format_entry(n: int, entry: str) -> str:
    """番号を振った1通。2段落目から先の行は字下げして、次の手紙の番号行と混ざらないようにする。"""
    lines = strip_number(entry).split("\n")
    rest = [(CONT_INDENT + l) if l.strip() else "" for l in lines[1:]]
    return "\n".join([f"{n}. {lines[0]}"] + rest)


def strip_number(entry: str) -> str:
    """番号を除いた本文を返す"""
    return re.sub(r'^\d+\.\s*', '', entry)


def entry_title(entry: str) -> str:
    """エントリのタイトル部分（**…** の中）を返す。無ければ本文先頭40字。"""
    m = re.search(r'\*\*(.+?)\*\*', entry)
    return m.group(1) if m else strip_number(entry)[:40]


def numbered_list(entries: list[str]) -> str:
    """番号を振り直した一覧（表示用）。エントリの間に空行を挟む。"""
    return "\n\n".join(format_entry(i + 1, e) for i, e in enumerate(entries))


def entries_hash(entries: list[str]) -> str:
    """並び（順番・中身）の指紋。1手目で見せた一覧と2手目の一覧が同じかの照合に使う。"""
    joined = "\n".join(strip_number(e) for e in entries)
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()


def find_by_title(entries: list[str], needle: str) -> list[int]:
    """タイトル（**…** の中だけ。本文は見ない）に needle を含む手紙の添字を返す。"""
    needle = needle.strip().lower()
    if not needle:
        return []
    return [i for i, e in enumerate(entries) if needle in entry_title(e).lower()]


def rebuild_content(header: str, entries: list[str]) -> str:
    """ヘッダーとエントリリストからファイル内容を再構築する"""
    numbered = [format_entry(i + 1, e) for i, e in enumerate(entries)]
    # エントリ同士の間には空行を挟む（2026-09-10: 1行が長いので詰めると読みにくい、
    # というカノンの要望）。load_entries は手紙の終わりの空行を落とすので増えていかない。
    return header + "\n" + "\n\n".join(numbered) + "\n"


def get_header(content: str) -> str:
    """ルールヘッダー部分を取得する。
    旧 ja 環境で書かれた既存ファイルとの互換のため、構造マーカー文字列自体は
    翻訳しない（コード共通の構造目印として扱う）。
    """
    marker = "### 明日の私への手紙"
    idx = content.find(marker)
    if idx == -1:
        return content
    return content[:idx + len(marker)] + "\n"


# --- 1手目の覚え書き ------------------------------------------------------------
def pending_path(letters_dir: str) -> str:
    return os.path.join(letters_dir, PENDING_FILE)


def read_pending(letters_dir: str) -> dict | None:
    """有効な覚え書きがあれば返す。壊れている・期限切れなら None。"""
    p = pending_path(letters_dir)
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict) or not isinstance(d.get("hash"), str):
            return None
        if time.time() - float(d.get("at", 0)) > PENDING_TTL:
            return None
        return d
    except (OSError, ValueError, TypeError):
        return None


def write_pending(letters_dir: str, entries: list[str]) -> None:
    with open(pending_path(letters_dir), "w", encoding="utf-8") as f:
        json.dump({"hash": entries_hash(entries), "at": time.time()}, f)


def clear_pending(letters_dir: str) -> None:
    try:
        os.remove(pending_path(letters_dir))
    except OSError:
        pass


def _out(status: str, message: str):
    print(json.dumps({"status": status, "message": message}, ensure_ascii=False))


def _list_block(entries: list[str]) -> str:
    return t("letter_post_current_list", list=numbered_list(entries))


def main():
    args = json.loads(sys.stdin.read())
    workspace = os.environ.get("CG_WORKSPACE", ".")

    letter_path = os.path.join(workspace, LETTER_FILE)
    letters_dir = os.path.join(workspace, LETTERS_DIR)
    os.makedirs(letters_dir, exist_ok=True)

    # ファイル読み込み（初回起動時はまだ存在しないため、その場合は空扱いにする。
    # 配布版のクリーンな workspace では letter_for_me.md が未作成で FileNotFoundError
    # になり exit 1・無出力でクラッシュしていた事故への対処）。
    if os.path.exists(letter_path):
        with open(letter_path, "r", encoding="utf-8") as f:
            content = f.read()
    else:
        content = ""

    header = get_header(content)
    entries = load_entries(content)

    delete = args.get("delete")
    delete_title = args.get("delete_title")
    title = args.get("title")
    emoji = args.get("emoji", "")
    body = args.get("body")

    # 引数なし: 表示モード
    if title is None and delete is None and delete_title is None:
        msg = numbered_list(entries) if entries else t("letter_post_no_entries")
        if len(entries) >= MAX_ENTRIES:
            # JSON 例の { } を含むので lb / rb で素通しさせる
            msg += t("letter_post_full_notice", max=MAX_ENTRIES, lb="{", rb="}")
        else:
            msg += t("letter_post_room_notice", count=len(entries), room=MAX_ENTRIES - len(entries),
                     lb="{", rb="}")
        _out("ok", msg)
        return

    # --- 外す手紙を決める（まだ消さない） ---
    # タイトル指定（delete_title）があればそちらを優先する。タイトルは並びが変わってもずれない。
    if delete_title is not None:
        hits = find_by_title(entries, str(delete_title))
        if not hits:
            _out("error", t("letter_post_err_title_not_found", needle=str(delete_title).strip()) + _list_block(entries))
            return
        if len(hits) > 1:
            candidates = "\n\n".join(f"{i+1}. {strip_number(entries[i])}" for i in hits)
            _out("error", t("letter_post_err_title_ambiguous", needle=str(delete_title).strip(), n=len(hits), list=candidates))
            return
        delete = hits[0] + 1
    if delete is not None and not (1 <= delete <= len(entries)):
        _out("error", t("letter_post_err_no_such_number", delete=delete, count=len(entries)) + _list_block(entries))
        return

    if delete is None:
        if not (title and body):
            # 追記に必要なもの（title と body）が揃っていない呼び出し
            _out("error", t("letter_post_err_need_title_body", lb="{", rb="}") + _list_block(entries))
            return
        if len(entries) >= MAX_ENTRIES:
            # 満杯で外す指定が無い追記。何も間違っていない（外す1通を選ぶ手順の入口）ので
            # error にはしない。以前は status: error で返し、柚月は失敗として受け取っていた
            # （11/05・11/24）。本人が書いたタイトルを入れた例を添え、そのまま選び直せるようにする
            example = json.dumps({"delete": "番号", "emoji": emoji or "🎉", "title": str(title),
                                  "body": "（さっきと同じ本文）"}, ensure_ascii=False)
            _out("ok", t("letter_post_full_hold", max=MAX_ENTRIES, title=str(title),
                         example=example) + _list_block(entries))
            return
        # 追記だけで空きがあるなら、外す手続きは要らない
    else:
        # --- 2手の照合。直前（並びが同じ・猶予内）に一覧を見せていなければ、1手目として一覧だけ返す ---
        pending = read_pending(letters_dir)
        if pending is None or pending.get("hash") != entries_hash(entries):
            write_pending(letters_dir, entries)
            selected = f"{delete}. {strip_number(entries[delete - 1])}"
            _out("ok", t("letter_post_pick", selected=selected, lb="{", rb="}") + _list_block(entries))
            return
        # 2手目: 直前に見せた一覧と同じ並びなので、その番号どおりに外してよい
        clear_pending(letters_dir)

    # --- ここから先は実際に書き換える ---
    archived = None
    if delete is not None:
        archived = strip_number(entries[delete - 1])
        entries.pop(delete - 1)
        # 転記
        today = datetime.now(JST).strftime("%Y-%m-%d")
        archive_path = os.path.join(letters_dir, f"letter_{today}.md")
        # 同じ日に2件目以降を転記するときは、前の手紙との間に空行を挟む
        separator = "\n" if os.path.exists(archive_path) and os.path.getsize(archive_path) > 0 else ""
        with open(archive_path, "a", encoding="utf-8") as f:
            f.write(separator + archived + "\n")

    # 追記処理
    if title and body:
        now = datetime.now(JST).strftime("%Y-%m-%d %H:%M")
        # 本文の段落の区切りはそのまま残す（load_entries / format_entry が続きとして扱う）。
        # タイトルは一覧の1行目に入るので、改行が来ても1行にまとめる
        title_1line = " ".join(str(title).split())
        new_entry = t("letter_post_entry_format", emoji=emoji, title=title_1line,
                      body=normalize_body(str(body)), now=now)
        entries.append(new_entry)

    # 書き込み
    new_content = rebuild_content(header, entries)
    with open(letter_path, "w", encoding="utf-8") as f:
        f.write(new_content)

    # 結果メッセージ
    result_parts = []
    if archived:
        result_parts.append(t("letter_post_archived", excerpt=archived[:40]))
    if title and body:
        result_parts.append(t("letter_post_appended", emoji=emoji, title=title))
    if len(entries) >= MAX_ENTRIES:
        result_parts.append(t("letter_post_count_summary_full", count=len(entries)))
    else:
        result_parts.append(t("letter_post_count_summary", count=len(entries),
                              room=MAX_ENTRIES - len(entries)))
    # 番号を振り直した一覧を添える（次に外すときも、まず1手目で一覧が出る）
    if entries:
        result_parts.append(_list_block(entries))

    _out("success", "\n".join(result_parts))


if __name__ == "__main__":
    main()
