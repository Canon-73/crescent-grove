"""
3時バックアップの「日付ごとの控え」（core/backup_snapshot.py）のテスト。

実行: venv\\Scripts\\python.exe tests\\test_backup_snapshot.py
（pytest 不要・自前ランナー。一時フォルダだけを使い、柚月の workspace・D ドライブには触れない）
"""
import os
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

from core.backup_snapshot import (  # noqa: E402
    plan_prune, prune_snapshots, snapshot_root, take_snapshot,
)


def _days(start: str, n: int):
    d = date.fromisoformat(start)
    return [(d + timedelta(days=i)).isoformat() for i in range(n)]


def _make_src(base: Path) -> Path:
    src = base / "agent"
    (src / "workspace" / "memory").mkdir(parents=True)
    (src / "workspace" / "memory" / "layer1.md").write_text("記憶", encoding="utf-8")
    cp = src / "workspace" / "program_data" / "x_satellite" / "chrome_profile" / "Default"
    cp.mkdir(parents=True)
    (cp / "cache.bin").write_bytes(b"x" * 100)
    (src / "workspace" / "program_data" / "x_satellite" / "state.json").write_text("{}", encoding="utf-8")
    (src / "data").mkdir()
    (src / "data" / "context_state.json").write_text("{}", encoding="utf-8")
    (src / "programs").mkdir()
    (src / "programs" / "main.py").write_text("", encoding="utf-8")
    return src


def test_prune_keeps_14_daily_and_monthly():
    names = _days("2026-01-01", 400)  # 約13か月分の毎日
    removed = set(plan_prune(names))
    kept = sorted(set(names) - removed)
    assert names[-14:] == kept[-14:], "直近14日分が残っていない"
    firsts = sorted({n[:7]: None for n in names}.keys())
    monthly = [m + "-01" for m in firsts[-12:]]
    for m in monthly:
        assert m in kept, f"{m} の月初の控えが消えている"
    assert len(kept) <= 14 + 12, f"残しすぎ: {len(kept)}"


def test_prune_monthly_uses_first_existing_day():
    # 月初にPCが止まっていて 1日の控えが無い月は、その月の最初の控えを残す
    names = ["2026-03-05", "2026-03-20"] + _days("2026-04-01", 30)
    kept = set(names) - set(plan_prune(names))
    assert "2026-03-05" in kept and "2026-03-20" not in kept


def test_prune_ignores_other_names():
    names = ["2026-01-01.partial", "agent", "memo", "2026-13-40"] + _days("2026-01-01", 3)
    assert plan_prune(names) == []


def test_prune_few_keeps_all():
    assert plan_prune(_days("2026-09-01", 10)) == []


def test_take_snapshot_copies_and_excludes():
    with tempfile.TemporaryDirectory() as t:
        base = Path(t)
        src = _make_src(base)
        root = snapshot_root(str(base / "backup" / "agent"))
        assert root == base / "backup" / "snapshots"
        assert take_snapshot(str(src), root, "2026-10-02") is None
        snap = root / "2026-10-02"
        assert (snap / "workspace" / "memory" / "layer1.md").read_text(encoding="utf-8") == "記憶"
        assert (snap / "workspace" / "program_data" / "x_satellite" / "state.json").exists()
        assert (snap / "data" / "context_state.json").exists()
        assert not (snap / "workspace" / "program_data" / "x_satellite" / "chrome_profile").exists(), \
            "chrome_profile が控えに入っている"
        assert not (snap / "programs").exists(), "workspace/data 以外が入っている"
        assert not (root / "2026-10-02.partial").exists()


def test_take_snapshot_skips_junction_contents():
    # 2026-11-03: workspace の中にジャンクションがあると、robocopy は既定でリンク先の中身を普通のファイルとして写す。
    # リンク先が鍵の置き場なら鍵が控えに入り、控えを読む python_lab の部屋から見えてしまう。/XJ でたどらない
    import _winapi
    with tempfile.TemporaryDirectory() as t:
        base = Path(t)
        src = _make_src(base)
        keys = base / "keys"
        keys.mkdir()
        (keys / "token.txt").write_text("SECRET", encoding="utf-8")
        link = src / "workspace" / "memory" / "door"
        _winapi.CreateJunction(str(keys), str(link))
        try:
            root = base / "snapshots"
            assert take_snapshot(str(src), root, "2026-10-02") is None
            snap = root / "2026-10-02"
            assert (snap / "workspace" / "memory" / "layer1.md").read_text(encoding="utf-8") == "記憶"
            assert not (snap / "workspace" / "memory" / "door" / "token.txt").exists(), \
                "ジャンクションの先の中身が控えに入った"
            assert (keys / "token.txt").read_text(encoding="utf-8") == "SECRET", "リンク先が変わった"
        finally:
            os.rmdir(link)  # リンクだけを外す（先の中身には触れない）


def test_take_snapshot_idempotent_same_day():
    with tempfile.TemporaryDirectory() as t:
        base = Path(t)
        src = _make_src(base)
        root = base / "snapshots"
        assert take_snapshot(str(src), root, "2026-10-02") is None
        (src / "workspace" / "memory" / "layer1.md").write_text("壊れた", encoding="utf-8")
        assert take_snapshot(str(src), root, "2026-10-02") is None
        got = (root / "2026-10-02" / "workspace" / "memory" / "layer1.md").read_text(encoding="utf-8")
        assert got == "記憶", "同じ日の2回目で控えが上書きされた"


def test_take_snapshot_failure_leaves_no_final():
    with tempfile.TemporaryDirectory() as t:
        base = Path(t)
        src = base / "agent"
        (src / "workspace").mkdir(parents=True)  # data が無い
        root = base / "snapshots"
        err = take_snapshot(str(src), root, "2026-10-02")
        assert err and "data" in err
        assert not (root / "2026-10-02").exists(), "失敗したのに完成品の名前で残った"


def test_take_snapshot_cleans_old_partial():
    with tempfile.TemporaryDirectory() as t:
        base = Path(t)
        src = _make_src(base)
        root = base / "snapshots"
        (root / "2026-10-01.partial").mkdir(parents=True)
        (root / "keep.partial").mkdir()
        assert take_snapshot(str(src), root, "2026-10-02") is None
        assert not (root / "2026-10-01.partial").exists()
        assert (root / "keep.partial").exists(), "自分が作っていないフォルダを消した"


def test_prune_snapshots_on_disk():
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        for n in _days("2026-08-01", 40):
            (root / n).mkdir()
        (root / "other").mkdir()
        removed = prune_snapshots(root)
        left = sorted(p.name for p in root.iterdir())
        assert "other" in left
        assert "2026-08-01" in left and "2026-09-01" in left
        assert len([n for n in left if n != "other"]) == 14 + 1  # 9/1 は直近14日に含まれない→月初枠
        assert all(not (root / n).exists() for n in removed)


def test_prune_removes_readonly_files():
    # 2026-10-17: 元が読み取り専用のファイルは控えでも読み取り専用になり、
    # Windows の rmtree がアクセス拒否で止まっていた
    import stat
    with tempfile.TemporaryDirectory() as t:
        root = Path(t)
        for n in _days("2026-08-01", 20):
            f = root / n / "workspace" / "memory" / "sample.md"
            f.parent.mkdir(parents=True)
            f.write_text("x", encoding="utf-8")
            os.chmod(f, stat.S_IREAD)
        removed = prune_snapshots(root)
        assert removed, "消す対象が無い（テストの前提が崩れている）"
        assert all(not (root / n).exists() for n in removed)


def main():
    tests = [(k, v) for k, v in globals().items() if k.startswith("test_") and callable(v)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except Exception as e:
            failed += 1
            print(f"FAIL {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
