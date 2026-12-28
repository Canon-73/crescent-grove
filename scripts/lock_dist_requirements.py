#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
配布ランタイム用の固定一覧（requirements-dist.lock）を作る。

何のため:
    build_runtime.py は以前 requirements.txt（版の範囲指定）をそのまま pip に渡していたので、
    ビルドのたびに「そのとき最新」が入り、同じ手順でも中身が変わった。ここでは
    「いま dist_build/runtime に入っている版」をそのまま書き出し、各ファイルの SHA-256 を
    PyPI と pytorch の索引から取って添える。build_runtime.py は既定でこの一覧を
    `pip install --require-hashes` で入れる（指紋が合わなければ止まる）。

使い方:
    python scripts/lock_dist_requirements.py            # dist_build/runtime の pip freeze から作る
    python scripts/lock_dist_requirements.py --from-freeze <file>   # 保存済みの freeze 出力から作る

版を上げたいとき:
    python scripts/build_runtime.py --force --refresh-lock
    （requirements.txt で入れ直してから、この一覧を作り直す）

ネットワーク: PyPI の JSON API と download.pytorch.org の索引ページを読むだけ（ダウンロードはしない）。
"""
import argparse
import json
import re
import subprocess
import sys
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RUNTIME_PY = REPO_ROOT / "dist_build" / "runtime" / "python.exe"
LOCK_FILE = REPO_ROOT / "requirements-dist.lock"
TORCH_CPU_INDEX = "https://download.pytorch.org/whl/cpu"
# 配布ランタイムには入れない（dev 専用）。freeze に混ざっていても落とす。
EXCLUDE = {"matrix-nio", "pip"}

_UA = {"User-Agent": "crescent-grove-lock/1.0"}


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers=_UA)
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def freeze_from_runtime():
    if not RUNTIME_PY.exists():
        sys.exit(f"dist_build/runtime が無い: {RUNTIME_PY}（先に build_runtime.py を走らせる）")
    out = subprocess.run([str(RUNTIME_PY), "-m", "pip", "freeze"], capture_output=True, text=True, check=True)
    return out.stdout.splitlines()


def parse_freeze(lines):
    pins = []
    for ln in lines:
        ln = ln.strip()
        if not ln or ln.startswith("#") or "==" not in ln:
            continue
        name, ver = ln.split("==", 1)
        if _norm(name) in EXCLUDE:
            continue
        pins.append((name.strip(), ver.strip()))
    return pins


def pypi_hashes(name, ver):
    """PyPI にあるその版の全ファイル（wheel / sdist）の sha256。"""
    try:
        data = json.loads(_get(f"https://pypi.org/pypi/{name}/{ver}/json"))
    except Exception:
        return []
    return sorted({f["digests"]["sha256"] for f in data.get("urls", []) if "sha256" in f.get("digests", {})})


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            for k, v in attrs:
                if k == "href" and v:
                    self.hrefs.append(v)


def torch_index_hashes(name, ver):
    """download.pytorch.org/whl/cpu にあるその版のファイルの sha256（URL 断片から）。"""
    try:
        html = _get(f"{TORCH_CPU_INDEX}/{_norm(name)}/").decode("utf-8", "ignore")
    except Exception:
        return []
    p = _Links()
    p.feed(html)
    want = f"{_norm(name)}-{ver}".replace("+", "%2B").lower()
    out = set()
    for h in p.hrefs:
        fname = h.split("/")[-1].split("#")[0].lower().replace("_", "-")
        if fname.startswith(want + "-") or fname.startswith(want + "."):
            m = re.search(r"#sha256=([0-9a-f]{64})", h)
            if m:
                out.add(m.group(1))
    return sorted(out)


def build_lock(pins) -> str:
    lines = [
        "# 配布ランタイム（dist_build/runtime）の固定一覧。scripts/lock_dist_requirements.py が生成する。",
        "# 手で編集しない。版を上げるときは build_runtime.py --force --refresh-lock。",
        "# 使い方: pip install --require-hashes -r requirements-dist.lock",
        f"#   --index-url https://pypi.org/simple --extra-index-url {TORCH_CPU_INDEX}",
        "",
    ]
    missing = []
    for name, ver in pins:
        hashes = pypi_hashes(name, ver)
        hashes += [h for h in torch_index_hashes(name, ver) if h not in hashes]
        if not hashes:
            missing.append(f"{name}=={ver}")
            continue
        lines.append(f"{name}=={ver} \\")
        for i, h in enumerate(hashes):
            tail = " \\" if i < len(hashes) - 1 else ""
            lines.append(f"    --hash=sha256:{h}{tail}")
        print(f"  {name}=={ver}: {len(hashes)} 個の指紋", flush=True)
    if missing:
        sys.exit("指紋が取れなかった: " + ", ".join(missing))
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-freeze", help="pip freeze の出力ファイル")
    args = ap.parse_args()
    lines = Path(args.from_freeze).read_text(encoding="utf-8").splitlines() if args.from_freeze else freeze_from_runtime()
    pins = parse_freeze(lines)
    print(f"{len(pins)} 件の版を固定する")
    LOCK_FILE.write_text(build_lock(pins), encoding="utf-8", newline="\n")
    print(f"書き出し: {LOCK_FILE}")


if __name__ == "__main__":
    main()
