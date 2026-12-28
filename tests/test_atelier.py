# test_atelier.py
"""atelier（画像生成）サテライトの回帰テスト。

test_openbotcity.py / test_citron_editor.py と同じ流儀:
pytest 不要・自前ランナー・venv で直接実行する。

    venv\\Scripts\\python.exe tests\\test_atelier.py

**柚月サーバ（dev）は起動しない。ComfyUI も起動しない。ネットワークにも出ない。**
comfy モジュールの HTTP 呼び出しは全てモックに差し替える。
柚月の workspace を壊さないよう、CG_WORKSPACE を一時ディレクトリに差し替えてから import する。

検証項目:
  1. 全モジュールが import でき、REGISTRY にコマンド名の重複が無い
  2. コードが読む引数が全て manifest.yaml に宣言されている
     （未宣言だと _run_program が「未定義の引数」で弾き、コマンドが起動すらしない）
  3. prompt / negative_prompt に path_check: false が付いている
     （本文に "../" や "/" が入ると _run_program が呼び出しごと拒否する）
  4. コードが使う t() キーが ja.json / en.json の両方に存在する
  5. 引数なしで全コマンドを呼んでも例外を投げず dict を返し、エラーには回復のヒントが付く
  6. draw → status → pick_up の一巡が通り、workspace 配下に JPEG が置かれる
  7. ComfyUI が落ちている時に「待たずに」返る（＝イベントループを塞がない）
  8. 台帳がディスクに残り、job_id を忘れても status で拾い直せる
  9. 生成物が workspace の外に出ない（see_image / upload_artifact が受け付けなくなる）
 10. 実際の subprocess 経路（_run_program と同じ env）で main.py が動く
"""

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROGRAMS_DIR = PROJECT_ROOT / "programs"
AT_DIR = PROGRAMS_DIR / "atelier"
LANG_DIR = PROGRAMS_DIR / "_lang"

# --- 柚月の実データを絶対に触らないための隔離 -------------------------------
# config.py は import 時に CG_WORKSPACE を読んでパスを確定するため、
# import より前に一時ディレクトリへ向けておく必要がある。
_TMP_WS = tempfile.mkdtemp(prefix="atelier_test_ws_")
os.environ["CG_WORKSPACE"] = _TMP_WS
os.environ.setdefault("CG_LANG", "ja")
# 実在しないポートに向けて、取りこぼしがあっても本物へ飛ばないようにする
os.environ["CG_ATELIER_PORT"] = "59189"

sys.path.insert(0, str(PROGRAMS_DIR))   # _i18n
sys.path.insert(0, str(AT_DIR))         # config / comfy / jobs / main

import comfy      # noqa: E402
import config     # noqa: E402
import jobs       # noqa: E402
import launcher   # noqa: E402
import main as at_main  # noqa: E402

PASS, FAIL = [], []


def check(name, cond, extra=""):
    (PASS if cond else FAIL).append(name)
    print(("  OK  " if cond else "  NG  ") + name + ("" if cond else f"\n        -> {extra}"))


def section(title):
    print(f"\n=== {title} ===")


# --------------------------------------------------------------------------
# ComfyUI のモック
# --------------------------------------------------------------------------
def _png_bytes():
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (30, 60, 120)).save(buf, "PNG")
    return buf.getvalue()


class FakeComfy:
    """comfy モジュールを差し替えるモック。HTTP は一切発生しない。"""

    def __init__(self):
        self.alive = True
        self.submitted = []
        self.finish = True          # True なら投入直後に完成扱い
        self.status_str = "success"
        self.interrupted = False
        self.deleted = []
        self.freed = False

    def is_alive(self, timeout=2.0):
        return self.alive

    def queue_state(self, timeout=3.0):
        if not self.alive:
            raise comfy.ComfyDown("down")
        return (0, 0)

    def submit(self, graph, client_id="atelier", timeout=15.0):
        if not self.alive:
            raise comfy.ComfyDown("down")
        pid = f"pid-{len(self.submitted)}"
        self.submitted.append((pid, graph))
        return pid

    def history(self, prompt_id, timeout=10.0):
        if not self.alive:
            raise comfy.ComfyDown("down")
        if not self.finish:
            return None
        return {"__fake__": prompt_id}

    def parse_outputs(self, hist):
        if self.status_str != "success":
            return self.status_str, [], "boom"
        return "success", [{"filename": "x_00001_.png", "subfolder": "atelier", "type": "output"}], ""

    def fetch_image(self, filename, subfolder, ftype="output", timeout=30.0):
        if not self.alive:
            raise comfy.ComfyDown("down")
        return _png_bytes()

    def interrupt(self, timeout=5.0):
        self.interrupted = True

    def delete_queued(self, prompt_id, timeout=5.0):
        self.deleted.append(prompt_id)

    def free_memory(self, timeout=10.0):
        self.freed = True

    def build_graph(self, *a, **kw):
        return comfy.build_graph(*a, **kw)

    def build_graph_ideogram(self, *a, **kw):
        return comfy.build_graph_ideogram(*a, **kw)

    def snap_side(self, v):
        return comfy.snap_side(v)

    ComfyDown = comfy.ComfyDown
    ComfyError = comfy.ComfyError


fake = FakeComfy()
at_main.comfy = fake
# draw は既定で描き上がりを待つ。テストでは実時間を待たせない
config.WAIT_POLL_SEC = 0.02
config.WAIT_MAX_SEC = 0.5
# 空きの測り直しで実時間を待たせない
config.GPU_FREE_SETTLE_SEC = 0
# ランチャーを実際に起動しない（GPU も掴まない）
_spawned = []
at_main.ensure_open = lambda: (fake.alive, {"state": "starting"}) if fake.alive else (
    _spawned.append(1) or (False, {"state": "starting"}))
# GPU 問い合わせも止める（nvidia-smi を叩かない）
at_main.gpu_free_mb = lambda: 20000
import gpu as at_gpu  # noqa: E402
at_gpu.free_mb = lambda: 20000   # launcher 側の問い合わせ（gpu.room_for_draw の既定）も止める
# **テストから実際のプロセスを終了させない**（GPU1 を空ける処理。個別の検査では偽物を渡す）
_real_evict = at_gpu.evict_outsiders
at_gpu.evict_outsiders = lambda *a, **k: []
at_gpu._kill = lambda pid: None
config.EVICT_SETTLE_SEC = 0


def reset_state():
    for p in (config.JOBS_FILE, config.LAUNCHER_FILE):
        if p.exists():
            p.unlink()
    if config.GENERATED_DIR.exists():
        shutil.rmtree(config.GENERATED_DIR)
    fake.alive = True
    fake.finish = True
    fake.status_str = "success"
    _spawned.clear()


# --------------------------------------------------------------------------
section("1. 構造")
# --------------------------------------------------------------------------
import yaml  # noqa: E402

manifest = yaml.safe_load((AT_DIR / "manifest.yaml").read_text(encoding="utf-8"))
check("manifest の name が atelier", manifest.get("name") == "atelier", manifest.get("name"))
check("REGISTRY にコマンド重複が無い",
      len(at_main.REGISTRY) == len(set(at_main.REGISTRY)), sorted(at_main.REGISTRY))
check("必要なコマンドが揃っている",
      set(at_main.REGISTRY) == {"draw", "comic", "status", "pick_up", "cancel", "health",
                                "help", "manual"},
      sorted(at_main.REGISTRY))
check("timeout が宣言されている（既定30秒だと余裕が無い）",
      isinstance(manifest.get("timeout"), int) and manifest["timeout"] >= 30, manifest.get("timeout"))

# --------------------------------------------------------------------------
section("2. manifest の引数宣言（宣言漏れはコマンドを起動不能にする）")
# --------------------------------------------------------------------------
declared = {a["name"] for a in manifest.get("args", [])}
src = "\n".join((AT_DIR / f).read_text(encoding="utf-8")
                for f in ("main.py", "comfy.py", "jobs.py", "magic.py", "comic.py", "letter.py"))
used = set(re.findall(r'args\.get\(\s*["\']([a-zA-Z0-9_]+)["\']', src))
missing = sorted(used - declared)
check("コードが読む引数が全て manifest に宣言されている", not missing, f"未宣言: {missing}")

pc = {a["name"]: a.get("path_check", True) for a in manifest.get("args", [])}
check("prompt に path_check: false", pc.get("prompt") is False, pc.get("prompt"))
check("negative_prompt に path_check: false",
      pc.get("negative_prompt") is False, pc.get("negative_prompt"))
check("title / characters に path_check: false（4コマの題名と人物の説明は本文）",
      pc.get("title") is False and pc.get("characters") is False, (pc.get("title"), pc.get("characters")))

# --------------------------------------------------------------------------
section("3. i18n")
# --------------------------------------------------------------------------
all_src = "\n".join((AT_DIR / f).read_text(encoding="utf-8")
                    for f in ("main.py", "comfy.py", "jobs.py", "launcher.py", "config.py", "gpu.py",
                              "magic.py", "comic.py", "letter.py"))
keys = set(re.findall(r'(?<![\w.])t\(\s*["\']([a-zA-Z0-9_]+)["\']', all_src))
keys |= set(re.findall(r'\{\{t:([a-zA-Z0-9_]+)\}\}',
                       (AT_DIR / "manifest.yaml").read_text(encoding="utf-8")))
ja = json.loads((LANG_DIR / "ja.json").read_text(encoding="utf-8"))
en = json.loads((LANG_DIR / "en.json").read_text(encoding="utf-8"))
check("使用中の t() キーが ja.json に全てある", not (keys - ja.keys()), sorted(keys - ja.keys()))
check("使用中の t() キーが en.json に全てある", not (keys - en.keys()), sorted(keys - en.keys()))
check("ja/en のキー数が一致", len(ja) == len(en), f"{len(ja)} vs {len(en)}")
check("ja/en のキー集合が一致", ja.keys() == en.keys(),
      sorted(set(ja.keys()) ^ set(en.keys()))[:10])
unresolved = [k for k in keys if "{{t:" in ja.get(k, "")]
check("未解決マーカーが残っていない", not unresolved, unresolved)

# --------------------------------------------------------------------------
section("4. 引数なしで全コマンドを叩いても壊れない")
# --------------------------------------------------------------------------
reset_state()
for name, fn in sorted(at_main.REGISTRY.items()):
    try:
        r = fn({})
        ok = isinstance(r, dict)
        detail = type(r).__name__
    except Exception as e:
        ok, r, detail = False, {}, f"{type(e).__name__}: {e}"
    check(f"{name}() が dict を返す", ok, detail)
    if ok and r.get("error"):
        check(f"{name}() のエラーに回復のヒントが付く",
              bool(r.get("hint")) and ("example" in r or "pending_jobs" in r or "ready_jobs" in r),
              json.dumps(r, ensure_ascii=False)[:200])

# --------------------------------------------------------------------------
section("5. draw → status → pick_up の一巡")
# --------------------------------------------------------------------------
reset_state()
# 既定は「描き上がるまで待って、そのまま絵を返す」＝ツール1回で完結する
one = at_main.cmd_draw({"prompt": "a quiet night street, flat illustration, no text"})
check("draw 1回で絵の置き場所まで返る（ターンを終える問題を作らない）",
      one.get("state") == "done" and one.get("path"), one)
check("draw の戻り値に seed が入る（同じ絵を再現できる）",
      isinstance(one.get("seed"), int), one.get("seed"))
check("draw の戻り値が see_image に渡せる形",
      str(one.get("path", "")).startswith("generated/"), one.get("path"))

# nowait 指定なら従来どおり job_id だけ返す（大きいサイズ用）
reset_state()
d = at_main.cmd_draw({"prompt": "a quiet night street, flat illustration, no text",
                      "nowait": True})
check("nowait なら待たずに job_id を返す", d.get("state") == "drawing" and d.get("job_id"), d)
check("nowait でも seed を返す", isinstance(d.get("seed"), int), d.get("seed"))
check("nowait は次にやることを教える", bool(d.get("next")), d)
job_id = d.get("job_id")

st = at_main.cmd_status({"job_id": job_id})
check("status が done を返す", st.get("state") == "done", st)
check("status が pick_up を案内する", "pick_up" in (st.get("next") or ""), st.get("next"))

pu = at_main.cmd_pick_up({"job_id": job_id})
check("pick_up が成功する", pu.get("state") == "done" and pu.get("path"), pu)
rel = pu.get("path", "")
check("返るパスが workspace 相対（see_image がそのまま受け取れる）",
      rel.startswith("generated/") and not os.path.isabs(rel), rel)
saved = config.GENERATED_DIR / Path(rel).name
check("実ファイルが workspace 配下にある", saved.exists(), str(saved))
check("JPEG で保存されている", saved.suffix == ".jpg" and saved.read_bytes()[:2] == b"\xff\xd8",
      saved.suffix)
check("生成物が workspace の外に出ていない",
      str(saved.resolve()).startswith(str(config.WORKSPACE.resolve())), str(saved.resolve()))
check("pick_up が prompt と seed を返す（そのまま投稿に使える）",
      pu.get("prompt") and isinstance(pu.get("seed"), int), pu)

pend = at_main.cmd_status({})
check("回収済みは未回収一覧から消える",
      not any(j.get("job_id") == job_id for j in pend.get("pending", [])), pend)

# --------------------------------------------------------------------------
section("6. アトリエが閉じている時に待たずに返る")
# --------------------------------------------------------------------------
reset_state()
fake.alive = False
d2 = at_main.cmd_draw({"prompt": "test"})
check("閉じていても待たずに返る（生成完了を待たない）", d2.get("state") == "waiting_open", d2)
check("閉じていても job_id が返る（同じ依頼を2回させない）", bool(d2.get("job_id")), d2)
check("開けにいく処理が呼ばれた", bool(_spawned), _spawned)
held = jobs.get(d2["job_id"])
check("依頼が台帳に預けられる", held and held.get("state") == "waiting_open", held)
check("投入内容（graph）が保存される", bool(held and held.get("graph")), bool(held.get("graph")))
check("未投入なので prompt_id は無い", held.get("prompt_id") is None, held.get("prompt_id"))
st2 = at_main.cmd_status({"job_id": d2["job_id"]})
check("status が開店待ちを報告する", st2.get("state") == "waiting_open", st2)
pu3 = at_main.cmd_pick_up({"job_id": d2["job_id"]})
check("開店待ちを pick_up してもエラーにせず案内を返す",
      pu3.get("state") == "waiting_open" and pu3.get("next"), pu3)
cn = at_main.cmd_cancel({"job_id": d2["job_id"]})
check("未投入ジョブも cancel できる（prompt_id が None でも落ちない）",
      cn.get("state") == "cancelled", cn)
h = at_main.cmd_health({})
check("health が closed を報告", h.get("open") is False, h)
fake.alive = True

# ランチャーが開いた瞬間に預かり分を投入する
reset_state()
fake.alive = False
d5 = at_main.cmd_draw({"prompt": "held piece"})
fake.alive = True
import launcher as _lc
_lc.comfy = fake            # ランチャー側も同じモックに向ける
n = _lc.submit_waiting_jobs()
check("開いたら預かり分が投入される", n == 1, n)
after = jobs.get(d5["job_id"])
check("投入後は drawing になり prompt_id が付く",
      after.get("state") == "drawing" and after.get("prompt_id"), after)
check("投入後は graph を台帳から落とす（肥大防止）", not after.get("graph"), after.get("graph"))
st5 = at_main.cmd_status({"job_id": d5["job_id"]})
check("預かり分もそのまま完成まで追える", st5.get("state") == "done", st5)

# ランチャー状態の鮮度判定
reset_state()
_lc.write_state(pid=99999, state="ready", comfy_pid=1)
check("ハートビートが新しければ ready と報告", _lc.effective_state() == "ready",
      _lc.effective_state())
stale = _lc.read_state()
stale["heartbeat"] = 0      # 強制終了で取り残された状態を再現
config.LAUNCHER_FILE.write_text(json.dumps(stale), encoding="utf-8")
check("ハートビートが古ければ stopped と報告（強制終了で ready のまま残る問題）",
      _lc.effective_state() == "stopped", _lc.effective_state())

# --------------------------------------------------------------------------
section("7. 台帳がディスクに残る（job_id を忘れても拾える）")
# --------------------------------------------------------------------------
reset_state()
fake.finish = False          # 描き終わらない状態にする
d3 = at_main.cmd_draw({"prompt": "pending piece"})
jid = d3["job_id"]
check("台帳ファイルが作られる", config.JOBS_FILE.exists(), str(config.JOBS_FILE))
ledger = json.loads(config.JOBS_FILE.read_text(encoding="utf-8"))
check("台帳に prompt と seed が保存される",
      ledger["jobs"][-1].get("prompt") and ledger["jobs"][-1].get("seed") is not None, ledger)
lst = at_main.cmd_status({})
check("引数なし status で未回収が拾える",
      any(j.get("job_id") == jid for j in lst.get("pending", [])), lst)
pu2 = at_main.cmd_pick_up({"job_id": jid})
check("未完成を pick_up したら drawing と案内が返る（エラーにしない）",
      pu2.get("state") == "drawing" and pu2.get("next"), pu2)

# --------------------------------------------------------------------------
section("8. 失敗時の扱い")
# --------------------------------------------------------------------------
reset_state()
fake.status_str = "error"
d4 = at_main.cmd_draw({"prompt": "will fail"})
st4 = at_main.cmd_status({"job_id": d4["job_id"]})
check("失敗が error として返る", st4.get("state") == "error", st4)
check("失敗に次の行動が示される", bool(st4.get("next")), st4)
fake.status_str = "success"

reset_state()
bad = at_main.cmd_draw({})
check("prompt 無しはエラー＋呼び出し例", bad.get("error") and bad.get("example"), bad)
check("呼び出し例がそのまま実行できる形",
      bad["example"].get("command") == "draw" and bad["example"].get("prompt"), bad.get("example"))
nf = at_main.cmd_status({"job_id": "no-such-id"})
check("存在しない job_id はエラー＋一覧の案内", nf.get("error") and nf.get("hint"), nf)

# --------------------------------------------------------------------------
section("9. グラフ組み立て")
# --------------------------------------------------------------------------
g = comfy.build_graph("hello", "", 1024, 1024, 12, 1.0, 42, "atelier/x")
check("Krea2 のモデル一式が乗る",
      g["1"]["inputs"]["unet_name"] == config.UNET_NAME
      and g["2"]["inputs"]["clip_name"] == config.CLIP_NAME
      and g["3"]["inputs"]["vae_name"] == config.VAE_NAME, g["1"])
check("CLIPLoader の type が krea2", g["2"]["inputs"]["type"] == "krea2", g["2"])
check("prompt がそのまま CLIPTextEncode に渡る（JSON領域指定も同じ経路）",
      g["5"]["inputs"]["text"] == "hello", g["5"])
layout = json.dumps({"scene": "x", "regions": [{"bbox": [0, 0, 1, 1], "description": "y"}]})
g2 = comfy.build_graph(layout, "", 512, 512, 8, 1.0, 1, "p")
check("JSON 領域指定も文字列として素通しされる", g2["5"]["inputs"]["text"] == layout, g2["5"])
check("Turbo の推奨設定（euler / simple）", g["8"]["inputs"]["sampler_name"] == "euler"
      and g["8"]["inputs"]["scheduler"] == "simple", g["8"]["inputs"])

# 値の丸め
reset_state()
big = at_main.cmd_draw({"prompt": "x", "width": 99999, "height": 1, "steps": 999, "cfg": 99})
job = jobs.get(big["job_id"])
check("サイズが上下限に丸められる",
      job["width"] == config.MAX_SIDE and job["height"] == config.MIN_SIDE,
      (job["width"], job["height"]))
check("cfg が 3.0 以下に丸められる（超えると彩度が飛ぶ）", job["cfg"] <= 3.0, job["cfg"])

# --------------------------------------------------------------------------
section("10. 実際の subprocess 経路（_run_program と同じ env）")
# --------------------------------------------------------------------------
env = os.environ.copy()
env["CG_WORKSPACE"] = _TMP_WS
env["CG_LANG"] = "ja"
env["CG_PROJECT_ROOT"] = str(PROJECT_ROOT)
env["PYTHONIOENCODING"] = "utf-8"
env["PYTHONPATH"] = str(PROGRAMS_DIR) + os.pathsep + env.get("PYTHONPATH", "")
env["CG_ATELIER_PORT"] = "59189"   # 誰も listen していないポート

for payload, label in (({"command": "help"}, "help"),
                       ({"command": "health"}, "health"),
                       ({}, "引数なし")):
    p = subprocess.run([sys.executable, str(AT_DIR / "main.py")],
                       input=json.dumps(payload), capture_output=True, text=True,
                       encoding="utf-8", cwd=_TMP_WS, env=env, timeout=60)
    ok = p.returncode == 0 and p.stdout.strip()
    check(f"subprocess: {label} が JSON を返す", bool(ok),
          f"rc={p.returncode} stderr={p.stderr[:300]}")
    if ok:
        try:
            out = json.loads(p.stdout)
            check(f"subprocess: {label} の JSON が読める", "status" in out,
                  p.stdout[:200])
        except Exception as e:
            check(f"subprocess: {label} の JSON が読める", False, f"{e}: {p.stdout[:200]}")

# help の中身がモデルの事実を伝えているか
hp = at_main.cmd_help({})
check("help に画風の注意がある",
      any("写真" in s or "photograph" in s for s in hp["about_this_model"]), hp["about_this_model"])
check("help に文字化けの注意と抑止句がある",
      any("no text" in s for s in hp["about_this_model"]), hp["about_this_model"])
check("help に JSON 領域指定の実例がある",
      "regions" in hp["layout_example"] and "bbox" in hp["layout_example"]["regions"][0],
      hp.get("layout_example"))
check("help の example がそのまま draw に渡せる",
      hp["example"].get("command") == "draw" and hp["example"].get("prompt"), hp.get("example"))
check("help が manual の存在を伝える",
      "manual" in hp["commands"] and hp.get("read_more"), hp.get("read_more"))

# --------------------------------------------------------------------------
section("11. 手引き（manual）")
# --------------------------------------------------------------------------
man_dir = AT_DIR / "manual"
check("ja / en の手引きが両方ある",
      (man_dir / "ja.md").exists() and (man_dir / "en.md").exists(),
      sorted(p.name for p in man_dir.glob("*.md")) if man_dir.exists() else "manual/ が無い")

mres = at_main.cmd_manual({})
body = mres.get("manual", "")
check("manual コマンドが本文を返す", len(body) > 1000, len(body))
check("manual が現在の言語（ja）を返す", "アトリエの手引き" in body, body[:60])

for lang in ("ja", "en"):
    md = (man_dir / f"{lang}.md").read_text(encoding="utf-8")
    check(f"{lang}: 画風の軸が説明されている",
          ("媒体" in md or "Medium" in md) and ("光" in md or "Light" in md), lang)
    check(f"{lang}: 文字の抑止句が実際に使える形で載っている",
          "no text, no signs, no lettering" in md, lang)
    check(f"{lang}: JSON 領域指定の bbox 例がある", '"bbox"' in md and "regions" in md, lang)
    check(f"{lang}: seed の使い分けが書かれている",
          "seed" in md and ("再現" in md or "reproducible" in md.lower()), lang)
    check(f"{lang}: negative_prompt が cfg 1.0 で効かないことが書かれている",
          "negative_prompt" in md and ("1.0" in md), lang)
    # 作例集にしない方針の担保: 定型呪文を勧めていないこと
    check(f"{lang}: 審美スコアラー向けの定型呪文を載せていない",
          "masterpiece" not in md.lower() and "best quality" not in md.lower(), lang)

# 見出し構成が ja / en で揃っているか（片方だけ節が欠けるのを防ぐ）
def heads(md):
    return [l.split(" ", 1)[0] for l in md.splitlines() if l.startswith("## ")]
check("ja / en の節数が一致",
      len(heads((man_dir / "ja.md").read_text(encoding="utf-8")))
      == len(heads((man_dir / "en.md").read_text(encoding="utf-8"))),
      (len(heads((man_dir / "ja.md").read_text(encoding="utf-8"))),
       len(heads((man_dir / "en.md").read_text(encoding="utf-8")))))

# subprocess 経路でも読めるか（PYTHONPATH 注入下でファイルを引けること）
p = subprocess.run([sys.executable, str(AT_DIR / "main.py")],
                   input=json.dumps({"command": "manual"}), capture_output=True, text=True,
                   encoding="utf-8", cwd=_TMP_WS, env=env, timeout=60)
ok = p.returncode == 0 and p.stdout.strip()
check("subprocess: manual が読める", bool(ok), f"rc={p.returncode} stderr={p.stderr[:300]}")
if ok:
    out = json.loads(p.stdout)
    check("subprocess: manual の本文が返る",
          len(out.get("data", {}).get("manual", "")) > 1000,
          len(out.get("data", {}).get("manual", "")))

# --------------------------------------------------------------------------
section("12. ランチャーのアイドル判定")
# --------------------------------------------------------------------------
# 実際に踏んだバグ: 台帳がまだ無いと jobs.last_use() が 0 を返し、
# 「UNIX元期からずっと未使用」と判定されて起動直後に自分で落ちる。
# 初回の draw は "opening" を返すだけでジョブを積まないため、初回利用で必ず起きる。
reset_state()
check("台帳が無いとき last_use は 0", jobs.last_use() == 0, jobs.last_use())

import time as _time
_now = _time.time()
# 修正後の式: 自分の起動時刻を下限に敷く
idle_fixed = _now - max(jobs.last_use(), _now)
idle_broken = _now - max(jobs.last_use(), 0)
check("台帳が無くても起動直後は「未使用時間ゼロ」と判定される",
      idle_fixed < 1, idle_fixed)
check("（旧実装なら即停止する条件だったことの確認）",
      idle_broken > config.IDLE_STOP_SEC, idle_broken)

launcher_src = (AT_DIR / "launcher.py").read_text(encoding="utf-8")
check("launcher が起動時刻を下限に使っている",
      "max(jobs.last_use(), started_at)" in launcher_src,
      "started_at を下限にしていない")
check("launcher が起動時刻を記録している",
      "started_at = time.time()" in launcher_src, "started_at が無い")

# --------------------------------------------------------------------------
section("13. 黒いコンソール窓を出さない")
# --------------------------------------------------------------------------
# 実際に踏んだ問題: DETACHED_PROCESS は「親のコンソールを継承しない」フラグだが、
# Windows 11 では新しいコンソールが割り当てられて Windows Terminal が窓を開き、
# プロセス終了後も空の窓が残る。柚月が自律的に描くたびにデスクトップへ窓が湧く。
main_src = (AT_DIR / "main.py").read_text(encoding="utf-8")
gpu_src = (AT_DIR / "gpu.py").read_text(encoding="utf-8")
for name, src in (("main.py", main_src), ("launcher.py", launcher_src), ("gpu.py", gpu_src)):
    check(f"{name}: DETACHED_PROCESS を使っていない",
          "DETACHED_PROCESS" not in src.replace("DETACHED_PROCESS は", "")
          .replace("DETACHED_PROCESS を使ってはいけない", "")
          .replace("DETACHED_PROCESS は使わない", ""),
          "DETACHED_PROCESS が残っている")
    check(f"{name}: CREATE_NO_WINDOW を使っている", "CREATE_NO_WINDOW" in src, name)

# 外部コマンドを起動する箇所すべてに creationflags が付いているか
import re as _re2
for name, src in (("main.py", main_src), ("launcher.py", launcher_src), ("gpu.py", gpu_src)):
    calls = _re2.findall(r'subprocess\.(?:run|Popen)\((.*?)\n\s*\)', src, _re2.DOTALL)
    bad = [c[:60] for c in calls if "creationflags" not in c]
    check(f"{name}: 全ての外部コマンド起動に creationflags が付いている", not bad, bad)

if os.name == "nt":
    check("常駐用に pythonw.exe を選ぶ（コンソールを持たないバイナリ）",
          at_main._background_python().endswith("pythonw.exe"),
          at_main._background_python())
    flags = at_main._no_window_flags()
    check("CREATE_NO_WINDOW が立っている",
          bool(flags & subprocess.CREATE_NO_WINDOW), flags)
    check("DETACHED_PROCESS が立っていない",
          not (flags & getattr(subprocess, "DETACHED_PROCESS", 0)), flags)

# --------------------------------------------------------------------------
section("14. 家のスタジオと GPU1 を交代で使う（曲を作っている間は待つ）")
# --------------------------------------------------------------------------
import time as _t14
reset_state()
fake.alive = True
at_main.gpu_free_mb = lambda: 6000     # 曲を作っている最中の空き（3 分台で約 5〜8GB）
at_gpu.free_mb = lambda: 6000
before = len(fake.submitted)
w = at_main.cmd_draw({"prompt": "wait for the gpu", "nowait": True})
check("GPU1 が足りなければ描き始めず預かる（waiting_gpu）",
      w.get("state") == "waiting_gpu" and w.get("job_id"), w)
check("預かっている間は ComfyUI に投入しない", len(fake.submitted) == before, len(fake.submitted))
held_gpu = jobs.get(w["job_id"])
check("投入内容（graph）と待ち始めた時刻を保持",
      held_gpu.get("graph") and held_gpu.get("gpu_wait_since") and not held_gpu.get("prompt_id"), held_gpu)
check("待っている理由と次にやることを伝える",
      bool(w.get("message")) and "status" in (w.get("next") or ""), w)
st14 = at_main.cmd_status({"job_id": w["job_id"]})
check("status が GPU 待ちを報告する", st14.get("state") == "waiting_gpu" and st14.get("message"), st14)
pu14 = at_main.cmd_pick_up({"job_id": w["job_id"]})
check("GPU 待ちを pick_up してもエラーにせず案内を返す",
      pu14.get("state") == "waiting_gpu" and pu14.get("next"), pu14)
check("ランチャーは空くまで投入しない", _lc.submit_waiting_jobs() == 0, jobs.get(w["job_id"]))
check("待っている間も waiting_gpu のまま", jobs.get(w["job_id"]).get("state") == "waiting_gpu",
      jobs.get(w["job_id"]))
at_gpu.free_mb = lambda: 23000         # 曲ができて GPU1 が空いた
check("空いたらランチャーが投入する", _lc.submit_waiting_jobs() == 1, jobs.get(w["job_id"]))
after14 = jobs.get(w["job_id"])
check("投入後は drawing になり graph を落とす",
      after14.get("state") == "drawing" and after14.get("prompt_id") and not after14.get("graph"), after14)

# 待つ上限を過ぎたら、ご主人様が別の用途で使っているとみなして以前どおり描き始める
reset_state()
at_main.gpu_free_mb = lambda: 6000
at_gpu.free_mb = lambda: 6000
w2 = at_main.cmd_draw({"prompt": "long wait", "nowait": True})
jobs.update(w2["job_id"], gpu_wait_since=_t14.time() - config.GPU_WAIT_MAX_SEC - 1)
check("待つ上限を過ぎたら空きが足りなくても描き始める（追い出さない方針を保つ）",
      _lc.submit_waiting_jobs() == 1 and jobs.get(w2["job_id"]).get("state") == "drawing",
      jobs.get(w2["job_id"]))

# 閉店中に預かった依頼も、開いた時点で GPU が足りなければ GPU 待ちに回る
reset_state()
fake.alive = False
w3 = at_main.cmd_draw({"prompt": "closed and busy", "nowait": True})
fake.alive = True
check("閉店中の預かりは waiting_open", jobs.get(w3["job_id"]).get("state") == "waiting_open",
      jobs.get(w3["job_id"]))
check("開いても GPU が足りなければ投入しない", _lc.submit_waiting_jobs() == 0, jobs.get(w3["job_id"]))
check("GPU 待ちに切り替わり待ち始めの時刻が付く",
      jobs.get(w3["job_id"]).get("state") == "waiting_gpu"
      and jobs.get(w3["job_id"]).get("gpu_wait_since"), jobs.get(w3["job_id"]))

# ComfyUI が前の絵のモデルを抱えている分は、描くのに使えるので空きとして数える
fake.system_stats = lambda timeout=2.0: {"devices": [{"torch_vram_total": 17500 * 2 ** 20}]}
ok14, _ = at_gpu.room_for_draw(fake, lambda: 6000)
check("ComfyUI が抱えている VRAM は空きとして数える", ok14 is True, ok14)
del fake.system_stats
ok14b, _ = at_gpu.room_for_draw(fake, lambda: None)
check("空きが測れなければ止めない", ok14b is True, ok14b)

# ランチャーがいない（ComfyUI だけが残っている）と、預かった絵を投入する役がいない
reset_state()
at_main.gpu_free_mb = lambda: 6000
at_gpu.free_mb = lambda: 6000
w4 = at_main.cmd_draw({"prompt": "no launcher", "nowait": True})
check("（前提）GPU 待ちで預かる", jobs.get(w4["job_id"]).get("state") == "waiting_gpu", jobs.get(w4["job_id"]))
check("（前提）ランチャーは動いていない", not _lc.launcher_running(), _lc.read_state())
at_gpu.free_mb = lambda: 23000
st_w4 = at_main.cmd_status({"job_id": w4["job_id"]})
check("ランチャーがいなくても、status のときに代わりに投入する（取り残さない）",
      jobs.get(w4["job_id"]).get("prompt_id") and st_w4.get("state") in ("drawing", "done"), st_w4)

# 投入はランチャーと status の代わり投入の2か所から起きうる。同じ絵を二重に投入しない
reset_state()
at_main.gpu_free_mb = lambda: 6000
at_gpu.free_mb = lambda: 6000
w5 = at_main.cmd_draw({"prompt": "no double submit", "nowait": True})
at_gpu.free_mb = lambda: 23000
_before5 = len(fake.submitted)
_held5 = _lc._try_submit_lock()
check("（前提）投入のロックを取れる", _held5 is not None, _held5)
check("誰かが投入している最中は、ランチャーも投入しない", _lc.submit_waiting_jobs() == 0, "")
at_main.cmd_status({"job_id": w5["job_id"]})
check("誰かが投入している最中は、status の代わり投入もしない",
      len(fake.submitted) == _before5 and jobs.get(w5["job_id"]).get("state") == "waiting_gpu",
      (len(fake.submitted), jobs.get(w5["job_id"])))
_lc._release_submit_lock(_held5)
check("ロックが外れたら1回だけ投入する",
      _lc.submit_waiting_jobs() == 1 and len(fake.submitted) == _before5 + 1
      and _lc.submit_waiting_jobs() == 0, (len(fake.submitted), jobs.get(w5["job_id"])))

at_main.gpu_free_mb = lambda: 20000
at_gpu.free_mb = lambda: 20000

# --------------------------------------------------------------------------
section("15. 文字の筆（Ideogram 4）")
# --------------------------------------------------------------------------
import magic as at_magic  # noqa: E402

# --- グラフ ---
cap = json.dumps({"high_level_description": "x",
                  "compositional_deconstruction": {"background": "b", "elements": []}})
gi = comfy.build_graph_ideogram(cap, 1024, 1024, 12, 7, "atelier/x")
unets = sorted(n["inputs"]["unet_name"] for n in gi.values() if n["class_type"] == "UNETLoader")
check("本体と無条件側の 2 モデルが乗る",
      unets == sorted([config.IDEO_UNET_NAME, config.IDEO_UNCOND_NAME]), unets)
clip = next(n for n in gi.values() if n["class_type"] == "CLIPLoader")
check("CLIPLoader の type が ideogram4", clip["inputs"]["type"] == "ideogram4", clip["inputs"])
guider = next(n for n in gi.values() if n["class_type"] == "DualModelGuider")
check("無条件側は ZeroOut した条件と別モデルで走る",
      gi[guider["inputs"]["negative"][0]]["class_type"] == "ConditioningZeroOut"
      and gi[guider["inputs"]["model_negative"][0]]["inputs"]["unet_name"] == config.IDEO_UNCOND_NAME,
      guider["inputs"])
check("終盤だけ cfg を落とす CFGOverride が本体側に挟まる",
      gi[guider["inputs"]["model"][0]]["class_type"] == "CFGOverride", guider["inputs"]["model"])
enc = next(n for n in gi.values() if n["class_type"] == "CLIPTextEncode")
check("説明（JSON）がそのまま渡る", enc["inputs"]["text"] == cap, enc["inputs"]["text"][:60])
for st, want in ((12, (0.5, 1.75)), (20, (0.0, 1.75)), (48, (0.0, 1.5)), (16, (0.5, 1.75)),
                 (30, (0.0, 1.75))):
    sch = next(n for n in comfy.build_graph_ideogram(cap, 1024, 1024, st, 1, "p").values()
               if n["class_type"] == "Ideogram4Scheduler")["inputs"]
    check(f"steps {st} → 配布元の段階の mu/std", (sch["mu"], sch["std"]) == want and sch["steps"] == st,
          sch)
check("辺は 16 の倍数に切り上げ", comfy.snap_side(1000) == 1008 and comfy.snap_side(1024) == 1024
      and comfy.snap_side(99999) == config.MAX_SIDE, (comfy.snap_side(1000),))

# --- 文章の直し（LLM は呼ばない）---
check("柚月が自分で書いた JSON は見分けられる", at_magic.parse_caption(cap) is not None)
check("Krea 向けの領域指定 JSON は別物として扱う",
      at_magic.parse_caption(json.dumps({"scene": "x", "regions": []})) is None)
check("平文は JSON ではない", at_magic.parse_caption("夕方の海") is None)
check("括弧と引用符の中身を拾う",
      at_magic.quoted_strings("看板に「三日月の森」、下に 'FEB 6' と \"Open\"") ==
      ["三日月の森", "Open", "FEB 6"], at_magic.quoted_strings("看板に「三日月の森」、下に 'FEB 6' と \"Open\""))
check("所有格のアポストロフィを引用と取り違えない",
      at_magic.quoted_strings("Yuzuki's room and the cat's bed") == [],
      at_magic.quoted_strings("Yuzuki's room and the cat's bed"))

plain = "海辺の看板に「柚月の小さな図書室」と書いてある"
raw = {"aspect_ratio": "1:1", "high_level_description": "A sign.",
       "compositional_deconstruction": {"background": "A beach.", "elements": [
           {"desc": "A wooden sign.", "bbox": [300, 300, 700, 700], "type": "obj"},
           {"type": "text", "text": "OPEN DAILY", "desc": "invented", "bbox": [10, 10, 90, 90]},
           {"type": "text", "text": "柚月の小さな\n図書室", "desc": "brush", "bbox": [1, 2, 3]},
           {"type": "bogus", "desc": "x"}]}}
norm = at_magic.normalize(raw, plain)
els = norm["compositional_deconstruction"]["elements"]
check("余計なトップレベルのキーを落とす", "aspect_ratio" not in norm, list(norm))
check("柚月が書いていない文字は入れない", all(e.get("text") != "OPEN DAILY" for e in els), els)
check("改行で分けられても柚月の文字として残す",
      any(e.get("text") == "柚月の小さな\n図書室" for e in els), els)
check("崩れた bbox は外す（要素は残す）",
      all("bbox" not in e for e in els if e["type"] == "text"), els)
check("要素のキー順が学習時の並び",
      all(list(e) == [k for k in ("type", "bbox", "text", "desc", "color_palette") if k in e]
          for e in els), [list(e) for e in els])
norm2 = at_magic.normalize({"compositional_deconstruction": {"background": "b", "elements": []}}, plain)
check("囲まれていた文字が抜けていたら、一字も変えずに足す",
      [e["text"] for e in norm2["compositional_deconstruction"]["elements"]] == ["柚月の小さな図書室"],
      norm2)
try:
    at_magic.normalize({"compositional_deconstruction": {"elements": []}}, plain)
    check("background が無い返事は使わない", False, "例外にならなかった")
except at_magic.MagicError:
    check("background が無い返事は使わない", True)
check("包むだけの保険を持たない（実機で灰色の板になると確認済み）",
      not hasattr(at_magic, "wrap_minimal"))

# --- 直しの係（LLM）への頼み方。通信はしない ---
_saved_env = {k: os.environ.pop(k, None) for k in config.MAGIC_KEY_ENVS}
try:
    at_magic.ask_llm("x", 1024, 1024)
    check("キーが無ければ通信せずに MagicError", False, "例外にならなかった")
except at_magic.MagicError as e:
    check("キーが無ければ通信せずに MagicError", "api key" in str(e), str(e))
os.environ["CG_LLM_DEEPSEEK_API_KEY"] = "test-key-not-real"
_sent = {}


class _FakeResp:
    def __init__(self, payload):
        self._p = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._p

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _fake_urlopen(req, timeout=None):
    _sent["url"] = req.full_url
    _sent["auth"] = req.get_header("Authorization")
    _sent["body"] = json.loads(req.data.decode("utf-8"))
    reply = {"high_level_description": "A sign.", "compositional_deconstruction": {
        "background": "A beach.", "elements": [{"type": "text", "text": "柚月の小さな図書室", "desc": "d"}]}}
    return _FakeResp({"choices": [{"message": {"content": json.dumps(reply, ensure_ascii=False)}}]})


_orig_urlopen = at_magic.urllib.request.urlopen
at_magic.urllib.request.urlopen = _fake_urlopen
try:
    got = at_magic.ask_llm("海辺の看板に「柚月の小さな図書室」", 1024, 768)
finally:
    at_magic.urllib.request.urlopen = _orig_urlopen
check("OpenAI 互換の chat/completions に頼む", _sent["url"].endswith("/chat/completions"), _sent.get("url"))
check("サーバから受け継いだキーで認証する", _sent["auth"] == "Bearer test-key-not-real", _sent.get("auth"))
check("思考オフ・JSON 指定で頼む",
      _sent["body"].get("thinking") == {"type": "disabled"}
      and _sent["body"].get("response_format") == {"type": "json_object"}, _sent["body"].keys())
_msgs = _sent["body"]["messages"]
check("会話の文脈を積まない（指示文と柚月の文章の 2 通だけ）",
      [m["role"] for m in _msgs] == ["system", "user"] and "1024x768" in _msgs[1]["content"],
      [m["role"] for m in _msgs])
check("返事から整えた説明が得られる",
      got["compositional_deconstruction"]["elements"][0]["text"] == "柚月の小さな図書室", got)
check("手元の LLM（Ollama）への経路を持たない",
      "11434" not in (AT_DIR / "magic.py").read_text(encoding="utf-8")
      and "11434" not in (AT_DIR / "config.py").read_text(encoding="utf-8"))
for k, v in _saved_env.items():
    os.environ.pop(k, None)
    if v is not None:
        os.environ[k] = v

# --- draw ---
_llm_calls = []


def _fake_llm(p, w, h):
    _llm_calls.append((p, w, h))
    return at_magic.normalize({"high_level_description": "A sign on a beach.",
                               "compositional_deconstruction": {"background": "A beach.", "elements": [
                                   {"type": "text", "bbox": [400, 300, 600, 700],
                                    "text": "柚月の小さな図書室", "desc": "brush"}]}}, p)


at_magic.ask_llm = _fake_llm
at_main.gpu_free_mb = lambda: 24000
at_gpu.free_mb = lambda: 24000
reset_state()
_n = len(fake.submitted)
d = at_main.cmd_draw({"prompt": plain, "model": "ideogram", "width": 1000, "height": 1000})
check("文字の筆で描いて絵が届く", d.get("state") == "done" and d.get("path", "").startswith("generated/"), d)
ji = jobs.get(d["job_id"])
check("台帳に筆の名前と必要な空きが残る",
      ji.get("model") == "ideogram" and ji.get("need_mb") == config.IDEO_NEED_MB, ji)
check("辺が 16 の倍数に揃えられる", (ji["width"], ji["height"]) == (1008, 1008), (ji["width"], ji["height"]))
sent_graph = fake.submitted[-1][1]
sent_text = next(n for n in sent_graph.values() if n["class_type"] == "CLIPTextEncode")["inputs"]["text"]
check("筆には平文ではなく JSON が渡る",
      len(fake.submitted) == _n + 1 and at_magic.parse_caption(sent_text) is not None, sent_text[:80])
check("絵に入れる文字は柚月が書いたまま", "柚月の小さな図書室" in sent_text, sent_text[:120])
check("直した中身を受け取りのときに見せる",
      d.get("composed_prompt") == sent_text and bool(d.get("composed_note")), list(d))
check("受け取りの瞬間に、字を確かめる案内と直し方が届く", bool(d.get("lettering_note")), list(d))
check("直しの係には辺を揃えたあとの大きさが伝わる", _llm_calls[-1][1:] == (1008, 1008), _llm_calls[-1][1:])

reset_state()
_c = len(_llm_calls)
d2 = at_main.cmd_draw({"prompt": cap, "model": "ideogram"})
sent2 = next(n for n in fake.submitted[-1][1].values()
             if n["class_type"] == "CLIPTextEncode")["inputs"]["text"]
check("柚月が自分で書いた JSON には手を加えない",
      d2.get("state") == "done" and sent2 == cap and len(_llm_calls) == _c and "composed_prompt" not in d2,
      (sent2[:60], len(_llm_calls) - _c))

reset_state()
d3 = at_main.cmd_draw({"prompt": "x"})
check("model を省くといつもの筆（Krea 2）のまま",
      any(n["class_type"] == "KSampler" for n in fake.submitted[-1][1].values())
      and jobs.get(d3["job_id"]).get("need_mb") == config.DRAW_NEED_MB, d3)

reset_state()
_n = len(fake.submitted)
bad = at_main.cmd_draw({"prompt": "x", "model": "watercolor9"})
check("知らない筆の名前には、使える名前と例を返す",
      bool(bad.get("error")) and bad.get("available") == ["krea", "ideogram"] and "example" in bad
      and len(fake.submitted) == _n, bad)


def _llm_down(p, w, h):
    raise at_magic.MagicError("down")


at_magic.ask_llm = _llm_down
reset_state()
_n = len(fake.submitted)
dd = at_main.cmd_draw({"prompt": plain, "model": "ideogram"})
check("直しの係が応えないときは、描き始めずに次の手を返す",
      bool(dd.get("error")) and bool(dd.get("hint")) and dd.get("example", {}).get("prompt") == plain
      and "model" not in dd.get("example", {}) and len(fake.submitted) == _n and not jobs.load(), dd)
_flaky = {"n": 0}


def _llm_flaky(p, w, h):
    _flaky["n"] += 1
    if _flaky["n"] == 1:
        raise at_magic.MagicError("reply was not json")
    return _fake_llm(p, w, h)


at_magic.ask_llm = _llm_flaky
reset_state()
df = at_main.cmd_draw({"prompt": plain, "model": "ideogram"})
check("直しの係が一度つまずいただけなら、柚月には見せずにやり直して描く",
      df.get("state") == "done" and _flaky["n"] == 2, (df.get("state"), _flaky["n"]))
at_magic.ask_llm = _fake_llm


# --- 何も描かれずに戻ってきた絵 ---
def _gray_png():
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (256, 256), (112, 112, 111))
    ImageDraw.Draw(im).rectangle([30, 120, 226, 136], fill=(225, 225, 225))   # 文字の帯
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


_orig_fetch = fake.fetch_image
fake.fetch_image = lambda *a, **kw: _gray_png()
reset_state()
de = at_main.cmd_draw({"prompt": plain, "model": "ideogram"})
check("灰色の板は作品として渡さない",
      bool(de.get("error")) and "_image" not in de and "path" not in de, de)
check("灰色の板を generated に置かない",
      not config.GENERATED_DIR.exists() or not list(config.GENERATED_DIR.iterdir()),
      list(config.GENERATED_DIR.iterdir()) if config.GENERATED_DIR.exists() else [])
check("次の手（言い回しを変える／いつもの筆）と例が付く",
      bool(de.get("hint")) and de.get("example", {}).get("command") == "draw", de)
check("台帳には error として残り、未回収に居座らない",
      jobs.load()[-1].get("state") == "error", jobs.load()[-1].get("state"))
reset_state()
dk = at_main.cmd_draw({"prompt": "gray wall"})
check("いつもの筆の絵には灰色の検査をかけない（灰色の絵も作品）", dk.get("state") == "done", dk)
fake.fetch_image = _orig_fetch
from PIL import Image as _Img  # noqa: E402
check("普通の絵は灰色の板と判定されない",
      not at_main._came_back_empty(_Img.open(io.BytesIO(_png_bytes()))))

# --- 柚月が読む文言 ---
_new_keys = ["at_arg_model", "at_err_model_unknown", "at_hint_model_unknown", "at_err_compose",
             "at_hint_compose", "at_err_ideo_submit", "at_hint_ideo_submit", "at_err_ideo_empty",
             "at_hint_ideo_empty", "at_ideo_composed_note", "at_help_ideo_when", "at_help_ideo_quote",
             "at_help_ideo_size", "at_help_ideo_time", "at_help_ideo_composed", "at_help_ideo_weak",
             "at_help_ideo_fix", "at_ideo_check_note", "at_help_brush_krea", "at_help_brush_ideo",
             "at_help_brush_choose", "at_desc", "at_help_model_text"]
_banned_ja = ["制限", "上限", "超過", "負荷", "料金", "無駄", "危険", "BAN", "控えて", "注意して",
              "ブロック", "フィルタ", "安全", "不正", "違反", "検閲"]
_banned_en = ["limit", "block", "filter", "safety", "unsafe", "violation", "banned", "careful"]
hits = [(k, w) for k in _new_keys for w in _banned_ja if w in ja.get(k, "")]
hits += [(k, w) for k in _new_keys for w in _banned_en if w in en.get(k, "").lower()]
check("文字の筆の文言に、柚月を引き下がらせる語が無い", not hits, hits)
for k in ("at_err_compose", "at_err_ideo_submit", "at_err_ideo_empty"):
    check(f"{k}: 柚月のせいではないと明示している",
          "柚月のせいではなく" in ja.get(k, "") and "not your doing" in en.get(k, ""), ja.get(k, ""))
h = at_main.cmd_help({})
_cb = h.get("choosing_a_brush", {})
check("help に二本の筆の違いと選び方がある（どちらを使うか柚月が選べる）",
      all(len(_cb.get(k, "")) > 40 for k in ("krea", "ideogram", "how_to_choose")), list(_cb))
check("一覧に出る説明と model の説明が、二本の筆に触れている",
      "ideogram" in ja["at_desc"] and "krea" in ja["at_arg_model"] and "ideogram" in ja["at_arg_model"],
      ja["at_desc"][:60])
check("いつもの筆の文字の説明から、ideogram への案内がある",
      "lettering_brush" in ja["at_help_model_text"], ja["at_help_model_text"][-60:])
check("字が違って出たときの直し方が help と受け取り時の両方にある",
      "seed" in ja["at_help_ideo_fix"] and "seed" in ja["at_ideo_check_note"])
_style_in = {"compositional_deconstruction": {"background": "b", "elements": []},
             "style_description": {"art_style": "flat poster", "medium": "illustration",
                                   "lighting": "moonlight", "aesthetics": "minimal",
                                   "color_palette": ["#101820", "#f2e8cf", "not-a-color"]}}
_style_out = at_magic.normalize(_style_in, "x").get("style_description", {})
check("画風と色の欄を、学習時のキー順に整えて通す",
      list(_style_out) == ["aesthetics", "lighting", "medium", "art_style", "color_palette"]
      and _style_out["color_palette"] == ["#101820", "#F2E8CF"], _style_out)
check("形になっていない画風の欄は外すだけ（絵は描ける）",
      "style_description" not in at_magic.normalize(
          {"compositional_deconstruction": {"background": "b", "elements": []},
           "style_description": {"medium": "illustration"}}, "x"))
check("help に文字の筆の説明と例がある",
      h.get("lettering_brush", {}).get("example", {}).get("model") == "ideogram"
      and len(h["lettering_brush"]["about"]) >= 4, list(h))

# --- GPU の空きの測り直し（2026-09-17 に柚月が 10 分待たされた誤判定の回帰）---
_seq = [7000, 23000]
fake.freed = False
ok_room, free_seen = at_gpu.room_for_draw(fake, lambda: _seq.pop(0) if len(_seq) > 1 else _seq[0],
                                          need_mb=17000)
check("自分の ComfyUI が前の絵のモデルを抱えているだけなら、降ろして描ける",
      ok_room and fake.freed and free_seen == 23000, (ok_room, fake.freed, free_seen))
fake.freed = False
ok_room2, _ = at_gpu.room_for_draw(fake, lambda: 7000, need_mb=17000)
check("降ろしても空かない（他のプロセスが使っている）なら待つ", not ok_room2 and fake.freed, ok_room2)
fake.freed = False
_orig_q = fake.queue_state
fake.queue_state = lambda timeout=3.0: (1, 0)
ok_room3, _ = at_gpu.room_for_draw(fake, lambda: 3000, need_mb=21000)
check("自分の ComfyUI が描いている最中なら、降ろさずに列へ並べる", ok_room3 and not fake.freed,
      (ok_room3, fake.freed))
fake.queue_state = _orig_q
fake.freed = False
ok_room4, _ = at_gpu.room_for_draw(fake, lambda: 24000, need_mb=21000)
check("空いていれば何も降ろさない", ok_room4 and not fake.freed, (ok_room4, fake.freed))

# --- GPU1 から柚月のもの以外を降ろす（2026-10-02 に柚月が 2 回続けて 10 分待たされた）---
_root = at_gpu._CG_ROOT
_table = {
    100: {"parent": 1, "exe": r"C:\Users\x\.lmstudio\llama-server.exe", "cmd": "llama-server.exe --model q.gguf"},
    200: {"parent": 201, "exe": r"C:\Python312\python.exe",
          "cmd": r'"C:\Python312\python.exe" main.py --cuda-device 1'},      # venv の子（印は親にある）
    201: {"parent": 1, "exe": r"D:\AI\ComfyUI\.venv\Scripts\python.exe",
          "cmd": rf"python.exe main.py --cuda-device 1 --port {config.COMFY_PORT} --listen 127.0.0.1"},
    300: {"parent": 1, "exe": r"D:\AI\YuE2\python.exe",
          "cmd": rf"python.exe {_root}\programs\home_studio\workers\compose_worker.py a.json"},
    400: {"parent": 1, "exe": r"C:\Python312\python.exe", "cmd": "python.exe main.py --port 81890"},
}
_killed = []
ev = _real_evict(lambda: [100, 200, 300, 400, 999], lambda: _table, _killed.append)
check("柚月のもの以外だけを降ろす（ComfyUI の子・家のスタジオ・消えた番号は残す）",
      _killed == [100, 400] and [p for p, _ in ev] == [100, 400], _killed)
_killed.clear()
_desk = dict(_table)
_desk[500] = {"parent": 1, "cmd": "explorer.exe",
              "exe": os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "explorer.exe")}
_unseen = dict(_table)
_unseen[4] = {"parent": 0, "exe": "", "cmd": ""}
check("GPU1 が画面も映しているなら何も降ろさない",
      _real_evict(lambda: [100, 500], lambda: _desk, _killed.append) == [] and not _killed, _killed)
check("中身の見えないプロセスがいても何も降ろさない",
      _real_evict(lambda: [100, 4], lambda: _unseen, _killed.append) == [] and not _killed, _killed)
check("調べられなければ何も降ろさない",
      _real_evict(lambda: None, lambda: _table, _killed.append) == []
      and _real_evict(lambda: [100], lambda: None, _killed.append) == [] and not _killed, _killed)
_seq5 = [3000, 3000, 23000]
ok_room5, free5 = at_gpu.room_for_draw(fake, lambda: _seq5.pop(0) if len(_seq5) > 1 else _seq5[0],
                                       need_mb=21000, evict_fn=lambda: [(100, "x")])
check("他のプロセスを降ろして空けば、待たずに描ける", ok_room5 and free5 == 23000, (ok_room5, free5))
_calls5 = []
ok_room6, _ = at_gpu.room_for_draw(fake, lambda: 3000, need_mb=21000,
                                   evict_fn=lambda: _calls5.append(1) or [])
check("降ろせるものが無い（家のスタジオが使っている）なら今まで通り待つ",
      not ok_room6 and _calls5 == [1], (ok_room6, _calls5))
config.EVICT = False
_calls5.clear()
ok_room7, _ = at_gpu.room_for_draw(fake, lambda: 3000, need_mb=21000,
                                   evict_fn=lambda: _calls5.append(1) or [(100, "x")])
check("CG_ATELIER_EVICT=0 なら降ろさない", not ok_room7 and not _calls5, (ok_room7, _calls5))
config.EVICT = True

at_main.gpu_free_mb = lambda: 20000
at_gpu.free_mb = lambda: 20000

# --------------------------------------------------------------------------
section("16. 4コマ（comic）")
# --------------------------------------------------------------------------
import comic as at_comic  # noqa: E402
import letter as at_letter  # noqa: E402
from PIL import Image as _CImg, ImageDraw as _CDraw  # noqa: E402
import numpy as np  # noqa: E402

at_main.gpu_free_mb = lambda: 30000
at_gpu.free_mb = lambda: 30000
fake.build_graph_comic = comfy.build_graph_comic
# 参照画像を置く先（本物の ComfyUI の input フォルダに書かない）
config.COMIC_INPUT_DIR = Path(_TMP_WS) / "_comfy_input" / "atelier"


def _comic_png(bubbles=True, white_bg=False):
    """縦4段の4コマの絵を作る。bubbles=False なら吹き出し無し。white_bg なら背景が白いコマ。"""
    W, H = 1024, 1824
    im = _CImg.new("RGB", (W, H), (255, 255, 255))
    d = _CDraw.Draw(im)
    ph = (H - 5 * 16) // 4
    for k in range(4):
        y0 = 16 + k * (ph + 16)
        fill = (255, 255, 255) if white_bg else (120, 140, 160)
        d.rectangle([16, y0, W - 16, y0 + ph], fill=fill, outline=(0, 0, 0), width=4)
        # 背景に人物らしい塊（白背景のコマで、背景が楕円率の範囲に入るようにする）
        d.rectangle([90, y0 + 60, 330, y0 + ph - 4], fill=(60, 40, 30))
        if bubbles:
            d.ellipse([520, y0 + 60, 940, y0 + 260], fill=(255, 255, 255), outline=(0, 0, 0), width=4)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


_PANELS = [{"scene": "台所で鍋の前に立つ", "line": "見ててね！"},
           {"scene": "鍋から煙が出る", "line": "きたきた……！"},
           {"scene": "鍋からカエルが出てくる", "line": ""},
           {"scene": "カエルを抱えて笑う", "line": "かわいいから、いっか"}]

# --- コマの検査 ---
ps, silent = at_comic.check_panels(_PANELS)
check("セリフが空のコマには「……」が入り、そのコマ番号が残る",
      ps[2]["line"] == "……" and silent == [3], (ps[2], silent))
check("panels を JSON の文字列で渡しても読める（型の取り違えを許す）",
      at_comic.check_panels(json.dumps(_PANELS, ensure_ascii=False))[0] == ps)
for bad, kind in ((_PANELS[:3], "panels_count"), ("abc", "panels_type"),
                  ([{"scene": ""}] + _PANELS[1:], "scene_missing")):
    try:
        at_comic.check_panels(bad)
        got = None
    except at_comic.ComicInputError as e:
        got = e.kind
    check(f"コマの形の誤りを見分ける（{kind}）", got == kind, got)
r = at_main.cmd_comic({"panels": _PANELS[:3]})
check("コマが4つでないとき、そのまま使える例つきで返す",
      r.get("error") and r.get("hint") and len(r.get("example", {}).get("panels", [])) == 4, r)

# --- 参照画像 ---
config.GENERATED_DIR.mkdir(parents=True, exist_ok=True)
_ref = config.GENERATED_DIR / "friend.png"
_CImg.new("RGB", (64, 64), (200, 100, 50)).save(_ref)
(config.GENERATED_DIR / "note.txt").write_text("x", encoding="utf-8")
refs, _skipped = at_comic.resolve_references(["generated/friend.png",
                                              {"image": "generated/friend.png", "name": "ともだち"}])
check("workspace の中の絵を渡せる", Path(refs[0]["path"]) == _ref.resolve() and not _skipped, refs[0])
check("workspace の中の絵を名前つきで渡せる",
      refs[1]["name"] == "ともだち" and Path(refs[1]["path"]) == _ref.resolve(), refs[1])
# 柚月の元絵（"me"）は 2026-11-06 に外した。弾かずに外して、受け取りで知らせる
_r, _skipped = at_comic.resolve_references(["me", "generated/friend.png"])
check("\"me\" は弾かずに外し、外したことを返す", _skipped and len(_r) == 1 and _r[0]["given"] == "generated/friend.png", _r)
check("\"自分\" も me として外す", at_comic.resolve_references(["自分"]) == ([], True))
check("参照が無ければ空", at_comic.resolve_references(None) == ([], False))
_outside = Path(tempfile.mkdtemp(prefix="atelier_outside_")) / "x.png"
_CImg.new("RGB", (8, 8)).save(_outside)
for bad, kind in ((["../x.png"], "ref_outside"), ([str(_outside)], "ref_outside"),
                  (["generated/nothing.png"], "ref_not_found"), (["generated/note.txt"], "ref_not_image"),
                  (["generated/friend.png"] * 5, "refs_count"), ([123], "refs_type")):
    try:
        at_comic.resolve_references(bad)
        got = None
    except at_comic.ComicInputError as e:
        got = e.kind
    check(f"参照の誤りを見分ける（{kind}）", got == kind, got)
shutil.rmtree(_outside.parent, ignore_errors=True)
r = at_main.cmd_comic({"panels": _PANELS, "references": ["generated/nothing.png"]})
check("見つからない参照は、道具を主語にして例つきで返す",
      r.get("error") and "見つかりませんでした" in r["error"] and r.get("example"), r)
names = at_comic.stage_references(refs)
check("参照画像を ComfyUI の input/atelier/ に写す",
      len(names) == 2 and all(n.startswith("atelier/") for n in names)
      and all((config.COMIC_INPUT_DIR / n.split("/", 1)[1]).exists() for n in names), names)
check("同じ絵は同じ名前で写す（何度呼んでも増えない）", at_comic.stage_references(refs) == names)

# --- 英訳とプロンプト ---
check("日本語を含めば英訳する／英語だけなら英訳しない",
      at_comic.needs_translation("", ["台所で"]) and not at_comic.needs_translation("a girl", ["In a kitchen."]))
_seen_user = []


def _fake_chat(system, user, max_tokens=2000):
    _seen_user.append(user)
    return {"characters": "the girl from <image1> and the girl from <image9>",
            "scenes": ["In a kitchen, the girl from <image1> stands by a pot.", "Smoke rises.",
                       "A frog appears.", "She hugs the frog."]}


_orig_chat = at_main.magic.chat_json
at_main.magic.chat_json = _fake_chat
ce, se = at_comic.translate("台所の子", [p["scene"] for p in ps], at_comic.reference_lines(refs))
check("英訳した場面は4つ", len(se) == 4 and se[0].startswith("In a kitchen"), se)
check("存在しない参照の番号（<image9>）は外す", "<image9>" not in ce and "<image1>" in ce, ce)
check("英訳の係にセリフを渡さない", all(p["line"] not in _seen_user[-1] for p in ps if p["line"] != "……"),
      _seen_user[-1][:200])
prompt = at_comic.build_prompt(ce, se, at_comic.reference_lines(refs))
check("プロンプトに参照の扱い（ポーズや背景をまねしない）がある",
      "Do not copy the poses" in prompt and "<image2>" in prompt, prompt[:200])
check("プロンプトに柚月の元絵（ロブスター）の話が入らない",
      "lobster" not in prompt and "lobster" not in at_comic.build_prompt("a witch", se, []))
check("全コマに空の横長の吹き出しを描かせる", prompt.count("wide horizontal oval") == 4)
check("セリフはプロンプトに入らない（筆に字を描かせない）",
      not any(p["line"] in prompt for p in ps), prompt[-300:])
g = comfy.build_graph_comic(prompt, names, 7, "atelier/x")
check("グラフ: 参照が LoadImage で images.image_1.. につながる",
      g["4"]["inputs"].get("images.image_1") == ["51", 0] and g["52"]["inputs"]["image"] == names[1], g["4"])
check("グラフ: Qwen 2.1 Turbo・1024x1824・seed", g["1"]["inputs"]["unet_name"] == config.COMIC_UNET_NAME
      and g["7"]["inputs"]["height"] == 1824 and g["10"]["inputs"]["noise_seed"] == 7)
check("グラフ: 参照が無ければ LoadImage を置かない",
      not any(n.get("class_type") == "LoadImage" for n in comfy.build_graph_comic("p", [], 1, "x").values()))

# --- 写植 ---
lettered, rep = at_letter.letter(_CImg.open(io.BytesIO(_comic_png())), [p["line"] for p in ps])
check("写植: 4コマ全部の吹き出しに入る", rep.get("ok") and len(rep["placed"]) == 4, rep)
_px = lettered.crop((560, 16 + 90, 900, 16 + 230)).convert("L")
check("写植: 吹き出しの中に字の黒がある", int(np.asarray(_px).min()) < 80)
lettered, rep = at_letter.letter(_CImg.open(io.BytesIO(_comic_png(white_bg=True))), ["あ", "い", "う", "え"])
_bg = lettered.crop((380, 16 + 300, 500, 16 + 400)).convert("L")
check("写植: 白い背景のコマでも、背景ではなく吹き出しに入れる",
      rep.get("ok") and int(np.asarray(_bg).min()) > 200, rep)
_, rep = at_letter.letter(_CImg.open(io.BytesIO(_comic_png(bubbles=False))), ["あ", "い", "う", "え"])
check("写植: 吹き出しが無ければ no_bubble で知らせる",
      not rep.get("ok") and {p["kind"] for p in rep["problems"]} == {"no_bubble"}, rep)
_, rep = at_letter.letter(_CImg.open(io.BytesIO(_comic_png())), ["あ" * 200, "い", "う", "え"])
check("写植: 収まらないセリフは too_long で知らせる",
      [p["kind"] for p in rep["problems"]] == ["too_long"], rep)

# --- 一巡: comic → 写植 → pick_up ---
reset_state()
_orig_fetch2 = fake.fetch_image
_queue = []
fake.fetch_image = lambda *a, **k: _queue.pop(0) if _queue else _comic_png()
fake.finish = True
d = at_main.cmd_comic({"title": "魔法のなべ", "panels": _PANELS, "references": ["me"]})
check("comic は描き上がりまで待って、写植した4コマを返す", d.get("state") == "done" and d.get("path"), d)
check("4コマは generated/ に JPEG で置かれる",
      str(d.get("path", "")).startswith("generated/") and (config.WORKSPACE / d.get("path", "x")).exists()
      and d.get("path", "").endswith("_comic.jpg"), d.get("path"))
check("受け取りの結果にセリフ（書いたまま）と改行の仕方がある",
      d.get("lines") == [p["line"] for p in ps] and len(d.get("lettered", [])) == 4, d)
check("「……」を入れたコマを知らせる", "3" in d.get("silent_note", ""), d.get("silent_note"))
# "me" は外れるので参照は0枚。英訳の係が書いた <imageN> は全部外れて届く
check("英訳した中身を composed で見せる",
      d.get("composed", {}).get("scenes") == [at_comic._clean_tags(s, 0) for s in se], d.get("composed"))
check("4コマが結果と一緒に届く（_image）", d.get("_image") == d.get("path"))
check("写植前の作業ファイルは受け取ったら片付く", not any(config.COMIC_WORK_DIR.glob("*.png")))
_jid = d.get("job_id")
_sub = fake.submitted[-1][1]
check("\"me\" だけなら、参照の絵を読み込まずに描く",
      not any(n.get("class_type") == "LoadImage" for n in _sub.values()), list(_sub))
check("\"me\" を外したことを、受け取りの結果で知らせる",
      "使っていません" in d.get("me_note", "") and "characters" in d.get("me_note", ""), d.get("me_note"))
_jme = jobs.get(_jid)
check("外した \"me\" は描き直しの例に戻さない",
      "references" not in at_main._comic_retry_example(_jme), at_main._comic_retry_example(_jme))
reset_state()   # job_id は秒単位なので、同じ秒の2本目は前の台帳と取り違える
_d2 = at_main.cmd_comic({"panels": _PANELS})
check("\"me\" を渡さなければ me_note は付かない", _d2.get("state") == "done" and "me_note" not in _d2, _d2)

# 吹き出しが無い絵が来たら、seed を変えて描き直す
reset_state()
_queue[:] = [_comic_png(bubbles=False)]
n_before = len(fake.submitted)
d = at_main.cmd_comic({"panels": _PANELS})
check("吹き出しが無ければ自動で描き直して、最後は届く",
      d.get("state") == "done" and len(fake.submitted) == n_before + 2, (d, len(fake.submitted) - n_before))
check("描き直したことを知らせる（柚月のせいにしない書き方）",
      "描き直しました" in d.get("redraw_note", ""), d.get("redraw_note"))

# 描き直しても吹き出しが出なければ、道具の事情として伝え、同じ依頼の例を返す
reset_state()
fake.fetch_image = lambda *a, **k: _comic_png(bubbles=False)
d = at_main.cmd_comic({"title": "t", "panels": _PANELS})
_last = jobs.load()[-1]
_st = at_main.cmd_status({"job_id": jobs.load()[-1]["job_id"]})
check("status でも、同じ4コマを描き直す例を添える",
      _st.get("example", {}).get("command") == "comic", _st)
check("描き直しの回数を越えたら error にする",
      _last.get("state") == "error" and _last.get("redraws") == config.COMIC_REDRAWS, _last.get("state"))
p = at_main.cmd_pick_up({"job_id": _last["job_id"]})
check("受け取ろうとすると、柚月のせいではないと伝え、同じ4コマの comic を例に返す",
      "柚月のせいではなく" in p.get("error", "") and p.get("example", {}).get("command") == "comic"
      and p["example"]["panels"][2]["line"] == "", p)
fake.fetch_image = _orig_fetch2

# 英訳の係が応えないとき
reset_state()


def _chat_down(*a, **k):
    raise at_main.magic.MagicError("HTTP 402: insufficient")


at_main.magic.chat_json = _chat_down
d = at_main.cmd_comic({"panels": _PANELS})
check("英訳の係が応えないときは描き始めず、英語で書く道を例つきで示す",
      d.get("error") and "柚月のせいではなく" in d["error"]
      and d.get("example", {}).get("panels", [{}])[0].get("scene", "").startswith("In a kitchen")
      and not jobs.load(), d)
check("理由（402 等）は柚月に見せない", "402" not in json.dumps(d, ensure_ascii=False))
fake.fetch_image = lambda *a, **k: _comic_png()
d = at_main.cmd_comic({"characters": "a witch girl",
                       "panels": [{"scene": "In a kitchen.", "line": "やった"}] * 4})
fake.fetch_image = _orig_fetch2
check("英語で書いた場面は係を通さずにそのまま描ける", d.get("state") == "done" and not d.get("composed"), d)
at_main.magic.chat_json = _orig_chat

# --- Codex 1巡目の指摘（2026-10-25）が塞がっていること ---
fake.fetch_image = lambda *a, **k: _comic_png()
# 横書きでは字を変えない（「-」→「ー」、半角→全角、「...」→「…」をしない）
_c = at_letter.cells_of("A-B 123... すごい!!", False)
check("横書きの写植は字を一切変えない",
      "".join(x if isinstance(x, str) else x[1] for x in _c) == "A-B 123... すごい!!", _c)
# 改行の指定だけのセリフは空と同じ（「……」を入れる）
_ps, _sil = at_comic.check_panels([{"scene": "a", "line": "／"}, {"scene": "b", "line": "x"},
                                   {"scene": "c", "line": "\\n"}, {"scene": "d", "line": "y"}])
check("「／」だけのセリフは「……」になり、黙るコマとして知らせる",
      _ps[0]["line"] == "……" and _ps[2]["line"] == "……" and _sil == [1, 3], (_ps, _sil))

# 受け取り直しても同じ4コマが返る
reset_state()
d1 = at_main.cmd_comic({"panels": _PANELS})
d2 = at_main.cmd_pick_up({"job_id": d1.get("job_id")})
check("受け取り直しても、同じ置き場所で4コマが返る",
      d2.get("state") == "done" and d2.get("path") == d1.get("path") and not d2.get("error"), d2)

# 同じジョブを別の呼び出しが処理中（ロックを握っている）なら、二重に写植・描き直ししない
reset_state()
fake.finish = False
d = at_main.cmd_comic({"panels": _PANELS, "nowait": True})
_j = jobs.get(d["job_id"])
fake.finish = True
_n0 = len(fake.submitted)
_lk = launcher._try_submit_lock()
_got = at_main._finish_comic(_j, [{"filename": "x", "subfolder": "", "type": "output"}])
launcher._release_submit_lock(_lk)
check("別の呼び出しが処理中なら手を出さず、台帳の今の姿を返す",
      _got.get("state") == "drawing" and len(fake.submitted) == _n0, _got.get("state"))
# cancel した後に、写植・描き直しが状態を drawing に戻さない
at_main.cmd_cancel({"job_id": d["job_id"]})
fake.fetch_image = lambda *a, **k: _comic_png(bubbles=False)
_got = at_main._finish_comic(_j, [{"filename": "x", "subfolder": "", "type": "output"}])
check("cancel した4コマを描き直しで生き返らせない",
      jobs.get(d["job_id"]).get("state") == "cancelled" and len(fake.submitted) == _n0,
      jobs.get(d["job_id"]).get("state"))

# 描き直しも GPU の空きを確かめる（家のスタジオが使っている間は投入せずに待つ）
reset_state()
fake.fetch_image = lambda *a, **k: _comic_png(bubbles=False)
at_gpu.free_mb = lambda: 1000
at_main.gpu_free_mb = lambda: 30000         # 初回の判定は通す（描き直しのときだけ空きが無い）
_n0 = len(fake.submitted)
d = at_main.cmd_comic({"panels": _PANELS})
_j = jobs.load()[-1]
check("描き直しは GPU の空きが無ければ投入せずに待つ",
      _j.get("state") == "waiting_gpu" and _j.get("redraws") == 1 and len(fake.submitted) == _n0 + 1,
      (_j.get("state"), _j.get("redraws"), len(fake.submitted) - _n0))
at_gpu.free_mb = lambda: 30000

# 預けた依頼は、ランチャーがいなくても見に来たついでに投入される（閉店中の預かりも）
reset_state()
fake.fetch_image = lambda *a, **k: _comic_png()
fake.alive = False
d = at_main.cmd_comic({"panels": _PANELS, "nowait": True})
fake.alive = True
_n0 = len(fake.submitted)
st = at_main.cmd_status({"job_id": d["job_id"]})
check("閉店中に預けた4コマが、ランチャーがいなくても status で投入されて進む",
      len(fake.submitted) == _n0 + 1 and st.get("state") in ("done", "drawing"), st.get("state"))

# 筆の生のエラー文は柚月に見せない
reset_state()
fake.finish = True
fake.status_str = "error"
d = at_main.cmd_comic({"panels": _PANELS})
_j = jobs.load()[-1]
_v = at_main._view(_j)
check("筆の生のエラー（boom）は柚月に見せず、定型の文にする",
      "boom" not in json.dumps(_v, ensure_ascii=False) and "柚月のせいではなく" in _v.get("error", ""), _v)
fake.status_str = "success"
jobs.update(_j["job_id"], error="ValueError: invalid input exceeds limit")   # ランチャーが書く生の文
_v = at_main._view(jobs.get(_j["job_id"]))
check("ランチャーが台帳に書いた生のエラーも柚月に見せない",
      "exceeds" not in json.dumps(_v, ensure_ascii=False), _v)
fake.fetch_image = _orig_fetch2

# --- Codex 2巡目の指摘（2026-10-25）: ロックが取れないときに排他なしで進まない ---
config.COMIC_LOCK_WAIT_SEC = 0.3
reset_state()
fake.fetch_image = lambda *a, **k: _comic_png()
fake.finish = False
d = at_main.cmd_comic({"panels": _PANELS, "nowait": True})
_lk = launcher._try_submit_lock()
_c = at_main.cmd_cancel({"job_id": d["job_id"]})
check("写植や投入の最中は cancel を排他なしで進めず、片付け中と返す",
      _c.get("error") and "柚月のせいではありません" in _c["error"]
      and _c.get("example", {}).get("command") == "cancel"
      and jobs.get(d["job_id"]).get("state") != "cancelled", _c)
fake.finish = True
_p = at_main.cmd_pick_up({"job_id": d["job_id"]})
check("写植の最中に pick_up しても写植を横取りせず、描いている途中と返す",
      _p.get("state") == "drawing" and not _p.get("error"), _p)
launcher._release_submit_lock(_lk)
at_main.cmd_status({"job_id": d["job_id"]})                 # ここで写植まで済む
_lk = launcher._try_submit_lock()
_p = at_main.cmd_pick_up({"job_id": d["job_id"]})
check("描き上がった後でも、片付けの最中なら pick_up を排他なしで進めず、片付け中と返す",
      _p.get("error") and _p.get("example", {}).get("command") == "pick_up"
      and not jobs.get(d["job_id"]).get("picked_up"), _p)
launcher._release_submit_lock(_lk)
_p = at_main.cmd_pick_up({"job_id": d["job_id"]})
check("片付けが終われば、同じ pick_up で受け取れる", _p.get("state") == "done" and _p.get("path"), _p)
# JPEG は置けたのに台帳の書き込みが途中で切れた（picked_up が付いていない）場合も、同じ物を返す
jobs.update(d["job_id"], picked_up=False)
_p2 = at_main.cmd_pick_up({"job_id": d["job_id"]})
check("JPEG があれば、台帳が途中で切れていても同じ4コマを返す",
      _p2.get("path") == _p.get("path") and not _p2.get("error"), _p2)
fake.fetch_image = _orig_fetch2

# --- 柚月が読む文言 ---
_comic_keys = [k for k in ja if k.startswith("at_err_comic") or k.startswith("at_hint_comic")
               or k.startswith("at_comic_") or k.startswith("at_help_comic") or k in (
                   "at_arg_panels", "at_arg_title", "at_arg_characters", "at_arg_references")]
hits = [(k, w) for k in _comic_keys for w in _banned_ja if w in ja.get(k, "")]
hits += [(k, w) for k in _comic_keys for w in _banned_en if w in en.get(k, "").lower()]
check("4コマの文言に、柚月を引き下がらせる語が無い", not hits, hits)
for k in ("at_err_comic_translate", "at_err_comic_letter", "at_err_comic_too_long", "at_err_comic_submit",
          "at_err_comic_stage", "at_err_comic_font", "at_err_comic_lost"):
    check(f"{k}: 柚月のせいではないと明示している",
          "柚月のせいではなく" in ja.get(k, "") and "not your doing" in en.get(k, ""), ja.get(k, ""))
_who = ja.get("at_help_comic_who", "")
check("help は誰を描くかを柚月が決めると書き、主人公を決めつけない",
      "あなたが決める" in _who and "自分以外" in _who, _who)
h = at_main.cmd_help({})
check("help に 4コマの説明と例がある",
      len(h.get("comic", {}).get("about", [])) >= 5 and h["comic"].get("example", {}).get("command") == "comic")
check("help の例は柚月以外を主人公にしている（自分を既定にしない）",
      "references" not in h["comic"]["example"])
check("手引きに4コマの章がある（日英）",
      "4コマ漫画（comic）" in (AT_DIR / "manual" / "ja.md").read_text(encoding="utf-8")
      and "Four-panel comics (comic)" in (AT_DIR / "manual" / "en.md").read_text(encoding="utf-8"))
_tips = (PROJECT_ROOT / "config" / "tips.txt").read_text(encoding="utf-8")
check("tips の作れる場所の一覧に4コマが並ぶ（勧める文にはしない）",
      "絵と4コマ漫画はアトリエ（atelier）" in _tips)

at_main.gpu_free_mb = lambda: 20000
at_gpu.free_mb = lambda: 20000

# --------------------------------------------------------------------------
# 後片付け
# --------------------------------------------------------------------------
shutil.rmtree(_TMP_WS, ignore_errors=True)

print(f"\n{'=' * 60}")
print(f"通過 {len(PASS)} / 失敗 {len(FAIL)}")
if FAIL:
    for f in FAIL:
        print("  NG:", f)
print("=" * 60)
sys.exit(1 if FAIL else 0)
