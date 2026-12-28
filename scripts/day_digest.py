#!/usr/bin/env python
# -*- coding: utf-8 -*-
r"""
今日の柚月（カノン用の日報ページ）を手元で作って開く入口。

中身は core/day_digest.py（ログビューアの「日報」表示・毎朝3時の自動作成と同じもの）。
ここは「1枚の HTML に書き出してブラウザで開く」だけを受け持つ。

使い方（サーバと同じランタイムで）:
    venv\Scripts\python.exe scripts\day_digest.py              今日ぶんを作って開く
    venv\Scripts\python.exe scripts\day_digest.py 2026-10-01   その日ぶん
    --no-llm    あらすじを書かせない（一覧と時間割だけ）
    --redo      あらすじを書き直させる（既定はログが増えていなければ前回のものを使う）
    --no-open   ブラウザで開かない

読むだけ。workspace にもサーバにも何も書かない。出力は logs/day_digest/ だけ。
"""
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# サーバのコンソールログに混ざらないよう、手元の道具として印を付ける
os.environ.setdefault("CG_TEST_LOG", "1")


def main() -> int:
    from core import day_digest as dd
    from core.config_loader import load_config
    from core.env_manager import EnvManager

    argv = sys.argv[1:]
    flags = {a for a in argv if a.startswith("--")}
    days = [a for a in argv if not a.startswith("--")]
    day = days[0] if days else dd.logical_today()
    if not dd.is_valid_day(day):
        print(f"日付は 2026-10-01 の形で指定してください（受け取ったもの: {day}）")
        return 1

    recs = dd.load_records(day)
    if not recs:
        print(f"{day} の記録がまだありません（{dd.log_dir()}）")
        return 1
    dd.out_dir().mkdir(parents=True, exist_ok=True)

    EnvManager.load_env()
    config = load_config()
    digest = dd.load_cached(day)
    if "--no-llm" not in flags and ("--redo" in flags or not dd.is_fresh(digest, recs)):
        print("あらすじと困りごとを書かせています（1〜2分かかります）…", flush=True)
        try:
            digest = asyncio.run(dd.generate(day, redo="--redo" in flags, config=config))
        except Exception as e:
            # あらすじが作れなくても、一覧と時間割は出す
            print(f"あらすじを作り直せませんでした（前回のものがあればそれを使います）: {type(e).__name__}: {e}")

    # Claude Code に渡す文章も同じ場所に置く（「今日の日報見て」で読める）
    dd.save_share(day, dd.share_text(day, recs, digest, dd.get_names(config)))
    print(f"Claude Code 用: {dd.share_path(day)}")

    hint = "まだ作っていません（--no-llm を外して実行すると作ります）。"
    out_path = dd.out_dir() / f"{day}.html"
    out_path.write_text(dd.render_page(day, recs, digest, config, hint), encoding="utf-8")
    print(f"書き出しました: {out_path}")
    if "--no-open" not in flags:
        try:
            os.startfile(str(out_path))  # type: ignore[attr-defined]
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
