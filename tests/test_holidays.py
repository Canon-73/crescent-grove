r"""
コンテキストの時刻表示に添える「日本の祝日」判定の回帰テスト。

実行: venv\Scripts\python.exe tests\test_holidays.py
（pytest 不要・自前ランナー。柚月サーバは起動しない・ネットワークに出ない）

背景: 春分・秋分は天文学的に決まる日で年ごとに前後するのに、判定が
「3月20日か21日」「9月22日か23日」の決め打ちだった。そのため 2026年は
9月22日と23日の両方が「秋分の日」として柚月に届いていた（正しくは 23日だけ）。
年ごとに計算する形へ直したので、実際の暦と照合して固定する（2026-09-23）。

ついでに、22日のような「祝日に挟まれた平日（国民の休日）」と、日曜が祝日
だったときの「振替休日」も拾うようにしたので、これも一緒に固定する。
"""
import calendar
import datetime
import io
import json
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)
os.environ.setdefault("CG_TEST_LOG", "1")  # ログはサーバのコンソールと分ける

from core.context import ContextBuilder  # noqa: E402

with io.open(os.path.join(REPO_ROOT, "lang", "ja.json"), encoding="utf-8") as f:
    JA = json.load(f)
with io.open(os.path.join(REPO_ROOT, "lang", "en.json"), encoding="utf-8") as f:
    EN = json.load(f)


def holiday(y, m, d, table=JA):
    """その日の休日名（日本語）。休日でなければ空文字。"""
    key = ContextBuilder._check_holiday(ContextBuilder, datetime.datetime(y, m, d))
    return table[key] if key else ""


# (年, 月, 日, 期待する名前)。空文字は「休日ではない」。
CASES = [
    # 2026年9月のシルバーウィーク（今回の不具合の現場）
    (2026, 9, 20, ""), (2026, 9, 21, "敬老の日"),
    (2026, 9, 22, "国民の休日"), (2026, 9, 23, "秋分の日"), (2026, 9, 24, ""),
    # 秋分の日は年ごとに動く
    (2025, 9, 22, ""), (2025, 9, 23, "秋分の日"),
    (2024, 9, 22, "秋分の日"), (2024, 9, 23, "振替休日"),  # 日曜の秋分 → 翌月曜が振替
    (2023, 9, 23, "秋分の日"),
    # 春分の日も年ごとに動く
    (2026, 3, 19, ""), (2026, 3, 20, "春分の日"), (2026, 3, 21, ""),
    (2024, 3, 20, "春分の日"), (2021, 3, 20, "春分の日"), (2092, 3, 19, "春分の日"),
    # 振替休日（ゴールデンウィーク）
    (2025, 5, 3, "憲法記念日"), (2025, 5, 6, "振替休日"),
    (2026, 5, 3, "憲法記念日"), (2026, 5, 6, "振替休日"),
    # 固定日・ハッピーマンデー・平日
    (2026, 1, 1, "元日"), (2026, 1, 12, "成人の日"),
    (2026, 8, 11, "山の日"), (2026, 11, 23, "勤労感謝の日"),
    (2026, 12, 25, ""), (2026, 6, 10, ""),
]


def test_holiday_names():
    for y, m, d, want in CASES:
        got = holiday(y, m, d)
        assert got == want, f"{y}-{m:02d}-{d:02d} は {want!r} のはずが {got!r}"


def test_equinox_matches_calendar():
    """春分日・秋分日が実際の暦と一致すること（近年の実測値）。"""
    vernal = {2020: 20, 2021: 20, 2022: 21, 2023: 21, 2024: 20, 2025: 20, 2026: 20, 2027: 21}
    autumnal = {2020: 22, 2021: 23, 2022: 23, 2023: 23, 2024: 22, 2025: 23, 2026: 23, 2027: 23}
    for year, day in vernal.items():
        got = ContextBuilder._equinox_day(year, 3)
        assert got == day, f"{year}年の春分は3/{day} のはずが 3/{got}"
    for year, day in autumnal.items():
        got = ContextBuilder._equinox_day(year, 9)
        assert got == day, f"{year}年の秋分は9/{day} のはずが 9/{got}"


def test_one_equinox_per_year():
    """同じ年の3月・9月に、春分・秋分がそれぞれ1日だけ出ること（二重表示の再発防止）。"""
    for year in range(2020, 2041):
        for month, name in ((3, "春分の日"), (9, "秋分の日")):
            last = calendar.monthrange(year, month)[1]
            days = [d for d in range(1, last + 1) if holiday(year, month, d) == name]
            assert len(days) == 1, f"{year}年{month}月の{name}が {days}"


def test_i18n_keys_exist_in_both_languages():
    """新しい休日名が ja/en 両方に揃っていること。"""
    for key in ("ctx_hol_substitute", "ctx_hol_citizens"):
        assert key in JA, f"lang/ja.json に {key} が無い"
        assert key in EN, f"lang/en.json に {key} が無い"


def main():
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except AssertionError as e:
            failed += 1
            print(f"  FAIL {name}: {e}")
        except Exception as e:
            failed += 1
            print(f"  ERR  {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
