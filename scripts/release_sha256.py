#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
リリースに添える指紋（SHA-256）の一覧を作る。

インストーラは署名していないので、利用者が「本当に配布されたファイルか」を確かめる手段として
`liner/dist/SHA256SUMS.txt` を作り、GitHub Release に一緒に付ける。
確かめ方（利用者向け・PowerShell）:
    Get-FileHash ".\\Crescent Grove Setup x.y.z.exe" -Algorithm SHA256

使い方:
    python scripts/release_sha256.py                 # liner/dist/*.exe すべて
    python scripts/release_sha256.py <ファイル...>   # 指定したファイルだけ
"""
import hashlib
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = REPO_ROOT / "liner" / "dist"
OUT = DIST_DIR / "SHA256SUMS.txt"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main(argv):
    files = [Path(a) for a in argv] if argv else sorted(DIST_DIR.glob("*.exe"))
    if not files:
        sys.exit(f"対象が無い: {DIST_DIR}/*.exe")
    lines = []
    for p in files:
        if not p.exists():
            sys.exit(f"見つからない: {p}")
        digest = sha256(p)
        lines.append(f"{digest}  {p.name}")
        print(f"{digest}  {p.name} ({p.stat().st_size:,} bytes)")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"書き出し: {OUT}")


if __name__ == "__main__":
    main(sys.argv[1:])
