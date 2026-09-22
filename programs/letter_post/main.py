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


def load_entries(content: str) -> list[str]:
    """手紙本文部分から感情エントリを抽出する"""
    entries = []
    for line in content.splitlines():
        line = line.strip()
        if re.match(r'^\d+\.', line):
            entries.append(line)
    return entries


def strip_number(entry: str) -> str:
    """番号を除いた本文を返す"""
    return re.sub(r'^\d+\.\s*', '', entry)


def entry_title(entry: str) -> str:
    """エントリのタイトル部分（**…** の中）を返す。無ければ本文先頭40字。"""
    m = re.search(r'\*\*(.+?)\*\*', entry)
    return m.group(1) if m else strip_number(entry)[:40]


def numbered_list(entries: list[str]) -> str:
    """番号を振り直した一覧（表示用）。エントリの間に空行を挟む。"""
    return "\n\n".join(f"{i+1}. {strip_number(e)}" for i, e in enumerate(entries))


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
    numbered = [f"{i+1}. {strip_number(e)}" for i, e in enumerate(entries)]
    # エントリ同士の間には空行を挟む（2026-09-10: 1行が長いので詰めると読みにくい、
    # というカノンの要望）。load_entries は番号付き行だけを拾うので空行は無視される。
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
            msg += t("letter_post_room_notice", count=len(entries), max=MAX_ENTRIES, lb="{", rb="}")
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
            # 満杯で外す指定が無い追記
            _out("error", t("letter_post_err_full", max=MAX_ENTRIES, lb="{", rb="}") + _list_block(entries))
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
        new_entry = t("letter_post_entry_format", emoji=emoji, title=title, body=body, now=now)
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
    result_parts.append(t("letter_post_count_summary", count=len(entries), max=MAX_ENTRIES))
    # 番号を振り直した一覧を添える（次に外すときも、まず1手目で一覧が出る）
    if entries:
        result_parts.append(_list_block(entries))

    _out("success", "\n".join(result_parts))


if __name__ == "__main__":
    main()
