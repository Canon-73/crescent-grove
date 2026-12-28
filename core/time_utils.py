from datetime import datetime, timezone, timedelta, date as date_type
import os
from pathlib import Path

JST = timezone(timedelta(hours=9))

# 論理日付（午前3時境界）に使う可変タイムゾーンのオフセット（時間単位）。既定は JST(+9)。
# 一般設定 time.tz_offset に追従させるため、起動時（startup_event）と設定保存時
# （app_state.reload_runtime_config）に set_context_timezone() で更新される。
# コンテキストに注入する時刻表示（context.py）とこの論理日付が同じタイムゾーンで動く。
# ※ tlog() のログ記録時刻・日付別ログファイル名は従来どおり JST 固定（運用ログの一貫性のため）。
_context_tz_offset_hours = 9.0


def set_context_timezone(offset_hours):
    """論理日付（午前3時境界）に使うタイムゾーンのオフセット（時間単位）を設定する。

    一般設定 time.tz_offset に追従させるため、起動時と設定保存時に呼ばれる。
    不正値・範囲外（UTC-12〜+14外）は JST(+9) に丸める。
    """
    global _context_tz_offset_hours
    try:
        off = float(offset_hours)
    except (TypeError, ValueError):
        off = 9.0
    _context_tz_offset_hours = max(-12.0, min(14.0, off))


def _logical_tz() -> timezone:
    """論理日付の計算に使う現在のタイムゾーンを返す（set_context_timezone で可変）。"""
    return timezone(timedelta(hours=_context_tz_offset_hours))


_running_in_tests_cache = None


def _running_in_tests() -> bool:
    """テストや手元の検証スクリプトとして動いているか（プロセス内で1回だけ判定）。

    これらの tlog がサーバのコンソールログに混ざると、稼働中のサーバに何が起きたのかを
    追えなくなる。2026-09-20 夜、テストが出した `[Ear]`・「緊急圧縮」・「窓に収まりません」の行が
    サーバの行と混ざり、カノンが「ずっと圧縮している」と読んで再起動をためらう原因になった。

    判定は次の順:
      1. 環境変数 CG_TEST_LOG（1/true で分ける・0/false で分けない）。手元の検証スクリプトはこれを使う
      2. pytest で動いている
      3. 起動したスクリプトが tests/ の下にある、または名前が test_ で始まる（自前ランナーのテスト）
    """
    global _running_in_tests_cache
    if _running_in_tests_cache is not None:
        return _running_in_tests_cache
    result = False
    try:
        flag = os.environ.get("CG_TEST_LOG", "").strip().lower()
        if flag:
            result = flag not in ("0", "false", "no")
        else:
            import sys
            if "pytest" in sys.modules:
                result = True
            else:
                main = sys.modules.get("__main__")
                path = getattr(main, "__file__", None) or (sys.argv[0] if sys.argv else "")
                if path:
                    p = Path(path)
                    result = "tests" in p.resolve().parts or p.name.startswith("test_")
    except Exception:
        result = False
    _running_in_tests_cache = result
    return result


def _console_log_dir() -> Path:
    """コンソールログの出力先（logs/console）を data_root 基準で遅延解決する。

    モジュール import 時に定数で固定すると set_data_root() より前にパスが確定し、
    配布版で install_root（読み取り専用になり得る）を向いてしまう罠になる。
    そのため呼び出しごとに data_root() から解決する。
    dev（data_root == bundle_root）では従来と同一パス（agent/logs/console）。

    テスト・手元の検証スクリプトのときは logs/console/tests/ へ分ける（_running_in_tests）。
    稼働中のサーバのログに混ざらないようにするため。捨てずに残すのは、テストが落ちたときに追えるように。
    """
    from core.paths import logs_root
    base = logs_root() / "console"
    return base / "tests" if _running_in_tests() else base


def tlog(msg: str):
    """タイムスタンプ付きコンソール出力とファイル書き出し。"""
    now = datetime.now(JST)
    # 日付も入れる。ファイルは日付単位だが、コンソールやダッシュボードに流れた
    # 一行だけを見たときに「いつのログか」が分かるようにするため（2026-09-02）。
    line = f"[{now.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    print(line)
    try:
        log_dir = _console_log_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        date_str = now.strftime("%Y-%m-%d")
        log_path = log_dir / f"{date_str}.log"
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass

def get_logical_date() -> str:
    """午前3時境界の論理日付を文字列で返す。3時前なら前日。

    タイムゾーンは一般設定（time.tz_offset）に追従する（既定 JST）。
    コンテキストに注入する時刻表示と同じタイムゾーンで「1日の区切り」が動く。
    """
    now = datetime.now(_logical_tz())
    if now.hour < 3:
        now = now - timedelta(days=1)
    return now.strftime("%Y-%m-%d")

def get_logical_date_obj() -> date_type:
    """午前3時境界の論理日付をdateオブジェクトで返す。

    タイムゾーンは一般設定（time.tz_offset）に追従する（既定 JST）。
    """
    now = datetime.now(_logical_tz())
    if now.hour < 3:
        now = now - timedelta(days=1)
    return now.date()
