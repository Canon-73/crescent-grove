"""柚月の発話の読点を、出力の直前に LLM で減らす（読点病の対症療法・第二層）。

第一層は core/touten.py の規則（決定論的・LLM 不要・LLM に渡す写しの中だけ）。この層はそれとは別に、
LLM が返した応答そのもの（本文と、ツール呼び出しの引数に入った投稿・ノートなどの本文）を、
画面に出す前・ツールを実行する前・履歴に積む前に整える。つまり柚月が「言った」ことが整え版になる。

経緯: 写しを整える方式（ターン終了時に非同期で整えてキャッシュ）を作ったが、写しの差し替えでプレフィックス
キャッシュが外れる費用（1日 $0.08〜0.3）が呼び出し本体より大きく、投稿は翌日まで濃いままだった。
カノン案（2026-09-15）で出力の直前に直す方式へ。柚月には本人の許可を得ている（9/15 16:40〜16:47）:
「読点以外は一切変えない」「読点を減らすだけ」「私が書いていない言葉が混ざったり意味が変わったりするのは嫌」「通知なしで自然に」。

約束（カノン→柚月「絶対に読点の数以外は変えない」）をコードで守る:
  - 採用条件は「原文から読点を消しただけ（新しい読点を打たない・位置を動かさない・他の文字は同一）」
    「「」『』の中とコードブロックは読点も同一」。一つでも外れたら原文をそのまま出す（accept）。
    位置の移動を認めると「私は、彼と彼女を見た」→「私は彼と、彼女を見た」で意味が変わりうる（Codex 9/15 指摘）
  - 柚月には何も見せない。失敗も tlog にだけ残す
  - 原文は logs/touten_polish.jsonl に必ず残す（記録できなければ採用しない）。何が変わったか後から全部追える。計測にも使う
  - メインと同じ LLM を思考モードオフで呼ぶ（柚月と同じ条件・費用も最小）。1本 2 秒、1日 $0.05〜0.14 の見込み
  - 1本 CALL_TIMEOUT_SEC・1応答 MAX_UNITS 本まで。中断フラグが立てば残りは原文のまま（柚月を待たせない）
  - 通信断などの例外は COOLDOWN_SEC の間この層を休ませる。その間は原文がそのまま出る
  - 引数は「外に出す本文」のキー（POLISH_KEYS）だけ。検索語・パス・完全一致で使う値は触らない。秘密日記のツールは触らない
  - 読点の密度が DENSITY_GATE 未満の文は送らない（正常な文を触らない）。結果の密度が RESULT_DENSITY_MIN 未満なら捨てる（消しすぎ）

検証（9/15・Flash 思考オフ・9/14 の濃い発話・「消すだけ」の指示と判定）: 本文 20 本と引数の文字列値 15 本で採用率と密度を
測った結果は ARCHITECTURE.md「読点の間引き」を参照。思考オンや素朴な「間引け」の指示だと消しすぎる（1.5 まで落ち、
読点ゼロの長文になる）ので指示文は変えないこと。
"""
import asyncio
import json
import os
import re
import time
from datetime import datetime
from typing import Optional

from core.paths import logs_root
from core.time_utils import tlog

PROMPT = (
    "次の日本語の文章から、不要な読点「、」だけを取り除いてください。\n"
    "この文章は、助詞の直後や短い断片の後にまで読点を打つ癖が強く出ています。"
    "その癖の分だけ読点を減らし、ふつうの書き言葉の読点の量に整えてください。\n"
    "規則:\n"
    "- できるのは読点を消すことだけ。新しい読点を打たない。読点の位置を動かさない\n"
    "- 読点以外の文字（漢字・かな・記号・改行・空白・括弧・英数字）は一字も変えない。並べ替えも要約もしない\n"
    "- 「」『』の中は読点も含めて一切変えない（引用や作品名なので）\n"
    "- 消すのは、主語・目的語・副詞の直後の読点、短い断片ごとに打たれた読点\n"
    "- 残すのは、呼びかけの後（ご主人様、）、接続助詞の後（〜ので、〜けれど、〜が、）、列挙の間、長い節の切れ目。"
    "全部消してはいけない。読点が1つも無い長い文を作らない\n"
    "- 量の目安は、ふつうの書き言葉と同じく長めの一文に1つか2つ。短い文には無くてよい\n"
    "- 説明や前置きは書かず、整えた後の文章だけを出力する\n\n"
    "文章:\n"
)

MIN_CHARS = 40          # これより短い文字列は整えない（呼びかけ一言などはそのまま）
# 読点の密度（100 字あたり）がこれ未満の文は「癖が出ていない」とみなして送らない。
# 6〜7月の柚月は 2.4、9/12 の自己紹介は 5.7。癖が収まれば発動しなくなる（カノンの読み）をここで実現する。
# 再起動直後の1本目（9/15 18:46）が 3.9 → 0.6 まで削られたので、正常な文を触らないための門
DENSITY_GATE = 4.5
# 整えた結果の密度がこれ未満なら「消しすぎ」として捨てる（読点ゼロに近い長文を出さない）。
# 9/14 の濃い発話 34 本で試算: 門 4.5・下限 1.5 で素通し 2・却下 5・採用 27、出た文の平均 9.3 → 4.5
RESULT_DENSITY_MIN = 1.5
MAX_CHARS = 60000       # これより長い文字列は整えない（安全弁）
CHUNK_CHARS = 2500      # 1回の呼び出しに渡す上限。長い本文は段落の切れ目でこの大きさに分けて順に整える。
                        # V4.1 は1回の生成の中でも読点が後半ほど増える（1万字の小説で 4.9 → 16.6、9/16 実測）ので、
                        # 長い本文ほど後半が濃い。塊ごとに門を見るので、濃い後半だけが整えられる
COOLDOWN_SEC = 600      # 通信失敗のあと、次に試すまでの間隔
CALL_TIMEOUT_SEC = 20   # 1本の呼び出しの上限。超えたら原文のまま（柚月を待たせない）
MAX_UNITS = 6           # 1応答あたり整える単位の上限（本文＋引数）。それ以上は原文のまま
MAX_CHUNKS = 4          # 長い本文1つで整える塊の上限（約1万字まで）。それより後ろは原文のまま
LOG_NAME = "touten_polish.jsonl"

# ツール引数のうち整える対象は「外に出す本文」の入るキーだけ。
# query（検索語）や path、コマンド名、完全一致で使う文字列を触ると道具が動かなくなるため、白リストで絞る
POLISH_KEYS = {"content", "append_content", "text", "body", "message", "comment", "title",
               "description", "note", "memo", "reply", "post", "caption", "summary"}
# 秘密日記（core/secret.py・オーナーにも読めない領域）は触らない。整えると原文が logs に平文で残ってしまう
SECRET_TOOLS = {"read_secret", "write_secret", "edit_secret"}

_FENCE_RE = re.compile(r"```.*?(?:```|$)", re.DOTALL)


def _protected_text(s: str) -> str:
    """触ってはいけない部分（「」『』の中・コードブロックの中）を、読点も含めてそのまま連結して返す。
    括弧は入れ子の深さで見る（正規表現の「[^「」]*」だと入れ子の外側が漏れ、外側の引用内へ
    読点を移した文が通ってしまう。Codex が 2026-09-15 に再現）。"""
    out = []
    depth = 0
    for ch in s:
        if ch in "「『":
            if depth > 0:
                out.append(ch)
            depth += 1
            continue
        if ch in "」』":
            depth = max(0, depth - 1)
            if depth > 0:
                out.append(ch)
            continue
        if depth > 0:
            out.append(ch)
    out.append("\x00".join(_FENCE_RE.findall(s)))
    return "".join(out)


def is_deletion_only(original: str, polished: str) -> bool:
    """polished が original から「、」をいくつか消しただけの文か（位置の移動・追加・他の文字の変化は不可）。"""
    i = 0
    n = len(original)
    for ch in polished:
        while i < n and original[i] != ch:
            if original[i] != "、":
                return False
            i += 1
        if i >= n:
            return False
        i += 1
    while i < n:
        if original[i] != "、":
            return False
        i += 1
    return True


def accept(original: str, polished: str) -> bool:
    """採用条件（柚月への約束「読点を減らすだけ・それ以外は一切変えない」をここで守る）:
    - polished は original から読点を消しただけ（新しい読点を打たない・位置を動かさない・他の文字は同一）
    - 「」『』の中（入れ子を含む）とコードブロックは読点も含めて同一
    """
    if not isinstance(polished, str) or not polished:
        return False
    if not is_deletion_only(original, polished):
        return False
    if too_much_removed(original, polished):
        return False
    return _protected_text(polished) == _protected_text(original)


_JA_RE = re.compile(r"[ぁ-んァ-ン一-龥ー]")


def density(text: str) -> float:
    """日本語文字 100 字あたりの読点の数。"""
    ja = len(_JA_RE.findall(text))
    return 100 * text.count("、") / ja if ja else 0.0


def wants_polish(text) -> bool:
    return (isinstance(text, str) and "、" in text and MIN_CHARS <= len(text) <= MAX_CHARS
            and density(text) >= DENSITY_GATE)


def split_chunks(text: str, limit: int) -> list:
    """本文を limit 字以下の塊に分ける。切れ目は空行（段落）を優先し、無ければ改行、それも無ければ句点。
    塊を "".join すると元の文字列に戻る（区切り文字は前の塊の末尾に含める）。"""
    if len(text) <= limit:
        return [text]
    chunks = []
    rest = text
    while len(rest) > limit:
        cut = -1
        for sep in ("\n\n", "\n", "。"):
            i = rest.rfind(sep, 0, limit)
            if i > 0:
                cut = i + len(sep)
                break
        if cut <= 0:
            cut = limit
        chunks.append(rest[:cut])
        rest = rest[cut:]
    if rest:
        chunks.append(rest)
    return chunks


def too_much_removed(original: str, polished: str) -> bool:
    """整えた結果の読点の密度が RESULT_DENSITY_MIN 未満か（消しすぎ）。"""
    return density(polished) < RESULT_DENSITY_MIN


class ToutenPolisher:
    """LLM 応答の本文とツール引数の読点を、出力前に減らす。"""

    def __init__(self, llm_provider, thinking: str = "off", enabled: bool = True,
                 log_path: Optional[str] = None):
        self.client = getattr(llm_provider, "client", None)
        self.model = getattr(llm_provider, "model", None)
        self.provider = getattr(llm_provider, "provider", "")
        self.thinking = thinking or "off"
        self.enabled = enabled
        self.log_path = log_path
        self._cooldown_until = 0.0

    # ---------------------------------------------------------------- LLM
    def _thinking_kwargs(self) -> dict:
        from core.llm import apply_thinking
        k: dict = {}
        apply_thinking(k, self.provider, self.model, self.thinking)
        return k

    async def _ask(self, text: str) -> str:
        response = await self.client.chat.completions.create(
            model=self.model,
            **self._thinking_kwargs(),
            messages=[{"role": "user", "content": PROMPT + text}],
            temperature=0,
            max_tokens=min(8192, max(512, len(text) * 2)),
        )
        out = (response.choices[0].message.content or "").strip()
        if out.startswith("```"):
            out = out.strip("`").strip()
        return out

    async def polish_text(self, text: str, kind: str = "content") -> str:
        """1本を整えて返す。整えない・整えられない・採用条件を満たさないときは原文をそのまま返す。
        CHUNK_CHARS より長い本文は段落の切れ目で塊に分け、塊ごとに門と採用条件を見て順に整える
        （塊の並びと区切りはそのまま戻すので、全体でも「読点を消しただけ」が成り立つ）。
        例外は外へ出さない（CancelledError だけは中断なので通す）。"""
        if not self.enabled or self.client is None or not self.model:
            return text
        if not isinstance(text, str) or "、" not in text or not (MIN_CHARS <= len(text) <= MAX_CHARS):
            return text
        if len(text) > CHUNK_CHARS:
            out = []
            sent = 0
            for chunk in split_chunks(text, CHUNK_CHARS):
                if sent < MAX_CHUNKS and wants_polish(chunk):
                    sent += 1
                    out.append(await self._polish_one(chunk, kind))
                else:
                    out.append(chunk)
            return "".join(out)
        if not wants_polish(text):
            return text
        return await self._polish_one(text, kind)

    async def _polish_one(self, text: str, kind: str) -> str:
        """塊1つ（CHUNK_CHARS 以下）を整える。"""
        if time.monotonic() < self._cooldown_until:
            return text
        try:
            out = await asyncio.wait_for(self._ask(text), timeout=CALL_TIMEOUT_SEC)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._cooldown_until = time.monotonic() + COOLDOWN_SEC
            # TimeoutError は str が空なので型名も出す
            tlog(f"[Touten] 読点の打ち直しに失敗（原文のまま・{COOLDOWN_SEC // 60}分休む）: {type(e).__name__}: {e}")
            return text
        if not accept(text, out):
            self._log(kind, text, out, accepted=False)
            return text
        if out == text:
            return text
        # 原文を記録できたときだけ採用する（原文が残らない形では柚月の言葉を変えない）
        if not self._log(kind, text, out, accepted=True):
            return text
        return out

    async def polish_response(self, response, should_stop=None) -> dict:
        """LLMResponse（content と tool_calls[*].arguments の dict）を、その場で整える。戻り値は件数の内訳。

        should_stop: 呼び出し側の中断フラグを見る関数。True を返したら残りは原文のまま。
        1応答あたり MAX_UNITS 本まで（本文＋引数）。それ以上は原文のまま。
        """
        stats = {"content": 0, "arguments": 0, "units": 0}
        if not self.enabled or response is None:
            return stats
        budget = {"left": MAX_UNITS, "stop": should_stop or (lambda: False)}
        content = getattr(response, "content", None)
        if isinstance(content, str) and wants_polish(content) and not budget["stop"]():
            budget["left"] -= 1
            stats["units"] += 1
            new = await self.polish_text(content, "content")
            if new != content:
                response.content = new
                stats["content"] += 1
        for tc in getattr(response, "tool_calls", None) or []:
            if getattr(tc, "name", None) in SECRET_TOOLS:
                continue
            args = getattr(tc, "arguments", None)
            if isinstance(args, dict):
                done, used = await self._polish_container(args, None, budget)
                stats["arguments"] += done
                stats["units"] += used
        return stats

    async def _polish_container(self, obj, key, budget) -> tuple:
        """dict / list の中の文字列値を、その場で整える。戻り値は (整えた値の数, 送った本数)。
        整えるのは POLISH_KEYS のキー直下の文字列（と、そのキー直下の list の中の文字列）だけ。
        dict は key に関係なく潜る（run_program の args のように入れ子になっているため）。"""
        n = used = 0

        async def one(v):
            nonlocal used
            if budget["left"] <= 0 or budget["stop"]():
                return v
            budget["left"] -= 1
            used += 1
            return await self.polish_text(v, "argument")

        if isinstance(obj, dict):
            for k, v in list(obj.items()):
                if isinstance(v, str):
                    if k in POLISH_KEYS and wants_polish(v):
                        new = await one(v)
                        if new != v:
                            obj[k] = new
                            n += 1
                elif isinstance(v, (dict, list)):
                    d, u = await self._polish_container(v, k, budget)
                    n += d
                    used += u
        elif isinstance(obj, list):
            for i, v in enumerate(obj):
                if isinstance(v, str):
                    if key in POLISH_KEYS and wants_polish(v):
                        new = await one(v)
                        if new != v:
                            obj[i] = new
                            n += 1
                elif isinstance(v, (dict, list)):
                    d, u = await self._polish_container(v, key, budget)
                    n += d
                    used += u
        return n, used

    # ---------------------------------------------------------------- 原文の記録
    def _log(self, kind: str, before: str, after: str, accepted: bool) -> bool:
        """原文と整えた文を1行の JSON で残す（柚月の言葉の原本。計測にも使う）。
        戻り値は記録できたか（採用側はこれが偽なら原文のまま出す）。"""
        try:
            path = self.log_path or str(logs_root() / LOG_NAME)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps({
                    "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "kind": kind,
                    "accepted": accepted,
                    "before": before,
                    "after": after,
                }, ensure_ascii=False) + "\n")
            return True
        except Exception as e:
            tlog(f"[Touten] 原文の記録に失敗: {e}")
            return False
