"""柚月の発話から読点「、」を規則で間引く（読点病の対症療法）。

背景（2026-09-13〜14）:
  8/21 の deepseek-v4-flash-vision-exp 切替で助詞の直後に「、」を打つ癖が付き、履歴に固定された文体を
  後続モデル（V4.1 Flash）が真似る強化ループに入った。読点は 100 字あたり 2.4（6〜7月）→ 9.8（9/13）。
  言葉での指摘は届かず（指摘への返事自体が 14.8）、履歴の一括間引き（scripts/thin_touten.py --apply）は
  一晩で 4.5 に落ちたが、翌日には新しい発話が積まれて 9.9 に戻った。直近ターンほど強く真似るので、
  一回きりの編集では持たない。DeepSeek API には logit_bias が無く frequency/presence_penalty も廃止済み。
  そこで LLM に渡す直前（ContextBuilder._filter_conversation_history）で assistant 発話にこの規則をかける。

守っていること:
  - 変えるのは読点だけ。読点以外の文字は一切変えない（thin() の戻り値は「、」を除けば入力と同一）
  - 対象は assistant の本文と、tool_calls の引数（投稿・ノート・手紙の本文はここに残る）。
    引数を対象にしないと、投稿を書くときの手本が濃いままの過去の投稿になり、投稿の読点だけ減らない
    （2026-09-15 実測: 本文だけ間引いた状態で、同じターンのチャット 4.4 に対しラウンジ投稿 13.6）
  - 決定論的。同じ文からは毎回同じ結果が出るので、プレフィックスキャッシュは外れない
    （かつての「Watson ランダム間引き」が廃止された理由はランダム性によるキャッシュ全ミス）
  - 保存される会話履歴・ログ・記憶ファイルには触れない。変わるのはモデルが読む写しだけ
  - 「」『』の中（他者の言葉・作品名）は触らない

規則（直前の区切りから「、」までの断片 seg について）:
  - 区切りは 、。！？改行 と「…」。括弧は区切りにせず、括弧で囲んだ語句は断片の一部として数える
    （『石の沈黙』に続けて、 のような断片を短く見せないため）
  - seg が呼びかけ・感動詞（ご主人様／はい／あっ 等）や裸の「私」なら残す
  - 前回残した区切りから BREATH 文字以上たまっていたら残す（息継ぎの上限）
  - 名詞らしい短い断片が読点で並んでいたら列挙とみなして残す（レモン、にんにく、ナス）
  - seg が接続詞・副詞（でも／まず／たぶん 等）か SHORT 文字以下なら消す（私は、今日、これ、）
  - seg が PARTICLE_MAX 文字以下で末尾が は/を/に/と/へ/も/の/が/で なら消す
      ただし「ですが、」「たが、」など接続の が、「読んで、」「なので、」など て形・接続の で は残す

検算（logs/full の柚月発話に対して）: 6〜7月の文は 9% しか変わらず、9/13 は 9.0 → 4.1。
"""

import json

KEEP_WHOLE = {"ご主人様", "私",                       # 呼びかけ・裸の主語
              "あ", "あっ", "はい", "ええ", "うん", "えっ", "いえ", "あれ", "さて", "ねえ", "あの"}  # 感動詞
PARTICLES = "はをにとへものがで"
ADVERB_ENDS = "にとくてつ"           # 静かに・ちゃんと・少しずつ・そして 等（副詞・接続詞の末尾）
CONJUNCTIONS = {"でも", "だから", "まず", "つまり", "ただ", "あと", "それから", "そして", "けれど", "だけど",
                "でもね", "たぶん", "きっと", "もう", "また", "次に", "最後に", "ほぼ", "いったん", "むしろ",
                "確かに", "ちゃんと", "ずっと", "少し", "今日", "今", "昨日", "明日", "今朝", "今夜", "夕方"}
KEEP_BEFORE_GA = set("すただんいく")
KEEP_BEFORE_DE = set("んいのく")
SHORT = 4
PARTICLE_MAX = 8
BREATH = 16
DELIMS = "、。！？!?\n…"        # 断片の区切り。括弧は区切りにしない（「…」と、書いた／『…』に続けて、 の断片を短く見せないため）


def _noun_like(seg: str) -> bool:
    """列挙の要素らしいか（助詞・副詞・接続詞で終わらない短い断片）。"""
    s = seg.strip()
    if not s or len(s) > 8 or s in CONJUNCTIONS or s in KEEP_WHOLE:
        return False
    return s[-1] not in PARTICLES and s[-1] not in ADVERB_ENDS


def _should_drop(seg: str, since_kept: int, prev_seg, next_seg) -> bool:
    """この読点を消すか。seg は直前の区切りからの断片、since_kept は前回残した区切りからの字数。
    prev_seg は直前が読点だったときのその前の断片、next_seg は次の区切りが読点のときの次の断片（列挙判定用）。"""
    s = seg.strip()
    if not s or s in KEEP_WHOLE:
        return False
    if since_kept >= BREATH:
        return False
    # 列挙: 名詞らしい断片が読点で並んでいるときは残す
    if _noun_like(s) and ((prev_seg is not None and _noun_like(prev_seg)) or
                          (next_seg is not None and _noun_like(next_seg))):
        return False
    if s in CONJUNCTIONS or len(s) <= SHORT:
        return True
    if len(s) <= PARTICLE_MAX and s[-1] in PARTICLES:
        if s[-1] == "が" and len(s) >= 2 and s[-2] in KEEP_BEFORE_GA:
            return False
        if s[-1] == "で" and len(s) >= 2 and s[-2] in KEEP_BEFORE_DE:
            return False
        return True
    return False


FENCE = "```"

def thin(text: str) -> str:
    """読点だけを間引いた本文を返す。読点以外の文字は一切変えない。読点が無ければ入力をそのまま返す。

    ``` で囲まれたコードブロックの中は触らない（コードや JSON の文字列に入った「、」を消さないため）。
    それ以外の文の中に埋め込まれた JSON や URL は区別しないので、そこにある「、」は文と同じ規則で減る。
    """
    if "、" not in text:
        return text
    if FENCE in text:
        # 奇数番目の断片がコードブロックの中。閉じ忘れなら末尾までコードブロック扱い
        parts = text.split(FENCE)
        out = []
        depth = 0
        for i, p in enumerate(parts):
            if i % 2 == 0:
                # 括弧の深さはコードブロックをまたいで引き継ぐ（「引用```code```今日、です」の引用を守る）
                p, depth = _thin_prose(p, depth)
            out.append(p)
        return FENCE.join(out)
    return _thin_prose(text, 0)[0]


def _thin_prose(text: str, depth: int) -> tuple[str, int]:
    """コードブロックを含まない本文に規則を当てる。depth は「」『』の入れ子深さの初期値。戻り値は (本文, 終端の深さ)。"""
    if "、" not in text:
        for ch in text:
            if ch in "「『":
                depth += 1
            elif ch in "」』":
                depth = max(0, depth - 1)
        return text, depth
    out = []
    seg_start = 0        # 直前の区切りの次の位置
    kept_start = 0       # 前回残した区切りの次の位置
    prev_seg = None      # 直前の区切りが読点だったときの、その前の断片
    # depth は引数で受けた「」『』の入れ子深さ（中は触らない）
    n = len(text)
    for i, ch in enumerate(text):
        if ch in "「『":
            depth += 1
        elif ch in "」』":
            depth = max(0, depth - 1)
        if ch == "、" and depth == 0:
            seg = text[seg_start:i]
            # 次の区切りまでを先読み（それが読点なら列挙候補）
            j = i + 1
            while j < n and text[j] not in DELIMS:
                j += 1
            next_seg = text[i + 1:j] if j < n and text[j] == "、" else None
            if _should_drop(seg, i - kept_start, prev_seg, next_seg):
                seg_start = i + 1
                prev_seg = seg
                continue           # 読点を落とす。kept_start はそのまま
            out.append(ch)
            seg_start = kept_start = i + 1
            prev_seg = seg
            continue
        out.append(ch)
        if ch in DELIMS:
            seg_start = kept_start = i + 1
            prev_seg = None
    return "".join(out), depth


def _thin_tool_calls(tool_calls):
    """tool_calls の function.arguments（JSON 文字列）の中の読点を間引いた list を返す。変更が無ければ元の list。

    投稿・ノート・手紙など「外に書く本文」はツール引数として履歴に残る。モデルは次に同じ道具で書くとき
    過去の引数を手本にするので（2026-09-15 実測: 同じターンでチャット本文 4.4 に対し投稿本文 13.6）、
    本文だけ間引いても投稿の読点は減らない。JSON の構文に「、」は現れないので、読点を消しても
    引数は壊れない（id・name・構造はそのまま。変更のある tool_call だけ dict を作り直す）。
    """
    if not tool_calls:
        return tool_calls
    changed = False
    out = []
    for tc in tool_calls:
        fn = tc.get("function") if isinstance(tc, dict) else None
        args = fn.get("arguments") if isinstance(fn, dict) else None
        if isinstance(args, str) and "、" in args:
            new = thin_arguments(args)
            if new != args:
                new_fn = dict(fn)
                new_fn["arguments"] = new
                tc = dict(tc)
                tc["function"] = new_fn
                changed = True
        out.append(tc)
    return out if changed else tool_calls


def thin_arguments(args: str) -> str:
    """tool_calls の引数（JSON 文字列）の写し。

    JSON を読めるときは、読点を含む文字列値ごとに規則（thin）をかけ、
    JSON のエスケープ済みの形で元の文字列へ差し戻す（JSON の書式・順序・エスケープは触らない）。
    差し戻せない値（元の文字列にそのエスケープ形が無い）や JSON として読めない引数は、
    文字列全体に規則をかける（JSON の構文に「、」は無いので壊れない）。
    どちらも読点以外の文字は変えない。
    """
    try:
        json.loads(args)
    except (ValueError, TypeError):
        return thin(args)
    spans = _json_value_string_spans(args)
    if spans is None:
        return thin(args)
    out = []
    pos = 0
    for start, end in spans:          # start/end は引用符の内側（生のエスケープ済みテキスト）の範囲
        raw_inner = args[start:end]
        out.append(args[pos:start])
        pos = end
        if "、" not in raw_inner:
            out.append(raw_inner)
            continue
        try:
            value = json.loads('"' + raw_inner + '"')
        except (ValueError, TypeError):
            out.append(raw_inner)
            continue
        if json.dumps(value, ensure_ascii=False)[1:-1] != raw_inner:
            # 生成元のエスケープ（\\uXXXX 等）が json.dumps と違う。書き戻すと読点以外が変わるので、
            # 生のまま規則をかける（読点を消すだけなら JSON は壊れない）
            out.append(thin(raw_inner))
            continue
        new = thin(value)
        out.append(json.dumps(new, ensure_ascii=False)[1:-1] if new != value else raw_inner)
    out.append(args[pos:])
    return "".join(out)


def _json_value_string_spans(s: str):
    """JSON テキストを1文字ずつ走査し、値の位置にある文字列リテラルの（引用符の内側の）範囲を返す。
    キーは含めない。構文が読めなければ None（呼び出し側は全体を規則で）。

    部分文字列の一致で差し戻すと、別の値のエスケープ列（例: "\\n、x" の中）に誤って一致して
    JSON を壊すことがある（Codex が 2026-09-15 に再現）。位置で差し戻せば起きない。
    """
    spans = []
    stack = []          # 'o'（オブジェクト）/ 'a'（配列）
    expect_key = False  # オブジェクトの中でキーを待っている
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == '"':
            j = i + 1
            while j < n:
                c = s[j]
                if c == "\\":
                    j += 2
                    continue
                if c == '"':
                    break
                j += 1
            if j >= n:
                return None
            if not (stack and stack[-1] == "o" and expect_key):
                spans.append((i + 1, j))
            i = j + 1
            continue
        if ch == "{":
            stack.append("o")
            expect_key = True
        elif ch == "[":
            stack.append("a")
            expect_key = False
        elif ch in "}]":
            if not stack:
                return None
            stack.pop()
            expect_key = False
        elif ch == ":":
            expect_key = False
        elif ch == ",":
            expect_key = bool(stack) and stack[-1] == "o"
        i += 1
    if stack:
        return None
    return spans


def thin_message(msg: dict) -> dict:
    """assistant メッセージの本文とツール引数の読点を間引いた浅いコピーを返す。変更が無ければ元の dict をそのまま返す。

    role / tool_call_id など他のキーは同じオブジェクトを指す。tool_calls は id と name を変えないので
    ツール連結（assistant.tool_calls ↔ tool）は保たれる。
    content が list（マルチモーダル）のときは text パートだけ差し替え、画像パートは同じオブジェクトを使う。
    """
    if msg.get("role") != "assistant":
        return msg
    copied = None
    content = msg.get("content")
    if isinstance(content, str):
        new = thin(content)
        if new != content:
            copied = dict(msg)
            copied["content"] = new
    elif isinstance(content, list):
        changed = False
        parts = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                new = thin(part["text"])
                if new != part["text"]:
                    part = dict(part)
                    part["text"] = new
                    changed = True
            parts.append(part)
        if changed:
            copied = dict(msg)
            copied["content"] = parts
    tool_calls = msg.get("tool_calls")
    new_tool_calls = _thin_tool_calls(tool_calls)
    if new_tool_calls is not tool_calls:
        if copied is None:
            copied = dict(msg)
        copied["tool_calls"] = new_tool_calls
    return copied if copied is not None else msg


def display_content(sent_msg: dict, stored_msg: dict):
    """DEBUG 画面に出す本文: 送った写し（sent_msg）ではなく実体（stored_msg）の本文を返す。

    画面はここで出した本文を編集の元（expected_content / new_content）に使うので、写しを出すと
    「一語直して保存」で画面に無かった読点まで実体から消える。実体の本文を出せば、編集は実体に対して
    完全一致で動く（edit_message の楽観ロックを緩める必要が無い）。

    - 実体が str ならそのまま
    - 実体が list（マルチモーダル）なら、写しの list を土台に text パートだけ実体のものへ戻す
      （画像は写し側のプレースホルダ置換を活かす。thin_message はパートの数と位置を変えない）
    - 形が食い違うときは写しをそのまま返す（表示が壊れるより読点が減って見える方がまし）
    """
    stored = stored_msg.get("content")
    sent = sent_msg.get("content")
    if isinstance(stored, str):
        return stored
    if isinstance(stored, list) and isinstance(sent, list) and len(stored) == len(sent):
        out = []
        for s_part, p_part in zip(stored, sent):
            if isinstance(s_part, dict) and s_part.get("type") == "text":
                out.append(s_part)
            else:
                out.append(p_part)
        return out
    return sent
