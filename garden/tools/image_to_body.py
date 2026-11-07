# -*- coding: utf-8 -*-
"""庭の体を、絵から Tripo の API（V3・H3.1）で作る。作り方の全体は garden/README.md の「自分の体を作る」。

標準ライブラリだけで動く（どの python でもよい）。キーは環境変数 TRIPO_API_KEY か、
このフォルダの .env（TRIPO_API_KEY=... の1行）から読む。キーは画面にもファイルにも書かない。

使い方:
  python image_to_body.py balance
      残りのクレジットを見る
  python image_to_body.py gen <名前> --front 正面.png [--back 後ろ.png] [--left 絵] [--right 絵]
                       [--texture-quality standard|detailed|extreme] [--geometry-quality standard|detailed]
                       [--seed N] [--yes]
      --yes が無いときは送る内容と費用の目安を見せるだけ（通信もしない・お金もかからない）。
      絵が1枚なら「絵1枚から」、2枚以上なら「複数の角度の絵から」作る。
      できたものはこのフォルダの models/body_<名前>.glb（置き場は環境変数 BODY_OUT で変えられる）と
      _preview.png、記録は .json。そのままでは重くて向きも違うので、fit_body.py で整えてから庭の assets/player.glb に置く。
  python image_to_body.py fetch <名前>
      途中で止まった・落とし損ねたときに、記録の task_id から取り直す（もう一度お金を払わずに済む）

注意:
  - Tripo の「left / right」が、物の左側なのか見る人の左なのかは公式の文書に書いていない。
    まずは正面＋後ろで作り、横を足すときは出来上がりの写り（_preview.png）で向きを確かめること。
  - 地域: 国際版（tripo3d.ai）のキーは openapi.tripo3d.ai、中国版のキーは openapi.tripo3d.com でしか通らない。
    既定は国際版。変えるときは環境変数 TRIPO_BASE に入れる。
"""
import argparse
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT_DIR = Path(os.environ.get("BODY_OUT") or (HERE / "models"))
BASE = os.environ.get("TRIPO_BASE", "https://openapi.tripo3d.ai/v3").rstrip("/")
MODEL = "v3.1-20260211"  # Web で言う H3.1

# 費用の目安（公式の料金表 2026-11 時点。1 クレジット = 1 セント）。実際の額は終わった後に表示する
COST_BASE = 30  # 絵1枚・複数の角度とも、色付き
COST_TEXTURE = {"standard": 0, "detailed": 10, "extreme": 20}


def load_key():
    key = os.environ.get("TRIPO_API_KEY", "").strip()
    env = HERE / ".env"
    if not key and env.exists():
        # メモ帳で保存すると先頭に BOM が付くことがあるので utf-8-sig で読む
        for line in env.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line.startswith("TRIPO_API_KEY="):
                key = line.split("=", 1)[1].strip().strip('"').strip("'")
    if not key:
        sys.exit(f"API キーが見つかりません。{env} に TRIPO_API_KEY=... の1行を書いてください。")
    return key


def request(method, path, key, body=None, headers=None, timeout=60):
    url = path if path.startswith("http") else BASE + path
    h = {"Authorization": f"Bearer {key}"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")[:500]
        if e.code == 401:
            sys.exit(f"キーが通りませんでした（HTTP 401）。地域違いなら TRIPO_BASE を変えてみてください（今: {BASE}）。")
        sys.exit(f"Tripo がエラーを返しました（HTTP {e.code}）: {text}")


def api_json(method, path, key, payload=None):
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    res = request(method, path, key, body, {"Content-Type": "application/json"} if body else None)
    if res.get("code") not in (0, None):
        sys.exit(f"Tripo がエラーを返しました: {json.dumps(res, ensure_ascii=False)[:500]}")
    return res.get("data", res)


def upload(path, key):
    boundary = uuid.uuid4().hex
    ctype = mimetypes.guess_type(path.name)[0] or "image/png"
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{path.name}\"\r\n"
        f"Content-Type: {ctype}\r\n\r\n"
    ).encode("utf-8") + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode("utf-8")
    res = request("POST", "/files", key, body, {"Content-Type": f"multipart/form-data; boundary={boundary}"}, timeout=180)
    if res.get("code") not in (0, None):
        sys.exit(f"絵の送信に失敗しました: {json.dumps(res, ensure_ascii=False)[:500]}")
    token = res["data"]["file_token"]
    print(f"  送信: {path.name} -> {token}")
    return token


def download(url, dest):
    # 置き場は署名付きの URL（約24時間有効）。キーは付けない
    try:
        with urllib.request.urlopen(url, timeout=300) as r:
            dest.write_bytes(r.read())
    except Exception as e:  # noqa: BLE001
        sys.exit(f"できあがりの保存に失敗しました（{e}）。もうお金はかからないので、"
                 f"`python image_to_body.py fetch {dest.stem.removeprefix('body_').removesuffix('_preview')}` で取り直せます。")
    print(f"  保存: {dest}  ({dest.stat().st_size / 1e6:.1f} MB)")


def wait_and_save(name, task_id, key):
    print(f"作っています（task_id {task_id}）…")
    last = None
    for _ in range(900):  # 2秒おき・最長30分
        data = api_json("GET", f"/tasks/{task_id}", key)
        status = data.get("status")
        if (status, data.get("progress")) != last:
            print(f"  {status} {data.get('progress', '')}%")
            last = (status, data.get("progress"))
        if status == "success":
            break
        if status not in ("queued", "running"):
            sys.exit(f"失敗しました: {data.get('error_code')} {data.get('error_message')}")
        time.sleep(2)
    else:
        sys.exit("30分たっても終わりませんでした。あとで fetch で取り直せます。")
    out = data.get("output") or {}
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if out.get("model_url"):
        download(out["model_url"], OUT_DIR / f"body_{name}.glb")
    if out.get("rendered_image_url"):
        download(out["rendered_image_url"], OUT_DIR / f"body_{name}_preview.png")
    rec_path = OUT_DIR / f"body_{name}.json"
    rec = json.loads(rec_path.read_text(encoding="utf-8")) if rec_path.exists() else {}
    rec.update({"status": "success", "credits_consumed": data.get("credits_consumed"), "completed_at": data.get("completed_at")})
    rec_path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"使ったクレジット: {data.get('credits_consumed')}")


def cmd_balance(_args):
    data = api_json("GET", "/account/balance", load_key())
    print(json.dumps(data, ensure_ascii=False, indent=2))


def cmd_gen(args):
    views = {v: Path(p) for v in ("front", "left", "back", "right") if (p := getattr(args, v))}
    for v, p in views.items():
        if not p.exists():
            sys.exit(f"{v} の絵が見つかりません: {p}")
    multi = len(views) > 1
    opts = {"model": MODEL, "texture": True, "pbr": True, "texture_quality": args.texture_quality}
    if args.geometry_quality != "standard":
        opts["geometry_quality"] = args.geometry_quality
    if args.seed is not None:
        opts["model_seed"] = args.seed
        opts["texture_seed"] = args.seed
    cost = COST_BASE + COST_TEXTURE[args.texture_quality]
    rec_path = OUT_DIR / f"body_{args.name}.json"
    print(f"作り方: {'複数の角度の絵から' if multi else '絵1枚から'}（{MODEL}）")
    for v, p in views.items():
        print(f"  {v}: {p}")
    print(f"設定: {json.dumps({k: v for k, v in opts.items() if k != 'model'}, ensure_ascii=False)}")
    note = "（形を細かく(detailed)の分は料金表に無く、上乗せがあるかもしれません）" if args.geometry_quality != "standard" else ""
    print(f"費用の目安: 約 {cost} クレジット（約 {cost / 100:.2f} ドル）{note}")
    if rec_path.exists():
        print(f"※ {rec_path.name} がもうあります。続けると上書きします（前の task_id は失われます）。")
    if not args.yes:
        print("\n--yes を付けると実際に送ります（ここまでは通信もしていません）。")
        return
    key = load_key()
    tokens = {v: upload(p, key) for v, p in views.items()}
    if multi:
        payload = {**opts, "inputs": [{v: t} for v, t in tokens.items()]}
        path = "/generation/multiview-to-model"
    else:
        payload = {**opts, "input": tokens["front"]}
        path = "/generation/image-to-model"
    data = api_json("POST", path, key, payload)
    task_id = data["task_id"]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    # 落ちても取り直せるよう、先に task_id を残す
    rec_path.write_text(json.dumps({
        "task_id": task_id, "endpoint": path, "views": {v: str(p) for v, p in views.items()},
        "options": opts, "estimated_credits": cost, "created": time.strftime("%Y-%m-%d %H:%M:%S"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    wait_and_save(args.name, task_id, key)


def cmd_fetch(args):
    rec_path = OUT_DIR / f"body_{args.name}.json"
    if not rec_path.exists():
        sys.exit(f"記録がありません: {rec_path}")
    wait_and_save(args.name, json.loads(rec_path.read_text(encoding="utf-8"))["task_id"], load_key())


def main():
    ap = argparse.ArgumentParser(description="Tripo の API で庭の体を作る")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("balance").set_defaults(func=cmd_balance)
    g = sub.add_parser("gen")
    g.add_argument("name")
    g.add_argument("--front", required=True)
    g.add_argument("--left")
    g.add_argument("--back")
    g.add_argument("--right")
    g.add_argument("--texture-quality", default="detailed", choices=list(COST_TEXTURE))
    g.add_argument("--geometry-quality", default="standard", choices=["standard", "detailed"])
    g.add_argument("--seed", type=int)
    g.add_argument("--yes", action="store_true")
    g.set_defaults(func=cmd_gen)
    f = sub.add_parser("fetch")
    f.add_argument("name")
    f.set_defaults(func=cmd_fetch)
    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
