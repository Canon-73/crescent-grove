#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Google Search Console の検索パフォーマンスを取ってくる道具（カノン用・柚月は使わない）。

crescent-grove.net がどんな検索語で見つかっているか、どの記事が効いているかを
コマンドラインから取得する。Claude Code がこれを実行して結果を読む前提。

認証はサービスアカウント方式。Google 製ライブラリは使わず、venv に最初から入っている
requests と cryptography だけで JWT を組み立てて access token を取る（依存追加ゼロ）。

使い方:
    # 見られるプロパティの一覧（最初にこれ）
    venv/Scripts/python.exe scripts/gsc_query.py --list

    # 直近28日の検索キーワード上位
    venv/Scripts/python.exe scripts/gsc_query.py --dim query --days 28

    # ページ別・前の期間と比較
    venv/Scripts/python.exe scripts/gsc_query.py --dim page --days 28 --compare

    # 生データが欲しいとき
    venv/Scripts/python.exe scripts/gsc_query.py --dim query --days 28 --json

鍵ファイルとプロパティは、引数か環境変数で渡す:
    --key   / CG_GSC_KEY_FILE   サービスアカウントの JSON 鍵のパス
    --site  / CG_GSC_SITE       プロパティ（例: sc-domain:crescent-grove.net）
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import sys
import time
import unicodedata
from pathlib import Path
from urllib.parse import quote, unquote

import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

# Windows のコンソールは cp932 なので、日本語や記号で落ちないよう UTF-8 に寄せる
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API_ROOT = "https://www.googleapis.com/webmasters/v3"

# Search Console のデータは丸1〜2日遅れて確定する。既定の期間はここから遡る。
DATA_LAG_DAYS = 3


# ---------------------------------------------------------------- 認証

def _b64url(raw: bytes) -> str:
    """JWT で使う、パディング無しの base64url。"""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def get_access_token(key_path: Path) -> str:
    """サービスアカウントの鍵で JWT を作り、access token と交換する。"""
    try:
        info = json.loads(key_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SystemExit(f"鍵ファイルが見つかりません: {key_path}")
    except json.JSONDecodeError as e:
        raise SystemExit(f"鍵ファイルが JSON として読めません: {key_path} ({e})")

    for field in ("client_email", "private_key"):
        if field not in info:
            raise SystemExit(
                f"鍵ファイルに {field} がありません。"
                "サービスアカウントの鍵（type: service_account）か確認してください。"
            )

    now = int(time.time())
    token_uri = info.get("token_uri", TOKEN_URL)
    header = {"alg": "RS256", "typ": "JWT"}
    claims = {
        "iss": info["client_email"],
        "scope": SCOPE,
        "aud": token_uri,
        "iat": now,
        "exp": now + 3600,
    }
    signing_input = (
        _b64url(json.dumps(header, separators=(",", ":")).encode())
        + "."
        + _b64url(json.dumps(claims, separators=(",", ":")).encode())
    ).encode("ascii")

    private_key = serialization.load_pem_private_key(
        info["private_key"].encode("utf-8"), password=None
    )
    signature = private_key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
    assertion = signing_input.decode("ascii") + "." + _b64url(signature)

    res = requests.post(
        token_uri,
        data={
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        },
        timeout=30,
    )
    if res.status_code != 200:
        raise SystemExit(f"認証に失敗しました（{res.status_code}）: {res.text[:500]}")
    return res.json()["access_token"]


# ---------------------------------------------------------------- API

def api_get(token: str, path: str) -> dict:
    res = requests.get(
        f"{API_ROOT}/{path}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=60,
    )
    _raise_for_api(res)
    return res.json()


def api_post(token: str, path: str, body: dict) -> dict:
    res = requests.post(
        f"{API_ROOT}/{path}",
        headers={"Authorization": f"Bearer {token}"},
        json=body,
        timeout=60,
    )
    _raise_for_api(res)
    return res.json()


def _raise_for_api(res: requests.Response) -> None:
    if res.status_code == 200:
        return
    hint = ""
    if res.status_code == 403:
        hint = (
            "\nヒント: サービスアカウントのメールアドレスが Search Console の"
            "「ユーザーと権限」に追加されているか確認してください。"
        )
    elif res.status_code == 404:
        hint = (
            "\nヒント: プロパティの指定が違うかもしれません。"
            "--list で使える名前を確認できます。"
        )
    raise SystemExit(f"API がエラーを返しました（{res.status_code}）: {res.text[:800]}{hint}")


def list_sites(token: str) -> list[dict]:
    data = api_get(token, "sites")
    return data.get("siteEntry", [])


def query_search_analytics(
    token: str, site: str, start: str, end: str, dimensions: list[str], limit: int
) -> list[dict]:
    """searchAnalytics.query を叩く。1回あたり最大25,000行なので必要ならページングする。"""
    rows: list[dict] = []
    start_row = 0
    while len(rows) < limit:
        chunk = min(25000, limit - len(rows))
        body = {
            "startDate": start,
            "endDate": end,
            "dimensions": dimensions,
            "rowLimit": chunk,
            "startRow": start_row,
        }
        data = api_post(token, f"sites/{quote(site, safe='')}/searchAnalytics/query", body)
        got = data.get("rows", [])
        rows.extend(got)
        if len(got) < chunk:
            break
        start_row += len(got)
    return rows


# ---------------------------------------------------------------- 表示

def _width(text: str) -> int:
    """全角を2、半角を1として数えた表示幅。"""
    return sum(2 if unicodedata.east_asian_width(c) in "FWA" else 1 for c in text)


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _width(text))


def _clip(text: str, width: int) -> str:
    """表示幅で切り詰める。"""
    if _width(text) <= width:
        return text
    out = ""
    for c in text:
        if _width(out + c) > width - 1:
            return out + "…"
        out += c
    return out


def display_key(dimension: str, value: str, key_width: int) -> str:
    """表に出す用にキーを整える。日本語URLは %E3%81%82 のままだと読めないので元に戻す。"""
    text = str(value)
    if dimension == "page":
        text = unquote(text)
        # 先頭の https://www.crescent-grove.net は毎行同じで場所を食うので落とす
        for prefix in ("https://", "http://"):
            if text.startswith(prefix):
                body = text[len(prefix):]
                slash = body.find("/")
                if slash != -1:
                    text = body[slash:]
                break
    return _clip(text, key_width)


def print_table(headers: list[str], rows: list[list[str]], aligns: list[str]) -> None:
    if not rows:
        print("（データがありませんでした）")
        return
    widths = [_width(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], _width(cell))

    def line(cells: list[str]) -> str:
        parts = []
        for cell, w, a in zip(cells, widths, aligns):
            if a == "r":
                parts.append(" " * max(0, w - _width(cell)) + cell)
            else:
                parts.append(_pad(cell, w))
        return "  ".join(parts).rstrip()

    header_line = line(headers)
    print(header_line)
    print("-" * min(_width(header_line), 120))
    for row in rows:
        print(line(row))


def format_rows(
    rows: list[dict], dimensions: list[str], key_width: int
) -> tuple[list[str], list[list[str]], list[str]]:
    headers = list(dimensions) + ["クリック", "表示", "CTR", "掲載順位"]
    aligns = ["l"] * len(dimensions) + ["r", "r", "r", "r"]
    out = []
    for r in rows:
        keys = [display_key(d, k, key_width) for d, k in zip(dimensions, r.get("keys", []))]
        out.append(
            keys
            + [
                f"{int(r.get('clicks', 0)):,}",
                f"{int(r.get('impressions', 0)):,}",
                f"{r.get('ctr', 0) * 100:.1f}%",
                f"{r.get('position', 0):.1f}",
            ]
        )
    return headers, out, aligns


def print_comparison(
    rows: list[dict], prev_rows: list[dict], dimensions: list[str], key_width: int
) -> None:
    """今期と前期を突き合わせて、クリック数の増減つきで出す。"""
    prev_map = {tuple(r.get("keys", [])): r for r in prev_rows}
    headers = list(dimensions) + ["クリック", "増減", "表示", "CTR", "掲載順位", "順位変化"]
    aligns = ["l"] * len(dimensions) + ["r", "r", "r", "r", "r", "r"]
    out = []
    for r in rows:
        keys = tuple(r.get("keys", []))
        prev = prev_map.get(keys)
        clicks = int(r.get("clicks", 0))
        pos = r.get("position", 0)
        if prev is None:
            diff = "新規"
            pos_diff = "-"
        else:
            d = clicks - int(prev.get("clicks", 0))
            diff = f"{d:+,}" if d else "±0"
            # 掲載順位は小さいほど良いので、符号を反転して「上がった/下がった」に揃える
            pd = prev.get("position", 0) - pos
            pos_diff = f"{pd:+.1f}" if abs(pd) >= 0.05 else "±0"
        out.append(
            [display_key(d, k, key_width) for d, k in zip(dimensions, keys)]
            + [
                f"{clicks:,}",
                diff,
                f"{int(r.get('impressions', 0)):,}",
                f"{r.get('ctr', 0) * 100:.1f}%",
                f"{pos:.1f}",
                pos_diff,
            ]
        )
    print_table(headers, out, aligns)

    # 前期にあって今期に消えたものも拾う（記事が沈んだ時に気づけるように）
    now_keys = {tuple(r.get("keys", [])) for r in rows}
    gone = [r for k, r in prev_map.items() if k not in now_keys and int(r.get("clicks", 0)) > 0]
    if gone:
        gone.sort(key=lambda r: -int(r.get("clicks", 0)))
        print()
        print("前の期間にはあって、今回は表に出てこなかったもの:")
        for r in gone[:10]:
            keys = " / ".join(
                display_key(d, k, key_width) for d, k in zip(dimensions, r.get("keys", []))
            )
            print(f"  {keys}  （前期 {int(r.get('clicks', 0)):,} クリック）")


# ---------------------------------------------------------------- 合計

def print_totals(rows: list[dict], label: str) -> None:
    clicks = sum(int(r.get("clicks", 0)) for r in rows)
    impressions = sum(int(r.get("impressions", 0)) for r in rows)
    ctr = (clicks / impressions * 100) if impressions else 0
    print(f"{label}: クリック {clicks:,} / 表示 {impressions:,} / CTR {ctr:.1f}%")


# ---------------------------------------------------------------- main

def load_env_file() -> None:
    """リポジトリ直下の .env があれば読む。すでに設定済みの環境変数は上書きしない。

    毎回 --key と --site を打たずに済ませるためだけの仕組みなので、
    .env が無くても何も言わずに素通りする。
    """
    env_path = Path(__file__).resolve().parent.parent / ".env"
    try:
        text = env_path.read_text(encoding="utf-8")
    except (FileNotFoundError, UnicodeDecodeError, OSError):
        return
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key not in ("CG_GSC_KEY_FILE", "CG_GSC_SITE"):
            continue
        if os.environ.get(key):
            continue
        os.environ[key] = value.strip().strip('"').strip("'")


def resolve_key_path(arg: str | None) -> Path:
    candidate = arg or os.environ.get("CG_GSC_KEY_FILE")
    if not candidate:
        raise SystemExit(
            "鍵ファイルの場所が分かりません。--key でパスを指定するか、"
            "環境変数 CG_GSC_KEY_FILE に設定してください。"
        )
    return Path(candidate).expanduser()


def main() -> None:
    p = argparse.ArgumentParser(
        description="Google Search Console の検索パフォーマンスを取得する",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--key", help="サービスアカウントの JSON 鍵のパス（既定: 環境変数 CG_GSC_KEY_FILE）")
    p.add_argument("--site", help="プロパティ（既定: 環境変数 CG_GSC_SITE）")
    p.add_argument("--list", action="store_true", dest="do_list", help="見られるプロパティの一覧を出す")
    p.add_argument(
        "--dim",
        default="query",
        help="集計の軸。query / page / date / country / device / searchAppearance。"
        "カンマ区切りで組み合わせ可（例: page,query）",
    )
    p.add_argument("--days", type=int, default=28, help="遡る日数（既定: 28）")
    p.add_argument("--start", help="開始日 YYYY-MM-DD（--days より優先）")
    p.add_argument("--end", help="終了日 YYYY-MM-DD")
    p.add_argument("--limit", type=int, default=50, help="取得する行数（既定: 50）")
    p.add_argument("--compare", action="store_true", help="同じ長さの直前の期間と比べる")
    p.add_argument("--json", action="store_true", dest="as_json", help="整形せず生の JSON で出す")
    p.add_argument("--key-width", type=int, default=60, help="キーワードやURLの表示幅（既定: 60）")
    args = p.parse_args()

    load_env_file()
    token = get_access_token(resolve_key_path(args.key))

    if args.do_list:
        sites = list_sites(token)
        if not sites:
            print(
                "このサービスアカウントから見えるプロパティがありませんでした。\n"
                "Search Console の「ユーザーと権限」に、鍵ファイルの client_email の"
                "アドレスが追加されているか確認してください。"
            )
            return
        print("見られるプロパティ:")
        for s in sites:
            print(f"  {s.get('siteUrl')}   （権限: {s.get('permissionLevel')}）")
        return

    site = args.site or os.environ.get("CG_GSC_SITE")
    if not site:
        raise SystemExit(
            "プロパティが指定されていません。--site で渡すか、"
            "環境変数 CG_GSC_SITE に設定してください。--list で使える名前を確認できます。"
        )

    # 期間を決める。終了日の既定は「確定しているであろう直近の日」。
    if args.end:
        end = dt.date.fromisoformat(args.end)
    else:
        end = dt.date.today() - dt.timedelta(days=DATA_LAG_DAYS)
    if args.start:
        start = dt.date.fromisoformat(args.start)
    else:
        start = end - dt.timedelta(days=args.days - 1)
    if start > end:
        raise SystemExit(f"開始日が終了日より後になっています（{start} 〜 {end}）")

    dimensions = [d.strip() for d in args.dim.split(",") if d.strip()]
    rows = query_search_analytics(
        token, site, start.isoformat(), end.isoformat(), dimensions, args.limit
    )

    prev_rows: list[dict] = []
    prev_start = prev_end = None
    if args.compare:
        span = (end - start).days + 1
        prev_end = start - dt.timedelta(days=1)
        prev_start = prev_end - dt.timedelta(days=span - 1)
        prev_rows = query_search_analytics(
            token, site, prev_start.isoformat(), prev_end.isoformat(), dimensions, args.limit * 4
        )

    if args.as_json:
        print(json.dumps(
            {
                "site": site,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "dimensions": dimensions,
                "rows": rows,
                "previous": prev_rows or None,
            },
            ensure_ascii=False,
            indent=2,
        ))
        return

    print(f"{site}  {start} 〜 {end}（{(end - start).days + 1}日間）  軸: {', '.join(dimensions)}")
    print_totals(rows, "この期間の表内合計")
    if args.compare and prev_rows:
        print_totals(prev_rows, f"前の期間（{prev_start} 〜 {prev_end}）")
    print()

    if args.compare:
        print_comparison(rows, prev_rows, dimensions, args.key_width)
    else:
        headers, table, aligns = format_rows(rows, dimensions, args.key_width)
        print_table(headers, table, aligns)


if __name__ == "__main__":
    main()
