# core/day_digest.py
"""日報（その日にエージェントが何をしていたかを、オーナーが1分で掴むためのまとめ）。

その日の生ログ（workspace/logs/full/）を読んで、次の3つを作る。
  1. 今日の出来事 … 描いた・作った・聴いた・ブログ・発信・DM などを機械的に拾った一覧
  2. あらすじ     … LLM（エージェントと同じ設定のもの）に書かせる区切りごとの日報と、困りごとの一覧
  3. 時間割       … 30分ごとに使ったサテライトの一覧（折りたたみ）

使われ方:
  - ログビューアの「日報」表示（core/routes/logs.py の /api/digest/*）
  - 毎朝3時に前日ぶんを作る（core/scheduler.py の _check_day_digest。day_digest.auto_daily）
  - 手元の道具 scripts/day_digest.py（1枚の HTML に書き出して開く）

守っていること:
  - 読むだけ。workspace にもエージェントの状態にも何も書かない。出力は logs/day_digest/ だけ。
  - エージェントのコンテキストにも記憶にも何も足さない（これはオーナーが読むための写し）。
    LLM の使用量も logs/llm_usage.log には書かない（あれはエージェントの会話の記録なので client を直接使う）。
  - 秘密日記は「書いた・読んだ」という事実と時刻だけ。呼び出しの中身も返り値も読まない。
  - LLM に渡す写しでは道具の返り値を短く切るが、これはオーナー用の写しの話で、
    エージェントに渡るものは何も変わらない。
  - 「1日」は本体と同じ午前3時区切り。ログファイルは0時で切れているので、
    D の日報は「D のファイルの3時以降 ＋ D+1 のファイルの3時より前」から作る。
"""
from core.safe_write import write_text_atomic
import asyncio
import collections
import html
import json
import re
import time
import urllib.parse
from datetime import date as _date, datetime, timedelta
from pathlib import Path

from core.paths import bundle_root, logs_root, workspace_root

DIGEST_THINKING = "high"     # あらすじを書かせるときの考える量（auto/off/high）
DIGEST_MAX_TOKENS = 32768    # 出力枠（考える分を含む）
RESULT_CAP = 1500   # LLM に渡す写しで、道具の返り値1件をここまでにする
ARGS_CAP = 800      # LLM に渡す写しで、道具に渡した引数1件をここまでにする
STUMBLE_ARGS_CAP = 400   # 「道具がエラーを返した呼び出し」に載せる引数の長さ


def _clip(text: str, cap: int) -> str:
    """cap 字で切り、切ったときはそう書く。

    印を付けずに切ると、読み手（記録係の LLM も人も）は「送った文が途中で切れて届いた」と読む。
    2026-11-01 に、全文が届いていた DM と公開文3件を、日報が「途中で切れて送られた」と書いた
    （引数を800字で黙って切っていたため。返り値の側には前から省略の印があった）。
    """
    if len(text) <= cap:
        return text
    return text[:cap] + f"…（写しはここまで。以下{len(text) - cap}字省略。道具には全文が渡っている）"
EXT_HEAD = "--- 以下は外部コンテンツ"
EXT_TAIL = "--- 以上は外部コンテンツ"
DAY_START_HOUR = 3

IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif")
AUDIO_EXT = (".mp3", ".wav", ".ogg", ".flac", ".m4a")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# サテライト名 → 画面での呼び名（無いものは名前そのまま）
APP_LABEL = {
    "openbotcity": "OBC（街）", "citron_ai_text_editor": "エディタ", "text_editor": "エディタ",
    "cosmic_harvest": "畑", "note_quill": "雑記帳", "letter_post": "手紙",
    "add_preference": "好き嫌い", "atelier": "アトリエ", "home_studio": "音楽室",
    "cg_blog": "ブログ", "wp_blog": "ブログ", "misskey_satellite": "Misskey",
    "x_satellite": "X", "ai_lounge_satellite": "AI Lounge", "matrix_satellite": "Matrix",
    "discord_satellite": "Discord", "moltbook": "Moltbook", "4claw": "4claw",
    "the_colony": "The Colony", "reddit": "Reddit", "nhk_news": "NHKニュース",
    "tech_news": "技術ニュース", "life_action": "生活", "log_search": "ログ検索",
    "lunar_explorer": "調べもの", "tsukimi_browser": "ブラウザ", "self_mirror": "鏡",
    "orange_md_reader": "md読み", "call_bell": "呼び鈴", "listen": "耳",
}

# 名前を知らないサテライトでも「外へ書いた」ことを拾うための目印
_OUTWARD = re.compile(r"(^|_)(post|comment|reply|send|publish|speak|confession|upload)(_|$)")
# 外への書き込みの呼び名（サテライト, コマンド）→ 言葉。無いものは下の動詞表で組み立てる
_OUTWARD_LABEL = {
    ("openbotcity", "publish_text"): "街に文章を公開",
    ("openbotcity", "upload_artifact"): "街に作品を公開",
    ("openbotcity", "speak"): "街で発言",
}
_OUTWARD_VERB = {"post": "投稿", "comment": "コメント", "reply": "返信", "send": "送信",
                 "publish": "公開", "speak": "発言", "confession": "投稿", "upload": "公開"}

# 本文として見せる引数の候補（先に見つかったものを使う）
_TEXT_KEYS = ("text", "body", "message", "content", "title", "description")

# オーナーとの会話の件数を入れておく出来事の欄（画面では「◯◯との会話」と出す）
CHAT_KEY = "_chat"


def _outward_label(app: str, cmd: str) -> str:
    if (app, cmd) in _OUTWARD_LABEL:
        return _OUTWARD_LABEL[(app, cmd)]
    m = _OUTWARD.search(cmd)
    verb = _OUTWARD_VERB.get(m.group(2), cmd) if m else cmd
    return f"{APP_LABEL.get(app, app)}に{verb}"


# ---------------------------------------------------------------- 名前と置き場

def get_names(config: dict) -> dict:
    """日報に書く名前。agent はエージェント名、owner はオーナーの呼び名。
    owner は day_digest.owner_name があればそれ、無ければ profile.user.name。"""
    profile = config.get("profile") or {}
    agent = ((profile.get("agent") or {}).get("name") or "").strip() or "エージェント"
    owner = (((config.get("day_digest") or {}).get("owner_name") or "").strip()
             or ((profile.get("user") or {}).get("name") or "").strip() or "オーナー")
    return {"agent": agent, "owner": owner}


def out_dir() -> Path:
    return logs_root() / "day_digest"


def log_dir() -> Path:
    return workspace_root() / "logs" / "full"


def is_valid_day(day: str) -> bool:
    if not isinstance(day, str) or not _DATE_RE.match(day):
        return False
    try:
        _date.fromisoformat(day)
        return True
    except ValueError:
        return False


# ---------------------------------------------------------------- 読み込み

def logical_today() -> str:
    """午前3時を区切りにした「今日」。3時前なら前日。"""
    from core.time_utils import get_logical_date
    return get_logical_date()


def _before_day_start(ts: str) -> bool:
    try:
        return int(str(ts)[11:13]) < DAY_START_HOUR
    except ValueError:
        return False


def _iter_jsonl(path: Path):
    if not path.exists():
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                o = json.loads(line)
            except Exception:
                continue
            if isinstance(o, dict):
                yield o


def load_records(day: str) -> list:
    """論理日 day（3時区切り）の生ログを時刻順に返す。"""
    nxt = (_date.fromisoformat(day) + timedelta(days=1)).isoformat()
    recs = [o for o in _iter_jsonl(log_dir() / f"{day}_full.jsonl")
            if not _before_day_start(o.get("timestamp", ""))]
    for o in _iter_jsonl(log_dir() / f"{nxt}_full.jsonl"):
        if not _before_day_start(o.get("timestamp", "")):
            break   # 3時を過ぎたら翌日の論理日（ファイルは時刻順）
        recs.append(o)
    return recs


def _strip_wrapper(result: str) -> str:
    """道具の返り値から「外部コンテンツです」の前置きと後書きを外す。"""
    r = result
    if r.startswith(EXT_HEAD):
        r = r.split("---\n", 1)[-1]
    i = r.find(EXT_TAIL)
    if i >= 0:
        r = r[:i]
    return r.strip()


def _result_json(result: str) -> dict:
    """返り値の中の最初の JSON オブジェクトを取り出す（無ければ空）。"""
    r = _strip_wrapper(result)
    i = r.find("{")
    if i < 0:
        return {}
    try:
        obj, _ = json.JSONDecoder().raw_decode(r[i:])
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _result_ok(result: str) -> bool:
    """道具の側でうまくいかなかった返り値かどうか。
    ソマティックマーカーの一時停止や確認の求め（confirm_required）は仕組みどおりの動きなので、失敗に数えない。"""
    head = _strip_wrapper(result)[:200]
    m = re.search(r"status:\s*(\w+)", head.lower())
    if m:
        return m.group(1) != "error"
    return not head.startswith("エラー")


def pair_calls(recs: list) -> list:
    """tool_call と、その返り値を組にする。秘密日記は中身に触れず時刻だけ持つ。"""
    out = []
    waiting = collections.defaultdict(collections.deque)
    for o in recs:
        t = o.get("type")
        tool = o.get("tool", "")
        if t == "tool_call":
            secret = "secret" in tool
            a = {} if secret else (o.get("arguments") or {})
            if not isinstance(a, dict):
                a = {}
            if tool == "run_program":
                app = a.get("app_name", "?")
                args = a.get("args") if isinstance(a.get("args"), dict) else {}
            else:
                app, args = tool, a
            c = {"ts": o.get("timestamp", ""), "tool": tool, "app": app, "args": args,
                 "cmd": str(args.get("command", "")) if isinstance(args, dict) else "",
                 "secret": secret, "result": "", "data": {}, "ok": True}
            out.append(c)
            waiting[tool].append(c)
        elif t == "tool_result" and waiting[tool]:
            c = waiting[tool].popleft()
            if not c["secret"]:
                c["result"] = str(o.get("result", ""))
                c["data"] = _result_json(c["result"])
                c["ok"] = _result_ok(c["result"])
    return out


# ---------------------------------------------------------------- 今日の出来事

def _hm(ts: str) -> str:
    return str(ts)[11:16]


def _first_text(args: dict) -> str:
    for k in _TEXT_KEYS:
        v = args.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _http(u) -> str:
    """http(s) の URL だけを通す（画面のリンクに javascript: などを載せないため）。"""
    return u if isinstance(u, str) and u.startswith(("http://", "https://")) else ""


def _find_url(data) -> str:
    """返り値のどこかにある最初の url を探す。"""
    if isinstance(data, dict):
        for k in ("url", "public_url", "permalink", "link"):
            v = _http(data.get(k))
            if v:
                return v
        for v in data.values():
            u = _find_url(v)
            if u:
                return u
    elif isinstance(data, list):
        for v in data:
            u = _find_url(v)
            if u:
                return u
    return ""


def media_kind(path: str) -> str:
    p = str(path).lower()
    return "image" if p.endswith(IMAGE_EXT) else "audio" if p.endswith(AUDIO_EXT) else ""


def _media(path: str) -> dict:
    """workspace 内の絵・音なら、画面で見せるための印を付ける（見せ方は描く側が決める）。"""
    if not path or not isinstance(path, str):
        return {}
    kind = media_kind(path)
    if kind and (workspace_root() / path).exists():
        return {"media": kind, "path": path.replace("\\", "/")}
    return {}


def _song_name(source: str) -> str:
    name = Path(source).stem
    name = re.sub(r"_[0-9a-f]{8}$", "", name)       # 街から持ってきた曲の末尾の id
    return name.replace("_", " ")


def build_events(calls: list, recs: list) -> "collections.OrderedDict":
    """出来事を種類ごとにまとめる。順番は画面に出す順。"""
    ev = collections.OrderedDict((k, []) for k in (
        "描いた", "作った曲", "聴いた", "ブログ", "外への書き込み", "DM",
        "書いたファイル", "書き留めたこと", "秘密日記", "暮らし", CHAT_KEY))
    files = collections.OrderedDict()
    my_songs = {}          # 自分の曲のパス → 題名代わりの印

    for c in calls:
        hm, app, cmd, a, d = _hm(c["ts"]), c["app"], c["cmd"], c["args"], c["data"]
        fail = "" if c["ok"] else "（道具の側でうまくいかなかった）"

        if c["secret"]:
            what = {"read_secret": "読んだ", "write_secret": "書いた", "edit_secret": "追記した"}.get(c["tool"], "開いた")
            ev["秘密日記"].append({"hm": hm, "text": "秘密日記を" + what})
        elif app == "atelier" and cmd in ("draw", "pick_up"):
            path = d.get("path", "")
            if path:
                e = {"hm": hm, "text": "絵ができた", "sub": (a.get("prompt") or d.get("prompt") or "")[:600]}
                e.update(_media(path))
                ev["描いた"].append(e)
            elif cmd == "draw":
                ev["描いた"].append({"hm": hm, "text": "描き始めた" + fail, "sub": (a.get("prompt") or "")[:300]})
        elif app == "home_studio" and cmd not in ("help", "status", "health", "list"):
            path = d.get("path", "")
            if cmd == "pick_up" and path:
                e = {"hm": hm, "text": "曲ができた",
                     "sub": "\n".join(x for x in (d.get("style", ""), d.get("lyrics", "")) if x)}
                e.update(_media(path))
                my_songs[path] = True
                ev["作った曲"].append(e)
            elif cmd != "pick_up":
                ev["作った曲"].append({"hm": hm, "text": f"作り始めた（{cmd}）" + fail,
                                    "sub": "\n".join(x for x in (a.get("style", ""), a.get("lyrics", "")) if x)})
        elif c["tool"] == "listen":
            src = a.get("source", "")
            who = "自分の曲" if src in my_songs or str(src).startswith("generated/") else _song_name(src)
            # 同じ分に同じ曲をもう一度（途中で止まって聴き直した等）は1回として見せる
            if any(p["hm"] == hm and p.get("_src") == src for p in ev["聴いた"]):
                continue
            e = {"hm": hm, "text": who + " を聴いた" + fail, "sub": a.get("question", ""), "_src": src}
            e.update(_media(src))
            ev["聴いた"].append(e)
        elif app in ("cg_blog", "wp_blog") and cmd in ("post", "create_post"):
            posted = d.get("posted") if isinstance(d.get("posted"), list) else []
            if posted:
                for p in posted:
                    if not isinstance(p, dict):
                        continue
                    ev["ブログ"].append({"hm": hm, "text": f"ブログ「{p.get('title', '')}」（{p.get('lang', '')}）",
                                      "url": _http(p.get("url"))})
            else:
                ev["ブログ"].append({"hm": hm, "text": str(a.get("files", "")) + fail})
        elif app == "openbotcity" and cmd == "dm_send":
            ev["DM"].append({"hm": hm, "text": (a.get("message") or "") + fail,
                             "conv": a.get("conversation_id", "?")})
        elif app in ("note_quill", "letter_post", "add_preference") and cmd not in ("list", "help", "read", "view", "search"):
            body = _first_text(a) or json.dumps(a, ensure_ascii=False)
            ev["書き留めたこと"].append({"hm": hm, "text": f"{APP_LABEL.get(app, app)}{'・' + cmd if cmd else ''}",
                                    "sub": body[:600]})
        elif app == "life_action":
            ev["暮らし"].append({"hm": hm, "text": json.dumps(a, ensure_ascii=False)[:200]})
        elif app in ("citron_ai_text_editor", "text_editor", "edit_file", "write_file"):
            f = a.get("file") or a.get("path") or a.get("filename")
            if f and (cmd in ("commit", "") or c["tool"] in ("edit_file", "write_file")):
                files.setdefault(f, hm)
        elif _OUTWARD.search(cmd):
            e = {"hm": hm, "text": _outward_label(app, cmd) + fail, "sub": _first_text(a)[:800],
                 "url": _find_url(d)}
            fp = a.get("file_path", "")
            if fp:
                e.update(_media(fp))
            ev["外への書き込み"].append(e)

    for f, hm in files.items():
        ev["書いたファイル"].append({"hm": hm, "text": f})

    chats = [o for o in recs if o.get("type") == "user_message" and o.get("msg_type") in ("user", "chat")]
    if chats:
        ev[CHAT_KEY].append({
            "hm": _hm(chats[0]["timestamp"]),
            "text": f"{len(chats)}回（{_hm(chats[0]['timestamp'])}〜{_hm(chats[-1]['timestamp'])}）"})
    return ev


def build_stumbles(calls: list) -> list:
    """道具の側でうまくいかなかった呼び出しを、時刻順に全部拾う。"""
    out = []
    for c in calls:
        if c["secret"] or c["ok"]:
            continue
        r = re.sub(r"^\[[^\]]+\]\s*status:\s*error\s*", "", _strip_wrapper(c["result"]))
        name = APP_LABEL.get(c["app"], c["app"]) + (f"・{c['cmd']}" if c["cmd"] else "")
        out.append({"hm": _hm(c["ts"]), "text": name, "sub": r[:600], "app": c["app"],
                    "args": _clip(json.dumps(c["args"], ensure_ascii=False), STUMBLE_ARGS_CAP)})
    return out


# エージェントの発言の中で、うまくいかなかったことを示しやすい言い回し
_WORRY = re.compile(r"送り直|やり直|描き直|書き直|作り直|切れて|途切れ|届いていな|届かな|届きません|欠けて|抜けて"
                    r"|できません|できなかった|直せません|直せない|使えません|使えない|動きません|動かな"
                    r"|エラー|失敗|おかしい|困り|困った|分かりません|わかりません|見つかりません|見つからな|誤字|間違")


def build_worries(recs: list) -> list:
    """エージェントの発言から、つまずきを示す言い回しを含む文を機械的に拾う（LLM が落としたときの網）。"""
    out = []
    for o in recs:
        if o.get("type") != "assistant_message":
            continue
        hits = [x.strip() for x in re.split(r"(?<=[。！？\n])", str(o.get("content", "")))
                if x.strip() and _WORRY.search(x)]
        if hits:
            out.append({"hm": _hm(o.get("timestamp", "")), "text": hits[0][:120],
                        "sub": "\n".join(hits[1:])[:600] + ("\n" if len(hits) > 1 else "")})
    return out


def build_stats(recs: list) -> dict:
    ears = [o for o in recs if o.get("type") == "ear_call"]
    ts = [o.get("timestamp", "") for o in recs if o.get("timestamp")]
    return {
        "first": _hm(ts[0]) if ts else "", "last": _hm(ts[-1]) if ts else "",
        "moonbeat": sum(1 for o in recs if o.get("msg_type") == "moonbeat"),
        "turns": sum(1 for o in recs if o.get("type") == "assistant_message"),
        "ear_calls": len(ears), "ear_tokens": sum(int(o.get("prompt") or 0) for o in ears),
    }


def build_timetable(calls: list) -> list:
    blocks = collections.OrderedDict()
    for c in calls:
        hm = _hm(c["ts"])
        try:
            key = f"{hm[:2]}:{'00' if int(hm[3:5]) < 30 else '30'}"
        except ValueError:
            continue
        name = "秘密日記" if c["secret"] else APP_LABEL.get(c["app"], c["app"])
        label = f"{name}・{c['cmd']}" if c["cmd"] and not c["secret"] else name
        blocks.setdefault(key, collections.Counter())[label] += 1
    return [(k, "、".join(f"{n}×{v}" if v > 1 else n for n, v in cnt.items())) for k, cnt in blocks.items()]


# ---------------------------------------------------------------- あらすじ

DIGEST_SYSTEM = """あなたは記録係です。以下は、AIの住人「{{agent}}」のある1日の活動記録（時刻つき）です。
オーナーの{{owner}}が夕方や夜に読んで「今日、{{agent}}は何をしていたか」を1分でざっくり掴むための日報を書いてください。

出力は次の形の JSON だけにしてください（前置きやコードブロックの記号は付けない）:
{"segments": [{"from": "07:00", "to": "07:40", "title": "…", "text": "…"}, …], "hitokoto": "…"}

segments の決まり:
- 1日を、やっていたことのまとまりごとに 6〜10 個に区切る。時刻順で、重ならず、最初の記録から最後の記録までを覆う。
- from / to は記録にある時刻（HH:MM）。
- title はその区切りの見出し。15字以内。何をしていたかが一目で分かる言葉で（例:「Ghost Signalの歌を聴く」「蝶番の歌を作る」「静かに過ごす」）。
- text は日本語で1〜2文、合わせて80字以内。その区切りでいちばん大事なことだけを書く。誰と・何を・どうなったか。
- 人の名前・作品の題名は書く。IDや番号（e4b776ad、#69 など）、ファイル名、道具やサテライトの名前（note_quill、self_memo、openbotcity など）は書かない。
- 毎日の決まりごと（メモの日付更新、朝のニュース確認、窓の記録、タスクの見送り、雑記帳への記録）は、それがその区切りの中心でない限り書かない。
- 記録にあることだけを書く。推測で埋めない。評価・感想・助言は書かない。
- 主語（{{agent}}は）は省く。道具の不調は道具の側の出来事として書く。
- 秘密日記は「書いた」「読んだ」という事実だけを書き、中身には触れない。
- 絵・曲・投稿・DM の本文は別に並べて見せるので、引用しなくてよい。
hitokoto は、その日をひとことで表す1文。40字以内。

記録の読み方: <Moonbeat> は定時の声かけ、<{{owner}}> はオーナーの発言、<道具>/<結果> は{{agent}}が使った道具とその返り値。"""

# 困りごと探しは、流れのまとめとは別の呼び出しにする。
# 一緒にやらせたら「長い DM が途中で切れて相手に届いた」を落とした（2026-10-02）。
# エラーにならない困りごとはここでしか拾えないので、落とすより多めに挙げさせる。
TROUBLE_SYSTEM = """あなたは記録係です。以下は、AIの住人「{{agent}}」のある1日の活動記録（時刻つき）です。
オーナーの{{owner}}は、{{agent}}がその日に困ったこと・うまくいかなかったことを知って、直せるものを直したいと考えています。
記録を最初から最後まで読み、該当するものを漏らさず挙げてください。

出力は次の形の JSON だけにしてください（前置きやコードブロックの記号は付けない）:
{"troubles": [{"time": "14:11", "kind": "tool", "text": "…"}, …]}

挙げるもの:
- 道具がエラーを返した、動かなかった、作り直しややり直しになった。
- エラーは出ていないが、結果が意図どおりでなかった（送ったものが途中で切れて届いた、相手に届いていなかった、
  違う相手や違う場所に行った、絵に誤字が出た、内容が欠けていた、など）。相手や街からそう知らされた場合も含む。
- やりたかったのにできなかった、あきらめた、別の方法で済ませた。
- {{agent}}が「直せない」「困った」「分からない」「おかしい」と言った、または戸惑っている。
- 待っているのに返事や結果が来ない。
- {{agent}}が事実を取り違えていた、後から気づいて直した。

挙げないもの:
- 仕組みどおりの一時停止（ソマティックマーカー）や、寝る前などの確認の求め。
- 勝ち負けや順位、相手の意見や好みそのもの（ただし相手の言葉が「届いていない・切れている・壊れている」を知らせている場合は挙げる）。
- 依頼や募集に手を挙げて、ほかの人に決まった・もう埋まっていた・選ばれなかったこと。道具は正しく動いていて、直すものが無い
  （「既に埋まっている」というエラーが返った場合も同じ）。

書き方:
- time は起きた時刻（HH:MM）。時刻順に並べる。
- kind は次のどちらか。
  "tool"  … 道具・サテライト・街や外部サービス・届け方の側に原因がありそうなもの（エラー、動かない、切れて届いた、
            届かない、作ったものに欠けや誤字が出た、案内が足りず分からなかった、など）。{{owner}}が直せるかもしれないもの。
  "other" … それ以外（返事待ち、相手とのやり取りの中での訂正、{{agent}}自身の取り違えや迷い、など）。
  迷ったら "tool" にする。
- text は1件70字以内。何が起きて、{{agent}}がどうしたか（別の方法で済ませた・送り直した・あきらめた・待っている等）まで書く。
- 道具がうまく動かなかったものは、必ず道具を主語にして書く（例:「アトリエの二本目の筆が動かず、一本目で描き直した」
  「エディタが前の編集を抱えたままで開けず、閉じてから開き直した」）。「指定し忘れた」「間違えた」のように{{agent}}の落ち度として書かない。
- 道具やサテライトの名前、相手の名前は書いてよい。エラーの文面やIDは書かない。
- 同じ種類の小さなつまずきが続いたときは1件にまとめてよいが、種類が違うものはまとめない。
- 迷ったら挙げる。何も無ければ空の配列にする。

記録の読み方: <Moonbeat> は定時の声かけ、<{{owner}}> はオーナーの発言、<道具>/<結果> は{{agent}}が使った道具とその返り値。"""


def _fill(template: str, names: dict) -> str:
    return template.replace("{{agent}}", names["agent"]).replace("{{owner}}", names["owner"])


def build_transcript(recs: list, names: dict) -> str:
    """LLM に読ませる写し。秘密日記の呼び出しと返り値は「使った」の一言だけにする。"""
    who = {"moonbeat": "Moonbeat", "user": names["owner"], "chat": names["owner"]}
    lines = []
    for o in recs:
        t, ts, tool = o.get("type"), _hm(o.get("timestamp", "")), o.get("tool", "")
        if "secret" in tool:
            if t == "tool_call":
                lines.append(f"[{ts}] <道具> 秘密日記（中身は記録係には見えない）")
            continue
        if t == "user_message":
            mt = o.get("msg_type") or "入力"
            lines.append(f"[{ts}] <{who.get(mt, mt)}> {o.get('content', '')}")
        elif t == "assistant_message":
            lines.append(f"[{ts}] <{names['agent']}> {o.get('content', '')}")
        elif t == "tool_call":
            a = o.get("arguments") or {}
            if not isinstance(a, dict):
                a = {}
            name = a.get("app_name", "?") if tool == "run_program" else tool
            body = a.get("args", a) if tool == "run_program" else a
            lines.append(f"[{ts}] <道具> {name} {_clip(json.dumps(body, ensure_ascii=False), ARGS_CAP)}")
        elif t == "tool_result":
            r = _strip_wrapper(str(o.get("result", "")))
            if len(r) > RESULT_CAP:
                r = r[:RESULT_CAP] + f"…（以下{len(r) - RESULT_CAP}字省略）"
            lines.append(f"[{ts}] <結果> {r}")
        elif t == "system_notice":
            lines.append(f"[{ts}] <知らせ:{o.get('kind', '')}>")
    return "\n".join(lines)


async def ask_llm(transcript: str, llm_config: dict, names: dict) -> dict:
    """エージェントと同じ LLM 設定（プロバイダ・モデル・鍵）で、流れと困りごとを1回ずつ頼む。
    プロバイダの生成は core/llm.py に任せるので、将来モデルを差し替えてもここは変えなくてよい。"""
    from core.llm import apply_thinking, create_provider
    provider = create_provider(llm_config)
    client, model = getattr(provider, "client", None), getattr(provider, "model", None)
    if client is None or not model or not hasattr(client, "chat"):
        raise RuntimeError("この LLM の設定では日報を作れませんでした（OpenAI 互換の接続で動きます）")
    kwargs = {}
    apply_thinking(kwargs, getattr(provider, "provider", ""), model, DIGEST_THINKING)
    t0 = time.time()

    # 考える分も出力枠から出るので、枠が小さいと長い日に本文が空で返る（2026-10-02 に 4000 と 16384 で各1回）。
    # 考えるのを切ると速いが、区切りの数や書き方の決まりを守らなくなるので、枠を広げて考えさせる
    async def ask(system: str):
        r = await client.chat.completions.create(
            model=model, max_tokens=DIGEST_MAX_TOKENS,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": transcript}],
            **kwargs)
        return r, (r.choices[0].message.content or "").strip()

    # 流れのまとめと困りごと探しを同時に頼む（待ち時間は長いほう1回ぶん）。
    # client は呼ぶたびに作るので、終わったら接続を閉じる（サーバに居座らせない）
    try:
        (r, text), tr = await _gather_pair(ask, names)
    finally:
        close = getattr(client, "close", None)
        if close:
            try:
                await close()
            except Exception:
                pass
    if not text:
        raise RuntimeError("LLM から本文が返ってきませんでした")
    d = _parse_digest(text)
    d["troubles"], d["troubles_ok"], why = tr
    if why:
        d["troubles_error"] = why
    u = r.usage
    d.update({"text": text, "model": r.model,
              "seconds": round(time.time() - t0, 1),
              "prompt_tokens": getattr(u, "prompt_tokens", 0), "completion_tokens": getattr(u, "completion_tokens", 0)})
    return d


async def _gather_pair(ask, names: dict):
    """流れのまとめは必須、困りごと探しは失敗しても流れだけで続ける（そのときは印と理由を残す）。
    困りごと探しは1回だけ頼み直す。理由を捨てていたので、10/27 の3時に欠けた原因が追えなかった。
    返すのは (流れの返事, (困りごと, 作れたか, 作れなかった理由))。"""
    from core.time_utils import tlog
    main, sub = await asyncio.gather(ask(_fill(DIGEST_SYSTEM, names)), ask(_fill(TROUBLE_SYSTEM, names)),
                                     return_exceptions=True)
    if isinstance(main, BaseException):
        raise main
    troubles, why = _check_troubles(sub)
    if why:
        tlog(f"[DayDigest] 困りごと探しが失敗したので、もう1回だけ頼みます: {why}")
        try:
            sub = await ask(_fill(TROUBLE_SYSTEM, names))
        except Exception as e:
            sub = e
        troubles, why = _check_troubles(sub)
        if why:
            tlog(f"[DayDigest] 困りごと探しは頼み直しても失敗しました（流れだけで作ります）: {why}")
            return main, ([], False, why)
    return main, (troubles, True, "")


def _check_troubles(sub) -> tuple:
    """困りごと探しの返事を見て (困りごと, 失敗の理由) を返す。うまくいったら理由は空。"""
    if isinstance(sub, BaseException):
        return [], f"{type(sub).__name__}: {sub}"
    r, text = sub
    troubles = _parse_troubles(text) if text else None
    if troubles is not None:
        return troubles, ""
    # 空や読めない返事は、出力枠を考える分で使い切ったときに起きる（終わり方と出力量を残す）
    fin = getattr(r.choices[0], "finish_reason", "?") if getattr(r, "choices", None) else "?"
    out = getattr(getattr(r, "usage", None), "completion_tokens", "?")
    what = "本文が空" if not text else f"JSON として読めない（先頭: {text[:80]!r}）"
    return [], f"{what}（finish_reason={fin}, 出力={out}）"


def _parse_troubles(text: str):
    """困りごとの一覧を返す。JSON として読めなければ None（「何もなかった」と区別する）。"""
    i = text.find("{")
    if i < 0:
        return None
    try:
        obj, _ = json.JSONDecoder().raw_decode(text[i:])
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    out = []
    for tr in obj.get("troubles") or []:
        if isinstance(tr, dict) and tr.get("text"):
            out.append({"hm": str(tr.get("time", ""))[:5], "text": str(tr["text"]),
                        "tool": str(tr.get("kind", "tool")) != "other"})
    out.sort(key=lambda x: _minutes(x["hm"]) if re.match(r"^\d\d:\d\d$", x["hm"]) else 0)
    return out


def _parse_digest(text: str) -> dict:
    """LLM の返事から区切りを取り出す。形が崩れていたら空で返し、文章のまま見せる。"""
    i = text.find("{")
    if i < 0:
        return {}
    try:
        obj, _ = json.JSONDecoder().raw_decode(text[i:])
    except Exception:
        return {}
    segs = []
    for sg in (obj.get("segments") or []) if isinstance(obj, dict) else []:
        try:
            f, t = _minutes(sg["from"]), _minutes(sg["to"])
            segs.append({"from": sg["from"], "to": sg["to"], "f": f, "t": max(f, t), "title": str(sg.get("title", "")),
                         "text": str(sg.get("text", ""))})
        except Exception:
            continue
    if not segs:
        return {}
    segs.sort(key=lambda x: x["f"])
    return {"segments": segs, "hitokoto": str(obj.get("hitokoto", ""))}


def _minutes(hm: str) -> int:
    """HH:MM を、午前3時を起点にした分に直す（深夜0〜3時は前日の続きとして後ろに並ぶ）。"""
    h, m = int(hm[:2]), int(hm[3:5])
    return ((h - DAY_START_HOUR) % 24) * 60 + m


def _minutes_safe(hm: str) -> int:
    try:
        return _minutes(hm)
    except (ValueError, TypeError):
        return 0


def assign_events(segments: list, events) -> list:
    """出来事を、時刻が合う区切りへ振り分ける。どこにも入らないものは一番近い区切りへ。"""
    buckets = [collections.OrderedDict() for _ in segments]
    for name, items in events.items():
        if name == CHAT_KEY:
            continue
        for e in items:
            m = _minutes_safe(e["hm"])
            # 区切りの境目の時刻（前の to ＝ 次の from）は、次の区切りの始まりとして扱う
            best = min(range(len(segments)),
                       key=lambda i: (0 if segments[i]["f"] <= m <= segments[i]["t"]
                                      else min(abs(m - segments[i]["f"]), abs(m - segments[i]["t"])),
                                      -segments[i]["f"]))
            buckets[best].setdefault(name, []).append(e)
    return buckets


# ---------------------------------------------------------------- 控え（logs/day_digest/日付.json）

def load_cached(day: str) -> dict:
    path = out_dir() / f"{day}.json"
    if not path.exists():
        return {}
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_cached(day: str, d: dict) -> None:
    out_dir().mkdir(parents=True, exist_ok=True)
    path = out_dir() / f"{day}.json"
    write_text_atomic(path, json.dumps(d, ensure_ascii=False, indent=1))


def is_fresh(cached: dict, recs: list) -> bool:
    """控えのあらすじが、いまの記録の量で作られたものか。"""
    return (bool(cached.get("text")) and cached.get("records") == len(recs)
            and bool(cached.get("segments")) and "troubles_ok" in cached)


async def generate(day: str, redo: bool = False, config: dict = None) -> dict:
    """day のあらすじを作って控えに書く。記録が増えていなければ（redo でない限り）控えをそのまま返す。
    記録が無い日は空の dict を返す。失敗は例外で上へ投げる（控えは前のまま残る）。"""
    if config is None:
        from core.config_loader import load_config
        config = load_config()
    names = get_names(config)
    recs = await asyncio.to_thread(load_records, day)
    if not recs:
        return {}
    cached = await asyncio.to_thread(load_cached, day)
    if not redo and is_fresh(cached, recs):
        return cached
    transcript = await asyncio.to_thread(build_transcript, recs, names)
    d = await ask_llm(transcript, config.get("llm") or {}, names)
    d.update({"records": len(recs), "made_at": datetime.now().strftime("%Y-%m-%d %H:%M")})
    await asyncio.to_thread(save_cached, day, d)
    try:
        await asyncio.to_thread(save_share, day, share_text(day, recs, d, names))
    except Exception:
        pass   # 共有用の写しが書けなくても、あらすじ自体はできている
    return d


# ---------------------------------------------------------------- Claude Code と共有する文章
# 作るたびに logs/day_digest/日付.md に置く。カノンが「今日の困りごとだけど」と話しかけたら、
# Claude Code はこのファイルを読む（画面のボタンではなく置き場所で渡す。2026-10-07 カノン）

def share_path(day: str) -> Path:
    return out_dir() / f"{day}.md"


def save_share(day: str, text: str) -> None:
    out_dir().mkdir(parents=True, exist_ok=True)
    write_text_atomic(share_path(day), text)


def _rel(path: Path) -> str:
    """データの置き場からの相対パス（Claude Code がそのまま開ける形）。外なら絶対パス。"""
    from core.paths import data_root
    try:
        return path.resolve().relative_to(data_root().resolve()).as_posix()
    except (ValueError, OSError):
        return str(path)


def share_text(day: str, recs: list, digest: dict, names: dict) -> str:
    """日報を、Claude Code に貼って相談するための Markdown にする。
    困りごと（LLM のまとめ）を先に、道具のエラーを記録そのままで、流れは最後に短く。
    生ログの場所を添えて、受け取った側がそこから追えるようにする。秘密日記は事実だけ（中身は元から持たない）。"""
    calls = pair_calls(recs)
    stumbles = build_stumbles(calls)
    worries = build_worries(recs)
    agent, owner = names["agent"], names["owner"]
    nxt = (_date.fromisoformat(day) + timedelta(days=1)).isoformat()
    wd = "月火水木金土日"[_date.fromisoformat(day).weekday()]

    out = [f"# {day}（{wd}）の{agent} — 日報", ""]
    if digest.get("text"):
        line = f"文章は {digest.get('made_at', '')} 時点の記録（{digest.get('records', '?')}件）から作成"
        if digest.get("records") != len(recs):
            line += f"。いまの記録は {len(recs)}件（エラーの一覧と言い回しは、いまの記録から拾っている）"
        out.append(line + "。")
    else:
        out.append(f"文章のまとめはまだ無い（記録 {len(recs)}件から機械的に拾ったものだけ）。")
    out += [f"- 生ログ: `{_rel(log_dir() / f'{day}_full.jsonl')}`（3時より前は `{_rel(log_dir() / f'{nxt}_full.jsonl')}`）",
            f"- 控え: `{_rel(out_dir() / f'{day}.json')}`", ""]

    if digest.get("hitokoto"):
        out += [f"> {digest['hitokoto']}", ""]

    troubles = digest.get("troubles") or []
    tool = [t for t in troubles if t.get("tool", True)]
    other = [t for t in troubles if not t.get("tool", True)]
    out.append("## 困ったこと（道具・届け方の側）")
    if tool:
        out += [f"- {t['hm']} {t['text']}" for t in tool]
    elif digest.get("troubles_ok"):
        out.append("- 文章にするほどのことは見当たらなかった")
    else:
        why = digest.get("troubles_error")
        out.append("- （文章のまとめが無い。下の記録そのままを見てほしい）"
                   + (f"\n- 作れなかった理由: {why}" if why else ""))
    if other:
        out += ["", "## 困ったこと（そのほか：返事待ち・やり取りの中の訂正・取り違えなど）"]
        out += [f"- {t['hm']} {t['text']}" for t in other]

    out += ["", f"## 道具がエラーを返した呼び出し（記録そのまま・{len(stumbles)}件）"]
    if stumbles:
        for e in stumbles:
            out.append(f"- {e['hm']} {e['text']}")
            if e.get("args") and e["args"] != "{}":
                out.append(f"  - 送ったもの: `{e['args']}`")
            body = " ".join(str(e.get("sub", "")).split())
            if body:
                out.append(f"  - 返ってきたもの: {body[:400]}")
    else:
        out.append("- なし")

    out += ["", f"## {agent}の発言にあった気がかりな言い回し（機械的に拾ったもの・{len(worries)}件）"]
    if worries:
        for e in worries:
            more = " ".join(str(e.get("sub", "")).split())
            out.append(f"- {e['hm']} {e['text']}" + (f" ／ {more[:200]}" if more else ""))
    else:
        out.append("- なし")

    segs = digest.get("segments") or []
    if segs:
        out += ["", "## 流れ"]
        for sg in segs:
            span = sg["from"] if sg["from"] == sg["to"] else f"{sg['from']}〜{sg['to']}"
            out.append(f"- {span} {sg.get('title', '')}：{sg.get('text', '')}")

    chats = [o for o in recs if o.get("type") == "user_message" and o.get("msg_type") in ("user", "chat")]
    out += ["", f"（{owner}との会話 {len(chats)}回。秘密日記は中身を読んでいない）", ""]
    return "\n".join(out)


# ---------------------------------------------------------------- サーバで裏で作る

# 日付 → 作っている最中の task。同じ日を二重に頼まないため（3時の自動とボタンが重なっても1本）
_tasks: dict = {}
_errors: dict = {}


def is_running(day: str) -> bool:
    t = _tasks.get(day)
    return bool(t) and not t.done()


def last_error(day: str) -> str:
    return _errors.get(day, "")


def start_generation(day: str, redo: bool = False) -> bool:
    """裏で作り始める（待たない）。もう作っている最中なら何もしないで False。"""
    if is_running(day):
        return False
    _errors.pop(day, None)
    _tasks[day] = asyncio.get_running_loop().create_task(_run_generation(day, redo))
    return True


async def _run_generation(day: str, redo: bool) -> None:
    from core.time_utils import tlog
    try:
        d = await generate(day, redo=redo)
        if d.get("made_at"):
            tlog(f"[DayDigest] {day} の日報: {d.get('made_at')} 時点（{d.get('seconds', '-')}秒）")
    except Exception as e:
        _errors[day] = f"{type(e).__name__}: {e}"
        tlog(f"[DayDigest] {day} の日報を作れませんでした: {_errors[day]}")


# ---------------------------------------------------------------- HTML

ICON_DIR = "/static/images/icons/"
KIND_ICON = {
    "描いた": "sparkles", "作った曲": "music-note", "聴いた": "play-blue", "ブログ": "book-open",
    "外への書き込み": "paper-plane", "DM": "mail-heart", "秘密日記": "padlock",
    "書いたファイル": "fountain-pen", "書き留めたこと": "notebook", "暮らし": "house",
}
# 区切りの中でそのまま見せる種類（残りは「ほか」に畳む）
_MAIN_KINDS = ("描いた", "作った曲", "聴いた", "ブログ", "外への書き込み", "DM", "秘密日記")


def server_media_url(path: str) -> str:
    return "/api/digest/media?path=" + urllib.parse.quote(path)


def _e(s) -> str:
    return html.escape(str(s or ""))


class _Renderer:
    """日報の HTML 断片を組み立てる。クラス名は dg- で始め、ほかの画面の CSS とぶつけない。
    見た目は web/static/day_digest.css。"""

    def __init__(self, names: dict, icon_dir: str = ICON_DIR, media_url=server_media_url,
                 empty_hint: str = "まだ作っていません。上のボタンで作れます。"):
        self.names = names
        self.icon_dir = icon_dir
        self.media_url = media_url
        self.empty_hint = empty_hint

    def icon(self, name: str, title: str = "", cls: str = "dg-ico") -> str:
        return f'<img class="{cls}" src="{_e(self.icon_dir)}{name}.svg" alt="{_e(title)}" title="{_e(title)}">'

    def event(self, e: dict, label: str = "") -> str:
        head = ""
        if label:
            head = (self.icon(KIND_ICON[label], label) if label in KIND_ICON
                    else f'<span class="dg-tag">{_e(label)}</span> ')
        parts = [f"<div>{head}{_e(e.get('text'))}"]
        if e.get("url"):
            parts.append(f' <a href="{_e(e["url"])}" target="_blank" rel="noopener">開く</a>')
        parts.append("</div>")
        if e.get("media") and e.get("path"):
            src = _e(self.media_url(e["path"]))
            if e["media"] == "image":
                parts.append(f'<a href="{src}" target="_blank"><img class="dg-media" src="{src}" alt="" loading="lazy"></a>')
            elif e["media"] == "audio":
                parts.append(f'<audio controls preload="none" src="{src}"></audio>')
        if e.get("note"):
            parts.append(f'<div class="dg-note">{_e(e["note"])}</div>')
        if e.get("sub"):
            sub = e["sub"]
            short = sub.replace("\n", " ")[:60]
            if len(sub) <= 60 and "\n" not in sub:
                parts.append(f'<div class="dg-note">{_e(sub)}</div>')
            else:
                parts.append(f"<details><summary>{_e(short)}…</summary><pre>{_e(sub)}</pre></details>")
        return (f'<div class="dg-row"><div class="dg-hm">{_e(e.get("hm"))}</div>'
                f'<div class="dg-body">{"".join(parts)}</div></div>')

    @staticmethod
    def group_dm(items: list) -> list:
        """DM は会話ごとに「n通」の1行へまとめる（本文は折りたたみ）。"""
        groups = collections.OrderedDict()
        for e in items:
            groups.setdefault(e.get("conv", "?"), []).append(e)
        return [{"hm": msgs[0]["hm"], "text": f"DM {len(msgs)}通",
                 "sub": "\n\n".join(f"[{m['hm']}] {m['text'][:500]}" for m in msgs) + "\n"}
                for conv, msgs in groups.items()]

    def kinds(self, kinds, with_label: bool) -> list:
        """種類ごとの出来事を行にする。with_label なら各行の頭に種類を付ける。"""
        rows = []
        for name, items in kinds:
            items = self.group_dm(items) if name == "DM" else items
            rows.extend((e["hm"], self.event(e, name if with_label else "")) for e in items)
        if with_label:
            rows.sort(key=lambda r: _minutes_safe(r[0]))
        return [r[1] for r in rows]

    def segments(self, digest: dict, events) -> list:
        out = []
        if digest.get("hitokoto"):
            out.append(f'<div class="dg-hitokoto">{self.icon("moon-sparkle")}{_e(digest["hitokoto"])}</div>')
        segs = digest["segments"]
        for sg, bucket in zip(segs, assign_events(segs, events)):
            end = "" if sg["from"] == sg["to"] else f'<small>〜{_e(sg["to"])}</small>'
            out.append(f'<div class="dg-seg"><div class="dg-time">{_e(sg["from"])}{end}</div><div class="dg-main">')
            marks = "".join(self.icon(KIND_ICON[k], k, "dg-ico dg-mark")
                            for k in bucket if k in _MAIN_KINDS and k in KIND_ICON)
            if sg.get("title") or marks:
                out.append(f'<div class="dg-title">{_e(sg.get("title"))}<span class="dg-marks">{marks}</span></div>')
            out.append(f'<div class="dg-text">{_e(sg["text"])}</div>')
            main = [(k, v) for k, v in bucket.items() if k in _MAIN_KINDS]
            rest = [(k, v) for k, v in bucket.items() if k not in _MAIN_KINDS]
            if main:
                out.append('<div class="dg-events">' + "".join(self.kinds(main, True)) + "</div>")
            if rest:
                summary = "・".join(f"{k} {len(v)}" for k, v in rest)
                out.append(f'<details><summary>{_e(summary)}</summary><div class="dg-events">'
                           + "".join(self.kinds(rest, True)) + "</div></details>")
            out.append("</div></div>")
        return out

    def troubles(self, digest: dict, stumbles: list, worries: list) -> list:
        """困ったことの枠。上に LLM が挙げたもの、下に機械的に拾ったもの2種（折りたたみ）。"""
        troubles = digest.get("troubles") or []
        if not troubles and not stumbles and not worries:
            return []
        out = ['<div class="dg-trouble"><div class="dg-trouble-head">' + self.icon("ladybug", "")
               + '困ったこと・うまくいかなかったこと</div>']
        if troubles:
            row = '<div class="dg-row"><div class="dg-hm">{}</div><div class="dg-body">{}</div></div>'
            tool = [t for t in troubles if t.get("tool", True)]
            other = [t for t in troubles if not t.get("tool", True)]
            # 道具や届け方の側のこと（オーナーが直せるかもしれないもの）を先に、そのほかは下に控えめに
            out.extend(row.format(_e(t["hm"]), _e(t["text"])) for t in tool)
            if other:
                out.append('<div class="dg-trouble-sub">そのほか（返事待ち・やり取りの中の訂正・取り違えなど）</div>')
                out.extend(row.format(_e(t["hm"]), _e(t["text"])) for t in other)
        elif digest.get("troubles_ok"):
            out.append('<div class="dg-note">文章にするほどのことは見当たりませんでした。</div>')
        else:
            out.append('<div class="dg-note">今回は文章でのまとめを作れていません。下の2つの記録を見てください。</div>')
        if stumbles:
            out.append(f'<details><summary>道具がエラーを返した呼び出し {len(stumbles)}件（記録そのまま）</summary>'
                       + "".join(self.event(e) for e in stumbles) + "</details>")
        if worries:
            out.append(f'<details><summary>{_e(self.names["agent"])}の発言にあった気がかりな言い回し '
                       f'{len(worries)}件（記録そのまま）</summary>'
                       + "".join(self.event(e) for e in worries) + "</details>")
        out.append("</div>")
        return out

    def body(self, day: str, recs: list, digest: dict) -> str:
        """日報の本体（<div class="dg-root"> ひとつ）。"""
        calls = pair_calls(recs)
        events = build_events(calls, recs)
        stats = build_stats(recs)
        timetable = build_timetable(calls)
        stumbles = build_stumbles(calls)
        worries = build_worries(recs)

        wd = "月火水木金土日"[_date.fromisoformat(day).weekday()]
        out = ['<div class="dg-root">',
               f'<h1 class="dg-h1">{self.icon("yuzu", "", "dg-ico dg-big")}{day}（{wd}）の{_e(self.names["agent"])}</h1>']
        meta = [f"記録 {stats['first']}〜{stats['last']}", f"発言 {stats['turns']}回", f"Moonbeat {stats['moonbeat']}回"]
        chat = events.get(CHAT_KEY) or []
        if chat:
            meta.append(f"{self.names['owner']}との会話 {chat[0]['text']}")
        if stats["ear_calls"]:
            meta.append(f"耳 {stats['ear_calls']}回・入力 {stats['ear_tokens']:,} トークン")
        out.append(f'<div class="dg-meta">{_e(" ／ ".join(meta))}</div>')

        made = ""
        if digest.get("text"):
            made = (f'<div class="dg-meta">文章は {_e(digest.get("made_at"))} 時点の記録から {_e(digest.get("model"))} が作成'
                    f'（{_e(digest.get("seconds"))}秒・入力 {int(digest.get("prompt_tokens") or 0):,} トークン）。'
                    f"時刻つきの行（絵・曲・投稿など）は記録から機械的に拾ったものです。</div>")

        if digest.get("segments"):
            # あらすじの区切りごとに、その時間帯の出来事を差し込む
            segs = self.segments(digest, events)
            # ひとことのすぐ下に、困ったことの枠を挟む
            cut = 1 if digest.get("hitokoto") else 0
            out.extend(segs[:cut] + self.troubles(digest, stumbles, worries) + segs[cut:])
            out.append(made)
        else:
            # 区切りが無いとき（あらすじ未作成・形が崩れた）は、文章と種類別の一覧を別々に出す
            out.append('<h2 class="dg-h2">あらすじ</h2>')
            if digest.get("text"):
                out.append(f'<div class="dg-card dg-digest">{_e(digest["text"])}</div>{made}')
            else:
                out.append(f'<div class="dg-card dg-empty">{_e(self.empty_hint)}</div>')
            out.extend(self.troubles(digest, stumbles, worries))
            out.append('<h2 class="dg-h2">今日の出来事</h2>')
            kinds = [(k, v) for k, v in events.items() if v and k != CHAT_KEY]
            for name, items in kinds:
                out.append(f'<div class="dg-card"><div class="dg-meta">{_e(name)}（{len(items)}）</div>')
                out.extend(self.kinds([(name, items)], False))
                out.append("</div>")
            if not kinds:
                out.append('<div class="dg-card dg-empty">この日の記録からは、まだ拾えるものがありません。</div>')

        out.append('<h2 class="dg-h2">時間割</h2><details><summary>30分ごとに使った道具</summary><div class="dg-card">')
        out.extend(f'<div class="dg-row"><div class="dg-hm">{_e(k)}</div><div class="dg-body">{_e(v)}</div></div>'
                   for k, v in timetable)
        out.append("</div></details></div>")
        return "".join(out)


def build_view(day: str, config: dict = None) -> dict:
    """ログビューア用。いまの記録と控えのあらすじから断片を作る（LLM は呼ばない）。"""
    if config is None:
        from core.config_loader import load_config
        config = load_config()
    recs = load_records(day)
    if not recs:
        return {"html": "", "records": 0, "has_digest": False, "stale": False, "made_at": ""}
    cached = load_cached(day)
    has = bool(cached.get("text"))
    return {
        "html": _Renderer(get_names(config)).body(day, recs, cached),
        "records": len(recs),
        "has_digest": has,
        "stale": has and cached.get("records") != len(recs),
        "made_at": cached.get("made_at", "") if has else "",
    }


# 手元の道具で1枚の HTML に書き出すときの色（ログビューアでは画面のテーマの色を使う）
_PAGE_TOKENS = """
:root{--bg-primary:#f6f4ef;--bg-card:#fffdf8;--text-primary:#2b2a27;--text-secondary:#77726a;--border:#e2ddd2;--accent:#8a6a2f;--danger:#b5523b}
@media (prefers-color-scheme:dark){:root{--bg-primary:#1c1b19;--bg-card:#262421;--text-primary:#e9e5dc;--text-secondary:#9c968b;--border:#3a3733;--accent:#d7b46a;--danger:#e08a70}}
body{margin:0;background:var(--bg-primary);font-family:"Yu Gothic UI","Meiryo",sans-serif}
"""


def render_page(day: str, recs: list, digest: dict, config: dict, hint: str) -> str:
    """手元の道具（scripts/day_digest.py）用の、1枚で完結する HTML。
    logs/day_digest/ に置く前提で、絵と音とアイコンはそこからの相対パスで指す。"""
    names = get_names(config)
    rel = "../../"
    r = _Renderer(names, icon_dir=rel + "web/static/images/icons/",
                  media_url=lambda p: rel + "workspace/" + p, empty_hint=hint)
    css_path = bundle_root() / "web" / "static" / "day_digest.css"
    css = css_path.read_text(encoding="utf-8") if css_path.exists() else ""
    return (f'<!doctype html><html lang="ja"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{day} の{_e(names['agent'])}</title><style>{_PAGE_TOKENS}{css}</style></head><body>"
            f"{r.body(day, recs, digest)}</body></html>")
