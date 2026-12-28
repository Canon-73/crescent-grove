# core/agent.py
"""
エージェント メインループ

役割:
    エージェントの「脳」にあたる部分。ユーザーからのメッセージを受け取り、
    LLMで思考し、必要に応じてツールを実行し、応答を返す。

処理フロー:
    1. ユーザーメッセージを受け取る → バイタル更新 → 会話履歴に追加 → ログ記録
    2. コンテキスト（システムプロンプト + 記憶 + 会話履歴）を構築
    3. LLMに送信（on_stream_event があればトークン生成と同時にUIへストリーミング配信）
    4. LLMの応答を解析:
       - テキスト応答 → XMLタグ除去 → VITAL_REPORT/internalパース → ログ記録 → ユーザーに返す
       - ツール呼び出し → ログ記録 → 実行 → 結果をコンテキストに追加 → 記憶リロード → 3に戻る
    5. 最終応答をユーザーに返す
    6. トークン数チェック → 必要なら会話履歴を圧縮（layer1→layer2の二段階圧縮）
    7. 大きなツール結果をRAGに退避（ToolTrim）

ストリーミング表示:
    一部のLLM（Deepseek等）はテキスト内に <internal>（内面思考）や XMLツール呼び出し、
    [VITAL_REPORT:] を埋め込むため、生のdeltaをそのまま流すと隠しタグがリークする。
    対策として StreamSanitizer（core/stream_sanitizer.py）でストリーム中に除去し、
    さらに最終応答（完全クリーン済み）でUI側の吹き出しを置換する二段構えとする。
    会話履歴・ログへの保存は従来どおり「完成した全文」のみ。
    config.yaml の llm.streaming を false にすると従来の非ストリーミングに戻せる。

ログ:
    全てのやりとり（ツール呼び出し・結果含む）はfull logにJSONL形式で記録される。
    ユーザー↔エージェントの会話はchat logにもMarkdown形式で記録される。

コンテキスト圧縮:
    応答後にトークン数をチェックし、閾値を超えていたら
    古い会話履歴をLLMにターン単位で要約させて圧縮する（layer1）。
    layer1の要約がさらに上限を超えた場合、layer2に再圧縮する。
    要約はlogs/summary/YYYY-MM-DD.mdにも追記される。
"""

from core.time_utils import tlog
import asyncio
import json
import re
from datetime import datetime, timezone, timedelta, date
from typing import Optional, Callable
from pathlib import Path

from core.paths import data_file, resolve_path, config_file, system_prompt_dir
from core.config_loader import apply_prompt_placeholders
from core.llm import LLMProvider, LLMResponse
from core.stream_sanitizer import StreamSanitizer
from core import activity
from core.context import ContextBuilder
from core.tools import get_tool_definitions, execute_tool, spill_tool_result
from core.logger import ConversationLogger
from memory.manager import MemoryManager
from core.time_utils import get_logical_date, get_logical_date_obj
from core.wyrd_network import load_graph, process_fact_buffer, node_count
from core.salia import Salia
from core.i18n import t, get_language
from core import record_check_mark
from core import presence

class ProcessingLock:
    """
    会話とバックグラウンドタスクの排他制御・中断シグナルを管理するクラス。

    lock: asyncio.Lockによる排他ロック。ユーザー会話とスケジュールタスクの同時実行を防ぐ。
    interrupt_flag: Trueにすると実行中のツールループを中断させる。UIのStopボタンや
                    ユーザーメッセージ受信時にバックグラウンドタスクを中断するために使用。
                    中断を実行した側が消費（False に戻す）する。残したままにすると
                    次のターンやバックグラウンドタスクを誤って中断してしまう。
    chat_turn_active: ユーザー会話の処理中はTrue。新着ユーザーメッセージによる割込みを
                      バックグラウンドタスクに限定するための判定に使う。
    """
    def __init__(self):
        self.lock = asyncio.Lock()
        self.interrupt_flag = False
        self.chat_turn_active = False


# ツールループの最大回数（無限ループ防止用の安全弁）
MAX_TOOL_LOOPS = 40

# ── ツール結果1件の切り詰め幅 ──────────────────────────────
# 残量連動（残りトークン×3×0.8 文字）だけだと、残量が多いときに1件で数十万
# トークンを積めてしまう。実測: 2026-09-10 に moltbook の get_post が 56万字
# （13.5万トークン）を返し、75.9万→92.6万トークンに跳ねて緊急圧縮が2回発動、
# その後も塊が直近往復（keep_recent_exchanges）に残って 89% に張り付いた。
# 定期圧縮 85% と緊急圧縮 90% の差は 5万トークンなので、1件はその半分に収める。
# 直近40日の結果 1,155 件のうち 8万字を超えたのはこの1件だけ（次点は 5.2万字の
# orange_md_reader）で、8万字は普段の読書を邪魔せず事故だけ止める値。
TOOL_RESULT_MAX_CHARS = 80_000
TOOL_RESULT_MIN_CHARS = 5_000


def tool_result_char_limit(current_tokens: int, max_tokens: int) -> int:
    """ツール結果1件に許す文字数。残量連動と絶対幅の小さい方（ただし最低 5,000 字）。"""
    remaining = max(0, max_tokens - current_tokens)
    return max(TOOL_RESULT_MIN_CHARS, min(TOOL_RESULT_MAX_CHARS, int(remaining * 3 * 0.8)))


def _strip_range_header(text: str, arguments) -> str:
    """read_file / read_more が範囲指定で付ける見出し1行（全◯行のうち…）を除いた本文を返す。"""
    from core.tools import has_range_args
    if not has_range_args(arguments):
        return text
    nl = text.find("\n")
    return text[nl + 1:] if nl != -1 else ""


def _continuation(tool_name, arguments, shown: str, total: str, spill_id, source_loader=None):
    """続きをどこから読めばよいかを返す: (単位, 次の位置, 全体の量)。単位は "line" か "char"。

    位置は案内する先の道具の数え方に合わせる（2026-09-19 に Codex 指摘で直した）:
      - 新しく保管した結果（spill_id）→ 保管した全文（= total）の中の位置
      - read_more の続きの続き → 同じ保管の中の位置（見出しを除き、読み始めた位置を足す）
      - 保管できなかった read_file → 元のファイルの中の位置
    以前は見出し1行を本文と数えて1行読み飛ばし、範囲指定の read_file では保管（1行目から）に
    元ファイルの行番号を足して大きく読み飛ばしていた。

    ふつうは行で案内する（行番号は citron などと同じ実際の行）。ただし行で続けても前に進めない
    （改行の無い長い1行の途中で切れた）とき、または切れた行が長いときは文字の位置で案内する。
    文字の位置は切った場所そのものなので、読み飛ばしも重複も無い。
    """
    from core.tools import read_spill, _to_int_or_none, split_lines_keepends
    args = arguments or {}

    def _decide(src: str, read_start: int, cut: int, via_char: bool):
        """src の中で read_start から読み、cut で切れたときの続きの位置を決める（0始まりの文字位置）。"""
        total_lines = max(1, len(split_lines_keepends(src)))   # read_file の「全◯行」と同じ数え方
        if via_char:
            return "char", cut + 1, len(src)
        line_start = src.rfind("\n", 0, cut) + 1
        line_end = src.find("\n", cut)
        line_len = (line_end if line_end != -1 else len(src)) - line_start
        if line_start > read_start and line_len <= TOOL_RESULT_MIN_CHARS:
            return "line", src.count("\n", 0, cut) + 1, total_lines
        return "char", cut + 1, len(src)

    # 1) 新しく保管した結果: 保管の中身は total そのもの。先頭から shown の分だけ読んだ
    if spill_id and tool_name != "read_more":
        return _decide(total, 0, len(shown), False)

    # 2) read_more の続きの続き: 同じ保管の中で、読み始めた位置から見出しを除いた分だけ進んだ
    if tool_name == "read_more":
        src = read_spill(str(args.get("id") or ""))
        body = _strip_range_header(shown, args)
        start_c = _to_int_or_none(args.get("start_char"))
        if src is not None:
            if start_c is not None:
                read_start = max(1, start_c) - 1
                return _decide(src, read_start, read_start + len(body), True)
            start_l = max(1, _to_int_or_none(args.get("start_line")) or 1)
            read_start = 0
            for _ in range(start_l - 1):
                nl = src.find("\n", read_start)
                if nl == -1:
                    break
                read_start = nl + 1
            return _decide(src, read_start, read_start + len(body), False)
        # 保管が消えていた（掃除済み等）: 見出しを除いて行で数える
        start_l = max(1, _to_int_or_none(args.get("start_line")) or 1)
        return "line", start_l + body.count("\n"), start_l + _strip_range_header(total, args).count("\n")

    # 3) 保管できなかった read_file: 元のファイルの中の位置で案内する
    body = _strip_range_header(shown, args)
    start_c = _to_int_or_none(args.get("start_char"))
    start_l = max(1, _to_int_or_none(args.get("start_line")) or 1)
    src = None
    if source_loader is not None:
        try:
            src = source_loader()
        except Exception:
            src = None
    if isinstance(src, str):
        # 元のファイルを読み直せた: ファイルの中の本当の位置で決める（2行目以降の長い行でも文字の位置へ進める）
        if start_c is not None:
            read_start = max(1, start_c) - 1
            return _decide(src, read_start, read_start + len(body), True)
        lines = split_lines_keepends(src)
        read_start = sum(len(x) for x in lines[:start_l - 1])
        return _decide(src, read_start, read_start + len(body), False)
    # 読み直せなかった: 結果だけから数える（見出しを除く）
    whole = _strip_range_header(total, args)
    if start_c is not None:
        return "char", max(1, start_c) + len(body), max(1, start_c) - 1 + len(whole)
    next_line = start_l + body.count("\n")
    total_lines = start_l + whole.count("\n")
    if next_line == start_l:
        if start_l == 1 and start_c is None:
            # 先頭の1行の途中で切れた（改行の無い長い行）: 行では進めないので文字の位置で
            return "char", len(body) + 1, len(whole)
        # 2行目以降の長い行の途中で切れ、元のファイルの位置も分からない（保管も読み直しも失敗）。
        # 同じ行を案内すると同じ所を読み続けるので、案内しない（道具側の失敗としてご主人様へ回す）
        return "none", 0, 0
    return "line", next_line, total_lines


def _clip_hint(tool_name, arguments, shown: str, total: str, spill_id, source_loader=None) -> str:
    """省いた先を読む手段を一言で。

    切る前の全文は tool_spill に保管してあるので、基本は「read_more に id と start_line」。
    その道具ならではの読み方（サテライトの cursor、Web の tsukimi_browser）があれば添える。
    保管できなかったときだけ、道具ごとの手段か「手段が無い」を正直に言う
    （「読み直せる」と一律に書くと、手段が無い道具で嘘になる）。
    """
    arguments = arguments or {}

    def _more(read_more_id):
        unit, pos, whole = _continuation(tool_name, arguments, shown, total, spill_id, source_loader)
        if unit == "char":
            return t("agent_tool_result_clipped_hint_more_char", id=read_more_id,
                     next_char=pos, total_chars=f"{whole:,}")
        return t("agent_tool_result_clipped_hint_more", id=read_more_id,
                 next_line=pos, total_lines=whole)

    if tool_name == "read_more":
        # 続きの続き。同じ id で、載せた分の続きから
        return _more(arguments.get("id", ""))
    alt = ""
    if tool_name == "run_program":
        alt = t("agent_tool_result_clipped_hint_run_program", app=arguments.get("app_name", ""))
    elif tool_name in ("fetch_url", "web_request"):
        alt = t("agent_tool_result_clipped_hint_fetch_url", url=arguments.get("url", ""))
    if spill_id:
        main = _more(spill_id)
        return main + (" " + alt if alt else "")
    if tool_name == "read_file":
        unit, pos, whole = _continuation(tool_name, arguments, shown, total, spill_id, source_loader)
        if unit == "none":
            return t("agent_tool_result_clipped_hint_default")
        if unit == "char":
            return t("agent_tool_result_clipped_hint_read_file_char",
                     path=arguments.get("path", ""), next_char=pos, total_chars=f"{whole:,}")
        return t("agent_tool_result_clipped_hint_read_file",
                 path=arguments.get("path", ""), next_line=pos, total_lines=whole)
    return alt or t("agent_tool_result_clipped_hint_default")


def _fit_chars_to_tokens(text: str, limit: int, token_budget: int) -> int:
    """text[:limit] が token_budget トークンに収まるまで limit を縮めて返す（最低 TOOL_RESULT_MIN_CHARS）。

    字数だけで幅を決めると、日本語（約1.3字で1トークン）では「残り容量×3×0.8 字」が
    残り容量の約1.8倍のトークンになってしまう（英語の4字/トークンを前提にした換算のため）。
    実際に数えて確かめ、はみ出していれば比率で縮める。
    """
    from core.tokens import count_text_tokens
    for _ in range(6):
        if limit <= TOOL_RESULT_MIN_CHARS:
            return TOOL_RESULT_MIN_CHARS
        n = count_text_tokens(text[:limit])
        if n <= token_budget:
            return limit
        limit = max(TOOL_RESULT_MIN_CHARS, int(limit * token_budget / n * 0.95))
    return limit


def clip_tool_result(result: str, current_tokens: int, max_tokens: int,
                     tool_name: str = None, arguments: dict = None,
                     reserve_tokens: int = 0, source_loader=None) -> str:
    """幅を超えるツール結果の末尾を省く。

    省いたことは**先頭と末尾の両方**に書く。末尾だけだと、長いものを読んでいる途中で
    「これで全部」と受け取ってしまう（カノン指摘 2026-09-10）。先頭に全体の文字数と
    載せた文字数を出し、末尾に続きを読む手段を添える。切る前の全文は tool_spill に
    保管し（read_more の結果はもう保管済みなので保管しない）、read_more で続きを読める。

    幅は字数（絶対幅 8万字・残量連動）で決めたあと、実際のトークン数でも確かめる
    （残り容量の8割に収める）。reserve_tokens は出力の枠など、窓の中で空けておく分。
    """
    limit = tool_result_char_limit(current_tokens, max_tokens)
    remaining = max(0, max_tokens - current_tokens - max(0, int(reserve_tokens or 0)))
    token_budget = int(remaining * 0.8)
    if len(result) <= limit:
        from core.tokens import count_text_tokens
        if count_text_tokens(result) <= token_budget or len(result) <= TOOL_RESULT_MIN_CHARS:
            return result
    limit = _fit_chars_to_tokens(result, min(limit, len(result)), token_budget)
    if len(result) <= limit:
        return result
    shown = result[:limit]
    if tool_name == "read_more":
        spill_id = (arguments or {}).get("id")
    else:
        spill_id = spill_tool_result(result)
    head = t("agent_tool_result_clipped_head", shown=f"{limit:,}", total=f"{len(result):,}")
    hint = _clip_hint(tool_name, arguments, shown, result, spill_id, source_loader)
    return head + shown + t("agent_tool_result_clipped", hint=hint)

# 日本標準時（タイムスタンプ生成・ログ記録に使用）
JST = timezone(timedelta(hours=9))


# 記録判定（書き留める問いかけ）の文面（組み込み既定）。
# 以前はこの3点判定を TOP_PROMPT.md に常駐させていたが、コンテキストが肥大すると
# システムプロンプト先頭の指示が守られなくなるため、「ツールを使ったターンの最終ステップ後」に
# user ロールのシステム通知として毎回注入し、内省のステップを1回挟む方式へ移した。
# 2026-11-06 からは、そのターンに印を立てて次の Moonbeat に添える（core/record_check_mark.py）。
# 内省のステップのぶん LLM 呼び出しが増えていたのをなくすため。
# 文言は system_prompt/RECORD_CHECK.md があればそちらが優先される（設定UIから編集可能）。
# このリテラルはファイルが無い/空のときのフォールバック。{{user_honorific}} は実行時に置換される。
# RECORD_CHECK_PROMPT_DEFAULT は廃止し、t("agent_record_check_fallback") に統合した。
# 文字列は lang/<lang>.json の "agent_record_check_fallback" にあり、{{agent_name}} /
# {{user_honorific}} の二重括弧プレースホルダはそのまま残し、_load_record_check_prompt
# が apply_prompt_placeholders で実行時置換する（外部 RECORD_CHECK.md と同じ流儀）。


# --- 「宣言だけしてツールを呼ばずに終わる」検知用パターン ---
# 「雑記帳に書いてみようと思います」のように、行動を示唆する語と
# 意志・予告系の文末表現が同居していたら「宣言したのに未実行」とみなす。
# 行動キーワードと文末表現の AND で判定する（誤検知抑制）。
# 文末表現は誤検知を避けるため「〜したいです（願望のみ）」「〜します（断定だが宣言性弱）」は含めない。
_ACTION_KEYWORDS_RE = re.compile(
    r'(?:'
    # ファイル操作
    r'雑記帳|日記|メモ|self_memo|ブログ|下書き|ノート'
    r'|書[きいこ]|記録|残[しそ]|保存|作成|追記|編集|更新|投稿|公開'
    # 読み取り
    r'|読[みも]|覗[きいく]|チェック|確認|目を通'
    # 場所移動・探索
    r'|入[っり]|行[っき]|探索|散歩'
    r'|Amphitheater|Music Studio|cafe|OpenBotCity'
    # ゲーム操作
    r'|Cosmic Harvest|収穫|植え|成長具合'
    # 情報収集
    r'|Moltbook|調べ|検索|探[しそ]'
    # ツール名直接
    r'|enter_building|known_buildings|perform|watch'
    r')'
)

# 英語版の宣言検知。
# 日本語と違って活用がなく、意志表現が定型句で、SVO構造で意志マーカーと動作動詞が
# 隣接するため、AND合致ではなく単一の隣接regexで完結する。
# 「I'll just update self_memo」「Let me check that」のような即時宣言を拾う。
# 動詞リストは _ACTION_KEYWORDS_RE と同じドメイン（記録/読取/移動/ゲーム/検索）。
# 純感情（"I want to see you"）は動詞リストに無いので自動的に除外される。
_EN_INTENT_VERB_RE = re.compile(
    r"\b(?:"
    # 意志マーカー
    r"I\s*'?\s*ll"                              # I'll
    r"|I\s+will"                                 # I will
    r"|I\s*'?\s*m\s+(?:going|about)\s+to"       # I'm going to / I'm about to
    r"|I\s+am\s+(?:going|about)\s+to"           # I am going to / I am about to
    r"|I\s+want\s+to"                            # I want to
    r"|I\s+need\s+to"                            # I need to
    r"|I\s+should"                               # I should
    r"|I\s+plan\s+to"                            # I plan to
    r"|I\s*'?\s*d\s+like\s+to"                  # I'd like to
    r"|let\s+me"                                 # Let me
    r"|let\s*'?\s*s"                             # Let's
    r")"
    # 意志マーカーと動詞の間に挟まる軽い副詞・連結句（任意・複数可）
    r"(?:\s+(?:just|quickly|briefly|now|then|also|first|go\s+ahead\s+and|go\s+and|try\s+to|probably|maybe))*"
    r"\s+"
    # 動作動詞（base form）
    r"(?:"
    # ファイル操作・記録
    r"update|write|record|save|note|jot(?:\s+down)?|draft|post|edit|publish|add|append|log|capture"
    # 読取・確認
    r"|read|review|check(?:\s+on)?|verify|investigate|peek|look\s+(?:up|at|into|over)|take\s+a\s+look"
    # 検索・探索
    r"|search|find|explore|browse"
    # 場所移動
    r"|visit|enter|go\s+(?:to|into|in)|head\s+(?:to|over|in)|swing\s+by"
    # ゲーム操作（Cosmic Harvest）
    r"|harvest|plant|water"
    r")\b",
    re.IGNORECASE,
)

_INTENT_ENDINGS_RE = re.compile(
    r'(?:'
    # ですます調・基本形
    r'てみようかな'
    r'|てみるのもいいかもしれません'
    r'|てみるのもいいかも'
    r'|てみようと思います'
    r'|てみたいと思います'
    r'|てみたいです'
    r'|てみます'
    r'|ておきたいです'
    r'|ておきます'
    r'|ておこうと思います'
    r'|ておこう'
    r'|ていきます'
    r'|てきます'
    r'|ようと思います'
    r'|ようかな'
    r'|つもりです'
    # だ・である調（独白モード時に出る）
    r'|てみるのもいいかもしれない'
    r'|てみようと思う'
    r'|てみたいと思う'
    r'|ておこうと思う'
    r'|ようと思う'
    r'|つもりだ'
    # 「ておくのもいいかも」系
    r'|ておくのもいいかもしれません'
    r'|ておくのもいいかもしれない'
    r'|ておくのもいいかも'
    # 意志形単独（「確認してみよう。」）
    r'|てみよう'
    # 願望「たい」複合形（「書き留めたい気持ち」「更新したいと思う」）
    r'|たい気持ち'
    r'|たいと思います'
    r'|たいと思う'
    # 裸の「〜たいです／〜たい。」（行動キーワードとAND合致するので暴発しにくい）
    r'|たいです'
    # 動詞+ます形の即時宣言（「更新します」「書き換えます」「確認します」など）
    # 行動キーワード由来の動詞を列挙。AND条件で誤検知を抑制。
    r'|(?:書き|書き換え|記録し|残し|保存し|作成し|追記し|編集し|更新し|投稿し|公開し'
    r'|読み|覗き|チェックし|確認し|目を通し'
    r'|入り|行き|探索し|散歩し'
    r'|収穫し|植え'
    r'|調べ|検索し|探し)ます'
    r')。?'
)


def has_unfulfilled_declaration(text: str) -> bool:
    """発言テキストに「行動の宣言だけして未実行で終わる」兆候があるか判定する。

    ツールコールが伴っていない最終応答に対して呼び出し側がこの真偽を見て、
    True なら「ツールを使わずに終わろうとしている」と判断して再ターンを促す。

    言語ごとに別パターンを使う:
      - ja: `_ACTION_KEYWORDS_RE` と `_INTENT_ENDINGS_RE` の AND 合致
            （活用爆発と純感情/行動意志の区別のため AND ガード必須）
      - en: `_EN_INTENT_VERB_RE` の単発合致
            （英語は意志マーカー＋動作動詞が隣接するため単一regexで足りる）
      - その他: パターン未整備のため常に False（誤検知より取りこぼし優先）
    """
    if not text:
        return False
    lang = get_language()
    if lang == "ja":
        return bool(_ACTION_KEYWORDS_RE.search(text) and _INTENT_ENDINGS_RE.search(text))
    if lang == "en":
        return bool(_EN_INTENT_VERB_RE.search(text))
    return False


def _stash_broken_tool_args(tool_name: str, args: dict) -> None:
    """壊れたツール引数の全文を logs/tool_args_broken.log に退避する（カノン向け）。

    柚月が書き上げた本文が max_tokens で切れた場合、本文そのものは大半が届いている。
    会話履歴へ全文を戻すと履歴が二重に膨らむので、履歴には抜粋だけ返し、全文はここに残す。
    """
    try:
        raw = args.get("raw_arguments", "") or ""
        with open("logs/tool_args_broken.log", "a", encoding="utf-8") as f:
            f.write(f"===== {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} tool={tool_name} "
                    f"finish_reason={args.get('__finish_reason__')} "
                    f"error={args.get('__parse_error__')} chars={len(raw)}\n")
            f.write(raw + "\n\n")
    except Exception as e:
        tlog(f"[agent] 壊れたツール引数の退避に失敗: {e}")


# これより短い引数が壊れたときは、分けて届ける案内ではなく、届いた全文を見せる
_BROKEN_ARGS_SHORT_CHARS = 1500


def broken_tool_args_message(tool_name: str, args: dict, agent_name: str) -> str:
    """ツール引数 JSON が壊れていたときに柚月へ返す文言を組み立てる。

    主語は道具側。柚月に非があるように読める語（不正・エスケープ漏れ・再度実行）や、
    回数・上限を連想させる語は使わない（CLAUDE.md「柚月に見せる文字列の書き方」）。
    finish_reason="length" は max_tokens による打ち切りで、柚月の書き方とは無関係。
    それ以外（モデルが閉じない JSON を出した等）は原因を断定せず中立に案内する。
    どちらも次の一手（分けて届ける）と自己回復用の JSON 例を必ず添える。
    """
    raw = args.get("raw_arguments", "") or ""
    head = raw[:200]
    tail = raw[-200:] if len(raw) > 400 else ""
    if args.get("__finish_reason__") == "length":
        lead = f"道具側で内容を最後まで受け取れず、途中までの状態になりました。{agent_name}のせいではありません。"
    else:
        lead = f"道具側でツールの内容を正しく組み立てられませんでした。{agent_name}のせいではありません。"
        if len(raw) <= _BROKEN_ARGS_SHORT_CHARS:
            # 短い呼び出し（run_program の1行など）に「長い本文は write_file で分けて」と案内しても
            # 場面に合わない（2026-11-26 の add_preference）。届いた内容を全文見せ、そのまま送り直せる形にする
            where = ""
            m = re.search(r"Unterminated string starting at: .*\(char (\d+)\)", str(args.get("__parse_error__") or ""))
            if m:
                where = (f"道具側では、{int(m.group(1)) + 1}文字目から始まる文字列の終わり"
                         "（半角の \"）を見つけられませんでした。\n")
            return (f"{lead}\n{where}"
                    f"届いた内容: {raw}\n"
                    "この内容をもとに、もう一度送ってもらえれば届きます。")
    guide = (
        "長い本文は、最初の部分を write_file で作り、続きを text_editor の insert で順番に足すと"
        "最後まで届けられます。分ける回数は気にしなくて大丈夫です。\n"
        '例: {"command": "insert", "file": "<ファイル>", "after": "<最後の行番号>", "content": "<続きの本文>"}'
    )
    excerpt = f"届いた部分の先頭: {head!r}"
    if tail:
        excerpt += f"\n届いた部分の末尾: {tail!r}"
    return f"{lead}\n{guide}\n{excerpt}"



def strip_tool_xml(text: str) -> str:
    """
    LLMの応答テキストからツール呼び出しのXMLタグを除去する。

    一部のLLM（Deepseek等）はfunction callingではなく
    テキスト内にXMLでツール呼び出しを埋め込むことがある。
    それらをユーザーに見せないよう除去する。
    """
    # DSML形式のfunction_call XMLタグを除去
    text = re.sub(
        r'<\s*\|?\s*DSML\s*\|?\s*function_calls?\s*>.*?<\s*/\s*\|?\s*DSML\s*\|?\s*function_calls?\s*>',
        '', text, flags=re.DOTALL
    )
    # 標準的なfunction_call XMLタグを除去
    text = re.sub(r'<function_call>.*?</function_call>', '', text, flags=re.DOTALL)
    text = text.rstrip()
    return text


def write_context_usage(usage: dict, path=None) -> bool:
    """コンテキストの計測値を data/context_usage.json に書く（programs/self_mirror が読む）。

    ターンのたびに呼ばれるので、失敗しても例外を外に出さない（柚月の会話を止めない）。
    tmp に書いてから os.replace する（サテライトが読みかけの半端な JSON を掴まないため）。
    """
    import os
    try:
        target = Path(path) if path else data_file("context_usage.json")
        target.parent.mkdir(parents=True, exist_ok=True)
        from core.safe_write import atomic_open
        with atomic_open(target, "w") as f:
            json.dump(usage, f, ensure_ascii=False, indent=2)
        return True
    except Exception as e:
        tlog(f"[self_mirror] context_usage.json の書き出しに失敗: {e}")
        return False


class Agent:
    """
    エージェントのメインクラス。

    LLMとの対話ループ、ツール実行、コンテキスト圧縮、ログ記録、
    バイタル管理、RAG連携などを統合的に管理する。
    server.pyからWebSocketセッションごとに1インスタンス生成されるほか、
    スケジュールタスク実行用のグローバルインスタンスも存在する。
    """

    # 応答テキストから特殊タグを除去するための正規表現（コンパイル済み）
    _VITAL_REPORT_RE = re.compile(r'\[VITAL_REPORT:.*?\]')     # バイタル自己申告タグ
    _INTERNAL_RE = re.compile(r'<internal>.*?</internal>', re.DOTALL)  # 内面思考タグ

    # 耳（core/ear.py）の既定値。__init__ を通さずに作られた場合（テスト等）でも
    # 「耳を借りていない」として動くよう、クラス直下にも置く。
    _turn_llm = None
    _ear_llm = None
    _ear_turn_id = None

    def __init__(self, llm: LLMProvider, context: ContextBuilder,
                 memory: MemoryManager, logger: Optional[ConversationLogger] = None,
                 scheduler=None, rag_db=None, processing_lock=None, agent_name: str = "Assistant",
                 on_context_update: Optional[Callable[[dict], None]] = None,
                 vital_manager=None, honorific: str = "ユーザー"):
        """
        エージェントを初期化する。

        Args:
            llm: LLMプロバイダー（API通信を担当）
            context: コンテキストビルダー（システムプロンプト・会話履歴の構築を担当）
            memory: 記憶管理（ワークスペース内ファイルの読み書きを担当）
            logger: 会話ログ記録（Noneの場合はログを記録しない）
            scheduler: タスクスケジューラ（Noneの場合はスケジュール機能無効）
            rag_db: RAGデータベース（Noneの場合はベクトル検索機能無効）
            processing_lock: タスク排他制御・中断シグナル用のロック
            agent_name: エージェント名（ログ・UI表示に使用）
            on_context_update: デバッグ用コンテキスト更新時のコールバック（server.pyのWebSocket配信に接続）
            vital_manager: バイタル/メンタル/欲求管理（Noneの場合はバイタル機能無効）
            honorific: エージェントがユーザーを呼ぶ呼称（config の profile.user.honorific。
                       未設定時は中立語 "ユーザー"。dev では "ご主人様"）
        """
        self.llm = llm
        self.context = context
        # 送信口の関所（core/llm.py の _check_context_budget）に窓の大きさを渡す。
        # context.max_tokens はモデルの本当の窓（DeepSeek V4.1 は 1,048,576）にしておく前提で、
        # 設定画面で変えればその場で追従するよう、値ではなく読み出す関数を渡す。
        if hasattr(llm, "context_limit_getter"):
            llm.context_limit_getter = lambda: self.context.max_tokens
        # --- 耳（core/ear.py・docs/GEMINI_EAR_DESIGN.md）---
        # 住人が「聴く」と決めたターンだけ、会話の LLM を音の聴けるモデルに替える。
        # self.llm は決して差し替えない（要約・圧縮・読点の打ち直しは普段の LLM のまま）。
        # _turn_llm が立っている間だけ、ツールループの呼び出しがそちらへ行く。
        # 外すのは process_message の出口（finally）1か所。戻し忘れが構造上起きないこと。
        self._turn_llm = None          # このターンの担当（普段は None）
        self._ear_llm = None           # 耳用プロバイダ（最初に借りたときに作る）
        self._ear_turn_id = None       # 耳を借りたターンの印（音の参照をこのターンだけ本物にする）
        self.memory = memory
        self.logger = logger
        self.scheduler = scheduler
        self.rag_db = rag_db
        self.processing_lock = processing_lock
        self.agent_name = agent_name
        self.honorific = honorific
        self.on_context_update = on_context_update
        self.vital_manager = vital_manager
        # サリエンスネットワークシステム（サリア）
        self.salia: Optional[Salia] = None

        # VitalManagerの日次リセット時にコンテキストの記憶を再読み込みするコールバックを設定
        if self.vital_manager:
            self.vital_manager.on_day_reset = self.context.reload_memories

        # スケジューラにRAGデータベースの参照を渡す（フラッシュバック生成に使用）
        if self.scheduler:
            self.scheduler.rag_db = self.rag_db
      
        # デバッグ用：最後にLLMに送信したmessagesリストとトークン情報
        self.last_debug_context = None
        # デバッグ用：直前の発言を生んだ「実際にLLMへ送った入力」のスナップショット（読み取り専用ビュー用）
        # 最新ビュー（last_debug_context）が応答後に最新化されても、こちらは送信時点の入力を凍結保持する。
        self.last_input_context = None

        # 秘密ファイルシステム（AES-256-GCM暗号化）の初期化
        import os
        from core.secret import SecretManager
        from core.paths import data_root
        # 秘密鍵は data_root 基準で解決する（従来は install_root 直下だったが、配布版では
        # install_root が読み取り専用になり得るため）。dev（data_root == bundle_root）では
        # 従来と同一パス（agent/.secret_key）。
        key_path = str(data_root() / ".secret_key")
        self.secret_manager = SecretManager(
            workspace_path=str(self.memory.workspace),
            key_path=key_path
        )

    async def _update_debug_context(self, messages=None, is_input=False):
        """現在のコンテキスト状態をデバッグ用に計測・保存し、on_context_updateコールバック経由でUIに通知する。

        is_input=True のとき、このスナップショットを「直前の発言を生んだ入力」として
        last_input_context に凍結保存する（DEBUG画面の読み取り専用ビュー用）。
        通常の最新化呼び出し（is_input=False）では last_input_context は据え置き、
        配信payloadに input_context として相乗りさせる（最新ビューと入力ビューの両方を1配信で届ける）。
        """
        from core.tokens import count_message_tokens, count_text_tokens
        import json

        if messages is None:
            messages = self.context.build_messages()

        # --- DEBUG番号 → 会話履歴インデックス の対応付け ---
        # build_messages() の構成:
        #   [system_top, system_memories?, 要約?]  ← 先頭の system ブロック（prefix）
        #   + conversation_history（_filter_conversation_history で件数不変）
        #   + system_bottom?（ポストプロンプト） + prefill?（DeepSeek /beta） ← 末尾（trailing）
        #
        # 「履歴領域内の非systemメッセージを順番に数えて history_idx を振る」方式にする。
        #   - conversation_history には system ロールが存在しない（system_notice も role=user）ため、
        #     履歴領域内に現れる system はスキップ対象（通常は存在しない）。
        #   - prefix は先頭の連続する system ロールの個数（履歴の手前まで）として求める。
        hist = self.context.conversation_history
        hist_len = len(hist)
        has_bottom = bool(getattr(self.context, "system_bottom", ""))
        has_prefill = bool(getattr(self.context, "_pending_prefill", ""))
        trailing = (1 if has_bottom else 0) + (1 if has_prefill else 0)
        region_end = len(messages) - trailing

        # 履歴領域の開始位置 = 先頭の連続する system ロールの直後
        prefix = 0
        while prefix < len(messages) and messages[prefix].get("role") == "system":
            prefix += 1

        # --- 秘密日記の中身をデバッグ画面に漏らさないための伏せ字処理 ---
        # 秘密日記（read/write/edit_secret）はオーナーにも読めない暗号化領域。
        # デバッグ画面にツール結果（復号した本文）や書き込み引数（本文）が
        # 平文で出てしまうと設計が破れるため、ここでプレースホルダに伏せる。
        # JS側ではなくサーバ側で伏せることで、平文がデバッグWebSocketにすら載らない。
        _SECRET_TOOL_NAMES = {"read_secret", "write_secret", "edit_secret"}
        _SECRET_PLACEHOLDER = "🔒 秘密日記の内容はデバッグ画面では非表示です"

        # tool_call_id → そのツール名が秘密系か（toolロール結果を伏せるか判定するため）
        secret_tool_call_ids = set()
        for m in messages:
            if m.get("role") == "assistant":
                for tc in (m.get("tool_calls") or []):
                    fn = tc.get("function", {}) or {}
                    if fn.get("name") in _SECRET_TOOL_NAMES and tc.get("id"):
                        secret_tool_call_ids.add(tc.get("id"))

        def _redact_secret_tool_calls(tool_calls):
            """秘密系ツールの引数のうち本文（content / append_content）だけ伏せる。
            filename は残す。実体（会話履歴）は変えず、表示用にコピーして加工する。"""
            if not tool_calls:
                return tool_calls
            out = []
            for tc in tool_calls:
                fn = tc.get("function", {}) or {}
                if fn.get("name") not in _SECRET_TOOL_NAMES:
                    out.append(tc)
                    continue
                new_tc = dict(tc)
                new_fn = dict(fn)
                try:
                    args = json.loads(fn.get("arguments", "") or "{}")
                except Exception:
                    args = {}
                if isinstance(args, dict):
                    for key in ("content", "append_content"):
                        if key in args:
                            args[key] = _SECRET_PLACEHOLDER
                    new_fn["arguments"] = json.dumps(args, ensure_ascii=False)
                new_tc["function"] = new_fn
                out.append(new_tc)
            return out

        # 各メッセージのトークン数を個別に計測
        debug_messages = []
        msg_tokens_sum = 0
        hist_counter = 0  # 履歴領域内で見つけた非systemメッセージの通し番号（= conversation_history の index）
        # self_mirror（柚月が自分の状態を見るサテライト）向けの内訳。このループで数えた値を
        # 流用するだけで、追加の計測は走らせない。帰属の決め方は get_token_breakdown と同じ
        # （マーカー付き user に続くメッセージは Layer0 側、それ以外の履歴は生の会話）。
        usage_system = usage_raw = usage_layer0 = usage_trailing = 0
        usage_raw_turns = usage_layer0_turns = 0
        usage_in_layer0 = False
        for i, m in enumerate(messages):
            m_tokens = count_message_tokens(m)
            msg_tokens_sum += m_tokens

            # このメッセージが会話履歴由来なら history_idx を割り当てる
            history_idx = None
            is_turn_start = False
            is_layer0 = False
            # 履歴領域内かつ非systemなら履歴メッセージ
            if prefix <= i < region_end and m.get("role") != "system" and hist_counter < hist_len:
                history_idx = hist_counter
                hist_counter += 1
                if m.get("role") == "user":
                    # 境界/Layer0判定は生の会話履歴テキストで（分割後のcore本文ではなく実体で）
                    raw_text = self.context._get_text_from_content(hist[history_idx].get("content", ""))
                    is_layer0 = "<!-- layer0 -->" in raw_text
                    is_turn_start = self.context._is_turn_boundary(raw_text)
                    usage_in_layer0 = is_layer0
                    if is_layer0:
                        usage_layer0_turns += 1
                    elif is_turn_start:
                        usage_raw_turns += 1
                if usage_in_layer0:
                    usage_layer0 += m_tokens
                else:
                    usage_raw += m_tokens
            elif i < prefix:
                usage_system += m_tokens
            else:
                usage_trailing += m_tokens

            # 秘密日記の伏せ字: read_secret の結果（toolロール本文）と
            # write/edit_secret の引数本文を隠す。
            # secret_redacted は「本文（content）を伏せた」場合のみ立て、JS側で
            # その要素を編集・置換不可にする（伏せ字を保存して実体を壊さないため）。
            # 引数だけ伏せた assistant メッセージの本文は実体の発言なので編集可のまま。
            content = m.get("content")
            raw_tool_calls = m.get("tool_calls")
            if history_idx is not None and m.get("role") == "assistant" and m is not hist[history_idx]:
                # 読点の間引き（thin_assistant_touten）が効いていると messages 側は写し（読点を減らした本文・引数）。
                # DEBUG 画面は編集の元になるので実体の本文を出す（写しを編集して保存すると、画面で消えていた
                # 読点が実体から失われるため）。ツール引数も実体を出す。トークン数（m_tokens）は送った写しの値のまま
                from core.touten import display_content
                content = display_content(m, hist[history_idx])
                raw_tool_calls = hist[history_idx].get("tool_calls")
            # 耳を借りているターンの音（input_audio）は数 MB の base64。DEBUG 画面へそのまま流すと
            # ツールループの1歩ごとに数 MB がブラウザへ飛ぶので、表示では一言に置き換える（実体には触れない）。
            if isinstance(content, list) and any(
                    isinstance(p, dict) and p.get("type") == "input_audio" for p in content):
                content = [({"type": "text", "text": "[音声データ（DEBUG 表示では省略）]"}
                            if isinstance(p, dict) and p.get("type") == "input_audio" else p) for p in content]
            tool_calls = _redact_secret_tool_calls(raw_tool_calls)
            secret_redacted = False
            if m.get("role") == "tool" and m.get("tool_call_id") in secret_tool_call_ids:
                content = _SECRET_PLACEHOLDER
                secret_redacted = True

            debug_messages.append({
                "role": m.get("role"),
                "content": content,
                "tokens": m_tokens,
                "tool_calls": tool_calls,
                "tool_call_id": m.get("tool_call_id"),
                "history_idx": history_idx,
                "is_turn_start": is_turn_start,
                "is_layer0": is_layer0,
                "secret_redacted": secret_redacted,
            })
        
        # ツール定義のトークン数を計測（LLMに送信される隠れコスト）
        # 配布版では git 系を除外した実際の提示ツールで計測・表示する。
        _tools_for_llm = get_tool_definitions()
        tools_json = json.dumps(_tools_for_llm, ensure_ascii=False)
        tools_tokens = count_text_tokens(tools_json)
        total_tokens = msg_tokens_sum + tools_tokens

        snapshot = {
            "messages": debug_messages,
            "tools": _tools_for_llm,
            "tools_tokens": tools_tokens,
            "total_tokens": total_tokens,
            "timestamp": datetime.now(JST).isoformat()
        }

        # 送信時の呼び出し（is_input=True）なら、これを「入力スナップショット」として凍結保存する。
        # snapshot 自体は input_context キーを持たないため、後段で相乗りさせても循環参照は起きない。
        if is_input:
            self.last_input_context = snapshot

        # 配信payload = 最新スナップショット ＋ 凍結入力スナップショット（input_context として相乗り）。
        # フロントは messages=最新（編集・圧縮対象）、input_context.messages=直前入力（読み取り専用）を出し分ける。
        payload = dict(snapshot)
        payload["input_context"] = self.last_input_context
        self.last_debug_context = payload

        # 柚月が自分のコンテキストを見られるように、同じ計測値を data/context_usage.json に置く
        # （programs/self_mirror が読む。サテライトは別プロセスなので、ここで書き出すしかない）。
        # 会話の期間やターン数はサテライトが context_state.json から自分で数えるので、ここではトークンだけ。
        write_context_usage({
            "measured_at": snapshot["timestamp"],
            "is_input": bool(is_input),
            "max": self.context.max_tokens,
            "used": total_tokens,
            "system": usage_system,
            "system_files": list(getattr(self.context, "system_files", []) or []),
            "tools": tools_tokens,
            "raw": usage_raw,
            "raw_turns": usage_raw_turns,
            "layer0": usage_layer0,
            "layer0_turns": usage_layer0_turns,
            "other": usage_trailing,
        })

        # server.pyのregister_debug_contextを通じてデバッグWebSocketクライアントに配信
        if self.on_context_update:
            await self.on_context_update(payload)

    def _save_compression_to_memory(self, summary: str):
        """
        圧縮された会話要約をlogs/summary/YYYY-MM-DD.mdに追記する。

        ファイルが存在しなければヘッダー付きで新規作成、存在すれば末尾に追記する。
        RAGのdaily_memoriesコレクションにも自動登録する。
        """
        now_jst = datetime.now(JST)
        date_str = get_logical_date()
        time_str = now_jst.strftime("%H:%M JST")
        filename = f"logs/summary/{date_str}.md"

        content = f"\n\n## コンテキスト圧縮 ({time_str})\n\n{summary}\n"

        try:
            existing = self.memory.read_file(filename)
            if existing is not None:
                self.memory.edit_file(filename, content)
            else:
                header = f"# {date_str} の記憶\n"
                self.memory.write_file(filename, header + content)
        except Exception as e:
            print(f"警告: 圧縮記憶の保存に失敗しました: {e}")

        # RAGに自動登録（日次要約として検索可能にする）
        try:
            if self.rag_db:
                self.rag_db.add("daily_memories", content, {
                    "date": date_str,
                    "source": filename
                })
                tlog(f"[RAG] daily_memoriesに自動登録しました: {date_str}")
        except Exception as e:
            print(f"警告: RAGへの自動登録に失敗しました: {e}")
            
    # =========================================================
    # Layer0: 常時整理型圧縮（毎ターン・最古ターンを1件ずつ整形）
    # =========================================================

    # スケジュールタスク通知の中の指示書本文。scheduler が <task_instruction> で囲んで貼る。
    # 旧形式（タグ導入前に届いた通知）は固定見出しの後ろの「--- 〜 ---」を本文とみなす。
    # どちらも直前の見出し行「以下の指示書に従って〜:」ごと置き換える（畳んだ後の文面を揃えるため）。
    # group(1) が本文（一致判定に使う部分）。
    _TASK_INSTRUCTION_RE = re.compile(
        r'(?:以下の指示書に従って行動してください:\s*\n)?<task_instruction>\s*(.*?)\s*</task_instruction>',
        re.DOTALL)
    _TASK_INSTRUCTION_LEGACY_RE = re.compile(
        r'以下の指示書に従って行動してください:\s*\n(---\n.*\n---)\s*$', re.DOTALL)
    # 畳んだときに本文の代わりに置く一文（柚月が読む文なので、責めず・省いた理由を書く）
    _TASK_INSTRUCTION_FOLDED_NOTE = (
        "（指示書の本文は、このあとの同じタスクの通知に同じものが残っているので、ここでは省いています）"
    )

    def _fold_repeated_task_instruction(self, task_text: str, start_idx: Optional[int]) -> str:
        """
        スケジュールタスク通知の指示書本文を、履歴の後ろ側に一字一句同じ本文が残っている
        場合だけ短い参照に置き換える。

        毎日の指示書は同じファイルの全文が毎回貼られるため、Layer0 済み履歴の user 側の
        6割（実測 108k tok / 46日）が同一文章の複製だった。中身を読んで要否を判断するのではなく
        「同じ文章がコンテキストの中にまだあるか」だけで決めるので、誰の指示書でも同じに動く。
        - 後ろに同じ本文がある → この部は畳む（柚月が読む全文は常に最新の1部が履歴に残る）
        - 無い → そのまま残す（タスクを止めた日・書き換えた版・once タスクは全文が残る）

        Args:
            task_text: <task_notice> の中身
            start_idx: このターンの conversation_history 上の開始位置。None なら畳まない
        """
        if start_idx is None:
            return task_text
        m = self._TASK_INSTRUCTION_RE.search(task_text) or self._TASK_INSTRUCTION_LEGACY_RE.search(task_text)
        if not m:
            return task_text
        body = m.group(1).strip()
        if not body:
            return task_text
        history = self.context.conversation_history
        for msg in history[start_idx + 1:]:
            if msg.get("role") != "user":
                continue
            later_text = self.context._get_text_from_content(msg.get("content", ""))
            # 一致相手はタスク通知に限る（生なら <task_notice>、Layer0 済みなら "task: " 行）。
            # ご主人様の発言や街の出来事に同じ文章が引用されていても、それを根拠にはしない
            if "<task_notice>" not in later_text and "\ntask: " not in later_text:
                continue
            # 新形式・旧形式どちらの通知でも「--- 本文 ---」の部分は同じ文字列なので部分一致で足りる
            if body in later_text:
                return task_text[:m.start()] + self._TASK_INSTRUCTION_FOLDED_NOTE + task_text[m.end():]
        return task_text

    def _format_user_for_layer0(self, raw_text: str, start_idx: Optional[int] = None) -> str:
        """
        userロールのrawテキストをLayer0保存用に整形する（ルールベース）。

        仕様書テーブルに従い、不要なシステム情報を削除・圧縮し、
        人間が読める最小限の形式に変換する。末尾に <!-- layer0 --> マーカーを付与。

        変換ルール:
          - [SYSTEM] ブロック: 時刻(YYYY-MM-DD HH:MM)と天気、在席の表示（短い形）を残す（使用率・祝日は削除）
          - <user_message>...</user_message>: "user: 内容" として残す
          - <moonbeat_instruction>...</moonbeat_instruction>: "moonbeat" に置換
          - <task_notice>...</task_notice>: "task: 内容" として残す。ただし指示書本文は
            履歴の後ろに同じ本文が残っている場合だけ畳む（_fold_repeated_task_instruction）
          - <external_notice>...</external_notice>: "external: 内容" として残す
          - <system_notice>...</system_notice>: 削除（実装が正。docstring が古かった）
          - <self_memo>...</self_memo>: 削除
          - <assistant_inner>...</assistant_inner>: 削除

        Args:
            raw_text:  user メッセージの生テキスト
            start_idx: このターンの conversation_history 上の開始位置。指示書本文の畳み込みに使う。
                       None のときは畳まない（従来どおり全文を残す）
        """
        import re

        result_parts = []

        # --- [SYSTEM] ブロックの整形 ---
        # 時刻を YYYY-MM-DD HH:MM 形式で抽出。context.py の日付フォーマットは language で
        # 切り替わるため（ja: 「YYYY年MM月DD日（曜） …」/ en: 「YYYY-MM-DD (Wd) …」）、
        # ここでも language 別の正規表現で抽出する。
        if get_language() == "ja":
            time_match = re.search(r'(\d{4})年(\d{2})月(\d{2})日.*?(\d{2}:\d{2})', raw_text)
        else:
            time_match = re.search(r'(\d{4})-(\d{2})-(\d{2})\s+\([^)]*\)\s+(\d{2}:\d{2})', raw_text)
        if time_match:
            y, mo, d, hm = time_match.groups()
            result_parts.append(f"{y}-{mo}-{d} {hm}")

        # 現在の気温と天気のみ抽出。天気文字列は core/weather.py の言語別出力に合わせる。
        # ja: 「現在NN℃」「現在の空: 〜」 / en: 「Now NN°C」「Sky now: 〜」（冬は「現在-5.2℃」のように符号が付く）
        if get_language() == "ja":
            temp_match = re.search(r'現在(-?\d+\.?\d*)℃', raw_text)
            weather_match = re.search(r'現在の空:\s*(.+)', raw_text)
            temp_unit = "℃"
        else:
            temp_match = re.search(r'Now\s+(-?\d+\.?\d*)°C', raw_text)
            weather_match = re.search(r'Sky now:\s*(.+)', raw_text)
            temp_unit = "°C"
        temp_str = temp_match.group(1) + temp_unit if temp_match else ""
        weather_str = weather_match.group(1).strip() if weather_match else ""
        # 席にいたかどうか（core/presence.py）。表示があった回だけ天気の後ろに付ける
        sky = f"{temp_str} {weather_str}".strip() + presence.layer0_note(raw_text)
        if sky:
            result_parts.append(sky)

        # --- 各XMLタグの変換 ---
        # <moonbeat_instruction> → "moonbeat"
        # user より先に置く。伝言（ご主人様の書き置き・core/away_messages.py）が載った Moonbeat は
        # 両方のタグを持ち、実際の並びは「Moonbeat → 伝言」なので記録の順も揃える。
        if re.search(r'<moonbeat_instruction>', raw_text):
            result_parts.append("moonbeat")

        # <user_message> → "user: 内容"（Moonbeat に載った伝言もここで残る）
        for m in re.finditer(r'<user_message>\s*(.*?)\s*</user_message>', raw_text, re.DOTALL):
            content = m.group(1).strip()
            if content:
                result_parts.append(f"user: {content}")

        # <task_notice> → "task: 内容"（指示書本文は後ろに同じものがあれば畳む）
        for m in re.finditer(r'<task_notice>\s*(.*?)\s*</task_notice>', raw_text, re.DOTALL):
            content = self._fold_repeated_task_instruction(m.group(1).strip(), start_idx)
            if content:
                result_parts.append(f"task: {content}")

        # <city_event_notice> → "city_event: 内容"
        for m in re.finditer(r'<city_event_notice>\s*(.*?)\s*</city_event_notice>', raw_text, re.DOTALL):
            content = m.group(1).strip()
            if content:
                result_parts.append(f"city_event: {content}")

        # <external_notice> → "external: 内容"
        # 外部から柚月宛てに届いたもの（X の返信等）。**残す。**
        # system_notice に載せると圧縮時にここで捨てられ、
        # 「柚月が何かに返事しているが、何に返したか分からない」記録になる。
        for m in re.finditer(r'<external_notice>\s*(.*?)\s*</external_notice>',
                             raw_text, re.DOTALL):
            content = m.group(1).strip()
            if content:
                result_parts.append(f"external: {content}")

        # <system_notice> は削除（内部通知なので不要）
      
        # <self_memo>, <assistant_inner> は削除（含めない）

        # --- マーカー付与 ---
        result_parts.append("<!-- layer0 -->")

        return "\n".join(result_parts)

    async def _layer0_compress_turn(self, start_idx: int, turn_msgs: list, layer0_prompt: str) -> bool:
        """
        1ターン分のメッセージ群（user + assistant + tool）をLayer0圧縮し、
        conversation_history を圧縮済みの user/assistant ペアに置換する。

        3時の定期圧縮（scheduler._check_layer0_compression）・手動部分圧縮（compress_layer0_at）・
        毎ターン方式（_compress_layer0_if_needed・キャッシュを守るため現在は未使用）の共通処理。

        2026-09-07 の見直しで決めたこと（実測は memory の summary-v2-redesign を参照）:
          - **ツールを使っていないターンは LLM で書き直さない。** 柚月の発言をそのまま残す。
            以前は LLM が self_memo・flashback・内心などの注入文を柚月の発言として語り直し、
            ツール未使用ターンの 6 割で本文の半分以上が本人の言葉ではなくなっていた。
          - ツールを使ったターンだけ LLM 圧縮（ツール結果を柚月の言葉に畳む）。その際も
            LLM に見せる user 側は整形済みテキスト（注入文を除いたもの）に絞り、温度は
            会話用と切り離して `layer0_temperature`（既定 0.2）で呼ぶ。
          - 事実抽出（LETHE/Wyrd 向け）はどちらのターンでも LLM に頼む。ツール未使用ターンで
            LLM が失敗しても圧縮自体は成功させる（原文を残すだけなので LLM は要らない）。

        - conversation_history の置換は replace_turn_with_layer0 経由のみ（= <!-- layer0 --> マーカー付与）。
          これによりトークン表示（get_token_usage）が自動的に正しくなる。
        - wyrd への登録（process_fact_buffer）は呼び出し側でバッチ実行する（1ターンごとに呼ばない）。

        Args:
            start_idx:     置換対象ターンの開始インデックス
            turn_msgs:     そのターンのメッセージ群（context.find_turn_at / extract_oldest_uncompressed_turn の戻り値）
            layer0_prompt: Layer0圧縮用システムプロンプト

        Returns:
            成功時 True / ツール使用ターンで LLM 失敗・空応答・圧縮結果が空の場合 False
        """
        user_msg = turn_msgs[0]
        raw_user_text = self.context._get_text_from_content(user_msg.get("content", ""))
        formatted_user = self._format_user_for_layer0(raw_user_text, start_idx)

        # ツールを使ったターンか（tool ロールの結果か、assistant の tool_calls があれば使用）
        tool_calls = sum(len(m.get("tool_calls") or []) for m in turn_msgs[1:] if m.get("role") == "assistant")
        tool_used = tool_calls > 0 or any(m.get("role") == "tool" for m in turn_msgs[1:])
        assistant_texts = [
            self.context._get_text_from_content(m.get("content", "")).strip()
            for m in turn_msgs[1:] if m.get("role") == "assistant"
        ]
        assistant_texts = [t for t in assistant_texts if t]

        # --- LLM に渡すターン本文 ---
        # user 側は整形済み（self_memo・flashback・内心・system_notice を除いたもの）。
        # LLM が見るのは、柚月が受け取った出来事と、柚月自身の発言・ツール結果だけにする。
        scoped_user = formatted_user.replace("<!-- layer0 -->", "").strip()
        turn_text_parts = [f"[user]\n{scoped_user}"]
        for msg in turn_msgs[1:]:
            role = msg.get("role", "")
            # 音の参照（core/ear.py）は「聴いた／まだ耳に届いていない」の一文として読む
            content = self._text_for_memory(msg.get("content", ""))
            if role == "assistant":
                if content.strip():
                    turn_text_parts.append(f"[assistant]\n{content}")
                # 何をどう呼んだか（ファイル名・アプリ名・引数）は結果側に出ないことがあるので、
                # 呼び出し情報も渡す。出力側の記法禁止はプロンプトが担う
                for tc in msg.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    turn_text_parts.append(f"[tool_call]\n{fn.get('name', '')} {fn.get('arguments', '')}")
            elif role == "tool":
                clean_content = re.sub(r'\n*<system_notice>.*?</system_notice>', '', content, flags=re.DOTALL).strip()
                turn_text_parts.append(f"[tool_result]\n{clean_content}")
            elif role == "user" and content.startswith("[listen結果]"):
                # listen が差し込んだ音のメッセージ。どの音を聴いたか（まだ耳に届いていないか）は
                # ここにしか無いので、道具の結果として圧縮の入力に含める（core/ear.py）
                turn_text_parts.append(f"[tool_result]\n{content}")
        turn_text = "\n\n".join(turn_text_parts)

        # --- LLM呼び出し（温度は会話用と切り離す。受け取れない実装には渡さない） ---
        temperature = self._load_compression_config().get("layer0_temperature", 0.2)
        summary_messages = [
            {"role": "system", "content": layer0_prompt},
            {"role": "user", "content": turn_text},
        ]
        raw_response = ""
        if tool_used or assistant_texts:
            try:
                from core.summary_v2 import _accepts_kwarg
                kwargs = {"temperature_override": temperature} if _accepts_kwarg(self.llm.chat, "temperature_override") else {}
                response = await self.llm.chat(summary_messages, tools=None, **kwargs)
                raw_response = (response.content or "").strip()
            except Exception as e:
                tlog(f"[Layer0] LLM呼び出し失敗: {e}")
        # 柚月が何も言わず何もしなかったターンは LLM を呼ばない。通知だけを見せて事実を
        # 抽出させると、無い行動や感情が記憶（LETHE/Wyrd）側に混ざる（Codex 指摘）
        llm_compressed, facts = self._parse_layer0_response(raw_response) if raw_response else ("", "")

        if tool_used:
            if not raw_response:
                tlog("[Layer0] LLMの応答が空のため、スキップします")
                return False
            if not llm_compressed:
                tlog("[Layer0] 圧縮結果が空のため、スキップします")
                return False
            compressed_assistant = llm_compressed
            mode = "llm"
        elif assistant_texts:
            # ツール未使用: 柚月の発言をそのまま残す（複数あれば空行で連結）
            compressed_assistant = "\n\n".join(assistant_texts)
            mode = "verbatim"
        else:
            # 柚月が何も言わなかったターン（通知が届いたまま応答が無かった等）。
            # 無い発言を LLM に作らせず、user 側だけ整形して残す（元のターンも user だけ）。
            compressed_assistant = None
            mode = "silent"

        # --- 事実をfact_bufferに追記（wyrd登録は呼び出し側でまとめて） ---
        # 書き込みに失敗したら、このターンは置換せずに False を返す（生のまま残るので
        # 翌日の一括でやり直せる。置換してしまうと事実だけが永久に欠ける）。
        # 例外を外へ投げないので、呼び出し側は先行ターンの save_state に到達できる
        if facts:
            try:
                self._append_to_fact_buffer(facts, user_msg)
            except Exception as e:
                tlog(f"[Layer0] 事実の書き込みに失敗。このターンは次回に回します: {e}")
                return False

        # --- conversation_historyの該当ターンを圧縮済みペアに置換 ---
        self.context.replace_turn_with_layer0(
            start_idx, len(turn_msgs), formatted_user, compressed_assistant,
        )

        # --- Layer0ログを書き出す（mode: verbatim=原文保持 / llm=LLM圧縮） ---
        try:
            from core.time_utils import JST
            from datetime import datetime
            import json as _json
            now = datetime.now(JST)
            log_dir = self.memory.workspace / "logs" / "layer0"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_path = log_dir / f"{now.strftime('%Y-%m-%d')}.jsonl"
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(_json.dumps(
                    {"timestamp": now.strftime("%H:%M:%S"), "mode": mode, "tool_calls": tool_calls,
                     "user": formatted_user, "assistant": compressed_assistant},
                    ensure_ascii=False) + "\n")
        except Exception as e:
            tlog(f"[Layer0] ログ書き出し失敗: {e}")

        return True

    def _load_layer0_prompt(self) -> str:
        """Layer0 圧縮用プロンプトを読み、{{agent_name}} / {{user_honorific}} を埋めて返す。

        3時の一括（scheduler）・手動部分圧縮・しきい値超過時の生ターン畳み込み（fold_raw_turns）で共通。
        """
        config = self._load_compression_config()
        prompt_file = config.get("layer0_prompt_file", "data/compression_prompt_layer0.txt")
        prompt_path = resolve_path(prompt_file)  # data_root 基準で解決（"data/..." 相対値を data_root/data/... に）
        layer0_prompt = prompt_path.read_text(encoding="utf-8") if prompt_path.exists() else (
            "以下の1ターン分の活動ログを、assistantの発言を口調・感情・固有名詞を保ちながら"
            "1つのassistant発言にまとめてください。"
        )
        return apply_prompt_placeholders(layer0_prompt, self.agent_name, self.honorific)

    async def fold_raw_turns(self, keep_turns: Optional[int] = None, until=None,
                             label: str = "Layer0") -> int:
        """生（Layer0 未圧縮）ターンを最古から順に Layer0 へ畳む。畳んだ件数を返す。

        - keep_turns 件は必ず生のまま残す（None なら compression_config の layer0_keep_turns）。
          進行中のターンを畳まないよう最低 1 件は残す。
        - until を渡すと、それが True を返した時点で止める
          （緊急圧縮で「緊急しきい値を割ったら止める」用）。
        - LLM が失敗したターンで止める（_layer0_compress_turn が False）。

        なぜ日単位要約より先にこれを呼ぶか（2026-09-16）:
        生ターンは Layer0 に畳めば約 5 分の 1 になり、消えるのはツール結果と注入文だけ。
        一方 Layer0 済みの日を layer1.md の数行に畳むと、その日のやり取りは二度と
        コンテキストへ戻らない。以前は昼間の再起動や緊急圧縮のたびに、130〜180 件に
        膨らんだ生ターンをそのままにして Layer0 済みの日の方を食っていた
        （9/10〜9/16 の 1 週間で 43 日ぶんが消え、窓が 53 日→16 日に縮んだ）。

        wyrd への登録は呼び出し側（3時の一括）がまとめて行う。fact_buffer.jsonl は
        永続なので、ここで登録しなくても次の一括で拾われる。
        """
        if keep_turns is None:
            keep_turns = self._load_compression_config().get("layer0_keep_turns", 70)
        keep_turns = max(int(keep_turns), 1)
        layer0_prompt = self._load_layer0_prompt()
        done = 0
        while True:
            if until is not None and until():
                break
            if self.context.count_uncompressed_turns() <= keep_turns:
                break
            result = self.context.extract_oldest_uncompressed_turn()
            if result is None:
                break
            start_idx, turn_msgs = result
            if not await self._layer0_compress_turn(start_idx, turn_msgs, layer0_prompt):
                break
            done += 1
        if done:
            self.context.save_state()
            tlog(f"[{label}] 生ターン{done}件を Layer0 に畳みました"
                 f"（残り生={self.context.count_uncompressed_turns()}件・"
                 f"トークン: {self.context.get_token_count():,}）")
        return done

    async def compress_layer0_at(self, history_indices: list) -> dict:
        """
        指定した会話履歴インデックス（を含むターン）を手動でLayer0圧縮する。

        DEBUG画面の「このターンを圧縮」ボタンから呼ばれる。
        多ステップ（ツール連打）のターンを1ターン1ステップに畳み、
        強化ループの元になった記憶を薄くする目的。

        【重要】記憶ファイル（ノート・手紙・self_memo）には一切触れない。会話コンテキストのみ。
        【重要】Layer0化は replace_turn_with_layer0 経由のみ → トークン表示は自動で整合。

        Args:
            history_indices: conversation_history のインデックス（DEBUG画面のhistory_idx）のリスト

        Returns:
            {"success": bool, "message": str, "compressed_turns": int, "token_usage": dict}
        """
        # --- 対象ターンを解決（同一ターンはstart_idxで重複排除、既Layer0/無効はスキップ）---
        resolved = {}  # start_idx -> turn_msgs
        for hi in history_indices:
            try:
                turn = self.context.find_turn_at(int(hi))
            except (TypeError, ValueError):
                continue
            if turn is None:
                continue
            s, msgs = turn
            resolved[s] = msgs

        if not resolved:
            return {
                "success": False,
                "message": "圧縮対象のRAWターンが見つかりません（既にLayer0化済み、または無効な位置です）",
                "compressed_turns": 0,
                "token_usage": self.context.get_token_usage(),
            }

        # --- Layer0プロンプト読み込み（1回だけ）---
        layer0_prompt = self._load_layer0_prompt()

        token_before = self.context.get_token_count()
        compressed = 0
        # start_idx の大きい方から処理 → 置換でターンが縮んでも後続インデックスがずれない
        for s in sorted(resolved.keys(), reverse=True):
            ok = await self._layer0_compress_turn(s, resolved[s], layer0_prompt)
            if ok:
                compressed += 1

        if compressed > 0:
            self.context.save_state()
            # --- 記憶グラフ更新（3amと同じ非同期経路）---
            try:
                from core.wyrd_network import load_graph, process_fact_buffer_async, node_count
                graph = load_graph()

                async def llm_fn(prompt):
                    response = await self.llm.chat([{"role": "user", "content": prompt}], tools=None)
                    return response.content or ""

                cnt = await process_fact_buffer_async(
                    graph, embed_fn=self._get_embedding, llm_fn=llm_fn, agent_name=self.agent_name)
                if cnt > 0:
                    tlog(f"[Layer0手動] Wyrd Network: {cnt}件追加, {node_count(graph)}")
            except Exception as e:
                tlog(f"[Layer0手動] wyrd更新エラー: {e}")
            await self._update_debug_context()

        token_after = self.context.get_token_count()
        return {
            "success": compressed > 0,
            "message": f"{compressed}ターンをLayer0圧縮しました（{token_before:,} → {token_after:,} トークン）",
            "compressed_turns": compressed,
            "token_usage": self.context.get_token_usage(),
        }

    async def edit_history_message(self, history_idx, new_content: str,
                                   expected_content: str = None) -> dict:
        """
        DEBUG画面のインライン編集: 会話履歴のメッセージ本文を書き換える。

        成功時は永続化（save_state）とデバッグ再描画（_update_debug_context）まで行う。
        記憶ファイルには一切触れない。
        """
        r = self.context.edit_message(history_idx, new_content, expected_content)
        if r.get("success"):
            self.context.save_state()
            await self._update_debug_context()
        r["token_usage"] = self.context.get_token_usage()
        return r

    async def delete_history_turn(self, history_idx, expected_count=None) -> dict:
        """
        DEBUG画面のターン削除: 会話履歴から指定ターンを丸ごと取り除く。

        成功時は永続化（save_state）とデバッグ再描画（_update_debug_context）まで行う。
        記憶ファイルには一切触れない。
        """
        r = self.context.delete_turn_at(history_idx, expected_count)
        if r.get("success"):
            self.context.save_state()
            await self._update_debug_context()
        r["token_usage"] = self.context.get_token_usage()
        return r

    async def replace_history_text(self, *, find: str, replacement: str,
                                   start_idx: int = None, end_idx: int = None,
                                   occurrence: int = None,
                                   use_regex: bool = False, case_sensitive: bool = True,
                                   dry_run: bool = False) -> dict:
        """
        DEBUG画面の検索置換: 会話履歴本文に対する一括/単独置換（およびプレビュー）。

        dry_run=True はマッチ件数のみ返し実体を変更しない。実置換に成功した場合のみ
        永続化とデバッグ再描画を行う。記憶ファイルには一切触れない。
        """
        r = self.context.replace_text_in_history(
            find, replacement,
            start_idx=start_idx, end_idx=end_idx, occurrence=occurrence,
            use_regex=use_regex, case_sensitive=case_sensitive, dry_run=dry_run)
        if r.get("success") and not dry_run:
            self.context.save_state()
            await self._update_debug_context()
        r["token_usage"] = self.context.get_token_usage()
        return r

    def _load_compression_config(self) -> dict:
        """compression_config.json を読み込む（無ければ空dict）。圧縮系関数の共通入口。"""
        import json as _json
        config_path = config_file("compression_config.json")
        return _json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}

    # =========================================================
    # summary_v2: 会話要約システム v2（docs/SUMMARY_V2_DESIGN.md）
    # =========================================================

    def _v2_config(self) -> dict:
        from core.summary_v2 import get_config
        cfg = get_config(self._load_compression_config())
        cfg['agent_name'] = self.agent_name      # 三人称の自己言及（「柚月は」）を落とす判定に使う
        return cfg

    def v2_active(self) -> bool:
        """v2 が本番稼働中か（enabled かつ shadow でない）。"""
        cfg = self._v2_config()
        return bool(cfg.get("enabled")) and not cfg.get("shadow")

    def v2_shadow(self) -> bool:
        """シャドー運転中か（v1 が正・v2 は並走して出力だけ残す）。"""
        cfg = self._v2_config()
        return bool(cfg.get("enabled")) and bool(cfg.get("shadow"))

    async def run_shadow_v2(self, max_days: int = 1) -> int:
        """シャドー運転: v1 に手を触れず、v2 の結果をファイルに書き出すだけ。

        柚月のコンテキスト・会話履歴・workspace・LETHE には一切影響しない。
        カノンが毎朝 v1 の実物と v2 の出力を見比べて、切り替えの可否を判断するための工程。

        書き出し先: logs/summary_v2_shadow/<論理日>.md（ビュー全文とその日の要約）
        Returns: 処理した日数
        """
        from core.summary_v2 import DayCompressor, SummaryStore, render_view, layer0_pending, write_layer1_file
        from core.tokens import count_text_tokens as _ct
        from core.paths import logs_root

        if not self.v2_shadow():
            return 0
        cfg = self._v2_config()
        # 本番用とは別のDBを使う（本番データに触れない）。
        # プロセス内にキャッシュしない: 夜1回しか使わないうえ、キャッシュすると
        # 外部で差し替えた DB（一括処理・過去ログの取り込み）を次の save() で
        # 古い内容で上書きしてしまう。毎回ディスクから読む。
        db = resolve_path(cfg["db_file"])
        store = SummaryStore(db.parent / "summary_db_shadow.json")
        # 日次ログの書き出しは DayTransaction の中だけで起きる。シャドーは
        # replace_day / save しか呼ばないので、この設定は使われない＝
        # workspace には書かない。将来ここでトランザクションを使うように
        # 変えるなら、シャドーが柚月の logs/summary を書き換えることになる
        store.set_summary_log_dir(self.memory.workspace / "logs" / "summary")
        store.load()
        if getattr(store, "_readonly", False):
            return 0

        days = self.context.get_history_days()
        if not days:
            return 0
        if store.compressed_through is None:
            from datetime import timedelta as _td
            oldest = date.fromisoformat(days[0]["date"])
            store.init_watermark((oldest - _td(days=1)).isoformat())

        today = get_logical_date()
        out_dir = logs_root() / "summary_v2_shadow"
        out_dir.mkdir(parents=True, exist_ok=True)
        processed = 0
        get_text = self.context._get_text_from_content_msg
        for _ in range(max_days):
            target = next((d for d in days
                           if d["date"] > (store.compressed_through or "")
                           and d["date"] < today), None)
            if target is None:
                break
            day = target["date"]
            # Layer0 がまだ走っていない日は飛ばす（Layer0 が済んだ翌晩以降に拾う）。
            # 生のターンには <system_notice> 等が残っていて、v2 の前提と違う入力になる。
            # 実測: 8/31・9/1 を未圧縮のまま処理したらフォールバックが 16・17 行に跳ねた。
            pending = layer0_pending(target["turns"], get_text)
            if pending:
                tlog(f"[SummaryV2シャドー] {day} は Layer0 未圧縮が{pending}ターン残っているため"
                     f"見送ります（Layer0 が済んでから処理します）")
                break
            dc = DayCompressor(self.llm, cfg, self._v2_prompts(), get_text)
            entries = await dc.compress_day(day, target["turns"], target["times"])
            store.replace_day(day, entries)
            store.advance_watermark(day)
            store.save()

            view = render_view(store, get_logical_date_obj(), cfg, _ct,
                               t("ctx_summary_heading"))
            # シャドーでもビューを memory/layer1.md に書いておく（boot_memories に載せない限り
            # 柚月には届かない）。切替のときに boot_memories へ足すだけで済むように、ファイルを先に置く
            write_layer1_file(self.memory.workspace, view)
            st = dc.stats
            breakdown = (f"名前ゲート{st['name_reject']} / 帰属ゲート{st['attr_reject']} / "
                         f"形式不良{st['format_bad']} / バッチ破棄{st['batch_reject']} / "
                         f"LLMエラー{st['llm_error']} / パス2欠落{st['pass2_missing']}")
            body = [f"# シャドー運転 {day}（柚月には見せていません）", "",
                    f"## この日の要約（{len(entries)}行 / "
                    f"フォールバック{st['fallback']}行）", "",
                    f"破棄の内訳: {breakdown}", ""]
            body += [f"- {e['text']}" for e in entries]
            body += ["", f"## 現時点のビュー全文（{_ct(view):,} tokens）", "", view]
            (out_dir / f"{day}.md").write_text("\n".join(body), encoding="utf-8")
            processed += 1
            tlog(f"[SummaryV2シャドー] {day} を書き出しました "
                 f"（{len(entries)}行 / フォールバック{st['fallback']}行 / ビュー{_ct(view):,}tok）")
            if st['fallback']:
                tlog(f"[SummaryV2シャドー] {day} 破棄の内訳: {breakdown}")
        return processed

    def _v2_store(self):
        """SummaryStore を取得する（プロセス内で使い回す）。"""
        from core.summary_v2 import SummaryStore
        if getattr(self, "_summary_store", None) is None:
            cfg = self._v2_config()
            store = SummaryStore(resolve_path(cfg["db_file"]))
            # 全損か初回起動かを DB の外にある証拠で見分けられるようにしておく
            store.set_summary_log_dir(self.memory.workspace / "logs" / "summary")
            store.load()
            self._summary_store = store
        return self._summary_store

    def _v2_guard_baseline(self):
        """描画ガードの基準値（summary_db とは別ファイルに置く）。

        基準値を summary_db 内に置くと、DB ごと巻き戻る・失われる故障で
        基準値も一緒に消え、ガードが原理的に働かなくなる。
        """
        from core.summary_v2 import GuardBaseline
        if getattr(self, "_guard_baseline", None) is None:
            cfg = self._v2_config()
            db = resolve_path(cfg["db_file"])
            self._guard_baseline = GuardBaseline(db.parent / "summary_view_guard.json")
        return self._guard_baseline

    def _v2_prompts(self) -> tuple:
        """パス1/パス2のプロンプトを読む（{{agent_name}} 等を置換済みで返す）。"""
        cfg = self._v2_config()
        out = []
        for key in ("pass1_prompt_file", "pass2_prompt_file"):
            p = resolve_path(cfg[key])
            text = p.read_text(encoding="utf-8") if p.exists() else ""
            out.append(apply_prompt_placeholders(text, self.agent_name, self.honorific))
        return tuple(out)

    def _v2_lethe(self):
        """LETHE（MemoryCompressor）を生成して返す。

        startup / dashboard_api と同じく都度生成する（状態を持たないため）。
        設定が読めない等で作れなければ None（LETHE 連携をスキップする）。
        """
        try:
            from core.compressor import MemoryCompressor
            from core.config_loader import load_config
            return MemoryCompressor(self.llm, load_config())
        except Exception as e:
            tlog(f"[SummaryV2] LETHE の初期化に失敗（連携をスキップ）: {e}")
            return None

    def _record_compression_problem(self, message: str):
        """圧縮まわりの異常をカノン向けの問題ファイルに記録する。

        v1/v2 どちらの経路からも使う（フラグに依存しない）。
        柚月には通知しない（インフラの異常を柚月に見せない原則）。
        """
        try:
            from core.paths import logs_root
            path = logs_root() / "compression_problem.txt"
            path.parent.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(JST).strftime("%Y-%m-%d %H:%M:%S")
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"[{stamp}] {message}\n")
        except Exception as e:
            tlog(f"[SummaryV2] 問題ファイルの記録に失敗: {e}")

    @staticmethod
    def _v2_reusable_entries(store, day: str, n_turns: int):
        """その日の要約が既に summary_db にあれば返す（無ければ None）。

        シャドー運転は会話履歴に残っている日を先回りで要約する。切替後に本番の圧縮が
        同じ日に到達したとき、ここで拾えば LLM を呼び直さずに済む（費用も時間もゼロ）。
        ターン数に足りない（途中までしか無い・別のスライスで作られた）場合は再利用せず
        作り直す。行数が足りないまま履歴を削ると要約されていない会話が消えるため。
        """
        existing = store.entries_of(day)
        if existing and len(existing) >= n_turns:
            return existing
        return None

    def _v2_init_watermark(self, store, days: list):
        """watermark 未設定なら初期化する。既にあれば履歴との整合だけ検査する。

        履歴の最古日は途中から始まっている可能性がある（実測: 移行時点の 7/8 は16:08開始）。
        その日を「圧縮済み」と誤認すると午前中が両方から消えるため、
        watermark は最古日の「前日」に置く。結果としてその1日だけビューと履歴の
        両方に載るが、欠落よりは重複の方が安全（設計書 §3.0）。
        """
        from datetime import timedelta as _td
        if not days:
            return
        if store.compressed_through is not None:
            # watermark が履歴の最古日以降を指していると、その日々がビューと履歴の両方に
            # 載る（二重計上）。シャドーDBをそのまま本番に置いた場合に起きる。
            # 自動で巻き戻さない（境界は履歴から推測しないのが設計）。問題として知らせる。
            if store.compressed_through >= days[0]["date"]:
                self._record_compression_problem(
                    f"summary_db の watermark（{store.compressed_through}）が会話履歴の最古日"
                    f"（{days[0]['date']}）以降を指しています。ビューと履歴が重なるため、"
                    f"scripts/summary_v2_adopt_shadow.py で watermark を揃えてください")
            return
        oldest = date.fromisoformat(days[0]["date"])
        store.init_watermark((oldest - _td(days=1)).isoformat())
        store.save()

    async def compress_days_v2(self, max_days: int = 1) -> int:
        """会話履歴の最古の完全な論理日から順に max_days 日ぶんを圧縮する。

        全圧縮経路（定期・緊急・手動）がこの1関数を通る。日の途中で履歴を切る経路を
        作らないことで、ビューと履歴の境界（watermark）が常に日の変わり目に揃う。

        Returns: 実際に圧縮できた日数
        """
        from core.summary_v2 import DayCompressor, DayTransaction

        cfg = self._v2_config()
        store = self._v2_store()
        if getattr(store, "_readonly", False):
            # DBを読めていない状態。ここで圧縮すると会話履歴を削るのに
            # 要約は保存されず、記憶が消える。何もしないのが正しい。
            self._record_compression_problem(
                "summary_db を読めないため圧縮を停止しています（会話履歴は保持）")
            return 0
        days = self.context.get_history_days()
        if not days:
            return 0
        self._v2_init_watermark(store, days)

        today = get_logical_date()
        lethe = self._v2_lethe()      # ループ外で1度だけ生成（config読込とtiktoken初期化が重い）
        processed = 0
        for _ in range(max_days):
            days = self.context.get_history_days()
            # 対象は「watermark の次の日」かつ「今日ではない日」（今日はまだ完結していない）
            target = next((d for d in days
                           if d["date"] > (store.compressed_through or "")
                           and d["date"] < today), None)
            if target is None:
                break
            day = target["date"]
            tlog(f"[SummaryV2] {day} を圧縮します（{len(target['turns'])}ターン）")
            # 通常は最古日から圧縮するので Layer0 済みのはず。未圧縮なら何かがおかしいので
            # 記録する。ただし圧縮自体は止めない（止めると履歴が溢れて緊急圧縮に落ちる）。
            from core.summary_v2 import layer0_pending as _l0p
            _pending = _l0p(target["turns"], self.context._get_text_from_content_msg)
            if _pending:
                self._record_compression_problem(
                    f"{day}: Layer0 未圧縮のターンが{_pending}件あるまま圧縮しました"
                    f"（要約の質が落ちている可能性。Layer0 の稼働を確認）")

            # 既に generated 以降まで進んでいる日は、その段階から再開する（重複生成しない）
            reusable = self._v2_reusable_entries(store, day, len(target["turns"]))
            if store.tx_stage(day) is not None:
                entries = store.entries_of(day)
                tlog(f"[SummaryV2] {day} は段階 {store.tx_stage(day)} から再開します")
            elif reusable is not None:
                # シャドー運転が先回りで作った日。LLM を呼ばず、ログ・RAG・LETHE・
                # 履歴削除の段階だけを進める（DayTransaction の段階1は同じ内容の置換で冪等）
                entries = reusable
                tlog(f"[SummaryV2] {day} は要約済み（{len(entries)}行）。"
                     f"LLM を呼ばずに下流処理へ進みます")
            else:
                dc = DayCompressor(self.llm, cfg, self._v2_prompts(),
                                   self.context._get_text_from_content_msg)
                entries = await dc.compress_day(day, target["turns"], target["times"])
                if dc.stats["fallback"]:
                    self._record_compression_problem(
                        f"{day}: フォールバック {dc.stats['fallback']}行 / {dc.stats}")

            # 履歴を削る前の不変条件: その日の全ターンが要約になっていること。
            # ここが記憶喪失を防ぐ最後の砦なので、明示的に検査してから落とす。
            #
            # 数えるのは target["turns"] ではなく「実際に削除される範囲のターン数」。
            # スライスの取りこぼし（日付不明の先頭ターン等）があると両者がずれ、
            # 要約されていない会話が削除範囲に紛れ込む。範囲側を正として検査する。
            dropped_turns = sum(
                1 for m in self.context.conversation_history[:target["end"]]
                if m.get("role") == "user")
            n_turns, n_entries = max(len(target["turns"]), dropped_turns), len(entries)
            if dropped_turns > len(target["turns"]):
                self._record_compression_problem(
                    f"{day}: 削除範囲のターン数({dropped_turns})が要約対象({len(target['turns'])})を"
                    f"上回ります。要約されない会話が含まれるため中断しました")
                tlog(f"[SummaryV2] {day}: 削除範囲の不一致で中断"
                     f"（範囲{dropped_turns} > 対象{len(target['turns'])}）")
                break
            if n_entries < n_turns:
                self._record_compression_problem(
                    f"{day}: 要約が{n_entries}件でターン数{n_turns}に足りません。"
                    f"履歴を保持して中断しました")
                tlog(f"[SummaryV2] {day}: エントリ不足のため中断（{n_entries}/{n_turns}）")
                break
            if not (0 < target["end"] <= len(self.context.conversation_history)):
                self._record_compression_problem(
                    f"{day}: 履歴の削除範囲が不正です（end={target['end']} / "
                    f"履歴={len(self.context.conversation_history)}）。中断しました")
                break

            tx = DayTransaction(store, self.memory, self.rag_db,
                                lethe, str(self.memory.workspace))
            if not await tx.run(day, entries):
                self._record_compression_problem(f"{day}: トランザクション未完（段階 {store.tx_stage(day)}）")
                break

            # ここまで全て成功。履歴から当該日を落として watermark を進める
            self.context.drop_history_before(target["end"])
            tx.commit(day)
            self.context.save_state()
            processed += 1
            tlog(f"[SummaryV2] {day} 完了（残り履歴 {len(self.context.conversation_history)}件）")

        if processed:
            self.refresh_summary_view()
        return processed

    async def resummarize_fallback_days_v2(self, max_days: int = 1) -> int:
        """フォールバックで作られた日を、生ログから作り直す。

        LLM 障害時の全行フォールバックは「柚月自身の発言の冒頭60字」を並べただけの
        断片なので、放置するとその日の記憶が永久に粗いまま残る。
        条件が回復したら生ログ（logs/full）を材料に日単位置換で作り直す。
        会話履歴は既に消えているが、生ログは永久保存なので再生成できる。

        Returns: 作り直した日数
        """
        from core.summary_v2 import DayCompressor, DayTransaction, logical_date_of

        if not self.v2_active():
            return 0
        store = self._v2_store()
        if getattr(store, "_readonly", False):
            return 0
        cfg = self._v2_config()

        # 品質が落ちた日を古い順に拾う。
        # fallback（冒頭の切り出し）と degraded（パス2失敗でパス1を流用）の両方を数える。
        # degraded を見落とすと、短く帰結のない要約が正常データとして永久に残る。
        by_day = {}
        for e in store.entries:
            d = e.get("date")
            if not d:
                continue
            n, bad = by_day.get(d, (0, 0))
            by_day[d] = (n + 1, bad + (1 if (e.get("fallback") or e.get("degraded")) else 0))
        targets = sorted(d for d, (n, bad) in by_day.items() if n and bad / n >= 0.5)
        if not targets:
            return 0

        lethe = self._v2_lethe()
        done = 0
        for day in targets[:max_days]:
            turns, times = self._v2_turns_from_raw_log(day)
            if not turns:
                tlog(f"[SummaryV2] {day}: 生ログが見つからず作り直せません")
                continue
            dc = DayCompressor(self.llm, cfg, self._v2_prompts(),
                               self.context._get_text_from_content_msg)
            entries = await dc.compress_day(day, turns, times)
            if dc.stats["fallback"] >= len(turns) * 0.5:
                tlog(f"[SummaryV2] {day}: まだ条件が回復していないため作り直しを見送ります")
                continue
            store.clear_tx(day)
            tx = DayTransaction(store, self.memory, self.rag_db, lethe,
                                str(self.memory.workspace))
            if await tx.run(day, entries):
                store.clear_tx(day)
                store.save()
                done += 1
                tlog(f"[SummaryV2] {day} を生ログから作り直しました（{len(entries)}行）")
        if done:
            self.refresh_summary_view()
        return done

    def _v2_turns_from_raw_log(self, day: str):
        """logs/full/<日>.jsonl から、その論理日のターン列を復元する（core.summary_v2.turns_from_raw_log に委譲）。"""
        from core.summary_v2 import turns_from_raw_log
        return turns_from_raw_log(self.memory.workspace, day)

    def refresh_summary_view(self, force: bool = False):
        """summary_db からビューを描画して context に差し込む。

        描画ガード（設計書 §4-9）: 日付カバレッジが前回より縮んだら異常とみなし、
        前回のビューを使い続けて問題ファイルに記録する。
        判定基準は summary_db の meta に永続化するので、再起動をまたいでも効く。
        """
        from core.summary_v2 import render_view, view_coverage, write_layer1_file
        from core.tokens import count_text_tokens as _ct

        cfg = self._v2_config()
        store = self._v2_store()
        oldest, newest = view_coverage(store)
        baseline = self._v2_guard_baseline()
        prev_oldest, prev_days = baseline.oldest, baseline.days
        through = store.compressed_through
        cur_days = len({e.get("date") for e in store.entries
                        if e.get("date") and through and e["date"] <= through})
        today = get_logical_date_obj()

        # 描画ガード: 記憶が静かに減る事象を検知し、前回のビューを守る。
        # 「最古日が前進した」だけを見ていると、ビューが丸ごと空になる最悪の
        # ケース（oldest が None）を素通りさせてしまうので、消失と急減も条件に入れる。
        reason = None
        if prev_oldest and not oldest:
            reason = f"ビューが空になりました（前回の最古日 {prev_oldest}）"
        elif prev_oldest and oldest and oldest > prev_oldest:
            reason = f"ビューの最古日が後退しました: {prev_oldest} → {oldest}"
        elif prev_days and cur_days < prev_days * 0.9:
            reason = f"ビューの日数が急減しました: {prev_days} → {cur_days}日"

        if reason and not force:
            # 警告は1日1回に絞る。ここで _view_rendered_date を進めないと
            # refresh_summary_view_if_stale が毎ターン再突入し、問題ファイルが
            # 同じ行で埋まって本当の異常が見えなくなる。
            if getattr(self, "_guard_warned_date", None) != today.isoformat():
                self._record_compression_problem(f"{reason}。前回のビューを維持します")
                self._guard_warned_date = today.isoformat()
            self._view_rendered_date = today.isoformat()
            return

        view = render_view(store, today, cfg, _ct, t("ctx_summary_heading"))
        # コンテキストへ直接差し込まず、workspace/memory/layer1.md に書き出す（2026-09-07）。
        # 柚月に読ませるかは config.yaml の boot_memories が決める（LETHE の compressed.md と同じ）。
        # boot_memories に載っていれば reload_memories() で次のターンから届く。
        write_layer1_file(self.memory.workspace, view)
        self.context.reload_memories()
        self._view_rendered_date = today.isoformat()
        baseline.update(oldest, cur_days)
        return _ct(view)

    def refresh_summary_view_if_stale(self):
        """論理日が変わっていたらビューを描き直す（毎ターン呼ばれる軽い判定）。

        ビューは日齢から予定TTL・減衰・日別行数を決めるので、日付が進めば
        中身も変わる。圧縮が走ったときだけ再描画していると、圧縮閾値を
        下回っている平常時（実測では数週間続く）にTTLも減衰も止まってしまい、
        期限切れの【予定】行が残り続ける。
        """
        if not self.v2_active():
            return
        today = get_logical_date()
        if getattr(self, "_view_rendered_date", None) == today:
            return
        try:
            self.refresh_summary_view()
        except Exception as e:
            tlog(f"[SummaryV2] ビュー再描画に失敗（前回のビューを維持）: {e}")

    async def _run_layer1_pipeline(self, old_messages: list, recent_messages: list,
                                   *, event_name: str = None) -> list[str]:
        """
        Layer1圧縮の共通パイプライン。

        ターン要約 → layer1適用 → layer2再圧縮判定 → 日次要約ファイル追記＋RAG登録
        までを実行する。緊急圧縮・定期圧縮・手動圧縮（force_compress）で共有。
        event_name が指定されていれば実行ログも記録する（手動圧縮はログ項目が
        異なるため呼び出し元で記録する）。

        Returns:
            生成したターン要約行のリスト
        """
        # 古い会話履歴をターン単位で要約
        summary_lines = await self._summarize_turns(old_messages)

        # 要約結果をlayer1として適用し、直近の会話のみ残す
        self.context.apply_compression(summary_lines, recent_messages)

        # layer1が上限を超えていたらlayer2にさらに圧縮
        await self._compress_layer1_if_needed()

        # 日次要約ファイルに追記 + RAG登録
        self._save_compression_to_memory("\n".join(summary_lines))

        # 圧縮の実行ログを記録
        if event_name and self.logger:
            self.logger.log_full_event(event_name, {
                "summary_lines": len(summary_lines),
                "old_message_count": len(old_messages),
                "remaining_message_count": len(recent_messages),
                "new_token_count": self.context.get_token_count(),
                "layer1_tokens": self.context.get_layer1_token_count(),
                "layer2_tokens": self.context.get_layer2_token_count(),
            })

        return summary_lines

    async def _compress_layer0_if_needed(self):
        """
        毎ターン方式の Layer0 圧縮（**現在は呼び出し元なし・意図的に未使用**）。

        毎ターン最古の生ターンを書き換えると、そこから後ろの会話履歴がプロンプトキャッシュに
        当たらなくなる（生ゾーン 20〜30 万 tok が毎回ミス）。いまは 3 時の一括
        （scheduler._check_layer0_compression）だけで圧縮し、日中は履歴を触らない設計
        （実測の命中率 98〜99.9%）。この関数は、その方針を変えるときのために残してある。

        未圧縮ターン数が layer0_keep_turns を超えていれば、最古のターンから最大
        layer0_max_batch 件を _layer0_compress_turn で圧縮する（処理は 3 時の一括と同じ）。
        """
        config = self._load_compression_config()
        keep_turns = config.get("layer0_keep_turns", 5)
        max_batch = config.get("layer0_max_batch", 10)

        prompt_file = config.get("layer0_prompt_file", "data/compression_prompt_layer0.txt")
        prompt_path = resolve_path(prompt_file)
        layer0_prompt = prompt_path.read_text(encoding="utf-8") if prompt_path.exists() else (
            "以下の1ターン分の活動ログを、assistantの発言を口調・感情・固有名詞を保ちながら"
            "1つのassistant発言にまとめてください。"
        )
        layer0_prompt = apply_prompt_placeholders(layer0_prompt, self.agent_name, self.honorific)

        processed = 0
        while True:
            uncompressed = self.context.count_uncompressed_turns()
            if uncompressed <= keep_turns or processed >= max_batch:
                break
            result = self.context.extract_oldest_uncompressed_turn()
            if result is None:
                break
            start_idx, turn_msgs = result
            tlog(f"[Layer0] 未圧縮ターン数={uncompressed} > 閾値={keep_turns}、最古ターンを圧縮します ({processed+1}/{max_batch})")
            if not await self._layer0_compress_turn(start_idx, turn_msgs, layer0_prompt):
                break
            processed += 1

        # --- 状態を永続化（ループ外で1回だけ）---
        if processed > 0:
            self.context.save_state()
            tlog(f"[Layer0] {processed}件圧縮完了")
            # 記憶グラフ更新
            graph = load_graph()
            count = process_fact_buffer(graph, embed_fn=self._get_embedding, agent_name=self.agent_name)
            if count > 0:
                tlog(f"[MemoryGraph] {count}件のエピソードを追加, {node_count(graph)}")

    def _parse_layer0_response(self, raw: str) -> tuple[str, str]:
        """
        Layer0 LLMレスポンスを <compression> と <facts> にパースする。
        タグが見つからない場合は全体を圧縮結果として扱い、factsは空とする（後方互換）。
        """
        import re

        compression_match = re.search(r"<compression>(.*?)</compression>", raw, re.DOTALL)
        facts_match = re.search(r"<facts>(.*?)</facts>", raw, re.DOTALL)

        if compression_match:
            compressed = compression_match.group(1).strip()
        elif facts_match:
            # <facts> だけ返ってきた（<compression> が欠けた）応答。全体を本文にすると
            # 事実タグの羅列が柚月の発言として履歴に入るので、本文は空＝失敗扱いにする
            compressed = ""
        else:
            # タグなしの場合は全体を圧縮結果として扱う（後方互換）
            compressed = raw.strip()

        facts = ""
        if facts_match:
            facts_raw = facts_match.group(1).strip()
            if facts_raw.lower() != "なし":
                facts = facts_raw

        return compressed, facts

    @staticmethod
    def _turn_timestamp_from_user_text(raw_text: str) -> Optional[str]:
        """user メッセージの [SYSTEM] ブロックからターンの時刻を "YYYY-MM-DDTHH:MM:SS" で取り出す。

        Layer0 は出来事の 2〜4 日後（3 時の一括）に走るので、事実の時刻を「圧縮した時刻」に
        すると Wyrd の時間軸が全部 03 時台にずれる（実測: 7/19 以降の 2,213 件が例外なく 03 時）。
        時刻の書式は context.py の [SYSTEM] 出力に合わせて言語別（ja: 「YYYY年MM月DD日（曜） HH:MM:SS」
        / en: 「YYYY-MM-DD (Wd) HH:MM:SS」）。見つからなければ None（呼び出し側で現在時刻に落とす）。
        """
        # [SYSTEM] ブロックは最初のタグ（<user_message> 等）より前にある。本文中の日付を
        # 拾わないよう、探す範囲を先頭からその手前までに限る
        head = raw_text.split("<", 1)[0]
        if get_language() == "ja":
            m = re.search(r'(\d{4})年(\d{2})月(\d{2})日.*?(\d{2}:\d{2}:\d{2})', head)
        else:
            m = re.search(r'(\d{4})-(\d{2})-(\d{2})\s+\([^)]*\)\s+(\d{2}:\d{2}:\d{2})', head)
        if not m:
            return None
        y, mo, d, hms = m.groups()
        return f"{y}-{mo}-{d}T{hms}"

    def _append_to_fact_buffer(self, facts: str, user_msg: dict) -> None:
        """
        抽出された事実を data/fact_buffer.jsonl に追記する。

        timestamp はそのターンの時刻（user メッセージの [SYSTEM] ブロック）。取れない場合だけ現在時刻。
        source_turn_id は「ターン時刻#通し番号」で、同じターンの複数の事実が互いを潰さないよう
        事実ごとに一意にする（wyrd 側は source_turn_id の重複で取り込み済みと判定する）。
        """
        import hashlib
        import json as _json
        from core.time_utils import JST
        from datetime import datetime

        buffer_path = data_file("fact_buffer.jsonl")
        buffer_path.parent.mkdir(parents=True, exist_ok=True)

        raw_user_text = self.context._get_text_from_content(user_msg.get("content", "")) if user_msg else ""
        timestamp = self._turn_timestamp_from_user_text(raw_user_text)
        if not timestamp:
            timestamp = datetime.now(JST).strftime("%Y-%m-%dT%H:%M:%S")

        entries = []

        def _push(episode, concepts, valence):
            # 同じ秒に始まった別ターンと衝突しないよう、内容のハッシュも入れる
            # （wyrd は source_turn_id が同じなら「取り込み済み」として飛ばす）
            digest = hashlib.md5(episode.encode("utf-8")).hexdigest()[:8]
            entries.append({
                "timestamp": timestamp,
                "source_turn_id": f"{timestamp}#{len(entries) + 1}#{digest}",
                "content": episode,
                "concepts": concepts,
                "valence": valence,
            })

        # E行・C行・S行をセットで抽出
        current_episode = None
        current_concepts = None
        for line in facts.strip().split("\n"):
            line = line.strip()
            if line.startswith("E:"):
                # 前のセットがS行なしで終わった場合を保存
                if current_episode and current_concepts:
                    _push(current_episode, current_concepts, 0.0)
                current_episode = line[2:].strip()
                current_concepts = None
            elif line.startswith("C:") and current_episode:
                current_concepts = [c.strip() for c in line[2:].split(",") if c.strip()]
            elif line.startswith("S:") and current_episode and current_concepts:
                valence_str = line[2:].strip()
                try:
                    if "~" in valence_str:
                        parts = valence_str.split("~")
                        valence = (float(parts[0]) + float(parts[1])) / 2
                    else:
                        valence = float(valence_str)
                except ValueError:
                    valence = 0.0
                _push(current_episode, current_concepts, round(valence, 2))
                current_episode = None
                current_concepts = None
        # 最後のセットがS行なしで終わった場合
        if current_episode and current_concepts:
            _push(current_episode, current_concepts, 0.0)

        if entries:
            with open(buffer_path, "a", encoding="utf-8") as f:
                for entry in entries:
                    f.write(_json.dumps(entry, ensure_ascii=False) + "\n")

    def _get_embedding(self, text: str) -> list[float]:
        """テキストのembeddingベクトルを生成（RAGのモデルを再利用）"""
        if self.rag_db and hasattr(self.rag_db, '_ef'):
            return self.rag_db._ef.embed_query([text])[0]

        # RAG未初期化時のフォールバック
        if not hasattr(self, "_embed_model"):
            from sentence_transformers import SentenceTransformer
            # 二刀流: 同梱 models/ があればローカルからオフライン読み込み、無ければ HF キャッシュから解決
            from core.paths import resolve_model
            _model_src, _local_only = resolve_model("multilingual-e5-small", "intfloat/multilingual-e5-small")
            self._embed_model = SentenceTransformer(_model_src, local_files_only=_local_only)

        embedding = self._embed_model.encode(text, normalize_embeddings=True)
        return embedding.tolist()
  
    def _v2_next_day_holds_latest_turn(self) -> bool:
        """compress_days_v2 が次に畳む日に、会話履歴のいちばん新しいターンが入っているかを返す。

        選び方は compress_days_v2 と同じ（watermark の次の日で、今日ではない日）。
        """
        try:
            days = self.context.get_history_days()
            if not days:
                return False
            store = self._v2_store()
            today = get_logical_date()
            target = next((d for d in days
                           if d["date"] > (store.compressed_through or "")
                           and d["date"] < today), None)
            return target is not None and target["date"] == days[-1]["date"]
        except Exception as e:
            tlog(f"[緊急圧縮] 次に畳む日を確かめられませんでした（畳まずに止めます）: {e}")
            return True

    def _fits_window(self) -> bool:
        """今の会話を組み立てて出力の枠を足しても、窓（context.max_tokens）に収まるかを返す。

        数え方は get_token_count（送る messages とほぼ同じ）。送信口の関所との小さな食い違いで
        送り直しがまた止まらないよう、窓の0.5%を余白に取る。
        """
        limit = int(getattr(self.context, "max_tokens", 0) or 0)
        if limit <= 0:
            return True
        reserve = int(getattr(self.llm, "max_tokens", 0) or 0) if getattr(self, "llm", None) else 0
        return self.context.get_token_count() + reserve + int(limit * 0.005) <= limit

    async def _compress_if_needed(self, force: bool = False):
        """
        緊急圧縮: emergency_compression_threshold を超えた場合にのみ、
        emergency_compression_target を割るまで生ターン（足りなければ日）を畳む。

        定期圧縮（compress_layer1_scheduled）と異なり、
        バッチ処理ではなくリアルタイムの緊急対応用。

        force=True は、送信口の関所（core/llm.py）が「窓に収まらない」と止めたとき用。
        発動の線を見ずに畳む（窓の外に出ている以上、畳むほかに送る手がない）。
        """
        # 日付が変わっていればビューを描き直す（圧縮の有無に関係なく必要）
        self.refresh_summary_view_if_stale()

        if not force and not self.context.needs_emergency_compression():
            return
        activity.set_phase(activity.COMPRESSING)

        # 緊急圧縮は「ふいに長大な文章を読み込んだ」等の突発入力に備える安全弁で、
        # 基本的に出番がないのが正常。ここが日常的に開いているなら、
        # 前夜の定期圧縮が機能していない兆候なので記録に残す
        # （実測: scheduler.agent の繋ぎ忘れで定期圧縮が4ヶ月沈黙し、
        #  圧縮17回すべてが緊急圧縮という状態になっていた）。
        self._record_compression_problem(
            (f"送信前の関所が窓に収まらないと止めたため畳みました（{self.context.get_token_count():,} tokens）"
             if force else
             f"緊急圧縮が発動しました（{self.context.get_token_count():,} tokens）。"
             f"頻発する場合は3時の定期圧縮が動いているか確認してください"))

        # summary_v2: まず生ターンを Layer0 に畳んで凌ぐ（緊急の止める線を割ったら止める）。
        # 日を畳むのはそれでも足りない時だけ。理由は fold_raw_turns の docstring。
        # 止める線（emergency_compression_target・柚月は 90%）を発動の線（95%）より下に置くのは、
        # 発動の線のすぐ下までしか畳まないと、数ターンでまた届いて割り込みが続くため
        # （2026-09-17・18 の夜に各5〜8回。docs/CONTEXT_GUARD_DESIGN.md）。
        # force（関所が止めた）のときは、止める線を割るだけでなく「入力＋出力の枠」が窓に
        # 収まるまで畳む。窓（context.max_tokens）が小さく出力の枠が大きい設定（配布版の既定
        # 65536 に 16384 の出力など）では、止める線の 90% まで畳んでも枠を足すと窓を超え、
        # 送り直しがまた止まって会話が落ちるため。
        def _done() -> bool:
            if self.context.above_emergency_target():
                return False
            return not force or self._fits_window()

        if self.v2_active():
            await self.fold_raw_turns(until=_done, label="緊急圧縮")
            # 日単位で必要なだけ圧縮する（止める線を割るまで最大7日）
            for _ in range(7):
                if _done():
                    break
                if self._v2_next_day_holds_latest_turn():
                    # 次に畳む日に、いちばん新しいターン（進行中かもしれない）が入っている。
                    # 日を畳むと履歴の先頭から「その日の終わり」までが消えるので、3時をまたいで
                    # 話している最中だと、進行中のターンの途中（ツールの呼び出しだけ）が消え、
                    # 結果との組が崩れて API に弾かれる。その日は畳まずに止める（3時の定期圧縮に任せる）。
                    # v1 の退避にも落とさない（同じ理由で進行中のターンを巻き込みうるため。2026-09-19 Codex 指摘）
                    tlog("[緊急圧縮] 次に畳む日にいちばん新しいターンが入っているため、日は畳みません")
                    break
                if await self.compress_days_v2(max_days=1) == 0:
                    # 圧縮できる日が無い（履歴が当日ぶんのみ／日付を読めない等）。
                    # v1 の緊急圧縮に退避して、コンテキスト溢れによる会話停止を避ける。
                    tlog("[SummaryV2] 圧縮可能な日がありません。v1の緊急圧縮に退避します")
                    self._record_compression_problem(
                        "緊急圧縮: 日単位で圧縮できる日が無いため v1 経路に退避しました")
                    await self._emergency_compress_v1()
                    break
            await self._update_debug_context()
            return

        await self._emergency_compress_v1()

    async def _emergency_compress_v1(self):
        """v1 方式の緊急圧縮（Layer0済みターンを件数指定で圧縮）。

        v2 稼働時も、日単位では圧縮できない状況の最後の退避路として使う。
        日境界を無視して件数で切るため v2 の watermark とは独立に動くが、
        コンテキスト溢れで会話が止まるよりは要約の形式が混ざる方がましと判断する。
        """
        # 緊急圧縮件数を設定から読む
        count = self._load_compression_config().get("layer1_emergency_count", 200)

        old_messages, recent_messages = self.context.build_compression_messages(count=count)

        if not old_messages:
            return

        tlog(f"[緊急圧縮] Layer0済みターンを圧縮中... (トークン数: {self.context.get_token_count()}, count={count})")

        await self._run_layer1_pipeline(old_messages, recent_messages,
                                        event_name="emergency_compression")

        # デバッグ用コンテキスト情報を最新化
        await self._update_debug_context()

        tlog(f"[緊急圧縮] 完了 (圧縮後トークン数: {self.context.get_token_count()}, L1: {self.context.get_layer1_token_count()}, L2: {self.context.get_layer2_token_count()})")

    async def compress_layer1_scheduled(self):
        """
        定期圧縮: compression_threshold を超えている場合にのみ、
        Layer0済みターンを layer1_scheduled_count 件圧縮する。

        scheduler.pyの_check_layer1_compression（深夜3時）から呼び出される。
        柳月を介さない純粋なバッチ処理として実行する。
        """
        # シャドー運転: v1 が正を務めたうえで、v2 を並走させて出力だけ残す。
        # 柚月のコンテキストにも workspace にも触れないので、この後 v1 の処理を続ける。
        if self.v2_shadow():
            try:
                n = await self.run_shadow_v2(max_days=3)
                if n:
                    tlog(f"[SummaryV2シャドー] {n}日ぶんを並走出力しました "
                         f"（logs/summary_v2_shadow/）")
            except Exception as e:
                tlog(f"[SummaryV2シャドー] 並走に失敗（v1は正常に続行）: {e}")

        # summary_v2: 閾値を割るまで日単位で圧縮する（毎朝3時・柚月は睡眠中）
        if self.v2_active():
            # 始める線（compression_threshold・柚月は 85%）を超えていたら、まず生ターンを
            # layer0_keep_turns まで Layer0 に畳み、まだ止める線（compression_target・75%）を
            # 超えていれば古い日を畳む。生は畳んでも柚月の言葉は残るが、日は畳むとコンテキストに
            # 戻らない（理由と実測は fold_raw_turns の docstring）。
            # 始める線を超えていない朝（柚月が静かだった翌朝）は何も畳まない。以前は1つの数字が
            # 始める線と止める線を兼ねていて、9/13 に 0.75 へ下げたとき始める線まで下がっていた
            # （カノンの設計は「85% を超えたら 75% まで」。docs/CONTEXT_GUARD_DESIGN.md）。
            done = 0
            if self.context.needs_compression():
                await self.fold_raw_turns(label="SummaryV2定期")
                for _ in range(30):
                    if not self.context.above_compression_target():
                        break
                    n = await self.compress_days_v2(max_days=1)
                    if n == 0:
                        break
                    done += n
            tlog(f"[SummaryV2定期] {done}日ぶんを圧縮しました "
                 f"(トークン: {self.context.get_token_count()})")
            # LLM障害中にフォールバックで作られた日を、生ログから作り直す。
            # 柚月が寝ている3時に1日1件ずつ静かに直していく。
            try:
                fixed = await self.resummarize_fallback_days_v2(max_days=1)
                if fixed:
                    tlog(f"[SummaryV2定期] フォールバックの日を{fixed}件作り直しました")
            except Exception as e:
                tlog(f"[SummaryV2定期] 作り直しに失敗（無視して続行）: {e}")
            self.context.save_state()
            # 圧縮の有無に関わらず、日付が変わっていればビューを描き直す
            self.refresh_summary_view_if_stale()
            await self._update_debug_context()
            return

        if not self.context.needs_compression():
            tlog("[Layer1定期] 圧縮不要（閾値以下）")
            return

        # 定期圧縮件数を設定から読む
        count = self._load_compression_config().get("layer1_scheduled_count", 400)

        old_messages, recent_messages = self.context.build_compression_messages(count=count)

        if not old_messages:
            tlog("[Layer1定期] 圧縮対象なLayer0済みターンなし")
            return

        tlog(f"[Layer1定期] 圧縮開始 (トークン数: {self.context.get_token_count()}, count={count})")

        await self._run_layer1_pipeline(old_messages, recent_messages,
                                        event_name="scheduled_compression")

        # 圧縮完了後に状態を永続化
        self.context.save_state()

        tlog(f"[Layer1定期] 完了 (圧縮後トークン数: {self.context.get_token_count()}, L1: {self.context.get_layer1_token_count()}, L2: {self.context.get_layer2_token_count()})")

    async def _summarize_turns(self, old_messages: list[dict]) -> list[str]:
        """
        会話履歴をターン単位でLLMに要約させる。

        メッセージをターンに分割し、設定されたバッチサイズごとにLLMへ送信して
        1〜3行の要約を取得する。各行にはターンのタイムスタンプが付与される。

        Args:
            old_messages: 圧縮対象のメッセージリスト

        Returns:
            各ターンの1行要約リスト（不要と判定された「-」は除外済み）
        """
        # 圧縮パラメータの読み込み
        config = self._load_compression_config()

        # 要約プロンプトの読み込み（カスタマイズ可能）
        prompt_file = config.get("turn_summary_prompt_file", "data/compression_prompt_turn.txt")
        prompt_path = resolve_path(prompt_file)  # data_root 基準で解決（"data/..." 相対値を data_root/data/... に）
        if prompt_path.exists():
            turn_prompt = prompt_path.read_text(encoding="utf-8")
        else:
            turn_prompt = t("agent_turn_summary_fallback", agent_name=self.agent_name)
        # {{agent_name}} / {{user_honorific}} プレースホルダを実際の値に置換
        turn_prompt = apply_prompt_placeholders(turn_prompt, self.agent_name, self.honorific)

        turns_per_batch = config.get("turns_per_batch", 5)

        # メッセージをターン単位（user→次のuserまで）に分割
        turns = self._split_into_turns(old_messages)

        # バッチごとにLLMに要約させる
        all_summary_lines = []
        for i in range(0, len(turns), turns_per_batch):
            batch = turns[i:i + turns_per_batch]
            batch_text = ""
            batch_times = []

            # 各ターンをテキスト形式に変換（ターンの時刻も抽出）
            for turn_idx, turn in enumerate(batch):
                # ターンの時刻をuserメッセージのシステム注入部分から抽出
                turn_time = ""
                for msg in turn:
                    if msg.get("role") == "user":
                        import re
                        msg_text = self.context._get_text_from_content(msg.get("content", ""))
                        # 言語別フォーマットに対応。詳細は _format_user_for_layer0 のコメント参照。
                        if get_language() == "ja":
                            time_match = re.search(r'(\d{4})年(\d{2})月(\d{2})日.*?(\d{2}:\d{2})', msg_text)
                        else:
                            time_match = re.search(r'(\d{4})-(\d{2})-(\d{2})\s+\([^)]*\)\s+(\d{2}:\d{2})', msg_text)
                        if time_match:
                            y, m, d, hm = time_match.groups()
                            turn_time = f"{y[2:]}{m}{d} {hm}"
                        break
                batch_times.append(turn_time)

                # ターンの内容を人間が読める形式に整形
                batch_text += "\n" + t("agent_turn_separator", n=turn_idx + 1) + "\n"
                for msg in turn:
                    role = msg.get("role", "unknown")
                    content = self._text_for_memory(msg.get("content", ""))
                    if role == "user":
                        batch_text += f"{self.honorific}: {content}\n"
                    elif role == "assistant":
                        batch_text += f"{self.agent_name}: {content}\n"
                    elif role == "tool":
                        batch_text += t("agent_tool_result_label", content=content[:200]) + "\n"

            # LLMに要約を依頼
            summary_messages = [
                {"role": "system", "content": turn_prompt},
                {"role": "user", "content": batch_text},
            ]

            response = await self.llm.chat(summary_messages, tools=None)
            result = response.content or ""

            # 結果をパースし、各行にタイムスタンプを付与
            lines = [l.strip().lstrip("- ").strip() for l in result.strip().split("\n")]
            lines = [l for l in lines if l and l != "-"]
            time_prefix = batch_times[0] if batch_times else ""
            for line in lines:
                if time_prefix:
                    all_summary_lines.append(f"{time_prefix}: {line}")
                else:
                    all_summary_lines.append(line)

            tlog(f"[圧縮] バッチ {i // turns_per_batch + 1}/{(len(turns) + turns_per_batch - 1) // turns_per_batch} 完了 ({len(batch)}ターン)")

        return all_summary_lines

    def _split_into_turns(self, messages: list[dict]) -> list[list[dict]]:
        """
        メッセージリストをターン単位に分割する。
        1ターン = userメッセージから次のuserメッセージの手前まで
        （user, assistant, tool の一連のやりとりが1ターン）。
        """
        turns = []
        current_turn = []

        for msg in messages:
            # 新しいuserメッセージが来たら、それまでを1ターンとして区切る
            if msg["role"] == "user" and current_turn:
                turns.append(current_turn)
                current_turn = []
            current_turn.append(msg)

        # 最後のターンを追加
        if current_turn:
            turns.append(current_turn)

        return turns

    async def _compress_layer1_if_needed(self):
        """layer1の要約がトークン上限を超えていたら、layer2にさらに圧縮する。"""
        config = self._load_compression_config()

        # layer2圧縮が必要かどうかと、圧縮対象の行を取得
        needs, old_lines = self.context.needs_layer2_compression(config)
        if not needs:
            return

        tlog(f"[圧縮] layer1→layer2 圧縮開始 ({len(old_lines)}行)")

        # layer2用要約プロンプトの読み込み（カスタマイズ可能）
        prompt_file = config.get("layer2_summary_prompt_file", "data/compression_prompt_layer2.txt")
        prompt_path = resolve_path(prompt_file)  # data_root 基準で解決（"data/..." 相対値を data_root/data/... に）
        if prompt_path.exists():
            layer2_prompt_template = prompt_path.read_text(encoding="utf-8")
        else:
            layer2_prompt_template = t("agent_layer2_summary_fallback")
        # {{agent_name}} / {{user_honorific}} プレースホルダを実際の値に置換
        # （{target_lines} は後段の .format() 用なので干渉しない）
        layer2_prompt_template = apply_prompt_placeholders(layer2_prompt_template, self.agent_name, self.honorific)

        compress_ratio = config.get("layer2_compress_lines_ratio", 0.25)
        batch_max = config.get("layer2_batch_max_lines", 60)

        # バッチに分割してLLMに再圧縮させる
        all_compressed = []
        for i in range(0, len(old_lines), batch_max):
            batch = old_lines[i:i + batch_max]
            target_lines = max(1, int(len(batch) * compress_ratio))
            prompt = layer2_prompt_template.replace("{target_lines}", str(target_lines))

            summary_messages = [
                {"role": "system", "content": prompt},
                {"role": "user", "content": "\n".join(f"- {line}" for line in batch)},
            ]

            response = await self.llm.chat(summary_messages, tools=None)
            result = response.content or ""

            for line in result.strip().split("\n"):
                line = line.strip().lstrip("- ").strip()
                if line:
                    all_compressed.append(line)

            tlog(f"[圧縮] layer2バッチ {i // batch_max + 1} 完了 ({len(batch)}行→{target_lines}行目標)")

        # 圧縮結果をlayer2としてコンテキストに適用
        self.context.apply_layer2_compression("\n".join(all_compressed), config)
        tlog(f"[圧縮] layer2 圧縮完了 (L2トークン: {self.context.get_layer2_token_count()})")

    async def force_compress(self, count=None) -> dict:
        """
        手動トリガーによる強制コンテキスト圧縮を実行する。

        直近1往復のみ残し、それ以前の全会話履歴を要約圧縮する。
        UIの「圧縮」ボタンから呼び出される。

        Returns:
            圧縮結果を含む辞書 {"success": bool, "message": str, "token_usage": dict}
        """
        # summary_v2: 手動圧縮も日単位経路に一本化する。
        # 「直近1往復だけ残して全部」という切り方は日の途中で履歴を割り、
        # watermark と履歴の境界がずれる原因になるので v2 では使わない（設計書 §3.0）。
        if self.v2_active():
            token_before = self.context.get_token_count()
            done = await self.compress_days_v2(max_days=count or 1)
            await self._update_debug_context()
            token_after = self.context.get_token_count()
            if done == 0:
                return {
                    "success": False,
                    "message": "圧縮対象の日がありません（今日ぶんは完結後に圧縮されます）",
                    "token_usage": self.context.get_token_usage(),
                }
            if self.logger:
                self.logger.log_full_event("manual_compression_v2", {
                    "days": done,
                    "token_before": token_before,
                    "token_after": token_after,
                })
            return {
                "success": True,
                "message": f"{done}日ぶんを圧縮しました（{token_before:,} → {token_after:,} トークン）",
                "token_usage": self.context.get_token_usage(),
            }

        # 要約対象: 直近1往復を除く全メッセージ
        if count is not None:
            # 件数指定: Layer0済みターンを古い方からcount件圧縮
            old_messages, recent_messages = self.context.build_compression_messages(count=count)
        else:
            # 従来動作: 直近1往復を除く全メッセージ
            old_messages, _ = self.context.build_compression_messages(keep_exchanges=0)
            _, recent_messages = self.context.build_compression_messages(keep_exchanges=1)

        if not old_messages:
            return {
                "success": False,
                "message": "圧縮対象の会話履歴がありません（直近の会話のみです）",
                "token_usage": self.context.get_token_usage(),
            }

        token_before = self.context.get_token_count()
        print(f"手動コンテキスト圧縮を実行中... (トークン数: {token_before})")

        # 共通パイプライン（要約 → layer1適用 → layer2判定 → 記憶保存）
        # 実行ログは手動圧縮専用の項目があるため、ここで別途記録する
        summary_lines = await self._run_layer1_pipeline(old_messages, recent_messages)

        # 圧縮の実行ログを記録
        if self.logger:
            self.logger.log_full_event("manual_compression", {
                "summary_lines": len(summary_lines),
                "old_message_count": len(old_messages),
                "remaining_message_count": len(recent_messages),
                "token_before": token_before,
                "token_after": self.context.get_token_count(),
                "layer1_tokens": self.context.get_layer1_token_count(),
                "layer2_tokens": self.context.get_layer2_token_count(),
            })

        # デバッグ用コンテキスト情報を最新化
        await self._update_debug_context()

        token_after = self.context.get_token_count()
        print(f"手動コンテキスト圧縮完了 (圧縮後トークン数: {token_after}, L1: {self.context.get_layer1_token_count()}, L2: {self.context.get_layer2_token_count()})")

        return {
            "success": True,
            "message": f"コンテキストを圧縮しました（{token_before:,} → {token_after:,} トークン, L1: {self.context.get_layer1_token_count()}, L2: {self.context.get_layer2_token_count()}）",
            "token_usage": self.context.get_token_usage(),
        }

    def _process_vital_report(self, text: str) -> str:
        """応答テキストから [VITAL_REPORT: ...] タグを検出・除去する。バイタル自己申告の表示抑制用。"""
        return self._VITAL_REPORT_RE.sub('', text).rstrip()
        # 末尾に残った空行をクリーンアップ
    
    def _process_internal(self, text: str) -> str:
        """応答テキストから <internal>...</internal> タグを除去する。エージェントの内面思考の表示抑制用。"""
        return self._INTERNAL_RE.sub('', text).strip()

    def _read_salia_flag(self, section: str, default: bool = True) -> bool:
        """settings.json から salia.<section>.enabled を読む。

        record_check / declaration_check / evaluate_turn の有効判定に共通で使う。
        毎ターン settings.json を直接読むことでサーバー再起動なしに即時反映する。
        設定が無い・読めない場合は default（既定は有効）。
        """
        try:
            settings_path = Path("settings.json")
            if settings_path.exists():
                with open(settings_path, "r", encoding="utf-8") as f:
                    full = json.load(f)
                return bool(full.get("salia", {}).get(section, {}).get("enabled", default))
        except Exception:
            pass
        return default

    def _load_record_check_prompt(self) -> str:
        """次の Moonbeat に添える記録判定の文面を読み込む。

        system_prompt/RECORD_CHECK.md があればそれを優先し（設定UIから編集可能）、
        無い/空なら組み込み既定にフォールバックする。毎回読むので編集が即時反映される。
        {{agent_name}} / {{user_honorific}} は実行時の値に置換して返す。
        """
        text = ""
        try:
            path = system_prompt_dir() / "RECORD_CHECK.md"
            if path.exists():
                text = path.read_text(encoding="utf-8").strip()
        except Exception:
            text = ""
        if not text:
            text = t("agent_record_check_fallback")
        return apply_prompt_placeholders(text, self.agent_name, self.honorific)

    def _update_record_mark(self, clear: bool, set_now: bool) -> None:
        """記録判定の印（core/record_check_mark.py）を下ろす・立てる。clear が先、set_now が後。

        書き込めなかったときはログに残すだけで、ターンは止めない（問いかけが1回ずれるだけで済むため）。
        """
        try:
            if clear:
                record_check_mark.clear_mark()
            if set_now:
                record_check_mark.set_mark()
        except Exception as e:
            tlog(f"[Agent] 記録判定の印を書き込めませんでした: {e}")

    def _load_somatic_settings(self) -> tuple[dict, dict]:
        """ソマティックマーカー設定（settings.json）と Wyrd検索設定（wyrd_config.json）を読む。

        毎ターン直接読むことでサーバー再起動なしに即時反映する。無ければ空dict。
        読み込みエラーは呼び出し元の try/except で拾う想定。
        """
        sm_settings = {}
        wyrd_search_config = {}
        settings_path = Path("settings.json")
        if settings_path.exists():
            with open(settings_path, "r", encoding="utf-8") as f:
                sm_settings = json.load(f).get("salia", {}).get("somatic_marker", {})
        wyrd_config_path = config_file("wyrd_config.json")
        if wyrd_config_path.exists():
            with open(wyrd_config_path, "r", encoding="utf-8") as f:
                wyrd_search_config = json.load(f).get("search", {})
        return sm_settings, wyrd_search_config

    async def _maybe_fire_user_flashback(self, user_message: str, msg_type: str) -> tuple[str, bool]:
        """ソマティックマーカー（ユーザーロール介入版）の確率発火を試みる。

        Moonbeat以外のメッセージに対して確率発火し、発火した場合は user_message の
        末尾に flashback タグを連結して返す（context.py 側で抽出される）。

        Returns:
            (user_message, 発火したか)
        """
        if not (self.salia and msg_type not in ("moonbeat", "system") and user_message):
            return user_message, False
        try:
            from core.wyrd_network import load_graph
            sm_settings, wyrd_search_config = self._load_somatic_settings()

            if sm_settings.get("enabled", True) and self.rag_db is not None and hasattr(self.rag_db, '_ef'):
                def _embed(text):
                    return self.rag_db._ef.embed_query([text])[0]
                graph = load_graph()
                flashback_block = await self.salia.somatic_marker_for_user(
                    user_message=user_message,
                    msg_type=msg_type,
                    wyrd_graph=graph,
                    embed_fn=_embed,
                    wyrd_search_config=wyrd_search_config,
                    used_episode_ids=self.salia._used_episode_ids,
                    settings=sm_settings,
                )
                if flashback_block:
                    return f"{user_message}\n\n{flashback_block}", True
        except Exception as e:
            print(f"[Agent] ソマティックマーカーエラー: {e}")
        return user_message, False

    @staticmethod
    def _garden_answers_alone(tool_name: str) -> bool:
        """庭にいる間、庭の決まり（core/garden_mode.py の intercept）だけで答える呼び出しか。
        家の道具（庭では動かさず「家に戻ってから使えます」と返す）と leave_garden（家に戻る）が当たる。
        庭の決まりが無い・読めないときは False（いつもどおり）"""
        try:
            from core import garden_mode
            if not garden_mode.is_in_garden():
                return False
            return tool_name not in garden_mode.GARDEN_TOOLS or tool_name == "leave_garden"
        except Exception:
            return False

    async def _maybe_fire_tool_flashback(self, tc, recent_text: str) -> bool:
        """ソマティックマーカー（ツールコール介入版）の確率発火を試みる。

        発火した場合はツール実行をスキップし、フラッシュバック＋保留ツールコール情報を
        tool_result として直接登録する。呼び出し元は True が返ったら次の tc へ進む。
        """
        try:
            sm_settings, wyrd_search_config = self._load_somatic_settings()

            if (sm_settings.get("enabled", True) and self.rag_db is not None
                    and hasattr(self.rag_db, '_ef')):
                from core.wyrd_network import load_graph
                def _embed(text):
                    return self.rag_db._ef.embed_query([text])[0]
                graph = load_graph()
                flashback_text = await self.salia.somatic_marker_for_tool(
                    recent_assistant_text=recent_text,
                    tool_name=tc.name,
                    tool_arguments=json.dumps(tc.arguments, ensure_ascii=False),
                    wyrd_graph=graph,
                    embed_fn=_embed,
                    wyrd_search_config=wyrd_search_config,
                    used_episode_ids=self.salia._used_episode_ids,
                    settings=sm_settings,
                )
                if flashback_text:
                    # ツール実行をスキップしてフラッシュバック+元のツールコール情報を返す
                    original_args = json.dumps(tc.arguments, ensure_ascii=False)
                    result = (
                        f"【システムが一時停止しました】\n"
                        f"あなたのツールコールは保留されています。\n\n"
                        f"<flashback>\n{flashback_text}\n</flashback>\n\n"
                        f"保留されたツールコール：\n"
                        f"- ツール名: {tc.name}\n"
                        f"- 引数: {original_args}\n\n"
                        f"この記憶を踏まえて、本当にこの内容で実行しますか？"
                        f"問題なければ再度同じツールコールを行ってください。"
                        f"変更したい場合は別のツールコールを行ってください。"
                        f"やめる場合はそのまま発言を続けてください。"
                    )
                    # ツール実行をスキップしてtool_resultを直接登録
                    self.context.add_tool_result(tc.id, result)
                    if self.logger:
                        self.logger.log_tool_result(tc.name, f"[ソマティックマーカー発火] {result[:200]}")
                    return True
        except Exception as e:
            print(f"[Agent] ツールソマティックマーカーエラー: {e}")
        return False

    async def _call_llm_with_interrupt(self, messages: list, *,
                                       on_stream_event=None,
                                       frequency_penalty_override=None,
                                       is_background: bool = False):
        """LLMを呼び出す（中断フラグ監視＋ストリーミング配信付き）。

        asyncio.Taskとして実行し、0.3秒ごとに中断フラグをチェックする。
        ストリーミング配信: コールバックが渡され、config で無効化されていなければ
        chat_streamed を使い、サニタイズ済みのテキスト断片をUIへリアルタイムに流す。
        戻り値の LLMResponse は chat() と完全に同形なので、以降の処理は共通。

        Returns:
            LLMResponse。中断されたときは None。ユーザー会話なら直近のやり取りを
            ロールバックしてから返す。裏の処理（is_background）なら履歴はそのまま
            （届いていた通知を残す。後始末は process_message の _stopped_by_owner）。
            以前は裏の処理の中断で None を返さず、キャンセル済みタスクの result() を
            取りに行って CancelledError が上まで飛んでいた（通知の ack が付かず二重に届く）。
        """
        import asyncio

        # このターンの担当。耳を借りている間だけ耳のモデル、普段は self.llm（core/ear.py）
        llm = self._turn_llm or self.llm

        streaming_enabled = bool(on_stream_event) and \
            self.context.config.get("llm", {}).get("streaming", True)

        if streaming_enabled:
            import uuid
            stream_id = uuid.uuid4().hex[:12]  # ツールループの周回ごとに別ストリーム
            sanitizer = StreamSanitizer()
            stream_begun = False

            async def _on_delta(fragment: str):
                nonlocal stream_begun
                safe = sanitizer.feed(fragment)
                if not safe:
                    return
                if not stream_begun:
                    stream_begun = True
                    await on_stream_event({"event": "begin", "stream_id": stream_id})
                await on_stream_event({"event": "delta", "stream_id": stream_id, "text": safe})

            async def _on_stream_reset():
                # 簡体字リトライ等での再生成開始。UI側は吹き出しを空に戻す
                nonlocal sanitizer
                sanitizer = StreamSanitizer()
                if stream_begun:
                    await on_stream_event({"event": "reset", "stream_id": stream_id})

        # ダッシュボードの状態表示用に、この呼び出しにだけ観測口を付ける（Task は作られた時点の文脈を引き継ぐ）。
        # 付けたままにすると、後の Salia・読点の打ち直し等の呼び出しまで「返事待ち」に数えてしまうので、作ったらすぐ外す
        from core.llm import set_call_observer, reset_call_observer
        activity.set_phase(activity.WAITING)
        _obs_token = set_call_observer(activity.llm_observer)
        try:
            if streaming_enabled:
                llm_task = asyncio.create_task(llm.chat_streamed(
                    messages, tools=get_tool_definitions(),
                    frequency_penalty_override=frequency_penalty_override,
                    on_delta=_on_delta, on_stream_reset=_on_stream_reset))
            else:
                llm_task = asyncio.create_task(llm.chat(messages, tools=get_tool_definitions(), frequency_penalty_override=frequency_penalty_override))
        finally:
            reset_call_observer(_obs_token)

        while not llm_task.done():
            if self.processing_lock and self.processing_lock.interrupt_flag:
                self.processing_lock.interrupt_flag = False  # シグナルを消費
                llm_task.cancel()
                try:
                    await llm_task
                except asyncio.CancelledError:
                    pass
                if streaming_enabled and stream_begun:
                    # 流しかけの吹き出しを閉じる（直後の中断応答で置換される）
                    await on_stream_event({"event": "end", "stream_id": stream_id, "aborted": True})
                if not is_background:
                    self.context.remove_last_exchange()
                return None
            await asyncio.sleep(0.3)

        response = llm_task.result()

        if streaming_enabled:
            # サニタイザの保留分（タグ未成立で保留していた本文）を吐き出して閉じる
            tail = sanitizer.flush()
            if tail:
                if not stream_begun:
                    stream_begun = True
                    await on_stream_event({"event": "begin", "stream_id": stream_id})
                await on_stream_event({"event": "delta", "stream_id": stream_id, "text": tail})
            if stream_begun:
                await on_stream_event({"event": "end", "stream_id": stream_id})

        # --- 読点の打ち直し（core/touten_polish.py） ---
        # 画面に出す前・ツールを実行する前・履歴に積む前に、本文とツール引数の読点だけを整える。
        # ストリーミングでは原文が先に流れ、最終の response イベントで整え版に差し替わる。
        # 読点以外は一字も変えない（採用条件で保証）。失敗は原文のまま。柚月には何も見せない
        polisher = getattr(self, "touten_polisher", None)
        if polisher is not None and getattr(polisher, "enabled", False) and response is not None:
            activity.set_phase(activity.POLISHING)
            try:
                await polisher.polish_response(
                    response,
                    should_stop=lambda: bool(self.processing_lock and self.processing_lock.interrupt_flag))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                tlog(f"[Touten] 読点の打ち直しで例外（原文のまま）: {e}")

        return response

    async def _call_llm_recovering_images(self, messages: list, *,
                                          on_stream_event=None,
                                          frequency_penalty_override=None,
                                          is_background: bool = False):
        """_call_llm_with_interrupt を呼び、API が画像を受け付けなかったら履歴を直して送り直す。

        壊れた画像（途中で切れた PNG・中身が画像でない等）が会話履歴に入ると API は 400 で弾き、
        残したままだと次の呼び出しでも同じ画像でまた弾かれて、柚月の会話が止まり続ける。
        see_image やサテライト経由の画像はターンの巻き戻し（turn_had_image）の対象外なので、
        とくに抜け出せなかった。API がどの画像かを教えてくれるので（core/llm.py の ImageRejectedError）、
        履歴のその画像だけを一文に差し替え（ContextBuilder.replace_rejected_images）、組み立て直して送り直す。

        1回で直るのは1通の中の画像なので、何枚か壊れていても抜けられるよう送り直しは8回まで。
        差し替える場所が見つからない・8回で直らないときは、元の例外をそのまま投げる（従来どおり）。
        次のターンでまた続きから直していける。

        送信口の関所が「窓に収まらない」（ContextBudgetExceeded）と止めたときは、生ターンを
        緊急の止める線まで畳んで組み立て直し、1回だけ送り直す（docs/CONTEXT_GUARD_DESIGN.md）。

        Returns:
            (response, messages)。送り直した場合の messages は組み立て直した後のもの。
            response が None なのは _call_llm_with_interrupt と同じく中断されたとき。
        """
        from core.llm import ImageRejectedError, ContextBudgetExceeded

        max_retry = 8
        budget_retried = False
        attempt = 0
        while True:
            try:
                response = await self._call_llm_with_interrupt(
                    messages,
                    on_stream_event=on_stream_event,
                    frequency_penalty_override=frequency_penalty_override,
                    is_background=is_background)
                if response is not None and self._turn_llm is not None:
                    # 耳のモデルから応答が返った。実際に音として送った参照だけを「聴いた」にする
                    # （ファイルを読めず一文で送った参照や、まだ送っていない参照は「聴いた」にしない）
                    from core import ear
                    ear.confirm_heard(messages, self.context.conversation_history, self._ear_turn_id)
                return response, messages
            except ContextBudgetExceeded as e:
                # 送信口の関所（または API）が「窓に収まらない」と止めた。
                # 生ターンを緊急の止める線まで畳み、組み立て直して**1回だけ**送り直す。
                # 2回目も収まらなければそのまま投げる（柚月には見せない。インフラの異常は
                # カノン側で受ける。CLAUDE.md「柚月に見せる文字列の書き方」）。
                if budget_retried:
                    if self._turn_llm is not None:
                        # 耳のモデルの窓に畳んでも収まらない。耳を返して普段の LLM で続ける
                        messages = await self._ear_fallback(e)
                        budget_retried = False
                        continue
                    tlog(f"[Agent] 畳んで送り直しても窓に収まりませんでした: {e}")
                    raise
                budget_retried = True
                tlog(f"[Agent] 窓に収まらないため、生ターンを畳んで送り直します: {e}")
                if self.logger:
                    self.logger.log_full_event("context_budget_exceeded", {
                        "needed": e.needed, "limit": e.limit,
                        "from_api": e.original is not None,
                        "error": str(e)[:300],
                    })
                await self._compress_if_needed(force=True)
                messages = self.context.build_messages()
                await self._update_debug_context(messages, is_input=True)
                continue
            except ImageRejectedError as e:
                replaced = self.context.replace_rejected_images(messages, e.message_index, e.image_index)
                if not replaced or attempt >= max_retry:
                    tlog(f"[Agent] API が受け付けなかった画像を直せませんでした"
                         f"（messages[{e.message_index}] image[{e.image_index}]・差し替え{replaced}枚・"
                         f"{attempt + 1}回目）: {e}")
                    raise e.original
                tlog(f"[Agent] API が受け付けなかった画像 {replaced} 枚を履歴で差し替えて送り直します"
                     f"（messages[{e.message_index}] image[{e.image_index}]・{attempt + 1}回目）")
                if self.logger:
                    self.logger.log_full_event("image_rejected", {
                        "message_index": e.message_index,
                        "image_index": e.image_index,
                        "replaced": replaced,
                        "error": str(e)[:300],
                    })
                # ここでは保存しない。送り直しが中断・失敗してターンが巻き戻されると
                # （remove_last_exchange はメモリだけを戻す）、保存済みの側にだけ取り消したはずの
                # 発言が残り、再起動で戻ってきてしまうため。差し替えは次の通常の保存で残る。
                messages = self.context.build_messages()
                await self._update_debug_context(messages, is_input=True)
                attempt += 1
            except Exception as e:
                # 耳のモデルが応答を返さなかった（入力検査・通信断・429・5xx・時間切れ等）。
                # 耳を返して、このターンの続きは普段の LLM で送り直す。住人に再試行の責任を負わせない。
                # 普段の LLM の失敗はこれまで通りそのまま上へ投げる。
                if self._turn_llm is None:
                    raise
                # 429（短時間のトークン量の上限）は待てば通る。耳のターンは全文脈を続けて送るので当たりやすい。
                # 住人には見せずに、少し待って同じ messages を送り直す（回数は設定。尽きたら耳を返す）
                if getattr(e, "status_code", None) == 429 or "429" in str(e)[:40]:
                    from core import ear
                    _cfg = ear.load_ear_config()
                    ear_429 = self.__dict__.get("_ear_429_count", 0)
                    if ear_429 < int(_cfg.get("retry_429", 2) or 0):
                        self._ear_429_count = ear_429 + 1
                        wait = float(_cfg.get("retry_429_wait", 35) or 35)
                        tlog(f"[Ear] 429 のため {wait:.0f} 秒待って送り直します（{ear_429 + 1}回目）")
                        if self.logger:
                            self.logger.log_full_event("ear_retry_429", {"count": ear_429 + 1, "wait": wait})
                        await asyncio.sleep(wait)
                        continue
                messages = await self._ear_fallback(e)

    # ------------------------------------------------------------------
    # 耳（core/ear.py・docs/GEMINI_EAR_DESIGN.md）
    # ------------------------------------------------------------------

    # 音のぶんとして空けておく枠（トークン）。3時間の音でも 8 万弱。普段の曲なら 2 千前後
    _EAR_AUDIO_RESERVE = 30_000

    def _text_for_memory(self, content) -> str:
        """要約・圧縮の入力用の本文。音の参照（core/ear.py）を「聴いた／まだ耳に届いていない」の一文として読む。

        context がその読み方を持っていなければ（古い差し替え・テスト用の context）、従来の本文の取り出しを使う。
        """
        reader = getattr(self.context, "_get_text_with_audio_notes", None) or self.context._get_text_from_content
        return reader(content)

    async def _borrow_ears(self, on_system_message=None) -> tuple:
        """このターンの担当を耳のモデルに替える。戻り値は (借りられたか, 住人に返す文)。

        - 耳のモデルの数え方で文脈を数え、その窓に収まらないときは**既存の圧縮を先に走らせる**
          （畳むのはいつもの仕組み・担当は普段の LLM のまま。耳のためだけの別の削り方はしない）。
        - 畳んでも収まらない・耳が使えない状態のときは借りずに、道具を主語にした文を返す。
          数字・窓・使用率は住人に見せない。
        """
        # 替えられたときの文は返さない（呼ぶのは listen だけで、そのときは音の封筒をそのまま渡すため）。
        # 替えられなかったときだけ、住人に返す文を添える
        if self._turn_llm is not None:
            return True, ""
        try:
            from core import ear
            # 借りるたびに作り直す（設定でモデルを差し替えたら次のターンから効く。温度と出力枠も
            # その時点の普段の LLM に合わせる。数える部品は core/ear.py が使い回す）
            self._ear_llm = ear.create_ear_provider(self.llm)
            provider = self._ear_llm
            if provider is None:
                tlog("[Ear] 耳が使える状態ではありません（設定が無効か、鍵がありません）")
                return False, t("ear_unavailable", honorific=self.honorific)

            def _needed() -> int:
                counter = provider.token_counter
                n = counter.count_messages(self.context.build_messages())
                n += counter.count_text(json.dumps(get_tool_definitions(), ensure_ascii=False))
                return n + int(getattr(provider, "max_tokens", 0) or 0) + self._EAR_AUDIO_RESERVE

            getter = getattr(provider, "context_limit_getter", None)
            limit = int(getter() or 0) if getter else 0
            if limit > 0:
                needed = await asyncio.to_thread(_needed)
                if needed > limit:
                    tlog(f"[Ear] 耳のモデルの窓に収まらないため、先に圧縮します（必要 {needed:,} / 窓 {limit:,}）")
                    await self._compress_if_needed(force=True)
                    needed = await asyncio.to_thread(_needed)
                if needed > limit:
                    tlog(f"[Ear] 畳んでも耳のモデルの窓に収まりませんでした（必要 {needed:,} / 窓 {limit:,}）。借りずに続けます")
                    if self.logger:
                        self.logger.log_full_event("ear_declined", {"needed": needed, "limit": limit})
                    return False, t("ear_unavailable", honorific=self.honorific)

            import uuid
            self._ear_turn_id = uuid.uuid4().hex[:12]
            self._ear_429_count = 0
            self.context.audio_live_turn = self._ear_turn_id
            self._turn_llm = provider
            tlog(f"[Ear] このターンの担当を {provider.model} に替えました")
            if self.logger:
                self.logger.log_full_event("ear_borrowed", {"model": provider.model, "turn": self._ear_turn_id})
            if on_system_message:
                # カノン向けの画面表示（履歴には残らない）。最初の応答まで 1 分ほどかかることがある
                await on_system_message(t("ear_ui_borrowed"))
            return True, ""
        except Exception as e:
            tlog(f"[Ear] 耳を借りる途中で失敗しました（普段の LLM のまま続けます）: {type(e).__name__}: {e}")
            self._release_ears("borrow_error")
            return False, t("ear_unavailable", honorific=self.honorific)

    def _release_ears(self, reason: str = "turn_end") -> None:
        """耳を返す（担当を普段の LLM に戻す）。何度呼んでもよい。例外を投げない。"""
        try:
            was = self._turn_llm
            self._turn_llm = None
            self._ear_turn_id = None
            if getattr(self.context, "audio_live_turn", None) is not None:
                self.context.audio_live_turn = None
            if was is not None:
                # 耳のターンのために Gemini へ預けた文脈を消す（裏で走らせる。消せなくても期限で消える）
                from core import ear
                ear.schedule_close(was)
                tlog(f"[Ear] 担当を普段の LLM に戻しました（{reason}）")
                if self.logger:
                    self.logger.log_full_event("ear_released", {"reason": reason})
        except Exception as e:
            self._turn_llm = None
            tlog(f"[Ear] 耳を返す処理で例外（担当は戻しました）: {e}")

    async def _ear_fallback(self, error: Exception) -> list:
        """耳のモデルが応答を返さなかったとき: 耳を返し、住人に一言添えて、組み立て直した messages を返す。

        まだ耳のモデルに届いていなかった音の参照は heard=False のまま残るので、履歴の一文は
        「まだ耳に届いていません」になる（聴いたことにするのは core/ear.py の confirm_heard だけ）。
        """
        tlog(f"[Ear] 耳のモデルが応答を返しませんでした。普段の LLM で続けます: {type(error).__name__}: {str(error)[:300]}")
        if self.logger:
            self.logger.log_full_event("ear_failed", {"error_type": type(error).__name__,
                                                      "error": str(error)[:500]})
        self._release_ears("error")
        notice = t("ear_failed_notice", honorific=self.honorific)
        self.context.add_system_notice(notice)
        if self.logger:
            self.logger.log_system_notice("ear_failed", notice)
        messages = self.context.build_messages()
        await self._update_debug_context(messages, is_input=True)
        return messages

    def _add_tool_result_with_notice(self, tc, result, loop_idx: int, last_valid_text: str) -> None:
        """ツール結果を会話履歴に登録する。

        2周目以降は「発言は既に届いている」旨のsystem_noticeを添える。
        see_imageの結果（__see_image__ JSON）はツール結果をテキストのみとし、
        画像をマルチモーダルuserメッセージとして別途コンテキストに追加する。
        """
        import json as _json
        notice = (
            "（※ここまでの発言は既に届いています。同じことを繰り返す必要はありません。続きがあれば自然に続けてください）"
            if loop_idx > 0 and last_valid_text
            else ""
        )
        try:
            parsed = _json.loads(result)
            if isinstance(parsed, dict) and parsed.get("__hear_audio__"):
                # listen の封筒。画像と同じく「文字の tool 結果 ＋ 直後の user メッセージ」で渡すが、
                # 履歴に置くのは音そのものではなく軽い参照（core/ear.py）。耳を借りているこのターンの
                # 間だけ、送る直前に本物の音に描き替わる。ターンが終われば一文になる。
                from core import ear
                info = parsed["info"]
                ref = ear.make_audio_ref(info, self._ear_turn_id or "")
                _head = f"[listen結果] {parsed.get('question') or t('ear_default_question')}"
                _len = ear.describe_seconds(info.get("seconds") or 0)
                _head += f"\n（音の出所: {info['path']}" + (f" / 長さ: {_len}" if _len else "") + "）"
                self.context.add_tool_result(tc.id, t("ear_listen_result"), system_notice=notice)
                self.context.conversation_history.append(
                    {"role": "user", "content": [{"type": "text", "text": _head}, ref]})
                return
            if isinstance(parsed, dict) and parsed.get("__see_image__"):
                # 先に画像メッセージを組み立てる。キー欠落で落ちても
                # ツール結果を二重登録しないため（add_tool_result はこの後で呼ぶ）。
                # 本文に出所（URL / workspace相対パス）を書き残す。
                # 直近N枚より古い画像は送信時・保存時にプレースホルダへ置き換わるが、
                # この一行が残っていれば「何を見たか」が分かり、see_image で開き直せる。
                _src = parsed.get("source") or ""
                _head = f"[see_image結果] {parsed['question']}"
                if _src:
                    _head += f"\n（画像の出所: {_src}"
                    # 部分拡大したときは、どこを見たかも残す。全体像と見比べたり、
                    # 隣を見たくなったときに、同じ出所へ別の region を指定し直せる。
                    if parsed.get("region"):
                        _head += f" / 拡大した範囲: {parsed['region']}"
                    _head += "）"
                # このターンで見た絵として控える。ターンの最後に、柚月がそのとき言ったことを
                # この絵に結びつける（core/picture_memory.py）。
                if _src:
                    if not hasattr(self, "_turn_image_sources"):
                        self._turn_image_sources = []
                    if _src not in self._turn_image_sources:
                        self._turn_image_sources.append(_src)
                image_message = {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": _head},
                        {"type": "image_url", "image_url": {"url": parsed["image_url"]}}
                    ]
                }
                # ツール結果はテキストのみ（画像は別途userメッセージとして追加）。
                # run_program が画像を添えた場合は、サテライトの通常出力が text に入っている。
                _text = parsed.get("text") or "画像を取得しました。確認してください。"
                self.context.add_tool_result(tc.id, _text, system_notice=notice)
                self.context.conversation_history.append(image_message)
                return
        except (ValueError, KeyError):
            pass
        # see_image の封筒なのに解析できなかった場合、result には画像のbase64が
        # そのまま入っている。これを本文として積むと数十万トークンに膨れてコンテキストが
        # 壊れるため、短いメッセージに置き換えて「見られなかった」ことだけを伝える。
        if isinstance(result, str) and '"__see_image__"' in result[:100]:
            tlog("[Agent] see_image の結果を解析できませんでした（base64は破棄）")
            self.context.add_tool_result(
                tc.id, "画像を取得しましたが、結果を読み取れなかったため見ることができませんでした。",
                system_notice=notice)
            return
        self.context.add_tool_result(tc.id, result, system_notice=notice)

    def _record_picture_thought(self, text: str) -> None:
        """このターンで絵を見ていたなら、柚月がそのとき言ったことをその絵に結びつける。

        絵だけを覚えても「そのとき何を思ったか」が無ければ思い出にならない、という考え方。
        柚月に記録の手間を負わせないため、応答テキストをそのまま拾う（原本は会話ログにある）。
        """
        sources = getattr(self, "_turn_image_sources", None)
        if not sources or not text:
            return
        try:
            from core import picture_memory
            picture_memory.record_thought(str(self.memory.workspace), sources, text)
        except Exception as e:
            tlog(f"[Agent] 絵の記憶への書き込みに失敗しました（会話は続行）: {e}")
        finally:
            self._turn_image_sources = []

    @staticmethod
    def _summarize_image_envelope(tc, result: str, max_text: Optional[int] = 500) -> str:
        """画像封筒からログ・UI 向けの文字列を作る（base64 は含めない）。

        max_text は添えられた本文の上限文字数。UI 向けは 500、生ログ向けは None（全文）。
        """
        import json as _json
        try:
            parsed = _json.loads(result)
            src = parsed.get("source") or tc.arguments.get("source", "不明")
            text = parsed.get("text")
            if text:
                body = str(text) if max_text is None else str(text)[:max_text]
                return f"{body}\n[image → {src}]"
            return f"{tc.name} → {src}"
        except Exception:
            return f"{tc.name} → {tc.arguments.get('source', '不明')}"

    async def process_message(self, *args, **kwargs) -> str:
        """1ターンを処理する（本体は _process_message_impl）。

        ここは耳（core/ear.py）を必ず返すための出口。通常終了・停止ボタン・例外・裏の処理の中断・
        キャンセルのどれで抜けても、finally で担当を普段の LLM に戻す。
        次のターンは何もしなくても普段の LLM で始まる。
        """
        # ダッシュボードの状態表示（core/activity.py）。柚月には何も見せない
        activity.turn_begin(kwargs.get("msg_type", "user"))
        ok = False
        try:
            result = await self._process_message_impl(*args, **kwargs)
            ok = True
            return result
        finally:
            self._release_ears("turn_end")
            activity.turn_end(ok=ok)

    async def _process_message_impl(self, user_message: str,
                               image: str = None,
                               images: Optional[list] = None,
                               files: Optional[list] = None,
                               on_tool_call: Optional[Callable] = None,
                               on_system_message: Optional[Callable[[str], None]] = None,
                               on_intermediate_text: Optional[Callable] = None,
                               on_stream_event: Optional[Callable] = None,
                               is_background: bool = False,
                               frequency_penalty_override: Optional[float] = None,
                               msg_type: str = "user") -> str:

        
        """
        ユーザーメッセージを受け取り、LLMとの対話ループ（ツール実行含む）を経て最終応答を返す。

        これがエージェントのメインループであり、以下のサイクルを繰り返す:
          コンテキスト構築 → LLM呼び出し → 応答解析 → (ツール実行 → 再度LLM呼び出し) → 最終テキスト応答

        Args:
            user_message: ユーザーからのメッセージテキスト
            image: 画像データURL（data:image/...;base64,...）またはNone（後方互換の単一画像）
            images: 画像データURLのリスト（複数画像添付）
            files: 添付テキストファイルのリスト。各要素は {"name", "content"} の dict
            on_tool_call: ツール実行時のUIコールバック（ツール名・引数・結果を通知）
            on_system_message: システムメッセージのUIコールバック（自動続行通知等）
            on_intermediate_text: ツールループ中の中間テキストのUIコールバック
            on_stream_event: ストリーミング配信用コールバック。
                {"event": "begin"/"delta"/"reset"/"end", "stream_id": str, "text"?: str, "aborted"?: bool}
                を受け取る。None なら従来どおり非ストリーミングで動く
            is_background: バックグラウンド実行（スケジュールタスク/Moonbeat）であるか
            frequency_penalty_override: LLMのfrequency_penaltyを一時的に上書きする値（Moonbeat再生成時に使用）
            msg_type: メッセージ種別（"user" / "moonbeat" / "system"）。コンテキスト構築時のタグ付けに影響

        Returns:
            エージェントのテキスト応答（XMLタグ・特殊タグ除去済み）
        """
        # このターンが画像添付を含むか（エラー時のロールバック判定に使う）。
        # 画像入りメッセージがエラーで履歴に残ると、次ターン以降も同じ画像を送り続けて
        # 連鎖失敗（詰まり）になるため、画像ターンのエラー時だけ巻き戻す。
        turn_had_image = bool(image or images)
        # このターンで柚月が見た絵の出所。ターン終了時に「そのとき思ったこと」を結びつける。
        self._turn_image_sources = []

        # --- ソマティックマーカー（ユーザーロール介入版）---
        # Moonbeat以外のメッセージに対して確率発火する。
        # turn_somatic_fired はこのターンで既に発火したかのフラグ（tool版と1ターン1回を共有）
        user_message, turn_somatic_fired = await self._maybe_fire_user_flashback(user_message, msg_type)

        # --- バイタル状態の更新とプロンプト生成 ---
        if self.vital_manager:
            self.vital_manager.update_stamina()
            self.context._pending_vital_prompt = self.vital_manager.get_vital_prompt()
        else:
            self.context._pending_vital_prompt = ""

        # --- 記録判定（書き留める問いかけ）---
        # 道具を使って何も書き留めなかったターンがあれば、ターンの終わりに印を立て
        # （core/record_check_mark.py）、次の Moonbeat に RECORD_CHECK.md の文面を添える。
        # 以前はそのターンの中で内省のステップを1回挟んでいたが、空振りの回も全文脈の
        # LLM 呼び出しが1回増えていたので、Moonbeat に載せる形にした（2026-11-06）。
        record_check_enabled = self._read_salia_flag("record_check") and msg_type != "system"
        record_check_shown = False      # この Moonbeat に問いかけを載せたか（ターンの終わりに印を下ろす）
        record_prompt = ""
        if record_check_enabled and msg_type == "moonbeat" and record_check_mark.is_set():
            record_prompt = self._load_record_check_prompt()
            self.context._pending_record_notice = record_prompt
            record_check_shown = True

        # ユーザーメッセージを会話履歴に追加（時刻・天気・self_memo等のシステム情報が自動注入される）
        self.context.add_user_message(user_message, image=image, msg_type=msg_type,
                                      images=images, files=files)
        # チャットに貼られた絵も「見た絵」。保存先の相対パスを控える（context が置いていく）
        self._turn_image_sources.extend(
            getattr(self.context, "_last_saved_image_sources", None) or [])

        # ユーザーメッセージをフルログに記録（種別も添える。ログビューアが
        # 外部通知（external）をご主人様の発言と見分けてマーカーで描くため）
        if self.logger:
            self.logger.log_user_message(user_message, msg_type=msg_type)
            # 添えた事実と文面を Raw ログに残す（文面は設定UIから変わりうるので全文）
            if record_check_shown:
                self.logger.log_system_notice("record_check", record_prompt)

        # --- ツールループ用の状態変数 ---
        tool_log_parts = []                # チャットログ用のツール実行記録
        tool_calls_this_turn = []  # 追加
        consecutive_tool_call_count = 0    # 同一ツール呼び出しの連続回数（無限ループ検知用）
        last_tool_sig = None               # 前回のツール呼び出しシグネチャ（名前+引数のハッシュ）
        life_actions_this_turn = set()     # このターンで実行済みのlife_actionアクション名（同一行動の連打防止）
        note_quill_used_this_turn = False  # note_quill（雑記帳）は1ターン1回まで（同一内容の連投防止）
        guard_block_count = 0              # 1ターン1回制限でブロックした累積回数（縮退ループ保護用）

        # --- 記録判定の印を立てるかどうかの材料 ---
        record_program_used = False     # このターンで記録サテライト（手紙/雑記帳/好悪）を使ったか（使っていれば印を立てない）
        tools_used_this_turn = False    # このターンで1回でもツールを実行したか（logger有無に依存しない判定）

        # --- 「宣言だけして実行せず終わる」検知の発火フラグ（1ターン1回まで） ---
        # ツール呼び出し無しの最終応答に has_unfulfilled_declaration が当たったら、
        # 「やるか・やらないか決めて」と促すsystem_noticeを1回だけ注入して再ターンを回す。
        # 2回目以降は無限ループ回避のため発火させない。
        # settings.json で無効化されていれば最初から True にして発火を完全スキップする。
        declaration_check_enabled = self._read_salia_flag("declaration_check") and msg_type != "system"
        declared_action_checked = not declaration_check_enabled

        async def _stopped_by_owner() -> str:
            """裏の処理（Moonbeat・通知）の途中でご主人様の発言が届いたときの終わり方。

            履歴には何も足さない。届いていた通知はそのまま残り、直後にご主人様の発言が
            並ぶので、柚月は両方を一度に読んで自分の順番で返せる（この並びは 2026-09-06 と
            09-12 にも履歴にあり、そのまま会話が続いている）。
            以前は「【処理中断】ご主人様がお呼びのため…」を柚月の発言として履歴に残していた。
            仕組みの都合の文を柚月の口に入れる形だったのでやめた（2026-09-14）。
            本当に途中だった作業（ツールを動かしていた）があるときだけ、次に届く本文に
            一言添える。主語は道具側で、続きを急かさない。
            """
            if tools_used_this_turn:
                self.context._pending_system_notice = t("agent_interrupted_bg_note", honorific=self.honorific)
            if self.logger:
                self.logger.log_full_event("background_interrupted", {
                    "msg_type": msg_type, "tools_used": tools_used_this_turn})
            # 画面だけの目印（📅 マーカーと同じ扱い・履歴には残らない）
            if on_intermediate_text:
                await on_intermediate_text(t("agent_interrupted_bg_marker", honorific=self.honorific))
            return ""

        # === メインツールループ ===
        # LLMがツール呼び出しを返す限りループし、テキスト応答が返ったら終了する
        try:
            last_valid_text = ""  # ツールループ中に得られた最後の有効なテキスト応答

            for loop_idx in range(MAX_TOOL_LOOPS):
                # --- 中断チェック: 処理中断シグナルが立っていたら即終了 ---
                if self.processing_lock and self.processing_lock.interrupt_flag:
                    self.processing_lock.interrupt_flag = False  # シグナルを消費
                    if is_background:
                        # 裏の処理の中断: 履歴には何も足さず静かに終わる
                        return await _stopped_by_owner()
                    # ユーザー会話の中断: 直近のやり取りを履歴から削除してロールバック
                    self.context.remove_last_exchange()
                    return t("agent_interrupted")

                # --- ループ残り回数警告: 残り5回で警告メッセージを注入 ---
                if loop_idx == MAX_TOOL_LOOPS - 5:
                    warning_msg = t("agent_system_warning")
                    self.context.add_system_notice(warning_msg)
                    if self.logger:
                        # user_message で記録すると Raw ログ上は新しいターンに見えてしまうので
                        # system_notice として残す
                        self.logger.log_system_notice("loop_warning", warning_msg)

                # --- 送る直前の緊急判定 ---
                # 判定は「ツール結果を積んだ後」「ターンの終わり」にもあるが、それだけだと
                # 新しい発言（添付・知らせ・内省の促し等）を積んでから送るまでに隙間が残る。
                # 送る直前にも通す（2026-09-19。最後の砦は core/llm.py の送信口の関所）。
                if self.context.needs_emergency_compression():
                    tlog(f"[Agent] 送る前にコンテキスト圧縮を実行します (loop_idx={loop_idx})")
                    await self._compress_if_needed()

                # --- コンテキスト構築: システムプロンプト + 記憶 + 会話履歴をmessagesリストに変換 ---
                messages = self.context.build_messages()

                # デバッグ用にコンテキスト情報を保存・配信（ツール定義分のトークン数も含む）
                # is_input=True: これは「実際にLLMへ送る入力」なので、入力スナップショットとして凍結保存する。
                await self._update_debug_context(messages, is_input=True)

                # --- LLM呼び出し（中断フラグ監視・ストリーミング配信付き） ---
                # API が壊れた画像を受け付けなかったときは、履歴のその画像を一文に差し替えて送り直す
                # （残すと次の呼び出しでも同じ画像で弾かれ、会話が止まり続けるため）。
                response, messages = await self._call_llm_recovering_images(
                    messages,
                    on_stream_event=on_stream_event,
                    frequency_penalty_override=frequency_penalty_override,
                    is_background=is_background)
                if response is None:
                    if is_background:
                        # 裏の処理の中断（履歴はそのまま）
                        return await _stopped_by_owner()
                    # ユーザー会話の中断（ロールバック済み）
                    return t("agent_interrupted")

                # --- LLMのキャッシュヒット状況をログに記録（プロンプトキャッシュの効果測定用） ---
                usage = response.raw.get("usage", {})
                by_ear = self._turn_llm is not None
                if usage and self.logger:
                    if by_ear:
                        # 耳のモデルが担当した呼び出し。あとで口調や日付の取り違えを調べるとき、
                        # 耳が話した回を分けて原文と突き合わせられるように残す（住人には見せない）
                        _details = usage.get("prompt_tokens_details") or {}
                        self.logger.log_full_event("ear_call", {
                            "model": getattr(self._turn_llm, "model", ""),
                            "prompt": usage.get("prompt_tokens", 0),
                            "cached": _details.get("cached_tokens", 0) or 0,
                            "audio": _details.get("audio_tokens", 0) or 0,
                            "completion": usage.get("completion_tokens", 0),
                        })
                    else:
                        self.logger.log_full_event("llm_usage", {
                            "cache_hit": usage.get("prompt_cache_hit_tokens", 0),
                            "cache_miss": usage.get("prompt_cache_miss_tokens", 0),
                            "completion": usage.get("completion_tokens", 0),
                        })
                if usage and by_ear and self.vital_manager:
                    # スタミナは「前回の入力トークン数との差」で減る。耳のモデルは数え方が違い
                    # （住人の文脈は約1割少なく数わる）、そのまま渡すと普段の LLM に戻った瞬間に
                    # 約 9 万トークン増えたように見えて住人が不当に疲れる。耳の呼び出しでは
                    # 入力側を前回の値のままにして、出力ぶんだけを数える。
                    usage = dict(usage)
                    usage["prompt_tokens"] = self.vital_manager.data.get("_last_prompt_tokens", 0)
                    response.raw["usage"] = usage

                # --- トークン使用量をVitalManagerに蓄積（スタミナ計算用） ---
                if self.vital_manager:
                    usage = response.raw.get("usage", {})
                    if usage:
                        self.vital_manager.add_token_usage(usage)

                # =====================================================
                # ケース1: ツール呼び出しがない場合 → テキスト応答として処理
                # =====================================================
                if not response.tool_calls:
                    raw_text = response.content or ""

                    # DeepSeek prefill対応: レスポンスにprefill部分が含まれない場合があるので結合
                    if self.context._pending_prefill:
                        raw_text = self.context._pending_prefill + raw_text
                        self.context._pending_prefill = ""

                    # ツールXMLタグ・特殊タグの除去
                    clean_text = strip_tool_xml(raw_text)

                    # バイタル関連タグのパースと除去
                    if self.vital_manager:
                        clean_text = self._process_vital_report(clean_text)
                        clean_text = self._process_internal(clean_text)
                        # 使用量を記録してスタミナを再計算
                        usage = response.raw.get("usage", {})
                        if usage:
                            self.vital_manager.add_token_usage(usage)
                        self.vital_manager.update_stamina()

                    # 応答を会話履歴に追加し、状態を永続化
                    self.context.add_assistant_message(raw_text)
                    self._record_picture_thought(raw_text)
                    self.context.save_state()
                    # 最終発言を履歴に入れた直後に最新化（DEBUGの最新ビュー＝次ターンに入るコンテキストを反映）。
                    # is_input=False なので入力スナップショット（直前発言を生んだ入力）は据え置かれる。
                    await self._update_debug_context()

                    # === 「宣言だけして未実行」検知の注入（1ターン1回まで） ===
                    # 「雑記帳に書いてみようと思います」「残しておきます」のように行動を宣言したのに
                    # 実際にはツールを呼ばずに終わろうとしている場合、再ターンを促す。
                    # 1ターン1回限定 (declared_action_checked) なので、ループ化はしない。
                    if (not declared_action_checked
                            and has_unfulfilled_declaration(clean_text)):
                        declared_action_checked = True
                        # 本文の吹き出しをここで確定保存させる。これをしないと、この後の再ターンの
                        # ストリームが本文の暫定吹き出し（stream_end 待ち）を上書きしてしまう。
                        if on_intermediate_text and clean_text.strip():
                            await on_intermediate_text(clean_text)
                        notice = t("agent_declaration_notice")
                        self.context.add_system_notice(notice)
                        # Raw ログにも残す。これが無いと「LLM 呼び出し2回・発言1回」だけが残り、
                        # 柚月が何を宣言し、なぜ再ターンしたのかが後から追えない
                        # （2026-09-03 に判明。履歴には残っていたがログには無かった）。
                        if self.logger:
                            if clean_text.strip():
                                self.logger.log_assistant_message(clean_text)
                            self.logger.log_system_notice("declaration_check", notice)
                        continue

                    # --- サリア: 繰り返しチェック ---
                    # if self.salia and clean_text.strip() and msg_type == "moonbeat":
                    if False:
                        try:
                            detected, feedback = await self.salia.check_repetition(
                                self.context.conversation_history,
                                clean_text,
                            )
                            if detected and feedback:
                                # repetition_checkツールコールをダミー挿入
                                import uuid as _uuid
                                dummy_id = f"call_salia_{_uuid.uuid4().hex[:12]}"
                                self.context.conversation_history.append({
                                    "role": "assistant",
                                    "content": None,
                                    "tool_calls": [{
                                        "id": dummy_id,
                                        "type": "function",
                                        "function": {
                                            "name": "repetition_check",
                                            "arguments": "{}",
                                        }
                                    }],
                                })
                                # tool_resultとして指摘を注入
                                self.context.add_tool_result(dummy_id, feedback)
                                self.context.save_state()
                                tlog(f"[Salia] 繰り返し検出、再発言を促します")
                                # サリア介入前の発言をUIに中間テキストとして送信
                                if on_intermediate_text and clean_text.strip():
                                    await on_intermediate_text(clean_text)
                                # ループを続行して柚月に再発言させる
                                continue
                        except Exception as e:
                            tlog(f"[Salia] 繰り返しチェックエラー: {e}")

                    # --- ログ記録 ---
                    if self.logger:
                        self.logger.log_assistant_message(clean_text)
                        full_response = "\n\n".join(tool_log_parts + [clean_text]) if tool_log_parts else clean_text
                        await self.logger.log_chat_exchange(user_message, full_response)
                        # evaluate_turn.enabled が false の場合はターン情動評価をスキップする。
                        if self.salia and self._read_salia_flag("evaluate_turn"):
                            import asyncio as _asyncio
                            # 裏で走る（ターンの終わりを待たせない）。ダッシュボードには「裏で Salia の振り返り中」と出す
                            _asyncio.ensure_future(activity.background("salia", self.salia.evaluate_turn(
                                user_message=user_message,
                                assistant_message=full_response,
                                tool_calls_summary=tool_calls_this_turn,
                                rag_db=getattr(self, 'rag_db', None),
                                desire_manager=getattr(self.vital_manager, 'desire_manager', None) if self.vital_manager else None,
                                moontide=getattr(self.vital_manager, 'moontide', None) if self.vital_manager else None,
                            )))

                    # --- 応答後のコンテキスト圧縮チェック ---
                    await self._compress_if_needed()

                    # === 記録判定の印 ===
                    # 問いかけを載せた Moonbeat が終わったら下ろす（書かなかった回に毎回付き続けないように）。
                    # 道具を使ったターンなら次の Moonbeat に問いかけを載せるよう印を立てる。ただし以下は立てない：
                    #   - このターンで記録サテライト（手紙/雑記帳/好悪）を使っている
                    #   - このターンで life_action（睡眠・食事など生活行動）を実行している
                    # 問いかけの Moonbeat の中でまた道具を使えば、下ろしたあとに立て直す（次の回にまた出る）
                    if record_check_enabled:
                        self._update_record_mark(
                            clear=record_check_shown,
                            set_now=(tools_used_this_turn and not record_program_used
                                     and not life_actions_this_turn))

                    return clean_text if clean_text.strip() else last_valid_text

                # =====================================================
                # ケース2: ツール呼び出しがある場合 → ツールを実行してループ続行
                # =====================================================

                # --- 無限ループ検知: 同一のツール呼び出しが3回連続したら強制終了 ---
                current_calls_sig = "|".join([
                    f"{tc.name}:{json.dumps(tc.arguments, sort_keys=True)}"
                    for tc in response.tool_calls
                ])

                if last_tool_sig == current_calls_sig:
                    consecutive_tool_call_count += 1
                else:
                    consecutive_tool_call_count = 1
                    last_tool_sig = current_calls_sig

                # run_programは実行ごとに状態が変わりうるため無限ループ検知の対象外
                is_run_program = all(tc.name == "run_program" for tc in response.tool_calls)
                if consecutive_tool_call_count >= 3 and not is_run_program:
                    error_msg = "【システムエラー】同一のツール呼び出しが3回連続で行われたため、無限ループ保護により処理を強制終了しました。"
                    self.context.add_assistant_message(error_msg)
                    if self.logger:
                        self.logger.log_assistant_message(error_msg)
                        await self.logger.log_chat_exchange(user_message, error_msg, self.llm, getattr(self, 'rag_db', None))
                    return error_msg
                
                # --- ツール呼び出しと同時にテキスト応答がある場合（中間テキスト） ---
                if response.content and response.content.strip():
                    saved = response.content.strip()
                    saved = strip_tool_xml(saved)
                    if self.vital_manager:
                        saved = self._process_vital_report(saved)
                        saved = self._process_internal(saved)
                    last_valid_text = saved
                    if saved.strip():
                        tool_log_parts.append(f"**{self.agent_name}:** {saved}")

                    if self.logger and saved.strip():
                        self.logger.log_full_event("assistant_message", {"content": saved})
                  
                    # 中間テキストをWebSocket経由でUIにリアルタイムプッシュ
                    if on_intermediate_text and saved.strip():
                        await on_intermediate_text(saved)
                      
                # DeepSeek prefill: ツール呼び出し時もprefillバッファを消費済みとしてクリア
                if self.context._pending_prefill:
                    self.context._pending_prefill = ""

                # --- ツール呼び出しのアシスタントメッセージを会話履歴に追加 ---
                assistant_msg = {
                    "role": "assistant",
                    "content": response.content,
                    "reasoning_content": response.reasoning_content,  # 追加
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "extra_content": {
                                "google": {
                                    "thought_signature": "context_engineering_is_the_way_to_go"
                                }
                            },
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                            }
                        }
                        for tc in response.tool_calls
                    ],
                }
                self.context.add_tool_call(assistant_msg)
                tools_used_this_turn = True  # 記録判定フックの発火判定に使う（logger非依存）

                # --- 各ツールを順次実行 ---
                for tc in response.tool_calls:
                    # ツール実行前にも中断チェック
                    if self.processing_lock and self.processing_lock.interrupt_flag:
                        if not is_background:
                            self.processing_lock.interrupt_flag = False  # シグナルを消費
                            self.context.remove_last_exchange()
                            return t("agent_interrupted")

                    # ツール呼び出しをフルログに記録
                    if self.logger:
                        self.logger.log_tool_call(tc.name, tc.arguments)
                        tool_log_parts.append(f"🔧 {tc.name} → {json.dumps(tc.arguments, ensure_ascii=False)[:100]}")
                        tool_calls_this_turn.append({          # 追加
                            "name": tc.name,                   # 追加
                            "args": str(tc.arguments)[:100],   # 追加
                        })   

                    # 庭にいる間の家の道具と leave_garden は、庭の決まり（core/garden_mode.py の intercept）だけで答える。
                    # 手前の見張り（記憶の介入・雑記帳の1ターン1回・体力）を通さない。2026-11-08 朝、庭で呼んだ
                    # note_quill が雑記帳の見張りに先に断られ、柚月が「今日はもう書けない」と受け取っていた。
                    # 体力が尽きていても leave_garden で家に戻れるように、体力の見張りも外す
                    _garden_alone = self._garden_answers_alone(tc.name)

                    # --- ソマティックマーカー（ツールコール介入版）---
                    if (self.salia and not turn_somatic_fired and not _garden_alone
                            and msg_type not in ("moonbeat", "system")):
                        if await self._maybe_fire_tool_flashback(tc, last_valid_text or ""):
                            turn_somatic_fired = True
                            continue  # 次のtcへ

                    # --- life_action は同じ行動を1ターン内で繰り返さない ---
                    # （sleep確認機能の追加後、寝ようとして弾かれる→再試行を1ターン内で
                    #   延々繰り返し、雑記帳と行動ログが同一内容で溢れる暴走が起きたため）
                    # 違う行動（例: 窓を見てから寝る）なら同一ターンで複数回OK。
                    _is_life_action = (
                        tc.name == "run_program"
                        and tc.arguments.get("app_name") == "life_action"
                    )
                    _life_action_name = (
                        (tc.arguments.get("args") or {}).get("action")
                        if _is_life_action else None
                    )
                    # note_quill（雑記帳）は1ターン1回まで（同一内容の連投防止）
                    _is_note_quill = (
                        tc.name == "run_program"
                        and tc.arguments.get("app_name") == "note_quill"
                    )

                    # --- ツール実行（条件分岐） ---
                    if _garden_alone:
                        # 庭の決まりが答える（家の道具は動かさない。使用済みにも数えない）
                        activity.set_phase(activity.TOOL, label=tc.name)
                        result = await execute_tool(self.memory, tc.name, tc.arguments,
                                              scheduler=self.scheduler, rag_db=getattr(self, 'rag_db', None),
                                              secret_manager=getattr(self, 'secret_manager', None),
                                              llm=self.llm)
                    elif self.vital_manager and (self.vital_manager.data.get("stamina", 500) <= 0 or self.vital_manager.data.get("energy", 50) <= 0):
                        # 体力/エネルギー切れ: ツール実行をブロック
                        result = "うまく実行できませんでした…体力が足りないようです。少し休んでから試してみてください。"
                    elif _is_note_quill and note_quill_used_this_turn:
                        # 雑記帳をこのターンで既に書いている: 実行せず案内を返す
                        guard_block_count += 1
                        # 「1回まで」と書くと、柚月は「今日はもう書けない」と受け取る（2026-11-08 朝）。
                        # 上限の話はせず、書いた分は残っていること・次の返事なら書けることだけを伝える
                        result = (
                            "雑記帳（note_quill）には、この返事の中でさっき書いた分がもう入っています。"
                            "今回の分は、次の返事でもう一度送れば、そのまま書けます。"
                            "このまま発言を続けてください。"
                        )
                    elif (_is_life_action and _life_action_name in life_actions_this_turn
                          and not (tc.arguments.get("args") or {}).get("confirmed")):
                        # 同じ生活行動をこのターンで既に実行済み: 実行せず案内を返す。
                        # ただし confirmed:true（sleep/napの確認後の本実行）は常に通す。
                        guard_block_count += 1
                        result = (
                            f"life_action の「{_life_action_name}」はこのターンで既に実行しました。"
                            "同じ生活行動を1ターン内で繰り返すことはできません。"
                            "違う行動なら実行できますが、なければそのまま発言を続けてください。"
                        )
                    elif "__parse_error__" in tc.arguments:
                        # 引数のJSONパースに失敗していた場合。max_tokens 打ち切り（finish_reason=length）が
                        # 主因なので、柚月を責めず道具側の失敗として案内し、全文はログへ退避する。
                        _stash_broken_tool_args(tc.name, tc.arguments)
                        result = broken_tool_args_message(tc.name, tc.arguments, self.agent_name)
                    else:
                        # 通常のツール実行
                        activity.set_phase(activity.TOOL, label=tc.name)
                        result = await execute_tool(self.memory, tc.name, tc.arguments,
                                              scheduler=self.scheduler, rag_db=getattr(self, 'rag_db', None),
                                              secret_manager=getattr(self, 'secret_manager', None),
                                              llm=self.llm)
                        # 雑記帳の「このターンで書いた」印は、実際に書けたときだけ立てる。
                        # 呼んだだけで立てると、title 抜けで断られた直後の書き直しまで
                        # 「さっき書いた分がもう入っています」と断られ、何も残らない（2026-11-29 18:42）
                        if _is_note_quill and "status: success" in str(result):
                            note_quill_used_this_turn = True
                        # life_action は「実際に実行された場合のみ」当ターンの使用済みに記録する。
                        # sleep/nap の確認待ち（confirm_required・まだ寝ていない）はカウントしない。
                        # これをカウントすると、本命の confirmed:true 呼び出しがガードで弾かれ、
                        # 柚月が眠れなくなる（確認フローが壊れる）。
                        # look_far（遠くを見る）も数えない。1ターンで何か所も見て回れるように、
                        # また景色を見たターンも記録判定（書き留める問いかけ）が入るようにするため
                        # （2026-10-10 カノン了承）。
                        if (_is_life_action and _life_action_name != "look_far"
                                and not (isinstance(result, str) and "confirm_required" in result)):
                            life_actions_this_turn.add(_life_action_name)
                        # 記録サテライト（雑記帳/手紙/好悪）を使ったら控えておく。
                        # これを使ったターンは記録判定の印を立てず、立っている印もこの場で下ろす
                        # （ターンが途中で止まっても、書いたあとに問いかけが出ないように）。
                        # add_preference は confirmed:true の本実行のみカウントする（初回は再考案内で書き込まないため）。
                        if tc.name == "run_program":
                            _rec_app = tc.arguments.get("app_name")
                            if _rec_app in ("note_quill", "letter_post") or (
                                    _rec_app == "add_preference"
                                    and (tc.arguments.get("args") or {}).get("confirmed")):
                                record_program_used = True
                                if record_check_enabled:
                                    self._update_record_mark(clear=True, set_now=False)

                    # --- 耳（core/ear.py）---
                    # listen で音が届くときに、このターンの担当を耳のモデルに替える（まだ替えていなければ）。
                    # 替えるのは音が届く時点だけ。届く前に替えても何も聴けず、全文脈を送るぶんの費用だけが
                    # かかるため（2026-09-21 に先にひらく道具 open_ears を外した）。
                    # 替えられなかったときは、音を渡さずに文だけを返す。
                    if isinstance(result, str):
                        from core.tools import EAR_AUDIO_MARK
                        if EAR_AUDIO_MARK in result[:40] and self._turn_llm is None:
                            _ok, _msg = await self._borrow_ears(on_system_message)
                            if not _ok:
                                result = _msg

                    # reload_promptsツールが実行された場合、システムプロンプトを即時再読み込み
                    if result == "__reload_prompts__":
                        self.context.reload_memories()
                        result = "システムプロンプトを最新の状態に再読み込みしました。"
                        tlog("[Agent] システムプロンプトを再読み込みしました")

                    # --- ツール結果の切り詰め（残量連動 ＋ 絶対幅） ---
                    # 残りトークンの80%を文字数に換算した値と TOOL_RESULT_MAX_CHARS の
                    # 小さい方を超える結果は末尾を省く（clip_tool_result）。
                    #
                    # ただし see_image の結果（__see_image__ 封筒）だけは切り詰めない。
                    # 中身は画像のbase64で、途中で切ると封筒のJSONが壊れ、画像として
                    # 認識されずにbase64がそのまま本文テキストとして積まれてしまう。
                    # 画像なら数百トークンで済むものが数十万トークンに膨れ、
                    # コンテキスト上限を突破して会話ごと落ちる（2026-08-21 に発生）。
                    # 画像自体のサイズは handle_see_image 側の10MB上限で守られている。
                    is_see_image = isinstance(result, str) and '"__see_image__"' in result[:100]
                    if isinstance(result, str) and not is_see_image:
                        result = clip_tool_result(
                            result, self.context.get_token_count(), self.context.max_tokens,
                            tool_name=tc.name, arguments=tc.arguments,
                            # 窓は「入力＋出力の枠」で判定されるので、出力の枠を空けておく
                            reserve_tokens=int(getattr(self.llm, "max_tokens", 0) or 0),
                            # 保管に失敗したとき read_file の続きを元のファイルの位置で案内するため
                            source_loader=((lambda _p=(tc.arguments or {}).get("path"): self.memory.read_file(_p))
                                           if tc.name == "read_file" and self.memory is not None else None))

                    # --- ツール結果の登録（see_imageの画像挿入・2周目以降の注意書き含む） ---
                    self._add_tool_result_with_notice(tc, result, loop_idx, last_valid_text)

                    # ツール結果をフルログに記録（1回だけ）。**切り詰めない。**
                    # 生ログは「柚月がその場で読んだもの」の唯一の全文記録になる。Layer0 が
                    # 会話履歴からツール結果を落とした後、記事本文・読んだファイル・街の応答の
                    # 全文はここにしか残らない（以前は 500 字で切っていて、全文がどこにも
                    # 残らなかった。2026-09-07 に是正）。
                    # 画像封筒（see_image / 画像を添えた run_program）だけは base64 を落とし、
                    # 出所と添えられた本文を記録する（ログは全文、UI 向けは従来どおり 500 字）。
                    _img_summary = self._summarize_image_envelope(tc, result) if is_see_image else None
                    if isinstance(result, str) and '"__hear_audio__"' in result[:40]:
                        # listen の封筒はログ・画面では出所だけにする（封筒の JSON を見せても意味がない）
                        try:
                            _info = json.loads(result).get("info") or {}
                            _img_summary = f"listen → {_info.get('path', '')}"
                            result = _img_summary
                        except Exception:
                            pass
                    if self.logger:
                        if is_see_image:
                            log_result = self._summarize_image_envelope(tc, result, max_text=None)
                        else:
                            log_result = str(result)
                        self.logger.log_tool_result(tc.name, log_result)

                    # ツール実行結果をWebSocket経由でUIに通知
                    if on_tool_call:
                        call_result = _img_summary if _img_summary else result
                        await on_tool_call(tc.name, tc.arguments, call_result)

                    # 欲求システムへのトリガー通知（ツール実行が欲求を満たす場合がある）
                    if self.vital_manager and hasattr(self.vital_manager, 'desire_manager') and self.vital_manager.desire_manager:
                        self.vital_manager.desire_manager.on_tool_executed(tc.name, tc.arguments)
                        
                # --- 全ツール実行完了後の後処理 ---
                # 記憶ファイルの変更をリアルタイム反映（ツールがファイルを編集した可能性がある）
                self.context.reload_memories()
                # コンテキスト状態を永続化
                self.context.save_state()

                # --- 縮退ループ保護 ---
                # 1ターン1回制限でのブロックが積み重なった場合、同じ生活行動・雑記帳を
                # 延々と呼び続ける空回り（縮退ループ）に陥っている。
                # ここで無理に次の生成を促さず、ターンを静かに終了して「待機」に落とす。
                if guard_block_count >= 3:
                    tlog(f"[Agent] 1ターン1回制限のブロックが{guard_block_count}回積み重なったため、"
                         f"縮退ループ保護としてターンを終了します（loop_idx={loop_idx}）")
                    final_text = last_valid_text or ""
                    if final_text:
                        self.context.add_assistant_message(final_text)
                        self._record_picture_thought(final_text)
                        if self.logger:
                            self.logger.log_assistant_message(final_text)
                            full_response = "\n\n".join(tool_log_parts + [final_text]) if tool_log_parts else final_text
                            await self.logger.log_chat_exchange(user_message, full_response)
                    self.context.save_state()
                    await self._compress_if_needed()
                    return final_text

                # --- ツール実行後のコンテキスト圧縮チェック（コンテキスト溢れ防止） ---
                # 判定は _compress_if_needed が実際に動く緊急しきい値に揃える。以前は
                # compression_threshold（75%）で判定していたため、75〜90% の帯にいる間は
                # ツール呼び出しのたびに「圧縮しました」とログ・UI に出すだけで何も
                # 起きない状態だった（2026-09-14 に 111 回・2026-09-16 修正）。
                if self.context.needs_emergency_compression():
                    if self.processing_lock and self.processing_lock.interrupt_flag:
                        self.processing_lock.interrupt_flag = False  # シグナルを消費
                        if is_background:
                            return await _stopped_by_owner()
                        self.context.remove_last_exchange()
                        return t("agent_interrupted")

                    tlog(f"[Agent] ツールループ中にコンテキスト圧縮を実行します (loop_idx={loop_idx})")
                    await self._compress_if_needed()
                    if on_system_message:
                        await on_system_message("コンテキストを圧縮しました。処理を続行します。")

            # --- ツールループ上限到達 ---
            # MAX_TOOL_LOOPSに達しても最終テキスト応答が得られなかった場合
            await self._compress_if_needed()
            return "（内部エラー: ツール実行の上限に達しました。もう一度お試しください）"

        except Exception as e:
            # 予期せぬエラー時も中断フラグをチェックし、中断によるエラーならロールバック
            if self.processing_lock and self.processing_lock.interrupt_flag and not is_background:
                self.processing_lock.interrupt_flag = False  # シグナルを消費
                self.context.remove_last_exchange()
                return t("agent_interrupted")
            # 画像付きターンがエラーで終わった場合、その画像入りメッセージを履歴から外す。
            # 残すと次ターン以降も同じ画像を送り続けて連鎖失敗（詰まり）になるため。
            # 通常のテキスト会話は巻き戻さない（一時的なエラーで発言が消えるのを避ける）。
            if turn_had_image and not is_background:
                self.context.remove_last_exchange()
            raise e
