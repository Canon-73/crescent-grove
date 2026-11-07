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
                elif do == "MoveTo":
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


def test_99_did_not_touch_real_places():
    """柚月が使い始めたあとも成り立つように、始める前の様子と比べる。"""
    assert _real_snapshot() == REAL_BEFORE, "本物の data / workspace / logs の庭のファイルが変わった"


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"ok   {name}")
        except Exception as e:
            failed += 1
            print(f"FAIL {name}: {e!r}")
    SRV.shutdown()
    print(f"\n{len(tests) - failed}/{len(tests)} 通過")
    sys.exit(1 if failed else 0)
