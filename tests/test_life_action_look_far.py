# test_life_action_look_far.py
"""life_action の look_far（遠くを見る＝世界のライブカメラ）の回帰テスト。

test_letter_post.py と同じ流儀: pytest 不要・自前ランナー・venv で直接実行する。

    venv\\Scripts\\python.exe tests\\test_life_action_look_far.py

**柚月サーバ（dev）は起動しない。柚月の workspace にも触らない。ネットワークにも出ない。**
Windy への問い合わせ（main._windy_get）は全部偽物に差し替え、workspace は一時ディレクトリ。

背景（2026-10-10 カノン発案）:
  柚月に世界の景色を見せたい。Windy Webcams API でカメラを1台選び、
  run_program の "image" キーで画像ごと渡す。life_action に「遠くを見る」として置く。

検証項目:
  1. manifest（where / webcam_id の宣言・where は path_check: false・鍵の env 宣言・timeout）
  2. i18n（ja/en のキー一致・プレースホルダ一致・柚月に見せる文面の禁句）
  3. 一覧（help）に look_far が出る
  4. where の読み取り（国・地域・景色・組み合わせ・別名・国コード・英語の前置詞を国と取り違えない）
  5. くじ: 止まっているカメラを避ける・最近見たカメラを避ける・めくる位置が無料版の範囲に収まる
  6. 結果: 画像 URL・場所・撮影時刻（日本時間）・提供表記・もう一度見る例
  7. 失敗: 鍵なし／読み取れない言葉／合うカメラなし／番号のカメラが無い／通信失敗（どれも例つき・画像なし）
  8. 子プロセス経路（_run_program と同じ env で起動し、鍵なしでも JSON で返る）
  9. core/agent.py が look_far を「1ターン1回」と「記録判定の省略」から外している
 10. 窓を見たときの街のカメラ（2026-10-16）: 設定が無い家では添えない／画像は撮られた時刻ごとに
     別の名前で残す（絵の記憶が混ざらない）／4分以内は取り直さない／取れなければ窓の一行だけ／
     Referer は設定があるときだけ付け、名乗りはブラウザのふりをしない
 12. 窓から見える庭（2026-11-13）: 庭の側が作った文を、空の行のあと・街のカメラの行の前に一行添える／
     見える物が無い・読めない・庭の時計が止まっているときは何も足さない／札の無い家ではつなぎに行かない／
     庭の台本の文に、誘う語・回数・急がせる語が無い
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROGRAMS_DIR = PROJECT_ROOT / "programs"
LA_DIR = PROGRAMS_DIR / "life_action"
LANG_DIR = PROGRAMS_DIR / "_lang"

failures = []
passed = 0


def check(name, cond, detail=""):
    global passed
    if cond:
        passed += 1
        print(f"  ok   {name}")
    else:
        failures.append(f"{name} {detail}")
        print(f"  FAIL {name}  {detail}")


_TMP = tempfile.mkdtemp(prefix="life_action_far_test_")
WS = Path(_TMP) / "ws"
WS.mkdir(parents=True)

# main.py を読み込む（_i18n を引けるように programs/ を通す）
os.environ["CG_LANG"] = "ja"
os.environ.pop("CG_WINDY_WEBCAMS_KEY", None)
sys.path.insert(0, str(PROGRAMS_DIR))
_spec = importlib.util.spec_from_file_location("life_action_main", LA_DIR / "main.py")
la = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(la)
# 窓から見える庭は、[12] 以外では読みに行かない（本物の庭 8280 の見るだけの口へつながない）
_real_garden_fetch = la._garden_window_fetch
la._garden_window_fetch = lambda: None


# --- 偽の Windy -----------------------------------------------------------------
COUNTRIES_JA = [{"code": "JP", "name": "日本"}, {"code": "US", "name": "アメリカ合衆国"},
                {"code": "AS", "name": "アメリカ領サモア"}, {"code": "IT", "name": "イタリア"},
                {"code": "IN", "name": "インド"}, {"code": "NZ", "name": "ニュージーランド"},
                {"code": "KR", "name": "大韓民国"}]
COUNTRIES_EN = [{"code": "JP", "name": "Japan"}, {"code": "US", "name": "United States"},
                {"code": "AS", "name": "American Samoa"}, {"code": "IT", "name": "Italy"},
                {"code": "IN", "name": "India"}, {"code": "NZ", "name": "New Zealand"},
                {"code": "KR", "name": "South Korea"}]


def cam(cid, status="active", city="Parma", country="イタリア", img=True):
    c = {"webcamId": cid, "title": f"Cam {cid}", "status": status,
         "lastUpdatedOn": "2026-10-10T14:22:45.000Z",
         "categories": [{"id": "coast", "name": "海岸"}],
         "location": {"city": city, "region": "エミリア＝ロマーニャ州", "country": country}}
    if img:
        c["images"] = {"current": {"preview": f"https://imgproxy.windy.com/_/preview/plain/current/{cid}/original.jpg?v=2"}}
    return c


class FakeWindy:
    def __init__(self, total=500, page=None, single=None, fail=None):
        self.total, self.page, self.single, self.fail = total, page, single, fail
        self.calls = []

    def __call__(self, path, params, key):
        self.calls.append((path, dict(params)))
        if self.fail:
            raise self.fail
        if path == "/countries":
            return COUNTRIES_JA if params.get("lang") == "ja" else COUNTRIES_EN
        if path == "/webcams":
            if params.get("limit") == 0:
                return {"total": self.total, "webcams": []}
            return {"total": self.total, "webcams": list(self.page or [])}
        if path.startswith("/webcams/"):
            if isinstance(self.single, Exception):
                raise self.single
            return self.single
        raise AssertionError(path)


def use(fake):
    la._windy_get = fake
    return fake


class HTTP404(Exception):
    def __init__(self):
        super().__init__("404")
        self.response = type("R", (), {"status_code": 404})()


# ==== 1. manifest ============================================================
print("[1] manifest")
manifest = yaml.safe_load((LA_DIR / "manifest.yaml").read_text(encoding="utf-8"))
margs = {a["name"]: a for a in manifest.get("args", [])}
check("where が string で宣言されている", margs.get("where", {}).get("type") == "string")
check("where は path_check: false", margs.get("where", {}).get("path_check") is False)
check("webcam_id が integer で宣言されている", margs.get("webcam_id", {}).get("type") == "integer")
check("既存の引数（action / duration_minutes / confirmed）はそのまま",
      {"action", "duration_minutes", "confirmed"} <= set(margs))
check("鍵 CG_WINDY_WEBCAMS_KEY が env に宣言されている",
      "CG_WINDY_WEBCAMS_KEY" in (manifest.get("env") or []))
check("timeout が問い合わせ3回ぶんより長い",
      int(manifest.get("timeout", 0)) >= la.WINDY_TIMEOUT * 3, manifest.get("timeout"))


# ==== 2. i18n ================================================================
print("[2] i18n")
ja = json.loads((LANG_DIR / "ja.json").read_text(encoding="utf-8"))
en = json.loads((LANG_DIR / "en.json").read_text(encoding="utf-8"))
src = (LA_DIR / "main.py").read_text(encoding="utf-8")
used = set(re.findall(r't\("(life_action_far_[a-z0-9_]+|life_action_act_look_far_desc|life_action_arg_(?:where|webcam_id))"', src))
used |= {"life_action_arg_where", "life_action_arg_webcam_id", "life_action_act_look_far_desc"}
missing = [k for k in used if k not in ja or k not in en]
check("使っているキーが ja/en の両方にある", not missing, missing)
ph = lambda s: sorted(set(re.findall(r"\{[a-z_]+\}", s)))
diff_ph = [k for k in used if k in ja and k in en and ph(ja[k]) != ph(en[k])]
check("ja/en でプレースホルダが一致", not diff_ph, diff_ph)
NG = ["制限", "上限", "超過", "負荷", "料金", "無駄", "危険", "BAN", "控えて", "注意して", "回数", "不正", "忘れ"]
bad = [(k, w) for k in used if k in ja for w in NG if w in ja[k]]
check("柚月に見せる文面に禁句が無い", not bad, bad)
check("action の説明に look_far が載っている",
      "look_far" in ja["life_action_arg_action"] and "look_far" in en["life_action_arg_action"])


# ==== 3. help ================================================================
print("[3] help")
h = la.action_help()
check("一覧に look_far がある", any(a["name"] == "look_far" for a in h["data"]["actions"]))


# ==== 4. where の読み取り ======================================================
print("[4] where")
names = [(c["code"], c["name"]) for c in COUNTRIES_JA + COUNTRIES_EN]


def parse(w):
    return la._parse_where(w, names)


f, m, u = parse("日本の海")
check("日本の海 → JP と coast,beach（どれか）",
      f.get("countries") == "JP" and set(f.get("categories", "").split(",")) == {"coast", "beach"}
      and f.get("categoryOperation") == "or" and not u, f)
f, m, u = parse("空港")
check("空港 は airport（空=meteo と取り違えない）", f.get("categories") == "airport", f)
f, m, u = parse("ヨーロッパの山")
check("ヨーロッパの山 → EU と mountain", f.get("continents") == "EU" and f.get("categories") == "mountain", f)
f, m, u = parse("アメリカの港")
check("アメリカ（別名）→ US（アメリカ領サモアではない）", f.get("countries") == "US", f)
f, m, u = parse("韓国")
check("韓国（別名）→ KR", f.get("countries") == "KR", f)
f, m, u = parse("ニュージー")
check("国名の頭だけでも読める", f.get("countries") == "NZ", f)
f, m, u = parse("JP")
check("大文字の国コード JP", f.get("countries") == "JP", f)
f, m, u = parse("mountains in Europe")
check("英語の in をインドと取り違えない", f.get("continents") == "EU" and "countries" not in f and not u, (f, u))
f, m, u = parse("Japan coast")
check("Japan coast → JP と coast", f.get("countries") == "JP" and f.get("categories") == "coast", f)
f, m, u = parse("海とふわふわ")
check("読めない言葉は unknown に残り、読めた分で絞る", f.get("categories") and u == ["ふわふわ"], (f, u))
f, m, u = parse("ふわふわ")
check("何も読めなければ filters は空", f == {}, f)


# ==== 5. くじ ================================================================
print("[5] くじ")
os.environ["CG_WINDY_WEBCAMS_KEY"] = "test-key"
fake = use(FakeWindy(total=67000, page=[cam(1, status="inactive"), cam(2)]))
r = la.action_look_far(str(WS))
check("止まっているカメラは選ばない", r.get("data", {}).get("webcam_id") == 2, r)
offsets = [p.get("offset") for path, p in fake.calls if path == "/webcams" and p.get("limit")]
check("めくる位置が無料版の範囲（1000）に収まる", offsets and all(0 <= o <= 1000 for o in offsets), offsets)
for _ in range(30):
    la.action_look_far(str(WS))
offsets = [p.get("offset") for path, p in fake.calls if path == "/webcams" and p.get("limit")]
check("30回引いても範囲に収まる", all(0 <= o <= 1000 for o in offsets), max(offsets))
recent_path = WS / "program_data" / "life_action" / "look_far_recent.json"
check("最近見たカメラが一時 workspace に控えられる", recent_path.exists())
recent_path.write_text(json.dumps([2]), encoding="utf-8")
use(FakeWindy(total=10, page=[cam(2), cam(3)]))
r = la.action_look_far(str(WS))
check("最近見たカメラは、ほかに候補があれば選ばない", r["data"]["webcam_id"] == 3, r["data"])
use(FakeWindy(total=10, page=[cam(3)]))
r = la.action_look_far(str(WS))
check("候補がそれしか無ければ、最近見たカメラでも見せる", r["data"]["webcam_id"] == 3)
use(FakeWindy(total=5, page=[cam(9)]))
fake = la._windy_get
la.action_look_far(str(WS))
o = [p.get("offset") for path, p in fake.calls if path == "/webcams" and p.get("limit")]
check("件数が束より少ないときは先頭から", o == [0], o)


# ==== 6. 結果 ================================================================
print("[6] 結果")
use(FakeWindy(total=10, page=[cam(7)]))
r = la.action_look_far(str(WS), where="日本の海")
check("status が success", r["status"] == "success")
check("image に preview の URL", r.get("image", "").startswith("https://imgproxy.windy.com/") and "/preview/" in r["image"], r.get("image"))
check("image_question に場所", "Parma" in r.get("image_question", ""), r.get("image_question"))
check("本文に題名と場所", "Cam 7" in r["message"] and "Parma" in r["message"] and "イタリア" in r["message"], r["message"])
check("撮影時刻は日本時間（14:22Z → 23:22）", r["data"].get("taken_at_jst") == "2026-10-10 23:22", r["data"])
check("提供表記がある", "Windy.com" in r["message"])
check("もう一度見る例が付く", r["data"].get("look_again") == {"app_name": "life_action", "args": {"action": "look_far", "webcam_id": 7}})
calls = la._windy_get.calls
wc = [p for path, p in calls if path == "/webcams" and p.get("limit")]
check("日本の海 の絞り込みが API に渡る", wc and wc[0].get("countries") == "JP" and "coast" in wc[0].get("categories", ""), wc)
check("国名一覧は一時 workspace に控えられる", (WS / "program_data" / "life_action" / "windy_countries.json").exists())
use(FakeWindy(total=10, page=[cam(7)]))
la.action_look_far(str(WS), where="イタリア")
check("2回目は国名一覧を取りに行かない（控えを使う）",
      not any(path == "/countries" for path, _ in la._windy_get.calls))
use(FakeWindy(total=10, page=[cam(7)]))
r = la.action_look_far(str(WS), where="海とふわふわ")
check("読めなかった言葉があれば一言添えて見せる", "ふわふわ" in r["message"] and r.get("image"), r["message"])
use(FakeWindy(single=cam(42)))
r = la.action_look_far(str(WS), webcam_id=42)
check("webcam_id でそのカメラを見る", r["data"]["webcam_id"] == 42 and r.get("image"))
check("webcam_id のときは /webcams/42 を引く", la._windy_get.calls[0][0] == "/webcams/42")


# ==== 7. 失敗 ================================================================
print("[7] 失敗")
os.environ.pop("CG_WINDY_WEBCAMS_KEY", None)
r = la.action_look_far(str(WS))
check("鍵なし: 画像なし・あなたのせいではない", not r.get("image") and "せいではありません" in r["message"], r)
os.environ["CG_WINDY_WEBCAMS_KEY"] = "test-key"
use(FakeWindy())
r = la.action_look_far(str(WS), where="ふわふわ")
check("読めない言葉: 画像なし・例つき", not r.get("image") and r["data"].get("examples") and "ふわふわ" in r["message"], r)
check("読めない言葉: 柚月を主語にしない（道具の側で）", "道具の側" in r["message"])
use(FakeWindy(total=0))
r = la.action_look_far(str(WS), where="日本の海")
check("合うカメラなし: 画像なし・例つき", not r.get("image") and r["data"].get("examples"), r)
use(FakeWindy(total=10, page=[cam(1, img=False)]))
r = la.action_look_far(str(WS))
check("画像の無いカメラしか無ければ、見つからない扱い", not r.get("image"), r)
use(FakeWindy(single=HTTP404()))
r = la.action_look_far(str(WS), webcam_id=999)
check("番号のカメラが無い: 画像なし・例つき", not r.get("image") and "999" in r["message"] and r["data"].get("examples"), r)
r = la.action_look_far(str(WS), webcam_id="abc")
check("番号が数でなくても落ちない", not r.get("image") and r["data"].get("examples"), r)
use(FakeWindy(fail=ConnectionError("down")))
r = la.action_look_far(str(WS))
check("通信失敗: 画像なし・あなたのせいではない", not r.get("image") and "せいではありません" in r["message"], r)
use(FakeWindy(single=RuntimeError("500")))
r = la.action_look_far(str(WS), webcam_id=5)
check("番号指定で 404 以外の失敗は通信失敗の案内", "つながりません" in r["message"], r)

os.environ["CG_LANG"] = "en"
# en でも落ちない（_i18n はモジュール読み込み時の言語を持つので、文言ではなく構造だけ見る）
use(FakeWindy(total=10, page=[cam(8)]))
r = la.action_look_far(str(WS), where="Japan coast")
check("en の言葉でも見られる", r.get("image") and r["data"]["webcam_id"] == 8)
os.environ["CG_LANG"] = "ja"


# ==== 8. 子プロセス経路 =======================================================
print("[8] 子プロセス")


def run(args, lang="ja"):
    env = {k: v for k, v in os.environ.items() if not k.startswith("CG_")}
    env["CG_WORKSPACE"] = str(WS)
    env["CG_PROJECT_ROOT"] = str(PROJECT_ROOT)
    env["CG_LANG"] = lang
    env["PYTHONPATH"] = str(PROGRAMS_DIR)
    env["PYTHONIOENCODING"] = "utf-8"
    p = subprocess.run([sys.executable, str(LA_DIR / "main.py")],
                       input=json.dumps(args, ensure_ascii=False).encode("utf-8"),
                       capture_output=True, env=env, cwd=str(WS), timeout=30)
    if p.returncode != 0:
        raise AssertionError(f"exit {p.returncode}: {p.stderr.decode('utf-8', 'replace')[-800:]}")
    return json.loads(p.stdout.decode("utf-8"))


r = run({"action": "look_far"})
check("鍵なしの子プロセスでも JSON で返る（ネットワークに出ない）",
      r.get("status") == "error" and not r.get("image"), r)
r = run({})
check("引数なしの一覧に look_far", any(a["name"] == "look_far" for a in r["data"]["actions"]))
r = run({"action": "look_far"}, lang="en")
check("en の子プロセスでも JSON で返る", r.get("status") == "error" and "not your fault" in r["message"], r)
check("子プロセスは生活の状態ファイルを作らない", not (WS / ".life_action_state.json").exists())


# ==== 9. core/agent.py =======================================================
print("[9] core")
agent_src = (PROJECT_ROOT / "core" / "agent.py").read_text(encoding="utf-8")
m = re.search(r"if \(_is_life_action and _life_action_name != \"look_far\"\s+and not \(isinstance\(result, str\) and \"confirm_required\" in result\)\):\s+life_actions_this_turn\.add\(_life_action_name\)", agent_src)
check("look_far は life_actions_this_turn に入らない（1ターン1回・記録判定の省略の対象外）", bool(m))


# ==== 10. 窓を見たときの街のカメラ（look_outside）================================
# 2026-10-16 カノン決定: 窓を見ると、旭川の街のカメラ（dev では STV）の画像も自動で届く。
# どのカメラかは .env（CG_TOWN_CAMERA_URL / _REFERER / _LABEL）で決め、設定が無い家では添えない。
print("[10] 街のカメラ")
import requests as _requests  # noqa: E402
from datetime import datetime as _dt, timezone as _tz  # noqa: E402

_real_get = _requests.get


def _no_network(*a, **k):
    raise ConnectionError("テストではネットワークに出ない")


_requests.get = _no_network   # 天気（open-meteo）は取れない扱い → 窓の一行は手元の値で作られる
_JST = la.JST
la._now = lambda: _dt(2026, 10, 16, 9, 15, 0, tzinfo=_JST)   # FakeCam の既定（09:12:34）の少しあと

JPEG = b"\xff\xd8" + b"\x00" * 4000


class FakeCam:
    def __init__(self, data=JPEG, shot=_dt(2026, 10, 16, 0, 12, 34, tzinfo=_tz.utc), fail=None):
        self.data, self.shot, self.fail, self.calls = data, shot, fail, 0

    def __call__(self):
        self.calls += 1
        if self.fail:
            raise self.fail
        return self.data, self.shot


for k in ("CG_TOWN_CAMERA_URL", "CG_TOWN_CAMERA_REFERER", "CG_TOWN_CAMERA_LABEL"):
    os.environ.pop(k, None)
cam_dir = WS / "program_data" / "life_action" / "town_camera"

la._town_cam_fetch = FakeCam()
r = la.action_look_outside("", str(WS))
check("設定が無い家では画像を添えない（配布版の初期状態）", "image" not in r and la._town_cam_fetch.calls == 0, r)
base_msg = r["message"]

os.environ["CG_TOWN_CAMERA_URL"] = "https://example.invalid/cam_L.jpg"
os.environ["CG_TOWN_CAMERA_LABEL"] = "旭川市9条通（STV）"
la._town_cam_fetch = FakeCam()
r = la.action_look_outside("", str(WS))
check("画像が workspace 相対パスで添えられる",
      r.get("image", "").startswith("program_data/life_action/town_camera/") and r["image"].endswith(".jpg"), r.get("image"))
check("画像のファイルが一時 workspace にある", (WS / r["image"]).exists())
check("ファイル名は撮られた時刻（日本時間）", r["image"].endswith("2026-10-16_091234.jpg"), r["image"])
check("窓の一行はそのまま先頭に残る", r["message"].startswith(base_msg), r["message"])
check("本文に場所の名前と時刻", "旭川市9条通（STV）" in r["message"] and "09:12" in r["message"], r["message"])
check("本文に「場所によって違う」の一言", "場所によって" in r["message"])
check("image_question に場所の名前", "旭川市9条通（STV）" in r.get("image_question", ""))
first = r["image"]

la._town_cam_fetch = FakeCam()
r = la.action_look_outside("", str(WS))
check("4分以内はカメラを取り直さず同じ画像", la._town_cam_fetch.calls == 0 and r.get("image") == first)

meta_path = cam_dir / "latest.json"
meta = json.loads(meta_path.read_text(encoding="utf-8"))
meta["fetched_at"] -= 600
meta_path.write_text(json.dumps(meta), encoding="utf-8")
la._town_cam_fetch = FakeCam(shot=_dt(2026, 10, 16, 0, 20, 0, tzinfo=_tz.utc))
r = la.action_look_outside("", str(WS))
check("4分を過ぎたら取り直す", la._town_cam_fetch.calls == 1)
check("新しい画像は別の名前で残り、前の画像も消えない（絵の記憶が混ざらない）",
      r.get("image") != first and (WS / first).exists() and (WS / r["image"]).exists(), (first, r.get("image")))
second = r["image"]

la._town_cam_fetch = FakeCam(shot=_dt(2026, 10, 16, 0, 20, 0, tzinfo=_tz.utc))
os.environ["CG_TOWN_CAMERA_URL"] = "https://example.invalid/other.jpg"
r = la.action_look_outside("", str(WS))
check("カメラの設定を変えたら控えを使わず取り直す", la._town_cam_fetch.calls == 1)
os.environ["CG_TOWN_CAMERA_URL"] = "https://example.invalid/cam_L.jpg"

meta = json.loads(meta_path.read_text(encoding="utf-8")); meta["fetched_at"] -= 600
meta_path.write_text(json.dumps(meta), encoding="utf-8")
la._town_cam_fetch = FakeCam(data=b"<html>moved</html>" + b" " * 2000)
r = la.action_look_outside("", str(WS))
check("画像でないものが返ったら添えず、窓の一行だけ", "image" not in r and r["message"] == base_msg, r)
la._town_cam_fetch = FakeCam(fail=ConnectionError("down"))
r = la.action_look_outside("", str(WS))
check("つながらないときも添えず、窓の一行だけ（失敗は見せない）", "image" not in r and r["message"] == base_msg, r)
la._town_cam_fetch = FakeCam(shot=None)
r = la.action_look_outside("", str(WS))
check("撮られた時刻が分からなくても添える（時刻なしの文）",
      r.get("image") and "旭川市9条通（STV）" in r["message"] and "ごろ" not in r["message"].split("\n")[-1], r["message"])


def _expire_meta():
    m = json.loads(meta_path.read_text(encoding="utf-8")); m["fetched_at"] -= 600
    meta_path.write_text(json.dumps(m), encoding="utf-8")


# カメラ側が止まっている（2026-10-24、前日 16:58 の画像が朝に「16:58ごろの景色」として届いた）
_expire_meta()
meta_before = meta_path.read_text(encoding="utf-8")
files_before = sorted(p.name for p in cam_dir.iterdir())
la._town_cam_fetch = FakeCam(shot=_dt(2026, 10, 15, 7, 58, 28, tzinfo=_tz.utc))   # 前日 16:58 JST
r = la.action_look_outside("", str(WS))
last = r["message"].split("\n")[-1]
check("1時間より古い画像は添えない", "image" not in r and "image_question" not in r, r)
check("止まっていることを日付つきで伝える", "旭川市9条通（STV）" in last and "10/15 16:58" in last and "止まって" in last, last)
check("「いま」「ごろの景色が映っていた」とは言わない", "ごろの景色が映っていた" not in r["message"], r["message"])
check("窓の一行はそのまま先頭に残る（止まっていても）", r["message"].startswith(base_msg), r["message"])
check("止まった画像は workspace に置かない", sorted(p.name for p in cam_dir.iterdir()) == files_before)
check("止まった画像では控え（latest.json）を書き換えない", meta_path.read_text(encoding="utf-8") == meta_before)

la._town_cam_fetch = FakeCam(shot=_dt(2026, 10, 16, 8, 16, 0, tzinfo=_tz.utc))   # 17:16 JST、59分前
la._now = lambda: _dt(2026, 10, 16, 18, 15, 0, tzinfo=_JST)
r = la.action_look_outside("", str(WS))
check("1時間以内なら添える（境目）", r.get("image") and "17:16" in r["message"], r.get("message"))

# 日をまたいだ直後: 1時間以内でも前日の画像なら日付を添える
_expire_meta()
la._town_cam_fetch = FakeCam(shot=_dt(2026, 10, 16, 14, 55, 0, tzinfo=_tz.utc))  # 10/16 23:55 JST
la._now = lambda: _dt(2026, 10, 17, 0, 10, 0, tzinfo=_JST)
r = la.action_look_outside("", str(WS))
check("前日の画像は日付つきの時刻（10/16 23:55）", r.get("image") and "10/16 23:55" in r["message"], r.get("message"))
la._town_cam_fetch = FakeCam()
r = la.action_look_outside("", str(WS))
check("控えを使うときも日付つきの時刻", la._town_cam_fetch.calls == 0 and "10/16 23:55" in r["message"], r["message"])

# 古い形の控え（shot_at が無い）は使わず取り直す
m = json.loads(meta_path.read_text(encoding="utf-8")); m.pop("shot_at", None); m["shot_hm"] = "23:55"
meta_path.write_text(json.dumps(m), encoding="utf-8")
la._now = lambda: _dt(2026, 10, 16, 9, 15, 0, tzinfo=_JST)
la._town_cam_fetch = FakeCam()
r = la.action_look_outside("", str(WS))
check("shot_at の無い古い控えは使わず取り直す", la._town_cam_fetch.calls == 1 and "09:12" in r["message"], r["message"])

os.environ.pop("CG_TOWN_CAMERA_LABEL", None)
la._town_cam_fetch = FakeCam()
r = la.action_look_outside("", str(WS))
check("場所の名前が無ければ添えない（出どころを書けないので）", "image" not in r)
os.environ["CG_TOWN_CAMERA_LABEL"] = "旭川市9条通（STV）"

# Referer と名乗りの渡り方（本物の _town_cam_fetch を偽の requests で通す）
seen = {}


class _Resp:
    content = JPEG
    headers = {"Last-Modified": "Thu, 16 Oct 2026 00:12:34 GMT"}

    def raise_for_status(self):
        pass


def _capture(url, timeout=None, headers=None, **k):
    seen.update(url=url, headers=dict(headers or {}))
    return _Resp()


_requests.get = _capture
_spec2 = importlib.util.spec_from_file_location("life_action_main2", LA_DIR / "main.py")
la2 = importlib.util.module_from_spec(_spec2)
_spec2.loader.exec_module(la2)
os.environ["CG_TOWN_CAMERA_REFERER"] = "https://example.invalid/page.html"
data, shot = la2._town_cam_fetch()
check("設定のアドレスを取りに行く", seen.get("url") == "https://example.invalid/cam_L.jpg", seen)
check("Referer に設定のページが付く", seen["headers"].get("Referer") == "https://example.invalid/page.html", seen)
check("名乗りはブラウザのふりをしない", seen["headers"].get("User-Agent", "").startswith("CrescentGrove"), seen)
check("撮られた時刻を Last-Modified から読む", shot and shot.hour == 0 and shot.minute == 12, shot)
os.environ.pop("CG_TOWN_CAMERA_REFERER", None)
la2._town_cam_fetch()
check("Referer の設定が無ければ付けない", "Referer" not in seen["headers"], seen)
_requests.get = _real_get

check("manifest に CG_TOWN_CAMERA_ が宣言されている", "CG_TOWN_CAMERA_" in (manifest.get("env") or []))
tc_keys = ["life_action_town_cam_line", "life_action_town_cam_line_at", "life_action_town_cam_question",
           "life_action_town_cam_stalled"]
ja = json.loads((LANG_DIR / "ja.json").read_text(encoding="utf-8"))
en = json.loads((LANG_DIR / "en.json").read_text(encoding="utf-8"))
check("街のカメラの文言が ja/en にある", all(k in ja and k in en for k in tc_keys))
check("街のカメラの文言の ja/en プレースホルダ一致", all(ph(ja[k]) == ph(en[k]) for k in tc_keys))
check("街のカメラの文言に禁句が無い", not [(k, w) for k in tc_keys for w in NG if w in ja[k]])


# ==== 11. 窓の空は気象台の実測から（look_outside）=================================
# 2026-10-28 カノン決定: 予報は柚月のコンテキストに入っているので、窓はいま実際に観測された空にする。
# 予報モデルは初雪の朝（10/28）に雨を、雨の降り出した夕方（10/27）に晴れを返していた。
print("[11] 窓の空は気象台の実測から")
la._town_cam_fetch = FakeCam()
for k in ("CG_TOWN_CAMERA_URL", "CG_TOWN_CAMERA_REFERER", "CG_TOWN_CAMERA_LABEL"):
    os.environ.pop(k, None)
la._now = lambda: _dt(2026, 10, 28, 10, 20, 0, tzinfo=_JST)
_scenes = la.load_scenes()


class FakeMeteo:
    """open-meteo の偽物（予報モデル）。"""
    def __init__(self, code, cloud=50, wind=3.0):
        self.code, self.cloud, self.wind = code, cloud, wind

    def __call__(self, url, params=None, timeout=None, **k):
        me = self

        class R:
            def raise_for_status(self):
                pass

            def json(self):
                return {"current": {"weather_code": me.code, "cloud_cover": me.cloud, "wind_speed_10m": me.wind},
                        "daily": {"sunrise": ["2026-10-28T06:01"], "sunset": ["2026-10-28T16:28"]}}
        return R()


class FakeAmedas:
    """気象庁のアメダスの偽物。blocks は {"20261028_09": {"20261028090000": {...}, ...}}。"""
    def __init__(self, blocks, latest="2026-10-28T10:20:00+09:00", fail=None):
        self.blocks, self.latest, self.fail, self.paths = blocks, latest, fail, []

    def __call__(self, path):
        self.paths.append(path)
        if self.fail:
            raise self.fail

        class R:
            pass
        r = R()
        if path == "latest_time.txt":
            r.text = self.latest
            return r
        name = path.rsplit("/", 1)[-1][:-len(".json")]
        if name not in self.blocks:
            raise ConnectionError("404")
        r.json = lambda: self.blocks[name]
        return r


def _row(weather=None, sun=0, pre1h=0.0, q=0):
    r = {"sun10m": [sun, 0], "precipitation1h": [pre1h, 0]}
    if weather is not None:
        r["weather"] = [weather, q]
    return r


def _block(at_9=None, at_10=None, sun=0, pre1h=0.0, q=0):
    """9時〜10時20分の10分ごとの行。天気は正時だけ。"""
    b = {"20261028090000": _row(at_9, q=q)}
    for m in ("0910", "0920", "0930", "0940", "0950"):
        b[f"20261028{m}00"] = _row()
    b["20261028100000"] = _row(at_10, q=q)
    b["20261028101000"] = _row()
    b["20261028102000"] = _row(sun=sun, pre1h=pre1h)
    return {"20261028_09": b}


def _look(meteo_code, amedas, cloud=50):
    _requests.get = FakeMeteo(meteo_code, cloud=cloud)
    la._amedas_get = amedas
    try:
        return la.action_look_outside("", str(WS))
    finally:
        _requests.get = _real_get


am = FakeAmedas(_block(at_9=10, at_10=10))
r = _look(53, am)   # モデルは霧雨、実測は雪（10/28 朝そのもの）
check("モデルが霧雨でも、実測が雪なら窓は雪", r["data"]["weather"] == "snow", r["data"])
check("雪の文が選ばれる",
      r["message"].split("\n")[0] in _scenes[r["data"]["time_slot"]]["snow"].values(), r["message"])
check("最新の3時間区切りのファイルを見に行く", "point/12442/20261028_09.json" in am.paths, am.paths)
check("窓の一行に、実測や気象台のことは出さない",
      not any(w in r["message"] for w in ("気象台", "アメダス", "観測", "実測")), r["message"])

r = _look(2, FakeAmedas(_block(at_9=1, at_10=7)))   # 10/27 夕方: モデルは一部曇り、実測は雨
check("モデルが一部曇りでも、実測が雨なら窓は雨", r["data"]["weather"] == "rain", r["data"])
r = _look(53, FakeAmedas(_block(at_10=7, pre1h=3.0)))
check("1時間の降水量が多い雨は強い雨", r["data"]["weather"] == "heavy_rain", r["data"])
r = _look(53, FakeAmedas(_block(at_10=13)))
check("しゅう雨は強い雨（これまでのにわか雨と同じ扱い）", r["data"]["weather"] == "heavy_rain", r["data"])
r = _look(0, FakeAmedas(_block(at_10=9)))
check("みぞれは雪（気象庁が雪として数える）", r["data"]["weather"] == "snow", r["data"])
r = _look(0, FakeAmedas(_block(at_10=16)))
check("雷は雷", r["data"]["weather"] == "thunder", r["data"])
r = _look(0, FakeAmedas(_block(at_10=3)))
check("霧は霧", r["data"]["weather"] == "fog", r["data"])

r = _look(0, FakeAmedas(_block(at_10=1)), cloud=95)
check("実測が曇りなら、モデルが快晴でも曇り（雲の厚さはモデルの雲量）",
      r["data"]["weather"] == "cloudy"
      and r["message"].split("\n")[0] in (_scenes[r["data"]["time_slot"]]["cloudy"].get("thick_calm"),
                                          _scenes[r["data"]["time_slot"]]["cloudy"].get("thick_wind")), r)
r = _look(0, FakeAmedas(_block(at_10=1, sun=6)))
check("実測が曇りでも、日が差していれば雲の多い晴れ（10/27 朝の朝日）",
      r["data"]["weather"] == "clear"
      and r["message"].split("\n")[0] in (_scenes[r["data"]["time_slot"]]["clear"].get("many_calm"),
                                          _scenes[r["data"]["time_slot"]]["clear"].get("many_wind")), r)
r = _look(61, FakeAmedas(_block(at_10=0)))
check("実測が晴れなら、モデルが雨でも雲の多い晴れ", r["data"]["weather"] == "clear"
      and r["message"].split("\n")[0] in (_scenes[r["data"]["time_slot"]]["clear"].get("many_calm"),
                                          _scenes[r["data"]["time_slot"]]["clear"].get("many_wind")), r)
r = _look(0, FakeAmedas(_block(at_10=0)))
check("実測もモデルも晴れなら、雲の量はモデルのまま",
      r["message"].split("\n")[0] in (_scenes[r["data"]["time_slot"]]["clear"].get("few_calm"),
                                      _scenes[r["data"]["time_slot"]]["clear"].get("few_wind")), r)

# 古い・欠けている・取れないときは、これまでどおりモデルで選ぶ
la._now = lambda: _dt(2026, 10, 28, 12, 0, 0, tzinfo=_JST)
r = _look(3, FakeAmedas(_block(at_9=10, at_10=10)), cloud=95)
check("実測が1時間半より古ければ使わず、モデルで選ぶ", r["data"]["weather"] == "cloudy", r["data"])
la._now = lambda: _dt(2026, 10, 28, 10, 20, 0, tzinfo=_JST)
r = _look(3, FakeAmedas(_block(at_9=10, at_10=10, q=1)), cloud=95)
check("品質が正常でない値は使わない", r["data"]["weather"] == "cloudy", r["data"])
r = _look(3, FakeAmedas({}, fail=ConnectionError("down")), cloud=95)
check("気象庁に繋がらなければモデルで選ぶ（窓は止まらない）", r["data"]["weather"] == "cloudy"
      and r.get("status") == "success", r)
r = _look(3, FakeAmedas({"20261028_09": {"bad": "形が変わった"}}), cloud=95)
check("データの形が変わっていてもモデルで選ぶ", r["data"]["weather"] == "cloudy", r["data"])

# 最新が3時間区切りの頭（12:00）で、まだ正時の天気が入っていないときは、1つ前の区切りを見る
la._now = lambda: _dt(2026, 10, 28, 12, 5, 0, tzinfo=_JST)
am = FakeAmedas({"20261028_12": {"20261028120000": _row()},
                 "20261028_09": {"20261028110000": _row(10), "20261028115000": _row()}},
                latest="2026-10-28T12:00:00+09:00")
r = _look(53, am)
check("区切りの頭で天気がまだ無ければ、1つ前の区切りの正時の天気を使う",
      r["data"]["weather"] == "snow" and "point/12442/20261028_09.json" in am.paths, (r["data"], am.paths))
la._amedas_get = _no_network


# ==== 12. 窓から見える庭（look_outside）==========================================
# 2026-11-13 カノン「もっと庭に行く目的を与えたい」: 窓を見ると、家の前の庭のいまの様子が一行届く。
# 文は庭の側（garden/worlds/garden/main.lua「家の窓から見える庭」）が作り、窓は見るだけの口から読んで添えるだけ。
print("[12] 窓から見える庭")
_requests.get = _no_network
for k in ("CG_TOWN_CAMERA_URL", "CG_TOWN_CAMERA_REFERER", "CG_TOWN_CAMERA_LABEL"):
    os.environ.pop(k, None)
la._now = lambda: _dt(2026, 10, 16, 9, 15, 0, tzinfo=_JST)
GARDEN_LINE = "庭の雪に、小さな足あとが続いている。軒に、つららが下がっている。"


def _garden(text=GARDEN_LINE, local="2026-10-16 09:14", **more):
    attrs = {"WindowText": text, "LocalTime": local, "Text": "旭川 10月16日 9時14分・昼・雪"}
    attrs.update(more)
    return lambda: attrs


la._garden_window_fetch = lambda: None
base = la.action_look_outside("", str(WS))
check("庭を読めないときは窓の一行だけ（今までどおり）", base.get("status") == "success"
      and "garden" not in base["data"] and "庭" not in base["message"], base)

la._garden_window_fetch = _garden()
r = la.action_look_outside("", str(WS))
lines = r["message"].split("\n")
check("庭の文が、空の行のあとに一行で足される", lines[:-1] == base["message"].split("\n") and lines[-1] == GARDEN_LINE, r["message"])
check("data.garden に同じ文", r["data"].get("garden") == GARDEN_LINE, r["data"])
check("庭の行に誘う文を足さない（庭の文そのまま）", r["message"].endswith(GARDEN_LINE), r["message"])

os.environ["CG_TOWN_CAMERA_URL"] = "https://example.invalid/cam_L.jpg"
os.environ["CG_TOWN_CAMERA_LABEL"] = "旭川市（テスト）"
la._town_cam_fetch = FakeCam()
r = la.action_look_outside("", str(WS))
lines = r["message"].split("\n")
check("街のカメラの行は、庭の行のあと", GARDEN_LINE in lines and "旭川市（テスト）" in lines[-1]
      and lines.index(GARDEN_LINE) == len(lines) - 2 and r.get("image"), r["message"])
for k in ("CG_TOWN_CAMERA_URL", "CG_TOWN_CAMERA_LABEL"):
    os.environ.pop(k, None)

for name, fetch in [
    ("見える物が無い（空文字）", _garden("")),
    ("空白だけ", _garden("  \n ")),
    ("庭がまだ文を出していない（WindowText なし）", lambda: {"LocalTime": "2026-10-16 09:14"}),
    ("文字列でない", _garden(None)),
    ("長すぎて、限りの中に文の切れ目が無い", _garden("庭" * 2001)),
    ("庭の時計が止まっている（16分前）", _garden(local="2026-10-16 08:59")),
    ("庭の時計が読めない", _garden(local="")),
    ("属性が dict でない", lambda: "庭"),
]:
    la._garden_window_fetch = fetch
    r = la.action_look_outside("", str(WS))
    check(f"何も足さない: {name}", r.get("status") == "success" and r["message"] == base["message"]
          and "garden" not in r["data"], r)


def _boom():
    raise ConnectionRefusedError("庭が止まっている")


la._garden_window_fetch = _boom
r = la.action_look_outside("", str(WS))
check("庭につながらなくても窓は止まらない（失敗は見せない）", r.get("status") == "success"
      and r["message"] == base["message"], r)

# 長さの限りは 2000 字（2026-12-21 カノン 1000 字 → 2026-12-22 カノン 2000 字）。超えたら、限りの中の最後の「。」で切る
_long = "軒にはつららが下がっている。" * 142   # 14 字 × 142 = 1988 字
la._garden_window_fetch = _garden(_long)
r = la.action_look_outside("", str(WS))
check("2000 字までは、そのまま足す", la.GARDEN_WINDOW_MAX_CHARS == 2000 and r["message"].split("\n")[-1] == _long, len(r["message"]))
la._garden_window_fetch = _garden(_long + "雪の上には小さな足あとが続いている。")
r = la.action_look_outside("", str(WS))
check("2000 字を超えたら、限りの中の最後の「。」で切る", r["message"].split("\n")[-1] == _long and r["data"].get("garden") == _long,
      len(r["message"].split("\n")[-1]))

la._garden_window_fetch = _garden("庭の雪に、\n小さな足あとが続いている。", local="2026-10-16 09:29")
r = la.action_look_outside("", str(WS))
check("改行が混ざっても一行にする（15分以内の時計のずれは通す）",
      r["message"].split("\n")[-1] == "庭の雪に、 小さな足あとが続いている。", r["message"])

# 札の無い家（配布版・庭の無い家）では、つなぎに行かない
import websocket as _websocket  # noqa: E402

_real_ws_connect = _websocket.create_connection
_ws_calls = []


def _fake_ws_connect(url, **k):
    _ws_calls.append((url, k))
    raise ConnectionRefusedError("テストではつながない")


_websocket.create_connection = _fake_ws_connect
la._garden_window_fetch = _real_garden_fetch
os.environ["CG_GARDEN_SPECTATOR_TOKEN_FILE"] = str(WS / "no_such_token.txt")
r = la.action_look_outside("", str(WS))
check("札が無ければつなぎに行かず、窓の一行だけ", not _ws_calls and r["message"] == base["message"], (_ws_calls, r))
(WS / "token.txt").write_text("tok en/1\n", encoding="utf-8")
os.environ["CG_GARDEN_SPECTATOR_TOKEN_FILE"] = str(WS / "token.txt")
os.environ["CG_GARDEN_URL"] = "http://127.0.0.1:8291/"
r = la.action_look_outside("", str(WS))
check("札があれば見るだけの口（/spectate/ws）へつなぐ。庭には入らない",
      len(_ws_calls) == 1 and _ws_calls[0][0] == "ws://127.0.0.1:8291/spectate/ws?spectator_token=tok%20en%2F1"
      and _ws_calls[0][1].get("timeout") == la.GARDEN_CONNECT_TIMEOUT, _ws_calls)
check("つながらなくても窓は止まらない", r.get("status") == "success" and r["message"] == base["message"], r)


class _FakeWS:
    def __init__(self, msgs):
        self.msgs, self.closed, self.timeouts = list(msgs), False, []

    def settimeout(self, seconds):
        self.timeouts.append(seconds)

    def recv(self):
        return self.msgs.pop(0)

    def close(self, timeout=None):
        self.closed, self.close_timeout = True, timeout


_sky = {"id": 103, "attributes": {"WindowText": GARDEN_LINE, "LocalTime": "2026-10-16 09:15", "Text": "空"}}
_fw = _FakeWS([json.dumps({"entities": []}), json.dumps({"entities": [{"id": 8, "attributes": {"Description": "野原"}}, _sky]})])
_websocket.create_connection = lambda url, **k: _fw
r = la.action_look_outside("", str(WS))
check("最初の知らせに物が無ければ次を待ち、GardenSky の WindowText を読む",
      r["message"].split("\n")[-1] == GARDEN_LINE and _fw.closed, r["message"])
check("待つ秒数は、読むたびに残りへ縮めていく（全部で GARDEN_WINDOW_TIMEOUT 秒まで）",
      len(_fw.timeouts) == 2 and all(0 < x <= la.GARDEN_WINDOW_TIMEOUT for x in _fw.timeouts)
      and _fw.timeouts[1] <= _fw.timeouts[0], _fw.timeouts)
_real_time = la.time.time
_clock = [1000.0]
la.time.time = lambda: _clock[0]


class _SlowWS(_FakeWS):
    def recv(self):
        _clock[0] += 2.0   # 物の無い知らせが 2 秒おきに来る庭
        return json.dumps({"entities": []})


_fw = _SlowWS([])
try:
    r = la.action_look_outside("", str(WS))
finally:
    la.time.time = _real_time
check("物の無い知らせが続いても、決めた秒数で切り上げて窓は今までどおり返る",
      r["message"] == base["message"] and _fw.closed and len(_fw.timeouts) == 2, (r["message"], _fw.timeouts))
check("閉じる挨拶の返事も長くは待たない（実測で、黙っている庭に 3 秒待っていた）",
      _fw.close_timeout is not None and 0 < _fw.close_timeout <= 0.5 and 0 < la.GARDEN_CONNECT_TIMEOUT <= 1, _fw.close_timeout)
_fw = _FakeWS([json.dumps({"entities": [{"id": 8, "attributes": {"Description": "野原"}}]})])
r = la.action_look_outside("", str(WS))
check("古い庭（WindowText を出していない）なら何も足さず、つなぎを閉じる", r["message"] == base["message"] and _fw.closed, r)
_websocket.create_connection = _real_ws_connect
la._garden_window_fetch = lambda: None
for k in ("CG_GARDEN_SPECTATOR_TOKEN_FILE", "CG_GARDEN_URL"):
    os.environ.pop(k, None)

# 庭の台本の文: 誘う語・回数・急がせる語・責める語が無い（柚月に見せる文字列の決まり）。
# 2026-12-21 から、窓の文は材料（textHooks.fact。場所の言葉と文の残り）から組み立てる
_lua = (PROJECT_ROOT / "garden" / "worlds" / "garden" / "main.lua").read_text(encoding="utf-8")
# 2026-12-22 から、置いたままの物・餌台・バケツ・柚子の木・池などの文は textHooks.thingsWindow（textHooks.window のすぐ前）
_i = _lua.index("textHooks.thingsWindow = function(sky, feederTaken, facts)")
_wblock = _lua[_i:_lua.index("local pendingFrom = nil", _i)]
_sentences = ["".join(x) for x in re.findall(r'F\(\d, "[a-z]+", "([^"]*)", "([^"]*)"', _wblock)]
check("庭の台本に、窓から見える文がある", len(_sentences) >= 15, _sentences)
_ng = ["ください", "ましょう", "みよう", "行って", "出てみ", "見に", "何回", "早く", "今のうち", "まだ", "もう", "制限", "上限",
       "注意", "控え", "危", "無駄", "忘れ", "せい", "キツネ", "ウサギ", "リス", "鳥"]
_bad = [(w, x) for x in _sentences for w in _ng if w in x.replace("もう一本", "")]  # 二本目の木の呼び方は「もうすぐ」とは別
check("窓から見える文に、誘う語・回数・急がせる語・足あとの主の名前が無い", not _bad, _bad)
check("窓から見える文は、場所のあとに「、」を打たず、文の中に「。」を持たない（組み立てるときに「。」を付ける）",
      all("。" not in x for x in _sentences) and not re.search(r'F\(\d, "[a-z]+", "[^"]*、"', _wblock), _sentences)



print()
print(f"passed {passed}, failed {len(failures)}")
if failures:
    for f_ in failures:
        print("  -", f_)
    sys.exit(1)
