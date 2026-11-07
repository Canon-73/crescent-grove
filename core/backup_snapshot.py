"""
3時バックアップの「日付ごとの控え」（世代バックアップ）。作者母艦専用。

背景（2026-10-02）:
  3時バックアップは robocopy /MIR のミラー1世代だけで、元が壊れた・消えた状態も
  そのまま写してしまう（6/23 の blog 全消しが深夜に起きていたら、3時に D 側も消えていた）。
  気付くのが一晩遅れると正常な版が無くなるので、ミラーとは別に日付フォルダの控えを残す。

対象は柚月の記憶がある workspace/ と data/ の2フォルダ丸ごと。
ただし X のブラウザの保存データ（chrome_profile・約800MB）は記憶ではなく、
x.com を開けば取り直せるキャッシュがほとんどなので控えから外す（毎日のミラーには入っている）。

残し方: 直近14日分 ＋ 各月の最初の1つを12か月分。最大でも約26個で止まる。
置き場: <CG_DEV_BACKUP_DST の親>/snapshots/YYYY-MM-DD/{workspace,data}

このモジュールは重い依存を持たない（tests/test_backup_snapshot.py から単体で読む）。
"""
import os
import re
import shutil
import stat
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Optional

SNAPSHOT_DIRS = ("workspace", "data")
# 控えに入れないもの（src からの相対パス）。記憶ではなく、再取得できて大きいもの
SNAPSHOT_EXCLUDE_DIRS = (
    os.path.join("workspace", "program_data", "x_satellite", "chrome_profile"),
)
KEEP_DAILY = 14
KEEP_MONTHLY = 12

_NAME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def snapshot_root(local_dst: str) -> Path:
    """控えの置き場。ミラー先（/MIR の削除対象）の外に置く。"""
    return Path(local_dst).parent / "snapshots"


def _is_snapshot_name(name: str) -> bool:
    if not _NAME_RE.match(name):
        return False
    try:
        date.fromisoformat(name)
        return True
    except ValueError:
        return False


def _clear_readonly_and_retry(func, path, _exc):
    """rmtree の失敗時フック。読み取り専用を外してもう一度だけ消す。
    Windows では読み取り専用属性のファイルを消すとアクセス拒否（WinError 5）になる。
    robocopy は属性ごと写すので、元が読み取り専用なら控えの中も読み取り専用になっている
    （2026-10-17: workspace/memory/letter_for_me_sample.md で間引きが止まった）。"""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _rmtree(path):
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_clear_readonly_and_retry)
    else:
        shutil.rmtree(path, onerror=_clear_readonly_and_retry)


def take_snapshot(src: str, root: Path, today: str) -> Optional[str]:
    """src の workspace/ と data/ を root/<today>/ へ複製する。
    成功（または当日分が既にある）なら None、失敗ならエラー文字列を返す。

    途中で失敗した控えが完成品に見えないよう、<today>.partial に書いてから改名する。
    """
    root = Path(root)
    final = root / today
    if final.exists():
        return None  # 当日分は取得済み（サーバ再起動で当日2回目が来たとき）

    # 過去の書きかけ（自分が作った <日付>.partial だけ）を片付ける
    if root.exists():
        for p in root.iterdir():
            if p.is_dir() and p.name.endswith(".partial") and _is_snapshot_name(p.name[:-8]):
                _rmtree(p)
    partial = root / f"{today}.partial"
    partial.mkdir(parents=True)

    excludes = [os.path.join(src, e) for e in SNAPSHOT_EXCLUDE_DIRS]
    for name in SNAPSHOT_DIRS:
        s = os.path.join(src, name)
        if not os.path.isdir(s):
            return f"控え: {s} が見つかりません"
        # /E: 空フォルダ含め全部（/MIR ではないので宛先から消すことはない）
        # /R:2 /W:5: 掴まれているファイルで既定の100万回リトライに入らないように
        # /XJ: ジャンクション・リンクをたどらない。既定ではリンク先の中身を普通のファイルとして写すので、
        #   先が鍵の置き場だと鍵が控えに入り、控えを読む python_lab から見えてしまう（2026-11-03・カノン了承。
        #   この時点で workspace・data にリンクは0個なので、控えの中身は変わらない）
        result = subprocess.run(
            ["robocopy", s, str(partial / name), "/E", "/XJ", "/R:2", "/W:5",
             "/XD", *excludes, "/NFL", "/NDL", "/NJH", "/NJS"],
            capture_output=True, text=True, errors="replace",
        )
        if result.returncode > 7:
            return f"控え({name}): robocopy returncode={result.returncode}"

    partial.rename(final)
    return None


def plan_prune(names, keep_daily: int = KEEP_DAILY, keep_monthly: int = KEEP_MONTHLY) -> list:
    """消してよい控えの名前を返す（純粋関数）。
    日付名（YYYY-MM-DD）以外は一切対象にしない。"""
    dated = sorted(n for n in names if _is_snapshot_name(n))
    keep = set(dated[-keep_daily:]) if keep_daily > 0 else set()
    first_of_month = {}
    for n in dated:
        first_of_month.setdefault(n[:7], n)
    if keep_monthly > 0:
        keep |= set(sorted(first_of_month.values())[-keep_monthly:])
    return [n for n in dated if n not in keep]


def prune_snapshots(root: Path) -> list:
    """古い控えを消し、消した名前を返す。"""
    root = Path(root)
    names = [p.name for p in root.iterdir() if p.is_dir()]
    removed = []
    for n in plan_prune(names):
        _rmtree(root / n)
        removed.append(n)
    return removed
