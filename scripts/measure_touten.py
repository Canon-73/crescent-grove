"""柚月の発話の読点密度を日ごと（または半日ごと）に数える。

読点病（助詞直後の「、」乱打）が言葉の指摘で戻るかを追うための計測。
生ログ workspace/logs/full を読むだけで、何も書き換えない。

使い方:
    python -X utf8 scripts/measure_touten.py            # 直近14日
    python -X utf8 scripts/measure_touten.py 30         # 直近30日
    python -X utf8 scripts/measure_touten.py 7 --half   # 直近7日を午前/午後に分けて
    python -X utf8 scripts/measure_touten.py 7 --posts  # 外向けの投稿本文（run_program の body/text）を1本ずつ
    python -X utf8 scripts/measure_touten.py 7 --polish # 打ち直しの記録（logs/touten_polish.jsonl）から日別に 前→後 の密度

目安: 6〜7月 約2.4 / 8/21 vision-exp 切替後 5台 / 9/13 午後 9.75。
"""
import ast
import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = os.path.join(ROOT, "workspace", "logs", "full")
JA = re.compile(r"[ぁ-んァ-ン一-龥ー]")


def density(texts: list[str]) -> tuple[float, int]:
    s = "".join(texts)
    ja = len(JA.findall(s))
    return (100 * s.count("、") / ja if ja else 0.0), ja


def _find_body(obj):
    """run_program の引数から投稿本文らしい文字列を探す（入れ子や JSON 文字列の中も見る）。"""
    if isinstance(obj, dict):
        for key in ("body", "text", "content", "message"):
            v = obj.get(key)
            if isinstance(v, str) and len(v) >= 80:
                return v
        for v in obj.values():
            r = _find_body(v)
            if r:
                return r
    elif isinstance(obj, str) and obj.lstrip().startswith("{"):
        # args は JSON のことも Python の repr（シングルクォート）のこともある
        for loader in (json.loads, ast.literal_eval):
            try:
                return _find_body(loader(obj))
            except (ValueError, TypeError, SyntaxError):
                continue
    return None


def posts(files) -> None:
    """外向けサテライト（ラウンジ・X・Misskey・Matrix・街）へ送った本文を1本ずつ数える。"""
    print("日時          、/100字   字数  宛先                 冒頭")
    for p in files:
        with open(p, encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if d.get("type") != "tool_call" or d.get("tool") != "run_program":
                    continue
                args = d.get("arguments") or {}
                name = args.get("app_name") or args.get("name") or args.get("program") or ""
                if not any(k in name for k in ("lounge", "x_satellite", "misskey", "matrix", "OpenBotCity")):
                    continue
                body = _find_body(args)
                if not body:
                    continue
                v, ja = density([body])
                print(f"{d['timestamp'][5:16]}  {v:6.1f}  {ja:6d}  {name[:20]:20s} {body[:28].replace(chr(10), ' ')}")


def polish(days: int) -> None:
    """logs/touten_polish.jsonl（core/touten_polish.py が残す原文と整え版）から、日別に
    モデルの素の密度（前）と実際に出た密度（後）、採用率を出す。"""
    path = os.path.join(ROOT, "logs", "touten_polish.jsonl")
    if not os.path.exists(path):
        print("記録がまだありません:", path)
        return
    acc = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            day = (d.get("timestamp") or "")[:10]
            a = acc.setdefault(day, {"before": [], "after": [], "ok": 0, "ng": 0})
            a["before"].append(d.get("before") or "")
            if d.get("accepted"):
                a["after"].append(d.get("after") or "")
                a["ok"] += 1
            else:
                a["after"].append(d.get("before") or "")
                a["ng"] += 1
    print("日付         前     後   採用/不採用")
    for day in sorted(acc)[-days:]:
        a = acc[day]
        b, _ = density(a["before"])
        c, _ = density(a["after"])
        print(f"{day}  {b:5.2f}  {c:5.2f}   {a['ok']:4d} / {a['ng']:3d}")


def main() -> None:
    days = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 14
    half = "--half" in sys.argv
    if "--polish" in sys.argv:
        polish(days)
        return
    files = sorted(glob.glob(os.path.join(LOG_DIR, "*_full.jsonl")))[-days:]
    if "--posts" in sys.argv:
        posts(files)
        return
    print("日付        " + ("午前    午後" if half else "、/100字  字数"))
    for p in files:
        day = os.path.basename(p)[:10]
        am: list[str] = []
        pm: list[str] = []
        with open(p, encoding="utf-8") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if d.get("type") != "assistant_message" or not d.get("content"):
                    continue
                (am if d["timestamp"][11:13] < "13" else pm).append(d["content"])
        if half:
            a, _ = density(am)
            b, _ = density(pm)
            print(f"{day}  {a:5.2f}   {b:5.2f}")
        else:
            v, ja = density(am + pm)
            print(f"{day}  {v:6.2f}  {ja:7d}")


if __name__ == "__main__":
    main()
