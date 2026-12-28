# -*- coding: utf-8 -*-
"""garden（家の前の庭へ出る道具）のテスト。

    venv\\Scripts\\python.exe tests\\test_garden.py

本物の庭（8280）には触らない。このテストの中で偽の庭（HTTP）を立て、CG_GARDEN_URL をそこへ向ける。
workspace・data も一時ディレクトリにする（柚月の workspace / data には何も作らない）。
本物の試験用の庭で確かめたいときは CG_GARDEN_LIVE_URL に試験用の庭の URL を入れる（8280 なら始めずに止まる）。
"""
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "programs" / "garden"
PY = sys.executable

TMP = Path(tempfile.mkdtemp(prefix="cg_garden_"))
WS = TMP / "root" / "workspace"
DATA = TMP / "root" / "data"
for d in (WS, DATA):
    d.mkdir(parents=True, exist_ok=True)



def _real_snapshot():
    """本物の側の、この道具が書きうる場所の様子（有無・大きさ・更新時刻）。"""
    out = {}
    for p in (ROOT / "data" / "garden_satellite.json", ROOT / "logs" / "garden.log", ROOT / "logs" / "garden_problem.json"):
        out[str(p)] = (p.stat().st_size, p.stat().st_mtime) if p.exists() else None
    views = ROOT / "workspace" / "garden" / "views"
    out[str(views)] = sorted(x.name for x in views.iterdir()) if views.is_dir() else None
    return out


REAL_BEFORE = _real_snapshot()

# ---------------------------------------------------------------- 偽の庭


def _ent(name, pos, desc="", anchored=False, **attrs):
    a = dict(attrs)
    if desc:
        a["Description"] = desc
    return {"id": abs(hash(name)) % 100000, "name": name, "position": list(pos), "size": [1, 1, 1],
            "anchored": anchored, "attributes": a,
            "obb": {"center": list(pos), "half_extents": [0.5, 0.5, 0.5], "corners": [list(pos)] * 8}}


class FakeGarden:
    def __init__(self):
        self.lock = threading.Lock()
        self.sessions = {}
        self.joins = 0
        self.paths = []
        self.inputs = []
        self.step_sec = 0.3
        self.image_fail = False  # True なら /observe/image を 500 で断る（絵が撮れないとき）
        self.image_zooms = []    # /observe/image が呼ばれたときの PhotoZoom（写真のテスト用）
        self.vanish_on_image = None  # 名前を入れると、絵を撮った瞬間に、その物が庭からいなくなる（動物が帰った）
        self.knows_step_out = True  # False なら StepOut を知らない古い庭（InvalidAction を返す）
        self.reset()

    def reset(self):
        self.body = [0.0, 2.6, 0.0]   # 体の中心（本物の庭も地面で 2.6 ほど）
        self.attrs = {"FeetY": 0.0, "FacingText": "北を向いています（前へ 5 進んだ所は [0, 0, 5]）", "SkyText": "旭川 11月7日 10時00分・朝・晴れ・3度・雪なし・月は沈んでいる",
                      "LastActionResult": "Ready", "LastActionText": "庭に来ました。", "ActionsRunning": False}
        block = "パステル色の小さな積み木。持てる・積める・投げられる・蹴れる。"
        self.ents = [_ent(f"Fence_{i}", (i, 0, 10), "庭を囲む柵。柵の外は野原。", True) for i in range(5)]
        self.ents += [_ent("Block_2", (4.8, 0.4, -8.5), block), _ent("Block_6", (2.0, 0.4, -6.0), block),
                      _ent("Block_7", (3.0, 0.4, -6.0), block),
                      _ent("Bench_1", (-6, 0.5, -16), "木のベンチ。上に乗れる（Climb）。", True),
                      _ent("Tree_3", (-12, 0, -4), "柚子の木。季節によって実が付く。", True),
                      _ent("Yuzu_1", (-12, 3, -4), "柚子の木の色づきかけの実。下に立って手を伸ばせば届く。物を当てると落ちる。",
                           True, OnTree=True, FromTree="Tree_3"),
                      _ent("Yuzu_2", (-11, 5, -4), "柚子の木の色づきかけの実。下で跳べば手が届く。物を当てると落ちる。",
                           True, OnTree=True, FromTree="Tree_3"),
                      _ent("Boundary_1", (0, 0, 44), "", True), _ent("HumanoidRootPart", (0, 1, 0), "")]
        self.actions_id = 0

    def notice(self, text):
        with self.lock:
            self.attrs["NoticeText"] = text
            self.attrs["NoticeId"] = int(self.attrs.get("NoticeId") or 0) + 1

    def obs(self):
        with self.lock:
            return {"tick": 1, "game_status": "playing",
                    "player": {"id": "p", "position": list(self.body), "health": 100, "attributes": dict(self.attrs)},
                    "other_players": [], "world": {"entities": json.loads(json.dumps(self.ents))}, "events": []}

    def run_actions(self, steps):
        with self.lock:
            self.attrs["ActionsRunning"] = True
        results = []
        failed = None
        long_wait = False
        for i, s in enumerate(steps, 1):
            time.sleep(self.step_sec)
            do = s.get("do")
            with self.lock:
                if do == "Place" and s.get("on") == "Block_2":
                    for e in self.ents:
                        if e["name"] == "Block_6":
                            e["position"] = [4.8, 1.2, -8.5]
                    self.attrs["Holding"] = ""
                    results.append({"index": i, "do": do, "result": "PlaceSuccess", "text": "Block_2 の上に置きました。"})
                elif do == "Pickup" and s.get("name") != "Nope":
                    # 持った物は頭の上で体と一緒に動く（本物の庭と同じ）
                    for e in self.ents:
                        if e["name"] == s.get("name"):
                            e["position"] = [self.body[0], self.body[1] + 3.5, self.body[2]]
                    self.attrs["Holding"] = s.get("name")
                    results.append({"index": i, "do": do, "result": "PickupSuccess", "text": f"{s.get('name')} を持ちました。"})
                elif do == "Pickup" and s.get("name") == "Nope":
                    failed = {"index": i, "do": do, "result": "PickupFailed:NoSuchName:Nope",
                              "text": "「Nope」という名前の物は、庭の中に見つかりませんでした。"}
                    break
                elif do == "Sit":
                    # 本物の庭と同じく、体は座面の上（足もと 0.9）に置かれ、属性 Sitting にベンチの名前が入る
                    self.body = [-6.0, 3.47, -16.2]
                    self.attrs["FeetY"] = 0.9
                    self.attrs["Sitting"] = "Bench_1"
                    results.append({"index": i, "do": do, "result": "SitDone:Bench_1",
                                    "text": "Bench_1 に腰かけました。Look で、腰かけたまま見回せます。歩き出すと、そのまま立ち上がります。"})
                elif do == "Stand":
                    self.body = [-6.0, 2.6, -18.0]
                    self.attrs["FeetY"] = 0.0
                    self.attrs["Sitting"] = ""
                    results.append({"index": i, "do": do, "result": "StandDone", "text": "立ち上がりました。"})
                elif do == "MoveTo":
                    self.attrs["FeetY"] = 0.0
                    self.attrs["Sitting"] = ""
                    self.body = [3.0, 2.6, -5.0]
                    results.append({"index": i, "do": do, "result": "MoveToReached", "text": "着きました。"})
                elif do == "Throw":
                    self.attrs["Holding"] = ""
                    # 本物の庭と同じく、投げた物の行方は手が終わったあと少しして知らせで届く
                    threading.Timer(1.0, self.notice, args=(s.get("notice") or
                                    "Block_7 が庭の外へ落ちたので、Tree_4 のそば（19, 0, 9）に戻しておきました。",)).start()
                    for e in self.ents:
                        if e["name"] == "Block_7":
                            e["position"] = [19.0, 0.4, 9.0]
                    results.append({"index": i, "do": do, "result": "ThrowSuccess", "text": "投げました。"})
                elif do == "Photo" and s.get("name") == "Nope":
                    failed = {"index": i, "do": do, "result": "PhotoFailed:NoSuchName:Nope",
                              "text": "「Nope」という名前の物は、いまの庭の中に見つかりませんでした。"}
                    break
                elif do == "Photo":
                    # 本物の庭と同じく、体の属性に「寄せた絵」の印が付く（PhotoEnd か、次のほかの行動で消える）
                    self.attrs["PhotoZoom"] = 4.0
                    self.attrs["PhotoName"] = s.get("name")
                    results.append({"index": i, "do": do, "result": "Photographed",
                                    "text": f"{s.get('name')} の写真を撮りました。"})
                elif do == "Wait" and s.get("seconds", 0) > 50:
                    long_wait = True
                    break
                else:
                    results.append({"index": i, "do": do, "result": "X", "text": f"{do} をしました。"})
        if long_wait:
            # 終わらない並び（観察は止めずに、ActionsRunning を true のまま置いておく）
            return
        with self.lock:
            self.actions_id += 1
            total = len(steps)
            if failed:
                rep = {"id": self.actions_id, "ok": False, "total": total, "completed": len(results),
                       "code": f"ActionsStopped:{failed['index']}:{failed['result']}",
                       "text": f"{total} 手のうち {failed['index']} 手目（{failed['do']}）で並びを止めました。{failed['text']}"
                               f"残りの {total - failed['index']} 手はまだ行っていないので、続けるときは残りの並びを送ってください。",
                       "failed": failed, "remaining": steps[failed["index"]:]}
            else:
                rep = {"id": self.actions_id, "ok": True, "total": total, "completed": total,
                       "code": f"ActionsDone:{total}", "text": f"並べた {total} 手を、すべて終えました。"}
            if results:
                rep["results"] = {str(k): v for k, v in enumerate(results)}  # 空でない配列も {} で来る場合に備える
            self.attrs["ActionsReport"] = json.dumps(rep, ensure_ascii=False)
            self.attrs["ActionsId"] = self.actions_id
            self.attrs["LastActionResult"] = rep["code"]
            self.attrs["LastActionText"] = rep["text"]
            self.attrs["ActionsRunning"] = False


G = FakeGarden()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _session_ok(self):
        s = self.headers.get("X-Session")
        if not s or s not in G.sessions:
            self.send_response(401)
            self.send_header("Content-Length", "15")
            self.end_headers()
            self.wfile.write(b"Invalid session")
            return False
        return True

    def do_GET(self):
        G.paths.append(("GET", self.path))
        if self.path.startswith("/observe/image"):
            if not self._session_ok():
                return
            G.image_zooms.append(G.attrs.get("PhotoZoom"))  # 絵を撮ったとき、寄せていたか
            if G.vanish_on_image:
                with G.lock:
                    G.ents[:] = [e for e in G.ents if e.get("name") != G.vanish_on_image]
            if G.image_fail:
                self.send_response(500)
                self.end_headers()
                self.wfile.write(b"renderer down")
                return
            from PIL import Image
            buf = io.BytesIO()
            Image.new("RGB", (64, 40), (120, 200, 120)).save(buf, "PNG")
            b = buf.getvalue()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if self.path.startswith("/observe"):
            if self._session_ok():
                self._json(200, G.obs())
            return
        self._json(404, {})

    def do_POST(self):
        G.paths.append(("POST", self.path))
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        if self.path.startswith("/join"):
            G.joins += 1
            s = f"s{G.joins}"
            G.sessions[s] = True
            G.body = [0.0, 2.6, 0.0]
            self._json(200, {"session": s, "agent_id": "a"})
            return
        if self.path.startswith("/input"):
            if not self._session_ok():
                return
            G.inputs.append(body)
            if body.get("type") == "Actions":
                threading.Thread(target=G.run_actions, args=(body["data"]["actions"],), daemon=True).start()
            elif body.get("type") == "View":
                with G.lock:
                    G.attrs["CameraView"] = body["data"]["mode"]
            elif body.get("type") == "PhotoEnd":
                with G.lock:
                    G.attrs.pop("PhotoZoom", None)
            elif body.get("type") == "StepOut":
                with G.lock:
                    if G.knows_step_out:
                        G.body = [2.3, 2.6, 7.0]
                        G.attrs.update({"FacingText": "南を向いています（前へ 5 進んだ所は [2.3, 0, 2]）",
                                        "LastActionResult": "SteppedOut", "LastActionText": "家の前に出ました。"})
                    else:
                        G.attrs.update({"LastActionResult": "InvalidAction",
                                        "LastActionText": "その行動の名前は、この庭の道具にはありませんでした。"})
            self._json(200, {"ok": True})
            return
        self._json(404, {})


SRV = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=SRV.serve_forever, daemon=True).start()
FAKE_URL = f"http://127.0.0.1:{SRV.server_address[1]}"

ENV = dict(os.environ)
for k in list(ENV):
    if k.startswith("CG_"):
        ENV.pop(k)
ENV.update({"CG_WORKSPACE": str(WS), "CG_DATA_DIR": str(DATA), "CG_PROJECT_ROOT": str(TMP / "root"),
            "CG_LANG": "ja", "PYTHONIOENCODING": "utf-8", "CG_GARDEN_URL": FAKE_URL,
            "CG_GARDEN_LANDING_SEC": "0"})
for k in ("CG_WORKSPACE", "CG_DATA_DIR"):
    if not ENV[k].startswith(str(TMP)):
        sys.exit("テストの置き場が一時ディレクトリを向いていないので、始めずに止めます")


def run(args, env=None, timeout=60):
    p = subprocess.run([PY, str(APP / "main.py")], input=json.dumps(args, ensure_ascii=False),
                       capture_output=True, text=True, encoding="utf-8", env=env or ENV, cwd=str(WS), timeout=timeout)
    try:
        return json.loads(p.stdout)
    except ValueError:
        raise AssertionError(f"JSON でない出力: {p.stdout!r} / {p.stderr[-800:]!r}")


def text_of(r):
    return r.get("message") or ""


# ---------------------------------------------------------------- テスト

def test_01_published_to_yuzuki():
    """2026-11-07 に公開した（manifest.yaml）。下書きの名前が残っていると、どちらが本物か分からなくなる。"""
    assert (APP / "manifest.yaml").exists()
    assert not (APP / "manifest.draft.yaml").exists()


def test_02_manifest_declares_all_args():
    import yaml
    m = yaml.safe_load((APP / "manifest.yaml").read_text(encoding="utf-8"))
    names = {a["name"] for a in m["args"]}
    src = (APP / "main.py").read_text(encoding="utf-8")
    used = set(re.findall(r'args\.get\("([a-z_]+)"', src))
    assert used <= names, f"manifest に宣言の無い引数: {used - names}"
    assert m["timeout"] > 110 + 20


def test_03_help():
    r = run({"command": "help"})
    assert r["status"] == "ok"
    assert "garden_act" in r["data"]["help"] and "MoveTo" in r["data"]["help"]


def test_04_unknown_command_has_next_step():
    r = run({"command": "jump_around"})
    assert r["status"] == "error"
    assert "garden_look / garden_act / garden_view / garden_help" in r["message"]
    assert "examples" in r["data"]


def test_05_enter_overview():
    r = run({"command": "enter"})
    assert r["status"] == "ok", r
    txt = text_of(r)
    assert txt.startswith("家の前に出て、家に背を向けて立っています。"), txt
    assert "空: 旭川" in txt
    assert txt.count("柵") >= 1 and "Fence_3" not in txt, "柵は1行にまとめる"
    assert "Tree_3 に付いている実（色づきかけ）" in txt and "低い: Yuzu_1" in txt and "中くらい: Yuzu_2" in txt
    assert "Boundary" not in txt and "HumanoidRootPart" not in txt
    assert "Block_2 (4.8, 0.4, -8.5)" in txt
    assert "あなた: (2.3, 0.0, 7.0)・南を向いています" in txt, txt
    assert G.joins == 1


def test_06_enter_again_does_not_add_body():
    r = run({"command": "enter"})
    assert text_of(r).startswith("家の前に出て、家に背を向けて立っています。"), "前の session のままでも家の前に出る"
    r = run({"command": "look"})
    assert r["status"] == "ok" and "庭の物:" in text_of(r)
    assert G.joins == 1, "入ったまま enter / look しても体を増やさない"


def test_07_act_stack():
    r = run({"command": "act", "actions": [{"do": "Pickup", "name": "Block_6"}, {"do": "Place", "on": "Block_2"}]})
    assert r["status"] == "ok", r
    txt = text_of(r)
    assert "結果: 並べた 2 手を、すべて終えました。" in txt
    assert "Block_6 (2.0, 0.4, -6.0)→(4.8, 1.2, -8.5)" in txt
    assert "Block_2 の上に置きました。" in txt
    assert "remaining" not in (r.get("data") or {})
    assert G.inputs[-1]["type"] == "Actions"


def test_08_act_accepts_loose_shapes():
    for actions in ({"do": "Jump"}, [{"type": "Jump", "data": {}}], [{"action": "Look", "turn": 90}], ["Jump"],
                    json.dumps([{"do": "Jump"}])):
        r = run({"command": "act", "actions": actions})
        assert r["status"] == "ok", (actions, r)
    sent = G.inputs[-4]["data"]["actions"][0]
    assert sent == {"do": "Jump"}, sent
    assert G.inputs[-3]["data"]["actions"][0] == {"do": "Look", "turn": 90}
    # 歩く手: Walk / GoTo も MoveTo に、行き先の "to" は名前なら name・座標なら position に
    # （11/23・11/27 に案内どおり MoveTo で送っても弾かれていた）
    cases = (
        ({"do": "MoveTo", "to": "Bench_1"}, {"do": "MoveTo", "name": "Bench_1"}),
        ({"do": "Walk", "to": [6.4, 0, -11.6]}, {"do": "MoveTo", "position": [6.4, 0, -11.6]}),
        ({"do": "goto", "target": "Pond"}, {"do": "MoveTo", "name": "Pond"}),
        ({"do": "MoveTo", "name": "Bench_1", "to": "Pond"}, {"do": "MoveTo", "name": "Bench_1", "to": "Pond"}),
    )
    for given, want in cases:
        r = run({"command": "act", "actions": [given]})
        assert r["status"] == "ok", (given, r)
        assert G.inputs[-1]["data"]["actions"][0] == want, (given, G.inputs[-1]["data"]["actions"][0])
    # 行き先が読めない MoveTo は、庭へ送らずに書き方を返す
    r = run({"command": "act", "actions": [{"do": "MoveTo"}]})
    assert r["status"] == "error" and "name" in r["message"] and "position" in r["message"], r
    # Relocate の "to" は行き先の座標なので、そのまま
    run({"command": "act", "actions": [{"do": "Relocate", "name": "Bench_1", "to": [1, 0, 1]}]})
    assert G.inputs[-1]["data"]["actions"][0] == {"do": "Relocate", "name": "Bench_1", "to": [1, 0, 1]}


def test_09_act_bad_shapes_say_what_to_send():
    for actions in (None, [], [{"name": "Block_2"}], [3]):
        args = {"command": "act"}
        if actions is not None:
            args["actions"] = actions
        r = run(args)
        assert r["status"] == "error", (actions, r)
        assert "examples" in r["data"] and ("送って" in r["message"] or "打って" in r["message"])


def test_10_act_stopped_returns_remaining():
    r = run({"command": "act", "actions": [{"do": "MoveTo", "position": [3, 0, -5]}, {"do": "Pickup", "name": "Nope"},
                                           {"do": "Place", "on": "Block_2"}]})
    assert r["status"] == "ok"
    txt = text_of(r)
    assert "2 手目（Pickup）で並びを止めました" in txt
    assert r["data"]["remaining"] == [{"do": "Place", "on": "Block_2"}]
    assert "あなた: (3.0, 0.0, -5.0)" in txt


def test_11_notice_shown():
    r = run({"command": "act", "actions": [{"do": "Pickup", "name": "Block_7"}, {"do": "Throw", "at": [40, 0, 0]}]})
    txt = text_of(r)
    assert "庭からの知らせ: Block_7 が庭の外へ落ちた" in txt
    r = run({"command": "act", "actions": [{"do": "Jump"}]})
    assert "庭からの知らせ" not in text_of(r), "同じ知らせを二度出さない"


def test_12_rejoin_silently_after_garden_restart():
    G.sessions.clear()  # 庭が起動し直した
    before = G.joins
    r = run({"command": "act", "actions": [{"do": "Jump"}]})
    assert r["status"] == "ok", r
    assert G.joins == before + 1
    txt = text_of(r)
    assert "入り直したので" in txt and "家の前に、家に背を向けて" in txt
    r = run({"command": "look"})
    assert "入り直した" not in text_of(r)
    assert G.joins == before + 1


def test_13_view_saves_image_in_workspace_garden():
    r = run({"command": "view", "mode": "behind"})
    assert r["status"] == "ok", r
    assert r["image"].startswith("garden/views/") and (WS / r["image"]).is_file()
    assert "behind" in text_of(r)
    r = run({"command": "view", "mode": "sideways"})
    assert r["status"] == "error" and "eyes" in r["message"]


def test_14_still_running_is_not_a_failure():
    env = dict(ENV, CG_GARDEN_WAIT_SEC="1.5")
    r = run({"command": "act", "actions": [{"do": "Wait", "seconds": 60}]}, env=env)
    assert r["status"] == "ok"
    assert "まだ続いています" in text_of(r)
    with G.lock:
        G.attrs["ActionsRunning"] = False


def test_15_garden_down_tells_kanon_not_yuzuki():
    env = dict(ENV, CG_GARDEN_URL="http://127.0.0.1:9")  # 誰もいない
    r = run({"command": "look"}, env=env)
    assert r["status"] == "error"
    assert "あなたのせいではない" in r["message"] and "伝えておきますね" in r["message"]
    assert "go_to_garden" in r["message"], "次に打つ手を書く"
    prob = TMP / "root" / "logs" / "garden_problem.json"
    assert prob.is_file() and "garden_down" in json.loads(prob.read_text(encoding="utf-8"))
    run({"command": "look"})
    assert not prob.exists(), "道が通ったら問題は消える"


def test_16_never_touches_reset():
    assert not any("/reset" in p for _, p in G.paths)
    src = "".join(p.read_text(encoding="utf-8") for p in APP.glob("*.py"))
    assert '"/reset' not in src


def test_17_wording_rules():
    """柚月が読む文言に、責める・制限を思わせる語を入れない（CLAUDE.md「柚月に見せる文字列の書き方」）。"""
    ja = json.loads((APP / "_lang" / "ja.json").read_text(encoding="utf-8"))
    text = json.dumps(ja, ensure_ascii=False)
    for w in ("制限", "上限", "超過", "負荷", "料金", "無駄", "危険", "BAN", "控えて", "注意して", "不正",
              "忘れて", "呼びすぎ", "回まで", "1日"):
        assert w not in text, f"文言に「{w}」がある"
    for k, v in ja.items():
        s = v if isinstance(v, str) else "\n".join(v)
        assert not s.rstrip("。").endswith("分かりません"), k


def test_18_sizes():
    """見回すは約2,000トークン級・行動のたびは短く（字数で見る）。"""
    look = text_of(run({"command": "look"}))
    act = text_of(run({"command": "act", "actions": [{"do": "Jump"}]}))
    assert len(act) < 600, len(act)
    assert len(look) < 6000, len(look)


def test_19_live_garden_optional():
    url = (os.environ.get("CG_GARDEN_LIVE_URL") or "").strip().rstrip("/")
    if not url:
        print("    （CG_GARDEN_LIVE_URL が無いので、本物の試験用の庭での確認は飛ばします）")
        return
    if url.endswith(":8280"):
        raise AssertionError("8280 は柚月の庭なので、テストでは使いません")
    env = dict(ENV, CG_GARDEN_URL=url, CG_DATA_DIR=str(DATA / "live"))
    r = run({"command": "enter"}, env=env)
    assert r["status"] == "ok", r
    print("    見回す:", len(text_of(r)), "字")
    r = run({"command": "act", "actions": [{"do": "MoveTo", "name": "Bench_1"}, {"do": "Climb", "name": "Bench_1"}]}, env=env, timeout=170)
    assert r["status"] == "ok", r
    print("   ", text_of(r).replace("\n", "\n    "))
    # ベンチに腰かける → 歩き出すと立つ
    r = run({"command": "act", "actions": [{"do": "Sit", "name": "Bench_1"}]}, env=env, timeout=170)
    assert "Bench_1 に腰かけています" in text_of(r).split("あなた:")[1], r
    print("   ", text_of(r).replace("\n", "\n    "))
    r = run({"command": "act", "actions": [{"do": "MoveTo", "name": "Pond"}]}, env=env, timeout=170)
    assert "腰かけています" not in text_of(r), r


def test_20_holding_and_feet():
    """持っている物は一行で見せ、「動いた物」には出さない。高さは足もと（地面 0）で見せる。"""
    r = run({"command": "act", "actions": [{"do": "Pickup", "name": "Block_2"}]})
    txt = text_of(r)
    assert "持っている物: Block_2" in txt, txt
    assert "Block_2 (" not in txt.split("動いた物:")[1], txt
    assert ", 0.0, " in txt.split("あなた:")[1], txt
    r = run({"command": "act", "actions": [{"do": "Throw", "at": [0, 0, -10]}]})
    assert "持っている物" not in text_of(r)


def test_21_snowman_shows_what_was_made():
    """雪玉二つが雪だるま（据え付けの胴と頭）になったら、消えた雪玉だけでなく、できた雪だるまも見せる。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location("garden_look", APP / "_look.py")
    V = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(V)
    def obs(ents, holding=""):
        return {"player": {"position": [0, 2.6, 0], "attributes": {"Holding": holding, "FeetY": 0.0}},
                "world": {"entities": ents}}
    before = obs([_ent("Snowball_1", (0, 0.9, -22)), _ent("Snowball_2", (0, 6.1, -20))], holding="Snowball_2")
    after = obs([_ent("Snowman_1_Base", (0, 0.9, -22), "雪だるまの胴。", True),
                 _ent("Snowman_1_Head", (0, 2.3, -22), "雪だるまの頭。", True)])
    mv = "、".join(V.moved(before, after))
    assert "Snowman_1_Base (0.0, 0.9, -22.0)（新しく）" in mv and "Snowman_1_Head" in mv, mv
    assert "Snowball_1（無くなりました）" in mv, mv
    # 持っていた物を置いたときは、頭の上の位置からではなく「手から」
    before = obs([_ent("Yuzu_9", (-16.9, 6.1, 1.8))], holding="Yuzu_9")
    after = obs([_ent("Yuzu_9", (-6.0, 1.1, -16.0))])
    assert V.moved(before, after) == ["Yuzu_9 手から→(-6.0, 1.1, -16.0)"], V.moved(before, after)


def test_22_same_notice_twice_and_late_notice():
    """投げた物の行方は Throw のあと少し遅れて届く。同じ文の知らせが続いても二度とも見せる。"""
    for _ in range(2):
        r = run({"command": "act", "actions": [{"do": "Pickup", "name": "Ball_1"},
                                               {"do": "Throw", "at": "Block_7", "notice": "Ball_1 は Block_7 に当たりました。"}]})
        assert "庭からの知らせ: Ball_1 は Block_7 に当たりました。" in text_of(r), text_of(r)


def test_23_single_step_shows_its_own_text():
    """一手だけ送ったときは、「並べた 1 手を…」ではなく、その手の文（雪だるまにならない理由など）を見せる。"""
    r = run({"command": "act", "actions": [{"do": "Place", "on": "Block_2"}]})
    txt = text_of(r)
    assert "結果: Block_2 の上に置きました。" in txt, txt
    assert "並べた 1 手" not in txt and "手ごとの結果" not in txt, txt


def test_24_yuzuki_sees_tool_names_not_commands():
    """柚月は本体の庭の道具（garden_*・go_to_garden）で打つので、文言にも例にも command 名や run_program の形を出さない"""
    lang = json.load(open(APP / "_lang" / "ja.json", encoding="utf-8"))
    texts = []
    for v in lang.values():
        texts.extend(v if isinstance(v, list) else [v])
    body = "\n".join(texts)
    for word in ("enter", "look", "act", "view"):
        assert not re.search(r"(?<![A-Za-z0-9_])%s(?![A-Za-z0-9_])" % word, body), word
    assert "app_name" not in body and "command=" not in body and "run_program" not in body
    ex = json.dumps(run({"command": "help"})["data"]["examples"], ensure_ascii=False)
    assert "app_name" not in ex and '"command"' not in ex and "garden_act" in ex and "garden_view" in ex


def test_25_relocate_shows_anchored_things_and_tree_with_fruit():
    """模様替え（Relocate）で動いた据え付けの物（池・木）も「動いた物」に出す。木に付いたまま動いた実は木の行にまとめる"""
    sys.path.insert(0, str(APP))
    import _look as L

    def ent(name, pos, anchored=True, **attrs):
        return {"name": name, "position": pos, "anchored": anchored, "attributes": attrs}

    def obs(ents):
        return {"player": {"position": [0, 2.6, 0], "attributes": {"Holding": ""}}, "world": {"entities": ents}}

    before = obs([ent("Pond", [8, 0, -16]), ent("Tree_3", [-12, 3, -4]),
                  ent("Yuzu_1", [-11, 2, -4], False, OnTree=True, FromTree="Tree_3"),
                  ent("Yuzu_2", [-12, 4, -3], False, OnTree=True, FromTree="Tree_3"),
                  ent("Yuzu_9", [5, 0.2, 5], False, OnTree=False, FromTree="Tree_3"),
                  ent("Bench_1", [-6, 0, -16]), ent("Block_2", [4.8, 0.4, -8.5], False)])
    after = obs([ent("Pond", [-8, 0, -10]), ent("Tree_3", [10, 3, 0]),
                 ent("Yuzu_1", [11, 2, 0], False, OnTree=True, FromTree="Tree_3"),
                 ent("Yuzu_2", [10, 4, 1], False, OnTree=True, FromTree="Tree_3"),
                 ent("Yuzu_9", [5, 0.2, 5], False, OnTree=False, FromTree="Tree_3"),
                 ent("Bench_1", [-6, 0, -16]), ent("Block_2", [4.8, 0.4, -8.5], False)])
    mv = L.moved(before, after)
    assert "Pond (8.0, 0.0, -16.0)→(-8.0, 0.0, -10.0)" in mv, mv
    assert "Tree_3 (-12.0, 3.0, -4.0)→(10.0, 3.0, 0.0)（付いている実も一緒に）" in mv, mv
    assert not any(m.startswith("Yuzu_") for m in mv), mv
    assert len(mv) == 2, mv
    help_text = run({"command": "help"})["data"]["help"]
    assert "Relocate" in help_text and "turn" in help_text


def test_26_shed_take_out_and_put_away_are_named():
    """物置から出した物・しまった物は「新しく」「無くなりました」ではなく、物置から／物置に、と書く"""
    sys.path.insert(0, str(APP))
    import _look as L

    def obs(ents, holding=""):
        return {"player": {"position": [0, 2.6, 0], "attributes": {"Holding": holding}},
                "world": {"entities": [{"name": n, "position": p, "attributes": {}} for n, p in ents]}}

    before = obs([("Block_1", [3, 0.4, 3])], holding="Block_1")
    after = obs([("Block_9", [4, 0.4, 4])])
    mv = L.moved(before, after, {"putaway", "takeout", "place"})
    assert "Block_1（物置にしまいました）" in mv and "Block_9 (4.0, 0.4, 4.0)（物置から出して）" in mv, mv
    mv = L.moved(obs([("Snowball_1", [1, 0, 1])]), obs([("Rock_9", [1, 0, 1])]), {"putaway", "takeout"})
    assert "Snowball_1（無くなりました）" in mv and "Rock_9 (1.0, 0.0, 1.0)（新しく）" in mv, mv
    h = run({"command": "help"})["data"]["help"]
    assert "TakeOut" in h and "PutAway" in h and "物置（Shed）" in h and "西の端" in h


def test_26b_winter_things_in_overview_and_moved():
    """冬の庭（2026-11-12）: 自分の足あとは一行にまとめる・動物の足あとは一つずつ・つららの無い軒は出さない・
    足あとは「動いた物」に出さない・ろうそくは氷の殻の「中に入りました」と書く・バケツとろうそくは物置から／物置に"""
    sys.path.insert(0, str(APP))
    import _look as L

    def ent(name, pos, **attrs):
        return {"name": name, "position": pos, "attributes": attrs}

    def obs(ents, holding=""):
        return {"player": {"position": [0, 2.6, 0], "attributes": {"Holding": holding}}, "world": {"entities": ents}}

    own = "雪の上の足あと。あなたが歩いた跡。"
    fox = "雪の上の足あと。小さな丸い跡が、ほぼ一直線に点々と続いている。南の野原から来て、芝生を横切り、西の野原へ抜けている。"
    o = obs([ent("Tracks_1", [1, 0.1, 1], RenderRole="Tracks", Maker="self", Description=own),
             ent("Tracks_2", [2, 0.1, 2], RenderRole="Tracks", Maker="self", Description=own),
             ent("Tracks_3", [40, 0.1, -16], RenderRole="Tracks", Maker="fox", Description=fox),
             ent("Icicles_East", [-5.4, 3.5, 16.6], RenderRole="Icicles", Absent=True, Description="家の東側の軒。"),
             ent("Icicles_West", [5.4, 3.5, 16.6], RenderRole="Icicles", Absent=False,
                 Description="家の西側の軒に下がったつらら。いちばん長いもので 0.8 ほど。Pickup で一本折って手に持てる。")])
    text = L.overview(o, "- 柵")
    assert "あなたが歩いた足あとが残っています（2 筋）" in text, text
    assert "Tracks_1" not in text and "Tracks_2" not in text, text
    assert "Tracks_3 (40.0, 0.1, -16.0) " + fox in text, text
    assert "Icicles_East" not in text and "Icicles_West (5.4, 3.5, 16.6)" in text, text
    # 歩いて足あとが増えても「動いた物」には出さない
    after = obs(o["world"]["entities"] + [ent("Tracks_4", [3, 0.1, 3], RenderRole="Tracks", Maker="self", Description=own)])
    assert L.moved(o, after) == [], L.moved(o, after)
    # ろうそくを氷の殻の上に置いた: ろうそくは無くなったのではなく、中に入った
    before = obs([ent("IceLantern_1", [4, 0.5, -10], HasCandle=False), ent("Candle_1", [0, 3, 0])], holding="Candle_1")
    after = obs([ent("IceLantern_1", [4, 0.5, -10], HasCandle=True)])
    mv = L.moved(before, after, {"place"})
    assert mv == ["Candle_1（IceLantern_1 の中に入りました）"], mv
    # バケツ・ろうそくも、物置から／物置に
    mv = L.moved(obs([ent("Bucket_1", [3, 0.4, 3])], holding="Bucket_1"), obs([ent("Candle_2", [4, 0.4, 4])]), {"putaway", "takeout"})
    assert "Bucket_1（物置にしまいました）" in mv and "Candle_2 (4.0, 0.4, 4.0)（物置から出して）" in mv, mv
    h = run({"command": "help"})["data"]["help"]
    for word in ("Scoop", "Unmold", "Light", "Icicles_West", "Bucket", "Candle", "足あと"):
        assert word in h, word
    # 柚月に見せない決まり（数字・足あとの主の名前）が説明に混ざっていないこと
    for word in ("キツネ", "ウサギ", "時間で消え", "3cm"):
        assert word not in h, word
    # 姿の見える動物（リス・小鳥）は名前を書く決まり（2026-11-13）。説明でリスが出るのは餌台の行だけで、
    # 足あとの行には出さない（足あとの主は書かないまま）
    for line in h.splitlines():
        if "リス" in line:
            assert "餌台" in line and "足あと" not in line, line


def test_26d_buried_sprout_hidden_and_worded():
    """雪に埋もれた柚子の芽・苗（2026-11-20）: 庭の本体が Absent を立てた芽は見回しの一覧に出さない。
    行動の間に埋もれた・出てきたは「無くなりました」「新しく」ではなく、そのとおりに書く。他の物の書き方は変えない"""
    sys.path.insert(0, str(APP))
    import _look as L

    def ent(name, pos, **attrs):
        return {"name": name, "position": pos, "attributes": attrs}

    def obs(ents):
        return {"player": {"position": [0, 2.6, 0], "attributes": {}}, "world": {"entities": ents}}

    shown = ent("YuzuSprout_1", [1.1, 0.2, -3.4], RenderRole="YuzuSprout", SproutStage="sprout", Absent=False,
                Description="柚子の芽。小さな双葉。Relocate で植え替えられる。")
    buried = ent("YuzuSprout_1", [1.1, 0.2, -3.4], RenderRole="YuzuSprout", SproutStage="sprout", Absent=True,
                 Description="柚子の芽。小さな双葉。いまは雪に埋もれていて、見えない。Relocate で植え替えられる。")
    rock = ent("Rock_1", [-12.5, 1.1, -19], RenderRole="Rock")
    assert "YuzuSprout_1" not in L.overview(obs([buried, rock]), "- 柵")
    assert "YuzuSprout_1 (1.1, 0.2, -3.4) 柚子の芽。小さな双葉。" in L.overview(obs([shown, rock]), "- 柵")
    assert L.moved(obs([shown, rock]), obs([buried, rock])) == ["YuzuSprout_1（雪に埋もれて、見えなくなりました）"]
    assert L.moved(obs([buried, rock]), obs([shown, rock])) == ["YuzuSprout_1 (1.1, 0.2, -3.4)（雪の下から出てきました）"]
    assert L.moved(obs([buried, rock]), obs([buried, rock])) == []
    # 埋もれていない物が消えた・出てきたときは、今までどおり
    assert L.moved(obs([shown, rock]), obs([shown])) == ["Rock_1（無くなりました）"]
    assert L.moved(obs([shown]), obs([shown, rock])) == ["Rock_1 (-12.5, 1.1, -19.0)（新しく）"]


def test_26c_sit_shows_where_she_is_sitting():
    """ベンチに腰かける（2026-11-12）: 腰かけている間は「あなた」の行にベンチの名前が出る。立つ・歩くと消える。
    説明と例に Sit / Stand がある。"""
    r = run({"command": "act", "actions": [{"do": "Sit", "name": "Bench_1"}]})
    txt = text_of(r)
    assert "結果: Bench_1 に腰かけました。" in txt, txt
    you = txt.split("あなた:")[1]
    assert "Bench_1 に腰かけています" in you and ", 0.9, " in you, txt
    # 見回したとき・腰かけたまま見回す手のあとも出る
    assert "Bench_1 に腰かけています" in text_of(run({"command": "look"})).split("あなた:")[1]
    r = run({"command": "act", "actions": [{"do": "Look", "turn": 90}]})
    assert "Bench_1 に腰かけています" in text_of(r).split("あなた:")[1], text_of(r)
    r = run({"command": "act", "actions": [{"do": "Stand"}]})
    assert "立ち上がりました。" in text_of(r) and "腰かけています" not in text_of(r), text_of(r)
    r = run({"command": "act", "actions": [{"do": "Sit"}, {"do": "MoveTo", "position": [3, 0, -5]}]})
    assert "腰かけています" not in text_of(r).split("あなた:")[1], text_of(r)
    h = run({"command": "help"})
    assert '{"do": "Sit", "name": "Bench_1"}' in h["data"]["help"] and '{"do": "Stand"}' in h["data"]["help"]
    assert h["data"]["examples"]["腰かける"] == {"garden_act": {"actions": [{"do": "Sit", "name": "Bench_1"}]}}


def test_27_enter_shows_eyes_view_and_still_enters_without_it():
    """庭に出たときは目の高さの絵を添える（2026-11-07 カノン「庭に出たときは見えるべき」）。撮れなくても出られる。"""
    with G.lock:
        G.attrs["CameraView"] = "behind"
    n_view = sum(1 for x in G.inputs if isinstance(x, dict) and x.get("type") == "View")
    r = run({"command": "enter"})
    assert r["status"] == "ok", r
    assert r["image"].startswith("garden/views/") and (WS / r["image"]).is_file()
    assert r["image_question"] == "庭で、いま見えている景色"
    assert "庭の物:" in text_of(r), "一覧の文はそのまま"
    views = [x for x in G.inputs if isinstance(x, dict) and x.get("type") == "View"][n_view:]
    assert views and views[-1]["data"]["mode"] == "eyes", "出たときは目の高さに戻す"
    G.image_fail = True
    try:
        r = run({"command": "enter"})
    finally:
        G.image_fail = False
    assert r["status"] == "ok" and "image" not in r and "庭の物:" in text_of(r), r
    assert "せい" not in r["message"], "絵が撮れなかったことは柚月に見せない"
    prob = TMP / "root" / "logs" / "garden_problem.json"
    assert prob.is_file() and "view" in json.loads(prob.read_text(encoding="utf-8"))
    r = run({"command": "enter"})
    assert "image" in r and not prob.exists(), "撮れたら記録は消える"


def test_28_enter_always_steps_out_in_front_of_the_house():
    """庭に出る＝家から出てくる（2026-11-07 カノン「家の前に立って家に背を向けてるべき」）。
    前の session のまま入っても毎回 StepOut を送り、その後に絵を撮る。StepOut を知らない古い庭でも止まらない。"""
    with G.lock:
        G.body = [-10.0, 2.6, -15.0]
        G.attrs["FacingText"] = "東を向いています（前へ 5 進んだ所は [-15, 0, -15]）"
    n = len(G.inputs)
    r = run({"command": "enter"})
    assert r["status"] == "ok" and "image" in r, r
    txt = text_of(r)
    assert txt.startswith("家の前に出て、家に背を向けて立っています。"), txt
    assert "あなた: (2.3, 0.0, 7.0)・南を向いています" in txt, txt
    kinds = [x.get("type") for x in G.inputs[n:] if isinstance(x, dict)]
    assert "StepOut" in kinds and kinds.index("StepOut") < kinds.index("View"), kinds
    # 古い庭: StepOut は InvalidAction。止まらずに、前にいた場所のまま出る
    G.knows_step_out = False
    try:
        with G.lock:
            G.body = [-10.0, 2.6, -15.0]
            G.attrs["FacingText"] = "東を向いています（前へ 5 進んだ所は [-15, 0, -15]）"
        r = run({"command": "enter"})
    finally:
        G.knows_step_out = True
    assert r["status"] == "ok" and "image" in r, r
    txt = text_of(r)
    assert txt.startswith("前に庭にいたときの場所に、そのまま立っています。"), txt
    assert "家の前に出て" not in txt and "あなた: (-10.0, 0.0, -15.0)" in txt, txt


def test_29_leave_hides_body_without_joining():
    """家に戻るとき（leave_garden → leave）は GoIn を送って体を隠す（2026-11-11 カノン「庭に居ない時でも
    柚月のモデルが残ったまま」）。庭が session を忘れていても入り直さない（体を作らない）。庭が止まっていても ok。"""
    run({"command": "enter"})
    joins, n = G.joins, len(G.inputs)
    r = run({"command": "leave"})
    assert r["status"] == "ok", r
    assert [x.get("type") for x in G.inputs[n:]] == ["GoIn"], G.inputs[n:]
    assert G.joins == joins
    # 庭が起動し直して session を忘れた: 入り直さず ok
    saved = dict(G.sessions)
    G.sessions.clear()
    try:
        r = run({"command": "leave"})
    finally:
        G.sessions.update(saved)
    assert r["status"] == "ok" and G.joins == joins, (r, G.joins)
    # 庭が止まっている: ok（家には戻れる）
    r = run({"command": "leave"}, env=dict(ENV, CG_GARDEN_URL="http://127.0.0.1:9"))
    assert r["status"] == "ok", r


def test_28_animals_text_and_look():
    """庭に来る動物（2026-11-13）: 見回すと名前と様子が出る。動物まわりの文に、柚月のせいに読める語・回数・急がせる語が無い。
    動きそのもの（近づいても離れずにこちらを見る・腰かけて待つと寄ってくる）は、本物の庭でしか確かめられない（garden/garden_inputs.md）。"""
    import re
    lua = (ROOT / "garden" / "worlds" / "garden" / "main.lua").read_text(encoding="utf-8")
    i = lua.index("-- 庭に来る動物（姿が見える。")
    block = lua[i:lua.index("-- 家の窓から見える庭（", i)]
    # 柚月が読む文: 知らせ（notice）・説明（text = ...）・窓の文（return "庭の…"）・動物を指した行動の返事
    said = re.findall(r'notice\((?:[^"\n]*?)"([^"]+)"', block) + re.findall(r'"([^"]*[。][^"]*)"', block)
    said = sorted(set(x for x in said if "。" in x))
    assert len(said) >= 15, said
    ng = ["逃げ", "驚", "怖", "おび", "嫌", "近づきすぎ", "せい", "ください", "ましょう", "何回", "回数", "早く", "今のうち",
          "制限", "上限", "注意", "控え", "危", "無駄", "だめ", "いけません", "しないで"]
    bad = [(w, x) for x in said for w in ng if w in x]
    assert not bad, bad
    # 動物を指した行動の返事は、できる事（次の手）まで書いてある
    for line in [x for x in said if "できない作りです" in x or "持てない作りです" in x or "置けない作りです" in x]:
        assert "できます" in line or "寄ってきます" in line or "置けます" in line, line
    # 窓から動物が見えるのは 4 日に 1 回（カノン指定）: 4 日ごとの区切りに 1 回だけ
    assert "local block = math.floor(dayIndex / 4)" in block and "sightDay == dayIndex" in block, "4 日に 1 回の決め方が変わっています"
    # 「歩いて近づいた」は柚月が動いた分だけで見る（動物のほうが柚月のそばを通っても、近づいたとは数えない。Codex 1 巡目）
    assert "a.lastPX" in block and "a.lastD" not in block, "近づいた判定が、動物の動きも数える作りに戻っています"
    # 2026-11-17 カノン「柚月は状況を動画で見ているわけじゃないから、近づくと逃げるという仕様はあまり意味がない」:
    # 柚月に届く映像は、家を出た瞬間の絵と、自分で見た瞬間の絵だけ。歩いて近づいても、動物は離れない（その場でこちらを見る）。
    # - 離れる動き（幹へ・柵の上へ・野原の奥へ・池の中へ）と、その知らせが、戻っていないこと
    assert "flee" not in block and "fled" not in block, "近づくと離れる作りが戻っています"
    for gone in ("駆け上がっていきました", "飛び移りました", "離れていきました", "跳び込みました", "また降りてくる", "また近くへ来る", "また上がってくる"):
        assert gone not in block, gone
    # - 近づいたときは、その場の姿を一文で知らせる（近づくたびに 1 回。飛んでいる途中・餌台へ向かう途中は、着いてから）
    #   （Codex 1 巡目: 止まるのは、知らせを出したあとでも毎回。知らせを 1 回にする印 a.greeted で、止まることまで抑えない）
    assert "if not sitting and d < a.awareR and approaching and (a.path or not a.greeted) and a.flight == nil and not a.toTable then" in block,         "リス・小鳥の「近づいたらこちらを見る」の決まりが変わっています"
    assert "if not sitting and d < watchR and approaching and (a.path or not a.greeted) and a.flight == nil then" in block,         "キツネの型の「近づいたら立ち止まってこちらを見る」の決まりが変わっています"
    assert "if text then notice(text) end" in block, "もう知らせたあとに、同じ知らせを重ねる作りになっています"
    # 餌台のそばに柚月がいるとき、空いた所が見つからなくても、遠くへは行かない（Codex 1 巡目）
    assert "q = q or { a.x + 1.5, a.z - 1.5 }" in block, "餌台の脇に空いた所が無いと、遠くへ行く作りに戻っています"
    assert "if not sitting and d < a.awareR and approaching and not a.greeted then" in block, "カエルの「近づいたらこちらを見る」の決まりが変わっています"
    for now_said in ("が、後ろ足で立って、こちらを見ています。", "小鳥が、芝生の上で、こちらを見ています。", "小鳥が、柵の上にとまって、こちらを見ています。",
                     "が、柵の外の野原に立ち止まって、こちらを見ています。", "が、芝生に立って、こちらを見ています。", "から、こちらを見ています。"):
        assert any(now_said in x for x in said), now_said
    # - 柚月がそばにいる間は、ほかの所へ行かない（そばで見た絵に、写っているように）
    assert "if not wary and not a.close and now >= a.nextWander then roam(a, px, pz) end" in block, "リス・小鳥が、そばにいる間に歩き出す作りになっています"
    assert "if not a.wary and now >= a.nextWander then roam(a, px, pz) end" in block, "幹・柵の上の動物が、そばにいる間に降りて行く作りになっています"
    assert "if not a.wary and not sitting and now >= a.nextWander then wander(px, pz) end" in block, "キツネの型が、そばにいる間に歩き出す作りになっています"
    assert block.count("if not a.wary and now >= a.nextWander then") == 2, "カエルが、そばにいる間に跳ねて行く作りになっています"
    # - 名前を指した MoveTo で着いたら、その物のほうを向いて、目線も傾ける（歩いてきた向き・水平のままだと、足もとの動物が絵に写らない）
    assert "if state.face and snowHooks.gazeAt then snowHooks.gazeAt(player, state.face) end" in lua and lua.count("snowHooks.gazeAt(player, ") == 3,         "歩いて着いたときに、その物のほうを見る作りが無くなっています"
    assert "activePaths[player].face = state.face" in lua, "道を引き直したときに、見る先を引き継いでいません"
    # 物を回り込む・横へよけるなどで少し近づいただけなら、近づいたとは数えない（リス・小鳥、キツネの型、カエルの 3 か所とも同じ見方）
    assert block.count("closer > dist2(px, pz, a.lastPX, a.lastPZ) * 0.5") == 3, "近づいた判定が、3 か所でそろっていません"
    # キツネ: ふだんは柵の外。柵を越えて来るのは、会った日が重なってから。離れた・来たの文も同じ禁句の確かめを通る
    # （2026-11-17: 柵を越えない種類 stayOut は、会った日が重なっても越えない。知らせの呼び名は種類の決まり ja から取る）
    assert "local FOX_IN_DAYS = " in block and "if fam >= FOX_IN_DAYS and not a.def.stayOut then" in block, "キツネが柵を越える決まりが変わっています"
    assert "が、柵のすぐ外まで寄ってきました。" in said, said
    # リスの型・キツネの型の文に、型の名前を決め打ちで書かない（同じ動きを借りる別の動物が、リス・キツネと呼ばれてしまう）
    fixed = [x for x in said if "\n" not in x and re.search(r"(リス|キツネ)[がはに]", x)]
    assert not fixed, fixed
    # Codex 1 巡目（キツネ）: 柚月が柵の外で腰かけているときは柵を越えない／庭の中かどうかは、いまいる場所で決める
    assert "if not inYard(px, pz) then" in block and "elseif fam >= FOX_IN_DAYS and not a.def.stayOut then" in block, "野原で腰かけたときの枝が無くなっています"
    # （2026-11-17: 野原の奥へ離れる動きをやめたので 4 か所 → 3 か所。近づいたときの知らせも、いまいる場所で決める）
    assert block.count("if inYard(a.x, a.z) then") >= 3 and "local inside = inYard(a.x, a.z)" in block, \
        "庭の中かどうかを、印（mode）だけで決める作りに戻っています"
    # Codex 2 巡目（キツネ）: 野原の道は、点も線も柵の内側を通らない（帯に分けて、帯をまたぐ所は南の角を回る）
    assert "local function pushOut(p)" in block and "addCorners(pts, prev, w)" in block, "野原の道の作り方が変わっています"
    assert "fenceGate(w[1]" not in block, "回り道の点だけを柵の外へ出す作り（線が柵の内側を通る）に戻っています"
    assert "not a1.path and not a1.flight" in block, "跳び越えている間も「座っている」と書く作りに戻っています"
    # 来ている間に雨になったら帰る／小鳥が別々の所にいるときは、場所を書かない
    # （2026-11-16 訪れが重なってよくなり、雨の判定は 1 か所にまとめた。2026-11-17 雨の間だけ来る種類 wet ができた:
    #   雨なら、wet のほかの動物を帰す。始めるのは、雨の間は wet の種類だけ・雨でなければ wet でない種類だけ）
    stepfn = block[block.index("snowHooks.animalStep = function(now)"):block.index("local function windowName(def)")]
    assert stepfn.index("local wet = wetNow()") < stepfn.index("if not a.def.wet then leave(a, hrpNow ~= nil) end") \
        < stepfn.index("local weatherOk = (wetKind and rain) or (not wetKind and not wet)") \
        < stepfn.index("if weatherOk and now >= v.t0") < stepfn.index("come(v.kind, v.t1, v.seed)"), "雨の間は来ない・雨になったら帰る、の決め方が変わっています"
    # にわか雨（天気の道具は heavy_rain で渡す）も、雨に数える
    assert 'key == "rain" or key == "heavy_rain" or key == "thunder"' in block, "にわか雨の間も動物が来る作りに戻っています"
    assert 'plain, alsoTopic, tail, merge = "庭には", "庭にはほかにも", "来ている", "around"' in block and "whereOf(a) ~= where" in block, \
        "小鳥が別々の所にいるときの窓の文が無くなっています"
    # 置いた物には触らない約束: この節は、庭の物を動かす・消す呼び出しを持たない（消すのは動物自身の物だけ）
    assert "pickupBlock" not in block and "breakSnowball" not in block and ".Position =" not in block, "動物の節が庭の物を動かしています"
    destroys = re.findall(r"([\w.]+):Destroy\(\)", block)
    assert destroys == ["a.part"], destroys

    # 見回したとき: 動物は名前・場所・様子の 1 行で出る
    G.ents.append({"id": 9901, "name": "Squirrel_1", "position": [-10.0, 0.8, -13.0], "size": [1.0, 1.5, 1.0],
                            "attributes": {"RenderRole": "Animal", "Kind": "squirrel", "Pose": "run", "Where": "木の根もと",
                                           "Description": "エゾリス。木の根もとで、地面の匂いをかいでいる。"}})
    try:
        txt = text_of(run({"command": "look"}))
        assert "Squirrel_1" in txt and "エゾリス。木の根もとで、地面の匂いをかいでいる。" in txt, txt
    finally:
        G.ents[:] = [e for e in G.ents if e.get("id") != 9901]


def test_30_feeder_and_seeds():
    """餌台とひまわりの種（2026-11-13）: 動物が食べるのは餌台の上の種だけ／空の餌台のことは書かない／
    種は数を持たない／種があるときだけの訪れは、もとの予定をずらさない／動いた物の書き方。
    食べる動きそのものは、本物の庭でしか確かめられない（garden/garden_inputs.md）。"""
    import re
    lua = (ROOT / "garden" / "worlds" / "garden" / "main.lua").read_text(encoding="utf-8")
    i = lua.index("-- 餌台とひまわりの種（")
    feeder = lua[i:lua.index("-- 落ち葉の山（2026-11-22", i)]  # 落ち葉の山の節は、土に還る山を消す（そちらは test_43 が見る）
    j = lua.index("-- 庭に来る動物（姿が見える。")
    animals = lua[j:lua.index("-- 家の窓から見える庭（", j)]
    k = lua.index("textHooks.window = function(sky)")
    window = lua[k:lua.index("local pendingFrom = nil", k)]

    # 約束の例外は 1 つだけ: 種を消すのは feeder.eat で、いま餌台の上にある種だけ
    assert feeder.count("destroyBlock(") == 1 and "for _, onTable in ipairs(seedsOnTable()) do" in feeder, "種を消す所が増えています"
    # 餌台の上の種は、盆にじかに乗っている種と、その上に重ねた種だけ（餌台に置いた別の物の上の種は数えない）
    assert "local function underneath(seed, o)" in feeder and 'elseif role ~= "Animal" and part.CanCollide' in feeder, "餌台の上の見分け方が変わっています"
    assert "if blocked then table.insert(s.notOnTable, sd.part) else s.counted[sd.part] = true end" in feeder, "数えなかった種に重ねた種を、数える作りに戻っています"
    # 迷うときは数えない側: 重なりに余白を取らない／真ん中が盆の外の種は数えない／盆からはみ出した物・盆の横の背の高い物も「下の物」に見る
    assert "< (aSize.X + bSize.X) / 2 -" not in feeder and "local blocked = not sd.inside" in feeder, "見分けが甘い側に戻っています"
    assert "if part.Position.Y + math.max(part.Size.Y / 2, hy) > top and" in feeder and "dx < s.reachX + SEED_SIZE.X / 2 + sp.X / 2" in feeder, "下の物を集める範囲が狭くなっています"
    # 例外は 1 つだけ: 盆にじかに載っている柚子の上の種は数える（2026-12-19。道具が柚子の上へ案内し、2 週間食べられなかった）
    assert feeder.count("s.trayYuzu[part] = true") == 1 and 'if role == "Yuzu" and' in feeder and "<= YUZU_ON_TRAY" in feeder, "柚子の上の種の扱いが変わっています"
    # 上に物が載っている（寄りかかっている）種は数えない・食べない（食べると上の物が落ちる。Codex 2026-12-19 の 7 巡）
    assert "if o.Position.Y + hy <= pos.Y then return false end" in feeder and "s.pinnedBy[p] = " in feeder, "上に物が載った種を食べる作りに戻っています"
    # 食べるのは、上に種が載っていない・動いていない・支えのある種だけ（eat も動物の選ぶ種も、同じ edibleSeeds）
    assert "edible = edibleSeeds," in feeder and "for _, onTable in ipairs(edibleSeeds()) do" in feeder and "local list = f.edible()" in animals
    assert "p.AssemblyLinearVelocity.Magnitude > 0.5" in feeder and "<= SUPPORT_GAP" in feeder
    # 模様替えで運ぶのは、数える種と、それを載せている柚子だけ
    assert "carry = carriedWithTable," in feeder and "snowHooks.feeder.carry()" in lua
    # 種を on で餌台に置くと、盆の真ん中がふさがっていても、置けば数える空いた所に置く（柚子の上へ案内しない）
    assert "snowHooks.feederTarget = function(player, block, part, inputData)" in feeder and "snowHooks.feederTarget(player, block, part, inputData)" in lua
    assert lua.index("snowHooks.feederTarget(player, block, part, inputData)") < lua.index("local topY = surfaceY(parts, c.X, c.Z, b.maxY + 2) or b.maxY"), "餌台の置き先を、ふつうの上に置く処理より後で見ています"
    assert "if countsAt(s, q, block.Size, spanAt(cfq, block.Size)) then" in feeder, "置いても数えない所を選ぶ作りに戻っています"
    full = lua[lua.index('elseif a1 == "FeedFull" then'):lua.index('elseif a1 == "LeafFull" then')]
    assert "重ねた種も、庭に来たリスや小鳥が食べていきます" in full and "せい" not in full and "ください" not in full, full
    # 種を持っていて、ふさいでいるのが餌台の上の物なら、その物の上ではなく餌台を指す案内（12/5 の案内の穴）
    occ = lua[lua.index('elseif a1 == "Occupied" then'):lua.index('elseif a1 == "FeedFull" then')]
    assert occ.index("snowHooks.onFeedTray(a2)") < occ.index('" を指すと、その上に置けます。"'), occ[:600]
    # 同じ名前の種を出し直したら、その場で Eaten から外す（次の見回りを待たない。Codex 2 巡目）
    assert 't0:SetAttribute("Eaten", table.concat(eatenNames, ","))' in feeder
    # 向かっている間・食べている間に餌台が動かされたら、食べ始めない・食べ終えたことにしない
    assert "local here = t ~= nil and dist2(a.x, a.z, t.Position.X, t.Position.Z) <= 1.0" in animals and "local seedNow, tNow = tableSeed()" in animals
    eat = feeder[feeder.index("eat = function(seed)"):feeder.index("snowHooks.feederDescription")]
    assert "if onTable == seed then" in eat and eat.index("if onTable == seed then") < eat.index("destroyBlock(seed)"), eat
    # 動物の節から種に触るのは、その口（snowHooks.feeder.eat）だけ。ほかの物を動かす・消す呼び出しは無い
    assert animals.count("snowHooks.feeder.eat(") == 1 and "destroyBlock" not in animals and "pickupBlock" not in animals, "動物の節が物に触っています"
    # 食べるのはリスとシジュウカラだけ（シマエナガとキツネは食べない）
    kinds = animals[animals.index("local KINDS = {"):animals.index("local KIND_LIST")]
    eaters = re.findall(r"^\s+(\w+) = \{[^\n]*\n(?:[^\n]*\n){0,4}?[^\n]*eatMax = (\d)", kinds, re.M)
    assert kinds.count("eatMax") == 2 and 'local EATERS = { "squirrel", "shijukara" }' in animals, kinds
    # 種は数を持たない（出せない行き止まりを作らない）
    assert "local UNCOUNTED = { Candle = true, Seeds = true, " in lua and"if not UNCOUNTED[what] and (shedStock[what] or 0) <= 0 then" in lua
    # 種があるときだけの訪れ: 乱数は訪れの無い日も同じ 3 つを引く（もとの予定がずれない）。窓の時間帯の 4 日に 1 回は変えない
    assert "local roll, pickSlot, pickKind = rd(), rd(), rd()" in animals and "elseif roll < OFF_CHANCE_FED then" in animals, "予定の引き方が変わっています"
    assert "and (not v.fed or fedNow) then" in animals, "種が無くても、種があるときだけの訪れが来る作りになっています"
    assert "local block = math.floor(dayIndex / 4)" in animals and "sightDay == dayIndex" in animals

    # 柚月が読む文: 空の餌台のことは書かない・急がせない・柚月のせいに読める語が無い
    quoted = r'"([^"\n]*[。][^"\n]*)"'   # 1 行の中の、「。」を含む文字列だけ（コメントをまたいで拾わない）
    said = sorted(set(re.findall(quoted, feeder) + [x for x in re.findall(quoted, animals + window) if "餌台" in x or "種" in x]))
    assert len(said) >= 10, said
    ng = ["空", "無くな", "なくな", "切れ", "足り", "入れて", "補充", "忘れ", "ください", "ましょう", "早く", "今のうち", "お腹", "待って",
          "回数", "何回", "制限", "上限", "注意", "控え", "だめ", "いけません", "しないで", "せい"]
    bad = [(w, x) for x in said for w in ng if w in x]
    assert not bad, bad
    # 窓の文（2026-12-22 カノン: 空の状態も見えている姿として書く）: 餌台の上の物を並べ、殻だけなら殻、何も無ければ「何ものっていない」。
    # 何かが無くなった理由・補充を促す言葉は書かない（上の ng で見ている）
    things = lua[lua.index("textHooks.thingsWindow = function(sky, feederTaken, facts)"):lua.index("textHooks.window = function(sky)")]
    assert 'table.insert(out, F(4, "feeder", "餌台には", textHooks.thingsScene(list, "のっている", "のっていて", "ものっている"), nil))' in things
    assert 'if snowHooks.feeder.husks and snowHooks.feeder.husks() then' in things
    assert 'table.insert(out, F(4, "feeder", "餌台には", "何ものっていない"))' in things
    for x in re.findall(r'F\(4, "feeder", "餌台には", "([^"]+)"', things):
        assert not [w for w in ng if w in x], x

    # 動いた物の書き方: 種は物置から／物置に、食べられた種は「食べました」、動物は来た・帰った
    sys.path.insert(0, str(APP))
    import _look as L

    def ent(name, pos, **attrs):
        return {"name": name, "position": pos, "attributes": attrs}

    def obs(ents, holding=""):
        return {"player": {"position": [0, 2.6, 0], "attributes": {"Holding": holding}}, "world": {"entities": ents}}

    mv = L.moved(obs([]), obs([ent("Seeds_1", [3, 0.4, 3])]), {"takeout"})
    assert mv == ["Seeds_1 (3.0, 0.4, 3.0)（物置から出して）"], mv
    mv = L.moved(obs([ent("Seeds_1", [3, 3, 3])], holding="Seeds_1"), obs([]), {"putaway"})
    assert mv == ["Seeds_1（物置にしまいました）"], mv
    # 食べられたかどうかは、庭の側が餌台の属性 Eaten に残した名前で決める（Codex 1 巡目: 同じ間に物置へしまった物と取り違えない）
    table0 = ent("FeedTable", [-2, 0.65, -14.5], RenderRole="FeedTable", Eaten="")
    table1 = ent("FeedTable", [-2, 0.65, -14.5], RenderRole="FeedTable", Eaten="Seeds_2")
    mv = L.moved(obs([table0, ent("Seeds_2", [-2, 1.4, -14.5]), ent("Squirrel_1", [-2, 2, -14.2])]), obs([table1, ent("Squirrel_1", [-9, 0.8, -3])]))
    assert "Seeds_2（庭に来た動物が食べました）" in mv and not any("無くなりました" in x for x in mv), mv
    mv = L.moved(obs([table0, ent("Seeds_2", [-2, 1.4, -14.5]), ent("Block_3", [0, 3, 0])], holding="Block_3"), obs([table1]), {"putaway"})
    assert sorted(mv) == ["Block_3（物置にしまいました）", "Seeds_2（庭に来た動物が食べました）"], mv
    mv = L.moved(obs([table1, ent("Seeds_5", [0, 3, 0])], holding="Seeds_5"), obs([table1]), {"putaway"})
    assert mv == ["Seeds_5（物置にしまいました）"], mv
    mv = L.moved(obs([ent("Bird_1", [1, 0.4, 1])]), obs([ent("Fox_1", [0, 1.2, -30])]))
    assert mv == ["Fox_1 (0.0, 1.2, -30.0)（庭に来ました）", "Bird_1（野原へ帰りました）"], mv


def test_30b_night_squirrel_stops_by_feeder():
    """留守の間のリスの足あと（2026-11-14 カノン）: 途中で寄るのは、種の置いてある餌台（前は落ちた柚子の実。リスは酸っぱい柑橘を食べない）。
    寄るだけで種には触らない／寄る点は「足あとの通らない箱」の外に取る／端の点を中に持つ箱はその区間では見ない。
    道が物をよけることそのものは、本物の庭でしか確かめられない（garden/garden_inputs.md）。"""
    lua = (ROOT / "garden" / "worlds" / "garden" / "main.lua").read_text(encoding="utf-8")
    i = lua.index("-- 留守の間に来る動物の足あと")
    tracks = lua[i:lua.index("local function recordAt(t)", i)]
    sq = tracks[tracks.index('elseif id == "squirrel" then'):tracks.index('elseif id == "bird" then')]
    assert "fallenYuzu" not in sq and "#feeder.seeds() > 0" in sq, "リスの寄り先が、種のある餌台ではなくなっています"
    # 足あとの節は、庭の物に触らない（置いた物はそのまま。種を食べるのは、昼に姿を見せる動物だけ）
    assert "feeder.eat" not in tracks and "destroyBlock" not in tracks and "pickupBlock" not in tracks, "足あとの節が物に触っています"
    # 寄る点は箱の外・箱の余白は avoidBoxes と同じ決まり
    assert "local m = avoidMargin(part:GetAttribute(\"RenderRole\")) + 0.1" in sq and "local m = avoidMargin(role)" in tracks
    assert "if not insideAny(boxes, q[1], q[2]) then" in sq
    route = tracks[tracks.index("local function routeAround("):tracks.index("local function routed(")]
    assert "if not insideBox(b, ax, az) and not insideBox(b, bx, bz) then" in route, "端の点を中に持つ箱を、また見る作りに戻っています"
    # 柚月が読む文: 足あとの主の名前は書かない
    for word in ("リス", "エゾリス", "キツネ", "ウサギ", "クマ", "ヒグマ", "熊"):
        assert not any(word in ln and "note" in ln for ln in tracks.splitlines()), word


def test_31_flower_season():
    """花の季節（2026-11-13 カノン「雪解けたら即花壇に花が咲いてるの気持ち悪いな」）: 秋・冬の雪で花は終わり、
    雪が解けても春まで戻らない／春は雪の無い日が重なるにつれて 芽 → つぼみ → 花／春の雪は隠すだけ。
    起動のときの数え方（start_garden.flower_state）をここで確かめ、庭の中の数え方（main.lua）と数字・月が同じことを見比べる。
    庭の中で同じ結果になることと絵は、本物の庭でしか確かめられない（garden/garden_inputs.md「花の季節」）。"""
    import calendar
    import re
    sys.path.insert(0, str(ROOT / "garden"))
    import start_garden as sg

    def jst(y, m, d, hh=0):
        return calendar.timegm((y, m, d, hh, 0, 0)) - 9 * 3600

    def src_of_start():
        return (ROOT / "garden" / "start_garden.py").read_text(encoding="utf-8")

    def items_of(runs):
        out = []
        for a, b, depth in runs:
            out.extend({"t": t, "snow_depth_cm": depth} for t in range(a, b, 3600))
        return out

    def stage(items, y, m, d):
        fl = sg.flower_state(items, jst(y, m, d, 12))
        g = fl["grow"] / 86400
        return 0 if fl["ended"] or g < 3 else 1 if g < 10 else 2 if g < 20 else 3

    # 旭川ふう: 11/7 に埋もれ、11/12 に解け、11/21 から根雪、4/9 に解け、4/15 に一度 3cm
    asahikawa = items_of([(jst(2026, 10, 1), jst(2026, 11, 7), 0), (jst(2026, 11, 7), jst(2026, 11, 12), 10),
                          (jst(2026, 11, 12), jst(2026, 11, 21), 0), (jst(2026, 11, 21), jst(2027, 4, 9), 40),
                          (jst(2027, 4, 9), jst(2027, 4, 15), 0), (jst(2027, 4, 15), jst(2027, 4, 16), 3),
                          (jst(2027, 4, 16), jst(2027, 10, 28), 0), (jst(2027, 10, 28), jst(2027, 10, 29), 2.4),
                          (jst(2027, 10, 29), jst(2027, 11, 3), 0), (jst(2027, 11, 3), jst(2027, 11, 4), 2.5),
                          (jst(2027, 11, 4), jst(2027, 12, 1), 0)])
    assert stage(asahikawa, 2026, 11, 6) == 3, "雪の前は咲いている"
    assert stage(asahikawa, 2026, 11, 15) == 0, "冬の雪が解けても、花は戻らない"
    assert stage(asahikawa, 2027, 3, 5) == 0 and stage(asahikawa, 2027, 4, 10) == 0, "春も、雪の無い日が重なるまでは芽の前"
    assert stage(asahikawa, 2027, 4, 13) == 1, "雪が解けて 3 日で芽"
    assert stage(asahikawa, 2027, 4, 21) == 2, "春の雪（4/15）は育ちを止めるだけで、10 日でつぼみ"
    assert stage(asahikawa, 2027, 4, 29) == 2 and stage(asahikawa, 2027, 5, 1) == 3, "20 日で咲く"
    assert stage(asahikawa, 2027, 10, 30) == 3, "2.4cm では終わらない"
    assert stage(asahikawa, 2027, 11, 10) == 0, "2.5cm で終わる"
    # 雪の降らない土地は、冬も春も咲いたまま（3月1日に育ち直しにならない）
    warm = items_of([(jst(2026, 10, 1), jst(2027, 7, 1), 0)])
    assert [stage(warm, 2027, 1, 15), stage(warm, 2027, 3, 2), stage(warm, 2027, 6, 1)] == [3, 3, 3]
    # 記録が無ければ、今までどおり咲いている。記録の始まりが春の雪の下なら、芽の前から
    assert sg.flower_state([], jst(2027, 1, 1)) == {"ended": False, "grow": sg.FLOWER_BLOOM, "year": None, "at": jst(2027, 1, 1)}
    late = items_of([(jst(2027, 4, 5), jst(2027, 4, 10), 20), (jst(2027, 4, 10), jst(2027, 7, 1), 0)])
    assert stage(late, 2027, 4, 11) == 0 and stage(late, 2027, 5, 2) == 3
    # 記録の無い間は進めない（一つの記録が効くのは長くて 1 時間）
    gap = [{"t": jst(2027, 4, 1), "snow_depth_cm": 30}, {"t": jst(2027, 4, 2), "snow_depth_cm": 0}, {"t": jst(2027, 6, 1), "snow_depth_cm": 0}]
    assert sg.flower_state(gap, jst(2027, 5, 31))["grow"] == sg.FLOWER_REC_MAX == 3600

    # 庭の中の数え方（main.lua）と、数字・月が同じ
    lua = (ROOT / "garden" / "worlds" / "garden" / "main.lua").read_text(encoding="utf-8")
    i = lua.index("-- 花の季節（2026-11-13")
    block = lua[i:lua.index("local function computeSky()", i)]
    assert f"local FLOWER_COVER_CM = {sg.FLOWER_COVER_CM}" in block, "埋もれる積雪"
    assert "local FLOWER_SPROUT, FLOWER_BUD, FLOWER_BLOOM = 3 * 86400, 10 * 86400, 20 * 86400" in block and sg.FLOWER_BLOOM == 20 * 86400
    assert "local FLOWER_REC_MAX = 1 * 3600" in block and sg.FLOWER_REC_MAX == 1 * 3600
    for line in ("local year = m >= 3 and d.year or d.year - 1", "local cold = m >= 9 or m <= 2",
                 "if covered and m >= 3 and m <= 5 then s.grow = 0 end", "elseif not s.ended and not cold then"):
        assert line in block, line
    # Codex 1 巡目: 起動し直したときに花の様子が変わらないための 2 つの決まり
    # 1. 月は、区間の始まりではなく記録の時刻で見る（8/31 23:50 の積雪 3cm は、9/1 にかかっても 8 月の雪＝隠すだけ）
    assert 'os.date("!*t", math.floor(t0) + JST_OFFSET)' in block
    cross = [{"t": jst(2027, 8, 30), "snow_depth_cm": 0}, {"t": jst(2027, 8, 31, 23) + 50 * 60, "snow_depth_cm": 3},
             {"t": jst(2027, 9, 1) + 600, "snow_depth_cm": 0}]
    assert sg.flower_state(cross, jst(2027, 9, 1, 3))["ended"] is False
    # 2. 直近ぶん（1 時間 50 分）は確定させずに毎回数え直す。起動のときに渡すのもそこまでの値で、その間の記録は weather_log に入っている
    assert "local FLOWER_SETTLE = 2 * 3600 - 600\n" in block and sg.FLOWER_SETTLE == 2 * 3600 - 600
    # Codex 2 巡目: 数え直しの始まりに効いている記録（さらに FLOWER_REC_MAX だけ前にあり得る）まで、weather_log に入っていること
    # Codex 3 巡目: 花を数える時刻と、雪玉を溶かした時刻（weather_log の始まりを決める）が数秒ずれるので、10 分の余裕を取る
    assert sg.FLOWER_SETTLE + sg.FLOWER_REC_MAX + 600 <= sg.LOG_MARGIN, "数え直しに要る記録が weather_log に入っていること"
    assert "int(time.time()) - FLOWER_SETTLE" in src_of_start()
    # 絵に渡す属性と、起動のときに渡す値
    assert "FlowerStage = snowHooks.flowerStage()," in lua and '"FlowerStage", "SeasonDay", "LeafCalendar", "GrassTone", "SnowPlay"' in lua
    assert 'gardenStore:GetAsync("flowers")' in block
    src = (ROOT / "garden" / "start_garden.py").read_text(encoding="utf-8")
    assert "write_flowers(con, game" in src and "'flowers'" in src
    js = (ROOT / "garden" / "worlds" / "garden" / "renderer" / "src" / "index.js").read_text(encoding="utf-8")
    # renderer には物の名前が来ないことがあるので、名前ではなく属性で読む（名前で探して、段階が絵に届かなかった）
    assert "typeof entity.attributes?.FlowerStage === 'number'" in js
    assert "stages.includes(flowerStage)" in js

    # 柚月が読む花壇の文: 段階ごとに今の様子を書く。責める語・回数・行き止まりの文を混ぜない
    texts = re.findall(r'"(花壇（木枠の箱）。[^"\n]*)"', block)
    assert len(texts) == 7, texts
    assert "花は咲き終わって、いまは土と枯れた茎だけ。春に、また芽が出る。" in "".join(texts)
    for t in texts:
        for word in ("枯らし", "世話", "水を", "しないと", "してください", "忘れ", "制限", "注意", "分かりません", "できません"):
            assert word not in t, (word, t)
    assert "雪が積もると花は雪に隠れる" not in lua, "古い説明（雪が解ければ咲く前提）が残っている"


def test_32_rare_visits():
    """まれな訪れ（2026-11-16 カノン「年に1回しか起きないようなことが365種類必要」）: 種類ごとに別のくじで、
    行を足してもほかの予定が動かない／来る月を見る／訪れは重なってよい／熊は足あとだけで、柵の中に入らず、
    柚月のした事と結びつけない／柚月が読む文に主の名前・怖がらせる語が無い。
    くじの回数と、重なったときの動きは、本物の庭でしか確かめられない（garden/garden_inputs.md「まれに来る種類」）。"""
    import re
    lua = (ROOT / "garden" / "worlds" / "garden" / "main.lua").read_text(encoding="utf-8")
    j = lua.index("-- 庭に来る動物（姿が見える。")
    animals = lua[j:lua.index("-- 家の窓から見える庭（", j)]
    i = lua.index("-- 留守の間に来る動物の足あと")
    tracks = lua[i:lua.index("local function recordAt(t)", i)]
    step = lua[lua.index("local function stepVisitors(from, to)"):lua.index("-- 時間を進める（雪の節の流れから")]
    k = lua.index("textHooks.window = function(sky)")
    window = lua[k:lua.index("local pendingFrom = nil", k)]

    # 昼の動物: くじの種に種類の名前と日が入る（行を足しても、ほかの種類・ふだんの予定は同じ乱数のまま）
    assert 'local seed = "animals:rare:" .. row.kind .. ":" .. dayIndex' in animals and "local rr = prng(seed)" in animals
    plan = animals[animals.index("local function planFor(dayIndex)"):animals.index("local function outsidePlayer()")]
    assert plan.index("for _, row in ipairs(RARE) do") > plan.index("elseif roll < OFF_CHANCE_FED then"), "まれな訪れを、ふだんの予定より先に引いています"
    # 時間帯は、行に slots が無ければ 3 つのどれか（前と同じ番号になる）。あれば、その中から
    assert "snowHooks.inMonths(row.months, month)" in plan and "local n = row.slots and #row.slots or #LOOK_SLOTS" in plan \
        and "local i = 1 + math.floor(pick * n) % n" in plan and "LOOK_SLOTS[row.slots and row.slots[i] or i]" in plan
    # ふだんの割り振り（4 日に 1 回）には混ぜない
    kind_list = animals[animals.index("local KIND_LIST"):animals.index("local LOOK_SLOTS")]
    assert "RARE" not in kind_list
    # まれに来る種類の行: どの種類も、動きの決まり（KINDS）・絵の側の表（RARE_BIRDS）・形のファイルがそろっている
    rare = re.search(r"\n    local RARE = \{\n(.*?)\n    \}", animals, re.S)
    assert rare, "RARE の表が見つかりません"
    rows = re.findall(r'\{ kind = "(\w+)",(?: months = \{([\d, ]+)\},)? chance = ([\d.]+)(?:, slots = \{([\d, ]+)\})? \}', rare.group(1))
    assert len(rows) == len([ln for ln in rare.group(1).splitlines() if ln.strip() and not ln.strip().startswith("--")]) >= 17, \
        "RARE に、読み取れない形の行があります"
    js_all = (ROOT / "garden" / "worlds" / "garden" / "renderer" / "src" / "index.js").read_text(encoding="utf-8")
    js_rare = js_all[js_all.index("const RARE_BIRDS = {"):js_all.index("for (const name of Object.keys(RARE_BIRDS))")]
    js_beasts = js_all[js_all.index("const RARE_BEASTS = {"):js_all.index("for (const name of Object.keys(RARE_BEASTS))")]
    beast_ja = {}
    assets = ROOT / "garden" / "worlds" / "garden" / "assets" / "animals"
    seen = set()
    for kind, months, chance, slots in rows:
        assert kind not in seen, f"{kind} が 2 行あります（同じ種のくじを 2 回引くことになる）"
        seen.add(kind)
        assert 0 < float(chance) <= 0.2, (kind, chance)
        ms = [int(x) for x in months.replace(" ", "").split(",")] if months else []
        assert all(1 <= m <= 12 for m in ms) and len(set(ms)) == len(ms), (kind, ms)
        sl = [int(x) for x in slots.replace(" ", "").split(",")] if slots else []
        assert all(1 <= x <= 3 for x in sl) and len(set(sl)) == len(sl), (kind, sl)
        # まれに来る動物（2026-11-17）: 前からいる動物の型を借りる。決まり・絵の側の表（RARE_BEASTS）・姿勢ごとの形がそろっている
        beast = re.search(r'KINDS\.' + kind + r' = \{ prefix = "(\w+_)", group = "(squirrel|fox|frog)", ja = "([^"]+)", full = "([^"]+)", count = 1,', animals)
        if beast:
            prefix, group, ja, full = beast.groups()
            beast_ja[kind] = (group, ja)
            row_js = re.search(r"\n  " + kind + r": \{ color: 0x[0-9a-f]{6}, poses: \{([^}]+)\} \},", js_beasts)
            assert row_js, f"renderer の RARE_BEASTS に {kind} がありません"
            poses = dict(re.findall(r"(\w+): '(\w+)'", row_js.group(1)))
            need = {"squirrel": {"sit", "run", "cling"}, "fox": {"run", "sit"}, "frog": {"sit"}}[group]
            assert set(poses) == need, f"{kind} の姿勢が、借りる型（{group}）の姿勢とそろっていません: {sorted(poses)}"
            if assets.is_dir():
                for f in set(poses.values()):
                    assert (assets / f"{f}.glb").is_file(), f"形のファイル assets/animals/{f}.glb がありません"
            # 道具の側（programs/garden/_look.py）が、この名前の頭を動物として見分ける（見分けないと「無くなりました」と書く）
            look_src = (ROOT / "programs" / "garden" / "_look.py").read_text(encoding="utf-8")
            animal_re = re.search(r'_ANIMAL = re\.compile\(r"\^\(([\w|]+)\)_', look_src).group(1).split("|")
            assert prefix[:-1] in animal_re, f"_look.py の _ANIMAL に {prefix[:-1]} がありません"
            assert len(ja) <= 10 and not re.search(r"[ァ-ヶ]{5,}", ja), (kind, ja)
            for word in ("まれ", "珍し", "めったに", "初めて", "貴重", "幸運", "運がいい"):
                assert word not in ja + full, (kind, word)
            continue
        defs = re.findall(r'KINDS\.' + kind + r' = rareBird\("([^"]+)", "([^"]+)", (\d), ([\d.]+), (1|nil)\)', animals)
        assert len(defs) == 1, f"{kind} の動きの決まり（KINDS.{kind} = rareBird(…)）がありません"
        ja, full, count, h, _eat = defs[0]
        assert re.search(r"\n  " + kind + r": \[0x[0-9a-f]{6}, 0x[0-9a-f]{6}\],", js_rare), f"renderer の RARE_BIRDS に {kind} がありません"
        if assets.is_dir():   # 形は git に載せていない（母艦にだけある）
            assert (assets / f"{kind}.glb").is_file(), f"形のファイル assets/animals/{kind}.glb がありません"
        # 窓の呼び名は短く、名前を書かない（遠いので色や形だけ）。見回したときの文は「名前。どんな鳥」の形
        assert len(ja) <= 10 and ja.endswith("鳥") and not re.search(r"[ァ-ヶ]{3,}", ja), (kind, ja)
        assert re.match(r"[ァ-ヶー]+。.+鳥$", full) and 1 <= int(count) <= 3 and 0.5 <= float(h) <= 1.4, (kind, full, count, h)
        for word in ("まれ", "珍し", "めったに", "初めて", "貴重", "幸運", "運がいい"):   # まれだと知らせない（先に知らせない・数えさせない）
            assert word not in ja + full, (kind, word)
    # 窓の文の長さ（2026-12-21 から、見える物は数で切らずに全部書く。限りは窓の道具の側の GARDEN_WINDOW_MAX_CHARS で、
    # 超えたら文の切れ目で切る）: 動物が 5 種類来ていて、ほかの物の文も長い順に 15 個そろった日でも、限りに収まる
    names = [ja for _k, _m, _c, _s in rows for ja in re.findall(r'KINDS\.' + _k + r' = rareBird\("([^"]+)"', animals)] + ["白い小鳥", "頭の黒い小鳥", "スズメ"]
    # リスの型・キツネの型・池の型の文は、呼び名をつないで作る（kindWindow）。型ごとの、いちばん長い言い方で数える
    shapes = {"squirrel": ("餌台では{}がひまわりの種を食べている。", '"がひまわりの種を食べている"'),
              "fox": ("柵のすぐ外には{}が座っている。", '"が座っている"'),
              "frog": ("池の睡蓮の葉の上には{}がいる。", '"池の睡蓮の葉の上"')}
    kw = animals[animals.index("local function kindWindow(list)"):animals.index("snowHooks.animalWindow = function()")]
    for group, (shape, piece) in shapes.items():
        assert piece in kw, f"窓の文の形が変わっています（{shape}）。この見積もりも直すこと"
    beast_names = list(beast_ja.values()) + [("squirrel", "リス"), ("fox", "キツネ")]
    assert len(beast_ja) >= 5, beast_ja
    longest_animal = max([len(f"庭にはほかにも{ja}の小さな群れが来ている。") for ja in names]
                         + [len(shapes[g][0].format(ja)) for g, ja in beast_names])
    section = lua[lua.index("-- 家の窓から見える庭（"):lua.index("local pendingFrom = nil")]
    pairs = re.findall(r'F\(\d, "[a-z]+", "([^"]*)", "([^"]*)"', section)
    assert len(pairs) >= 15, pairs
    # 庭の木の文（textHooks.treeWindow の C(組, 言い切り, つなぐ形)）も、一つずつの言い分けとして数える
    pairs += [("", b) for b in re.findall(r'\bC\(\d, "([^"]*)"', section)]
    pairs += [("もう一本の木" + p, b) for p, b in re.findall(r'\bC\(\d, W\("([^"]*)"\) \.\. "([^"]*)"', section)]
    others = sorted((len(t) + len(b) + 1 for t, b in pairs), reverse=True)
    la_main = (ROOT / "programs" / "life_action" / "main.py").read_text(encoding="utf-8")
    limit = int(re.search(r"GARDEN_WINDOW_MAX_CHARS = (\d+)", la_main).group(1))
    assert limit == 2000, limit
    # 2026-12-22 から、置いたままの物・遠くの景色・背景の雪も書く。置いたままの物の並びは、全部の種類が庭・野原・ベンチの 3 か所に
    # そろった場合で数える（呼び名＋「がたくさん」＋「、」。2026-12-22 から 4 つ以上は「たくさん」などのおおよそ）。
    # ほかの文は長い順に 25 個（2026-12-22 の計算で 1014 字）。
    # 2026-12-22 カノン: 限りは 2000 字（異常な長さの出力を止めるためだけ。ふつうの景色で文が欠けないように）
    things = lua[lua.index("textHooks.THING_JA = {"):lua.index("textHooks.BLOCK_COLOR_JA")]
    thing_names = re.findall(r'\{ "([^"]+)"', things)
    assert len(thing_names) >= 14, thing_names
    one_place = sum(len(n) + 6 for n in thing_names) + len("柵の外の野原にはある。")
    worst = longest_animal * 5 + sum(others[:25]) + one_place * 3
    assert worst <= limit - 500, f"窓の文がとても長いとき {worst} 字（限りは {limit} 字）"
    # 数で切る作り（3 つまで）に戻していない
    assert "math.min(3, #" not in section and "math.min(3, #kinds)" not in animals, "窓の文を数で切る作りに戻っています"
    # 4 日に 1 回の 4 種類（今までの予定）を、まれな種類の表に入れていない
    assert not seen & {"squirrel", "shimaenaga", "shijukara", "fox", "suzume"}, seen
    # 訪れは重なってよい: 始めた訪れは表で持つ（一つの変数に戻さない）。雨の間は始めない・来ている動物は帰す
    assert "spawnedSeed" not in lua and "spawned[v.seed] == nil and (not v.fed or fedNow) then" in animals
    stepfn = animals[animals.index("snowHooks.animalStep = function(now)"):animals.index("local function windowName(def)")]
    assert stepfn.index("local wet = wetNow()") < stepfn.index("come(v.kind, v.t1, v.seed)") and "spawned[v.seed] = v.t1" in stepfn
    # 雨の間だけ来る種類（カエル）: 決まりに wet がある。ウサギとシカは柵を越えない
    assert re.search(r"KINDS\.amagaeru = \{[^}]*wet = true \}", animals), "アマガエルが、雨の間だけ来る種類になっていません"
    assert beast_ja.get("yukiusagi", ("", ""))[0] == "fox" and re.search(r"KINDS\.yukiusagi = \{[^}]*stayOut = true", animals)
    assert re.search(r"KINDS\.ezoshika = \{[^}]*stayOut = true, stands = true", animals), "シカが、柵を越える・座る作りになっています"
    # カエルが乗る睡蓮の葉（2026-11-17 カノン「蓮の葉の上に乗るといかにもな感じになって風情がある」）:
    # 葉の場所は、台本が池の属性 Pads で決めて、絵の側もカエルも同じ属性を読む（別々に決めると、カエルが葉の無い水の上に座る）
    pond = re.search(r'placeStatic\("Pond", Vector3\.new\(([\d.]+), [\d.]+, ([\d.]+)\),[^\n]*\n\s*:SetAttribute\("Pads", "([^"]+)"\)', lua)
    assert pond, "池の属性 Pads が見つかりません"
    rx, rz = float(pond.group(1)) / 2, float(pond.group(2)) / 2
    pad_list = [tuple(float(v) for v in one.split(",")) for one in pond.group(3).split(";")]
    assert len(pad_list) >= 3, pad_list
    for i, (x, z) in enumerate(pad_list):
        # 葉（半径 0.45）が、ふちの石にかからない内側にある／ほかの葉と重ならない
        assert (x / (rx - 0.9)) ** 2 + (z / (rz - 0.9)) ** 2 <= 1.0, f"睡蓮の葉 {i + 1} が池のふちに近すぎます: {(x, z)}"
        for x2, z2 in pad_list[i + 1:]:
            assert ((x - x2) ** 2 + (z - z2) ** 2) ** 0.5 >= 0.9 + 0.35, f"睡蓮の葉が重なっています: {(x, z)} {(x2, z2)}"
        # カエルが跳び込む先（葉の隣。真ん中の側へ 0.95、葉が真ん中に近ければ横へ）が、池の中で、ほかの葉の下にならない
        n = (x * x + z * z) ** 0.5
        wx, wz = (x - x / n * 0.95, z - z / n * 0.95) if n > 1.2 else (x + 0.95, z)
        assert (wx / (rx - 0.6)) ** 2 + (wz / (rz - 0.6)) ** 2 <= 1.0, f"睡蓮の葉 {i + 1} の隣の水が池の外です"
        for j, (x2, z2) in enumerate(pad_list):
            if j != i:
                assert ((wx - x2) ** 2 + (wz - z2) ** 2) ** 0.5 >= 0.45 + 0.3, f"睡蓮の葉 {i + 1} の隣の水が、葉 {j + 1} の下になります"
    assert 'p:GetAttribute("Pads")' in animals and "entity.attributes?.Pads" in js_all and "String(padsAttr || '').matchAll(" in js_all
    assert "len > 1.2" in animals and "lx - lx / len * 0.95" in animals, "葉の隣の水の決め方が変わっています（上の見積もりも直すこと）"
    # Codex 1 巡目（睡蓮の葉）: 数字として読めない組は、台本も絵も捨てる（残すと、カエルの節が落ちる）／
    # 属性の無い池では、葉の向きの乱数を、置くたびに引く（まとめて引くと、葉の並びが前と変わる）
    assert "if nx and nz then table.insert(list, { nx, nz }) end" in animals
    assert "if (Number.isFinite(x) && Number.isFinite(z)) pads.push([x, z, null])" in js_all
    assert "pads.push([x, z, rand() * Math.PI * 2])" in js_all, "属性の無い池の葉の並びが、前と変わる作りになっています"
    # 台本が渡す数字は、変更の前に絵の側が池の名前から出していた並びと同じ（池の見た目を変えない）。同じ決め方を写して確かめる
    def _seeded(text):
        h = 2166136261
        for ch in text:
            h = ((h ^ ord(ch)) * 16777619) & 0xFFFFFFFF
        state = [h]

        def imul(a, b):
            return (a * b) & 0xFFFFFFFF

        def rnd():
            state[0] = (state[0] + 0x6D2B79F5) & 0xFFFFFFFF
            t = state[0]
            t = imul(t ^ (t >> 15), t | 1)
            t ^= (t + imul(t ^ (t >> 7), t | 61)) & 0xFFFFFFFF
            return ((t ^ (t >> 14)) & 0xFFFFFFFF) / 4294967296
        return rnd
    rnd = _seeded("Pond")
    for _ in range(22):
        rnd(), rnd()
    old = []
    tries = 0
    while len(old) < 4 and tries < 200:
        tries += 1
        x, z = (rnd() * 2 - 1) * (rx - 1.0), (rnd() * 2 - 1) * (rz - 1.0)
        if (x / (rx - 0.9)) ** 2 + (z / (rz - 0.9)) ** 2 > 1:
            continue
        if any(((px - x) ** 2 + (pz - z) ** 2) ** 0.5 < 0.45 * 2 + 0.35 for px, pz in old):
            continue
        old.append((x, z))
        rnd()
    assert len(old) == len(pad_list) and all(abs(a - b) < 0.011 for o, n in zip(old, pad_list) for a, b in zip(o, n)), (old, pad_list)
    assert "if count() > 0 then\n            if wetNow()" not in stepfn, "動物がいる間は次の訪れを始めない作りに戻っています"
    # 窓の文: 種類ごとに作って続ける
    assert "local function kindWindow(list)" in animals and "kindWindow(byKind[k])" in animals

    # 足あと: 月の条件は、くじを引いたあとで見る（月に関わらず、同じ数だけ引く）
    assert step.index("local at = dayStart") < step.index("snowHooks.inMonths(v.months") and "comes = false" in step
    # 熊: 足あとだけ（昼に姿を見せる動物の表には無い）・冬ごもりの前と明けの月だけ
    assert '{ id = "bear", p = 0.012, h0 = 0.5, h1 = 4.0, months = { 3, 4, 11, 12 } }' in tracks
    assert "bear" not in animals, "熊が、姿の見える動物の節に入っています"
    bear = tracks[tracks.index('elseif id == "bear" then'):]
    bear = bear[:bear.index("return nil")]
    # 柵の中は通らない・柚月が置いた物（餌台・種・雪だるま・実）に寄らない
    assert "table.insert(boxes, { x0 = -23.5, x1 = 23.5, z0 = -27.5, z1 = 10.6 })" in bear
    # Codex 1 巡目: できた道を、もう一度ぜんぶの箱に当てて確かめてから使う（回り道の角が柵の箱の中に入ると、次の区間が柵の中を通る）
    assert "local function clear(pts)" in bear and "if clear(pts) and math.abs(last[1] - e[1]) < 0.05" in bear, "熊の道を、確かめずに使う作りに戻っています"
    assert "segHitsBox(b, pts[i][1], pts[i][2], pts[i + 1][1], pts[i + 1][2])" in bear and "return routed(" not in bear
    # 熊の節に書いてある文（跡の形・通った所）は、ぜんぶ見る（「大きな」の無い文も）
    for x in re.findall(r'"([^"\n]*)"', bear):
        for word in ("熊", "クマ", "ヒグマ", "危", "怖", "注意", "気をつけ", "襲", "逃げ", "近づ", "せい", "種", "餌", "荒ら", "壊"):
            assert word not in x, (word, x)
    for word in ("feeder", "snowmanBase", "fallenYuzu", "partsWithRole", "findWorkspaceChild"):
        assert word not in bear, word
    # 柚月が読む文: 主の名前・怖がらせる語・柚月のせいに読める語が無い
    shapes = lua[lua.index("local SHAPE_JA = {"):lua.index("local function pointsText(pts)")]
    said = [x for x in re.findall(r'"([^"\n]*[。][^"\n]*)"', shapes + tracks) if "大きな" in x] \
        + re.findall(r'"([^"\n]*大きな[^"\n]*)"', window)
    assert len(said) >= 2 and any("五つ並んでいる" in x for x in said), said
    for x in said:
        for word in ("熊", "クマ", "ヒグマ", "危", "怖", "注意", "気をつけ", "襲", "逃げ", "近づか", "出ないで", "せい", "種", "餌"):
            assert word not in x, (word, x)
    assert 'add(F(2, "field", "柵の向こうの野原の雪には", "大きな足あとが続いている"' in window

    # 絵: 跡の形がある
    js = (ROOT / "garden" / "worlds" / "garden" / "renderer" / "src" / "index.js").read_text(encoding="utf-8")
    assert re.search(r"\n +bear: \{\s+stride:", js), "renderer に熊の跡の形がありません"

    # 柚月への説明に、まれな訪れ・大きな足あとのことを書いていない（先に知らせない）
    for name in ("ja.json", "en.json"):
        f = APP / "_lang" / name
        if f.exists():
            text = f.read_text(encoding="utf-8")
            for word in ("まれ", "大きな足あと", "熊", "クマ", "ヒグマ", "bear", "rare"):
                assert word not in text, (name, word)


def test_32b_resident_sparrows_and_familiar_per_kind():
    """いつもいるスズメ（2026-12-19 カノン「スズメくらいは常に居てもいいんだよな」）と、種類ごとの慣れ
    （カノン「鳥ごとに数値を持てばいいと思う」）。
    - スズメは昼の間いつもいる（夜・雨の間は帰す）。RARE の表には無い。餌台・ひまわりの頭の種は食べない。
    - 窓の文では、ほかの動物の文に混ぜず、いちばん終わりに足す（いつもいるので、ほかに見える物を先に）。
    - 慣れ（familiar）は種類ごと。型ごとの数だった頃の保存は、ふだん来る種類へ引き継ぐ。前の台本に戻しても読めるよう、型ごとの数も書く。
    動き（来る・帰る・寄ってくる）は試しの庭で確かめる（garden/garden_inputs.md「いつもいるスズメ」）。"""
    import re
    lua = (ROOT / "garden" / "worlds" / "garden" / "main.lua").read_text(encoding="utf-8")
    j = lua.index("-- 庭に来る動物（姿が見える。")
    animals = lua[j:lua.index("-- 家の窓から見える庭（", j)]
    k = lua.index("textHooks.window = function(sky)")
    window = lua[k:lua.index("local pendingFrom = nil", k)]

    # スズメ: まれな訪れの表に無い・食べない
    rare = re.search(r"\n    local RARE = \{\n(.*?)\n    \}", animals, re.S).group(1)
    assert '"suzume"' not in rare
    assert re.search(r'KINDS\.suzume = rareBird\("[^"]+", "[^"]+", \d, [\d.]+, nil\)', animals), "スズメが種を食べる作りになっています"
    # 昼の間だけ: 太陽の高さで見る。夜は帰す。前のスズメが帰り終えるまでは、次を呼ばない
    res = animals[animals.index("snowHooks.residentStep = function(now, wet)"):animals.index("snowHooks.animalFace = function")]
    assert "local up = not wet and KINDS[RESIDENT_KIND] ~= nil and skyBodies(now) > RESIDENT_SUN" in res
    assert "if not up and not a.leaving then" in res and "if not up or any then return end" in res
    assert "spawn(RESIDENT_KIND, math.huge, seed, i)" in res and "a.resident = true" in res
    assert re.search(r"local RESIDENT_SUN = -\d+\n", animals), "日の出・日の入りの見方が変わっています"
    assert "local n = 2 + math.floor(r() * 4) % 4" in res
    # 雨の間に帰したあとで呼ぶ（雨の間は呼ばない）
    stepfn = animals[animals.index("snowHooks.animalStep = function(now)"):animals.index("local function windowName(def)")]
    assert stepfn.index("if not a.def.wet then leave(a, hrpNow ~= nil) end") < stepfn.index("snowHooks.residentStep(now, wet)")
    # 窓: 2026-12-21 から、ほかの動物と同じ並び（特別扱いをやめた）。窓では「スズメ」と名前で書く
    aw = animals[animals.index("snowHooks.animalWindow = function()"):]
    assert "not a.resident" not in aw and "residentWindow" not in lua, "スズメを窓の文の終わりへ回す作りに戻っています"
    assert 'KINDS.suzume.windowJa = "スズメ"' in animals and "return def.windowJa or def.ja" in animals
    assert "said < 3" not in window

    # 慣れは種類ごと: 型の名前で数を引く所が残っていない
    for old in ("familiar[g]", "familiar.fox", "familiar.bird", "familiar.frog", "familiar.squirrel", "metDay[g]", "metDay.fox", "metDay.frog"):
        assert old not in animals, old
    assert animals.count("meet(a.kind)") == 3, "会った日の数え方が、種類ごとでない所があります"
    assert "local fam = familiar[a.kind] or 0" in animals
    # 保存: 種類ごとの数（kinds）と、前の台本向けの型ごとの数。読み戻しは、kinds が無ければ型ごとの数から引き継ぐ
    ex = animals[animals.index("objectsExtra.animals = {"):animals.index("local function meet(kind)")]
    assert "return { met = gMet, day = gDay, kinds = { met = met, day = day } }" in ex
    assert 'if type(v.kinds) == "table" and type(v.kinds.met) == "table" then' in ex and "for g, list in pairs(FROM_GROUP) do" in ex
    # 前の台本向けの型ごとの数は、引き継ぎ先の種類の数だけから取る（スズメやまれな種類の数を、シマエナガへ渡さない。Codex 1 巡目）
    assert "for _, k in ipairs(FROM_GROUP[g] or {}) do" in ex and "KINDS[k].group" not in ex
    # 引き継ぎ先が 2 種類（シマエナガ・シジュウカラ）なので、いちばん小さい数を書く（大きい数だと、往復で会っていない方が近くまで来る。Codex 2 巡目）
    assert "if first or n < gMet[g] or (n == gMet[g] and d > gDay[g]) then gMet[g], gDay[g] = n, d end" in ex
    # 読める数が 1 つも無い kinds なら、型ごとの数から引き継ぐ
    assert "if got then" in ex
    from_group = re.search(r"local FROM_GROUP = \{([^\n]+)\}\n", animals).group(1)
    assert '"shimaenaga", "shijukara"' in from_group and "amagaeru" in from_group
    for kind in re.findall(r'"(\w+)"', from_group):
        assert re.search(r"\b" + kind + r" = \{ prefix|KINDS\." + kind + r" = ", animals), f"引き継ぎ先 {kind} が KINDS にありません"


def test_33_photo():
    """写真を撮る（2026-11-17 カノン「動物の写真を撮るというコマンドがあるといいのでは」）:
    並びは最初の Photo までを送り、寄せた絵を workspace/garden/photos/ に残して返す。残りの手は remaining。
    寄せ方・向き・絵の写り方は、本物の庭でしか確かめられない（garden/garden_inputs.md）。"""
    import re
    photos = WS / "garden" / "photos"
    views_before = sorted(p.name for p in (WS / "garden" / "views").glob("*")) if (WS / "garden" / "views").is_dir() else []
    G.inputs.clear()
    G.image_zooms.clear()
    r = run({"command": "act", "actions": [{"do": "MoveTo", "position": [3, 0, -5]}, {"do": "photo", "name": "Bench_1"},
                                           {"do": "Jump"}]})
    assert r["status"] == "ok", r
    txt = text_of(r)
    # 送ったのは Photo まで（名前の大文字小文字もそろえる）。撮ったあとに PhotoEnd を送って、寄せた絵を戻す
    sent = [b for b in G.inputs if b.get("type") == "Actions"]
    assert len(sent) == 1 and [s["do"] for s in sent[0]["data"]["actions"]] == ["MoveTo", "Photo"], sent
    assert [b.get("type") for b in G.inputs][-1] == "PhotoEnd", G.inputs
    assert G.image_zooms == [4.0], f"寄せた絵のまま撮れていません: {G.image_zooms}"
    assert "PhotoZoom" not in G.attrs, "撮ったあとに、寄せた絵を戻していません"
    # 写真は photos に新しいファイルとして残る（景色の絵 views には足さない）。名前に、撮った物の名前が入る
    assert r["image"].startswith("garden/photos/") and (WS / r["image"]).is_file(), r
    assert re.fullmatch(r"garden/photos/\d{8}-\d{6}_Bench_1\.jpg", r["image"]), r["image"]
    views_after = sorted(p.name for p in (WS / "garden" / "views").glob("*")) if (WS / "garden" / "views").is_dir() else []
    assert views_after == views_before
    assert "Bench_1 の写真を撮りました。" in txt and "写真: garden/photos/" in txt, txt
    assert "Bench_1" in r.get("image_question", ""), r
    # 残りの手は remaining に入って返る（行き止まりにしない）
    assert r["data"]["remaining"] == [{"do": "Jump"}] and "残りの 1 手" in txt and "garden_act" in txt, r
    # 覚え書き（album.md）に 1 行足される
    album = (photos / "album.md").read_text(encoding="utf-8")
    assert album.count("\n") == 1 and "Bench_1" in album and r["image"].split("/")[-1] in album, album

    # 同じ秒に同じ物をもう一度撮っても、前の写真を書き換えない
    first = (WS / r["image"]).read_bytes()
    r2 = run({"command": "act", "actions": [{"do": "Photo", "name": "Bench_1"}]})
    assert r2["image"] != r["image"] and (WS / r["image"]).read_bytes() == first, (r["image"], r2["image"])
    assert "remaining" not in (r2.get("data") or {}) and "残りの" not in text_of(r2), r2

    # 絵が撮れなかったとき: 柚月のせいにしない・カノンへ回す・次の手を書く。寄せた絵は戻す
    G.inputs.clear()
    G.image_fail = True
    try:
        r3 = run({"command": "act", "actions": [{"do": "Photo", "name": "Bench_1"}]})
    finally:
        G.image_fail = False
    t3 = text_of(r3)
    assert r3["status"] == "ok" and "image" not in r3, r3
    assert "あなたのせいではない" in t3 and "伝えておきますね" in t3 and "もう一度 Photo" in t3, t3
    assert "写真を撮りました" not in t3, "絵を残せなかったのに「撮りました」と言っています（Codex 1 巡目）"
    assert [b.get("type") for b in G.inputs][-1] == "PhotoEnd" and "PhotoZoom" not in G.attrs, G.inputs

    # 撮るあいだに、その物が庭からいなくなったとき（動物が帰った）: いない景色を「その物の写真」として残さない（Codex 1 巡目）
    G.ents.append({"id": 9902, "name": "Squirrel_1", "position": [-10.0, 0.8, -13.0], "size": [1.0, 1.5, 1.0],
                   "attributes": {"RenderRole": "Animal", "Kind": "squirrel", "Description": "エゾリス。芝生を駆けている。"}})
    G.inputs.clear()
    kept = sorted(q.name for q in photos.glob("*"))
    G.vanish_on_image = "Squirrel_1"
    try:
        r5 = run({"command": "act", "actions": [{"do": "Photo", "name": "Squirrel_1"}, {"do": "Jump"}]})
    finally:
        G.vanish_on_image = None
        G.ents[:] = [e for e in G.ents if e.get("id") != 9902]
    t5 = text_of(r5)
    assert r5["status"] == "ok" and "image" not in r5 and sorted(q.name for q in photos.glob("*")) == kept, r5
    assert "いなくなった" in t5 and "あなたのせいではありません" in t5 and "また Photo で撮れます" in t5, t5
    assert "写真を撮りました" not in t5 and "写真を見せるために" not in t5 and r5["data"]["remaining"] == [{"do": "Jump"}], r5
    assert [b.get("type") for b in G.inputs][-1] == "PhotoEnd"

    # 並びが時間内に終わらなかったとき: Photo のあとに置いてあった手は送っていないので、黙って捨てずに remaining で返す（Codex 1 巡目）
    r6 = run({"command": "act", "actions": [{"do": "Wait", "seconds": 60}, {"do": "Photo", "name": "Bench_1"}, {"do": "Jump"}]},
             env=dict(ENV, CG_GARDEN_WAIT_SEC="1.5"))
    with G.lock:
        G.attrs["ActionsRunning"] = False
    assert r6["status"] == "ok" and "まだ続いています" in text_of(r6) and "image" not in r6, r6
    assert r6["data"]["remaining"] == [{"do": "Jump"}] and "まだ行っていません" in text_of(r6), r6

    # 名前の物がいないとき（動物が帰ったあとなど）: 絵は撮らない。残りの手も、まとめて remaining に入る
    G.inputs.clear()
    G.image_zooms.clear()
    r4 = run({"command": "act", "actions": [{"do": "Photo", "name": "Nope"}, {"do": "Jump"}]})
    assert r4["status"] == "ok" and "image" not in r4 and G.image_zooms == [], r4
    assert r4["data"]["remaining"][-1] == {"do": "Jump"} and "見つかりませんでした" in text_of(r4), r4
    assert "写真を見せるために" not in text_of(r4) and "まだ行っていません" in text_of(r4), "撮っていないのに「写真を見せるために」と言っています"
    assert "PhotoEnd" not in [b.get("type") for b in G.inputs]

    # 庭の側（台本と絵）: Photo は物を動かさない／寄せた絵は、Photo のほかの行動で戻る／絵の側が PhotoZoom を読む
    lua = (ROOT / "garden" / "worlds" / "garden" / "main.lua").read_text(encoding="utf-8")
    k = lua.index("snowHooks.photo = function(player, inputData)")
    fn = lua[k:lua.index("-- garden_lab: 撮影の見え方を変える。", k)]
    for word in (".Position =", ":Destroy()", "pickupBlock", "placeBlock", "Anchored"):
        assert word not in fn, f"Photo が庭の物に触っています: {word}"
    assert "zoom = math.max(1, math.min(16, zoom))" in lua
    # 成功の結果には、物の名前を入れない（名前に Failed・Started が入っていても、並べた手が取り違えないように）。名前は属性で渡す
    assert 'setResult(player, "Photographed")' in fn and 'player:SetAttribute("PhotoName", part.Name)' in fn, "結果に物の名前を入れる作りに戻っています"
    assert '"Photographed:" ..' not in lua
    # ほぼ真上の物は、絵に入らないので、撮らずに伝える
    assert 'setResult(player, "PhotoFailed:TooSteep:" .. part.Name)' in fn, "ほぼ真上の物を断る所が無くなっています"
    # 時間で戻るときも、写真のために傾けた目線を水平に戻す（写真を撮っていないときの目線には触らない）
    c = lua.index("snowHooks.photoClear = function(player)")
    clearfn = lua[c:lua.index("snowHooks.photoAimAt = function(player, hrp, part)", c)]
    assert 'if hrp and (was or hrp:GetAttribute("PhotoZoom") ~= nil) then' in clearfn and 'hrp:SetAttribute("LookPitch", 0)' in clearfn, clearfn
    assert 'if inputType ~= "Photo" then\n            snowHooks.photoClear(player)' in lua, "寄せた絵を、ほかの行動で戻す所が無くなっています"
    # 撮り終えるまで、撮る物を追い続ける（歩いている・飛んでいる動物が、絵からずれないように）。戻すときに、追うのもやめる
    assert "snowHooks.photoAim[player] = part" in fn and "for player, part in pairs(snowHooks.photoAim) do" in fn, "撮る物を追い続ける所が無くなっています"
    assert "snowHooks.photoAim[player] = nil\n    local hrp = getHumanoidRootPart(player)" in lua, "寄せた絵を戻すときに、追うのをやめていません"
    assert "task.delay(45, function()" in fn, "PhotoEnd が届かなかったときに、時間で戻す所が無くなっています"
    assert "if flat < 0.3 or heldBlocksByPlayer[player] == part then" in fn, "手に持っている物を撮ろうとしたときの断り方が無くなっています"
    # じっとしている動物はこちらを向く。向きを変えるだけで、していること・場所は変えない
    k = lua.index("snowHooks.animalFace = function(part, x, z)")
    facefn = lua[k:lua.index("snowHooks.animalStep = function(now)", k)]
    assert 'if not a or a.leaving or a.path ~= nil or a.flight ~= nil or a.mode == "table" or a.mode == "tree" then return end' in facefn
    for word in ("a.x =", "a.z =", 'a.mode = "', "settle(", "notice(", "runAlong(", "flyTo("):
        assert word not in facefn, f"写真のために、動物の場所やしていることを変えています: {word}"
    js = (ROOT / "garden" / "worlds" / "garden" / "renderer" / "src" / "index.js").read_text(encoding="utf-8")
    assert "root?.attributes?.PhotoZoom" in js, "絵の側が PhotoZoom を読んでいません"
    # 柚月が読む文（Photo の結果）に、柚月のせいに読める語・回数・急がせる語が無い。うまくいかなかった文は、次の手まで書いてある
    i = lua.index('if head == "Photographed" then')
    texts = lua[i:lua.index('if head == "WaitStarted" then', i)]
    said = re.findall(r'"([^"\n]*[。][^"\n]*)"', texts)
    ja = json.loads((APP / "_lang" / "ja.json").read_text(encoding="utf-8"))
    said += [v for key, v in ja.items() if key.startswith("gd_photo")]
    assert len(said) >= 6, said
    for x in said:
        for w in ("せい で", "間違", "不正", "忘れ", "何回", "回数", "制限", "上限", "早く", "今のうち", "控え", "注意", "だめ", "いけません"):
            assert w not in x, (w, x)
    # うまくいかなかった 3 つの文は、どれも次の手で終わる（名前の指し方 HOW_TO_NAME・「…送ってみてください」）
    assert texts.count("HOW_TO_NAME") == 1 and texts.count("送ってみてください。") == 3, texts
    for key in ("gd_photo_failed", "gd_photo_failed_unlogged", "gd_photo_gone"):
        assert "撮れます" in ja[key] and "あなたのせいでは" in ja[key], key
    assert "garden_act" in ja["gd_photo_rest"] and "garden_act" in ja["gd_photo_rest_unshot"]
    # 前の写真を書き換えない: 「無ければ作る」で開く
    src = (APP / "main.py").read_text(encoding="utf-8")
    assert 'open(os.path.join(_photos_dir(), stem + ext), "xb")' in src, "写真を、上書きできる開き方で書いています"
    # 説明と例（本番の庭に反映されてから入れた。2026-11-17 19:08 の起動し直しのあと）
    h = run({"command": "help"})
    assert '{"do": "Photo", "name": "Pond"}' in h["data"]["help"] and "garden/photos" in h["data"]["help"], h["data"]["help"]
    assert h["data"]["examples"]["写真を撮る"] == {"garden_act": {"actions": [{"do": "Photo", "name": "Pond"}]}}


def test_34_yuzu_blossom():
    """柚子の花（2026-11-22 カノン「花を足す」）: 5月8日〜17日 つぼみ・5月18日〜31日 花。木の属性 Blossom に載り、
    木の説明と家の窓の文に、付いている間だけ出る。花の時期は、柚月への説明に先には書かない。
    木を名前で見る・撮るときは、幹ではなく茂みを見る（幹の根もとが写っていた）。
    暦どおりに切り替わること・絵は、本物の庭でしか確かめられない（garden/garden_inputs.md「柚子の実と芽」）。"""
    import re
    sys.path.insert(0, str(APP))
    import _look as L
    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8")
    doc = (ROOT / "garden" / "garden_inputs.md").read_text(encoding="utf-8")
    # 暦: 台本の数字と、決まりの文書の日付が同じ
    stage = lua[lua.index("fruitHooks.blossomStage = function()"):lua.index("local function ripeColor(r)")]
    assert "d.month ~= 5 or d.day < 8" in stage and "d.day < 18 and 1 or 2" in stage, "柚子の花の暦が変わっています（文書も直すこと）"
    assert "5月8日〜17日 つぼみ・5月18日〜31日 白い花" in doc
    # 6月1日からは青い実（花のあとに実）。実の暦は今までどおり
    assert "if m >= 3 and m <= 5 then\n        return 0, 0" in lua.replace("\r\n", "\n")
    # 属性は消せないので、花の無い間は 0 を書く。育つ途中の芽・苗・若木には付けない
    assert 'tree:SetAttribute("Blossom", stage)' in lua and 's:GetAttribute("SproutStage") == "tree" and stage or 0' in lua
    # 柚月が読む文: 木の説明の 2 つと、窓の文。責める語・急がせる語・持っていない感覚（香り）を書かない
    said = re.findall(r'\[\d\] = "([^"]+)"', lua[lua.index("local BLOSSOM_JA"):lua.index("local function describe(part)")])
    assert said == ["いまは、白いつぼみが付いている。", "いまは、白い花が咲いている。"], said
    window = lua[lua.index("textHooks.window = function(sky)"):lua.index("local pendingFrom = nil")]
    things = lua[lua.index("textHooks.thingsWindow = function(sky, feederTaken, facts)"):lua.index("textHooks.window = function(sky)")]
    assert 'table.insert(out, F(4, "yuzu", "柚子の木には", "白い花が咲いている"' in things
    # 窓は暦を引き直さず、木に載っている値（説明・絵と同じ出どころ）を見る。夜と、昼か夜か分からないときは書かない（Codex 1 巡目）
    assert 'local b = tonumber(tree:GetAttribute("Blossom")) or 0' in things
    at = window.index("addAll(textHooks.thingsWindow(sky, feederTaken, facts))")
    assert window.rindex("    if seen then", 0, at) > window.index('local seen = sky and sky.DayPhase ~= nil and sky.DayPhase ~= "night"'), \
        "窓の花の文が、つぼみの間や夜にも出る作りになっています"
    shown = lua[lua.index("fruitHooks.blossomShown = function()"):lua.index("local function ripeColor(r)")]
    assert shown.count(':GetAttribute("Blossom") == 2') == 2 and "blossomStage" not in shown, "窓の花の文が、木に載っている値を見ていません"
    for x in said + ["柚子の木には白い花が咲いている。"]:
        for w in ("香", "匂", "におい", "今のうち", "早く", "もうすぐ", "あと", "ください", "ましょう", "見逃", "まれ", "珍し"):
            assert w not in x, (w, x)
    # 花の時期は、柚月への説明に先には書かない（付いている間だけ、木の説明と窓の文に出る）
    ja = json.loads((APP / "_lang" / "ja.json").read_text(encoding="utf-8"))
    told = json.dumps(ja, ensure_ascii=False) + (world / "API.md").read_text(encoding="utf-8")
    for w in ("柚子の花", "つぼみが付", "白い花が咲", "Blossom"):
        assert w not in told, f"花の時期を、先に説明へ書いています（{w}）"
    assert '"柚子の木。季節によって実が付く（夏は青く、秋に色づき、冬は黄色。春は実が無い）。" .. blossom ..' in lua
    # 見回しの一覧には、木の説明がそのまま出る（花の文も）
    tree = {"name": "Tree_3", "position": [-16, 2, 4], "attributes": {
        "RenderRole": "Tree", "Fruit": "yuzu", "Blossom": 2,
        "Description": "柚子の木。季節によって実が付く（夏は青く、秋に色づき、冬は黄色。春は実が無い）。いまは、白い花が咲いている。Relocate で植え替えられる（実ごと動く）。"}}
    over = L.overview({"player": {"position": [0, 2.6, 0], "attributes": {}}, "world": {"entities": [tree]}}, "- 柵")
    assert "いまは、白い花が咲いている。" in over, over
    # 絵: 花の段階が変わったら木を作り直す。小物の形に差し替わる前後の両方に付ける。芽から育った木にも
    assert "rr === 'Tree' ? `tree:${entity.attributes?.Blossom ?? 0}:${entity.attributes?.Fruit ?? ''}:" in js
    # 花を付ける所は 2 つ: 庭の木（dress。差し替わる前・後・小物の形を分けられなかったときの 3 か所で呼ぶ）と、芽から育った木
    assert js.count("addYuzuBlossoms(") == 3 and js.count("dress(") == 3 and "seededRandom(`${seed}:blossom`)" in js
    # 花の形: 花びら 5 枚の花を 1 つずつ、間をあけて置く。丸い粒を寄せたかたまり（最初の形）には戻さない
    # （カノン 2026-11-22「病気っぽくて気持ち悪い」「本物は可愛い花だよ」）
    body = js[js.index("function addYuzuBlossoms(group, seed, stage) {"):js.index("function disposeYuzuBlossoms(obj) {")]
    # 花びらは細長く（幅の半分が、長さの 0.2 以下）。丸く太い花びらには戻さない（カノン「花びら、まるっこすぎる。細くならん？」）
    petal = re.search(r"const BLOSSOM_PETAL = (\[\[.*?\]\])", js)
    assert petal and "for (let k = 0; k < 5; k += 1) {" in js, "花びら 5 枚の形が無くなっています"
    assert max(half for _, half in json.loads(petal.group(1))) <= 0.2, "花びらが太くなっています"
    assert "new THREE.InstancedMesh(flower ? BLOSSOM_FLOWER_GEO : BLOSSOM_GEO, petalMat, spots.length)" in body, \
        "花 1 つに粒をいくつも寄せる作りに戻っています"
    assert "if (spots.some((s) => s.at.distanceTo(at) < gap)) continue" in body, "花どうしの間をあける決まりが無くなっています"
    assert "丸い白い粒を寄せたかたまりに戻さない" in doc
    # 木を外す・作り直す・小物の形に差し替えるときに、花のまとまりの描画用の領域を返す（Codex 1 巡目）
    assert js.count("disposeYuzuBlossoms(") == 4, "花の後片付けの呼び出しが足りません（差し替え・作り直し・無くなった物）"
    # 芽から育った木は、絵の側が描く茂みの球を見る
    assert "return Vector3.new(part.Position.X, cy, part.Position.Z), cr * 2" in lua
    # 木は茂みを見る: Look・名前を指した MoveTo の着いたとき・Photo が、同じ点（snowHooks.aimOf）を使う
    assert "snowHooks.aimOf = function(part)" in lua
    assert "target = part and snowHooks.aimOf(part) or nil" in lua                        # Look
    assert "dirX, dirZ, length, (snowHooks.aimOf(part)), false)" in lua                    # 着いたとき
    assert "local target, size = snowHooks.aimOf(part)" in lua                             # Photo
    assert "(snowHooks.aimOf(part)).Y - (pos.Y + eyeUp0)" in lua                           # Photo の「ほぼ真上」の見分け


def test_35_yuzu_leaves():
    """柚子の木の葉（2026-11-22 カノン「柚子の木がそもそもキモイ説あるな」→ 葉を重ねた絵に「めっっっっちゃ良くなったな」）。
    柚子の木だけ、茂みの玉を濃い緑にして、丸い葉を重ねる。絵は、本物の庭でしか確かめられない
    （garden/garden_inputs.md「柚子の木の葉」・garden/shots/yuzu_tree_20261122/）。"""
    world = ROOT / "garden" / "worlds" / "garden"
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    doc = (ROOT / "garden" / "garden_inputs.md").read_text(encoding="utf-8")
    lua = (world / "main.lua").read_text(encoding="utf-8")
    # 柚子の木の印は、台本が木に付ける属性 Fruit。絵の側はそれを見て葉を重ねる
    assert 'tree:SetAttribute("Fruit", "yuzu")' in lua or 'SetAttribute("Fruit", "yuzu")' in lua
    assert "const yuzu = entity.attributes?.Fruit === 'yuzu'" in js
    # 庭の木: 小物の形に差し替わる前にも後にも葉を付け、差し替わった形の茂みを濃い緑にする
    tree = js[js.index("  if (role === 'Tree') {"):js.index("  if (role === 'Bush') return buildBush(size, seed)")]
    assert re.search(r"if \(yuzu\) \{[^}]*\}\)\n        addYuzuLeaves\(g, seed\)", tree) and "if (yuzu || leaf === 3) deepenYuzuCrown(model)" in tree
    assert "dress(tree, [tree.children[0]], tree.children.slice(1), false)" in tree and "dress(g, parts.trunks, parts.crowns)" in tree
    # 花を先に付けて、葉は花のまわりを空ける（花が葉に埋もれない）
    assert tree.index("addYuzuBlossoms(g, seed, blossom)") < tree.index("addYuzuLeaves(g, seed)")
    assert "group.userData.yuzuSpots = spots.map(" in js and "const avoid = group.userData.yuzuSpots || []" in js
    # 芽から育った木（茂みのある段階）にも葉
    assert "addYuzuLeaves(group, sproutSeed)" in js
    # 葉は、花と同じ控えに入れて後片付けする。光線を当てる相手からも外す（葉の上に葉や花を置かない）
    body = js[js.index("function addYuzuLeaves(group, seed, opts = YUZU_LEAF) {"):js.index("// 木を外す・作り直す前に、花のまとまり")]
    assert "group.userData.yuzuBlossoms = [...(group.userData.yuzuBlossoms || []), leaves]" in body
    assert "leaves.userData.yuzuBlossom = true" in body
    # 茂みの色を替えるのは、柚子の木の分の写しだけ（ほかの木と形を使い回しているので、元の形は書き換えない）
    deep = js[js.index("function deepenYuzuCrown(model) {"):js.index("function addYuzuLeaves(group, seed, opts = YUZU_LEAF) {")]
    assert "geo = child.geometry.clone()" in deep and "child.geometry = geo" in deep
    # 葉の形は丸い卵形。先のとがった細い葉を立てる形（最初の試作。とげだらけに見えた）には戻さない
    assert "const rim = [[0, 0], [0.26, 0.18], [0.36, 0.48], [0.24, 0.8], [0, 1], [-0.24, 0.8], [-0.36, 0.48], [-0.26, 0.18]]" in js
    assert "先のとがった細い葉を立てて付けない" in doc


def test_36_tree_year():
    """木の一年（2026-11-22 カノン「もう1年分作っちゃおう」）: 柚子ではない庭の木と遠くの林が、庭の場所の暦で
    芽吹き・新緑・夏・色づき始め・紅葉・散り・葉の無い冬をたどる。暦は台本が持ち、絵の側は色と形だけを持つ。
    暦どおりに切り替わること・絵は、本物の庭でしか確かめられない（garden/garden_inputs.md「木の一年」）。"""
    import datetime
    import re
    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    doc = (ROOT / "garden" / "garden_inputs.md").read_text(encoding="utf-8")
    # 暦: 台本の数字（年の何日目か）が、文書の日付と同じ日を指している（うるう年でない年で数える）
    cal = [int(x) for x in re.search(r"fruitHooks\.LEAF_CALENDAR = \{ ([\d, ]+) \}", lua).group(1).split(",")]
    days = [(5, 1), (5, 15), (6, 15), (9, 25), (10, 10), (10, 25), (11, 8)]
    assert cal == [datetime.date(2027, m, d).timetuple().tm_yday for m, d in days], cal
    for (m, d), n in zip(days, cal):
        assert f"{m}月{d}日〜" in doc and f"（{n}〜）" in doc, (m, d, n)
    # 段階の数え方を写して、端の日を確かめる（台本の fruitHooks.leafStage と同じ式）
    assert "local d = (fruitHooks.seasonDay() + (shift or 0) - 1) % 365 + 1" in lua
    assert "return n >= #fruitHooks.LEAF_CALENDAR and 0 or n" in lua

    def stage(day, shift=0):
        d = (day + shift - 1) % 365 + 1
        n = sum(1 for start in cal if d >= start)
        return 0 if n >= len(cal) else n
    yd = lambda m, d: datetime.date(2027, m, d).timetuple().tm_yday
    assert [stage(yd(*x)) for x in [(1, 1), (4, 30), (5, 1), (5, 14), (5, 15), (6, 14), (6, 15), (9, 24), (9, 25),
                                    (10, 9), (10, 10), (10, 24), (10, 25), (11, 7), (11, 8), (12, 31)]] \
        == [0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 0, 0]
    assert stage(1, -3) == 0 and stage(365, 3) == 0  # 年の変わり目でも、木ごとのずれで変な段階にならない
    # 絵の側も同じ数え方（遠くの林）。暦は台本から届いた物だけを使い、届かなければ夏の緑
    assert "const d = (((Math.round(day) - 1) % 365) + 365) % 365 + 1" in js and "return n >= cal.length ? 0 : n" in js
    assert "if (day == null || !cal) return 3" in js
    assert "SEASON.leafCal = cal.length === 7 && cal.every((n) => Number.isFinite(n)) ? cal : null" in js
    assert '"FlowersHidden", "FlowerStage", "SeasonDay", "LeafCalendar", "GrassTone", "SnowPlay",' in lua
    # 庭の木: 柚子の木には付けない。木ごとのずれと紅葉の色は PropSeed から
    assert "if not YUZU_SLOTS[name] then" in lua
    assert "local leaf = fruitHooks.leafStage((tonumber(seed) or 0) % 7 - 3)" in lua
    assert "local tone = (tonumber(seed) or 0) % 5" in lua
    seeds = dict(re.findall(r'(Tree_\w+) = "(\d+)"', lua[lua.index("local TREE_PROP_SEEDS"):lua.index("local fruitsOnTree")]))
    assert int(seeds["Tree_1"]) % 5 == 2 and int(seeds["Tree_2"]) % 5 == 3, "柵の中の 2 本の紅葉の色が変わっています（窓の文「赤や黄色に」と合わせること）"
    # 紅葉の色の並びが、台本の呼び名（赤・だいだい・黄・赤・黄）と同じ
    tones = re.search(r"const LEAF_AUTUMN = \[([^\]]+)\]", js).group(1).replace(" ", "").split(",")
    assert len(tones) == 5
    names = re.search(r"fruitHooks\.LEAF_TONE_JA = \{([^}]+)\}", lua).group(1)
    assert re.findall(r'\[(\d)\] = "([^"]+)"', names) == [("0", "赤く"), ("1", "だいだい色に"), ("2", "黄色く"), ("3", "赤く"), ("4", "黄色く")]
    for hexv, name in zip(tones, ["赤", "だいだい", "黄", "赤", "黄"]):
        r, g, b = int(hexv[2:4], 16), int(hexv[4:6], 16), int(hexv[6:8], 16)
        if name == "赤":
            assert r > 190 and g < 100, hexv
        elif name == "だいだい":
            assert r > 200 and 100 <= g < 150, hexv
        else:
            assert r > 200 and g >= 150 and b < 100, hexv
    # 柚月が読む文: 木の説明の 6 つと、窓の文の 4 つ。責める語・急がせる語・持っていない感覚を書かない
    text = lua[lua.index("fruitHooks.leafText = function(part)"):lua.index("fruitHooks.blossomShown = function()")]
    said = re.findall(r'return "([^"]+)"', text)
    assert said[:3] == ["いまは、枝に桜のつぼみが付いている。", "いまは、桜の花が咲いている。", "いまは、桜の花が散って、枝に若葉が出ている。"]  # 桜（test_38）
    said = said[3:]
    assert said[0] == "いまは、葉の落ちた枝に霧氷が付いて、白くなっている。"  # 霧氷（test_46）
    said = said[1:]
    assert said == ["いまは、葉が落ちて、枝だけになっている。", "いまは、枝に小さな若葉が出ている。", "いまは、明るい緑の若葉が茂っている。",
                    "いまは、葉が色づき始めている。", "いまは、葉が", "いまは、葉が散って、枝に少しだけ残っている。"], said
    assert 'return "いまは、葉が" .. (fruitHooks.LEAF_TONE_JA[tonumber(part:GetAttribute("LeafTone")) or -1] or "赤く") .. "色づいている。"' in text
    # 窓の文（2026-12-21 から、庭の木の一文は textHooks.treeWindow が作る）
    tw = lua[lua.index("textHooks.treeWindow = function(carpet)"):lua.index("textHooks.snowChange = function()")]
    tree_said = re.findall(r'"([^"\n]*[ぁ-ん][^"\n]*)"', tw)
    assert "若葉が出始めた" in tree_said and "色づき始めた" in tree_said and "色づいた" in tree_said, tree_said
    # 2 本の段階が違う日は、木ごとの段階と色のまま書く（散っていない木の色を「散る木」に混ぜない。Codex 1 巡目）。
    # 「庭では一本の木から赤い葉が散り、もう一本の木は黄色く色づいている。」（2026-12-22 カノン）
    assert "table.insert(groups, { leaf = t.leaf, trees = { t } })" in tw
    assert 'who = gi == 1 and "一本の木" or "もう一本の木"' in tw and '(#out == 0 and split) and "庭では" or ""' in tw
    # 夏の緑の木・冬の葉の無い木も書く（2026-12-22 カノン）
    assert "庭の木は葉を落とし、枝がむき出しになっている" in tree_said and "緑の葉" in tree_said and "枝だけになっている" in tree_said
    # 「庭では」のすぐあとの一本目は「が／に」（「庭では一本の木は」と重ねない）
    assert 'if split and gi == 1 then\n                return who .. (({ ["は"] = "が", ["には"] = "に" })[p] or p)' in tw
    assert "local RANK = { [6] = 7, [5] = 6, [4] = 5, [1] = 4, [2] = 3, [3] = 2, [0] = 1 }" in tw
    # 一つの文につなぐのは二つまで。隣どうしの段階で同じ動詞を重ねない
    assert "if b and a.cont then\n            body = a.cont .. \"、\" .. b.body\n            k = k + 2" in tw
    assert "if leafSet[5] then" in tw and 'local green = leafSet[2] and "濃い緑の葉" or "緑の葉"' in tw
    # 色が分からなければ、色は書かない（赤と決めつけない）
    assert 'local adv, adj = "", ""' in tw and "if not unknown and #tones == 1 then" in tw and '"赤く")' not in tw
    for x in said + tree_said + ["いまは、葉が赤く色づいている。"]:
        for w in ("香", "匂", "におい", "今のうち", "早く", "もうすぐ", "あと", "ください", "ましょう", "見逃", "まれ", "珍し", "寒", "寂"):
            assert w not in x, (w, x)
    assert '"庭の木。幹には体が当たる。" .. (fruitHooks.leafText and fruitHooks.leafText(part) or "") .. "Relocate で植え替えられる。"' in lua
    # 窓: 木に載っている値を見る（暦を引き直すのは「何日目か」を数えるときだけ）。夜と、昼か夜か分からないときは書かない
    window = lua[lua.index("textHooks.window = function(sky)"):lua.index("local pendingFrom = nil")]
    assert 'local seen = sky and sky.DayPhase ~= nil and sky.DayPhase ~= "night"' in window
    trees_at = window.index("local treeFacts = textHooks.treeWindow(carpet)")
    assert window.rindex("    if seen then", 0, trees_at) > window.rindex("local seen = ", 0, trees_at), "木の文が、夜にも出る作りになっています"
    state = lua[lua.index("fruitHooks.treeState = function()"):lua.index("fruitHooks.blossomShown = function()")]
    assert 'for _, name in ipairs({ "Tree_1", "Tree_2" }) do' in state and 'tonumber(tree:GetAttribute("Leaf"))' in state
    # 替わったところ（その段階の 0 日目と 1 日目）と、続いている姿を分ける。数えるのは暦だけ（同じ日なら同じ答え）
    assert "fruitHooks.stageAge(function(k) return fruitHooks.leafStage(shift + k) end)" in state
    assert "fruitHooks.WINDOW_NEW_DAYS = 1" in lua and "local fresh = age <= new" in tw
    # 同じ段階の木が 2 本なら、いちばん新しい木で「何日目か」を見る（Codex 1 巡目）
    assert "if not age or (tonumber(t.age) or 0) < age then age = tonumber(t.age) or 0 end" in tw
    # 木の一年の時期は、柚月への説明に先には書かない
    ja = json.loads((APP / "_lang" / "ja.json").read_text(encoding="utf-8"))
    told = json.dumps(ja, ensure_ascii=False) + (world / "API.md").read_text(encoding="utf-8")
    for w in ("紅葉", "若葉", "色づき始め", "葉が落ち", "葉が散", "LeafCalendar", "SeasonDay"):
        assert w not in told, f"木の一年の時期を、先に説明へ書いています（{w}）"
    # 絵: 段階・色が変わったら木を作り直す。枝・落ち葉は、花と同じ控えに入れて後片付けする
    assert ":${entity.attributes?.Leaf ?? ''}:${entity.attributes?.LeafTone ?? ''}:" in js
    for fn in ("function addBareBranches(group, crowns, seed, size, rime = false) {", "function addFallenLeaves(group, seed, count, tones, size, scale = 1, spread = 3.1) {"):
        body = js[js.index(fn):js.index("\n}\n", js.index(fn))]
        assert "group.userData.yuzuBlossoms = [...(group.userData.yuzuBlossoms || [])," in body, fn
        assert "mesh.userData.yuzuBlossom = true" in body, fn
    # 茂みの色は 1 を超えさせない（整数で持つ色があふれて、黄色い木に緑の斑が出た）
    assert "col.setXYZ(i, Math.min(1, c.r), Math.min(1, c.g), Math.min(1, c.b))" in js
    # Codex 1 巡目: 小物の形を幹と茂みに分けられなければ単純な形の木に戻す／単純な形の木の形も返す／Leaf が数でなければ夏の緑／
    # 林は暦が替わったときも塗り直し、木の無い種類の色の領域には触らない
    assert "if (!yuzu && leaf !== 3 && !parts.crowns.length) {" in js
    assert "group.userData.ownGeos = group.children.map((child) => child.geometry)" in js and "for (const geo of own) geo.dispose()" in js
    assert "const leafAttr = typeof entity.attributes?.Leaf === 'number' ? entity.attributes.Leaf : NaN" in js
    assert "const shownKey = `${key}:${SEASON.leafCalText}:${rime ? 1 : 0}`" in js  # 霧氷が替わったときも（test_46）
    assert "if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true" in js
    # 柚子の木は通らない（冬も葉が落ちない）
    assert "const leaf = yuzu || !Number.isFinite(leafAttr) ? 3 : Math.min(6, Math.max(0, Math.round(leafAttr)))" in js
    assert "      else dressSeasonTree(" in js  # 夏の木にも葉を重ねる（2026-12-23）
    assert "else if (leafy) addYuzuLeaves(group, `${seed}:crown`" in js


def test_37_flower_kinds():
    """花壇の花の種類（2026-11-22）: 咲いている間の姿が、暦でチューリップ → 今までの花 → ひまわり → コスモスと替わる。
    咲くかどうかは「花の季節」のまま。絵は、本物の庭でしか確かめられない（garden/garden_inputs.md「花の種類」）。"""
    import datetime
    import re
    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    doc = (ROOT / "garden" / "garden_inputs.md").read_text(encoding="utf-8")
    kinds = re.findall(r'\{ (\d+), "(\w+)" \}', re.search(r"fruitHooks\.FLOWER_KINDS = \{(.+)\}\n", lua).group(1))
    yd = lambda m, d: datetime.date(2027, m, d).timetuple().tm_yday
    assert kinds == [(str(yd(6, 1)), "mixed"), (str(yd(7, 15)), "sunflower"), (str(yd(9, 1)), "cosmos")], kinds
    for n, _ in kinds:
        assert f"（{n}〜）" in doc
    # 台本の数え方を写して、端の日と、花壇ごとのずれを確かめる
    # 花の年は 3月1日で切り替わる（雪に埋もれない庭で、咲いたままの花が元日に替わらないように。Codex 2 巡目）
    assert "fruitHooks.FLOWER_YEAR_START = 60 -- 3月1日" in lua and yd(3, 1) == 60
    assert ("local d = (fruitHooks.seasonDay() + (shift or 0) - 1) % 365 + 1\n"
            '    local kind = d >= fruitHooks.FLOWER_YEAR_START and "tulip" or "cosmos"') in lua
    assert 'local kind = fruitHooks.flowerKind(-(i - 1) * 2)' in lua

    def kind(day, bed=1):
        d = (day - (bed - 1) * 2 - 1) % 365 + 1
        out = "tulip" if d >= 60 else "cosmos"
        for n, k in kinds:
            if d >= int(n):
                out = k
        return out
    assert [kind(yd(*x)) for x in [(1, 1), (2, 28), (3, 1), (5, 31), (6, 1), (7, 14), (7, 15), (8, 31), (9, 1), (12, 31)]] \
        == ["cosmos", "cosmos", "tulip", "tulip", "mixed", "mixed", "sunflower", "sunflower", "cosmos", "cosmos"]
    assert [kind(yd(1, 1), b) for b in (1, 2, 3)] == ["cosmos"] * 3  # 元日に替わらない
    # 花壇を作り直す・外すとき: 雪で隠す物の登録を消し、花壇だけの形を返す（Codex 2 巡目）
    assert js.count("forgetSnowHidden(obj)") == 3 and "obj.traverse((child) => { SNOW_HIDDEN.delete(child); GRASS.delete(child) })" in js
    # 木の形を「分けられた」と言えるのは、全部の形から茂みと幹の両方が取れたときだけ（Codex 2 巡目）
    assert "if (!found.length || found.length !== all || split.some((p) => !p.crown.index.count || !p.trunk.index.count)) return { trunks, crowns }" in js
    assert [kind(yd(6, 2), b) for b in (1, 2, 3)] == ["mixed", "tulip", "tulip"] and kind(yd(6, 5), 3) == "mixed"
    # 柚月が読む文: 花の名前だけが替わる。芽・つぼみ・雪の下の文は今までどおり
    names = dict(re.findall(r'(\w+) = "([^"]+)"', re.search(r"fruitHooks\.FLOWER_KIND_JA = \{([^}]+)\}", lua).group(1)))
    assert names == {"tulip": "チューリップ", "sunflower": "ひまわり", "cosmos": "コスモス"}, names
    assert 'return "花壇（木枠の箱）。" .. kind .. "が咲いている。"' in lua
    assert 'part and fruitHooks.FLOWER_KIND_JA and fruitHooks.FLOWER_KIND_JA[part:GetAttribute("FlowerKind")] or "花"' in lua
    assert 'snowHooks.flowerBedText(skyNow ~= nil and skyNow.FlowersHidden == true, part)' in lua
    for x in ('"花壇（木枠の箱）。つぼみが付いている。"', '"花壇（木枠の箱）。花は雪の下に隠れている。"'):
        assert x in lua
    # 花の種類の時期は、柚月への説明に先には書かない
    ja = json.loads((APP / "_lang" / "ja.json").read_text(encoding="utf-8"))
    told = json.dumps(ja, ensure_ascii=False) + (world / "API.md").read_text(encoding="utf-8")
    for w in ("チューリップ", "コスモス", "FlowerKind"):
        assert w not in told, f"花の種類を、先に説明へ書いています（{w}）"
    # 絵: 種類は花壇の属性から。届かなければ今までの花。替わったら作り直す。今までの花の並び（乱数の順）は変えない
    assert "if (role === 'FlowerBed') return buildFlowerBed(size, seed, entity.attributes?.FlowerKind || 'mixed')" in js
    assert "rr === 'FlowerBed' ? `bed:${entity.attributes?.FlowerKind ?? ''}`" in js
    bed = js[js.index("function buildFlowerBed(size, seed, kind = 'mixed') {"):js.index("// つぼみ: 短い茎に")]
    assert bed.index("const mixed = buildFlower(color, rand)") < bed.index("if (kind === 'tulip')")
    assert "rand3" in bed and "buildTulip(TULIP_COLORS[" in bed and "buildCosmos(COSMOS_COLORS[" in bed and "buildSunflower(rand3)" in bed
    assert bed.count("buildFlower(color, rand)") == 1 and "const flower = hideInSnow(made)" in bed


def test_38_sakura():
    """桜（2026-11-22）: 柵の中の 1 本（Tree_2）が、春につぼみ → 花 → 散り → 花びらが残る、とたどる。
    桜だということも時期も、柚月への説明に先には書かない。絵は、本物の庭でしか確かめられない（garden/garden_inputs.md「桜」）。"""
    import datetime
    import re
    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    doc = (ROOT / "garden" / "garden_inputs.md").read_text(encoding="utf-8")
    yd = lambda m, d: datetime.date(2027, m, d).timetuple().tm_yday
    cal = [int(x) for x in re.search(r"fruitHooks\.SAKURA_CALENDAR = \{ ([\d, ]+) \}", lua).group(1).split(",")]
    assert cal == [yd(4, 28), yd(5, 3), yd(5, 10), yd(5, 14), yd(5, 18)], cal
    for n in cal[:4]:
        assert f"（{n}〜" in doc, n
    assert 'fruitHooks.SAKURA_TREE = "Tree_2"' in lua

    def stage(day):
        d = (day - 1) % 365 + 1
        n = sum(1 for start in cal if d >= start)
        return 0 if n >= len(cal) else n
    assert [stage(yd(*x)) for x in [(1, 1), (4, 27), (4, 28), (5, 2), (5, 3), (5, 9), (5, 10), (5, 13), (5, 14), (5, 17), (5, 18), (12, 31)]] \
        == [0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 0, 0]
    assert "return n >= #fruitHooks.SAKURA_CALENDAR and 0 or n" in lua
    # つぼみと花の間は葉を出さない。散りの間は芽吹き
    assert "if sakura == 1 or sakura == 2 then\n                    leaf = 0\n                elseif sakura == 3 then\n                    leaf = 1" in lua
    assert 'tree:SetAttribute("Sakura", sakura)' in lua
    # 柚月が読む文
    # 窓の桜の文（2026-12-21 から、庭の木の一文 textHooks.treeWindow の中）: 咲いたその日と次の日は「咲いた」、そのあとは「咲いている」
    tw = lua[lua.index("textHooks.treeWindow = function(carpet)"):lua.index("textHooks.snowChange = function()")]
    win_said = ["庭の桜が咲いた", "庭の桜が咲いている", "庭の桜から花びらが散っている", "桜の木の下には花びらが落ちている",
                "庭の桜から花びらが散り、枝には若葉が出ている", "桜にもほかの木にも若葉が出ている"]  # 散る間は桜の若葉も書く（Codex 4 巡目）
    for x in win_said:
        assert f'"{x}"' in tw, x
    assert "if t.sakuraAge <= new then" in tw and "fruitHooks.stageAge(function(k) return fruitHooks.sakuraStage(k) end)" in lua
    leaf = lua[lua.index("fruitHooks.leafText = function(part)"):lua.index('local stage = tonumber(part:GetAttribute("Leaf"))')]
    said = re.findall(r'return "([^"]+)"', leaf)
    assert said == ["いまは、枝に桜のつぼみが付いている。", "いまは、桜の花が咲いている。", "いまは、桜の花が散って、枝に若葉が出ている。"], said
    for x in said + win_said:
        for w in ("香", "匂", "におい", "今のうち", "早く", "もうすぐ", "あと", "ください", "ましょう", "見逃", "まれ", "珍し", "短い", "だけ"):
            assert w not in x, (w, x)
    # 窓: 夜と、昼か夜か分からないときは書かない（庭の木の葉の文と同じ枝の中）
    window = lua[lua.index("textHooks.window = function(sky)"):lua.index("local pendingFrom = nil")]
    trees_at = window.index("local treeFacts = textHooks.treeWindow(carpet)")
    assert window.rindex("    if seen then", 0, trees_at) > window.index("local seen = ")
    # 桜だということも時期も、柚月への説明に先には書かない。ほかの季節の説明は「庭の木」のまま
    ja = json.loads((APP / "_lang" / "ja.json").read_text(encoding="utf-8"))
    told = json.dumps(ja, ensure_ascii=False) + (world / "API.md").read_text(encoding="utf-8")
    for w in ("桜", "Sakura", "花びら"):
        assert w not in told, f"桜のことを、先に説明へ書いています（{w}）"
    assert lua.count('"庭の木。幹には体が当たる。"') == 1 and "桜の木。" not in lua
    # 絵: 属性が数で届いたときだけ。段階が変わったら木を作り直す。花は枝の姿の上に付け、花の間は茶色い落ち葉を描かない
    assert "const sakura = !yuzu && typeof entity.attributes?.Sakura === 'number' ?" in js
    assert ":${entity.attributes?.LeafTone ?? ''}:${entity.attributes?.Sakura ?? ''}:" in js
    assert "if (sakura > 0) dressSakura(g, seed, sakura, size)" in js
    assert "Number(entity.attributes?.LeafTone), sakura > 0," in js and "const fallen = noFallen ? 0 :" in js
    assert "yaw, (g, model) => {\n      if (yuzu || leaf === 3) deepenYuzuCrown(model)" in js


def test_39_grass_year():
    """芝と野原の一年（2026-11-22）: 芝生・野原・遠くの丘の草の色が、暦で少しずつ替わる。
    暦は台本、色は絵の側。絵は、本物の庭でしか確かめられない（garden/garden_inputs.md「芝と野原の一年」）。"""
    import datetime
    import math
    import re
    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    doc = (ROOT / "garden" / "garden_inputs.md").read_text(encoding="utf-8")
    yd = lambda m, d: datetime.date(2027, m, d).timetuple().tm_yday
    cal = [(int(a), int(b)) for a, b in re.findall(r"\{ (\d+), (\d+) \}", re.search(r"fruitHooks\.GRASS_CALENDAR = \{(.+)\}\n", lua).group(1))]
    assert cal == [(yd(4, 15), 0), (yd(5, 15), 1), (yd(6, 9), 2), (yd(7, 15), 3), (yd(9, 1), 3), (yd(10, 1), 4), (yd(11, 8), 5)], cal
    for n, _ in cal:
        assert str(n) in doc[doc.index("## 芝と野原の一年"):doc.index("## 花の季節")], n

    # 台本の数え方を写して、端の日を確かめる
    assert ("        if d >= a[1] and d < b[1] then\n"
            "            return math.floor((a[2] + (b[2] - a[2]) * (d - a[1]) / (b[1] - a[1])) * 100 + 0.5) / 100") in lua

    def tone(day):
        d = (day - 1) % 365 + 1
        for a, b in zip(cal, cal[1:]):
            if a[0] <= d < b[0]:
                return math.floor((a[1] + (b[1] - a[1]) * (d - a[0]) / (b[0] - a[0])) * 100 + 0.5) / 100
        return 0
    assert [tone(yd(*x)) for x in [(1, 1), (4, 14), (4, 15), (5, 15), (6, 9), (7, 15), (8, 31), (9, 1), (10, 1), (11, 7), (11, 8), (12, 31)]] \
        == [0, 0, 0, 1, 2, 3, 3, 3, 4, 4.97, 0, 0]
    assert tone(366) == 0 and 0 < tone(yd(4, 30)) < 1 and 4 < tone(yd(10, 20)) < 5
    assert all(0 <= tone(d) <= 5 for d in range(1, 367))
    # 空に載せる（nil の名前は書かない決まりなので、表にも入れる）
    assert "GrassTone = fruitHooks.grassTone and fruitHooks.grassTone() or nil," in lua
    assert '"SeasonDay", "LeafCalendar", "GrassTone", "SnowPlay",' in lua

    # 柚月が読む文: 空に載っている値を見る。雪に隠れている間と、夏の緑の間は付かない
    look = lua[lua.index("fruitHooks.grassLook = function()"):lua.index("fruitHooks.grassText = function(noun)")]
    assert "local t = skyNow and tonumber(skyNow.GrassTone)" in look
    assert "if not t or skyNow.FlowersHidden == true then\n        return nil" in look
    # 庭を閉じるとき、登録と届いていた色を空にする（Codex 3 巡目）
    assert "      SNOW_HIDDEN.clear()\n      GRASS.clear()\n      SEASON.grass = null\n      renderer.dispose()" in js
    text = lua[lua.index("fruitHooks.grassText = function(noun)"):lua.index("-- 丘の畑と山の雪（2026-11-23")]
    said = [x.replace('" .. noun .. "', "芝") for x in re.findall(r'return ("[^\n]+")\n', text)]
    said = [x.strip('"') for x in said if x != '""']
    assert said == ["いまは、芝が枯れ色をしている。春に、また緑になる。", "いまは、枯れ色の間から、新しい緑が出てきている。",
                    "いまは、芝が明るい若草色をしている。", "いまは、芝が少し黄色くなってきている。"], said
    # 窓の文（2026-12-21 から、夏の緑のほかの姿を書く。緑が出始めたその日と次の日は「替わったところ」）
    gw = lua[lua.index("fruitHooks.grassWindow = function()"):lua.index("-- 丘の畑と山の雪（2026-11-23")]
    win = ["".join(x) for x in re.findall(r'F\(\d, "lawn", "([^"]*)", "([^"]*)"', gw)]
    # 2026-12-22 カノン「枯れた芝の間から緑の芽が出ている。」（芽の文は、草の色が枯れ色と若草の間にあるときだけ）。
    # 2026-12-22 から、柵の外の野原も同じ草の色なので一つの文にし、夏の緑も書く
    assert win == ["枯れた芝や野原の草の間から緑の芽が出始めた", "枯れた芝や野原の草の間から緑の芽が出ている"], win
    assert 'local both = "芝生も柵の外の野原も"' in gw
    win += ["芝生も柵の外の野原も" + x for x in re.findall(r'F\(3, "lawn", both, "([^"]+)"', gw)]
    assert win[2:] == ["芝生も柵の外の野原も明るい若草色をしている", "芝生も柵の外の野原も一面の緑に覆われている",
                       "芝生も柵の外の野原も少し黄色くなってきている", "芝生も柵の外の野原も枯れ色をしている"], win
    # 霜の降りた芝生と野原は、草の様子を入れた一文（霜の文の代わり）
    frosts = re.findall(r'f\.frost = "([^"]+)"', gw)
    assert frosts == ["霜の降りた枯れ芝や野原の草の間から緑の芽が出始めた", "霜の降りた枯れ芝や野原の草の間から緑の芽が出ている",
                      "明るい若草色の芝生にも野原にも霜が降りている", "緑の芝生にも野原にも霜が降りている",
                      "少し黄色くなってきた芝生にも野原にも霜が降りている", "枯れ色の芝生にも野原にも霜が降りている"], frosts
    win = win + frosts
    assert "if age <= fruitHooks.WINDOW_NEW_DAYS then" in gw
    said = said + [x + "。" for x in win]
    for x in said:
        assert x in doc, x
        for w in ("今のうち", "早く", "もうすぐ", "あと", "ください", "ましょう", "見逃", "まれ", "珍し", "短い", "だけ", "枯れて", "手入れ", "水"):
            assert w not in x, (w, x)
    assert 'return "柵の内側の芝生。" .. (fruitHooks.grassText and fruitHooks.grassText("芝") or "")' in lua
    assert 'return "柵の外に広がる野原。" .. (fruitHooks.grassText and fruitHooks.grassText("草") or "")' in lua
    # 窓: 夜と、昼か夜か分からないときは書かない（庭の木の葉の文と同じ枝の中）
    window = lua[lua.index("textHooks.window = function(sky)"):lua.index("local pendingFrom = nil")]
    at = window.index("local grass = fruitHooks.grassWindow and fruitHooks.grassWindow() or nil")
    assert window.rindex("    if seen then", 0, at) > window.index("local seen = ")
    # 時期は、柚月への説明に先には書かない
    ja = json.loads((APP / "_lang" / "ja.json").read_text(encoding="utf-8"))
    told = json.dumps(ja, ensure_ascii=False) + (world / "API.md").read_text(encoding="utf-8")
    for w in ("枯れ色", "若草", "GrassTone"):
        assert w not in told, f"芝の色のことを、先に説明へ書いています（{w}）"

    # 絵: 表は 5 つ（2 は今までの緑＝何もしない）。属性が数で届かなければ今までの緑
    looks = js[js.index("const GRASS_LOOKS = ["):js.index("const GRASS = new Map()")]
    assert looks.count("{ hue:") == 4 and looks.count("  null,\n") == 1 and looks.index("  null,\n") > looks.index("{ hue: 0.2,")
    assert "if (typeof tone !== 'number' || !Number.isFinite(tone)) return out.copy(base)" in js
    assert "if (typeof entity.attributes?.GrassTone === 'number') SEASON.grass = entity.attributes.GrassTone" in js
    assert "paintGrass() // 芝・野原・丘の草の色" in js
    # 色を替える物は、物ごとの塗りを持つ（toon() の塗りは使い回しなので、色を替えると関係ない物まで替わる）
    assert "const mat = grassMaterial(color, { vertexColors: true })" in js
    assert "new THREE.BoxGeometry(size[0], size[1], size[2]), grassMaterial(0x6cbf45)" in js
    assert js.count("growGrass(") == 5 and "obj.traverse((child) => { SNOW_HIDDEN.delete(child); GRASS.delete(child) })" in js
    # 草の葉は、並び（乱数）を種から決める。雪が積もっている間は描かない
    blades = js[js.index("function buildGrassBlades("):js.index("function buildLawnTiles(")]
    assert "seededRandom(`${seed}:blades`)" in blades and "mesh.visible = units < 0.125" in blades


def test_40_spilled_sunflower():
    """こぼれた種のひまわり（2026-11-22）: 餌台で動物が食べた種がこぼれて、次の 5月の終わりに芽を出す。
    夏に咲き、秋に種を付け、枯れた茎で冬を越し、春に落とした種からまた芽を出す。
    絵と、庭の中での流れは、本物の庭でしか確かめられない（garden/garden_inputs.md「こぼれた種のひまわり」）。"""
    import datetime
    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    doc = (ROOT / "garden" / "garden_inputs.md").read_text(encoding="utf-8")
    sec = lua[lua.index("-- こぼれた種のひまわり（2026-11-22"):lua.index("-- 冬の庭: 雪の足あと")]
    part = doc[doc.index("## こぼれた種のひまわり"):doc.index("## 木の一年")]
    yd = lambda m, d: datetime.date(2027, m, d).timetuple().tm_yday

    # 暦: 台本の表が、書いてある日付と合っている。文書にも同じ日がある
    stages = [(int(a), b, float(c)) for a, b, c in re.findall(r'\{ (\d+), "(\w+)", ([\d.]+) \}', sec[sec.index("local SUN_STAGES = {"):sec.index("local SUN_SPROUT_UNTIL")])]
    assert stages == [(yd(5, 25), "sprout", 0.3), (yd(6, 14), "young", 0.9), (yd(7, 9), "bud", 1.7),
                      (yd(7, 29), "bloom", 2.2), (yd(9, 1), "seed", 2.2), (yd(10, 1), "dry", 2.0)], stages
    for n, name, _ in stages:
        assert f"| {n} |" in part and name in part, (n, name)
    consts = {k: int(v) for k, v in re.findall(r"local (SUN_SPROUT_UNTIL|SUN_OLD_DAYS|SUN_CLEAR_FROM|SUN_FORCE_DAYS|SUN_MAX|SPILL_MAX) = (\d+)", sec)}
    assert consts == {"SUN_SPROUT_UNTIL": yd(7, 8), "SUN_OLD_DAYS": 270, "SUN_CLEAR_FROM": yd(4, 10), "SUN_FORCE_DAYS": 330,
                      "SUN_MAX": 5, "SPILL_MAX": 12}, consts
    caps = [(int(a), int(b)) for a, b in re.findall(r"\{ (\d+), (\d+) \}", re.search(r"local SUN_AGE_CAP = \{(.+)\}", sec).group(1))]
    assert caps == [(12, 1), (30, 2), (48, 3)], caps

    # 台本の数え方を写して、一年を通す（目印の行が変わったら、下の写しも見直す）
    for line in ("    if age < SUN_OLD_DAYS then",
                 "        local d = (fruitHooks.seasonDay() - (tonumber(s:GetAttribute(\"SunShift\")) or 0) - 1) % 365 + 1",
                 "            if d >= st[1] then at = i end",
                 "        elseif age < 100 then",
                 "            if age < cap[1] and n > cap[2] then"):
        assert line in sec, line

    def stage(day, shift, age):
        n = len(stages)
        if age < consts["SUN_OLD_DAYS"]:
            d = (day - shift - 1) % 365 + 1
            at = 0
            for i, st in enumerate(stages, 1):
                if d >= st[0]:
                    at = i
            if at > 0:
                n = at
            elif age < 100:
                n = 1
            for limit, top in caps:
                if age < limit and n > top:
                    n = top
                    break
        return stages[n - 1][1]

    # 5月25日に出た株（ずらし 0）の一年。年を越して、次の春まで枯れた茎のまま
    born = yd(5, 25)
    year = [stage((born + a - 1) % 365 + 1, 0, a) for a in range(0, 330)]
    order = []
    for s in year:
        if not order or order[-1] != s:
            order.append(s)
    assert order == ["sprout", "young", "bud", "bloom", "seed", "dry"], order
    assert year[yd(7, 29) - born] == "bloom" and year[yd(8, 31) - born] == "bloom" and year[yd(9, 1) - born] == "seed"
    # いちばん遅い芽（7月8日・ずらし 7）も、同じ順で進み、年を越しても芽に戻らない
    late = [stage((yd(7, 8) + a - 1) % 365 + 1, 7, a) for a in range(0, 330)]
    order = []
    for s in late:
        if not order or order[-1] != s:
            order.append(s)
    assert order == ["sprout", "young", "bud", "bloom", "seed", "dry"], order
    # 去年の株（270 日から）は、日付がどうでも枯れた茎
    assert all(stage(d, 0, 270) == "dry" for d in range(1, 366))
    # 芽が出るのは、種ごとのずらし（0〜7 日）を足した日から。芽を出せる間の終わりは、苗の間
    assert "local shift = hashOf(p.key) % 8" in sec and "day >= SUN_STAGES[1][1] + shift" in sec
    assert consts["SUN_SPROUT_UNTIL"] - 7 >= stages[0][0] and consts["SUN_SPROUT_UNTIL"] < stages[2][0]
    # 去年の茎を片付けるころには、去年の株は必ず 270 日を過ぎている（いちばん遅い芽でも）
    assert 365 - yd(7, 8) + consts["SUN_CLEAR_FROM"] >= consts["SUN_OLD_DAYS"]

    # いまの積雪が分からない間は、芽を出さない・茎を片付けない。330 日たてば片付ける
    assert "local clear = cover ~= nil and cover < SNOW_HIDE_FROM" in sec
    assert "if age >= SUN_OLD_DAYS and ((clear and day >= SUN_CLEAR_FROM) or (cover == nil and age >= SUN_FORCE_DAYS)) then" in sec
    assert "if not clear or day < SUN_STAGES[1][1] or day > SUN_SPROUT_UNTIL then\n        return\n    end" in sec
    # 去年のひまわりの種を先に数える（説明に「春にまた芽を出す」と書くので）。最後は、去年の株の立っていた所を見る
    assert 'if (a.from == "self") ~= (b.from == "self") then return a.from == "self" end' in sec
    assert '    if p.from == "self" then\n        if spotFree(p.x, p.z) then return p.x, p.z end\n        for r = 2, 8 do' in sec
    # 去年の種のぶんの本数を空けておく（餌台の種が先に 5 本そろえない。Codex 1 巡目）
    assert 'local room = p.from == "self" or alive + waiting < SUN_MAX' in sec
    assert '                if plant then\n                    if p.from == "self" then waiting = waiting - 1 end\n                    table.remove(spills, i)' in sec
    # 去年の種は、日数では忘れない（数で抑える）
    assert "SPILL_KEEP" not in sec and "local SELF_MAX = 10" in sec and "if n <= SELF_MAX or not drop then break end" in sec
    # 戻すとき: ひまわりの名前の株だけ。同じ名前の別の物には触らない
    assert 'string.match(item.name, "^Sunflower_%d+$")' in sec and "pcall(createSunflower, item.name," in sec
    assert 'if s and s:GetAttribute("RenderRole") ~= "Sunflower" then\n        return nil' in sec
    # 植え替えられる範囲（±42）の中なら、芽を出せる
    assert "local SUN_LIMIT = 43" in sec and "local RELOCATE_LIMIT = 42" in lua
    assert 'if p.from ~= "self" and (drop == nil or p.at < spills[drop].at) then drop = i end' in sec
    # 置き場所を戻し終えてから始める。当たり判定は無い
    assert "    while not objectsLoaded do\n        task.wait(1)\n    end\n    local said = false" in sec
    assert "    s.CanCollide = false\n" in sec

    # 餌台で食べ終えた種だけがこぼれる（消す前に呼ぶ）
    eat = lua[lua.index("    eat = function(seed)"):lua.index("snowHooks.feederDescription = function(part)")]
    assert eat.index("if onTable == seed then") < eat.index("pcall(fruitHooks.spillSeed, seed.Name)") < eat.index("destroyBlock(seed)")
    assert lua.count("fruitHooks.spillSeed") == 3  # 決める所・呼ぶ所（確かめる・呼ぶ）

    # 柚月が読む文
    said = re.findall(r'"([^"\n]*。)"', sec[sec.index("local SUN_FROM_JA = {"):sec.index("-- 確かめ用（DebugFruit から呼ぶ）")])
    assert said == ["餌台からこぼれた種が、芽を出した。", "餌台からこぼれた種から育った。",
                    "去年のひまわりが落とした種が、芽を出した。", "去年のひまわりが落とした種から育った。",
                    "Relocate で植え替えられる。", "ひまわりの芽。", "ひまわりの苗。", "葉が増えて、伸びてきている。",
                    "ひまわり。", "茎の先に、つぼみが付いている。", "ひまわり。", "大きな黄色い花が咲いている。",
                    "ひまわり。花が終わって、頭に種ができている。", "枯れたひまわり。頭の種が地面にこぼれて、春にまた芽を出す。"], said
    # 窓の文（2026-12-21 から、文の材料 textHooks.fact。静かにある個々の物の組）
    assert 'textHooks.fact(4, "plants", "庭には", "ひまわりが咲いている"' in sec and 'textHooks.fact(4, "plants", "庭では", "ひまわりが育っている"' in sec
    said = said + ["庭にはひまわりが咲いている。", "庭ではひまわりが育っている。"]
    for x in said:
        assert x in part or x == "ひまわり。", x
        for w in ("今のうち", "早く", "もうすぐ", "あと", "ください", "ましょう", "見逃", "まれ", "珍し", "短い", "だけ", "手入れ", "水", "世話", "香り", "匂い"):
            assert w not in x, (w, x)
    assert ('    elseif role == "Sunflower" then\n'
            '        return fruitHooks.sunflowerText and fruitHooks.sunflowerText(part) or "ひまわり。"') in lua
    # 持とうとしたとき: 据え付けの物の文（Climb で乗る）ではなく、植え替えを案内する
    assert 'if string.match(tostring(a2), "^Sunflower_%d+$") then' in lua
    assert "は地面に根を張っているので、持ち上げられない作りです。Relocate で植え替えられます（例: " in lua
    # 窓: 夜と、昼か夜か分からないときは書かない（庭の木の葉の文と同じ枝の中）
    window = lua[lua.index("textHooks.window = function(sky)"):lua.index("local pendingFrom = nil")]
    at = window.index("if fruitHooks.sunflowerWindow then add(fruitHooks.sunflowerWindow()) end")
    assert window.rindex("    if seen then", 0, at) > window.index("local seen = ")
    # 植え替えられる。場所は、この節が残す（並びの保存には入れない）
    assert "    FeedTable = true, Sunflower = true, " in lua
    assert 'part:GetAttribute("RenderRole") ~= "YuzuSprout" and part:GetAttribute("RenderRole") ~= "Sunflower" then' in lua
    assert "objectsExtra.sunflower = {" in sec and "return { counter = counter, plants = list, spills = seeds }" in sec

    # 柚月への説明には、先に書かない（芽が出た日に、物の説明で初めて分かる）
    ja = json.loads((APP / "_lang" / "ja.json").read_text(encoding="utf-8"))
    told = json.dumps(ja, ensure_ascii=False) + (world / "API.md").read_text(encoding="utf-8")
    for w in ("Sunflower", "こぼれ", "ひまわりの芽", "ひまわりが咲", "ひまわりが育"):
        assert w not in told, f"こぼれた種のひまわりのことを、先に説明へ書いています（{w}）"

    # 絵: 役 Sunflower を描く。段階か高さが替わったら作り直す
    assert "  if (role === 'Sunflower') return buildSpilledSunflower(entity, size)\n" in js
    assert "rr === 'Sunflower' ? `sun:${entity.attributes?.SunStage ?? ''}:${(entity.size || [])[1] ?? ''}:${entity.attributes?.Pecked ?? 0}`" in js
    build = js[js.index("function buildSpilledSunflower(entity, size) {"):js.index("// コスモス: 細い茎の先に")]
    for name in ("'sprout'", "'young'", "'bud'", "'bloom'", "'seed'"):
        assert name in build, name
    assert "seededRandom(`sunflower:${entity.attributes?.PropSeed || entity.name || entity.id}`)" in build

    # 道具の側: 芽が出た・去年の茎が無くなったを、そのとおりに書く。ほかの物の書き方は変えない
    sys.path.insert(0, str(APP))
    import _look as L

    def ent(name, pos, **attrs):
        return {"name": name, "position": pos, "attributes": attrs}

    def obs(ents):
        return {"player": {"position": [0, 2.6, 0], "attributes": {}}, "world": {"entities": ents}}

    sun = ent("Sunflower_1", [-3.4, 0.2, -14.7], RenderRole="Sunflower", SunStage="sprout",
              Description="ひまわりの芽。餌台からこぼれた種が、芽を出した。Relocate で植え替えられる。")
    rock = ent("Rock_1", [-12.5, 1.1, -19], RenderRole="Rock")
    block = ent("Block_3", [2.5, 0.5, -4.5], RenderRole="PickupObject")
    assert "- Sunflower_1 (-3.4, 0.2, -14.7) ひまわりの芽。餌台からこぼれた種が、芽を出した。" in L.overview(obs([sun, rock]), "- 柵")
    assert L.moved(obs([rock]), obs([sun, rock])) == ["Sunflower_1 (-3.4, 0.2, -14.7)（芽が出ました）"]
    assert L.moved(obs([sun, rock]), obs([rock])) == ["Sunflower_1（冬を越した茎が倒れて、土に戻りました。落とした種から、また芽が出ます）"]
    assert L.moved(obs([rock]), obs([rock, block])) == ["Block_3 (2.5, 0.5, -4.5)（新しく）"]
    assert L.moved(obs([rock, block]), obs([rock])) == ["Block_3（無くなりました）"]
    moved = dict(sun, position=[6.5, 0.2, -6.5])
    assert L.moved(obs([sun, rock]), obs([moved, rock])) == ["Sunflower_1 (-3.4, 0.2, -14.7)→(6.5, 0.2, -6.5)"]


def test_41_bucket_rain():
    """バケツの雨水（2026-11-22）: 外に置いた空のバケツに、雨の間、雨水がたまる。いっぱいになったら、汲んだ水と同じ。
    たまりきる前の雨水は、晴れた暖かい日に減る。いっぱいの水・汲んだ水は減らない。
    庭の中での流れと絵は、本物の庭でしか確かめられない（garden/garden_inputs.md「バケツの雨水」）。"""
    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    doc = (ROOT / "garden" / "garden_inputs.md").read_text(encoding="utf-8")
    part = doc[doc.index("### バケツの雨水"):doc.index("### 氷の殻（IceLantern）と折ったつらら")]

    # 速さと境目: 台本の値が、文書にも書いてある
    m = re.search(r"local RAIN = \{ per = \{ rain = ([\d.]+), heavy_rain = ([\d.]+), thunder = ([\d.]+), sleet = ([\d.]+) \}, "
                  r"dry = ([\d.]+), little = ([\d.]+), half = ([\d.]+) \}", lua)
    assert m, "RAIN の表が見つからない"
    rain, heavy, thunder, sleet, dry, little, half = [float(x) for x in m.groups()]
    assert (rain, heavy, thunder, sleet, dry, little, half) == (0.14, 0.45, 0.45, 0.07, 0.012, 0.15, 0.6)
    for v in ("0.14", "0.45", "0.07", "0.012", "0.15", "0.6"):
        assert v in part, v
    assert 0 < little < half < 1 and rain < heavy
    # 雪ではたまらない（表に無い key は、たまらない）
    assert "snow =" not in m.group(0)

    span = lua[lua.index("local function applySpan(rec, a, b)"):lua.index("local function refreshAll()")]
    # 雨の間だけたまる。口が上を向いたバケツだけ。家の中へ持って入っている間は、たまらない・減らない
    assert "local gain = RAIN.per[tostring(rec.key)]" in span
    assert "if bucketUpright(part) then level = level + gain * hours end" in span
    assert ('if kind == "Bucket" and part.Parent and part:GetAttribute("Water") ~= true and part:GetAttribute("AtHome") ~= true then\n'
            "                local level = bucketRain[part] or 0") in span
    # 減るのは、雨でない・10 度以上・晴れ・日が出ている間。対象は、まだいっぱいでないバケツだけ（Water ~= true の枝の中）
    assert ('if not gain and temp and temp >= 10 and (rec.sunny == true or rec.key == "clear") and (tonumber((skyBodies(mid))) or 0) > 0 then\n'
            "        dry = RAIN.dry * clampValue((temp - 5) / 15, 0.3, 1.5)") in span
    assert span.count("level - dry * hours") == 1
    # いっぱいになったら、汲んだ水と同じ（冷え込みは 0 から）
    assert ("                if level >= 1 then\n"
            "                    bucketRain[part] = nil\n"
            '                    part:SetAttribute("Water", true)\n'
            '                    setAttr(part, "FromRain", true)\n'
            "                    bucketCold[part] = 0\n"
            "                    filled[part] = true\n") in span
    # いっぱいになった区切りは、冷え込みを足さない（満ちたばかりのバケツに、もう薄い氷が張って見えないように。Codex 1 巡目）
    assert "                and not filled[part] then\n                local c = bucketCold[part] or 0" in span
    # 名前なしの Unmold は、雨水が途中のバケツを、水の入ったバケツより先に選ばない
    assert 'or nearestOf(player, function(p, k) return k == "Bucket" and p:GetAttribute("Water") == true end)' in lua
    assert "bucketRain[part] = level > 0 and level or nil" in span
    # 雨水を先に見てから、氷を見る
    assert span.index("local gain = RAIN.per") < span.index("if temp < -0.5 then")

    # 段階: 水が入りきる前だけ、雨水の量で分ける。水の入ったバケツの段階（water / thin / shell）は今までどおり
    stage = lua[lua.index("local function bucketStage(b)"):lua.index("local function isLit(part)")]
    assert ('    if b:GetAttribute("Water") ~= true then\n        local level = bucketRain[b] or 0\n'
            '        if level >= RAIN.half then return "half" end\n        if level >= RAIN.little then return "little" end\n'
            '        return "empty"\n    end\n    local c = bucketCold[b] or 0\n') in stage
    # 汲む・型から出す・片付けで、たまっていた量と印を消す
    assert ('    held:SetAttribute("Water", true)\n    bucketCold[held] = 0\n    bucketRain[held] = nil') in lua
    assert ('    bucket:SetAttribute("Water", false)\n    bucketCold[bucket] = nil\n    bucketRain[bucket] = nil\n'
            '    setAttr(bucket, "FromRain", false)') in lua
    assert "            bucketCold[part] = nil\n            bucketRain[part] = nil\n            litAt[part] = nil" in lua
    # 途中までたまったバケツを型から出そうとしたら、雨水の文を返す（「まだ凍っていません」ではなく）
    assert ('    if stage == "little" or stage == "half" then\n        setResult(player, "UnmoldFailed:Rain:" .. bucket.Name)\n        return') in lua
    # 残す・戻す
    assert "        item.rain = bucketRain[part] or 0 -- 丸めない" in lua and 'item.fromRain = part:GetAttribute("FromRain") == true' in lua
    assert ("        local rain = item.water ~= true and tonumber(item.rain) or 0\n"
            "        bucketRain[part] = rain > 0 and rain < 1 and rain or nil") in lua
    assert 'setAttr(part, "FromRain", item.water == true and item.fromRain == true)' in lua

    # 柚月が読む文
    said = ["ブリキのバケツ。底に、雨水が少したまっている。持って Scoop を送ると、池の水を汲める。持てる・置ける。",
            "ブリキのバケツ。雨水が、半分ほどたまっている。持って Scoop を送ると、池の水を汲める。持てる・置ける。",
            "雨水でいっぱいになったバケツ。外に置いておくと、冷え込んだときに外側から凍っていく。"]
    for x in said:
        assert lua.count('"' + x + '"') == 1 and x in doc, x
    # 窓の文（2026-12-22 から、空のバケツも書く。水がどこから来たかは書かない。凍ったところは替わったところ）
    things = lua[lua.index("textHooks.thingsWindow = function(sky, feederTaken, facts)"):lua.index("textHooks.window = function(sky)")]
    for row in ('{ "shell", 2, "は", "白く凍っている" }', '{ "thin", 2, "は", "水に薄い氷が張っている" }',
                '{ "water", 4, "には", "水が入っている" }', '{ "empty", 4, "の中は", "空に見える" }'):
        assert row in things, row
    win = ["外に置いたバケツは白く凍っている。", "外に置いたバケツは水に薄い氷が張っている。", "外に置いたバケツには水が入っている。",
           "外に置いたバケツの中は空に見える。"]
    for x in win:
        assert x in doc, x
    said = said + win
    rain_text = " には、雨水がたまっているところです。いっぱいになるか、持って Scoop で池の水を足すと、冷え込んだときに外側から凍っていきます。"
    assert rain_text in lua
    for x in said + [rain_text]:
        for w in ("今のうち", "早く", "もうすぐ", "あと", "ください", "ましょう", "見逃", "まれ", "珍し", "だけ", "蒸発", "減", "無くな", "こぼ", "世話"):
            assert w not in x, (w, x)
    # 窓: バケツがいくつかあって様子が違えば、様子ごとに書く（2026-12-21 から。それまでは凍ったバケツの文だけだった。Codex 1 巡目）
    # （2026-12-22 から、何も入っていないバケツも書く。底に少しの雨水は窓からは見えないので、何も入っていないのと同じ）
    assert ('local key = (st == "shell" and "shell") or (st == "thin" and "thin") or ((st == "water" or st == "half") and "water") or "empty"'
            in things)
    assert 'topic = "外に置いたバケツのうち" .. (textHooks.approx(n, "個")) .. sy[3]' in things  # 4 つからはおおよそ（2026-12-22 カノン）

    # 柚月への説明には、先に書かない（置いておいたバケツの説明が変わって、初めて分かる）
    ja = json.loads((APP / "_lang" / "ja.json").read_text(encoding="utf-8"))
    told = json.dumps(ja, ensure_ascii=False) + (world / "API.md").read_text(encoding="utf-8")
    for w in ("雨水", "FromRain"):
        assert w not in told, f"バケツの雨水のことを、先に説明へ書いています（{w}）"

    # 絵: 少し・半分ほどの水面の高さ
    assert "const y = stage === 'shell' ? h * 0.42 : stage === 'little' ? -h * 0.3 : stage === 'half' ? 0 : h * 0.36" in js
    assert "const color = stage === 'thin' ? 0xbfdcf0 : stage === 'shell' ? 0xeaf5fc : 0x5f9fd4" in js


def test_42_nest_box():
    """巣箱（2026-11-22）: 物置の巣箱を木の幹に掛けておくと、春に小鳥が入って、ひなを育てて巣立っていく年がある。
    庭の中での流れと絵は、本物の庭でしか確かめられない（garden/garden_inputs.md「巣箱」）。"""
    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    doc = (ROOT / "garden" / "garden_inputs.md").read_text(encoding="utf-8")
    part = doc[doc.index("## 巣箱（2026-11-22）"):doc.index("## 木の一年（2026-11-22）")]
    nest = lua[lua.index("-- 巣箱（2026-11-22"):lua.index("-- 冬の庭: 雪の足あと・軒のつらら・アイスキャンドル")]

    # 暦と段階: 台本の値が、文書にも書いてある
    assert "local NEST_FROM, NEST_UNTIL = 110, 150 -- 4月20日〜5月30日" in nest
    assert "local NEST_SETTLE = 2 * 86400" in nest
    m = re.search(r"local NEST_STAGES = \{ (.+?) \}\n", nest)
    stages = re.findall(r'\{ (\d+), "(\w+)" \}', m.group(1))
    assert stages == [("0", "look"), ("6", "build"), ("15", "sit"), ("29", "feed"), ("45", "peek"), ("49", "fledge"), ("52", "done")]
    for days, name in stages:
        assert f"`{name}`" in part and f"{days} 日" in part, (days, name)
    assert "4月20日〜5月30日" in part and "3 年に 2 年" in part
    # 姿の表に出てくる姿は、説明の文と絵の両方にある（屋根・穴のふち・顔・ひな・巣立ち）
    scenes = set(re.findall(r'"(\w+)"', nest[nest.index("local SCENES = {"):nest.index("-- 巣箱に入る鳥")]))
    assert scenes == {"hole", "roof", "none", "face", "chick", "chick_parent", "fledge"}
    for s in scenes - {"none"}:
        assert f"scene === '{s}'" in js, s
    # 鳥の種類は、庭に来る小鳥と同じ名前（絵は同じ形を使う）
    for kind in ("shijukara", "yamagara", "suzume", "gojukara"):
        assert f"    {kind} = {{ ja = " in nest and (world / "assets" / "animals" / f"{kind}.glb").exists(), kind

    # 始まる決まり: 巣箱ひとつに年に一度・暦の間だけ・掛けて 2 日たってから・この庭で初めての巣は必ず・そのあとは 3 年に 2 年
    start = nest[nest.index("local function mayStart(box, now)"):nest.index("local function start(box, now, kind)")]
    assert 'if tonumber(box:GetAttribute("NestYear")) == year then return false end' in start
    assert 'if day < NEST_FROM + hashOf(box.Name .. ":" .. year) % 10 or day > NEST_UNTIL then return false end' in start
    assert 'if now - (tonumber(box:GetAttribute("HungAt")) or now) < NEST_SETTLE then return false end' in start
    assert start.index("if not everNested then return true end") < start.index('% 3 ~= 0')
    # 始めるのは、木に掛かっていて・手に持っていなくて・置いている途中でない巣箱だけ
    assert ("            if tree and not isHeldNow(b) and not snowHooks.nest.placing(b) then\n"
            "                snap(b, tree)\n"
            "                if not inUse(b) and mayStart(b, now) then") in nest
    # 見回りは、巣箱ごとに失敗を受け止める。掛けた木が見つからないときも、掛けた先・巣の様子を消さない（Codex 1 巡目）
    tick = nest[nest.index("local function tick()"):nest.index("snowHooks.nest = {")]
    assert "        local ok, err = pcall(function()" in tick and "clearHang" not in tick and 'SetAttribute("NestAt", nil)' not in tick
    apply = nest[nest.index("local function apply(box)"):nest.index("local function createNestBox(name, pos)")]
    assert 'SetAttribute("NestAt", nil)' not in apply
    assert '    local shown = (tree and stage and stage ~= "done") and stage or ""' in apply
    # 説明は、絵と同じ属性から作る
    assert '    local stage = box:GetAttribute("NestStage") -- 絵と同じ値' in nest
    # 掛けてある巣箱の上には、物を置けない
    assert '        if boxes[part] and hungName(part) then return nil, "OnHung:" .. part.Name end' in nest
    # 物置にしまっても、巣立ちの記録は次に出した巣箱に付いて戻る
    assert "        snowHooks.nest.shelve(held)" in lua and "        if snowHooks.nest then snowHooks.nest.unshelve(obj) end" in lua
    # 空の並びに table.remove を呼ばない（庭ごと止まる。試しの庭で、巣箱を出した瞬間に止まった）
    unshelve = nest[nest.index("    unshelve = function(box)"):nest.index("    text = textOf,")]
    assert unshelve.index("if not boxes[box] or #shelf == 0 then return end") < unshelve.index("local rec = table.remove(shelf, #shelf)")
    assert "table.remove(shelf)" not in nest

    # 掛ける: 巣箱と木の組み合わせのときだけ。木ひとつに巣箱ひとつ
    assert "        if not boxes[block] or not isTree(part) then return nil end" in nest
    assert 'if other then return nil, "HangFull:" .. part.Name .. ":" .. other.Name end' in nest
    assert ("        if snowHooks.nest then\n"
            "            local hpos, hrot, hnear = snowHooks.nest.target(player, block, part)\n"
            "            if hpos then return hpos, hrot, hnear end\n"
            "            if hrot then return nil, hrot end\n") in lua
    assert "        local hung = snowHooks.nest.placed(block, findNamed(inputData.on))" in lua
    assert "                snowHooks.nest.afterPlace(p.block)" in lua
    # 小鳥が使っている間は、外せない（柚月の行動で巣がだめになる道筋を作らない）
    # 「掛けてあるか」は、巣箱に書いてある木の名前で見る（木が一時的に見つからない間も、外せないまま。Codex 2 巡目）
    assert ("        if boxes[block] and hungName(block) and inUse(block) then\n"
            '            return "NestInUse:" .. block.Name .. ":" .. kindOfNest(block)') in nest
    # 外したときに、巣の様子を消す道は無い（節のどこにも、確かめ用の nestReset のほかに NestAt を消す行が無い）
    assert nest.count('SetAttribute("NestAt", nil)') == 1 and "if d.nestReset then" in nest
    # 記録を、もう巣の様子を持っている巣箱に上書きしない。二度戻しても増やさない
    assert '        if box:GetAttribute("NestAt") ~= nil then return end' in nest
    assert "            for i = #shelf, 1, -1 do shelf[i] = nil end" in nest
    assert ("    if not why and snowHooks.nest then\n        why = snowHooks.nest.pickupCheck(block)") in lua
    assert "        snowHooks.nest.afterPickup(block)" in lua
    # 木を模様替えで動かすと、巣箱も一緒に動く。置き先の広さを見るときは、掛かっている巣箱を数えない
    assert "        for _, b in ipairs(snowHooks.nest.on(part.Name)) do table.insert(list, b) end" in lua
    assert "    if snowHooks.nest then snowHooks.nest.follow(part) end" in lua
    # 物置: 数を持つ（2 つ）。出す・しまう
    assert "local shedStock = { Block = 24, Crate = 6, Ball = 3, Bucket = 3, NestBox = 2 }" in lua
    assert '    if role == "NestBox" then return "NestBox" end' in lua
    assert '        obj = snowHooks.createNestBox(nextName("NestBox_"), at)' in lua
    # 残す・戻す
    for key in ("hungOn", "hungSide", "hungAt", "nestAt", "nestKind", "nestYear"):
        assert f"        item.{key} = " in nest, key
    assert "objectsExtra.nest = {" in nest and "return { ever = everNested, shelf = list }" in nest

    # 柚月が読む文
    said = ["%sが、巣箱を見に来ている。", "%sが、中に巣を作っている。", "%sが、中で卵を温めている。",
            "中で%sのひながかえって、親鳥が虫を運んでいる。", "%sのひなが、中で大きくなっている。", "%sのひなが、巣立った。",
            "いまは、穴のふちにつかまって、中をのぞいている。", "いまは、屋根の上にとまっている。",
            "いまは、苔をくわえて、穴のふちにつかまっている。", "いまは、苔をくわえて、屋根の上にとまっている。",
            "いまは、穴の奥に顔が見えている。", "いまは、もう一羽が屋根の上にとまっている。",
            "いまは、虫をくわえた親鳥が、穴のふちにつかまっている。", "いまは、虫をくわえた親鳥が、屋根の上にとまっている。",
            "いまは、穴から顔を出している。", "いまは、穴から顔を出していて、屋根の上には虫をくわえた親鳥がとまっている。",
            "いまは、巣箱の屋根の上に並んでいる。", "いまは、姿が見えない。",
            "小鳥が巣を作るための木の箱で、前に丸い穴が開いている。"]
    for x in said:
        assert nest.count('"' + x + '"') == 1 and x.replace("%s", "シジュウカラ（頭の黒い小鳥）") in part, x
    # 窓の文（2026-12-21 から、文の材料。生き物なので動いている物の組）
    win = [("木に掛けた巣箱には", "小鳥が来ている"), ("木に掛けた巣箱の穴からは", "ひなが顔を出している"),
           ("木に掛けた巣箱の屋根には", "巣立ったひなが並んでいる")]
    for t, b in win:
        assert nest.count(f'F(1, "tree", "{t}", "{b}")') == 1 and (t + b + "。") in part, (t, b)
    said = said + [t + b + "。" for t, b in win]
    results = [" の幹に掛けました。", " の幹には、もう ", " が掛かっています。ほかの木の幹にも掛けられます。",
               " の幹のまわりに物があって、掛ける所が空いていませんでした。ほかの木を on に指してみてください。",
               "が使っているところなので、木に掛けたままにしておく作りです。空いたら、また Pickup で外せます。",
               " は木の幹に掛けてあるので、蹴っても動かない作りです。",
               " は木の幹に掛けてあるので、上には物を載せられない作りです。地面や、ほかの物の上に置いてみてください。",
               "Place の on で木を指すと、幹に掛けられます（例: {\\\"do\\\": \\\"Place\\\", \\\"on\\\": \\\"Tree_1\\\"}）。"]
    for x in results:
        assert x in lua, x
    # 責める語・急がせる語・世話を頼む語・持っていない感覚（声・さえずり）を書かない。鳥が来なかったこと・空のことも書かない
    for x in said + results:
        for w in ("今のうち", "早く", "もうすぐ", "ましょう", "見逃", "まれ", "珍し", "世話", "掃除", "声", "さえず", "鳴", "空っぽ",
                  "来ません", "来なかった", "入っていない", "驚", "逃げ", "邪魔", "そっと", "注意"):
            assert w not in x, (w, x)

    # 柚月への説明には、先に書かない（いつ・どの鳥が・どう進むか。巣箱が何の箱かは、物の説明に出る）
    ja = json.loads((APP / "_lang" / "ja.json").read_text(encoding="utf-8"))
    told = json.dumps(ja, ensure_ascii=False) + (world / "API.md").read_text(encoding="utf-8")
    for w in ("ひな", "巣立", "卵を", "NestStage", "NestScene", "4月20日"):
        assert w not in told, f"巣箱で起きることを、先に説明へ書いています（{w}）"

    # 絵: 役 NestBox。姿が替わったら作り直す
    assert "  if (role === 'NestBox') return buildNestBox(entity, size)" in js
    assert ("rr === 'NestBox' ? `nest:${entity.attributes?.NestStage ?? ''}:${entity.attributes?.NestScene ?? ''}:"
            "${entity.attributes?.NestKind ?? ''}`") in js
    assert "const carry = stage === 'build' ? 'moss' : (stage === 'feed' || stage === 'peek') ? 'bug' : null" in js

    # 道具の側: 物置から出した・しまったと書く物に、巣箱を入れる
    look = (APP / "_look.py").read_text(encoding="utf-8")
    assert '_SHED_ITEM = re.compile(r"^(Block|CR_Box|Ball|Bucket|Candle|Seeds|NestBox|' in look


def test_43_leaf_piles():
    """落ち葉の山（2026-11-22）: 秋、木の下の落ち葉をひとかかえ持てる。置くと山になり、重ねると大きな山になる。
    置いておいた山は、雨・霜・雪・春（朽ちる・花が咲く・土に還る）で変わる。
    庭の中での流れと絵は、本物の庭でしか確かめられない（garden/garden_inputs.md「落ち葉の山」）。"""
    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    doc = (ROOT / "garden" / "garden_inputs.md").read_text(encoding="utf-8")
    part = doc[doc.index("## 落ち葉の山（2026-11-22）"):doc.index("## 畑と種まき（2026-11-23）")]
    sec = lua[lua.index("-- 落ち葉の山（2026-11-22"):lua.index("-- 畑と種まき（2026-11-23")]

    # 木の下から持てる数は、絵の側が木の下に落ち葉を描く段階（5 紅葉・6 散り・0 葉が無い）と同じ段階にだけある
    assert "local LEAF_AVAIL = { [5] = 2, [6] = 6, [0] = 6 }" in sec
    assert "Math.round((stage === 6 ? 90 : stage === 5 ? 26 : stage === 0 ? 46 : 0) * fallenLeft)" in js
    # 持っていった分だけ、木の下の葉の絵が減る（木の属性 FallenLeft。木の作り直しの鍵にも入れる）
    assert 'if tree:GetAttribute("FallenLeft") ~= frac then tree:SetAttribute("FallenLeft", frac) end' in sec
    assert ":${entity.attributes?.Sakura ?? ''}:${entity.attributes?.FallenLeft ?? ''}:" in js  # このあとに、霧氷の印が続く（test_46）
    # 木の下の落ち葉の物は、当たり判定も問い合わせも持たない（置く・歩く・模様替えを邪魔しない）
    carpet = sec[sec.index("local function applyCarpet(tree)"):sec.index("local function tick()")]
    for line in ("c.CanCollide = false", "c.CanQuery = false", "c.CanTouch = false", "c.Anchored = true"):
        assert line in carpet, line
    # 落ち葉の無い段階になったら、持っていった数を消す（次の秋は、また初めから）
    assert ('    if LEAF_AVAIL[tonumber(tree:GetAttribute("Leaf")) or -1] == nil and taken[tree.Name] ~= nil then\n'
            "        taken[tree.Name] = nil") in carpet
    # 桜のつぼみ・花・散りの間は、持てる数も 0（絵の側が落ち葉を描かない）
    assert 'if (tonumber(tree:GetAttribute("Sakura")) or 0) > 0 then avail = 0 end' in sec

    # 山: 8 まで重ねられる。大きさは重ねた数から決まる
    assert "local PILE_MAX = 8" in sec and "    return Vector3.new(w, 0.42 + 0.08 * (n - 1), w)" in sec
    assert "    local w = 0.9 + 0.22 * (n - 1)" in sec
    for v in ("0.9〜2.44", "0.42〜0.98", "8 まで"):
        assert v in part, v
    # 重ねるのは、置き始めたその場で（重ねる先が残っていて・手に持たれていなくて・8 を超えないとき）。
    # 置き終わりを待つと、その間に重ねる先が動いて、結果の文と食い違う（Codex 1 巡目）。重ねた名前を、重ねた先に残す（道具の側が読む）
    after = sec[sec.index("fruitHooks.leavesPlaced = function(block, target)"):sec.index("fruitHooks.leavesAfterPlace = function(block)")]
    assert "not isHeldNow(target)" in after and "amountOf(block) + amountOf(target) <= PILE_MAX" in after
    assert 'target:SetAttribute("Merged", table.concat(names, ","))' in after
    assert after.index("destroyBlock(block)") < after.index("resize(target, a + b)") < after.index('return "LeafMerge:"')
    assert "merging" not in sec
    # 持っていった数は、秋の年が替わったときにも消す（落ち葉の無い季節に、庭がずっと止まっていた年のため。Codex 1 巡目）
    # 秋の年は、本物の日付の月で決める（暦の日を 365 に丸めた値では決めない: うるう年の大みそかに前の年へ戻る。Codex 2 巡目）
    assert "    local key = d.year - (d.month < 7 and 1 or 0)" in sec
    # 見回りは木を見る前に、持つ動作は残りを見る前に、秋の年を合わせる
    tick0 = sec[sec.index("local function tick()"):sec.index("fruitHooks.leavesSpan = function(rec, hours, mid)")]
    assert tick0.index("syncSeason()") < tick0.index("pcall(applyCarpet, part)")
    pick = sec[sec.index("local function pickLeaves(player, inputData, walked)"):sec.index("fruitHooks.pickLeaves = function(player, inputData)")]
    assert pick.index("syncSeason()") < pick.index("local left, avail = remaining(tree)")
    assert '(avail > 0 and "taken" or "season")' in pick
    assert "return { counter = counter, season = season, taken = out }" in sec
    # 置き場所を戻し終える前は、木の下の落ち葉を持てない（同じ名前の山を先に作らない）
    assert '    if not objectsLoaded then\n' in sec and 'setResult(player, "PickupFailed:Loading")' in sec
    # 本体への差し込み
    for line in ("                and not (fruitHooks.pickLeaves and fruitHooks.pickLeaves(player, inputData)) then",
                 "    if fruitHooks.splitLeaves and fruitHooks.splitLeaves(player, block) then",
                 "        local full = fruitHooks.leavesTarget and fruitHooks.leavesTarget(block, part)",
                 "                fruitHooks.leavesAfterPlace(p.block)",
                 "    if fruitHooks.leavesFollow then fruitHooks.leavesFollow(part) end",
                 "    if fruitHooks.leavesSpan then pcall(fruitHooks.leavesSpan, rec, hours, mid) end"):
        assert line in lua, line

    # 天気と季節: 台本の値が、文書にも書いてある
    assert ("local WET = { per = { rain = 0.3, heavy_rain = 0.8, thunder = 0.8, sleet = 0.2 }, dry = 0.025, sunny = 4, shown = 0.5 }") in sec
    for v in ("雨 0.3", "0.8", "みぞれ 0.2", "0.025", "4 倍", "0.5 以上"):
        assert v in part, v
    assert "local MOLD_FROM, MOLD_AGE = 100, 30 * 86400" in sec and "local BLOOM_FROM, BLOOM_UNTIL = 115, 140" in sec
    assert "local GONE_FROM, GONE_UNTIL = 166, 264" in sec
    for v in ("4月10日", "30 日", "4月25日〜5月20日", "6月15日"):
        assert v in part, v
    # 朽ちるのは、雪が消えていると分かっているときだけ。土に還るのは、朽ちた落ち葉だけ（手に持っている物・家の中の物は残す）
    tick = sec[sec.index("local function tick()"):sec.index("fruitHooks.leavesSpan = function(rec, hours, mid)")]
    assert 'if stage ~= "mold" and clear and day >= MOLD_FROM and day < GONE_FROM and age >= MOLD_AGE then' in tick
    assert ('if stage == "mold" and ((day >= GONE_FROM and day <= GONE_UNTIL) or moldAge >= MOLD_KEEP) and not isHeldNow(pile)\n'
            '                    and pile:GetAttribute("AtHome") ~= true then') in tick
    assert "local MOLD_KEEP = 100 * 86400" in sec and "100 日" in part
    # 空の並びに table.remove を呼ばない（庭ごと止まる）。この節では table.remove を使わない
    assert "table.remove(" not in sec

    # 柚月が読む文
    said = ["落ち葉ひとかかえ。", "落ち葉の山。", "大きな落ち葉の山。", "茶色くなった葉。", "雪をかぶっている。", "葉のふちに、白く霜が降りている。",
            "雨に濡れて、しんなりしている。", "朽ちた落ち葉。土に還りかけている。",
            "あいだから、カタクリ（うす紫の花）とエゾエンゴサク（青い花）が咲いている。"]
    for x in said:
        assert sec.count('"' + x + '"') == 1 and x in part, x
    # 窓の文（2026-12-21 から、文の材料。木の下の落ち葉は、庭の木の一文 textHooks.treeWindow にまとめる）
    assert 'F(4, "plants", "朽ちた落ち葉のあいだには", "小さな花が咲いている"' in sec and 'F(4, "plants", "庭には", "落ち葉の山がある"' in sec
    assert "return out, carpet" in sec and "addAll(pileFacts)" in lua
    tw = lua[lua.index("textHooks.treeWindow = function(carpet)"):lua.index("textHooks.snowChange = function()")]
    assert 'local where = alone and "庭の木の下には" or "木の下には"' in tw and 'C(4, where .. "落ち葉が積もっている", where .. "落ち葉が積もり")' in tw
    said = said + ["朽ちた落ち葉のあいだには小さな花が咲いている。", "庭には落ち葉の山がある。", "庭の木の下には落ち葉が積もっている。"]
    more = [" の下に積もった落ち葉。Pickup で、ひとかかえ持てる。", " の下に積もった落ち葉。茶色くなっている。Pickup で、ひとかかえ持てる。",
            "持てる・置ける。ほかの落ち葉の上に置く（Place の on）と、ひとつの山になる。",
            "Pickup で、ひとかかえ分けて持てる。落ち葉を上に置く（Place の on）と、大きくなる。",
            "）。Place で置くと、落ち葉の山になります。ほかの落ち葉の上に置く（on）と、ひとつの山になります。",
            " に重ねました。ひとつの山になりました。", " から、落ち葉をひとかかえ分けて持ちました（",
            " は、いちばん大きな山になっています。持っている落ち葉は、beside で隣に置けます。",
            " の下の落ち葉は、もう集め終わっています。ほかの木の下の落ち葉も、同じように持てます。",
            " の下の落ち葉は、いまは雪の下にあります。雪が解けると、また出てきます。",
            " の下に落ち葉は積もっていませんでした。木の葉が散るころに、また積もります。"]
    for x in more:
        assert x in lua and x in part, x
    # 責める語・急がせる語・頼む語・持っていない感覚（香り・音）を書かない。数の決まりを、柚月の行動の回数として見せない
    for x in said + more:
        for w in ("今のうち", "早く", "もうすぐ", "ましょう", "ください", "見逃", "まれ", "珍し", "世話", "掃除", "香", "匂", "かさかさ", "音",
                  "上限", "制限", "回まで", "残り", "注意", "片付け"):
            assert w not in x, (w, x)

    # 柚月への説明には、先に書かない（落ち葉が積もる時期・持てる数・春の花）
    ja = json.loads((APP / "_lang" / "ja.json").read_text(encoding="utf-8"))
    told = json.dumps(ja, ensure_ascii=False) + (world / "API.md").read_text(encoding="utf-8")
    for w in ("落ち葉", "FallenLeaves", "LeafPile", "カタクリ", "エゾエンゴサク"):
        assert w not in told, f"落ち葉のことを、先に説明へ書いています（{w}）"

    # 絵: 役 FallenLeaves は何も描かない（葉は木の飾りが描く）。山は buildLeafPile
    assert "  if (role === 'FallenLeaves') return new THREE.Group()" in js
    assert "  if (role === 'LeafPile') return buildLeafPile(entity, size)" in js
    assert "rr === 'LeafPile' ? `pile:${entity.attributes?.Amount ?? 1}:${entity.attributes?.Tone ?? ''}:${entity.attributes?.Stage ?? ''}:" in js

    # 道具の側: 積もった・集め終わった・雪に埋もれた・重ねた・土に還ったを、そのとおりに書く。ほかの物の書き方は変えない
    sys.path.insert(0, str(APP))
    import _look as L

    def ent(name, pos, **attrs):
        return {"name": name, "position": pos, "attributes": attrs}

    def obs(ents):
        return {"player": {"position": [0, 2.6, 0], "attributes": {}}, "world": {"entities": ents}}

    rock = ent("Rock_1", [-12.5, 1.1, -19], RenderRole="Rock")
    fallen = ent("FallenLeaves_Tree_1", [-15, 0.06, -18], RenderRole="FallenLeaves", Absent=False, Why="season",
                 Description="Tree_1 の下に積もった落ち葉。Pickup で、ひとかかえ持てる。")
    gone = lambda why: dict(fallen, attributes=dict(fallen["attributes"], Absent=True, Why=why))  # noqa: E731
    assert "- FallenLeaves_Tree_1 (-15.0, 0.1, -18.0) Tree_1 の下に積もった落ち葉。Pickup で、ひとかかえ持てる。" in L.overview(obs([fallen, rock]), "- 柵")
    assert "FallenLeaves" not in L.overview(obs([gone("snow"), rock]), "- 柵")
    assert L.moved(obs([fallen, rock]), obs([gone("taken"), rock])) == ["FallenLeaves_Tree_1（集め終わりました）"]
    assert L.moved(obs([fallen, rock]), obs([gone("snow"), rock])) == ["FallenLeaves_Tree_1（雪に埋もれて、見えなくなりました）"]
    assert L.moved(obs([fallen, rock]), obs([gone("season"), rock])) == ["FallenLeaves_Tree_1（土に還りました）"]
    assert L.moved(obs([gone("snow"), rock]), obs([fallen, rock])) == ["FallenLeaves_Tree_1 (-15.0, 0.1, -18.0)（雪の下から出てきました）"]
    assert L.moved(obs([gone("season"), rock]), obs([fallen, rock])) == ["FallenLeaves_Tree_1 (-15.0, 0.1, -18.0)（木の下に、落ち葉が積もりました）"]
    p1 = ent("LeafPile_1", [-11, 0.3, -14], RenderRole="LeafPile", Amount=1)
    p2 = ent("LeafPile_2", [-9, 0.3, -14], RenderRole="LeafPile", Amount=1)
    grown = dict(p1, attributes=dict(p1["attributes"], Amount=2, Merged="LeafPile_2"))
    assert L.moved(obs([p1, p2, rock]), obs([grown, rock])) == ["LeafPile_2（LeafPile_1 に重ねました）"]
    assert L.moved(obs([p1, rock]), obs([rock])) == ["LeafPile_1（土に還りました）"]
    assert L.moved(obs([rock, p1]), obs([rock])) != ["LeafPile_1（無くなりました）"]


def test_44_field():
    """畑と種まき（2026-11-23）: 庭の畑（Field）の上に種を置いておくと、暖かくなったころに芽を出す。
    ひまわり・朝顔・かぼちゃ。かぼちゃは実が残り、ひまわりと朝顔は種を落として、次の年も芽を出す。
    庭の中での流れと絵は、本物の庭でしか確かめられない（garden/garden_inputs.md「畑と種まき」）。"""
    import datetime

    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    doc = (ROOT / "garden" / "garden_inputs.md").read_text(encoding="utf-8")
    part = doc[doc.index("## 畑と種まき（2026-11-23）"):doc.index("## 木の一年（2026-11-22）")]
    sec = lua[lua.index("-- 畑と種まき（2026-11-23"):lua.index("-- 冬の庭: 雪の足あと・軒のつらら・アイスキャンドル")]

    # 大きさと場所: 台本の値が、絵と文書にもある（株の育つ場所・かぼちゃの実の場所は、台本と絵で同じ値）
    assert "local FIELD_SIZE = Vector3.new(5.0, 0.5, 2.2)" in sec and "5.0 × 0.5 × 2.2" in part
    assert "local SLOT_X = { -1.8, -0.6, 0.6, 1.8 }" in sec and "const FIELD_SLOT_X = [-1.8, -0.6, 0.6, 1.8]" in js
    assert "local FRUIT_Z = { 0.72, -0.72 }" in sec and "const FIELD_FRUIT_Z = [0.72, -0.72]" in js
    assert "local FIELD_HOME = { -9, -10 }" in sec and "(-9, -10)" in part
    # 株の箱は細い（幅 0.4 まで。株が 4 つ育っていても、その間や手前に種を置けるように）
    widths = [float(w) for w in re.findall(r'ja = "[^"]+", width = ([\d.]+)', sec)]
    assert len(widths) == 3 and max(widths) <= 0.4, widths

    # 段階: 台本の日が、文書の表にも日付で書いてある。段階の名前は、絵と説明の両方にある
    crops = sec[sec.index("local CROPS = {"):sec.index("local SEED_CROP = {")]
    stages = re.findall(r'\{ (\d+), "(\w+)", [\d.]+ \}', crops)
    assert len(stages) == 19, stages
    for day, name in stages:
        d = datetime.date(2027, 1, 1) + datetime.timedelta(days=int(day) - 1)
        assert f"{name} " in part and f"（{d.month}月{d.day}日）" in part, (day, name)
        assert f"'{name}'" in js and (f"        {name} = \"" in sec or name == "bloom"), name
    assert "local AGE_CAP = { { 12, 1 }, { 30, 2 }, { 48, 3 } }" in sec
    for v in ("12 日", "30 日", "48 日"):
        assert v in part, v

    # 芽を出す決まり: 畑の上に置いて 2 日・時期の始まり（＋種ごとのずらし）〜7月8日・雪が消えていると分かっているとき
    assert "local SOW_SETTLE = 2 * 86400" in sec and "local SPROUT_UNTIL = 189" in sec
    assert "2 日たつ" in part and "7月8日" in part
    tick = sec[sec.index("local function tick()"):sec.index("-- 種が、いつ芽を出すか（柚月が読む文のため）")]
    assert "    local clear = cover ~= nil and cover < SNOW_HIDE_FROM" in tick and "    if clear and day <= SPROUT_UNTIL then" in tick
    assert "            if crop and day >= crop.stages[1][1] + shift and now - since >= SOW_SETTLE then" in tick
    # 先に置いた種から順に場所を取る（まだ芽を出せない種も、場所は取っておく）
    assert tick.index("local slot = freeSlot(e.lx, claimed)") < tick.index("if crop and day >= crop.stages[1][1] + shift")
    # 株ができたときだけ、種を無くす。無くした種の名前を残す（道具の側が読む）
    made = tick[tick.index("                    if plant then\n                        table.insert(sprouted, 1, seed.Name)"):]
    assert "destroyBlock(seed)" in made and tick.count("destroyBlock(") == 1
    assert 'if f:GetAttribute("Sprouted") ~= text then f:SetAttribute("Sprouted", text) end' in sec
    # 枯れた株を土に還す前に、まだの種と実を済ませる。置く所がふさがっている間は、株を残す
    assert "        if not harvest(s, \"dry\") then\n            plants[s] = nil\n            s:Destroy()" in tick
    assert "local OLD_DAYS = 270" in sec and "local CLEAR_FROM = 100" in sec and "local FORCE_DAYS = 330" in sec
    for v in ("4月10日", "270 日", "330 日"):
        assert v in part, v
    # 空の並びに table.remove を呼ばない（庭ごと止まる）: この節の table.remove は、どれも場所を指す
    for m in re.finditer(r"table\.remove\(([^)]*)\)", sec):
        assert "," in m.group(1), m.group(0)

    # 数えるのは、畑の上の種だけ（手に持っている種・家の中の種・ほかの物に載った種は数えない）
    on = sec[sec.index("local function seedsOnField()"):sec.index("local function plantAt(slot)")]
    # 止まっている種だけ（置いている途中の種・投げられて畑の上を飛んでいる種は数えない。Codex 1 巡目）
    assert ('if part:GetAttribute("AtHome") ~= true and not heldNow(part) and not placingNow(part)\n'
            "                        and part.AssemblyLinearVelocity.Magnitude < 0.5 then") in on
    # 土の上か、数えた種の上に載っている種だけ（宙にある種は数えない。Codex 2 巡目）。
    # 宙にある種は、数えないだけで、「数えなかった種」の並びには入れない（重ねた上の種を数え落とさない。Codex 3 巡目）
    assert "            local rests = bottom <= top + 0.15" in on and "            if not rests then floating = true end" in on
    assert ("        if blocked then\n            table.insert(notOnField, s.part)\n        elseif not floating then\n"
            "            table.insert(list, s)\n        end") in on
    assert 'local SEED_CROP = { Seeds = "sunflower", AsagaoSeeds = "asagao", PumpkinSeeds = "pumpkin" }' in sec

    # 畑は、置き場所が決まるまで地面の下に置く（決めておいた所の物を押しのけない）。当たりを切り替える形にしない。
    # 保存に畑の分があるときは、物を放す前に上げる（上の種が落ちない）
    assert 'placeStatic("Field", FIELD_SIZE, Vector3.new(FIELD_HOME[1], PARK_Y, FIELD_HOME[2]), "Field"' in sec
    assert sec.count("CanCollide = false") == 1 and "    s.CanCollide = false" in sec and "CanCollide = true" not in sec
    restore = sec[sec.index("    restore = function(v)"):sec.index("-- 確かめ用（DebugFruit から呼ぶ）")]
    assert restore.index("placed = true") < restore.index("if f then raise(f) end") < restore.index('if type(v) ~= "table" then return end')
    assert "地面の下" in part and "押し出された" in part
    # 空いている所が無ければ、畑を出さずに待つ（ふさがっている所へは出さない。Codex 1 巡目）。出るまで、見回りのたびに試す
    settle = sec[sec.index("local function settle()"):sec.index("local function refresh()")]
    assert settle.index("if not found then return end") < settle.index("f.CFrame = CFrame.new(x, FIELD_SIZE.Y / 2, z)") < settle.index("ready = true")
    assert "        if not ready then pcall(settle) end\n        local ok, err = pcall(tick)" in sec
    # 空いている所は、芝生の中を升目で探す（線の上だけを見ない。Codex 2 巡目）
    assert "            for cx = -16, 16 do\n                for cz = -21, 6 do" in settle
    assert 'if type(v) ~= "table" or v.placed ~= false then' in restore
    # 模様替え: 上に載っている物は、高さを問わず付いてくる（傾きも、そのまま）
    top = sec[sec.index("local function onTop(f)"):sec.index("fruitHooks.fieldRiders = function(part)")]
    assert "and part.Position.Y > top\n" in top and "SEEDS_MAX_UP" not in top
    assert "                and (part.Anchored or part.AssemblyLinearVelocity.Magnitude < 0.5) then" in top
    # 付いてくるのは、土に載っている物と、その上に積んである物だけ（畑の上を飛んでいる物は運ばない。Codex 2 巡目）
    assert "        local rests = c.inside and c.bottom <= top + 0.2" in top and "                if math.abs(c.bottom - o.top) <= 0.2" in top
    assert "CFrame.fromOrientation(it.rx, it.ry + turned, it.rz)" in sec
    # いま置いた種は、自分を「先にまいた種」に数えない。置いて 2 日たつ日が時期の間のときだけ「支度をしている」
    assert 'sowState(cropKey, nil, block.Name)' in sec and "if day >= crop.stages[1][1] and day + wait <= SPROUT_UNTIL then return \"soon\" end" in sec
    # 落とした印・実った印は、保存にも残す
    assert "    local wait = math.floor(((nowT + JST_OFFSET) % 86400 + remain) / 86400)" in sec
    # 前の見回りで見た場所も、保存に残す（置き直した直後に起動し直しても、数え直せるように。Codex 2 巡目）
    assert "if tonumber(p.lx) and tonumber(p.lz) then sownPos[p.name] = { tonumber(p.lx), tonumber(p.lz) } end" in sec
    assert 'objectKinds.AsagaoSeeds.extra, objectKinds.AsagaoSeeds.restore = keepMark("DroppedBy", "droppedBy")' in sec
    assert 'objectKinds.Pumpkin.extra, objectKinds.Pumpkin.restore = keepMark("GrownOn", "grownOn")' in sec

    # 本体への差し込み
    for line in ("            local fpos, frot, fnear = fruitHooks.fieldTarget(player, block, part)",
                 "        local sownNote = fruitHooks.fieldPlaced(block, findNamed(inputData.on))",
                 "        return fruitHooks.fieldText and fruitHooks.fieldText(part) or nil",
                 '        local sownText = role == "Seeds" and fruitHooks.fieldSeedText and fruitHooks.fieldSeedText(part) or nil',
                 "    FeedTable = true, Sunflower = true, Field = true, GardenLamp = true }",
                 "        for _, b in ipairs(fruitHooks.fieldRiders(part)) do table.insert(list, b) end",
                 "    local fieldCarry = fruitHooks.fieldCarry and fruitHooks.fieldCarry(part) or nil",
                 "    if fieldCarry then fieldCarry() end",
                 '            setResult(player, "RelocateFailed:WithField:" .. part.Name)',
                 "        obj = fruitHooks.createFieldSeeds(nextName(what .. \"_\"), at, what)",
                 '    if role == "AsagaoSeeds" or role == "PumpkinSeeds" then return role end',
                 "        if fruitHooks.fieldWindow then addAll(fruitHooks.fieldWindow()) end",
                 "    if fruitHooks.fieldDebug then fruitHooks.fieldDebug(d) end"):
        assert line in lua, line
    # 朝顔の種・かぼちゃの種は、数を持たない（ひまわりの種と同じ。「出せない」行き止まりを作らない）
    assert "local UNCOUNTED = { Candle = true, Seeds = true, AsagaoSeeds = true, PumpkinSeeds = true }" in lua
    assert '["朝顔の種"] = "AsagaoSeeds"' in lua and '["かぼちゃの種"] = "PumpkinSeeds"' in lua

    # 柚月が読む文: 台本にあって、文書にも書いてある
    said = ["畑。木の枠に土を入れてあって、株の育つ場所が 4 つある。", "種がまいてある。",
            "物置の種（TakeOut の Seeds・AsagaoSeeds・PumpkinSeeds）を上に置いておくと、暖かくなったころに芽を出す。",
            "Relocate で場所や向きを変えられる（株も一緒に動く）。",
            "土の中で、芽を出す支度をしている。", "春、暖かくなったころに芽を出す。",
            "畑の 4 つの場所は、いま株が育っている。この種は、次の春に芽を出す。",
            "畑の 4 つの場所は、先にまいた種が使う。この種は、場所が空いたら芽を出す。先にまいた種を Pickup で持っていくと、場所が空く。",
            "ひまわりの芽。畑にまいた種が、芽を出した。", "ひまわりの苗。葉が増えて、伸びてきている。", "ひまわり。茎の先に、つぼみが付いている。",
            "ひまわり。大きな黄色い花が咲いている。", "ひまわり。花が終わって、頭に種ができている。",
            "枯れたひまわり。種を落として、冬を越す。春には土に還る。", "冬を越して、春には土に還る。",
            "朝顔の芽。畑にまいた種が、芽を出した。", "朝顔。つるが伸びて、支柱に巻き付き始めている。",
            "朝顔。つるが支柱の上まで伸びて、つぼみが付いている。", "朝顔。今日の花は、もうしぼんでいる。朝顔の花は、朝のうちに開く。",
            "朝顔。花が終わって、丸い実の中に種ができている。", "枯れた朝顔のつる。種を落として、冬を越す。春には土に還る。",
            "かぼちゃの芽。畑にまいた種が、芽を出した。", "かぼちゃ。大きな葉を広げて、つるが伸びてきている。",
            "かぼちゃ。つるに、黄色い花が咲いている。", "かぼちゃ。つるに、小さな緑の実が付いている。",
            "かぼちゃ。実が大きくなって、色づき始めている。", "かぼちゃのつる。実が熟した。葉が黄色くなってきている。",
            "枯れたかぼちゃのつる。春には土に還る。", "畑（Field）を Relocate すると、一緒に動く。",
            "かぼちゃ。畑で実った。持てる・置ける・投げられる・蹴れる。"]
    for x in said:
        assert x in sec and x in part, x
    # 窓の文（2026-12-21 から、文の材料。静かにある個々の物の組）
    assert 'F(4, "plants", "畑では", "かぼちゃの実が育っている"' in sec and "畑ではかぼちゃの実が育っている。" in part
    said = said + ["畑ではかぼちゃの実が育っている。"]
    more = ["を出して、手に持ちました。畑（Field）の上に置いておくと、暖かくなったころに芽を出します（例",
            "を、畑にまきました。", "は畑に根を張っているので、持ち上げられない作りです。畑（Field）を Relocate すると、一緒に動きます（例",
            " は畑に植わっています。畑（Field）を Relocate すると、一緒に動きます（例"]
    for x in more:
        assert x.replace("を出して", "）を出して") in lua or x in lua, x
    for x in ("を出して、手に持ちました。畑（Field）の上に置いておくと、暖かくなったころに芽を出します（例つき）",
              "を、畑にまきました。", "は畑に根を張っているので、持ち上げられない作りです。畑（Field）を Relocate すると、一緒に動きます（例つき）",
              "は畑に植わっています。畑（Field）を Relocate すると、一緒に動きます（例つき）"):
        assert x in part, x
    # 責める語・急がせる語・頼む語・持っていない感覚（香り・音）を書かない。数の決まりを、柚月の行動の回数として見せない。
    # 空の畑のこと（何も植わっていない・まいていない）を書かない
    for x in said + more:
        for w in ("今のうち", "早く", "もうすぐ", "もうじき", "ましょう", "ください", "見逃", "珍し", "世話", "水やり", "香", "匂", "音",
                  "上限", "制限", "回まで", "注意", "何も植", "まいていない", "空っぽ"):
            assert w not in x, (w, x)

    # 柚月への説明には、先に書かない（畑は、本番の庭に出てから入れる。芽の時期・花・実・種を落とすことは、入れるときも書かない）
    ja = json.loads((APP / "_lang" / "ja.json").read_text(encoding="utf-8"))
    told = json.dumps(ja, ensure_ascii=False) + (world / "API.md").read_text(encoding="utf-8")
    # 2026-11-23: 畑が本番の庭に出たので、畑・種・巣箱の出し方と置き方を説明に入れた。芽の時期・花・実・種を落とすことは、入れていない
    for w in ("Pumpkin_", "PumpkinVine", "Asagao_", "FieldSunflower", "朝顔の花", "かぼちゃの実", "種を落と", "朝のうち", "5月2"):
        assert w not in told, f"畑で起きることを、先に説明へ書いています（{w}）"
    help_text = "\n".join(ja["gd_help"])
    for w in ('{"do": "TakeOut", "what": "AsagaoSeeds"}', '{"do": "TakeOut", "what": "PumpkinSeeds"}', '{"do": "TakeOut", "what": "NestBox"}',
              '- 畑（Field）: 最初の並びでは (-9, -10) のあたり。', '{"do": "Place", "on": "Field"}', "餌台・畑・庭園灯を、別の場所へ動かす。",
              "変わるのは二つだけです。", "- 巣箱（NestBox）: 物置から出して、庭の木を指して置く"):
        assert w in help_text, w

    # 絵
    for line in ("  if (role === 'Field') return buildField(entity, size)",
                 "  if (role === 'FieldPlant') return buildFieldPlant(entity, size)",
                 "  if (role === 'AsagaoSeeds' || role === 'PumpkinSeeds') return buildCropSeeds(entity, size, role)",
                 "  if (role === 'Pumpkin') return buildPumpkin(entity, size)",
                 "rr === 'FieldPlant' ? `crop:${entity.attributes?.Crop ?? ''}:${entity.attributes?.CropStage ?? ''}:${entity.attributes?.Open ? 1 : 0}:"):
        assert line in js, line
    # 絵の側に、同じ名前の関数を二つ作らない（組み立てが止まる）
    for fn in ("buildField", "buildCropSeeds", "pumpkinFruit", "buildPumpkin", "buildFieldPlant", "buildAsagao", "buildPumpkinVine"):
        assert js.count(f"function {fn}(") == 1, fn

    # 道具の側: 芽が出た・種が芽を出した・種を落とした・実が熟した・土に還ったを、そのとおりに書く。ほかの物の書き方は変えない
    sys.path.insert(0, str(APP))
    import _look as L

    def ent(name, pos, **attrs):
        return {"name": name, "position": pos, "attributes": attrs}

    def obs(ents):
        return {"player": {"position": [0, 2.6, 0], "attributes": {}}, "world": {"entities": ents}}

    field0 = ent("Field", [-9, 0.25, -10], RenderRole="Field", Sprouted="")
    field1 = ent("Field", [-9, 0.25, -10], RenderRole="Field", Sprouted="AsagaoSeeds_1")
    seed = ent("AsagaoSeeds_1", [-10.8, 0.62, -10], RenderRole="AsagaoSeeds")
    plant = ent("Asagao_1", [-10.8, 0.63, -10], RenderRole="FieldPlant", Crop="asagao", CropStage="sprout")
    assert L.moved(obs([field0, seed]), obs([field1, plant])) == ["Asagao_1 (-10.8, 0.6, -10.0)（畑で芽が出ました）",
                                                                 "AsagaoSeeds_1（畑で芽を出しました）"]
    # 同じ間に別の物を物置へしまっていても、芽を出した種は「芽を出しました」。芽を出していない種は「物置にしまいました」
    assert L.moved(obs([field0, seed]), obs([field1, plant]), shed_steps=("putaway",))[1] == "AsagaoSeeds_1（畑で芽を出しました）"
    assert L.moved(obs([field0, seed]), obs([field0]), shed_steps=("putaway",)) == ["AsagaoSeeds_1（物置にしまいました）"]
    assert L.moved(obs([field0]), obs([field0, seed]), shed_steps=("takeout",)) == ["AsagaoSeeds_1 (-10.8, 0.6, -10.0)（物置から出して）"]
    dropped = ent("AsagaoSeeds_2", [-10.8, 0.62, -10], RenderRole="AsagaoSeeds", DroppedBy="Asagao_1")
    assert L.moved(obs([field0, plant]), obs([field0, plant, dropped])) == ["AsagaoSeeds_2 (-10.8, 0.6, -10.0)（Asagao_1 が、種を落としました）"]
    sunseed = ent("Seeds_3", [-8.4, 0.62, -10], RenderRole="Seeds", DroppedBy="FieldSunflower_1")
    assert L.moved(obs([field0]), obs([field0, sunseed])) == ["Seeds_3 (-8.4, 0.6, -10.0)（FieldSunflower_1 が、種を落としました）"]
    fruit = ent("Pumpkin_1", [-9.6, 0.77, -9.28], RenderRole="Pumpkin", GrownOn="PumpkinVine_1")
    assert L.moved(obs([field0]), obs([field0, fruit])) == ["Pumpkin_1 (-9.6, 0.8, -9.3)（PumpkinVine_1 の実が熟しました）"]
    assert L.moved(obs([field0, plant]), obs([field0])) == ["Asagao_1（冬を越して、土に還りました）"]
    # こぼれた種のひまわり（Sunflower_N）と、動物が食べた種の書き方は、前のまま
    table = ent("FeedTable", [-2, 0.65, -14.5], RenderRole="FeedTable", Eaten="Seeds_1")
    eaten = ent("Seeds_1", [-2, 1.4, -14.5], RenderRole="Seeds")
    assert L.moved(obs([table, eaten, field0]), obs([table, field0])) == ["Seeds_1（庭に来た動物が食べました）"]
    spilled = ent("Sunflower_1", [-3, 0.2, -13], RenderRole="Sunflower")
    assert L.moved(obs([field0]), obs([field0, spilled])) == ["Sunflower_1 (-3.0, 0.2, -13.0)（芽が出ました）"]


def test_45_hill_fields_and_mountains():
    """丘の畑と遠くの山並み（2026-11-23）: 野原の外の丘の畑の姿と、遠くの山並みの雪が、暦で替わる。
    暦は台本、形と色は絵の側。絵は、本物の庭でしか確かめられない（garden/garden_inputs.md「丘の畑と遠くの山並み」）。"""
    import datetime
    import math
    import re

    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    doc = (ROOT / "garden" / "garden_inputs.md").read_text(encoding="utf-8")
    part = doc[doc.index("## 丘の畑と遠くの山並み（2026-11-23）"):doc.index("## 空と地面に起きること（2026-11-23）")]
    sec = lua[lua.index("-- 丘の畑と山の雪（2026-11-23"):lua.index("-- 空と地面に起きること（2026-11-23")]
    date = lambda n: datetime.date(2027, 1, 1) + datetime.timedelta(days=n - 1)

    # 丘の畑の暦: 作物は 6 つ。台本の日が、文書の表にも日付で書いてあり、姿の色が絵の表にある
    cal = sec[sec.index("fruitHooks.HILL_CALENDAR = {"):sec.index("fruitHooks.hillFields = function()")]
    crops = {}
    for name, body in re.findall(r'\{ "(\w+)", (.+) \},\n', cal):
        crops[name] = [(int(d), st) for d, st in re.findall(r'\{ (\d+), "(\w+)" \}', body)]
    assert list(crops) == ["wheat", "wheat2", "potato", "beet", "soba", "lavender"], list(crops)
    looks = js[js.index("const HILL_CROP_LOOKS = {"):js.index("const HILL_CROPS = Object.keys(HILL_CROP_LOOKS)")]
    for name, steps in crops.items():
        assert [d for d, _ in steps] == sorted(d for d, _ in steps), name
        row = [x for x in part.split("\n") if x.startswith(f"  | {name}（")]
        assert len(row) == 1, name
        line = [x for x in looks.split("\n") if x.startswith(f"  {name}: {{")]
        assert len(line) == 1, name
        for d, st in steps:
            assert f"{st}（{date(d).month}月{date(d).day}日" in row[0], (name, d, st)
            assert re.search(rf"\b{st}: (0x[0-9a-f]{{6}}|HILL_SOIL)", line[0]), (name, st)

    # 台本の数え方を写して、端の日を確かめる（表のいちばん早い日より前は、いちばん後ろの姿）
    assert ("        local stage = crop[#crop][2]\n        for i = 2, #crop do\n"
            "            if d >= crop[i][1] then stage = crop[i][2] end") in sec

    def stage(name, day):
        d = (day - 1) % 365 + 1
        st = crops[name][-1][1]
        for a, b in crops[name]:
            if d >= a:
                st = b
        return st
    yd = lambda m, d: datetime.date(2027, m, d).timetuple().tm_yday
    assert [stage("wheat", yd(*x)) for x in [(1, 1), (4, 14), (4, 15), (7, 15), (7, 31), (8, 1), (9, 20), (12, 31)]] \
        == ["sprout", "sprout", "green", "gold", "gold", "stubble", "sprout", "sprout"]
    assert stage("wheat2", yd(9, 12)) == "mustard" and stage("wheat2", yd(1, 1)) == "soil" and stage("wheat2", yd(7, 20)) == "gold"
    assert stage("potato", yd(6, 28)) == "flower" and stage("potato", yd(7, 15)) == "green" and stage("potato", yd(3, 1)) == "soil"
    assert stage("soba", yd(7, 25)) == "flower" and stage("lavender", yd(7, 5)) == "flower" and stage("lavender", yd(8, 5)) == "rest"
    assert stage("beet", 366) == "soil" and stage("lavender", 1) == "rest"

    # 山の雪の暦: 文書の表と同じ。9月25日に一晩で頂が白くなる。0〜1 の間
    snow = [(int(a), float(b)) for a, b in re.findall(r"\{ (\d+), ([\d.]+) \}", re.search(r"fruitHooks\.MOUNTAIN_CALENDAR = \{\n(.+?)\n\}\n", sec, re.S).group(1))]
    assert snow == [(1, 1), (yd(4, 15), 1), (yd(6, 1), 0.62), (yd(7, 1), 0.3), (yd(7, 25), 0.08), (yd(8, 5), 0),
                    (yd(9, 24), 0), (yd(9, 25), 0.2), (yd(10, 15), 0.45), (yd(11, 8), 0.9), (yd(11, 30), 1), (366, 1)], snow
    assert f"fruitHooks.MOUNTAIN_FIRST_SNOW = {yd(9, 25)} " in sec
    for d, v in snow[2:-2]:
        if v not in (0, 1):
            assert f"| {v:g} | {date(d).month}月{date(d).day}日（{d}" in part, (d, v)

    def mount(day):
        d = (day - 1) % 365 + 1
        for a, b in zip(snow, snow[1:]):
            if a[0] <= d < b[0]:
                return math.floor((a[1] + (b[1] - a[1]) * (d - a[0]) / (b[0] - a[0])) * 100 + 0.5) / 100
        return 1
    assert [mount(yd(*x)) for x in [(1, 1), (4, 15), (8, 5), (9, 24), (9, 25), (11, 30), (12, 31)]] == [1, 1, 0, 0, 0.2, 1, 1]
    assert mount(366) == 1 and all(0 <= mount(d) <= 1 for d in range(1, 367))
    assert all(mount(d) >= mount(d - 1) for d in range(yd(9, 25), 366)) and all(mount(d) <= mount(d - 1) for d in range(2, yd(9, 24)))

    # 空に載せる（nil の名前は書かない決まりなので、表にも入れる）。遠くが見えるかは、天気と昼夜で決める
    for line in ("HillFields = fruitHooks.hillFields and fruitHooks.hillFields() or nil,",
                 "MountainSnow = fruitHooks.mountainSnow and fruitHooks.mountainSnow() or nil,",
                 "FarSeen = fruitHooks.farSeen and fruitHooks.farSeen(w, dayPhase) or nil,",
                 '    "HillFields", "MountainSnow", "FarSeen", -- 丘の畑と山の雪\n'):
        assert line in lua, line
    seen = sec[sec.index("fruitHooks.farSeen = function(w, dayPhase)"):sec.index("fruitHooks.HILL_PHRASES = {")]
    assert seen.index('if dayPhase == "night" then\n        return "none"') < seen.index('if key == "clear" then\n        return "all"') \
        < seen.index('elseif key == "cloudy" then\n        return "hills"') < seen.index('return "none"\nend')

    # 柚月が読む文: 空に載っている値を見る。雪に隠れている間・見えない間は付かない。責める語・急がせる語・誘う語は無い
    phr = sec[sec.index("fruitHooks.hillPhrases = function(windowOnly)"):sec.index("fruitHooks.mountainLook = function()")]
    assert 'if type(text) ~= "string" or skyNow.FlowersHidden == true then\n        return out' in phr
    assert 'if skyNow.FarSeen ~= "all" and skyNow.FarSeen ~= "hills" then\n        return out' in phr
    assert 'if not m or skyNow.FarSeen ~= "all" then\n        return nil' in sec
    table = sec[sec.index("fruitHooks.HILL_PHRASES = {"):sec.index("fruitHooks.hillPhrases = function(windowOnly)")]
    rows = re.findall(r'\{ "(\w+)", "(\w+)", "([^"]+)", (true|false) \}', table)
    assert len(rows) == 13, rows
    for crop, st, text, _ in rows:
        assert st in [s for _, s in crops[crop]], (crop, st)
        assert f"| {text} |" in part, text
    said = [t for _, _, t, _ in rows] + re.findall(r'"([^"]*。)"', sec[sec.index("fruitHooks.farText = function()"):])
    assert "東から南にかけての遠くに、山並みが見える。" in said and len(said) >= 18, said
    # 窓の文（2026-12-21 から、文の材料。頂が白くなったその日と次の日は「替わったところ」、そのあとは雪の見えている間ずっと）
    fw = lua[lua.index("fruitHooks.farWindow = function()"):lua.index("-- 空と地面に起きること（2026-11-23")]
    win = ["".join(x) for x in re.findall(r'F\(\d, "far", "(遠くの山並みは)", "([^"]+)"', fw)]
    assert win == ["遠くの山並みは頂が白くなった", "遠くの山並みは頂が雪で白い", "遠くの山並みは高い所に雪が少し残っている",
                   "遠くの山並みは上のほうが雪で白い", "遠くの山並みはすそまで雪で白い", "遠くの山並みは青く、雪は見えない"], win
    assert "if d - fruitHooks.MOUNTAIN_FIRST_SNOW <= fruitHooks.WINDOW_NEW_DAYS then" in fw
    # 丘の畑は、季節ごとの姿を全部書く（2026-12-22 カノン）。どの作物・どの姿も、窓の言い方を持つ
    hw = lua[lua.index("fruitHooks.HILL_WINDOW = {"):lua.index("fruitHooks.FOREST_WINDOW = {")]
    hrows = re.findall(r'\{ "(\w+)", "(\w+)", "([^"]+)" \}', hw)
    have = {(c, st) for c, st, _ in hrows}
    for crop, stages in crops.items():
        for _, st in stages:
            assert (crop, st) in have, (crop, st)
    for _, _, x in hrows:
        assert x in doc, x
    said = said + [x for _, _, x in hrows]
    # 野原の向こうの林（木の一年の段階ごと）・霧氷
    forest = re.findall(r'\[(\d)\] = "([^"]+)"', lua[lua.index("fruitHooks.FOREST_WINDOW = {"):lua.index("fruitHooks.farWindow = function()")])
    assert [int(k) for k, _ in forest] == [0, 1, 2, 3, 4, 5, 6], forest
    for _, x in forest:
        assert x in doc, x
    said = said + [x for _, x in forest]
    said = said + [x + "。" for x in win]
    for x in said:
        for w in ("今のうち", "早く", "もうすぐ", "もうじき", "あと", "ください", "ましょう", "見逃", "まれ", "珍し", "短い", "だけ",
                  "行って", "見に", "香", "匂", "音"):
            assert w not in x, (w, x)
    for x in ("高い峰の頂が、雪で白い。", "高い所に、雪が少し残っている。", "上のほうは、雪で白い。", "すそまで、雪で白い。"):
        assert x in said and x in part, x
    assert ('return "柵の外に広がる野原。" .. (fruitHooks.grassText and fruitHooks.grassText("草") or "")\n'
            '            .. (fruitHooks.farText and fruitHooks.farText() or "")') in lua
    # 窓: 夜と、昼か夜か分からないときは書かない（庭の木の葉の文と同じ枝の中）
    window = lua[lua.index("textHooks.window = function(sky)"):lua.index("local pendingFrom = nil")]
    at = window.index("local farFacts = fruitHooks.farWindow and fruitHooks.farWindow() or {}")
    assert window.rindex("    if seen then", 0, at) > window.index("local seen = ")
    # 畑や山並みのこと・時期は、柚月への説明に先には書かない
    ja = json.loads((APP / "_lang" / "ja.json").read_text(encoding="utf-8"))
    told = json.dumps(ja, ensure_ascii=False) + (world / "API.md").read_text(encoding="utf-8")
    for w in ("丘の畑", "山並み", "HillFields", "MountainSnow", "ラベンダーが", "麦が"):
        assert w not in told, f"丘の畑や山並みのことを、先に説明へ書いています（{w}）"

    # 絵: 届いた値で塗る。届かなければ草の丘・雪の無い山。確かめ用の口
    assert "if (typeof entity.attributes?.HillFields === 'string') SEASON.fields = entity.attributes.HillFields" in js
    assert "if (typeof entity.attributes?.MountainSnow === 'number') SEASON.mount = entity.attributes.MountainSnow" in js
    assert "      SEASON.fields = null\n      SEASON.mount = null\n      MOUNTAINS.clear()\n" in js
    assert "const hex = HILL_CROP_LOOKS[crop]?.[stage]\n    if (typeof hex === 'number') out[crop] = hex" in js
    assert "else grassColor(c, from.setRGB(base[i * 3], base[i * 3 + 1], base[i * 3 + 2]), tone)" in js
    assert "return typeof v === 'number' && Number.isFinite(v) ? Math.min(1, Math.max(0, v)) : 0" in js
    for name in ("__gardenHillFields", "__gardenMountainSnow"):
        assert f"globalThis.{name}" in js and f"globalThis.{name}" in part, name
    # 林の木は、今までと同じ乱数の順で並べる（畑の帯の中の木は、並びに残して、大きさを 0 にする）。並べる所は 1 つだけ
    land = js[js.index("function buildDistantLand(scene, seedText = 'land') {"):js.index("// ---- 家 ----")]
    assert land.count("const rand = seededRandom(`${seedText}:trees`)") == 1 and land.count("for (let n = 0; n < 9000 &&") == 1
    assert land.index("for (let n = 0; n < 9000 &&") < land.index("const farms = makeHillFarms(seedText, [...crowns, ...pines])") \
        < land.index("const landY = (x, z) => height(x, z) + hillLift(farms.sectors, farmWave, x, z)") < land.index("const y = landY(x, z)")
    assert "t.y = landY(t.x, t.z)" in land and ") t.size = 0\n" in land and "height(x, z)\n      pos.push" not in land
    # 畑の帯は、地面のすぐ上に重ねる。太陽・月・星 → 山並み → ほかの透ける物、の順に描く
    assert "return [x, landY(x, z) + 0.9, z]" in js and "0.9）に重ねて描く" in part
    assert "const SKY_BODY_ORDER = -0.5\nconst MOUNTAIN_ORDER = -0.4\n" in js and js.count(".renderOrder = SKY_BODY_ORDER") == 4  # 太陽・月・月のまわりの明るみ・星
    assert "mesh.renderOrder = MOUNTAIN_ORDER" in js and "transparent: true })\n  mat.onBeforeCompile" in js
    # かすみ: 晴れ 34%・夜 86%。霧の届く遠さが 650 より近い天気（雨・雪・霧）は描かない
    assert "const MOUNTAIN_CLEAR_HAZE = 0.34\nconst MOUNTAIN_NIGHT_HAZE = 0.86\n" in js and "34%" in part and "86%" in part
    assert "MOUNTAIN_HAZE.value = wl.fogFar >= 650 ? Math.min(1, clear + wl.overcast * 0.78) : 1" in js
    assert "for (const mesh of MOUNTAINS) mesh.visible = MOUNTAIN_HAZE.value < 0.995" in js and "    setMountainHaze(wl, night)\n" in js
    # 峰は 8 つ。方位は、東（76 度）から南（182 度）の間
    peaks = [(int(a), float(b)) for a, b in re.findall(r"\{ at: (\d+), top: ([\d.]+), wide: \d+, sharp: [\d.]+ \}", js)]
    assert len(peaks) == 8 and all(76 < a < 182 for a, _ in peaks) and max(b for _, b in peaks) == 13.2, peaks
    assert "const MOUNTAIN_FROM = 76\nconst MOUNTAIN_TO = 182\n" in js and "方位 76〜182 度" in part and "13 度ほど" in part


def test_46_ground_weather():
    """空と地面に起きること（2026-11-23）: 霜・水たまり・虹・朝もやを、本物の天気から決める。
    決めるのは台本、描くのは絵の側。庭の中での流れと絵は、本物の庭でしか確かめられない（garden/garden_inputs.md「空と地面に起きること」）。"""
    import re

    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    doc = (ROOT / "garden" / "garden_inputs.md").read_text(encoding="utf-8")
    part = doc[doc.index("## 空と地面に起きること（2026-11-23）"):doc.index("## 花の季節（2026-11-13）")]
    sec = lua[lua.index("-- 空と地面に起きること（2026-11-23"):lua.index("-- 虫と渡り鳥（2026-11-23")]

    # 決まりの数: 台本の値が、文書にもある
    assert "per = { rain = 0.5, heavy_rain = 1.5, thunder = 1.5, sleet = 0.25 }," in sec and "雨 0.5・強い雨と雷雨 1.5・みぞれ 0.25" in part
    assert "    dry = 0.05," in sec and "    sunny = 3," in sec and "1 時間に 0.05 ずつ減る" in part and "3 倍の速さ" in part
    assert "    shown = 0.12," in sec and "    big = 0.55," in sec and "湿りが 0.12 以上" in part and "湿り 0.55 以上" in part
    assert "    cold = -1," in sec and "気温が -1 度以下の間" in part
    assert "    rainbowMinutes = 40," in sec and "40 分前までに雨の記録" in part
    assert "    mistWet = 0.1," in sec and "    mistWind = 8," in sec and "時速 8km 以下" in part and "湿りが 0.1 以上" in part

    # 地面の湿り: 雨で増え、雨が上がると減る。0 度以下の間は減らない。日の高さが数で取れないときは、速くしない
    span = sec[sec.index("fruitHooks.groundSpan = function(rec, hours, mid)"):sec.index("objectsExtra.ground = {")]
    assert span.index("groundWet = clampValue(groundWet + gain * hours, 0, 1)") < span.index("if temp ~= nil and temp <= 0 then\n        return") \
        < span.index("(tonumber((skyBodies(mid))) or 0) > 0") < span.index("groundWet = clampValue(groundWet - GROUND.dry * (sunny and GROUND.sunny or 1) * hours, 0, 1)")
    # 時間の進め方は、落ち葉の湿り・バケツの雨水と同じ口。ここで落ちても、氷・つららを止めない
    assert "    if fruitHooks.groundSpan then pcall(fruitHooks.groundSpan, rec, hours, mid) end\n" in lua
    # 物の置き場所と一緒に保存する
    store = sec[sec.index("objectsExtra.ground = {"):sec.index("-- 方位（北 0・東 90）の言葉")]
    assert "return { wet = math.floor(groundWet * 1000 + 0.5) / 1000 }" in store
    assert 'if type(v) == "table" and tonumber(v.wet) then\n            groundWet = clampValue(tonumber(v.wet), 0, 1)' in store

    # いまの様子: 天気が一度も分かっていなければ何も起きない。虹と朝もやは、天気が新しいときだけ
    sky = sec[sec.index("fruitHooks.groundSky = function(w, sky, now)"):sec.index("-- 柚月が読む文（空に載っている値を見る")]
    assert sky.index("if not w then\n        return out") < sky.index("out.GroundFrost = depth <= 0 and cold") \
        < sky.index("if wet > 0 and sky.FlowersHidden ~= true then") < sky.index("if sky._fresh ~= true then\n        return out") \
        < sky.index("-- 虹:") < sky.index("-- 朝もや:")
    assert "if shining and sunAlt >= 1 and sunAlt <= 40 and key ~= \"snow\" and key ~= \"fog\" then" in sky
    assert "if not t or t < now - GROUND.rainbowMinutes * 60 then break end" in sky
    assert "local before = tonumber((skyBodies(now - 9000)))" in sky and "if before ~= nil and before < 0 then" in sky
    # 風の強さが分からないときは、朝もやを出さない
    assert 'if key == "clear" and depth <= 0 and temp ~= nil and temp >= -3 and temp <= 14 and wind ~= nil and wind <= GROUND.mistWind' in sky
    # 雨が降っている間は、「雨のあとで」と書かない
    assert 'elseif GROUND.per[tostring(skyNow.WeatherKey)] ~= nil then -- いま雨が降っている' in sec
    # 空に載せる（作れなくても、空は載せる。失敗は、問題の記録に一度だけ）
    wire = lua[lua.index("local function publishSky()"):lua.index("-- 雪に埋もれた柚子の芽（「柚子の実と芽」の節）")]
    assert wire.index("skyNow = computeSky()") < wire.index("pcall(fruitHooks.groundSky, lastWeather(), skyNow, os.time())") \
        < wire.index('textHooks.problem("GroundError", tostring(ground))') < wire.index("ground = fruitHooks.groundNone()") \
        < wire.index("if textHooks.sky then")
    assert '    "GroundFrost", "GroundPuddles", "GroundIce", "Rainbow", "RainbowDir", "MorningMist", "DiamondDust", "RimeIce", -- 空と地面に起きること\n' in lua

    # 柚月が読む文: 文書の表にある。責める語・急がせる語・誘う語・持っていない感覚の語は無い
    said = re.findall(r'"([^"]*。)"', sec[sec.index("fruitHooks.groundLawnText = function()"):sec.index("fruitHooks.groundDebug = function(d)")])
    assert len(said) == 10, said
    # 窓の文（2026-12-21 から、文の材料。ダイヤモンドダストは動いている物、ほかは替わったところ。霧氷は庭の木の一文）
    gw = sec[sec.index("fruitHooks.groundWindow = function(sky)"):sec.index("fruitHooks.groundDebug = function(d)")]
    win = ["".join(x) for x in re.findall(r'F\(\d, "[a-z]+", "([^"]*)", "([^"]*)"', gw)]
    assert win == ["空気の中ではダイヤモンドダストが光っている", "野原には朝もやがかかっている", "芝には霜が降りている",
                   "水たまりには氷が張っている", "庭には水たまりができている"], win
    assert 'F(2, "sky", sky.RainbowDir .. "の空には", "虹が出ている")' in gw and "東の空には虹が出ている。" in part
    said = said + [x + "。" for x in win]
    for x in said:
        text = x if not x.startswith("の空に") else "東" + x
        assert text in part, x
        for w in ("今のうち", "いまのうち", "早く", "もうすぐ", "もうじき", "あと少し", "ください", "ましょう", "見逃", "まれ", "珍し", "短い", "だけ",
                  "行って", "見に", "香", "匂", "音", "冷た", "寒"):
            assert w not in x, (w, x)
    assert 'table.insert(parts, s.RainbowDir .. "の空に虹")' in sec and "東の空に虹" in part
    assert 'table.insert(parts, "ダイヤモンドダスト")' in sec and "| ダイヤモンドダスト | 空気の中ではダイヤモンドダストが光っている。 |" in part
    # ダイヤモンドダストと霧氷: 気温と風の決まり。天気が新しいときだけ。霧氷は、木に葉の無い季節の、夜から昼前まで
    assert "    dust = -13," in sec and "    rime = -10," in sec and "    calm = 8," in sec and "-13 度以下" in part and "-10 度以下" in part
    assert sky.index("if sky._fresh ~= true then\n        return out") < sky.index("local calm = wind ~= nil and wind <= GROUND.calm") \
        < sky.index("if temp ~= nil and temp <= GROUND.dust and calm and shining and sunAlt >= 1 and sunAlt <= 30 then") \
        < sky.index("and (sunAlt < 0 or sunAz % 360 < 180) and fruitHooks.leafStage(0) == 0 then")
    # 霧氷は、葉の落ちた庭の木に載せる（絵と木の説明が、同じ値を見る）
    assert "local on = rime == true and tonumber(part:GetAttribute(\"Leaf\")) == 0" in sec
    assert "            pcall(fruitHooks.rimeTrees, skyNow.RimeIce == true)\n" in lua
    assert ('    if stage == 0 and part:GetAttribute("Rime") == true then\n'
            '        -- 霧氷（「空と地面に起きること」の節が、木の属性 Rime に載せる）\n'
            '        return "いまは、葉の落ちた枝に霧氷が付いて、白くなっている。"') in lua
    assert "いまは、葉の落ちた枝に霧氷が付いて、白くなっている。" in part
    # 空の一行: 虹は、月の前に入る。芝生と野原の説明に付く
    line = lua[lua.index("textHooks.sky = function(s)"):lua.index("-- 物の説明（Description）。動かせる物・乗れる物")]
    assert line.index('table.insert(parts, "積雪 "') < line.index("fruitHooks.groundSkyPart(s)") < line.index('local moon = MOON_JA[s.MoonPhase] or ""')
    assert ('return "柵の内側の芝生。" .. (fruitHooks.grassText and fruitHooks.grassText("芝") or "")\n'
            '            .. (fruitHooks.groundLawnText and fruitHooks.groundLawnText() or "")') in lua
    assert ('            .. (fruitHooks.farText and fruitHooks.farText() or "")\n'
            '            .. (fruitHooks.groundMeadowText and fruitHooks.groundMeadowText() or "")') in lua
    # 窓: 虹と朝もやは、いちばん先。霜と水たまりは、庭の木の葉の文と同じ枝の中。夜と、昼か夜か分からないときは書かない
    window = lua[lua.index("textHooks.window = function(sky)"):lua.index("local pendingFrom = nil")]
    assert "if seen and fruitHooks.groundWindow then\n        addAll(fruitHooks.groundWindow(sky))" in window
    # いつ・どんな天気で起きるかは、柚月への説明に先には書かない
    ja = json.loads((APP / "_lang" / "ja.json").read_text(encoding="utf-8"))
    told = json.dumps(ja, ensure_ascii=False) + (world / "API.md").read_text(encoding="utf-8")
    for w in ("虹", "霜", "水たまり", "朝もや", "GroundPuddles", "ダイヤモンドダスト", "霧氷"):
        assert w not in told, f"空と地面に起きることを、先に説明へ書いています（{w}）"
    # 確かめ用の口
    assert "    if fruitHooks.groundDebug then fruitHooks.groundDebug(d) end\n" in lua
    assert 'groundForce = d.ground ~= "off" and d.ground or nil' in sec and "globalThis.__gardenGround" in js and "globalThis.__gardenGround" in part

    # 絵: 届いた値で描く。届かなければ、どれも描かない。庭を閉じるとき、届いていた値を空にする
    assert "if (typeof entity.attributes?.GroundPuddles === 'number') {" in js
    for line in ("GROUND_NOW.frost = a.GroundFrost === true", "GROUND_NOW.puddles = a.GroundPuddles", "GROUND_NOW.ice = a.GroundIce === true",
                 "GROUND_NOW.rainbow = a.Rainbow === true", "GROUND_NOW.mist = a.MorningMist === true",
                 "GROUND_NOW.dust = a.DiamondDust === true", "GROUND_NOW.rime = a.RimeIce === true",
                 "Object.assign(GROUND_NOW, { frost: false, puddles: 0, ice: false, rainbow: false, mist: false, dust: false, rime: false })\n      FROST_COVER.value = 0\n",
                 "const dusty = g.dust === true && night < 0.5 && sunDir.y > 0",
                 "addBareBranches(group, crowns, seed, size, rime && stage === 0)",
                 ":${entity.attributes?.FallenLeft ?? ''}:${entity.attributes?.Rime === true ? 1 : 0}`",
                 "const rime = groundNow().rime === true // 霧氷",
                 "const paintGround = buildGroundWeather(scene, sky)",
                 "paintGround({ look, night, sunDir: u.sunDir.value, overcast: wl.overcast })"):
        assert line in js, line
    # 霜は、雪と同じ塗りの中で重ねる（雪があるときは重ねない）
    assert "shader.uniforms.uFrost = FROST_COVER" in js and "uniform float uFrost;" in js and "if (uFrost > 0.0) {" in js
    assert "FROST_COVER.value = g.frost && SNOW_COVER.value <= 0 ? 1 : 0" in js
    # 水たまりの場所は 12（芝生に 7・野原に 5）。もとの据え付けの物（花壇・池・ベンチ・物置・餌台・看板・飛び石・畑）に重ならない
    spots = [tuple(float(v) for v in m) for m in re.findall(r"\[(-?[\d.]+), (-?[\d.]+), ([\d.]+)\]", js[js.index("const PUDDLE_SPOTS = ["):js.index("const PUDDLE_WATER")])]
    lawn = [s for s in spots if -20 < s[0] < 20 and -24 < s[1] < 10]
    assert len(spots) == 12 and len(lawn) == 7 and "決まった 12 か所（芝生に 7・柵の外の野原に 5）" in part, spots
    for x, z, r in spots:
        if (x, z, r) in lawn:
            assert -20 + r < x < 20 - r and -24 + r < z < 10 - r, (x, z, r)  # 柵の内側に収まる
        else:
            assert max(abs(x), abs(z)) > 22 and max(abs(x), abs(z)) < 60, (x, z, r)
    fixed = re.findall(r'placeStatic\("(FlowerBed_\d|Pond|Bench_1|Shed|Sign)", Vector3\.new\(([\d.]+), [\d.]+, ([\d.]+)\), Vector3\.new\((-?[\d.]+), [\d.]+, (-?[\d.]+)\)', lua)
    assert len(fixed) == 7, fixed
    boxes = [(float(px), float(pz), float(sx) / 2, float(sz) / 2) for _, sx, sz, px, pz in fixed]
    boxes += [(-2, -14.5, 0.8, 0.8), (-9, -10, 2.5, 1.1)] + [(float(a), float(b), 0.9, 0.9) for a, b in re.findall(r"\{(-?[\d.]+), (-?[\d.]+)\}", lua[lua.index("local pathStones = {"):lua.index("for i, p in ipairs(pathStones) do")])]
    assert len(boxes) == 13, boxes
    for x, z, r in spots:
        for px, pz, hx, hz in boxes:
            assert abs(x - px) > hx + r * 0.95 or abs(z - pz) > hz + r * 0.95, ((x, z, r), (px, pz))
    # 虹は、遠くの山並みの次に描く（山の前に架かる）。色の帯は、内側が紫・外側が赤
    assert "const RAINBOW_INNER = 39.6" in js and "const RAINBOW_OUTER = 42.6" in js and "const RAINBOW_ORDER = -0.3" in js
    assert "rainbow.renderOrder = RAINBOW_ORDER" in js and "rainbow.visible = g.rainbow === true && night < 0.5 && sunDir.y > 0" in js
    assert "rainbow.quaternion.setFromUnitVectors(forward, away.copy(sunDir).multiplyScalar(-1).normalize())" in js
    # 朝もやは、庭の中を透かす
    assert "[[0, 0], [0.035, 0], [0.1, 1], [0.3, 1], [0.75, 0], [1, 0]]" in js and "mesh.visible = g.mist === true" in js


def test_47_passers():
    """虫と渡り鳥（2026-11-23）: 蝶・とんぼ・蛍・渡り鳥の群れを、暦と本物の天気と時刻から決める。
    決めるのは台本、描くのは絵の側。庭の中での流れと絵は、本物の庭でしか確かめられない（garden/garden_inputs.md「虫と渡り鳥」）。"""
    import re

    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    doc = (ROOT / "garden" / "garden_inputs.md").read_text(encoding="utf-8")
    part = doc[doc.index("## 虫と渡り鳥（2026-11-23）"):doc.index("## 花の季節（2026-11-13）")]
    sec = lua[lua.index("-- 虫と渡り鳥（2026-11-23"):lua.index("-- 花壇の花の種類（咲いている間の姿）")]

    # 決まりの数: 台本の値が、文書にもある
    assert "butterfly = { from = 130, to = 273, alt = 12, temp = 14, wind = 18, block = 1200, chance = 0.55 }," in sec
    assert "5月10日〜9月30日" in part and "太陽の高さ 12 度以上" in part and "14 度以上" in part and "20 分ごとのくじ（来るのは 55%）" in part
    assert "dragonfly = { alt = 8, wind = 18, block = 1800, chance = 0.6, posts = 5," in sec
    assert "blue = { from = 171, to = 227, temp = 16 }, red = { from = 232, to = 293, temp = 10 } }," in sec
    assert "6月20日〜8月15日" in part and "8月20日〜10月20日" in part and "30 分ごとのくじ（来るのは 60%" in part
    assert "firefly = { from = 182, to = 222, peak0 = 193, peak1 = 209, temp = 15, wind = 10, hours = 3.5, chance = 0.75 }," in sec
    assert "7月1日〜8月10日" in part and "3 時間半の間" in part and "日ごとのくじ（75%）" in part and "7月12日〜28日" in part
    assert "flock = { north = { 84, 115 }, south = { 278, 309 }, chance = 0.4, slots = { { 6.5, 8.25 }, { 14.5, 16.25 } }," in sec
    assert "wave = 480, pass = 0.7, far = 850, side = 220, height = 260, swan = 0.65 }," in sec
    assert "3月25日〜4月25日は北へ・10月5日〜11月5日は南へ" in part and "6時30分〜8時15分か 14時30分〜16時15分" in part and "8 分ごと" in part
    assert 'local BUTTERFLY_KINDS = { { "white", 130, 273 }, { "yellow", 130, 273 }, { "swallowtail", 152, 243 }, { "peacock", 196, 273 } }' in sec
    assert "6月1日〜8月31日" in part and "7月15日〜9月30日" in part

    # いま来ている物: 決め打ち → 天気が新しいときだけ → 気温と風が分かっているときだけ → 蝶・とんぼ・蛍・群れ
    sky = sec[sec.index("fruitHooks.passersSky = function(w, sky, now)"):sec.index("fruitHooks.passersApply = function(st)")]
    assert sky.index("if force then") < sky.index("if not w or sky._fresh ~= true then\n            return out") \
        < sky.index("if temp == nil or wind == nil then\n            return out") < sky.index("-- 蝶:") < sky.index("-- とんぼ:") \
        < sky.index("-- 蛍:") < sky.index("-- 渡り鳥の群れ:")
    assert "if fair and bare and sky.FlowerStage == 3 and day >= B.from and day <= B.to and sunAlt >= B.alt and temp >= B.temp and wind <= B.wind then" in sky
    assert "if fair and bare and sunAlt >= D.alt and wind <= D.wind then" in sky
    assert 'if bare and (fair or key == "fog") and day >= F.from and day <= F.to and sunAlt <= -6 and temp >= F.temp and wind <= F.wind then' in sky
    assert "if before ~= nil and before > -6 and rollOf(\"firefly:\" .. night)() < F.chance then" in sky
    assert "if heading and fair and sunAlt > 0 then" in sky and "if hit < K.chance and since >= 0 and sec < slot[2] * 3600 then" in sky
    # 空の柱の並びから引かない（空の並びに触ると、庭ごと止まることがある）
    assert 'local posts = partsOf("FencePost")\n        if #posts == 0 then\n            return\n        end' in sec
    assert "if hit < B.chance and #beds > 0 and #kinds > 0 then" in sky
    # 一度も来ていない物には、属性を作らない
    assert 'if (part:GetAttribute(name) or "") ~= value then' in sec and 'if (tonumber(part:GetAttribute("Fireflies")) or 0) ~= st.fireflies then' in sec
    # 物ごとに受け止める（一つの物で失敗しても、ほかの物の虫を消し残さない）
    assert '            if part:IsA("BasePart") then\n                pcall(apply, part)\n            end' in sec

    # 空に載せる（作れなくても、空は載せる。失敗は、問題の記録に一度だけ）
    wire = lua[lua.index("local function publishSky()"):lua.index("-- 雪に埋もれた柚子の芽（「柚子の実と芽」の節）")]
    assert wire.index("pcall(fruitHooks.rimeTrees, skyNow.RimeIce == true)") < wire.index("pcall(fruitHooks.passersSky, lastWeather(), skyNow, os.time())") \
        < wire.index('textHooks.problem("PassersError", tostring(passers))') < wire.index("passers = fruitHooks.passersNone()") \
        < wire.index("pcall(fruitHooks.passersApply, passers)") < wire.index("if textHooks.sky then")
    assert '    "Flock", "FlockKind", "FlockCount", "FlockAt", -- 虫と渡り鳥（渡り鳥の群れ）\n    "Text", -- 空の日本語の一行' in lua

    # 柚月が読む文: 文書の表にある。責める語・急がせる語・誘う語・持っていない感覚の語は無い
    texts = sec[sec.index("-- 柚月が読む文（庭の物に載っている値を見る"):sec.index("fruitHooks.passersDebug = function(d)")]
    said = re.findall(r'"([^"]*。)"', texts)
    assert len(said) == 5, said
    # 窓の文（2026-12-21 から、文の材料。どれも動いている物の組。蝶は花壇の花の一文にまとめる）
    win_src = sec[sec.index("fruitHooks.passersWindow = function(sky)"):sec.index("fruitHooks.passersDebug = function(d)")]
    assert 'F(1, "sky", "空を", "鳥の群れが" .. HEADING_JA[sky.Flock] .. "へ渡っていく")' in win_src
    assert 'F(1, "pond", "池のあたりでは", "黄緑の小さな光が点いたり消えたりしている")' in win_src
    assert 'F(1, "lawn", "庭を", "赤いとんぼが飛んでいる")' in win_src and "butterfly = { bed = bed, far = far }" in win_src
    window = lua[lua.index("textHooks.window = function(sky)"):lua.index("local pendingFrom = nil")]
    assert 'add(F(1, "plants", "花壇の" .. kind .. "には", butterfly.far .. "が来ている"))' in window
    said = said + ["空を鳥の群れが北へ渡っていく。", "池のあたりでは黄緑の小さな光が点いたり消えたりしている。", "庭を赤いとんぼが飛んでいる。",
                   "花壇のチューリップには白い蝶が来ている。"]
    for x in said:
        if x.startswith("が来ている") or x.startswith("へ渡っていく"):
            continue  # 文の後ろ半分（前半分と合わせた文は、下で見る）
        assert x in part or x.rstrip("。") in part, x
    for x in said + re.findall(r'= "([^"]*蝶[^"]*)"', sec):
        for w in ("今のうち", "いまのうち", "早く", "もうすぐ", "もうじき", "あと少し", "ください", "ましょう", "見逃", "まれ", "珍し", "短い", "だけ",
                  "行って", "見に", "香", "匂", "音", "鳴", "冷た", "寒"):
            assert w not in x, (w, x)
    for x in ("花に、白い蝶（モンシロチョウ）が来ている。", "花に、黄色い蝶（モンキチョウ）が来ている。", "花に、黄色と黒の大きな蝶（キアゲハ）が来ている。",
              "花に、赤茶色の羽に目玉の模様のある蝶（クジャクチョウ）が来ている。", "花壇のチューリップには白い蝶が来ている。", "空を鳥の群れが北へ渡っていく。",
              "南の空を北へ渡るハクチョウの群れ"):
        assert x in part, x
    assert 'return ja and ("花に、" .. ja .. "が来ている。") or ""' in sec
    assert 'return place .. "を" .. HEADING_JA[s.Flock] .. "へ渡る" .. (FLOCK_JA[s.FlockKind] or "鳥") .. "の群れ"' in sec
    # 物の説明に付く
    assert ('return "小さな池。水面の上は歩いて通れる。" .. (fruitHooks.passersPondText and fruitHooks.passersPondText(part) or "")\n'
            '            .. "Relocate で場所を変えられる。"') in lua
    assert ('return snowHooks.flowerBedText(skyNow ~= nil and skyNow.FlowersHidden == true, part)\n'
            '            .. (fruitHooks.passersBedText and fruitHooks.passersBedText(part) or "") .. "Relocate で場所や向きを変えられる。"') in lua
    assert 'return "庭を囲む柵。柵の外は野原。" .. (role == "FencePost" and fruitHooks.passersPostText and fruitHooks.passersPostText(part) or "")' in lua
    assert '            .. (fruitHooks.passersLawnText and fruitHooks.passersLawnText(part) or "")\n' in lua
    # 空の一行: 群れは、虹のあと、月の前に入る
    line = lua[lua.index("textHooks.sky = function(s)"):lua.index("-- 物の説明（Description）。動かせる物・乗れる物")]
    assert line.index("fruitHooks.groundSkyPart(s)") < line.index("fruitHooks.passersSkyPart(s)") < line.index('local moon = MOON_JA[s.MoonPhase] or ""')
    # 窓: どれも動いている物の組（蛍は夜も書く）。蝶・とんぼ・群れは夜は書かない
    assert "if sky and sky.DayPhase ~= nil and fruitHooks.passersWindow then" in window and "passers, butterfly = fruitHooks.passersWindow(sky)" in window
    win = sec[sec.index("fruitHooks.passersWindow = function(sky)"):sec.index("fruitHooks.passersDebug = function(d)")]
    assert win.index('local dark = sky.DayPhase == "night"') < win.index("if not dark and HEADING_JA[sky.Flock] and flockPlace(sky) then") \
        < win.index('if pond and (tonumber(pond:GetAttribute("Fireflies")) or 0) > 0 then') < win.index("if not dark then\n            for _, bed in ipairs(partsOf(\"FlowerBed\")) do")
    # いつ・どんな天気で来るかは、柚月への説明に先には書かない
    ja = json.loads((APP / "_lang" / "ja.json").read_text(encoding="utf-8"))
    told = json.dumps(ja, ensure_ascii=False) + (world / "API.md").read_text(encoding="utf-8")
    for w in ("蝶", "とんぼ", "蛍", "渡り鳥", "ハクチョウ", "Butterfly", "Dragonfly", "Fireflies", "Flock"):
        assert w not in told, f"虫と渡り鳥を、先に説明へ書いています（{w}）"
    # 確かめ用の口
    assert "    if fruitHooks.passersDebug then fruitHooks.passersDebug(d) end\n" in lua
    assert 'if d.passers ~= "off" then' in sec and "passersClock" in part and "passersShift" in part

    # 絵: 届いた値で描く。届かなければ、どれも描かない。庭を閉じるとき、届いていた値を空にする
    for line in ("const PASSERS = { beds: [], posts: [], pond: null, lawn: null, flock: null }",
                 "const FLOCK_HEIGHT = 260 // 群れの高さ（main.lua の PASS.flock.height と同じ数字）",
                 "    notePassers(obs.entities || []) // 虫と渡り鳥（来ている物と、群れの場所を拾う）\n    for (const entity of obs.entities || []) {",
                 "if (role === 'FlowerBed' && typeof a.Butterfly === 'string' && a.Butterfly) {",
                 # 群れは、Flock が届いた回ごとに決め直す。場所の数字が欠けた物・表に無い蝶の種類は拾わない
                 "if (typeof a.Flock === 'string') {", "exec(typeof a.FlockAt === 'string' ? a.FlockAt : '')",
                 "if (!Array.isArray(p) || ![0, 1, 2].every((i) => Number.isFinite(p[i]))) continue",
                 "if (!Object.prototype.hasOwnProperty.call(BUTTERFLY_LOOKS, kind)) continue",
                 "} else if (role === 'Lawn' && a.Dragonfly === 'red') {", "} else if (role === 'FencePost' && a.Dragonfly === 'red') {",
                 "const paintPassers = buildPassers(scene) // 蝶・とんぼ・蛍・渡り鳥の群れ",
                 "paintPassers({ night, overcast: wl.overcast }) // 蝶・とんぼ・蛍・渡り鳥の群れ",
                 "Object.assign(PASSERS, { beds: [], posts: [], pond: null, lawn: null, flock: null })\n      // 丘の畑と山の雪の、届いていた値と、山並みの登録も空にする",
                 "flock.position.set(fl.x, FLOCK_HEIGHT, fl.z)", "flock.rotation.set(0, fl.heading === 'north' ? 0 : Math.PI, 0)"):
        assert line in js, line
    # 群れは、物の場所を見る前に読む（空の物の場所が欠けた回にも、来た群れを出し、去った群れを消す）
    note = js[js.index("function notePassers(entities) {"):js.index("// 蝶の羽の絵（右の羽")]
    assert note.index("if (typeof a.Flock === 'string') {") < note.index("const p = e.position") < note.index("if (a.AtHome) continue")
    # 蝶の種類は、台本と絵で同じ 4 つ
    looks = js[js.index("const BUTTERFLY_LOOKS = {"):js.index("function butterflyWingTexture(look)")]
    assert re.findall(r"^  (\w+): \{ wing:", looks, re.M) == ["white", "yellow", "swallowtail", "peacock"]
    # 虫と群れは、物としては数えない（選べない・視界をふさがない）
    build = js[js.index("function buildPassers(scene) {"):js.index("// ---- 丘の畑と遠くの山並み")]
    assert "const noPick = (o) => { o.raycast = () => {}; o.userData.gardenNoAO = true; o.userData.gardenNoBlockView = true; return o }" in build
    assert build.count("new THREE.Mesh(") + build.count("new THREE.Points(") + build.count("new THREE.InstancedMesh(") \
        == build.count("noPick(new THREE.Mesh(") + build.count("noPick(new THREE.Points(") + build.count("noPick(new THREE.InstancedMesh(")


def test_48_sunflower_heads():
    """頭の種を、小鳥が食べに来る（2026-11-23）: 種のできた頭・枯れた頭に、種を食べる小鳥がとまって、ついばむ。
    庭の中での流れと絵は、本物の庭でしか確かめられない（garden/garden_inputs.md「頭の種を、小鳥が食べに来る」）。"""
    import re

    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    doc = (ROOT / "garden" / "garden_inputs.md").read_text(encoding="utf-8")
    part = doc[doc.index("### 頭の種を、小鳥が食べに来る（2026-11-23）"):doc.index("## 巣箱（2026-11-22）")]
    sec = lua[lua.index("-- 頭の種を、小鳥が食べに来る（2026-11-23"):lua.index("local function spillOrder(a, b)")]
    animals = lua[lua.index("    snowHooks.heads = {}"):lua.index("    -- 次の居場所へ移る（リスと小鳥）。")]

    # 決まりの数: 台本の値が、文書にもある
    assert "local HEAD_SEEDS = 30\n" in sec and "local HEAD_HALF = 12\n" in sec
    assert "頭ひとつに 30 回分" in part and "2 半分ほど（12 回〜）" in part and "3 残っていない（30 回）" in part
    # 頭を持つのは、種のできた段階と枯れた段階の、こぼれた種のひまわりと畑のひまわりだけ
    assert 'if role == "Sunflower" then\n        stage = part:GetAttribute("SunStage")' in sec
    assert 'elseif role == "FieldPlant" and part:GetAttribute("Crop") == "sunflower" then\n        stage = part:GetAttribute("CropStage")' in sec
    assert 'if stage == "seed" or stage == "dry" then\n        return stage' in sec
    # 食べるのは、種の残っている頭だけ。数は 30 を超えない
    peck = sec[sec.index("fruitHooks.headPeck = function(part)"):sec.index("local function syncPecks()")]
    assert peck.index("if not part or not part.Parent or not headStage(part) then\n        return false") \
        < peck.index("if n >= HEAD_SEEDS then\n        return false") < peck.index("pecks[part.Name] = n + 1")
    # 柚月の物は減らない: この節は、物を消さない・動かさない。種の並び（spills）にも触らない
    for w in (":Destroy()", "table.remove(", "CFrame", ".Position =", "spills"):
        assert w not in sec and w not in animals, w
    # 起動し直しても戻る。片付いた株の分は忘れる（株が残っていれば、印も戻す）
    assert "objectsExtra.sunflowerHeads = {" in sec and "return { pecks = out }" in sec
    assert "pecks[name] = clampValue(math.floor(tonumber(n)), 0, HEAD_SEEDS)" in sec
    assert "            pecks[name] = nil\n            if part then showPecks(part, 0) end" in sec
    assert "local function tick()\n    syncPecks() -- 頭の種の減り具合を、株に合わせる\n" in lua

    # 柚月が読む文: 文書にある。責める語・急がせる語・誘う語・持っていない感覚の語は無い
    said = re.findall(r'"([^"]*。)"', sec[sec.index("local HEAD_JA = {"):sec.index("fruitHooks.headsDebug = function(d)")])
    said += re.findall(r'"([^"]*(?:。|ひまわりの頭))"', animals)
    said += ["ひまわりの頭では頭の黒い小鳥が1羽、種をついばんでいる。", "小鳥は、ひまわりの頭にとまって、種をついばんでいます。"]
    assert len(said) == 10, said
    for x in said:
        assert x.lstrip("。") in part, x
        for w in ("今のうち", "いまのうち", "早く", "もうすぐ", "もうじき", "あと少し", "ください", "ましょう", "見逃", "まれ", "珍し", "短い", "だけ",
                  "行って", "見に", "香", "匂", "音", "鳴", "冷た", "寒", "無くな", "失"):
            assert w not in x, (w, x)
    for line in ('F(1, "plants", "ひまわりの頭では", birdsSay({ who }, "種をついばんでいる", true), nil, "sunflowerHead")', 'text = "小鳥は、ひまわりの頭にとまって、種をついばんでいます。"',
                 'text = d.full .. "。ひまわりの頭にとまって、種をついばんでいる。"', 'if a.mode == "head" then return "ひまわりの頭" end'):
        assert line in lua, line
    # 物の説明: こぼれた種のひまわりと、畑のひまわり
    assert 'return fruitHooks.headText(part, "ひまわり。花が終わって、頭に種ができている。") .. tail' in lua
    assert 'return fruitHooks.headText(part, "枯れたひまわり。頭の種が地面にこぼれて、春にまた芽を出す。") .. tail' in lua
    assert 'if cropKey == "sunflower" and text and fruitHooks.headText then\n            text = fruitHooks.headText(part, text)' in lua

    # 小鳥の動き: 餌台が先。小鳥で、種を食べる種類で、まだ食べていないときだけ。ひとつの頭に 1 羽まで
    assert "        if goTable(a, px, pz, false) then return end\n        if snowHooks.heads.go(a, px, pz, false) then return end\n" in lua
    assert 'if a.def.group ~= "bird" or not a.def.eatMax or (a.ate or 0) >= a.def.eatMax then return false end' in animals
    assert "if b ~= a and b.headPart and not b.leaving then taken[b.headPart] = true end" in animals
    assert "if #free == 0 then return nil end" in animals
    # 柚月が株のすぐそばに立っている間は、行かない
    assert "if px and not calm and dist2(sx, sz, px, pz) < a.awareR then return false end" in animals
    # 向かっている間に株が動かされた・無くなったら、とまらない。食べ終えたことにするのは、まだその頭にいるときだけ
    assert "if part.Parent ~= nil and dist2(part.Position.X, part.Position.Z, sx, sz) <= 0.05 then" in animals
    tick = animals[animals.index("snowHooks.heads.tick = function(a, now, hrp)"):]
    assert tick.index("local here = snowHooks.heads.here(a)") \
        < tick.index("if here and now < (a.eatUntil or 0) then return end") < tick.index("if here and fruitHooks.headPeck(part) then") \
        < tick.index("a.headPart, a.headAt = nil, nil") < tick.index('a.mode = "ground"')
    # 「まだその頭にいるか」は、とまったときの株の場所と比べる（少しだけ動かされたときも、食べたことにしない）
    assert "            a.headAt = { sx, sz } -- とまったときの、株の場所\n" in animals
    assert "return part ~= nil and at ~= nil and part.Parent ~= nil and dist2(part.Position.X, part.Position.Z, at[1], at[2]) <= 0.05" in animals
    # 株が動かされた・無くなったら、ほかの事（近づいたときの知らせ）より先に降りる
    think = lua[lua.index("    local function think(a, now)"):lua.index("    local function thinkFox(a, now)")]
    assert think.index('if not busy and a.mode == "head" and not snowHooks.heads.here(a) then\n            snowHooks.heads.tick(a, now, hrp)\n            return') \
        < think.index("if not hrp then") < think.index("local approaching = false")
    # 窓の文: 餌台で食べている分・ひまわりの頭で食べている分・ほかの所の分に分けて、餌台の文が先（2026-12-21 から、ほかの所の分も書く）
    kw = lua[lua.index("    local function kindWindow(list)"):lua.index("    snowHooks.animalWindow = function()")]
    assert kw.index('if a.mode == "table" and not a.path and not a.flight then') < kw.index('elseif a.mode == "head" and not a.path and not a.flight then') \
        < kw.index('"餌台では", birdsSay({ who }') < kw.index('"ひまわりの頭では", birdsSay({ who }') < kw.index("local where = whereOf(a1)")
    # 居場所を替えるとき・帰るときに、頭の予約を外す
    assert "        a.toTable = nil\n        a.headPart = nil\n        a.climbing = false\n" in lua
    assert "        a.toTable = nil\n        a.headPart = nil\n        local e = edgePoint(a.r)" in lua
    # 頭にとまっている間の見回り（柚月がいないとき・いるとき）
    assert '            elseif not busy and a.mode == "head" then\n                snowHooks.heads.tick(a, now, nil)\n' in lua
    assert '        if a.mode == "head" then\n            snowHooks.heads.tick(a, now, hrp)\n            return\n        end\n' in lua
    # 写真に撮られても、食べている間は向きを変えない
    assert '        if a and a.mode == "head" then return end -- ひまわりの頭で食べている間も、そのまま\n' in lua
    # 頭に種が残っている間は、種があるときと同じに数える（数えそこねても、訪れは止めない）
    assert ("        local fedNow = snowHooks.feeder ~= nil and #snowHooks.feeder.seeds() > 0\n"
            "        -- ひまわりの頭に種が残っている間も、種があるときと同じに数える（「こぼれた種のひまわり」の節）\n"
            "        if not fedNow and fruitHooks.seedHeads then\n"
            "            local okHeads, heads = pcall(fruitHooks.seedHeads)\n") in lua

    # 柚月への説明には、先に書かない
    ja = json.loads((APP / "_lang" / "ja.json").read_text(encoding="utf-8"))
    told = json.dumps(ja, ensure_ascii=False) + (world / "API.md").read_text(encoding="utf-8")
    for w in ("ひまわりの頭", "Pecked", "ついばんだ跡"):
        assert w not in told, f"頭の種を小鳥が食べに来ることを、先に説明へ書いています（{w}）"
    # 確かめ用の口
    assert "    if fruitHooks.headsDebug then fruitHooks.headsDebug(d) end\n" in lua and "DebugFruit {peck = 回数}" in part

    # 絵: 減り具合が替わったら作り直す（こぼれた種のひまわり・畑のひまわり）。種の抜けた所は、明るい殻の色
    assert ":${entity.attributes?.FruitsMade ?? ''}:${(entity.size || [])[1] ?? ''}:${entity.attributes?.Pecked ?? 0}`" in js
    build = js[js.index("function buildSpilledSunflower(entity, size) {"):js.index("// コスモス: 細い茎の先に")]
    assert "const pecked = Math.min(3, Math.max(0, Math.round(Number(entity.attributes?.Pecked) || 0)))" in build
    assert "if (pecked >= 3) {\n        face.material = discMaterial(husk)" in build and "const spots = pecked === 1 ? 4 : 11" in build


def test_49_moon():
    """月（2026-11-23 カノン「月がないな？」）: 空の一行に月の向きと高さ・Look と Photo で "Moon" を指せる・月の絵の作り直し。
    庭の中での流れと絵は、本物の庭でしか確かめられない（garden/garden_inputs.md「月」）。"""
    import re

    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8").replace("\r\n", "\n")
    doc = (ROOT / "garden" / "garden_inputs.md").read_text(encoding="utf-8")
    part = doc[doc.index("## 月（2026-11-23）"):doc.index("## 花の季節（2026-11-13）")]
    sec = lua[lua.index("snowHooks.moonNow = function()"):lua.index("local function snowCover(w)")]

    # 月は庭の物にしない: 見えない物を作らず、Look と Photo だけが、その時の本物の向きで受ける
    assert 'Instance.new' not in sec and '.Name = "Moon"' not in lua, "月を庭の物にしています（立つ場所で向きがずれる）"
    look = lua[lua.index("local function lookToward(player, inputData)"):lua.index("snowHooks.gazeAt = function(player, part)")]
    photo = lua[lua.index("snowHooks.photo = function(player, inputData)"):lua.index("-- 写真を撮っている間、撮る物を追う。")]
    assert look.index("if snowHooks.isMoonName(inputData.toward) then") < look.index("if inputData.toward then\n        if type(inputData.toward) == \"table\" then")
    assert photo.index("if snowHooks.isMoonName(name) then") < photo.index("local part = findNamed(name)")
    for n in ('n == "moon"', 'n == "月"'):
        assert n in sec, n
    # 出ている・見えているの区切りは、絵と同じ（高さ 0.5 度より上・overcast 0.7 未満・新月の前後ではない）
    assert "local up = moonAlt > 0.5\n    local new = snowHooks.moonIsNew(phase)\n" in sec
    assert "return moonAlt, moonAz % 360, up, up and not new and weatherOvercast(lastWeather()) < 0.7, up and new" in sec
    assert "moonSprite.visible = moon.alt > 0.5 && o < 0.7 && !moonIsNew(phase)" in js
    assert "MoonVisible = moonAlt > 0.5 and o < 0.7 and not snowHooks.moonIsNew(phase)," in lua
    # 新月の前後は、絵に月が無い。台本も「見えている」と言わない（Codex 1 巡目）。区切りの数字は 2 か所で同じ
    assert "snowHooks.MOON_NEW_DEG = 12\n" in lua and "const MOON_NEW_DEG = 12\n" in js
    assert "return p < snowHooks.MOON_NEW_DEG or p > 360 - snowHooks.MOON_NEW_DEG" in lua
    assert "return p < MOON_NEW_DEG || p > 360 - MOON_NEW_DEG" in js
    # 見えている細い月は、絵に写る太さで描く
    assert "const k = Math.min(0.88, Math.cos(q * DEG))" in js
    # 目線を上へ傾ける限り: 庭の物は 45 度のまま。月のときだけ 80 度まで。絵の側も同じ数字で切る
    assert "snowHooks.SKY_PITCH_MAX = 80\n" in sec and "pitch = math.max(-60, math.min(45, pitch))" in lua
    assert "const pr = Math.max(-60, Math.min(80, pitch)) * Math.PI / 180" in js
    # 方位 → 庭の向きは、絵の側と同じ（北は z の大きい方・東は x の小さい方）
    assert "snowHooks.applyGaze(hrp, humanoid, -math.sin(a), math.cos(a), 1, nil, true)" in sec
    assert "return out.set(-ca * Math.sin(az * DEG), Math.sin(alt * DEG), ca * Math.cos(az * DEG))" in js
    # Look: 沈んでいるときは向きを変えず、失敗にしない（並びを止めない）。雲の向こうでも、そちらを向く
    moon_look = look[look.index("if snowHooks.isMoonName(inputData.toward) then"):look.index("    if inputData.toward then\n")]
    assert moon_look.index('setResult(player, "Looked:MoonDown")') < moon_look.index('setResult(player, "Looked:MoonNew")') \
        < moon_look.index("snowHooks.gazeMoon(hrp, humanoid, az, pitch)")
    assert 'setResult(player, seen and "Looked:Moon" or "Looked:MoonClouded")' in moon_look and "Failed" not in moon_look
    assert "local pitch = alt - 14\n        if pitch < 3 then pitch = 0 end" in moon_look
    # Photo: 見えていないときは撮らない（月の無い空を「月の写真」として残さない）。月は追い続けない。時間で戻す
    moon_photo = photo[photo.index("if snowHooks.isMoonName(name) then"):photo.index("    local part = findNamed(name)")]
    assert moon_photo.index('setResult(player, (not up and "PhotoFailed:MoonDown") or (new and "PhotoFailed:MoonNew") or "PhotoFailed:MoonClouded")') \
        < moon_photo.index("snowHooks.gazeMoon(hrp, getHumanoid(player), az, alt)") < moon_photo.index('setResult(player, "Photographed")')
    assert "snowHooks.photoAim[player] = nil" in moon_photo and "task.delay(45, function()" in moon_photo
    assert 'player:SetAttribute("PhotoName", "Moon")' in moon_photo and 'hrp:SetAttribute("PhotoZoom", zoom)' in moon_photo
    for word in (".Position =", ":Destroy()", "pickupBlock", "placeBlock", "Anchored"):
        assert word not in moon_photo and word not in moon_look, word
    # 前の写真の寄せた絵は、次の Photo の最初に戻す（続けた Photo が撮れずに返っても、前の倍率が残らない。Codex 1 巡目）
    assert "snowHooks.photo = function(player, inputData)\n    -- 前の写真の寄せた絵が残っていれば、先に戻す" in lua
    assert photo.index("snowHooks.photoClear(player)") < photo.index('setResult(player, "PhotoFailed:NeedName")')

    # 空の一行: 見えている間は、向きと高さも書く。雲の向こう・沈んでいるは、今までどおり
    sky = lua[lua.index("textHooks.sky = function(s)"):lua.index("-- 物の説明（Description）。")]
    assert 'snowHooks.moonWhere(s.MoonAltitude, s.MoonAzimuth) or "空") .. "に見えている"' in sky
    assert 'seen = "雲の向こう"' in sky and 'local seen = "沈んでいる"' in sky
    assert sky.index("elseif s.MoonUp and s.MoonNew then") < sky.index('    elseif s.MoonUp then\n        seen = "雲の向こう"')
    # 新月かどうかは、丸める前の値で一度だけ決めて、空の一行にも同じ値を渡す（丸めた MoonPhaseDeg で決め直さない。Codex 2 巡目）
    assert "        MoonNew = snowHooks.moonIsNew(phase),\n" in lua and '"MoonVisible", "MoonNew", "MoonAltitude"' in lua
    assert "moonIsNew(s.MoonPhaseDeg)" not in lua
    assert 'seen = "太陽のそばにあって見えない"' in sky and 'if s.MoonVisible and s.MoonPhase == "new" then moon = "ごく細い月" end' in sky
    assert "MoonAzimuth = round(moonAz % 360, 1)," in lua and '"MoonAltitude", "MoonAzimuth", "MoonPhaseDeg"' in lua
    assert 'if alt < 15 then return dir .. "の空の低いところ" end\n    if alt >= 50 then return dir .. "の空の高いところ" end\n    return dir .. "の空"' in sec
    # 八方位は、体の向き（FacingText）と同じ並び
    names = '{ "北", "北東", "東", "南東", "南", "南西", "西", "北西" }'
    assert names in sec and lua.count(names) >= 2

    # 柚月が読む文: 文書にある。責める語・急がせる語・回数は無い。見えていないときの文は、次にどうすれば見られるかまで書いてある
    i = lua.index('    if head == "Looked" then')
    texts = lua[i:lua.index('    if head == "WaitStarted" then', i)]
    said = [x for x in re.findall(r'return "((?:[^"\\\n]|\\.)*)"', texts) if "月" in x]
    said += [x for x in re.findall(r'"((?:[^"\\\n]|\\.)*月(?:[^"\\\n]|\\.)*)"', texts) if x not in said and "。" in x]
    assert len(said) >= 7, said
    for x in said:
        for w in ("せい", "間違", "不正", "忘れ", "何回", "回数", "制限", "上限", "早く", "今のうち", "控え", "注意", "だめ", "いけません", "失敗", "分かりません"):
            assert w not in x, (w, x)
    for line in ("月はいま沈んでいて、空に出ていないので、向きはそのままにしてあります。月が見えている間は、空の一行に、月のある向きと高さが出ます。",
                 "月はいま新月の頃で、太陽のそばにあって見えないので、向きはそのままにしてあります。月が見えている間は、空の一行に、月のある向きと高さが出ます。",
                 "月はいま沈んでいて、空に出ていないので、写真には写りません。", "月はいま雲の向こうにあって、写真には写りません。",
                 "月はいま新月の頃で、太陽のそばにあって見えないので、写真には写りません。", "月の写真を撮りました。"):
        assert line in texts and line in part, line
    assert texts.count("を送ると撮れます。") == 3, "見えていないときの写真の文が、次の手で終わっていません"
    # 案内は「見えている間」（「出ている間」だと、昇っても雲の向こうのときに、空の一行に向きが出ない。Codex 1 巡目）
    assert "月が出ている間は" not in lua
    # 低い月: 丘や山並みに隠れているかは台本が見ていないので、見た・撮ったときの文に一言足す
    low = "低い月は、丘や山並みの向こうに隠れていることがあります。"
    assert low in sec and low in part and texts.count("snowHooks.moonLowNote(") == 2

    # サテライト: 月は庭の物の一覧に無いが、撮れた絵は「Moon」の写真として残る（いなくなった物とは扱わない）
    photos = WS / "garden" / "photos"
    before = sorted(q.name for q in photos.glob("*.jpg")) if photos.is_dir() else []
    G.inputs.clear()
    r = run({"command": "act", "actions": [{"do": "Photo", "name": "Moon"}]})
    assert r["status"] == "ok" and re.fullmatch(r"garden/photos/\d{8}-\d{6}_Moon(_\d+)?\.jpg", r.get("image", "")), r
    assert len(sorted(q.name for q in photos.glob("*.jpg"))) == len(before) + 1
    assert "いなくなった" not in text_of(r) and [b.get("type") for b in G.inputs][-1] == "PhotoEnd", text_of(r)

    # 絵: 大きさ・海の模様・傾き・まわりの明るみ・昼の月
    assert "const MOON_SIZE = 58 " in js and "moon.scale.set(MOON_SIZE, MOON_SIZE, 1)" in js
    assert "絵の側の月の大きさ MOON_SIZE 58 のとき" in lua, "写真の倍率は、絵の側の月の大きさに合わせてあります（替えるときは両方）"
    assert "ctx.drawImage(moonMaria(), -c, -c)" in js, "海の模様を、ひとつながりの形で描いていません（丸を重ねると、寄せた写真で水玉に見える）"
    assert "if (q > 180) ctx.rotate(Math.PI)" in js, "欠けていく月で、海の模様を半回転させていません"
    assert "moonSprite.material.rotation = moonTilt(" in js and "return Math.atan2(sunDir.dot(u), sunDir.dot(r))" in js
    assert "moonHalo.visible = moonSprite.visible && moonHalo.material.opacity > 0.02" in js
    assert "drawMoon(moonTex, phase, night)" in js and "if (nq < 0.5) ctx.globalCompositeOperation = 'destination-out'" in js
    # 確かめ用の口は、ほかの Debug* と同じ関所を通る（本番では通らない）
    assert 'elseif inputType == "DebugMoon" then' in lua
    assert 'string.sub(inputType, 1, 5) == "Debug" and not snowHooks.debugEnabled' in lua

    # 説明書き（本番の庭に反映されてから入れた。2026-11-23 の起動し直しのあと）
    api = (world / "API.md").read_text(encoding="utf-8")
    assert '`{"toward": "Moon"}`' in api and '`{"name": "Moon"}`' in api
    h = run({"command": "help"})["data"]["help"]
    assert '{"do": "Look", "toward": "Moon"}' in h and '{"do": "Photo", "name": "Moon"}' in h, "説明書きに、月の指し方がありません"
    # 月の出入りの時刻・満ち欠けの暦は、説明に先に書かない（空の一行に、いまの様子が出る）
    for w in ("月の出", "月の入り", "新月", "満月の日", "月齢"):
        assert w not in h, w


def test_50_window_scene():
    """家の窓から見える庭を、一枚の景色の文にした（2026-12-21 カノン）: 数で切らない・目を引く順（① 動いている物 → ② 替わったところ
    → ③ 庭全体 → ④ 静かにある物）・同じ物はまとめる・同じあたりはつなぐ・場所のあとに「、」を打たない・見えない事や事情を書かない・
    柚月が見たかどうかを使わない。文そのものは、試しの庭で季節・時間帯・天気を変えて出して確かめる（garden/garden_inputs.md）。"""
    import re
    lua = (ROOT / "garden" / "worlds" / "garden" / "main.lua").read_text(encoding="utf-8")
    sec = lua[lua.index("-- 家の窓から見える庭（"):lua.index("local pendingFrom = nil")]
    window = sec[sec.index("textHooks.window = function(sky)"):]
    comp = sec[sec.index("textHooks.windowCompose = function(facts)"):sec.index("textHooks.window = function(sky)")]
    # 組の順に並べる（同じ組の中は足した順）。つなぐのは、② から ④ の同じ組・同じあたり・つなぐ形のある物の二つ
    assert "if a.f.g ~= b.f.g then return a.f.g < b.f.g end\n        return a.i < b.i" in comp
    assert "if b and a.g >= 2 and a.g == b.g and a.area == b.area and a.cont and plainA and plainB and not sameVerb then" in comp
    # 同じ動詞で終わる二つはつながない（「花壇にはチューリップが咲き、柚子の木には白い花が咲いている」にしない）
    assert "local sameVerb = b and textHooks.tail5(a.body) == textHooks.tail5(b.body)" in comp
    # どちらかがもう「、」でつないだ文なら、つながない（つなぎを三つ続けない。2026-12-22 カノン）
    assert 'local plainA = not string.find(a.body, "、", 1, true)' in comp
    assert '(b.topic == a.topic and "" or b.topic)' in comp
    # つなぐ形を書かなければ、「〜ている」で終わる文だけ「〜ていて」
    fact = sec[sec.index("textHooks.fact = function("):sec.index("textHooks.WINDOW_TONE")]
    assert 'string.sub(body, -#"ている") == "ている"' in fact and 'string.sub(body, 1, -#"いる" - 1) .. "いて"' in fact
    # 数で切らない。柚月が見たかどうか・くじは使わない
    assert "math.min(3, #" not in lua[lua.index("-- 庭に来る動物（姿が見える。"):lua.index("local pendingFrom = nil")]
    for w in ("prng(", "math.random", "lastSeen", "lastShown", "shownAt", "lookCount"):
        assert w not in sec, w
    # 夜は、雪の白さ・つらら・火・蛍・来ている動物のほかは書かない
    assert 'local seen = sky and sky.DayPhase ~= nil and sky.DayPhase ~= "night"' in window
    assert "if not seen then\n        big, inside, field, loop = false, false, false, false" in window
    for x in ("if seen and man and outside(man) and manWhere then", "    if seen then\n        addAll(textHooks.thingsWindow(sky, feederTaken, facts))"):
        assert x in window, x
    # 柚月が読む文（材料の場所の言葉と文の残り）: 場所のあとに「、」を打たない。誘う語・急がせる語・事情を推し量る語・足あとの主の名前を書かない
    files = sec + lua[lua.index("fruitHooks.grassWindow = function()"):lua.index("-- 丘の畑と山の雪（2026-11-23")] \
        + lua[lua.index("fruitHooks.farWindow = function()"):lua.index("-- 空と地面に起きること（2026-11-23")] \
        + lua[lua.index("fruitHooks.groundWindow = function(sky)"):lua.index("fruitHooks.groundDebug = function(d)")]
    pairs = re.findall(r'F\(\d, "[a-z]+", "([^"]*)", "([^"]*)"', files)
    assert len(pairs) >= 30, len(pairs)
    pairs += [("", b) for b in re.findall(r'\bC\(\d, "([^"]*)"', files)] + [("", b) for b in re.findall(r'f\.frost = "([^"]+)"', files)]
    for t, b in pairs:
        assert not t.endswith("、"), t
        b = b.replace("もう一本", "")  # 二本目の木の呼び方（「もうすぐ」などとは別）
        for w in ("ください", "ましょう", "みよう", "行って", "見に", "何回", "早く", "今のうち", "まだ", "もう", "制限", "上限", "注意", "控え",
                  "危", "無駄", "忘れ", "せい", "キツネ", "ウサギ", "クマ", "熊", "残っている", "来なかった", "食べなかった", "誰も", "きれい", "美し",
                  "寂", "寒そう", "楽し", "嬉"):
            if w == "残っている" and t == "遠くの山並みは":
                continue  # 山の高い所の雪（雪が残っているのは見える姿）
            assert w not in t + b, (w, t, b)
    # 替わったところは、暦（その姿になって何日目か）・天気の記録・物の様子だけで決める
    assert "fruitHooks.WINDOW_NEW_DAYS = 1" in lua and "fruitHooks.stageAge = function(at)" in lua
    snow = sec[sec.index("textHooks.snowChange = function()"):sec.index("textHooks.windowCompose = function(facts)")]
    assert "local items = snowHooks.weatherLog" in snow and 'if low <= 0 and depth > 0 then return "new" end' in snow
    # 同じ物はまとめる: 餌台で食べている動物がいれば、種の文は書かない。芝の色と霜は一つの文。庭の木は一つの文
    assert 'if f.key == "feeder" then feederTaken = true end' in window
    assert 'frost.topic, frost.body, frost.cont = "", grass.frost, nil' in window
    tw = sec[sec.index("textHooks.treeWindow = function(carpet)"):sec.index("textHooks.snowChange = function()")]
    assert "f.cont = nil -- ほかの物の文とはつながない" in tw and "local function C(g, body, cont)" in tw
    # 夜は動物も書かない。同時にある物は全部書く（畑・落ち葉・ひまわり・火・足あと・バケツ。Codex 1 巡目）
    assert "local animalFacts = seen and snowHooks.animalWindow and snowHooks.animalWindow() or {}" in window
    assert "if lantern and candle then" in window and "    if field and not big then" in window
    # 置いたままの物・空の餌台・空のバケツ・巣箱・柚子の木・池・花壇も書く（2026-12-22 カノン）。誰が置いたかは書かない
    things = sec[sec.index("textHooks.thingsWindow = function(sky, feederTaken, facts)"):sec.index("textHooks.window = function(sky)")]
    for x in ('"餌台には", "何ものっていない"', '"空に見える"', '実はついていない"', '"庭には", textHooks.thingsScene(yard, "ある", "あり", "も見える")',
              '"の上に重なっている"', '"柵の外の野原には", textHooks.thingsScene(fieldList, "ある", "あり", "も見える")',
              '"巣箱が" .. (hung >= 2 and (textHooks.approx(hung, "個")) or "") .. "掛かっている"',
              '"睡蓮の葉が浮かんでいる"', '"土と枯れた茎だけが見える"', '"にも雪が積もっている"'):
        assert x in things, x
    for w in ("置いた物", "柚月が", "あなた", "自分で", "誰か", "無くなった", "なくなった", "食べられ", "持って行"):
        assert w not in things.replace("外に置いたバケツ", "").replace("置いてある物の上", ""), w
    # 置いた物は景色の文にする（2026-12-22 カノン: 持ち物一覧のようにしない）。4 つからの物（おおよその数）を先に、2〜3 の物と
    # 一つだけの物（数を書かない）をあとへ。何の上に重なっているかは、実際に接している物だけ
    scene = sec[sec.index("textHooks.thingsScene = function(list, verb, joint, also)"):sec.index("textHooks.yuzuColor = function(part)")]
    assert 'local word, isExact = textHooks.approx(n, w.counter)' in scene and 'if #rough == 0 then lead, mid = exact, {} end' in scene
    assert 'tail = table.concat(mid, "、") .. "と" .. yaList(ones) .. also' in scene and 'return leadText .. joint .. "、" .. tail' in scene
    # おおよその数の物どうしは「、」で並べる（「積み木がたくさんと」と言わない。Codex 7 巡目）
    assert 'local leadText = #rough > 0 and table.concat(rough, "、") or (#exact > 0 and andList(exact) or "")' in scene
    assert 'return items[1] .. "や" .. table.concat(items, "、", 2)' in scene
    assert 'stacked[y.name][lower] = (stacked[y.name][lower] or 0) + 1' in things and 'body = w.key .. "は" .. lower .. "の上にのっている"' in things
    assert 'topic = (said == 0 and "外に置いたバケツの一つ" or "もう一つ") .. sy[3]' in things
    # 柵の外の木（Tree_Out_1〜5）も、窓から見える所にあれば書く。遠くの林と同じ姿なら一つの文（2026-12-22 カノン）
    out_t = sec[sec.index("textHooks.outsideTreesWindow = function()"):sec.index("textHooks.window = function(sky)")]
    assert 'string.match(part.Name, "^Tree_Out_") and textHooks.placeOf(part) == "field"' in out_t and 'part:GetAttribute("Fruit") ~= "yuzu"' in out_t
    assert 'forest.topic = "柵の外の木も野原の向こうの林も"' in window
    # 窓から見える所: 家の横・裏は書かない
    assert "textHooks.WINDOW_FAR_Z = 12" in sec and "if p.Z > textHooks.WINDOW_FAR_Z then return nil end" in sec
    assert 'if t.maker ~= "self" and t.fill < 0.5 and t.part.Parent and textHooks.placeOf(t.part) then' in window
    # 芝生の鳥は種類が違っても一つの文。「ついばんでいる」は、みんながそうしているときだけ（Codex 2 巡目）
    animals = lua[lua.index("-- 庭に来る動物（姿が見える。"):lua.index("-- 家の窓から見える庭（")]
    assert 'plain, alsoTopic, tail, merge = "芝生には", "芝生にも", "降りている", "lawn"' in animals
    assert "if m.merge == \"lawn\" then m.pecking = m.pecking and f.pecking end" in animals and "lawnDown" not in animals
    # 木: 色の分からない木がまじれば色を書かない。1 本だけ散っていれば「一本の木から赤い葉が散っている」（2026-12-22 カノン）
    assert "if not tone then unknown = true end" in tw and 'local leaves = (adj ~= "" and adj or "") .. "葉"' in tw
    # 同じ所で同じことをしている鳥は一文
    animals = lua[lua.index("-- 庭に来る動物（姿が見える。"):lua.index("-- 家の窓から見える庭（")]
    assert "m.body = birdsSay(m.whos, m.verb, m.comma)" in animals
    # 一種類なら「スズメが3羽、」。種類が違えば「スズメ2羽と、のどが桃色の小鳥1羽が」（2026-12-22 カノン: 助詞と次の言葉の境目を分かりやすく）
    assert 'if w.n <= 3 then return w.name .. "が" .. w.n .. "羽" .. (comma and "、" or "") .. verb end' in animals
    assert 'local list = #items == 2 and (items[1] .. "と、" .. items[2]) or table.concat(items, "、")' in animals
    assert 'items[i] = w.name .. w.n .. "羽"' in animals
    # 窓から何気なく眺めて分かる数（2026-12-22 カノン）: 3 つまでは数、4〜6 は「何羽か」「いくつか」、7〜10 は「小さな群れ」「いくつも」、
    # 11 からは「群れ」「たくさん」。種類の混じった 4 羽からは、種類ごとの数を書かずに見える種類を並べる。中の数は変えない
    assert 'if w.n <= 6 then return w.name .. "が何羽か" .. (comma and "、" or "") .. verb end' in animals
    assert 'return w.name .. (w.n <= 10 and "の小さな群れが" or "の群れが") .. verb' in animals
    assert 'return whole .. verb .. "。" .. names[1] .. "や、" .. table.concat(names, "、", 2) .. "が見える"' in animals
    assert 'textHooks.APPROX_WORDS = { ["個"] = { "いくつか", "いくつも", "たくさん" }, ["本"] = { "何本か", "何本も", "たくさん" } }' in sec
    assert 'if n <= 3 then return n .. counter, true end' in sec and 'return (n <= 6 and w[1]) or (n <= 10 and w[2]) or w[3], false' in sec
    for x in ('(piled >= total and "はどれも積み重なっている" or "の一部は積み重なっている")', 'if total > 1 and (total > 3 or c == "") then',
              'if not seenLower[lower] then', 'if isYard[o] then inPile[y.name][o] = true end', 'body = w.key .. "はほかの" .. w.key .. "の上にのっている"', 'local many = fruitTotal >= 2 and (textHooks.approx(fruitTotal, "個")) or ""',
              '(textHooks.approx(sp.n, "本"))', '"外に置いたバケツのうち" .. (textHooks.approx(n, "個"))'):
        assert x in things, x
    # 段階の違う木は「柵の外では葉が散りかけた木が1本あり、ほかの木は…」（2026-12-22 カノン: 「1本は葉が」の助詞の重なりを避ける）
    assert 'table.insert(parts, adnominal(phrase(grp)) .. "木が" .. (textHooks.approx(grp.n, "本")))' in out_t
    assert 'local body = table.concat(parts, "、") .. "あり、ほかの木は" .. phrase(groups[#groups])' in out_t
    assert 'return F(3, "near", "柵の外では", body, false), nil' in out_t
    # 「〜ている」の言い方は、どれも「〜た」で木に掛けられる（「〜でいる」も「〜だ」にする）
    phrases = re.findall(r'\[\d\] = "([^"]+)"', sec[sec.index("textHooks.OUTSIDE_TREE_PHRASE = {"):sec.index("textHooks.outsideTreesWindow = function()")])
    assert phrases and all(p.endswith("ている") or p.endswith("でいる") for p in phrases), phrases
    # 斜めに置いた物は、重なっている確証のある物だけ位置関係を書く（2026-12-22 カノン。物があることは置いた物の文が書く）
    assert "and textHooks.surelyOn(y.part, o) then" in things
    sure = sec[sec.index("textHooks.surelyOn = function(upper, lower)"):sec.index("textHooks.yuzuColor = function(part)")]
    # 書き落としは許し、取り違えは許さない（Codex 9 巡目）: 箱の形で、上も下もほぼ傾いていない物だけ。ほぼ直角の近道は使わない
    assert "if not (boxUpright(upper) and boxUpright(lower)) then return false end" in sure and "squared" not in sure
    assert "part.CFrame.UpVector.Y > 0.9999" in sure
    # 箱として見てよいのは積み木と木箱だけ（ボール・輪・雪玉・実・巣箱・種は形が違う。Codex 9・10 巡目）
    assert "textHooks.BOX_ROLES = { PickupObject = true, Crate = true }" in sec
    assert "return math.abs(x) <= lower.Size.X / 2 and math.abs(z) <= lower.Size.Z / 2" in sure
    # 窓の文のどこにも、4 つ以上をそのまま書く形（「.. n .. "個"」など）を残していない
    for x in ('fruitTotal .. "個"', 'hung .. "個"', 'sp.n .. "本"', 'grp.n .. "本"', 'w.n .. w.counter', '.. n .. "個" .. sy[3]'):
        assert x not in sec, x
    # 確かめ用の口は、いまの空の値を写して時間帯だけ差し替える
    assert "for k, v in pairs(skyNow or {}) do s[k] = v end\n        s.DayPhase = d.window" in lua


def test_51_new_body_numbers_match_everywhere():
    """体の形（player.glb・player_sit.glb）に合わせた数字が、本体と絵の側でそろっている（2026-12-25 の新しい体）"""
    import re
    lua = (ROOT / "garden" / "worlds" / "garden" / "main.lua").read_text(encoding="utf-8")
    js = (ROOT / "garden" / "worlds" / "garden" / "renderer" / "src" / "index.js").read_text(encoding="utf-8")
    a = re.search(r"^local SIT_DROP = ([0-9.]+)", lua, re.M).group(1)
    b = re.search(r"^\s*const SIT_DROP = ([0-9.]+)", js, re.M).group(1)
    assert a == b, (a, b)
    # ベンチは地面に置かれ（中心の高さ = 高さの半分）、絵は当たり判定の大きさに合わせて伸びる
    m = re.search(r'placeStatic\("Bench_1", Vector3\.new\(([0-9.]+), ([0-9.]+), ([0-9.]+)\), Vector3\.new\([-0-9.]+, ([0-9.]+),', lua)
    assert abs(float(m.group(2)) / 2 - float(m.group(4))) < 1e-6
    assert "model.scale.set(size[0] / 3.2, size[1] / 0.9, size[2] / 1.1)" in js
    # 輪郭線の殻が影を落とすと顔が黒くなる。印は体の所と、毎回の描き直しの所の両方で見る
    assert js.count("bodyShadowFlag(o, 'castShadow')") >= 2 and "bodyShadowFlag(child, 'castShadow')" in js
    # 撮影の確かめ用の仕掛けを本番に残さない
    for x in ("__bodyCam", "__hideThings", "__sizeMock", "__noFar", "__oldFront"):
        assert x not in js, x


def test_52_house_size_matches_everywhere():
    """家の大きさは main.lua の HOUSE.K 一つで決まり、絵・文・説明書きが、それと合っている（2026-12-25 に 1.7 倍）"""
    import re
    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8")
    k = float(re.search(r"^local HOUSE = \{ K = ([0-9.]+) \}", lua, re.M).group(1))
    front, x = 8.1 + 2.9 * k, 2.35 - 2.35 * k
    # 扉は柚月の体（高さ 5.0）より高い
    assert 3.15 * k > 5.0
    # 絵の側は、壁の箱の高さから倍率を出す。もとの寸法（壁 5.5）は両方で同じ
    assert "const houseScale = (size) => size[1] / 5.5" in js
    assert "Vector3.new(9.4 * HOUSE.K, 5.5 * HOUSE.K, 11.2 * HOUSE.K)" in lua
    # 柚月が読む場所の数字
    where = f"x が {round(x - 4.7 * k)}〜{round(x + 4.7 * k)}、z が {round(front)}〜{round(front + 11.2 * k)}"
    ja = (ROOT / "programs" / "garden" / "_lang" / "ja.json").read_text(encoding="utf-8")
    api = (world / "API.md").read_text(encoding="utf-8")
    assert where in ja and where in api, where
    shed = re.search(r'placeStatic\("Shed", Vector3\.new\(([\d.]+), ([\d.]+), ([\d.]+)\), Vector3\.new\(([\d.]+), ([\d.]+), (-?[\d.]+)\)', lua)
    assert abs(float(shed.group(2)) / 2 - float(shed.group(5))) < 1e-6
    assert float(shed.group(4)) + float(shed.group(1)) / 2 < 19.5  # 柵にめり込まない
    assert f"({round(float(shed.group(4)))}, {round(float(shed.group(6)))}) のあたり" in ja
    # 玄関の床と坂は、道をふさぐ物として見ず、物の一覧にも出さない
    assert "and not HOUSE.floor[part.Name]" in lua
    assert "HousePorch_" in (ROOT / "programs" / "garden" / "_look.py").read_text(encoding="utf-8")
    for name in ("__hcam", "__gardenCam"):
        assert name not in js, name


def test_53_faces():
    """表情（Face）: 名前が 台本・絵・体の形・説明 でそろっている。体に入っていないときは説明に出ない（2026-12-25）"""
    import importlib.util
    import re
    import struct
    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8")
    sec = lua[lua.index("local FACES = {"):lua.index("local byWord, byKey")]
    keys = [k for k in re.findall(r'key = "(\w*)"', sec) if k]
    names = re.findall(r'ja = "([^"]+)"', sec)
    assert len(keys) == 9 and len(names) == 10 and len(set(names)) == 10
    assert re.findall(r"'(\w+)'", re.search(r"const BODY_FACES = \[(.*?)\]", js).group(1)) == keys
    # 行動の途中で保存庫を読まない（待ちが入って、並びの結果に前の文が拾われる）
    face = lua[lua.index("snowHooks.face = function"):lua.index("snowHooks.faceText = function")]
    assert "GetAsync" not in face and "wait" not in face
    # 頼まれた名前を、結果の符号に入れない（「Walking」などが、続いている行動と取り違えられる）
    assert '"FaceFailed:NoSuch", ' in face and "NoSuch:" not in face
    # 腰かけたまま・見上げたままで選べる。家に戻ると、いつもの顔
    assert lua.count("snowHooks.faceReset(player)") == 2 and "KEEP_SEATED = { Face = true" in lua and 'inputType ~= "Wait" and inputType ~= "Face" then' in lua
    assert lua.index("snowHooks.faceReset(player) -- 家に戻ったら") < lua.index('setResult(player, "WentIn")')
    # 説明: 庭が名前を知らせたときだけ出る
    main = (ROOT / "programs" / "garden" / "main.py").read_text(encoding="utf-8")
    ja = json.loads((ROOT / "programs" / "garden" / "_lang" / "ja.json").read_text(encoding="utf-8"))
    assert ja["gd_help"].count("{faces}") == 1 and "{names}" in ja["gd_help_face"]
    assert 'text.replace("{faces}\\n"' in main
    # 読めるまで読み続ける（読めないだけのときに「表情の無い体」と言わない）。座った向きのカメラは、座った姿を描いているときだけ
    assert "ready = ready or {}" not in lua and "mode === 'front' && seated" in js
    # 夜は、体の自分で光る分を減らす（夜に体だけ明るく浮かないように）。昼の値は前と同じ
    assert "const BODY_DAY = { lit: 0.55, glow: 0.78, tint: [1, 1, 1] }" in js and "bodyNight = Math.min(1, night * 1.8)" in js and "updateBodyNight(globalThis.__gardenBody)" in js
    assert "bodyDim = Math.min(1, Math.max(BODY_DIM_MIN, onGround / BODY_NIGHT_LIGHT))" in js and "__hemiNow" not in js
    assert float(re.search(r"BODY_NIGHT = \{ lit: [0-9.]+, glow: ([0-9.]+)", js).group(1)) < 0.4
    # 体の GLB から名前を読む所（両方の姿に入っている物だけ）
    src = (ROOT / "garden" / "start_garden.py").read_text(encoding="utf-8")
    d = TMP / "faces_world" / "assets"
    d.mkdir(parents=True, exist_ok=True)

    def glb(path, targets):
        doc = json.dumps({"meshes": [{"extras": {"targetNames": targets}}, {}]}).encode()
        path.write_bytes(b"glTF" + struct.pack("<II", 2, 32 + len(doc)) + struct.pack("<I", len(doc)) + b"JSON" + doc + struct.pack("<I", 4) + b"BIN\0" + b"abcd")

    ns = {"os": os, "json": json, "struct": struct, "WORLD": str(d.parent)}
    exec(src[src.index("def body_faces():"):src.index("def write_weather_log(")], ns)
    assert ns["body_faces"]() == []
    glb(d / "player.glb", ["Side", "Happy", "Sad"])
    assert ns["body_faces"]() == []
    glb(d / "player_sit.glb", ["Happy", "Side"])
    assert ns["body_faces"]() == ["Happy", "Side"]
    glb(d / "player.glb", ["Happy", 3, None])
    assert ns["body_faces"]() == ["Happy"]
    # 物の引き継ぎが先。表情の失敗は巻き込まない
    assert src.index("        carry_keys(con, game)\n") < src.index("            write_faces(con, game)") < src.index("体の表情を調べられませんでした")
    # あるのに読めない・途中で切れているときは、「無い」とも「ある」とも言わない
    whole = (d / "player.glb").read_bytes()
    for broken in (b"xx", b"", whole[:-2], b"XXXX" + whole[4:], whole[:8] + struct.pack("<I", len(whole) + 4) + whole[12:] + b"tail"):
        (d / "player.glb").write_bytes(broken)
        try:
            ns["body_faces"]()
        except ValueError:
            continue
        raise AssertionError(("壊れた体を読めたことにした", len(broken)))


def test_54_garden_lamp():
    """庭園灯（2026-12-25）: 台本・絵・説明でそろっている。柚月の物が全部戻ってから立つ。もとの場所は、ほかの据え付けの物にも水たまりにも重ならない"""
    import math
    import re
    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8")
    sec = lua[lua.index("-- 庭園灯（Lamp_1。2026-12-25"):lua.index("-- 冬の庭: 雪の足あと・軒のつらら")]
    n = r"(-?[\d.]+)"
    x, z, yaw = (float(v) for v in re.search(r"local HOME = \{ " + n + ", " + n + ", " + n + r" \}", sec).groups())
    sx, sy, sz = (float(v) for v in re.search(r"local SIZE = Vector3\.new\(" + n + ", " + n + ", " + n + r"\)", sec).groups())
    assert sx == sz and "Vector3.new(HOME[1], PARK_Y, HOME[2])" in sec and "local PARK_Y = -60" in sec
    r = (sx + 0.4) / 2
    fixed = re.findall(r'placeStatic\("(FlowerBed_\d|Pond|Bench_1|Shed|Sign)", Vector3\.new\(([\d.]+), [\d.]+, ([\d.]+)\), Vector3\.new\((-?[\d.]+), [\d.]+, (-?[\d.]+)\)', lua)
    assert len(fixed) == 7, fixed
    for name, bx, bz, px, pz in fixed:
        assert abs(x - float(px)) > float(bx) / 2 + r or abs(z - float(pz)) > float(bz) / 2 + r, name
    spots = re.findall(r"\[(-?[\d.]+), (-?[\d.]+), ([\d.]+)\]", js[js.index("const PUDDLE_SPOTS = ["):js.index("const PUDDLE_WATER")])
    assert len(spots) == 12 and all(math.hypot(x - float(a), z - float(b)) > float(c) + sx / 2 for a, b, c in spots)
    # 柚月の物が全部戻ってから立てる。空いている所が無ければ立てない。場所は自分で残す
    assert "while not (objectsLoaded and snowLoaded) do" in sec and "if not x then return end" in sec and "while not placed and not objectsBroken do" in sec
    # 前の場所も、戻ってきた物と重ならないのを見てから。立つ前の保存で場所を忘れない。置いている途中は決めない。待っている間は名前で指せない
    assert "stand(" not in sec[sec.index("restore = function(v)"):sec.index("task.spawn(function()")] and "if kept then return { placed = true, x = kept[1]" in sec
    assert "if next(placingBlocks) ~= nil then return end" in sec
    assert 'part:GetAttribute("RenderRole") == "GardenLamp" and part:GetAttribute("Absent") == true then return nil end' in lua
    assert 'part:GetAttribute("RenderRole") ~= "GardenLamp" and part:GetAttribute("RenderRole") ~= "YuzuSprout"' in lua and "objectsExtra.lamp = {" in sec
    # 動かせる・動物がよける・指せる・上には置けない
    assert "Field = true, GardenLamp = true }\nlocal RELOCATE_LIMIT" in lua and "FeedTable = true, GardenLamp = true }" in lua
    assert 'elseif role == "GardenLamp" then\n        return part.Position + ' in lua and "庭園灯。石の台に立つ柱の腕に" in lua
    assert 'return nil, "OnLamp:" .. part.Name' in lua and 'a1 == "OnLamp"' in lua
    # 絵: 夜の灯りは玄関と同じ仕組み。高さは当たり判定に合わせる
    lamp = js[js.index("function buildGardenLamp(size)"):js.index("function buildSign(size)")]
    assert "if (role === 'GardenLamp') return buildGardenLamp(size)" in js and lamp.count("nightLamp(group,") == 1 and "dayShare" not in lamp
    assert "group.scale.setScalar(size[1] / 6.11)" in lamp and "group.position.y = -size[1] / 2" in lamp
    # 窓: 灯っている間だけ。明かりの中の物は、窓から見える物だけ
    window = lua[lua.index("textHooks.window = function(sky)"):]
    assert "if snowHooks.lampLit and snowHooks.lampLit(sky) then" in window and "textHooks.placeOf(o) == where" in window
    assert 'sky.DayPhase == "night" or sky.SunAltitude <= 1' in sec
    # 説明: 動かせる物の並びが、台本・道具・API.md でそろっている
    ja = (ROOT / "programs" / "garden" / "_lang" / "ja.json").read_text(encoding="utf-8")
    api = (world / "API.md").read_text(encoding="utf-8")
    for text in (lua, ja, api):
        assert text.count("物置・餌台・畑・庭園灯") == 1


def test_55_selfie_side():
    """自撮り（前から）を撮る側を柚月が選べる（2026-12-25）。名前が台本・絵・説明でそろっている"""
    import re
    world = ROOT / "garden" / "worlds" / "garden"
    lua = (world / "main.lua").read_text(encoding="utf-8")
    js = (world / "renderer" / "src" / "index.js").read_text(encoding="utf-8")
    sides = dict(re.findall(r'(\w+) = "([^"]+)"', re.search(r"snowHooks\.FRONT_SIDES = \{(.*?)\}", lua).group(1)))
    degs = {k: int(v) for k, v in re.findall(r"(\w+): (-?\d+)", re.search(r"const FRONT_SIDE_DEG = \{(.*?)\}", js).group(1))}
    assert list(sides) == list(degs) and len(sides) == 5
    # 左は負・右は正（柚月から見て）。真横より後ろへは回らない
    for k, deg in degs.items():
        assert abs(deg) <= 90 and (deg < 0) == ("左" in sides[k]) and (deg > 0) == ("右" in sides[k]), k
    # 選んでいなければ、柚月の体は左前（左の髪の三日月が写る）
    assert "FRONT_SIDE_DEG[root?.attributes?.CameraSide] ?? (near ? -30 : 30)" in js
    ja = (ROOT / "programs" / "garden" / "_lang" / "ja.json").read_text(encoding="utf-8")
    api = (world / "API.md").read_text(encoding="utf-8")
    fail = lua[lua.index('a1 == "UnknownSide"'):][:400]
    for k, name in sides.items():
        for text in (ja, api, fail):
            assert re.search(rf"\b{k}`?（{name}）", text), (k, text[:40])


def test_99_did_not_touch_real_places():
    """柚月が使い始めたあとも成り立つように、始める前の様子と比べる。"""
    assert _real_snapshot() == REAL_BEFORE, "本物の data / workspace / logs の庭のファイルが変わった"


if __name__ == "__main__":
    # 引数を渡せば、名前にそれを含むテストだけ回す（例: test_garden.py test_32 test_45）
    picks = sys.argv[1:]
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)
             and (not picks or any(p in n for p in picks))]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"ok   {name}")
        except Exception as e:
            import traceback
            failed += 1
            line = [fr.lineno for fr in traceback.extract_tb(e.__traceback__) if fr.filename.endswith("test_garden.py")][-1:]
            print(f"FAIL {name} (行 {line[0] if line else '?'}): {e!r}"[:600])
    SRV.shutdown()
    print(f"\n{len(tests) - failed}/{len(tests)} 通過")
    sys.exit(1 if failed else 0)
