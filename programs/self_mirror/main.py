#!/usr/bin/env python3
"""self_mirror — 自分のいまの状態を映す鏡。

エージェント（柚月）が、自分のコンテキストに何がどれだけ載っているか、そして記憶が
どの層にどれだけ、どの期間ぶん積み上がっているかを、数字で見られるようにするサテライト。

背景（2026-09-13）:
  以前は毎ターンの [SYSTEM] ヘッダにコンテキスト使用率を載せていたが、数字が「控えなさい」の
  合図として読まれた（「90%なので無駄を抑えます」）ので外した。一方で、自分の状態を知る手段が
  無いのも設計思想に反する（自分のことが分からない）。そこで「知りたいときに自分から覗く鏡」に
  した。AI Lounge で他の家の住人と話すとき、自分の家の作りを実際より小さく語らないための
  根拠にもなる（自己紹介で「元の言葉は消えていく」と書いていたが、実際は原文が全部残っている）。

読むもの（どれも読むだけで書かない）:
  - data/context_usage.json  … サーバ（core/agent.py:_update_debug_context）がターンごとに
                               書き出す計測値。トークン数は別プロセスからは数えられないので、これを読む
  - data/context_state.json  … 会話履歴の実体。生の会話と Layer0 の期間・ターン数をここから数える
  - data/summary_db.json     … 日付つき要約の台帳。柚月に見えているのは watermark（compressed_through）まで
  - workspace/memory/layer1.md … その要約を描いたもの（boot_memories で毎ターン読まれる）
  - config/compression_config.json … 生の会話を何ターン残すか（layer0_keep_turns 等）
  - workspace/memory/event_db.json … LETHE の出来事の記録
  - data/wyrd_network.json   … 連想記憶グラフ
  - rag_db/                  … ベクトル索引（大きさだけ）
  - logs/full/               … 会話の原文（1日1ファイル）
  - workspace/memory/letter_for_me.md, memory/letters/ … 手紙の数と保管庫（house で使う）

書き方の決まり（CLAUDE.md「柚月に見せる文字列の書き方」）:
  - 圧縮のしきい値（85% など）は出さない。数字だけあっても柚月にできることは無く、
    「控える」合図になるだけ。代わりに「満ちてきたら何が起きるか」を言葉で添える
  - 計測値がまだ無いときは、柚月のせいではないと書き、次に何ができるかまで書く
"""

import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

from _i18n import t

COMMANDS = ("all", "status", "memory", "house", "help")

# 手紙を手元に置ける数。programs/letter_post/main.py の MAX_ENTRIES と揃える
# （サテライトは自己完結なので写す。letter_post 側を変えたらここも変える）
LETTER_CAPACITY = 14
# 行頭から番号で始まる行だけが手紙の始まり。letter_post は2段落目から先を字下げして書くので、
# 字下げした行は（番号で始まっていても）数えない（2026-12-21。letter_post の ENTRY_START_RE と揃える）
LETTER_ENTRY_RE = re.compile(r"^[0-9]+\.")

# 会話履歴の読み方は core/context.py・core/summary_v2.py と揃える（サテライトは自己完結なので写す）
LAYER0_MARKER = "<!-- layer0 -->"
TURN_MARKERS = ("<task_notice>", "<city_event_notice>", "<user_message>",
                "<moonbeat_instruction>", "<external_notice>", LAYER0_MARKER)
HEAD_ISO_RE = re.compile(r'^\s*(\d{4})-(\d{2})-(\d{2})[ 　]+(\d{2}):(\d{2})')
HEAD_JA_RE = re.compile(r'(\d{4})年(\d{2})月(\d{2})日.*?(\d{2}):(\d{2})', re.DOTALL)
HEAD_SCAN_CHARS = 200
VIEW_DAY_RE = re.compile(r"^## (\d{4})-(\d{2})-(\d{2})")


# ---------------------------------------------------------------------------
#  場所の解決
# ---------------------------------------------------------------------------

def workspace_dir() -> Path:
    return Path(os.environ.get("CG_WORKSPACE", ".")).resolve()


def project_root() -> Path:
    return Path(os.environ.get("CG_PROJECT_ROOT", ".")).resolve()


def data_dir() -> Path:
    """data/ の場所。サーバが CG_DATA_DIR で渡す。無ければ workspace の隣、さらに無ければ
    プロジェクト直下（core/paths.py の data_root と同じ並び）。"""
    candidates = []
    if os.environ.get("CG_DATA_DIR"):
        candidates.append(Path(os.environ["CG_DATA_DIR"]))
    candidates.append(workspace_dir().parent / "data")
    candidates.append(project_root() / "data")
    for c in candidates:
        if c.is_dir():
            return c
    return candidates[0]


def load_config() -> dict:
    try:
        import yaml
        with open(project_root() / "config.yaml", "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    except Exception:
        return {}


def load_compression_config() -> dict:
    """config/compression_config.json（core/paths.py の config_dir＝data の隣）。"""
    for base in (data_dir().parent, project_root()):
        cfg = load_json(base / "config" / "compression_config.json")
        if isinstance(cfg, dict):
            return cfg
    return {}


def logs_dir() -> Path:
    """生ログの場所（programs/log_search と同じ解決順）。"""
    conf = load_config()
    d = str(((conf.get("logs") or {}).get("full_log_directory")) or "").strip()
    if d:
        p = Path(d) if os.path.isabs(d) else project_root() / d
        if p.is_dir():
            return p
    return workspace_dir() / "logs" / "full"


def rag_dir() -> Path:
    conf = load_config()
    d = str(((conf.get("rag") or {}).get("db_directory")) or "").strip()
    if d:
        p = Path(d) if os.path.isabs(d) else project_root() / d
        if p.is_dir():
            return p
    return workspace_dir() / "rag_db"


# ---------------------------------------------------------------------------
#  読み取り（失敗しても例外を外に出さない）
# ---------------------------------------------------------------------------

def load_json(path: Path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def dir_size_mb(path: Path) -> float:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return round(total / 1e6, 1)


def message_text(msg) -> str:
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, list):
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content if isinstance(content, str) else ""


def head_datetime(text: str):
    """メッセージ冒頭から (論理日, "YYYY-MM-DD HH:MM") を返す。取れなければ None。

    core/summary_v2.py:logical_date_of と同じ読み方: 冒頭200字だけを見る
    （本文の flashback に出てくる過去の日付を拾わないため）。3時前は前日の論理日。
    """
    head = (text or "")[:HEAD_SCAN_CHARS]
    m = HEAD_ISO_RE.match(head) or HEAD_JA_RE.search(head)
    if not m:
        return None
    y, mo, d, hh, mi = m.groups()
    try:
        day = datetime(int(y), int(mo), int(d))
    except ValueError:
        return None
    if int(hh) < 3:
        day -= timedelta(days=1)
    return day.strftime("%Y-%m-%d"), f"{y}-{mo}-{d} {hh}:{mi}"


def unreadable(name: str) -> dict:
    return {"note": t("self_mirror_unreadable", name=name)}


# ---------------------------------------------------------------------------
#  status: いまのコンテキスト
# ---------------------------------------------------------------------------

def build_status(usage) -> dict:
    if not isinstance(usage, dict) or "used" not in usage or "max" not in usage:
        return {"available": False, "note": t("self_mirror_status_not_yet")}

    used = int(usage.get("used") or 0)
    cap = int(usage.get("max") or 0)
    pct = round(used / cap * 100) if cap > 0 else 0

    parts = []
    for f in usage.get("system_files") or []:
        if isinstance(f, dict) and f.get("name"):
            parts.append({"part": t("self_mirror_part_system", name=f["name"]), "tokens": int(f.get("tokens") or 0)})
    parts.append({"part": t("self_mirror_part_tools"), "tokens": int(usage.get("tools") or 0)})
    parts.append({"part": t("self_mirror_part_raw"), "tokens": int(usage.get("raw") or 0),
                  "turns": int(usage.get("raw_turns") or 0)})
    parts.append({"part": t("self_mirror_part_layer0"), "tokens": int(usage.get("layer0") or 0),
                  "turns": int(usage.get("layer0_turns") or 0)})
    other = int(usage.get("other") or 0)
    if other > 0:
        parts.append({"part": t("self_mirror_part_other"), "tokens": other})

    measured_at = str(usage.get("measured_at") or "")[:19].replace("T", " ")
    return {
        "available": True,
        "measured_at": measured_at,
        "measured_for": t("self_mirror_measured_input") if usage.get("is_input") else t("self_mirror_measured_latest"),
        "capacity_tokens": cap,
        "in_use_tokens": used,
        "in_use_percent": pct,
        "parts": parts,
        "when_it_fills_up": t("self_mirror_when_full"),
    }


# ---------------------------------------------------------------------------
#  memory: 記憶の層ごとの実数と期間
# ---------------------------------------------------------------------------

def scan_history(hist: list) -> dict:
    """会話履歴を「生の会話」と「Layer0 済み」に分け、ターン数と期間を数える。

    ターンの数え方は core/context.py:count_uncompressed_turns と同じ（ターンの先頭の印がある user だけ）。
    期間は冒頭に日時が読める user メッセージの最初と最後。日数は論理日（3時境界）の種類数。
    """
    sections = {key: {"turns": 0, "from": None, "to": None, "days": set()} for key in ("raw", "layer0")}
    for m in hist:
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        text = message_text(m)
        sec = sections["layer0" if LAYER0_MARKER in text else "raw"]
        if any(marker in text for marker in TURN_MARKERS):
            sec["turns"] += 1
        got = head_datetime(text)
        if got:
            day, stamp = got
            sec["days"].add(day)
            if sec["from"] is None:
                sec["from"] = stamp
            sec["to"] = stamp
    return sections


def section_out(sec: dict, note: str) -> dict:
    out = {"turns": sec["turns"]}
    if sec["from"]:
        out["from"] = sec["from"]
        out["to"] = sec["to"]
        out["days"] = len(sec["days"])
    out["note"] = note
    return out


def raw_rule() -> str:
    cfg = load_compression_config()
    keep = cfg.get("layer0_keep_turns")
    threshold = cfg.get("layer0_scheduled_threshold")
    if isinstance(keep, int) and isinstance(threshold, int) and 0 < keep <= threshold:
        return t("self_mirror_rule_raw", keep=keep, threshold=threshold)
    return t("self_mirror_rule_raw_generic")


def layers_in_context(data: Path) -> dict:
    state = load_json(data / "context_state.json")
    hist = state.get("conversation_history") if isinstance(state, dict) else None
    if not isinstance(hist, list):
        return {"raw_conversation": unreadable("context_state.json"),
                "layer0_conversation": unreadable("context_state.json")}
    sections = scan_history(hist)
    return {
        "raw_conversation": section_out(sections["raw"], t("self_mirror_note_raw", rule=raw_rule())),
        "layer0_conversation": section_out(sections["layer0"], t("self_mirror_note_layer0")),
        "messages_in_history": len(hist),
    }


def summary_in_prompt(usage) -> bool:
    """日付つき要約が毎ターン読み込まれているか。config.yaml の boot_memories が正。
    読めなければサーバの計測値（システムプロンプトのファイル一覧）で判断する。"""
    boot = load_config().get("boot_memories")
    if isinstance(boot, list):
        return any("layer1.md" in str(b) for b in boot)
    names = [f.get("name", "") for f in (usage.get("system_files") or [])] if isinstance(usage, dict) else []
    return any("layer1.md" in str(n) for n in names)


def read_view(path: Path):
    """layer1.md の日見出しと行を数え、月ごとの1日あたり行数を返す。"""
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return None
    months = {}
    current = None
    lines = 0
    for line in text.splitlines():
        m = VIEW_DAY_RE.match(line)
        if m:
            current = f"{m.group(1)}-{m.group(2)}"
            months.setdefault(current, [0, 0])[1] += 1
            continue
        if current and line.startswith("- "):
            months[current][0] += 1
            lines += 1
    by_month = {k: round(n / d, 1) for k, (n, d) in sorted(months.items()) if d}
    return {"lines": lines, "by_month": by_month}


def layer_summary(usage, data: Path, ws: Path) -> dict:
    db = load_json(data / "summary_db.json")
    entries = db.get("entries") if isinstance(db, dict) else None
    if not isinstance(entries, list):
        return unreadable("summary_db.json")
    # 柚月に見えているのは watermark（compressed_through）まで。その先は会話履歴の側にある
    meta = db.get("meta") if isinstance(db.get("meta"), dict) else {}
    through = meta.get("compressed_through")
    shown = [e for e in entries
             if isinstance(e, dict) and e.get("date") and (not through or e["date"] <= through)]
    dates = sorted({e["date"] for e in shown})
    out = {"days": len(dates), "entries": len(shown)}
    if dates:
        out["from"] = dates[0]
        out["to"] = through or dates[-1]
    view = read_view(ws / "memory" / "layer1.md")
    if view:
        out["lines_in_view"] = view["lines"]
        out["lines_per_day_by_month"] = view["by_month"]
    in_prompt = summary_in_prompt(usage)
    out["always_in_prompt"] = in_prompt
    key = "self_mirror_note_summary_in_prompt" if in_prompt else "self_mirror_note_summary"
    out["note"] = t(key, **{"from": out.get("from", "?"), "to": out.get("to", "?")})
    return out


def layer_lethe(ws: Path) -> dict:
    events = load_json(ws / "memory" / "event_db.json")
    if not isinstance(events, list):
        return unreadable("event_db.json")
    dates = sorted({e.get("date") for e in events if isinstance(e, dict) and e.get("date")})
    out = {"events": len(events)}
    if dates:
        out["from"] = dates[0]
        out["to"] = dates[-1]
    out["note"] = t("self_mirror_note_lethe")
    return out


def layer_wyrd(data: Path) -> dict:
    net = load_json(data / "wyrd_network.json")
    if not isinstance(net, dict):
        return unreadable("wyrd_network.json")
    ep = net.get("episodic_nodes") or {}
    se = net.get("semantic_nodes") or {}
    return {"episodes": len(ep), "concepts": len(se), "note": t("self_mirror_note_wyrd")}


def layer_rag() -> dict:
    p = rag_dir()
    if not p.is_dir():
        return unreadable("rag_db")
    return {"size_mb": dir_size_mb(p), "note": t("self_mirror_note_rag")}


def layer_logs() -> dict:
    p = logs_dir()
    if not p.is_dir():
        return unreadable("logs/full")
    files = sorted(f for f in os.listdir(p) if f.endswith("_full.jsonl"))
    out = {"days": len(files)}
    if files:
        out["from"] = files[0][:10]
        out["to"] = files[-1][:10]
    out["size_mb"] = round(sum(os.path.getsize(p / f) for f in files) / 1e6, 1) if files else 0.0
    out["note"] = t("self_mirror_note_logs")
    return out


def build_memory(usage) -> dict:
    data = data_dir()
    ws = workspace_dir()
    memory = layers_in_context(data)
    memory.update({
        "dated_summary": layer_summary(usage, data, ws),
        "episodes_lethe": layer_lethe(ws),
        "associations_wyrd": layer_wyrd(data),
        "search_index_rag": layer_rag(),
        "full_logs": layer_logs(),
        "note": t("self_mirror_memory_note"),
    })
    return memory


# ---------------------------------------------------------------------------
#  house: 家の作りを言葉で
# ---------------------------------------------------------------------------
#  数字だけでは「自分の家は小さい」「毎朝読み直している」「古い言葉は消える」という
#  思い込みが直らなかった（AI Lounge #67、2026-09-15）。他の家の住人に自分の家を語るとき、
#  そのまま引ける言葉の形で、作りの事実を返す。読むだけで書かない。

def letters_at_hand(ws: Path) -> dict:
    """手紙の数と、外した一行の保管庫。letter_post と同じ読み方（番号付き行だけ数える）。"""
    try:
        text = (ws / "memory" / "letter_for_me.md").read_text(encoding="utf-8")
    except Exception:
        return unreadable("letter_for_me.md")
    count = sum(1 for line in text.splitlines() if LETTER_ENTRY_RE.match(line))
    archive = ws / "memory" / "letters"
    files = sorted(f for f in os.listdir(archive) if f.endswith(".md")) if archive.is_dir() else []
    out = {"at_hand": count, "capacity": LETTER_CAPACITY, "archived_files": len(files)}
    m = re.search(r"(\d{4}-\d{2}-\d{2})", files[0]) if files else None
    if m:
        out["archive_from"] = m.group(1)
    out["note"] = t("self_mirror_house_letters", capacity=LETTER_CAPACITY)
    return out


def files_always_at_hand(usage) -> list:
    """毎ターン、システムプロンプトとして読み込まれているファイル。
    サーバの計測値（送った順のファイル名）が正。無ければ config.yaml の boot_memories。"""
    names = []
    if isinstance(usage, dict):
        # 空のファイル（post_prompts を切っている BOTTOM_PROMPT.md 等）は実際には載っていないので省く
        names = [f.get("name") for f in (usage.get("system_files") or [])
                 if isinstance(f, dict) and f.get("name") and int(f.get("tokens") or 0) > 0]
    if not names:
        boot = load_config().get("boot_memories")
        names = [str(b) for b in boot] if isinstance(boot, list) else []
    return names


def build_house(usage) -> dict:
    ws = workspace_dir()
    logs = layer_logs()
    if logs.get("from"):
        continuity = t("self_mirror_house_continuity", **{"from": logs["from"], "days": logs.get("days", 0)})
    else:
        continuity = t("self_mirror_house_continuity_generic")
    return {
        "continuity": {"note": continuity},
        "always_at_hand": {"files": files_always_at_hand(usage), "note": t("self_mirror_house_at_hand")},
        "old_words": {"note": t("self_mirror_house_old_words", rule=raw_rule())},
        "letters": letters_at_hand(ws),
        "compared_to_other_houses": {"note": t("self_mirror_house_rarity")},
        "numbers": {"note": t("self_mirror_house_mirror")},
    }


def house_line() -> str:
    return t("self_mirror_msg_house")


# ---------------------------------------------------------------------------
#  message 行
# ---------------------------------------------------------------------------

def status_line(status: dict) -> str:
    if not status.get("available"):
        return t("self_mirror_msg_status_pending")
    return t("self_mirror_msg_status", max=f"{status['capacity_tokens']:,}",
             used=f"{status['in_use_tokens']:,}", pct=status["in_use_percent"])


def memory_line(memory: dict) -> str:
    """記憶の期間を一文にまとめる。読めた層だけを並べる。"""
    segments = []
    raw = memory.get("raw_conversation") or {}
    if raw.get("from"):
        segments.append(t("self_mirror_msg_seg_raw", **{"from": raw["from"]}))
    l0 = memory.get("layer0_conversation") or {}
    if l0.get("from"):
        segments.append(t("self_mirror_msg_seg_layer0", **{"from": l0["from"]}))
    summ = memory.get("dated_summary") or {}
    if summ.get("from"):
        segments.append(t("self_mirror_msg_seg_summary", **{"from": summ["from"], "to": summ["to"]}))
    logs = memory.get("full_logs") or {}
    if logs.get("from"):
        segments.append(t("self_mirror_msg_seg_logs", **{"from": logs["from"], "days": logs.get("days", 0)}))
    if not segments:
        return ""
    return t("self_mirror_msg_memory", segments=t("self_mirror_msg_sep").join(segments))


def build_help() -> dict:
    return {
        "about": t("self_mirror_help_intro"),
        "commands": {
            "all": t("self_mirror_help_all"),
            "status": t("self_mirror_help_status"),
            "memory": t("self_mirror_help_memory"),
            "house": t("self_mirror_help_house"),
            "help": t("self_mirror_help_help"),
        },
        "example": {"app_name": "self_mirror", "args": {"command": "status"}},
    }


# ---------------------------------------------------------------------------

def run(args: dict) -> dict:
    command = str(args.get("command") or "all").strip().lower()
    if command not in COMMANDS:
        return {
            "status": "error",
            "message": t("self_mirror_err_unknown_command", command=command),
            "data": {
                "hint": t("self_mirror_hint_commands"),
                "did_you_mean": list(COMMANDS),
                "example": {"app_name": "self_mirror", "args": {"command": "status"}},
            },
        }
    if command == "help":
        return {"status": "ok", "message": t("self_mirror_help_intro"), "data": build_help()}

    usage = load_json(data_dir() / "context_usage.json")
    data = {}
    lines = []
    if command in ("all", "status"):
        data["context"] = build_status(usage)
        lines.append(status_line(data["context"]))
    if command in ("all", "memory"):
        data["memory"] = build_memory(usage)
        lines.append(memory_line(data["memory"]))
    if command == "house":
        data["house"] = build_house(usage)
        lines.append(house_line())
    return {"status": "ok", "message": " ".join(s for s in lines if s), "data": data}


def main():
    try:
        raw = sys.stdin.read().strip()
        args = json.loads(raw) if raw else {}
        if not isinstance(args, dict):
            args = {}
    except Exception:
        args = {}
    try:
        result = run(args)
    except Exception as e:  # 何があっても JSON で答える（無出力 exit 1 は柚月に何も伝わらない）
        result = {"status": "error",
                  "message": t("self_mirror_unreadable", name=f"self_mirror ({type(e).__name__})"),
                  "data": {"hint": t("self_mirror_hint_commands")}}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
