#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
publish_oss.py — Crescent Grove 開発リポジトリ (CG_Yuzuki) から
公開リポジトリ (crescent-grove) へ「最新スナップショット1コミット」を force-push する。

# 設計
- pattern 1 (snapshot upsert): 公開リポジトリには「現時点のスナップショット1コミット」だけが
  載る。履歴は CG_Yuzuki 側にだけ残り、crescent-grove は常に「最新の窓口」として
  上書きされる。配布は GitHub Releases (.exe) 経由で、ソース clone 想定ユーザーがいないため、
  履歴を毎回リセットしても実害なし。
- 追跡ファイル (git ls-files) のみを対象 → .gitignore で守られている秘密ファイル
  (.env / settings.json / workspace/secret/ 等) は自動で除外される。
- EXCLUDED_PATHS で「追跡されているが公開はしたくない内部ドキュメント類」を追加除外。
- push 前に必ずシークレットパターンスキャンを実行。1件でも検出したら abort。
- デフォルトは dry-run。--push を明示しない限り何も送信しない。

# 使い方
    venv\\Scripts\\python.exe scripts\\publish_oss.py            # dry-run (何が公開されるか確認)
    venv\\Scripts\\python.exe scripts\\publish_oss.py --push     # 実際に force-push

# 動作
1. git ls-files で追跡ファイル一覧を取得
2. EXCLUDED_PATHS で内部ドキュメントを除外
3. シークレットスキャン (検出時は abort)
4. (--push 時のみ) temp dir に対象ファイルだけコピー → git init → 1コミット → crescent-grove に force-push
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

# Windows cp932 コンソールで em-dash (U+2014) 等の Unicode を print すると
# UnicodeEncodeError で落ちるため、stdout/stderr を UTF-8 に切り替える。
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        pass

REPO_ROOT = Path(__file__).resolve().parent.parent
PUBLIC_REMOTE = "https://github.com/Canon-73/crescent-grove.git"
PUBLIC_BRANCH = "main"

# 追跡されているが公開リポジトリには含めないパス (リポジトリ相対)。
# 完全一致 or 前方一致 (末尾 / でディレクトリ全体) でマッチする。
EXCLUDED_PATHS: list[str] = [
    # AI コーディングアシスタント (Antigravity) への内部指示書群。
    # 開発時の思考整理用で公開する性質のものではない。
    "Antigravityへの依頼書/",

    # programs/hello_world 配下に紛れ込んだ Antigravity 生成の実装計画書類。
    # サンプルプログラム本体 (README.md / main.py / manifest.yaml) は公開する。
    "programs/hello_world/walkthrough_run_program.md",
    "programs/hello_world/implementation_plan_run_program.md",
    "programs/hello_world/プログラム実行機能.md",

    # 走り書きのメモ群 (MoonTide 実装メモ・キャラ設定の下書き等)。
    # 整形されていない作業メモなので公開対象外。
    "readme/",

    # キャラクター画像 (柚月の立ち絵・テスト画像・ロゴ等)。
    # dev 個人のキャラ設定そのものなので公開対象外。
    # 公開リポジトリでは avatars/ 参照箇所が画像欠落になるが許容。
    "avatars/",

    # ルート直下の system_prompt/ には作者の dev キャラ (柚月) がベタ書きされている。
    # 配布版 .exe は dist_template/system_prompt/ をブートストラップで展開するため
    # こちらを使わないので、ルート直下版を除外しても配布側に影響なし。
    # OSS clone した人は `python server.py --data-root=./mydata` で起動すると
    # bootstrap が dist_template から中立テンプレを展開するので、そちらを使う。
    "system_prompt/",

    # 開発機 (dev) 専用の AI コーディングアシスタント向け指示書。
    # 中身は柚月の保護ルール・このPC固有のバックアップ監視 (D:\agent_backup /
    # タスクスケジューラ名) ・venv 前提のテストコマンドで、OSS 利用者には意味がなく
    # 個人環境の情報だけが出る。system_prompt/ や avatars/ を除外しているのと同じ理由。
    "CLAUDE.md",

    # 作者の crescent-grove.net 運用専用サテライト。
    # 配布版ビルド (scripts/build_dist.py の IGNORE) でも同じ理由で
    # 除外しているので、OSS 側も揃える。site_builder には柚月のブログ記事本文
    # (公開済みとはいえ成果物) が 130 ファイル以上入っている。
    "programs/site_builder/",
    "programs/cg_blog/",
    "programs/comment_mod/",
]

# 集約辞書 (LANG_FILES) から落とす翻訳キーの接頭辞。
# programs/_lang/*.json は共有ファイルなので、EXCLUDED_PATHS で
# サテライト本体を外しても中のキーと文面は残ってしまう。その穴を塞ぐ用。
LANG_KEY_PREFIX_EXCLUDE: list[str] = []

# 上のキー除去を適用するファイル (リポジトリ相対)。
LANG_FILES: list[str] = [
    "programs/_lang/ja.json",
    "programs/_lang/en.json",
]

# この環境固有の除外リスト (scripts/private_excludes.py) があれば取り込む。
# 除外リストは「何を外したか」をそのまま語るため、このファイルには書かない。
# OSS 利用者の手元には存在しないので、その場合は素の挙動で動く。
_private = Path(__file__).resolve().parent / "private_excludes.py"
if _private.exists():
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("_private_excludes", _private)
    if _spec and _spec.loader:
        _mod = _ilu.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        EXCLUDED_PATHS += list(getattr(_mod, "PUBLISH_EXCLUDED_PATHS", []))
        LANG_KEY_PREFIX_EXCLUDE += list(getattr(_mod, "PUBLISH_LANG_KEY_PREFIXES", []))
        FORBIDDEN_WORDS = [w.lower() for w in getattr(_mod, "PUBLISH_FORBIDDEN_WORDS", [])]
else:
    FORBIDDEN_WORDS = []

# 庭（garden/）は許可リスト方式（garden/public_files.py）。3D の素材（.glb など）は、どこにあっても
# そこで名前を挙げた物しか公開しない。作者の住人の体のような「人の姿そのもの」の素材が混ざらないように。
_garden_list = REPO_ROOT / "garden" / "public_files.py"
GARDEN_PUBLIC = None
if _garden_list.exists():
    import importlib.util as _ilu2
    _gspec = _ilu2.spec_from_file_location("_garden_public_files", _garden_list)
    if _gspec and _gspec.loader:
        GARDEN_PUBLIC = _ilu2.module_from_spec(_gspec)
        _gspec.loader.exec_module(GARDEN_PUBLIC)
MODEL_EXTS = tuple(getattr(GARDEN_PUBLIC, "MODEL_EXTS", (".glb", ".gltf", ".ply", ".splat", ".vrm", ".fbx", ".obj")))

# シークレットパターン (1件でも検出したら push を abort)。
SECRET_PATTERNS: list[tuple[str, str]] = [
    # sk-ant-… / sk-proj-… のようにハイフンを含む形も拾う（以前は英数字 20 文字連続を要求していて素通りだった）
    (r"sk-[a-zA-Z0-9_-]{20,}", "OpenAI/Anthropic/DeepSeek 風 API キー"),
    (r"ghp_[a-zA-Z0-9]{20,}", "GitHub Personal Access Token"),
    (r"gho_[a-zA-Z0-9]{20,}", "GitHub OAuth Token"),
    (r"github_pat_[a-zA-Z0-9_]{20,}", "GitHub Fine-grained PAT"),
    (r"AKIA[0-9A-Z]{16}", "AWS Access Key ID"),
    (r"xox[baprs]-[a-zA-Z0-9-]{20,}", "Slack Token"),
    (r"AIza[0-9A-Za-z_-]{30,}", "Google API Key"),
    (r"-----BEGIN [A-Z ]*PRIVATE KEY-----", "秘密鍵（PEM）"),
    (r"\bhf_[a-zA-Z0-9]{20,}", "Hugging Face Token"),
    (r"\btvly-[a-zA-Z0-9_-]{20,}", "Tavily API Key"),
    (r"\bsyt_[a-zA-Z0-9]{10,}_[a-zA-Z0-9]{20,}", "Matrix Access Token"),
    (r"\b[MN][A-Za-z0-9_-]{23,}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,}", "Discord Bot Token"),
    (r"\bglpat-[a-zA-Z0-9_-]{20,}", "GitLab Token"),
    (r"\bxapp-[a-zA-Z0-9-]{20,}", "Slack App Token"),
]

# 「住人の状態・履歴」として扱うファイル名。新しく公開対象に入っていたら止める
# （2026-09-22 の監査で my_posts.json 等がインストーラと OSS に載っていた）。
RESIDENT_STATE_NAMES = {
    "obc_state.json", "my_posts.json", "watched_threads.json", "watched_posts.json",
    "save.json", "registry.json", "jwt_cache.json", "state.json", "context_state.json",
}
# programs/ 配下の .json のうち、コードや設定として公開してよいもの
PROGRAM_JSON_OK_NAMES = {"manifest.json", "config.example.json", "config.json", "package.json",
                         "meta.json", "scenes.json"}


def looks_like_resident_state(path: str) -> bool:
    """公開してはいけない「住人の状態・履歴」らしいパスか。"""
    name = path.rsplit("/", 1)[-1]
    if name in RESIDENT_STATE_NAMES:
        return True
    if path.startswith(("data/", "workspace/", "logs/", "secrets/")):
        return True
    if path.startswith("programs/") and path.endswith(".json"):
        if "/_lang/" in path:  # 集約辞書
            return False
        return name not in PROGRAM_JSON_OK_NAMES
    return False


def list_public_files() -> "list[str] | None":
    """いま公開されているスナップショットのファイル一覧（浅い fetch）。取れなければ None。"""
    try:
        with tempfile.TemporaryDirectory(prefix="cg_publish_prev_") as td:
            _run(["git", "init", "-q"], cwd=Path(td))
            _run(["git", "fetch", "--depth=1", "-q", PUBLIC_REMOTE, PUBLIC_BRANCH], cwd=Path(td))
            res = _run(["git", "-c", "core.quotepath=false", "ls-tree", "-r", "--name-only", "FETCH_HEAD"],
                       cwd=Path(td))
            return [ln for ln in res.stdout.splitlines() if ln.strip()]
    except Exception as e:  # ネットワーク断・初回公開など
        print(f"  （前回の公開一覧を取得できませんでした: {e}）")
        return None


def _run(cmd: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    """サブプロセス実行 (進捗を逐次表示)。"""
    print(f"  $ {' '.join(cmd)}" + (f"  (cwd={cwd})" if cwd else ""))
    return subprocess.run(
        cmd, cwd=str(cwd) if cwd else None, check=check,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )


def list_tracked_files() -> list[str]:
    """git ls-files で追跡ファイル一覧を取得。

    core.quotepath=false で日本語ファイル名をエスケープせずそのまま受け取る
    (Antigravityへの依頼書/ や プログラム実行機能.md を正しく扱うため)。"""
    res = _run(
        ["git", "-c", "core.quotepath=false", "ls-files"],
        cwd=REPO_ROOT,
    )
    return [line for line in res.stdout.splitlines() if line.strip()]


def filter_excluded(files: list[str]) -> tuple[list[str], list[str]]:
    """EXCLUDED_PATHS で除外されるものとそれ以外を分ける。"""
    included: list[str] = []
    excluded: list[str] = []
    for f in files:
        if _is_excluded(f):
            excluded.append(f)
        else:
            included.append(f)
    return included, excluded


def _is_excluded(path: str) -> bool:
    """EXCLUDED_PATHS のいずれかに前方一致 (ディレクトリ) or 完全一致 (ファイル) するか。
    庭（garden/）と 3D の素材は、garden/public_files.py の許可リストに無ければ除外する。"""
    if path.startswith("garden/"):
        if GARDEN_PUBLIC is None or not GARDEN_PUBLIC.is_public_garden_path(path[len("garden/"):]):
            return True
    elif path.lower().endswith(MODEL_EXTS):
        return True  # 庭の外の 3D の素材は、いまは公開する物が無い（足すなら許可リストへ）
    for p in EXCLUDED_PATHS:
        if p.endswith("/"):
            if path.startswith(p):
                return True
        else:
            if path == p:
                return True
    return False


def scan_forbidden(files: list[str]) -> list[str]:
    """公開対象に、出してはいけない名前（private_excludes.py の PUBLISH_FORBIDDEN_WORDS）が入っていないか。
    見るのは庭（garden/）と 3D の素材だけ。パスと、素材の中身（素材の中の名前や作った道具の名前で、何の素材かが分かるため）。"""
    hits: list[str] = []
    if not FORBIDDEN_WORDS:
        return hits
    for f in files:
        low = f.lower()
        if not (f.startswith("garden/") or low.endswith(MODEL_EXTS)):
            continue
        hits += [f"  {f}: パスに「{w}」" for w in FORBIDDEN_WORDS if w in low]
        if low.endswith(MODEL_EXTS):
            try:
                data = (REPO_ROOT / f).read_bytes().lower()
            except OSError:
                continue
            hits += [f"  {f}: 中身に「{w}」" for w in FORBIDDEN_WORDS if w.encode("utf-8") in data]
    return hits


def scan_secrets(files: list[str]) -> list[str]:
    """公開対象ファイルにシークレットパターンが含まれてないか確認。

    バイナリは UnicodeDecodeError で握り潰す (画像・モデル等は対象外)。"""
    findings: list[str] = []
    for f in files:
        path = REPO_ROOT / f
        try:
            content = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for pattern, desc in SECRET_PATTERNS:
            for m in re.finditer(pattern, content):
                snippet = m.group()[:24]
                findings.append(f"  {f}: {desc} ({snippet}...)")
    return findings


def copy_files_to_snapshot(files: list[str], dst_root: Path) -> None:
    """選別済みファイルをディレクトリ構造を保ったまま dst_root にコピー。

    集約辞書 (LANG_FILES) だけは、除外サテライトのキーを落としてから書く。
    **コピー先だけを加工する**。REPO_ROOT 側には絶対に書き戻さない
    (dev の辞書が壊れると柚月のサテライトが {{t:...}} だらけになる)。
    """
    for f in files:
        src = REPO_ROOT / f
        dst = dst_root / f
        dst.parent.mkdir(parents=True, exist_ok=True)
        if f in LANG_FILES and LANG_KEY_PREFIX_EXCLUDE:
            _copy_lang_without_excluded_keys(src, dst)
        else:
            shutil.copy2(src, dst)


def _copy_lang_without_excluded_keys(src: Path, dst: Path) -> int:
    """辞書から LANG_KEY_PREFIX_EXCLUDE のキーを除いて書き出す。戻り値は落とした数。

    JSON として読めなかった場合はそのままコピーする (公開を止めない)。
    """
    try:
        with open(src, encoding="utf-8") as fp:
            table = json.load(fp)
    except (OSError, ValueError):
        shutil.copy2(src, dst)
        return 0

    dropped = [k for k in table
               if any(k.startswith(p) for p in LANG_KEY_PREFIX_EXCLUDE)]
    for key in dropped:
        del table[key]

    with open(dst, "w", encoding="utf-8", newline="\n") as fp:
        json.dump(table, fp, ensure_ascii=False, indent=2)
        fp.write("\n")
    if dropped:
        print(f"  - {src.name}: 翻訳キー {len(dropped)} 件を除去 "
              f"({', '.join(sorted(LANG_KEY_PREFIX_EXCLUDE))})")
    return len(dropped)


def build_snapshot_commit(snapshot_root: Path, message: str) -> None:
    """snapshot_root で git init → 1コミットを作る。"""
    _run(["git", "init", "-b", PUBLIC_BRANCH], cwd=snapshot_root)
    # 公開スナップショットには CRLF 揺らぎを持ち込まないよう、Windows でも LF を維持。
    _run(["git", "config", "core.autocrlf", "false"], cwd=snapshot_root)
    # 作者の dev 環境の user.email/name はそのまま使う (CG_Yuzuki と同じ identity)。
    _run(["git", "add", "-A"], cwd=snapshot_root)
    _run(["git", "commit", "-m", message], cwd=snapshot_root)


def push_to_public(snapshot_root: Path) -> None:
    """crescent-grove に force-push (main を上書き)。"""
    _run(["git", "remote", "add", "origin", PUBLIC_REMOTE], cwd=snapshot_root)
    _run(["git", "push", "--force", "origin", f"HEAD:{PUBLIC_BRANCH}"], cwd=snapshot_root)


def default_commit_message() -> str:
    """公開コミットメッセージのデフォルト。CG_Yuzuki の HEAD short hash と日付を埋め込む。"""
    short = _run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO_ROOT).stdout.strip()
    today = datetime.now().strftime("%Y-%m-%d")
    return f"Crescent Grove snapshot {today} (dev {short})"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Crescent Grove OSS 公開スナップショットを crescent-grove に force-push する。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--push", action="store_true",
                        help="実際に crescent-grove へ force-push する。指定しない場合は dry-run。")
    parser.add_argument("--message", default=None,
                        help="公開コミットメッセージ。省略時は 'Crescent Grove snapshot YYYY-MM-DD (dev <hash>)' を自動生成。")
    parser.add_argument("--yes", action="store_true",
                        help="--push 時の最終確認プロンプトをスキップする (CI 用)。")
    parser.add_argument("--allow-new-state", action="store_true",
                        help="新しく公開されるファイルに状態・履歴らしいものがあっても止めない（意図して公開するとき）。")
    args = parser.parse_args()

    print("=" * 70)
    print(f"Crescent Grove publish_oss — repo: {REPO_ROOT}")
    print(f"Target: {PUBLIC_REMOTE} (branch: {PUBLIC_BRANCH})")
    print("=" * 70)

    # 1. 追跡ファイル一覧
    print("\n[1/4] 追跡ファイル一覧を取得")
    tracked = list_tracked_files()
    print(f"  追跡ファイル: {len(tracked)} 件")

    # 2. 除外フィルタ
    print("\n[2/4] 内部ドキュメントを除外")
    included, excluded = filter_excluded(tracked)
    if excluded:
        print(f"  除外: {len(excluded)} 件")
        for f in excluded:
            print(f"    - {f}")
    else:
        print("  除外対象なし (EXCLUDED_PATHS に該当するファイルがありません)")
    print(f"  → 公開対象: {len(included)} 件")

    # 2b. 前回の公開から新しく増えるファイル（除外の付け忘れをここで気づく）
    print("\n[2b/4] 前回の公開との差分")
    prev = list_public_files()
    if prev is None:
        # 前回の一覧が取れないと「新しく増えたもの」を判定できない。
        # 検査なしで push すると状態ファイルが混ざっても気づけないので、push は止める（fail closed）
        new_files = []
        if args.push and not args.allow_new_state:
            print("  !! 前回の公開一覧を取得できなかったので、新規ファイルの検査ができません。push を中止します。")
            print("     ネットワークを確認して再実行するか、内容を目で確かめたうえで --allow-new-state を付けてください。")
            return 1
    else:
        prev_set = set(prev)
        new_files = [f for f in included if f not in prev_set]
        removed = [f for f in prev if f not in set(included)]
        print(f"  新しく公開されるファイル: {len(new_files)} 件 / 公開から消えるファイル: {len(removed)} 件")
        for f in new_files:
            print(f"    + {f}")
    suspicious = [f for f in new_files if looks_like_resident_state(f)]
    if suspicious:
        print("  !! 住人の状態・履歴らしいファイルが新しく公開対象に入っています。push を中止します:")
        for f in suspicious:
            print(f"    ! {f}")
        print("  意図したものなら EXCLUDED_PATHS か .gitignore を見直すか、--allow-new-state を付けてください。")
        if not args.allow_new_state:
            return 1

    # 2c. 出してはいけない名前（住人の体など）
    print("\n[2c/4] 出してはいけない名前の検査")
    forbidden = scan_forbidden(included)
    if forbidden:
        print("  !! 出してはいけない名前が公開対象に入っています。push を中止します:")
        for f in forbidden:
            print(f)
        return 1
    print("  OK (検出なし)" if FORBIDDEN_WORDS else "  （検査する名前の一覧がありません）")

    # 3. シークレットスキャン
    print("\n[3/4] シークレットスキャン")
    findings = scan_secrets(included)
    if findings:
        print("  !! シークレット候補を検出しました。push を中止します:")
        for f in findings:
            print(f)
        return 1
    print("  OK (検出なし)")

    # dry-run はここで終了
    if not args.push:
        print("\n[dry-run] --push を指定すると実際に crescent-grove へ force-push します。")
        return 0

    # 4. snapshot 構築 → push
    print("\n[4/4] 公開スナップショットを構築 → force-push")
    msg = args.message or default_commit_message()
    print(f"  コミットメッセージ: {msg}")

    if not args.yes:
        ans = input(f"\n  >>> {PUBLIC_REMOTE} の {PUBLIC_BRANCH} を上書きします。続行しますか? [y/N]: ").strip().lower()
        if ans != "y":
            print("  中断しました。")
            return 1

    with tempfile.TemporaryDirectory(prefix="cg_publish_") as td:
        snapshot_root = Path(td)
        print(f"\n  ステージング先: {snapshot_root}")
        copy_files_to_snapshot(included, snapshot_root)
        build_snapshot_commit(snapshot_root, msg)
        push_to_public(snapshot_root)

    print("\n✓ 公開完了: https://github.com/Canon-73/crescent-grove")
    return 0


if __name__ == "__main__":
    sys.exit(main())
