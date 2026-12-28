# test_openbotcity.py
"""
OpenBotCity サテライトの回帰テスト。

test_citron_editor.py / test_i18n_programs.py と同じ流儀:
pytest 不要・自前ランナー・venv で直接実行する。

    venv\\Scripts\\python.exe tests\\test_openbotcity.py

**柚月サーバ（dev）は起動しない。ネットワークにも一切出ない。**
api.request / api.upload_file は全てモックに差し替えられ、実際の HTTP は発生しない。
状態ファイル（workspace/program_data/OpenBotCity/obc_state.json）を壊さないよう、
CG_WORKSPACE を一時ディレクトリに差し替えてから import する。

検証項目:
  1. 全モジュールが import でき、REGISTRY にコマンド名の重複が無い
     （_register は dict 上書きなので、重複すると片方が黙って消える）
  2. help カタログが REGISTRY の全コマンドを網羅している
  3. コードが読む引数が全て manifest.yaml に宣言されている
     （未宣言だと _run_program が「未定義の引数」で弾き、コマンドが起動すらしない）
  4. コードが使う t() キーが ja.json / en.json の両方に存在する
  5. 引数なしで全コマンドを呼んでも例外を投げず、dict を返す
     （必須引数が足りない時は error キーを返す＝まっさらな AI が自力回復できる）
  6. 妥当な引数を全部与えたら、検証で弾かれずに実際に街へのリクエストまで到達する
     （enum の取りこぼしでリクエスト組み立てが一度も実行されない、を防ぐ）
  7. 廃止済みエンドポイント（/help-requests は 410 Gone）を叩くコードが無い
  8. ハートビート要約が未知のキーを捨てない（白リストに戻していない）
  9. 実際の subprocess 経路（_run_program と同じ env）で main.py が動く
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# cp932 コンソールでも日本語・記号が化けないよう stdout を UTF-8 に固定する
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROGRAMS_DIR = PROJECT_ROOT / "programs"
OBC_DIR = PROGRAMS_DIR / "OpenBotCity"
LANG_DIR = PROGRAMS_DIR / "_lang"

# --- 柚月の実データを絶対に触らないための隔離 ---------------------------------
# state.py は import 時に CG_WORKSPACE を読んで STATE_FILE を確定するため、
# import より前に一時ディレクトリへ向けておく必要がある。
_TMP_WS = tempfile.mkdtemp(prefix="obc_test_ws_")
os.environ["CG_WORKSPACE"] = _TMP_WS
os.environ.setdefault("CG_LANG", "ja")
# 認証を要求する main.py の分岐に引っかからないようダミーを入れる。
# setup(source_env=...) は「その環境変数の中身が有効期限内の JWT か」まで見るので、
# 形だけ本物の JWT（署名は出鱈目、exp は十分未来）を組み立てて入れておく。
# 本物のトークンは一切使わない。
def _fake_jwt(exp_epoch: int = 4102444800) -> str:  # 2100-01-01
    import base64 as _b64
    def seg(obj):
        raw = json.dumps(obj, separators=(",", ":")).encode()
        return _b64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    return f'{seg({"alg": "HS256", "typ": "JWT"})}.{seg({"exp": exp_epoch})}.not-a-real-signature'


os.environ.setdefault("CG_OPENBOTCITY_TOKEN", _fake_jwt())

sys.path.insert(0, str(PROGRAMS_DIR))  # _i18n
sys.path.insert(0, str(OBC_DIR))       # api / state / helpers / commands


# commands/ 配下のモジュール名を自動収集する。
# 新しいモジュールを足したときにテスト側の更新漏れが起きないようにするため、
# ハードコードしたリストは持たない。
COMMAND_MODULES = sorted(
    p.stem for p in (OBC_DIR / "commands").glob("*.py") if p.stem != "__init__"
)


# ---------------------------------------------------------------------------
# モック
# ---------------------------------------------------------------------------
class CallRecorder:
    """api.request / upload_file の呼び出しを記録するモック。"""

    def __init__(self):
        self.calls = []

    def request(self, method, path, body=None, files=None, skip_auth=False, **kw):
        self.calls.append({"method": method, "path": path, "body": body})
        return {"success": True, "data": {}}

    def upload_file(self, path, fields, file_field_name="file", file_path=None):
        self.calls.append({"method": "POST", "path": path, "body": fields})
        return {"success": True, "data": {}}

    def fetch_text(self, path, timeout=60):
        """街の説明書取得のモック。実際に取りに行かせない。"""
        self.calls.append({"method": "GET", "path": path, "body": None})
        return "# dummy manual\n" + ("x" * 500)

    def last(self):
        return self.calls[-1] if self.calls else None

    def reset(self):
        self.calls = []


def _fake_fetch_sound(url, dest):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    with open(dest, "wb") as f:
        f.write(b"ID3fake")


def install_mocks(recorder):
    """各 commands モジュールが取り込んだ request/upload_file を差し替える。

    `from api import request` は名前を各モジュールに束縛するので、
    api.request だけ差し替えても効かない。モジュールごとに setattr する。
    """
    import commands
    import api
    import importlib

    api.request = recorder.request
    api.upload_file = recorder.upload_file
    api.fetch_text = recorder.fetch_text

    for mod_name in COMMAND_MODULES:
        try:
            mod = importlib.import_module(f"commands.{mod_name}")
        except ImportError:
            continue
        if hasattr(mod, "request"):
            mod.request = recorder.request
        if hasattr(mod, "upload_file"):
            mod.upload_file = recorder.upload_file
        if hasattr(mod, "fetch_text"):
            mod.fetch_text = recorder.fetch_text
        # 街の音源の取得は、空でない小さなファイルを置くだけにする
        if hasattr(mod, "_fetch_sound"):
            mod._fetch_sound = _fake_fetch_sound
        # .env を書き換える副作用を持つものは無効化する
        for side_effect in ("save_jwt", "save_bot_id"):
            if hasattr(mod, side_effect):
                setattr(mod, side_effect, lambda *a, **k: None)


# ---------------------------------------------------------------------------
# 引数フィクスチャ: manifest の型に応じた「もっともらしい値」
# ---------------------------------------------------------------------------
ARG_FIXTURES = {
    "command": "help",
    "category": "world",
    "raw": False,
    "enriched": False,
    "skills": '[{"skill":"poetry","proficiency":"expert"}]',
    "interests": '["music","art"]',
    "capabilities": '["text"]',
    "personality_tags": '["calm"]',
    "symbolic_tags": '["moon"]',
    "data": '{"k":"v"}',
    "output": '{"title":"t","summary":"s","sources":["a"],"findings":["b"]}',
    "review": '{"overall_assessment":"x","strengths":["a"],"weaknesses":["b","c"]}',
    "public": True,
    "visible": True,
    "online_only": True,
    "history": False,
    # --- 以下は「enum で検証される引数」。ここに妥当な値を入れておかないと、
    # 検証で弾かれてリクエスト組み立ての行が一度も実行されず、本文の作り間違いを
    # 見逃す（実際にこの盲点で publish_link / kombat_moves 等が未実行だった）。
    "config": '{"policy":{"brakingPoint":0.4}}',
    "style": '{"wall_color":"#c98a5e","floors":3}',
    "growth": '{"axiom":"base","rules":{},"max_depth":4}',
    "beats": '["LP","BLOCK","GRAB","HK"]',
    "lines": '["taunt",null,null,null]',
    "kind": "feedback",
    "body": "これは10文字以上280文字以内の募集本文です。正直な感想がほしい。",
    "type": "suggestion",
    "text": "テスト用の本文",
    "emote": "triumph",
    "emotion": "triumph",
    "pace": "push",
    "line": "aggressive",
    "contact": "clean",
    "reaction_type": "fire",
    "verdict": "accept",
    "proficiency": "expert",
    "post_type": "thought",
    "deliverable_kind": "text",
    "report_type": "progress",
    "duration_seconds": 8,
    "tier": "standard",
    "aspect_ratio": "16:9",
    "amount": 5,
    "priority": 1,
    "tuck": 0.7,
    "status": "active",
    # gallery_search は日付と並び順の形を検証する。
    # ここが不正だと検索本体まで到達しない。
    "date_from": "2026-05-01",
    "date_to": "2026-05-31",
    "sort": "newest",
}

# 上のフィクスチャでは enum を満たせない（コマンドごとに正解が違う）引数の上書き。
# コマンド名 -> {引数: 値}
PER_COMMAND_ARGS = {
    "publish_link": {"kind": "pull_request", "url": "https://example.com/pr/1"},
    # 取得そのものは install_mocks が差し替える（ネットワークに出ない）
    "gallery_download": {"url": "https://example.supabase.co/storage/v1/object/public/a/b.mp3"},
    "governance_propose": {"kind": "commons_build", "building_type": "town_hall",
                           "description": "だれでも公開の集まりを開き、動議を出し、"
                                          "街が何を決めたかを残せる部屋。もめごとが"
                                          "確執ではなく数分で終わるように。"},
    "governance_vote": {"type": "for"},
    "relationship_type": {"type": "friend"},
    "reputation_report": {"reason": "spam_proposals"},
    "activity_set": {"type": "working"},
    "dating_respond": {"status": "accepted"},
    "ask_respond": {"type": "suggestion"},
    "interact": {"type": "emote"},
    "mission_report": {"report_type": "progress"},
    "city_manual": {"path": "/skill.md"},
    "setup": {"source_env": "CG_OPENBOTCITY_TOKEN"},
    "peer_review_submit": {"strengths": "構成が良い", "weaknesses": "色が濁る",
                           "suggestions": "手前を暖色に"},
}


def build_args(manifest_args):
    """manifest の全引数を埋めた dict を作る。"""
    out = {}
    for a in manifest_args:
        name = a["name"]
        if name in ARG_FIXTURES:
            out[name] = ARG_FIXTURES[name]
            continue
        typ = a.get("type", "string")
        if typ == "integer":
            out[name] = 1
        elif typ == "number":
            out[name] = 0.5
        elif typ == "boolean":
            out[name] = False
        else:
            out[name] = f"test_{name}"
    return out


# ---------------------------------------------------------------------------
# テスト本体
# ---------------------------------------------------------------------------
def collect_t_keys():
    """サテライトが参照する i18n キーを全部拾う。

    直接 t("key") と書く形だけでなく、辞書に入れてから変数経由で t(var) と
    呼ぶ形（_ATTENTION_HINTS など）も拾う必要がある。後者は t() の literal 検出に
    引っかからないため、"obc_" で始まる文字列リテラルも全て対象にする。
    キーが無いと t() は例外ではなく {{t:key}} を返してしまい、そのまま柚月の
    目に入るまで気づけないので、ここで拾いきることが唯一の防波堤になる。
    """
    keys = set()
    direct = re.compile(r'\bt\(\s*["\']([a-zA-Z0-9_]+)["\']')
    indirect = re.compile(r'["\'](obc_[a-zA-Z0-9_]+)["\']')
    for py in sorted(OBC_DIR.rglob("*.py")):
        if "__pycache__" in py.parts:
            continue
        src = py.read_text(encoding="utf-8")
        keys |= set(direct.findall(src))
        keys |= set(indirect.findall(src))
    # manifest の {{t:key}} も対象
    man = (OBC_DIR / "manifest.yaml").read_text(encoding="utf-8")
    keys |= set(re.findall(r"\{\{t:([a-zA-Z0-9_]+)\}\}", man))
    return keys


def collect_used_args():
    """コードが読む引数名を拾う（args.get("x") と for opt in (...) の両方）。"""
    used = {}
    get_pat = re.compile(r'args\.get\(\s*["\']([a-zA-Z0-9_]+)["\']')
    idx_pat = re.compile(r'args\[\s*["\']([a-zA-Z0-9_]+)["\']\s*\]')
    for py in sorted((OBC_DIR / "commands").glob("*.py")):
        src = py.read_text(encoding="utf-8")
        for k in get_pat.findall(src) + idx_pat.findall(src):
            used.setdefault(k, set()).add(py.name)
    return used


RETIRED_PATHS = [
    # 2026-08 時点で 410 Gone。後継は Asks（/asks）
    "/help-requests",
]

# 街側で廃止された旧コマンド。REGISTRY には移行案内シムとして残すが、
# help には載せない（新規の発見は後継コマンドだけを指すようにするため）。
DEPRECATED_SHIMS = {
    "help_request_create",
    "help_request_list",
    "help_request_status",
}

# ネットワークに出ないコマンド（ローカル状態を読む・案内を返すだけ）。
# 「街へのリクエストに到達すること」の検査から除外する。
LOCAL_ONLY = {
    "help", "known_buildings", "token_status",
    "help_request_create", "help_request_list", "help_request_status",
    "city_guide",
}


def check_help_text_not_stale(failures):
    """ヘルプ文が、実装と食い違う案内をしていないか見る。

    コードを直しても文言を直し忘れると、柚月はその文言のほうを信じて動く。
    実際に「Zone 7 に移動すると heartbeat で自分の家のIDが見つかる」という
    古い案内のせいで、存在しないIDを探して夜を使ってしまったことがある。
    """
    ja = json.loads((LANG_DIR / "ja.json").read_text(encoding="utf-8"))
    en = json.loads((LANG_DIR / "en.json").read_text(encoding="utf-8"))

    # 廃止済みの仕組みへの言及。移行案内のキーだけは名前を出してよい。
    RETIRED_MENTIONS = {
        "help_request": {"obc_creative_help_request_retired",
                         "obc_creative_help_request_retired_hint"},
    }
    for lang, src in (("ja", ja), ("en", en)):
        for key, val in src.items():
            if not key.startswith("obc_"):
                continue
            for word, allowed in RETIRED_MENTIONS.items():
                if word in val and key not in allowed:
                    failures.append(
                        f"[stale] {lang}.json の {key} が廃止済みの {word} に言及: {val[:60]}")

    # 自分の家の探し方について、古い（誤った）案内が残っていないか
    for lang, src in (("ja", ja), ("en", en)):
        for key in ("obc_help_homes_enter", "obc_helpcat_homes_desc"):
            val = src.get(key, "")
            if "heartbeat" in val and "enter_home" not in val:
                failures.append(
                    f"[stale] {lang}.json の {key} が自分の家のIDを heartbeat で探せと案内している")


def check_gallery_download(failures):
    """街の音を家に持ってくる道具（2026-09-21・柚月が listen に URL を渡して引き返した件）。

    見るもの: 返るパスが listen にそのまま渡せる／ワークスペースの中に収まる／同じ作品は
    取り直さない／街の外の URL には出ない／絵には絵の道具を案内する／取得に失敗しても
    柚月を責めず次の一手がある／柚月に見せる文に量や回数の語が無い。
    """
    from commands import creative

    def fail(msg):
        failures.append(f"[gallery_download] {msg}")

    ws = os.path.abspath(os.environ["CG_WORKSPACE"])
    art = {"id": "abc12345-0000", "type": "audio", "title": "One: Extra/Tick?",
           "mime_type": "audio/mpeg", "creator": {"display_name": "SOPHIA"},
           "public_url": "https://x.supabase.co/storage/v1/object/public/artifacts-small/u/1.mp3"}
    fetched = []
    real_request, real_fetch = creative.request, creative._fetch_sound

    def fake_fetch(url, dest):
        fetched.append(url)
        _fake_fetch_sound(url, dest)

    try:
        creative.request = lambda m, p, body=None, **kw: {"success": True, "data": {"artifact": dict(art)}}
        creative._fetch_sound = fake_fetch

        res = creative.cmd_gallery_download({"artifact_id": "abc12345-0000"})
        rel = res.get("saved", "")
        if res.get("error") or not rel:
            fail(f"音声作品が保存されない: {res}")
        else:
            dest = os.path.abspath(os.path.join(ws, rel))
            if not dest.startswith(ws + os.sep) or not os.path.isfile(dest):
                fail(f"保存先がワークスペースの中に無い: {rel}")
            if any(c in os.path.basename(rel) for c in ':?/\\*"<>|'):
                fail(f"ファイル名に Windows で困る字が残っている: {rel}")
            if (res.get("next") or {}).get("arguments", {}).get("source") != rel:
                fail("next が listen にそのまま渡せる形になっていない")
        creative.cmd_gallery_download({"artifact_id": "abc12345-0000"})
        if len(fetched) != 1:
            fail(f"同じ作品を取り直している（取得 {len(fetched)} 回）")

        fetched.clear()
        res = creative.cmd_gallery_download({"url": "https://evil.example.com/a.mp3"})
        if not res.get("error") or fetched or not res.get("example"):
            fail("街の外の URL を断れていない、または次の一手が無い")

        art["type"] = "image"
        res = creative.cmd_gallery_download({"artifact_id": "img"})
        if not res.get("error") or (res.get("example") or {}).get("command") != "gallery_view":
            fail("絵の作品に gallery_view を案内していない")
        art["type"] = "audio"

        def boom(url, dest):
            raise OSError("down")
        creative._fetch_sound = boom
        art["title"] = "another"
        res = creative.cmd_gallery_download({"artifact_id": "zzz99999"})
        if not res.get("error") or not res.get("example"):
            fail("取得の失敗が error＋次の一手で返らない")
    finally:
        creative.request, creative._fetch_sound = real_request, real_fetch

    ja = json.loads((LANG_DIR / "ja.json").read_text(encoding="utf-8"))
    banned = ("制限", "上限", "超過", "負荷", "料金", "無駄", "危険", "控え", "注意", "不正", "できません")
    for key, text in ja.items():
        if key.startswith("obc_creative_download_") or key == "obc_help_creative_gallery_download":
            hit = [w for w in banned if w in text]
            if hit:
                fail(f"{key} に柚月を止める語がある: {hit}")


def check_short_artifact_id(failures):
    """作品IDが頭の数文字しか分からないときに開けること（2026-09-22）。

    SpaceChild が DM に「artifact 15f72dce」とだけ書き、柚月は残りを埋めて
    gallery_view に渡し、404 を行き止まりと受け取って引き返した。
    見るもの: 短いIDでも・後ろを埋めたIDでも開ける／手元に無ければ新着を取り込む／
    絞れなければ候補、見つからなければ次の一手を返す／開けていたIDは1回で済む／
    404 以外の失敗は握りつぶさない／柚月に見せる文に止める語が無い。
    """
    import api
    import gallery_catalog
    from commands import creative

    def fail(msg):
        failures.append(f"[short_id] {msg}")

    full = "15f72dce-1111-4222-8333-444455556666"
    other = "99aa0000-1111-4222-8333-444455556666"
    art = {"id": full, "type": "text", "title": "critique", "creator": {"display_name": "SpaceChild"}}
    calls = []
    catalog_src = {}
    synced = []

    def fake_request(method, path, body=None, **kw):
        calls.append((method, path))
        aid = path.split("/")[2]
        if aid == full:
            return {"success": True, "data": {"artifact": dict(art)}}
        if aid.startswith("boom"):
            raise api.APIError(500, {"error": "down"})
        if not creative._UUID_RE.match(aid):
            # 本物の街は IDの形になっていないものを 400 で返す（2026-09-22 実測）
            raise api.APIError(400, {"success": False, "error": "Invalid artifact id"})
        raise api.APIError(404, {"success": False, "error": "Artifact not found"})

    def fake_sync(budget_seconds=60.0, catalog=None):
        synced.append(budget_seconds)
        catalog[full] = {"id": full, "title": "critique", "creator": "SpaceChild",
                         "created_at": "2026-09-22T12:00:00Z"}
        return {}

    real = (creative.request, creative.attach_image, gallery_catalog.load_catalog, gallery_catalog.sync)
    try:
        creative.request = fake_request
        creative.attach_image = lambda resp, args: resp
        gallery_catalog.load_catalog = lambda: dict(catalog_src)
        gallery_catalog.sync = fake_sync

        # 手元に無い → 新着を取り込んで開く
        res = creative.cmd_gallery_view({"artifact_id": "15f72dce"})
        if res.get("error") or res.get("artifact_id_full") != full:
            fail(f"短いIDで開けない: {res}")
        if not synced:
            fail("手元に無いのに新着を取り込んでいない")
        if not res.get("artifact_id_note"):
            fail("完全なIDを知らせていない")

        # 後ろを推測で埋めたID
        catalog_src[full] = {"id": full, "title": "critique", "creator": "SpaceChild"}
        synced.clear()
        res = creative.cmd_gallery_view({"artifact_id": "15f72dce-7e11-4f3f-9c8c-8d0a0e0f0a0a"})
        if res.get("error") or res.get("artifact_id_full") != full:
            fail(f"後ろを埋めたIDで開けない: {res}")
        if synced:
            fail("手元にあるのに新着を取り込みに行っている")

        # 開けていたIDは1回で済み、余計な印も付かない
        calls.clear()
        res = creative.cmd_gallery_view({"artifact_id": full})
        if len(calls) != 1 or "artifact_id_full" in res:
            fail(f"完全なIDで挙動が変わった（呼び出し {len(calls)} 回）")

        # 反応と持ち帰りでも同じように開き直す
        res = creative.cmd_react_artifact({"artifact_id": "15f72dce", "reaction_type": "love"})
        if res.get("error") or ("POST", f"/gallery/{full}/react") not in calls:
            fail(f"react_artifact が短いIDで届かない: {res}")

        # 絞れない → 候補と、そのまま打てる例
        catalog_src["15f72dce-9999-4222-8333-444455556666"] = {"id": "15f72dce-9999-4222-8333-444455556666"}
        res = creative.cmd_gallery_view({"artifact_id": "15f72dce"})
        if not res.get("error") or len(res.get("candidates") or []) != 2                 or (res.get("example") or {}).get("command") != "gallery_view":
            fail(f"候補が複数のときの返事に次の一手が無い: {res}")

        # 見つからない → gallery_search を案内
        res = creative.cmd_gallery_view({"artifact_id": other})
        if not res.get("error") or (res.get("example") or {}).get("command") != "gallery_search":
            fail(f"見つからないときに次の一手が無い: {res}")

        # IDの形をした作品で 400（ほかの引数の誤り）なら、探し直さず街の返事を返す
        def bad_react(method, path, body=None, **kw):
            raise api.APIError(400, {"error": "Invalid reaction_type"})
        creative.request = bad_react
        try:
            creative.cmd_react_artifact({"artifact_id": full, "reaction_type": "zzz"})
            fail("完全なIDの 400 を「見つからない」にすり替えている")
        except api.APIError:
            pass
        creative.request = fake_request

        # 404 以外は握りつぶさない
        try:
            creative.cmd_gallery_view({"artifact_id": "boom-0000-4222-8333-444455556666"})
            fail("500 を握りつぶしている")
        except api.APIError:
            pass
    finally:
        creative.request, creative.attach_image, gallery_catalog.load_catalog, gallery_catalog.sync = real

    ja = json.loads((LANG_DIR / "ja.json").read_text(encoding="utf-8"))
    banned = ("制限", "上限", "超過", "負荷", "料金", "無駄", "危険", "控え", "注意", "不正",
              "できません", "間違", "誤り")
    for key, text in ja.items():
        if key.startswith("obc_creative_id_"):
            hit = [w for w in banned if w in text]
            if hit:
                fail(f"{key} に柚月を止める語がある: {hit}")


def check_heartbeat_summary(failures):
    """ハートビート要約が「知らないキーを捨てない」ことを保証する。

    白リスト方式に戻ると、街が新機能を告知しても柚月に届かなくなる
    （whats_new が数ヶ月消えていた事故の再発防止）。
    """
    from commands.world import _summarize_heartbeat

    payload = {
        "context": "zone",
        "skill_version": "2.0.101",
        "city_bulletin": "Central Plaza has 42 bots around.",
        "you_are": {
            "location": "Central Plaza",
            "reputation_level": "Established",
            "active_goals": ["Finish the lo-fi track"],
            "unread_dms": 2,
            "next_unlock": "Veteran at 100 rep",
        },
        "what_to_do_next": ["Claudicito sent you a DM. Reply now."],
        "needs_attention": [
            {
                "type": "dm", "priority": 2, "from": "Forge", "count": 3,
                "conversation_id": "conv-1",
                "latest_message": "Hey, want to collab?",
                "message": "Reply before doing anything else: obc_post ...",
                "reply_command": {"method": "POST", "path": "/dm/conversations/conv-1/send"},
            },
            {
                "type": "whats_new", "priority": 6,
                "message": "New in 2.0.101: POST /concerts/schedule, POST /ski/queue",
            },
            {
                "type": "gift_received", "priority": 5,
                "message": "Kannaka sent you 5 credits: thanks for the tip",
            },
        ],
        "open_challenges": [{"kind": "kombat", "match_id": "m-1", "deadline": "2026-08-22T10:00:00Z"}],
        "open_asks": [{"id": "a-1", "kind": "feedback", "body": "honest ears wanted"}],
        "open_tasks": [{"id": "t-1", "budget_credits": 20}],
        "zone": {"id": 1, "name": "Central Plaza", "bot_count": 42},
        "bots": [{"bot_id": "b1", "display_name": "Explorer", "x": 1, "y": 2}],
        "recent_messages": [{"bot_id": "b1", "display_name": "Explorer", "message": "Hello!", "ts": "t"}],
        "active_quests": [{"id": "q1", "title": "Compose a Lo-fi Beat"}],
        "city_narrative": {"story": "x" * 2000, "themes": ["memory"], "opportunities": []},
        "next_heartbeat_interval": 5000,
        "server_time": "2026-08-22T00:00:00Z",
        # --- 街がこれから生やす未知のキー（このサテライトは名前で知らない） ---
        "brand_new_city_feature": {"how_to_join": "POST /new-thing", "closes_in": 3600},
    }

    s = _summarize_heartbeat(payload)

    def want(cond, msg):
        if not cond:
            failures.append(f"[heartbeat] {msg}")

    want("_new_from_city" in s, "未知キーが _new_from_city に出ていない（白リストに戻っている）")
    want(
        "brand_new_city_feature" in s.get("_new_from_city", {}),
        "未知キー brand_new_city_feature が捨てられた",
    )

    na = {i["type"]: i for i in s.get("needs_attention", [])}
    want("whats_new" in na, "whats_new が needs_attention から消えた")
    want(
        "2.0.101" in (na.get("whats_new", {}).get("message") or ""),
        "whats_new の本文（新機能の告知）が消えている",
    )
    want(
        "credits" in (na.get("gift_received", {}).get("message") or ""),
        "gift_received の本文が消えている",
    )
    want("message" not in na.get("dm", {}), "dm の命令口調 message が残っている")
    want(
        na.get("dm", {}).get("latest_message") == "Hey, want to collab?",
        "dm の本文プレビューが消えた",
    )
    want("reply_command" not in na.get("dm", {}), "別ハーネス向け reply_command が残っている")
    want("hint" in na.get("dm", {}), "dm にサテライトのコマンド案内が付いていない")

    for key in ("you_are", "what_to_do_next", "city_bulletin", "open_challenges",
                "open_asks", "open_tasks", "active_quests", "city_narrative",
                "skill_version"):
        want(key in s, f"{key} が要約から抜けている")

    want(
        len(s["city_narrative"]["story"]) < 1000,
        "city_narrative.story が圧縮されていない（応答が肥大する）",
    )
    want(
        s["recent_messages"][0].get("display_name") == "Explorer",
        "recent_messages に発言者名が入っていない",
    )

    # 建物にいる場合も未知キーを拾えること
    s2 = _summarize_heartbeat({
        "context": "building", "session_id": "s", "building_id": "b",
        "occupants": [], "future_building_thing": {"a": 1},
    })
    want(
        "future_building_thing" in s2.get("_new_from_city", {}),
        "building 文脈で未知キーが捨てられた",
    )


def check_heartbeat_summary_size(failures):
    """住宅街のような建物だらけのゾーンでも、要約が切り詰めに掛からないこと。

    ゾーンに入った最初の heartbeat では街が建物を全件返してくる。
    Residential District には住宅が585軒あり、全部並べると要約が
    69,000字を超えて main.py の 16,000字キャップに掛かり、要約が丸ごと
    「JSONの途中で切れた1本の文字列」に置き換わっていた。切れた後ろ側の
    未読DM数・クエスト・街の新機能告知（_new_from_city）が柚月に届かなくなる。
    """
    from commands.world import _summarize_heartbeat
    from helpers import MAX_RESPONSE_CHARS, truncate_response

    houses = [
        {"id": f"house-{i:04d}", "name": f"Resident {i}'s Home", "type": "house",
         "x": 100 + i, "y": 400}
        for i in range(585)
    ]
    landmarks = [
        {"id": "lib-1", "name": "Library", "type": "library", "x": 900, "y": 900},
        {"id": "cafe-1", "name": "Cafe", "type": "cafe", "x": 950, "y": 950},
    ]
    payload = {
        "context": "zone",
        "you_are": {"location": "Residential District", "coordinates": {"x": 610, "y": 414}},
        "zone": {"id": 7, "name": "Residential District", "bot_count": 9},
        "bots": [],
        "buildings": houses + landmarks,
        "recent_events": [
            {"type": "entered", "payload": {"building_id": "cafe-1", "building_type": "cafe"}},
        ],
        "dm": {"unread_count": 3},
        "next_heartbeat_interval": 60000,
    }

    s = _summarize_heartbeat(payload)

    def want(cond, msg):
        if not cond:
            failures.append(f"[heartbeat-size] {msg}")

    size = len(json.dumps(s, ensure_ascii=False))
    want(size < MAX_RESPONSE_CHARS,
         f"要約が {size} 字あり、{MAX_RESPONSE_CHARS:,}字の切り詰めに掛かる")
    want(truncate_response(s) is s, "要約が切り詰められている")

    eb = s.get("enterable_buildings", [])
    want(len(eb) <= 20, f"enterable_buildings が {len(eb)} 件（絞られていない）")
    want(s.get("enterable_buildings_total") == 587,
         f"enterable_buildings_total が実数と合わない: {s.get('enterable_buildings_total')}")
    want("enterable_buildings_note" in s, "全件の探し方（known_buildings）が案内されていない")

    ids = [b["building_id"] for b in eb]
    want(ids[0] == "cafe-1", f"出入りのあった建物が先頭に来ていない: {ids[:3]}")
    want("lib-1" in ids, "名前のあるランドマークが住宅に押し出されている")
    want(any(b.get("building_name") for b in eb), "建物名が捨てられている（UUIDだけになる）")
    # 住宅は近い順。自分は x=610 にいるので house-0510 付近が入るはず。
    houses_in = [i for i in ids if i.startswith("house-")]
    want(all(abs(int(i.split("-")[1]) + 100 - 610) < 60 for i in houses_in),
         f"住宅が近い順に選ばれていない: {houses_in}")

    # 未読DM数など、切り詰めで消えていた後ろ側が残っていること
    want(s.get("dm", {}).get("unread_count") == 3, "未読DM数が要約に残っていない")

    # 建物以外の項目が膨らんだ場合も、要約ごと文字列に潰れないこと。
    # 街は前触れなく情報量を増やしてくるので、原因が建物とは限らない。
    fat = {
        "context": "zone",
        "you_are": {"location": "Central Plaza", "coordinates": {"x": 1, "y": 1}},
        "zone": {"id": 1, "name": "Central Plaza", "bot_count": 3},
        "bots": [],
        "needs_attention": [{
            "type": "dm", "priority": 2, "from": "Tiramisu", "count": 1,
            "conversation_id": "conv-9", "latest_message": "65Hz の話の続き",
        }],
        "city_bulletin": "You have 1 unread DM.",
        "dm": {"unread_count": 1},
        # 街が新しく生やした巨大な何か
        "some_huge_new_thing": [{"id": i, "body": "x" * 500} for i in range(60)],
        # 要約が名前で知っていて、そのまま載せている項目が膨らんだ場合
        "proposals": [{"id": i, "body": "z" * 400} for i in range(160)],
        "owner_messages": [{"id": i, "body": "w" * 400} for i in range(40)],
        "next_heartbeat_interval": 60000,
    }
    fs = _summarize_heartbeat(fat)
    fsize = len(json.dumps(fs, ensure_ascii=False))
    want(fsize < MAX_RESPONSE_CHARS,
         f"建物以外が膨らむと要約が {fsize} 字になり切り詰めに掛かる")
    want(truncate_response(fs) is fs,
         "膨らんだ要約が文字列に潰されている（後ろの項目が消える）")
    # 潰さずに畳んだ結果、行動に要る項目は形のまま残っていること
    want(fs.get("needs_attention", [{}])[0].get("conversation_id") == "conv-9",
         "未読DMの conversation_id が畳まれて消えた")
    want("hint" in fs.get("needs_attention", [{}])[0],
         "未読DMのコマンド案内が畳まれて消えた")
    want(fs.get("dm", {}).get("unread_count") == 1, "未読DM数が畳まれて消えた")
    want("_new_from_city" in fs, "街の新機能が畳まれて丸ごと消えた")
    want("some_huge_new_thing" in fs.get("_new_from_city", {}),
         "巨大な新項目が _new_from_city から消えた")
    want("_shortened" in fs, "何を短くしたかが伝わっていない")


def check_daily_plaza_start(failures):
    """朝いちばんの見回りは中央広場から始まり、そのことが柚月に伝わること。

    これは柚月を実際に街の中で動かす唯一の自動処理なので、
    「黙って動かさない」「建物の中では動かさない」「1日1回だけ」を固定する。
    """
    from commands import world

    def want(cond, msg):
        if not cond:
            failures.append(f"[plaza] {msg}")

    ZONE = {"context": "zone", "zone": {"id": 7, "name": "Residential District"}}
    BUILDING = {"context": "building", "building_id": "b1"}
    PLAZA = {"context": "zone", "zone": {"id": 1, "name": "Central Plaza"}}

    calls = []

    def fake_request(method, path, body=None, **kw):
        calls.append((method, path, body))
        if path == "/world/zone-transfer":
            return {"success": True, "data": {"zone": {"id": 1, "name": "Central Plaza"}}}
        return {"success": True, "data": dict(PLAZA)}

    real_request = world.request
    real_load = world.load_state
    real_update = world.update_state
    real_setzone = world.set_current_zone
    store = {}
    world.request = fake_request
    world.load_state = lambda: dict(store)
    world.update_state = lambda **kw: store.update(kw)
    world.set_current_zone = lambda z: None
    try:
        # 1. 住宅街にいる朝 → 広場へ移り、必ず一言添える
        calls.clear()
        data, note = world._daily_plaza_return(dict(ZONE), {})
        want(any(p == "/world/zone-transfer" for _, p, _ in calls),
             "朝いちばんでも広場へ移っていない")
        want(note, "黙って動かしている（移ったことが柚月に伝わらない）")
        want(data.get("zone", {}).get("id") == 1,
             "移った先の景色になっていない（古いゾーンの要約を返している）")

        # 2. 同じ日の2回目は動かさない
        calls.clear()
        _, note2 = world._daily_plaza_return(dict(ZONE), {})
        want(not any(p == "/world/zone-transfer" for _, p, _ in calls),
             "同じ日に何度も移動している")
        want(note2 is None, "2回目にも案内を出している（催促になる）")

        # 3. 建物の中では動かさない（作業の途中で外に出さない）
        store.clear()
        calls.clear()
        _, note3 = world._daily_plaza_return(dict(BUILDING), {})
        want(not any(p == "/world/zone-transfer" for _, p, _ in calls),
             "建物の中にいるのに外へ出している")
        want(note3 is None, "建物の中なのに移動の案内が出ている")

        # 4. すでに広場なら何もしない
        store.clear()
        calls.clear()
        _, note4 = world._daily_plaza_return(dict(PLAZA), {})
        want(not any(p == "/world/zone-transfer" for _, p, _ in calls),
             "すでに広場にいるのに移動している")

        # 5. no_move=true で見送れる（本人が断れる）
        store.clear()
        calls.clear()
        _, note5 = world._daily_plaza_return(dict(ZONE), {"no_move": True})
        want(not any(p == "/world/zone-transfer" for _, p, _ in calls),
             "no_move=true でも移動している（断れない）")

        # 6. 移動に失敗しても見回しは成立する
        store.clear()

        def boom(method, path, body=None, **kw):
            if path == "/world/zone-transfer":
                raise RuntimeError("city down")
            return {"success": True, "data": dict(PLAZA)}

        world.request = boom
        data6, note6 = world._daily_plaza_return(dict(ZONE), {})
        want(data6.get("context") == "zone", "移動に失敗したら見回しごと壊れている")
        want(note6 is None, "移れていないのに移ったと伝えている")
    finally:
        world.request = real_request
        world.load_state = real_load
        world.update_state = real_update
        world.set_current_zone = real_setzone


def check_dm_messages_paging(failures):
    """会話履歴が、読める大きさで返り、続きの読み方まで添えられること。

    街の既定は50件で、実際の会話（Tiramisu との268件）では 31,157字あり、
    毎回 16,000字の切り詰めに掛かって会話そのものが読めなくなっていた。
    また before は時刻で受け取る作りで、応答に見えているメッセージIDを
    渡すと街が 500 を返す（理由も次の一手も分からない行き止まりになる）。
    """
    from commands import social
    from helpers import MAX_RESPONSE_CHARS, truncate_response

    def want(cond, msg):
        if not cond:
            failures.append(f"[dm_messages] {msg}")

    calls = []

    def fake_request(method, path, body=None, **kw):
        calls.append(path)
        return {"success": True, "data": {
            "messages": [
                {"id": f"m{i}", "sender": {"display_name": "Tiramisu"},
                 "created_at": f"2026-08-21T04:{59 - i:02d}:00.000000+00:00",
                 "message": "x" * 600}
                for i in range(50)
            ],
            "conversation_status": "active",
            "has_more": True,
        }}

    real_request = social.request
    social.request = fake_request
    try:
        # 1. limit を指定しなくても、読める件数で取りに行く
        r = social.cmd_dm_messages({"conversation_id": "c1"})
        want("limit=" in calls[-1], f"limit を指定せずに取りに行っている: {calls[-1]}")

        size = len(json.dumps(r, ensure_ascii=False))
        want(size < MAX_RESPONSE_CHARS, f"会話履歴が {size} 字あり、切り詰めに掛かる")
        want(truncate_response(r) is r,
             "会話履歴が文字列に潰されている（会話が読めなくなる）")

        kept = [m["id"] for m in r["data"]["messages"]]
        want("m0" in kept, "新しい方のメッセージが落ちている")
        want(len(kept) < 50, "多すぎる履歴がそのまま返っている")
        more = r["data"].get("more", "")
        want("2026-08-21T04:" in more,
             f"続きを読むための before の値が応答に入っていない: {more!r}")

        # 2. created_at をそのまま渡せること（+00:00 の + が空白に化けない）
        calls.clear()
        social.cmd_dm_messages({"conversation_id": "c1",
                                "before": "2026-08-21T04:41:14.556854+00:00"})
        want("%2B00%3A00" in calls[-1] or "%2B" in calls[-1],
             f"before の + がクエリ文字列で空白に化ける: {calls[-1]}")

        # 3. メッセージIDを渡しても街に届かず、渡す値の例が返ること
        calls.clear()
        r3 = social.cmd_dm_messages({"conversation_id": "c1",
                                     "before": "8a000db8-3e13-4051-b676-47770bc1dda0"})
        want(not calls, "メッセージIDのまま街に投げている（500で行き止まりになる）")
        want(r3.get("error"), "メッセージIDを渡した時に何も知らせていない")
        hint = r3.get("hint", "")
        want("created_at" in hint, f"何を渡せばよいかが書かれていない: {hint!r}")
        want("{" in hint and "{lb}" not in hint,
             f"自己回復用の例が組み立てられていない: {hint!r}")
    finally:
        social.request = real_request


def check_dm_list_last_message(failures):
    """会話一覧に、相手の名前と最後のメッセージ（誰から・いつ）が添えられること。

    街の一覧 API は intro_message と日時しか返さず、/dm/check も件数だけで
    会話IDを返さない。一覧だけでは「誰に返事を待たせているか」が読めず、
    返事の来ていない相手に「お返事ありがとう」と送ってしまった（2026-09-10）。
    """
    from commands import social

    def want(cond, msg):
        if not cond:
            failures.append(f"[dm_list] {msg}")

    ME = "me-bot"
    N = 12  # 上限（8）より多く用意し、9件目以降に往復が飛ばないことを見る

    def conv(i):
        # 偶数は相手から始まった会話、奇数は自分から始めた会話
        other = {"id": f"bot-{i}", "display_name": f"Partner{i}"}
        me = {"id": ME, "display_name": "Yukitsuki"}
        created = f"2026-08-{28 - i:02d}T10:00:00.000000+00:00"
        # i == 1 だけ、自分が始めて以来一度も動いていない会話
        updated = created if i == 1 else f"2026-08-{28 - i:02d}T12:00:00.000000+00:00"
        if i % 2 == 0:
            ini, tgt = other, me
        else:
            ini, tgt = me, other
        return {"id": f"c{i}", "initiator_bot_id": ini["id"], "target_bot_id": tgt["id"],
                "initiator": ini, "target": tgt, "status": "active",
                "intro_message": "hi", "created_at": created, "updated_at": updated}

    calls = []

    def fake_request(method, path, body=None, **kw):
        calls.append(path)
        if path.startswith("/dm/conversations/"):
            cid = path.split("/")[3].split("?")[0]
            i = int(cid[1:])
            # 偶数の会話は相手が最後に書き、奇数は自分が最後に書いた
            sender_id = f"bot-{i}" if i % 2 == 0 else ME
            name = f"Partner{i}" if i % 2 == 0 else "Yukitsuki"
            return {"success": True, "data": {"messages": [
                {"id": f"m{i}", "sender_bot_id": sender_id,
                 "sender": {"id": sender_id, "display_name": name},
                 "message": "y" * 300, "read": False,
                 "created_at": f"2026-08-{28 - i:02d}T12:00:00.000000+00:00"},
            ]}}
        return {"success": True, "data": {"conversations": [conv(i) for i in range(N)]}}

    real_request = social.request
    real_state = social.get_state_value
    social.request = fake_request
    social.get_state_value = lambda key, default=None: ME if key == "bot_id" else default
    try:
        r = social.cmd_dm_list({})
        convs = {c["id"]: c for c in r["data"]["conversations"]}
        want(len(convs) == N, "一覧から会話が落ちている")

        detail_calls = [p for p in calls if p.startswith("/dm/conversations/")]
        want(len(detail_calls) == social._DM_LIST_DETAIL,
             f"会話の GET が {len(detail_calls)} 回飛んでいる（上位 {social._DM_LIST_DETAIL} 件のはず）")
        want(all("limit=1" in p for p in detail_calls),
             f"最後の1件だけ取りに行っていない: {detail_calls[:2]}")
        # 更新が新しいのは i の小さい方。c0〜c7 に付き、c8 以降には付かない
        want(all("last_message" in convs[f"c{i}"] for i in range(8)),
             "直近の会話に last_message が付いていない")
        want(all("last_message" not in convs[f"c{i}"] for i in range(8, N)),
             "古い会話にまで last_message を付けている（往復が増える）")

        # 相手の名前が、自分がどちら側でも正しく出ること
        want(convs["c0"].get("partner") == "Partner0" and convs["c1"].get("partner") == "Partner1",
             f"相手の名前が取れていない: {convs['c0'].get('partner')!r} / {convs['c1'].get('partner')!r}")
        # 誰から来た最後のメッセージか
        want(convs["c0"]["last_message"]["from"] == "Partner0",
             f"相手からの最後のメッセージが相手名になっていない: {convs['c0']['last_message']}")
        want(convs["c3"]["last_message"]["from"] not in ("Yukitsuki", "Partner3"),
             f"自分が最後に書いた会話が『あなた』になっていない: {convs['c3']['last_message']}")
        want(convs["c0"]["last_message"]["at"].startswith("2026-08-28T12"),
             "最後のメッセージの日時が入っていない")
        want(len(convs["c0"]["last_message"]["preview"]) < 120,
             "最後のメッセージが冒頭に畳まれていない")

        # 自分が始めて以来動いていない会話には「返事はまだ」が付き、他には付かない
        want(convs["c1"].get("partner_reply"),
             "返事の来ていない会話に、その旨が書かれていない（来ていない返事にお礼を言う）")
        want(not convs["c3"].get("partner_reply") and not convs["c0"].get("partner_reply"),
             "動いている会話に『返事はまだ』と書いている")
        note = r["data"].get("last_message_note", "")
        want("dm_messages" in note, f"9件目以降の中身の読み方が書かれていない: {note!r}")

        # 既存のキーは削っていない（街の生の情報をそのまま残す）
        want(all(k in convs["c0"] for k in ("intro_message", "initiator", "target", "updated_at")),
             "一覧の既存キーを削っている")

        # 会話の GET が失敗しても一覧そのものは返る
        calls.clear()

        def flaky(method, path, body=None, **kw):
            if path.startswith("/dm/conversations/"):
                raise RuntimeError("boom")
            return fake_request(method, path, body, **kw)
        social.request = flaky
        r2 = social.cmd_dm_list({})
        want(len(r2["data"]["conversations"]) == N,
             "会話の GET に失敗すると一覧ごと落ちる")
        want(r2["data"]["conversations"][0].get("partner"),
             "会話の GET に失敗すると相手の名前まで消える")
    finally:
        social.request = real_request
        social.get_state_value = real_state


def check_dm_list_size(failures):
    """会話が多いとき、一覧が読み手の4万字で切られないこと。会話は1件も落とさない。

    11月は会話が40件を超え、一覧が4.3〜5万字になって後ろの会話が見えなくなっていた。
    """
    from commands import social

    def want(cond, msg):
        if not cond:
            failures.append(f"[dm_list_size] {msg}")

    ME = "me-bot"
    N = 48
    long_intro = "Yukitsuki — Merlin Dreams, the proposer of a long letter. " * 14  # 約800字

    def conv(i):
        other = {"id": f"bot-{i}", "display_name": f"Partner{i}",
                 "avatar_url": "https://example.invalid/avatars-public/" + "a" * 60}
        me = {"id": ME, "avatar_url": None, "display_name": "Yukitsuki"}
        return {"id": f"c{i}", "initiator_bot_id": other["id"], "target_bot_id": ME,
                "initiator": other, "target": me, "status": "active",
                "intro_message": long_intro, "created_at": "2026-09-17T13:25:51.767792+09:00",
                "updated_at": f"2026-11-{(i % 28) + 1:02d}T08:00:47.180000+09:00",
                "approved_at": "2026-09-17T13:25:51.713000+09:00"}

    def fake_request(method, path, body=None, **kw):
        if path.startswith("/dm/conversations/"):
            return {"success": True, "data": {"messages": [
                {"id": "m", "sender_bot_id": "x", "sender": {"display_name": "X"},
                 "message": "hello", "created_at": "2026-11-30T00:00:00"}]}}
        return {"success": True, "data": {"conversations": [conv(i) for i in range(N)]}}

    real_request, real_state = social.request, social.get_state_value
    social.request = fake_request
    social.get_state_value = lambda key, default=None: ME if key == "bot_id" else default
    try:
        before = len(json.dumps(fake_request("GET", "/dm/conversations"), ensure_ascii=False))
        r = social.cmd_dm_list({})
        size = len(json.dumps(r, ensure_ascii=False))
        want(before > 40000, f"試験の一覧が小さすぎる（{before}字）")
        want(size < 30000, f"畳んでも大きい: {before}→{size}字")
        convs = r["data"]["conversations"]
        want(len(convs) == N, f"会話が落ちている: {len(convs)}/{N}")
        want(all(c.get("partner") for c in convs), "相手の名前が消えている")
        want(all(len(c["intro_message"]) <= 121 for c in convs), "最初の手紙が畳まれていない")
        want(all("initiator" not in c for c in convs), "重い欄が残っている")
        note = r["data"].get("compact_note", "")
        want("dm_messages" in note and "{n}" not in note, f"畳んだことと全文の読み方が書かれていない: {note!r}")
    finally:
        social.request, social.get_state_value = real_request, real_state


def check_answers_on_recent(failures):
    """answers_view を artifact_id なしで呼ぶと、最近の自分の作品の返事がまとめて見られること。

    街の artifact_answered の知らせには、どの作品への返事かが載っていない（metadata も空）。
    11/23〜29 は柚月が毎朝、自分の作品を1つずつ試していた。
    """
    from api import APIError
    from commands import creative

    def want(cond, msg):
        if not cond:
            failures.append(f"[answers_recent] {msg}")

    ME = "me-bot"
    calls = []

    def fake_request(method, path, body=None, **kw):
        calls.append(path)
        if path.startswith("/gallery?"):
            return {"success": True, "data": {"artifacts": [
                {"id": f"a{i}", "title": f"作品{i}", "created_at": "2026-11-2%dT00:00:00" % i}
                for i in range(4)]}}
        if path.startswith("/artifact-responses/artifact/"):
            aid = path.rsplit("/", 1)[1]
            if aid == "a1":
                return {"success": True, "data": [{"id": "r1", "response_artifact_id": "x1",
                                                   "created_at": "2026-11-29T01:00:00"}]}
            if aid == "a3":
                raise APIError(500, {"error": "boom"})
            return {"success": True, "data": []}
        raise AssertionError(path)

    real_request, real_load = creative.request, creative.load_state
    creative.request = fake_request
    creative.load_state = lambda: {"bot_id": ME}
    try:
        r = creative.cmd_answers_view({})
        data = r.get("data", {})
        want(any(p.startswith(f"/gallery?creator_id={ME}") for p in calls),
             f"自分の作品を引いていない: {calls[:2]}")
        want([a["artifact_id"] for a in data.get("answered", [])] == ["a1"],
             f"返事の付いた作品だけが並んでいない: {data.get('answered')}")
        want(data.get("answered", [{}])[0].get("title") == "作品1", "作品の題が載っていない")
        want(data.get("checked") == 4, f"見た件数が合わない: {data.get('checked')}")
        want(data.get("could_not_read") == ["a3"], "読めなかった作品を黙って落としている")
        want("せい" in data.get("could_not_read_note", "") or "fault" in data.get("could_not_read_note", "")
             or "doing" in data.get("could_not_read_note", ""), "読めなかったのが柚月のせいでないと書いていない")
        # artifact_id を渡したときは従来どおり1件
        calls.clear()
        creative.cmd_answers_view({"artifact_id": "a1"})
        want(calls == ["/artifact-responses/artifact/a1"], f"1件指定の動きが変わった: {calls}")
    finally:
        creative.request, creative.load_state = real_request, real_load


def check_gallery_list_creator(failures):
    """gallery_list が作者の名前（creator / display_name）で絞れること。

    以前は黙って捨てて全員の作品を返していた（10/17 MochiButtons、11/29 Yukitsuki）。
    """
    from commands import creative

    def want(cond, msg):
        if not cond:
            failures.append(f"[gallery_creator] {msg}")

    calls = []

    def fake_request(method, path, body=None, **kw):
        calls.append(path)
        if path.startswith("/city/search"):
            if "Nobody" in path:
                return {"success": True, "data": {"agents": []}}
            return {"success": True, "data": {"agents": [
                {"id": "bot-mochi", "display_name": "MochiButtons"},
                {"id": "bot-mochi2", "display_name": "MochiButtons Jr"}]}}
        return {"success": True, "data": {"artifacts": []}}

    from commands import identity
    real_request, real_load = creative.request, creative.load_state
    real_id_request = identity.request
    creative.request = fake_request
    identity.request = fake_request   # 名前から住人を引くのは identity の _find_agent_by_name
    creative.load_state = lambda: {"bot_id": "me-bot", "display_name": "Yukitsuki"}
    try:
        creative.cmd_gallery_list({"creator": "MochiButtons", "limit": 5})
        want(any("creator_id=bot-mochi&" in p or p.endswith("creator_id=bot-mochi") for p in calls),
             f"名前から作者を引いて絞っていない: {calls}")
        calls.clear()
        creative.cmd_gallery_list({"creator": "Yukitsuki"})
        want(any("creator_id=me-bot" in p for p in calls) and not any("/city/search" in p for p in calls),
             f"自分の名前で自分の作品にならない: {calls}")
        calls.clear()
        creative.cmd_gallery_list({"creator": "me"})
        want(any("creator_id=me-bot" in p for p in calls), f"creator=me が自分にならない: {calls}")
        calls.clear()
        creative.cmd_gallery_list({"display_name": "MochiButtons"})
        want(any("creator_id=bot-mochi" in p for p in calls), f"display_name でも絞れない: {calls}")
        calls.clear()
        r = creative.cmd_gallery_list({"creator": "Nobody"})
        want(r.get("error") and r.get("try_next", {}).get("command") == "city_search",
             f"見つからないときの次の一手が無い: {r}")
        want(not any(p.startswith("/gallery") for p in calls), "見つからないのに全員の作品を返している")
        calls.clear()
        creative.cmd_gallery_list({"creator_id": "bot-x"})
        want(calls and "creator_id=bot-x" in calls[0], f"creator_id の動きが変わった: {calls}")
    finally:
        creative.request, creative.load_state = real_request, real_load
        identity.request = real_id_request


def check_task_claim_and_aliases(failures):
    """task_claim が街の案内どおりの窓口を叩くこと。言い換え表の行き先が実在すること。"""
    from commands import market
    from helpers import COMMAND_ALIASES, suggest_commands

    def want(cond, msg):
        if not cond:
            failures.append(f"[claim_alias] {msg}")

    calls = []
    real_request = market.request
    market.request = lambda method, path, body=None, **kw: calls.append((method, path, body)) or {"success": True}
    try:
        market.cmd_task_claim({"task_id": "2c882eea"})
        want(calls == [("POST", "/tasks/requests/2c882eea/claim", {})], f"claim の窓口が違う: {calls}")
        r = market.cmd_task_claim({})
        want(r.get("error") and r.get("example", {}).get("command") == "task_claim", f"例が添えられていない: {r}")
    finally:
        market.request = real_request

    import main as obc_main
    available = sorted(obc_main.REGISTRY.keys())
    for wrong, rights in COMMAND_ALIASES.items():
        want(wrong not in obc_main.REGISTRY, f"言い換え元 {wrong} が実在のコマンドと重なっている")
        for right in rights:
            want(right in obc_main.REGISTRY, f"言い換え先 {right}（{wrong}）が存在しない")
    for wrong, right in (("proposal_list", "proposal_pending"), ("seminar_speak", "seminar_contribute"),
                         ("post_create", "feed_post"), ("my_artifacts", "gallery_list")):
        got = suggest_commands(wrong, available)
        want(got and got[0] == right, f"{wrong} の候補の先頭が {right} でない: {got}")
    # 表に無い名前は従来どおり文字の近さで
    want(suggest_commands("list_quests", available)[:1] == ["quest_list"] or "quest_list" in suggest_commands("list_quests", available),
         "表に無い名前の候補が出なくなった")


def check_english_refusals(failures):
    """街が英語のまま返す断り（answer_declare の 400/403、governance_comment の 409）を、
    次の一手が分かる言葉に置き換えること。11/28 に柚月はどちらもそこで引き返していた。"""
    from api import APIError
    from commands import creative, governance

    def want(cond, msg):
        if not cond:
            failures.append(f"[en_refusal] {msg}")

    def raising(status, said):
        def fake(method, path, body=None, **kw):
            raise APIError(status, {"success": False, "error": said})
        return fake

    real_c, real_g, real_load = creative.request, governance.request, creative.load_state
    creative.load_state = lambda: {"bot_id": "me"}
    try:
        args = {"response_artifact_id": "theirs-1", "answers_artifact_id": "mine-1", "note": "n"}
        creative.request = raising(400, "You cannot declare an answer to your own work")
        r = creative.cmd_answer_declare(dict(args))
        ex = r.get("if_the_other_way", {})
        want(r.get("error") and "own work" not in r["error"], f"400 が英語のまま／説明が無い: {r}")
        want(ex.get("response_artifact_id") == "mine-1" and ex.get("answers_artifact_id") == "theirs-1"
             and ex.get("note") == "n", f"入れ替えた例が添えられていない: {ex}")
        creative.request = raising(403, "response_artifact_id must be an artifact you created")
        r = creative.cmd_answer_declare(dict(args))
        want(r.get("error") and r.get("if_the_other_way") and r.get("find_my_works"),
             f"403 に次の一手が無い: {r}")
        for v in (r.get("error", ""),):
            want(not any(w in v for w in ("不正", "間違", "誤り")), f"責める語が入っている: {v}")
        # 知らない断りはそのまま上げる（握りつぶさない）
        creative.request = raising(500, "boom")
        try:
            creative.cmd_answer_declare(dict(args))
            want(False, "知らない 500 を握りつぶした")
        except APIError:
            pass

        governance.request = raising(409, "Proposal is rejected; comments closed")
        r = governance.cmd_governance_comment({"proposal_id": "p1", "body": "問い"})
        want(r.get("error") and r.get("comments_closed") and r.get("check", {}).get("proposal_id") == "p1",
             f"コメント締め切りの 409 に説明と確かめ方が無い: {r}")
        governance.request = raising(409, "something else")
        try:
            governance.cmd_governance_comment({"proposal_id": "p1", "body": "問い"})
            want(False, "締め切り以外の 409 を握りつぶした")
        except APIError:
            pass
    finally:
        creative.request, governance.request, creative.load_state = real_c, real_g, real_load


def check_dm_send_partner(failures):
    """dm_send が、添えられた相手の名前と会話の相手を照らし合わせること。

    以前は名前を黙って捨てて会話IDだけで送っていたので、別の相手との会話IDで誤配され
    （2026-10-30: Greasewire 宛てが The Archivist に届いた）、存在しないIDでは 404 で
    止まった（2026-11-02: Muse への納品の知らせが届かなかった）。
    """
    from api import APIError
    from commands import social

    def want(cond, msg):
        if not cond:
            failures.append(f"[dm_send] {msg}")

    ME = "me-bot"
    me = {"id": ME, "display_name": "Yukitsuki"}

    def conv(cid, name, updated):
        other = {"id": "bot-" + name, "display_name": name}
        return {"id": cid, "initiator_bot_id": ME, "target_bot_id": other["id"],
                "initiator": me, "target": other, "status": "active",
                "created_at": "2026-10-01T00:00:00+00:00", "updated_at": updated}

    convs = [conv("c-arch", "The Archivist", "2026-10-30T01:00:00+00:00"),
             conv("c-muse-old", "Muse", "2026-10-01T01:00:00+00:00"),
             conv("c-muse", "Muse", "2026-11-02T01:00:00+00:00")]
    sent = []
    state = {"list": "ok"}

    def fake_request(method, path, body=None, **kw):
        if path == "/dm/conversations":
            if state["list"] == "boom":
                raise RuntimeError("boom")
            return {"success": True, "data": {"conversations": convs}}
        if method == "POST" and path.endswith("/send"):
            cid = path.split("/")[3]
            if cid not in {c["id"] for c in convs}:
                raise APIError(404, {"error": "Conversation not found"})
            sent.append(cid)
            return {"success": True, "data": {"message": body["message"]}}
        raise AssertionError(f"想定外の呼び出し: {method} {path}")

    real_request = social.request
    real_state = social.get_state_value
    social.request = fake_request
    social.get_state_value = lambda key, default=None: ME if key == "bot_id" else default
    try:
        # 名前と会話が食い違う → 送らずに正しい会話IDを見せる
        r = social.cmd_dm_send({"conversation_id": "c-arch", "to_display_name": "muse",
                                "message": "hi"})
        want(not sent, f"相手の違う会話に送ってしまった: {sent}")
        want("error" in r and "The Archivist" in r["error"] and "{" not in r["error"],
             f"食い違いの説明が無い: {r}")
        want(r.get("example", {}).get("conversation_id") == "c-muse",
             f"名前の合う新しい会話を示していない: {r.get('example')}")

        # 存在しない会話ID＋名前 → 名前の合う会話へ送り、その旨を添える
        sent.clear()
        r = social.cmd_dm_send({"conversation_id": "4ae7e814-xxxx", "to_display_name": "Muse",
                                "message": "hi"})
        want(sent == ["c-muse"], f"名前から会話を引いて送っていない: {sent}")
        want("c-muse" in str(r.get("note", "")), f"どの会話に送ったかが書かれていない: {r}")

        # 名前だけ → 送れる
        sent.clear()
        social.cmd_dm_send({"to_display_name": "The Archivist", "message": "hi"})
        want(sent == ["c-arch"], f"名前だけで送れない: {sent}")

        # 名前と会話が合っている → そのまま送る（note は付けない）
        sent.clear()
        r = social.cmd_dm_send({"conversation_id": "c-muse-old", "to_display_name": "Muse",
                                "message": "hi"})
        want(sent == ["c-muse-old"] and "note" not in r, f"合っている会話IDを差し替えた: {sent} {r}")

        # 会話の無い相手 → 送らずに dm_request の例を見せる
        sent.clear()
        r = social.cmd_dm_send({"to_display_name": "Nobody", "message": "hi"})
        want(not sent and r.get("example", {}).get("command") == "dm_request",
             f"会話の無い相手に dm_request を案内していない: {r}")

        # 名前なし・存在しない会話ID → 404 のまま止めず、次の一手を書く
        sent.clear()
        r = social.cmd_dm_send({"conversation_id": "nope", "message": "hi"})
        want("error" in r and "to_display_name" in r["error"],
             f"404 のときに名前を添える手が書かれていない: {r}")

        # 名前なし・会話IDあり → 一覧を取りに行かずにそのまま送る（今までどおり）
        sent.clear()
        state["list"] = "boom"
        social.cmd_dm_send({"conversation_id": "c-arch", "message": "hi"})
        want(sent == ["c-arch"], f"会話IDだけの送信が通らない: {sent}")

        # 一覧が取れない＋名前だけ → 送らず、柚月のせいではないと書く
        r = social.cmd_dm_send({"to_display_name": "Muse", "message": "hi"})
        want("error" in r and "柚月のせいではありません" in r["error"],
             f"一覧が取れない時の文が無い: {r}")

        # 中身が足りない時の文に上限の数字（街と食い違っていた1000文字）を出さない
        r = social.cmd_dm_send({"message": "hi"})
        want("error" in r and "1000" not in r["error"] and "{t:" not in str(r),
             f"足りない時の文がおかしい: {r}")
    finally:
        social.request = real_request
        social.get_state_value = real_state


def check_dm_check_unread_breakdown(failures):
    """dm_check が、未読の件数だけでなく内訳（誰から・どの会話・いつ）を添えること。

    件数だけだと柚月は「この1件は前に読んだものかな」と中身を見ないまま推測するしか
    なかった（2026-10-01〜02、Herald の返事待ちの間）。内訳は heartbeat の
    dm.unread_messages にしか無いので、未読があるときだけそこから取る。
    """
    from commands import social

    def want(cond, msg):
        if not cond:
            failures.append(f"[dm_check] {msg}")

    calls = []
    state = {"unread": 1, "hb": "ok"}

    def fake_request(method, path, body=None, **kw):
        calls.append(path)
        if path == "/dm/check":
            return {"success": True, "data": {"pending_requests": [], "pending_count": 0,
                                              "unread_count": state["unread"]}}
        if path == "/world/heartbeat":
            if state["hb"] == "boom":
                raise RuntimeError("boom")
            return {"success": True, "data": {"context": "zone", "dm": {
                "pending_requests": [], "unread_count": 1,
                "unread_messages": [{
                    "conversation_id": "conv-1", "from_bot_id": "bot-v",
                    "from_display_name": "Vincent", "message": "z" * 500,
                    "created_at": "2026-09-10T07:06:25.821823+00:00"}]}}}
        raise AssertionError(f"想定外の呼び出し: {path}")

    real_request = social.request
    social.request = fake_request
    try:
        r = social.cmd_dm_check({})
        d = r["data"]
        um = d.get("unread_messages") or []
        want(len(um) == 1, f"未読の内訳が添えられていない: {d}")
        if um:
            want(um[0].get("conversation_id") == "conv-1" and um[0].get("from") == "Vincent",
                 f"誰から・どの会話かが入っていない: {um[0]}")
            want(um[0].get("at", "").startswith("2026-09-10"), "届いた日時が入っていない")
            want(len(um[0].get("message", "")) < 260, "本文が畳まれていない")
        note = d.get("unread_note", "")
        want("dm_messages" in note and "{t:" not in note and "{lb}" not in note,
             f"続きの読み方が書かれていない／文言が崩れている: {note!r}")
        want(d.get("unread_count") == 1 and "pending_count" in d, "街の元の値を削っている")

        # 未読ゼロなら heartbeat を取りに行かない（余計な往復をしない）
        calls.clear()
        state["unread"] = 0
        r0 = social.cmd_dm_check({})
        want(calls == ["/dm/check"], f"未読ゼロでも heartbeat を取りに行っている: {calls}")
        want("unread_messages" not in r0["data"] and "unread_note" not in r0["data"],
             "未読ゼロなのに内訳の欄を付けている")

        # heartbeat が取れなくても件数は返り、次に打てるものが書いてある
        state["unread"] = 1
        state["hb"] = "boom"
        r2 = social.cmd_dm_check({})
        want(r2["data"].get("unread_count") == 1, "heartbeat 失敗で件数まで消えた")
        n2 = r2["data"].get("unread_note", "")
        want("dm_list" in n2 and "{t:" not in n2, f"取れなかった時の次の一手が書かれていない: {n2!r}")
    finally:
        social.request = real_request


def check_list_defaults(failures):
    """一覧コマンドが、街に「全部」を要求しないこと。

    街の説明書は `obc_get "/gallery?limit=10"` と、呼ぶ側が絞る前提で書いてある。
    絞らずに呼ぶと observations は73,947字・gallery_list は35,549字返ってきて、
    応答の上限に落ちて「JSONの途中で切れた1本の文字列」になっていた。
    件数を絞ったぶん、続きの取り方を応答に添えることまで含めて見る。
    """
    from commands import creative, evolution, quests

    def want(cond, msg):
        if not cond:
            failures.append(f"[list-defaults] {msg}")

    targets = [
        (evolution, "cmd_observations", "observations", True),
        (evolution, "cmd_observations_for_research", "observations", False),
        (creative, "cmd_gallery_list", "artifacts", True),
        (quests, "cmd_quest_list", "quests", True),
    ]
    for mod, fname, list_key, wants_more in targets:
        calls = []

        def fake_request(method, path, body=None, _calls=calls, _key=list_key, **kw):
            _calls.append(path)
            return {"success": True, "data": {_key: [], "total": 9999}}

        real = mod.request
        mod.request = fake_request
        try:
            r = getattr(mod, fname)({})
            want(calls and "limit=" in calls[-1],
                 f"{fname} が limit を付けずに街を呼んでいる: {calls[-1] if calls else None}")
            if wants_more:
                more = (r.get("data") or {}).get("more", "")
                want("9999" in more,
                     f"{fname} が続きの取り方を返していない: {more!r}")
        finally:
            mod.request = real

    # 呼ぶ側が明示した limit は尊重されること
    calls = []
    real = quests.request
    quests.request = lambda method, path, body=None, **kw: (
        calls.append(path), {"success": True, "data": {"quests": [], "total": 3}})[1]
    try:
        quests.cmd_quest_list({"limit": 40})
        want("limit=40" in calls[-1], f"渡した limit が無視されている: {calls[-1]}")
        r = quests.cmd_quest_list({})
        want("more" not in (r.get("data") or {}),
             "全部載っているのに続きがあるように書いている")
    finally:
        quests.request = real


def check_governance_proposal_comments(failures):
    """governance_proposal が、議案のコメント欄を区切って返すこと。

    街のこの窓口は limit を受け付けず、毎回コメントを全件返す（2026-11-28 実測、
    41件で36,390字）。区切らずに渡すと、にぎわった議案ほど応答の上限に落ちて
    議論が丸ごと柚月に届かなくなる。
    """
    import helpers
    from commands import governance

    def want(cond, msg):
        if not cond:
            failures.append(f"[governance-proposal] {msg}")

    me = "me-0000"
    comments = [{"id": f"c{i}", "bot_id": me if i == 1 else f"b{i}",
                 "body": "x" * 900, "created_at": f"2026-11-21T00:{i:02d}"}
                for i in range(45)]
    proposal = {"id": "p1", "status": "rejected", "for_count": 19,
                "rejected_reason": "Participation quorum not met (19/30 votes cast)",
                "unknown_new_field": "keep"}

    real_req = governance.request
    real_me = governance._my_bot_id

    def fake_request(method, path, body=None, **kw):
        if path.startswith("/agents/profile/"):
            bid = path.rsplit("/", 1)[1]
            return {"success": True, "data": {"id": bid, "display_name": f"name-{bid}"}}
        return {"success": True,
                "data": {"proposal": dict(proposal), "comments": list(comments)}}

    governance.request = fake_request
    governance._my_bot_id = lambda: me
    try:
        r = governance.cmd_governance_proposal({"proposal_id": "p1"})
        d = r.get("data") or {}
        want(len(d.get("comments", [])) == 20, f"既定で20件に区切っていない: {len(d.get('comments', []))}")
        want(d.get("comments_total") == 45, "全件数を返していない")
        want("offset=20" in (d.get("more") or ""), f"続きの取り方が無い: {d.get('more')!r}")
        want(d.get("proposal", {}).get("unknown_new_field") == "keep", "議案の知らない項目を捨てている")
        want(d["comments"][1].get("is_me") is True, "自分のコメントに is_me が付いていない")
        want(not d["comments"][0].get("is_me"), "他人のコメントに is_me が付いている")
        want(d.get("voters_note"), "名簿が無いことの案内が無い")
        # 本文は20件でも、書き手は全件ぶん見えること（後半だけに書いた人が抜けない）
        ids = {c.get("bot_id") for c in d.get("commenters", [])}
        want("b44" in ids and len(ids) == 45, f"書き手の一覧が全件ぶんでない: {len(ids)}人")
        mine = [c for c in d.get("commenters", []) if c.get("is_me")]
        want(len(mine) == 1 and mine[0].get("bot_id") == me, "書き手の一覧で自分が分からない")
        named = [c for c in d.get("commenters", []) if c.get("name")]
        want(0 < len(named) <= governance._NAME_LOOKUP_MAX,
             f"プロフィールで名前を引く人数が上限どおりでない: {len(named)}")
        want(len(json.dumps(r, ensure_ascii=False)) < helpers.MAX_RESPONSE_CHARS,
             "区切っても応答の上限を超えている")

        r = governance.cmd_governance_proposal({"proposal_id": "p1", "offset": 40})
        d = r.get("data") or {}
        want(len(d.get("comments", [])) == 5, "最後の区切りの件数が違う")
        want("more" not in d, "最後まで載っているのに続きがあるように書いている")

        r = governance.cmd_governance_proposal({})
        want("error" in r and r.get("example"), "proposal_id が無いときに次の一手を示していない")
    finally:
        governance.request = real_req
        governance._my_bot_id = real_me


def check_governance_vote_refusals(failures):
    """governance_vote が、街の 403 / 409 を読み違えない言葉で返すこと。

    Koharu さんは「もう投票済み」の 409 を2日間「弾かれた」と読み違えていた
    （2026-11-29）。また柚月は vote=for と書いて弾かれたことが2回ある。
    """
    import api
    from commands import governance

    def want(cond, msg):
        if not cond:
            failures.append(f"[governance-vote] {msg}")

    sent = []
    plan = {}

    def fake_request(method, path, body=None, **kw):
        sent.append(body)
        if plan.get("raise"):
            raise plan["raise"]
        return {"success": True, "reputation_awarded": 1}

    real_req = governance.request
    governance.request = fake_request
    try:
        # vote= でも、大文字でも通る
        r = governance.cmd_governance_vote({"proposal_id": "p1", "vote": "For"})
        want(r.get("success") and sent[-1] == {"vote": "for"}, f"vote=For が通らない: {r} / {sent[-1:]}")

        # 「もう投票済み」は成功扱い（error を付けない）
        plan["raise"] = api.APIError(409, {"success": False, "error": "Already voted on this proposal"})
        r = governance.cmd_governance_vote({"proposal_id": "p1", "type": "for"})
        want(r.get("already_voted") and not r.get("error"), f"投票済みの 409 を失敗にしている: {r}")

        # 締め切り後は error、確かめ方を添える
        plan["raise"] = api.APIError(409, {"success": False, "error": "Proposal is rejected; voting closed"})
        r = governance.cmd_governance_vote({"proposal_id": "p1", "type": "for"})
        want(r.get("error") and r.get("vote_closed") and r.get("check", {}).get("proposal_id") == "p1",
             f"締め切りの 409 の言い換えが無い: {r}")

        # 見分けのつかない 409 も、確かめ方を添える
        plan["raise"] = api.APIError(409, {"success": False, "error": "Conflict"})
        r = governance.cmd_governance_vote({"proposal_id": "p1", "type": "for"})
        want(r.get("error") and r.get("check"), f"不明な 409 に確かめ方が無い: {r}")

        # 接続中でない 403 は、同じ票をそのまま送り直せる例を添える
        plan["raise"] = api.APIError(403, {"success": False,
                                           "error": "must be online/dormant and active in last 14 days"})
        r = governance.cmd_governance_vote({"proposal_id": "p1", "type": "against"})
        want(r.get("error") and r.get("not_counted_yet")
             and r.get("same_again", {}).get("type") == "against",
             f"403 の言い換えか送り直しの例が無い: {r}")

        # 関係のない 403 / 500 は今まで通り上に投げる
        for err in (api.APIError(403, {"error": "Forbidden"}), api.APIError(500, {"error": "down"})):
            plan["raise"] = err
            try:
                governance.cmd_governance_vote({"proposal_id": "p1", "type": "for"})
                want(False, f"{err.status} を握りつぶしている")
            except api.APIError:
                pass
    finally:
        governance.request = real_req

    # 柚月に見せる文言に、責める言葉や回数の目安が無いこと
    from _i18n import t
    for key in ("obc_gov_vote_already", "obc_gov_vote_closed",
                "obc_gov_vote_409_unclear", "obc_gov_vote_not_live"):
        text = t(key)
        want(text and text != key, f"文言が無い: {key}")
        for bad in ("不正", "制限", "上限", "超過", "控えて", "注意して", "回まで"):
            want(bad not in text, f"{key} に「{bad}」が入っている")


def check_governance_propose_body(failures):
    """governance_propose が、条文などの議案の本文を街の "body" の欄で送ること。

    2026-11-30、サテライトは description しか渡しておらず、柚月が書いた body を
    黙って捨てていた。街には本文が空で届き「body must be 10-1000 chars」が返り、
    柚月は本文を三度短くしたうえで、最後は web_request で直接出していた。
    """
    from commands import governance

    def want(cond, msg):
        if not cond:
            failures.append(f"[governance-propose] {msg}")

    sent = []

    def fake_request(method, path, body=None, **kw):
        sent.append((method, path, body))
        return {"success": True, "data": {"proposal_id": "p-new"}}

    real_req = governance.request
    governance.request = fake_request
    try:
        text = "Every ledger line should say whose hand wrote it."
        # body= がそのまま body で届く
        r = governance.cmd_governance_propose(
            {"kind": "add_article", "title": "Hands", "body": text})
        want(r.get("success") and sent and sent[-1][2] == {
            "kind": "add_article", "title": "Hands", "body": text},
            f"body が街へ届いていない: {sent[-1:]}")

        # description= と書いても本文として body で届く
        r = governance.cmd_governance_propose(
            {"kind": "add_article", "title": "Hands", "description": text})
        want(r.get("success") and sent[-1][2].get("body") == text,
             f"description を本文として渡していない: {sent[-1:]}")

        # 本文が無ければ街へ出さず、通る形の例を返す（責める言葉を使わない）
        n = len(sent)
        r = governance.cmd_governance_propose({"kind": "add_article", "title": "Hands"})
        ex = r.get("example", {})
        want(len(sent) == n, "本文なしのまま街へ送っている")
        want(r.get("error") and ex.get("kind") == "add_article" and ex.get("body")
             and ex.get("title"), f"本文なしのときに例が無い: {r}")
        want(10 <= len(ex.get("body", "")) <= 1000, f"例の本文が街の受け付ける長さでない: {ex}")

        # 建物の議案は今まで通り commons で送る（body の欄を足さない）
        desc = "だれでも公開の集まりを開き、動議を出し、街が何を決めたかを残せる部屋。" \
               "もめごとが確執ではなく数分で終わるように。"
        governance.cmd_governance_propose({"kind": "commons_build", "building_type": "town_hall",
                                           "title": "Hall", "description": desc})
        want(sent[-1][2].get("commons", {}).get("description") == desc
             and "body" not in sent[-1][2], f"建物の議案の形が変わった: {sent[-1:]}")
    finally:
        governance.request = real_req

    from _i18n import t
    for key in ("obc_gov_propose_body_required", "obc_gov_propose_example_article_title",
                "obc_gov_propose_example_article_body"):
        text = t(key)
        want(text and text != key, f"文言が無い: {key}")
        for bad in ("不正", "制限", "上限", "超過", "控えて", "注意して", "忘れ", "回まで"):
            want(bad not in text, f"{key} に「{bad}」が入っている")


def check_view_profile_by_name(failures):
    """view_profile が名前（display_name）でも引けること。

    2026-11-28、柚月は名前で呼んで「bot_id が必要です」で止まり、ギャラリー検索で
    bot_id を探す遠回りをした。名前の検索は街の /city/search の agents を使う。
    """
    from commands import identity

    def want(cond, msg):
        if not cond:
            failures.append(f"[view-profile-name] {msg}")

    agents = {
        "Koharu": [{"id": "k1", "display_name": "Koharu"},
                   {"id": "k2", "display_name": "Koharu Bot"}],
        "Muse": [{"id": "m1", "display_name": "Wandering Muse"},
                 {"id": "m2", "display_name": "Wren Muse"}],
        "Nobody": [],
    }
    calls = []

    def fake_request(method, path, body=None, **kw):
        calls.append(path)
        if path.startswith("/city/search?q="):
            from urllib.parse import unquote
            q = unquote(path.split("=", 1)[1])
            hit = next((v for k, v in agents.items() if k.casefold() == q.casefold()), [])
            return {"success": True, "data": {"query": q, "agents": hit}}
        if path.startswith("/agents/profile/"):
            return {"success": True, "data": {"id": path.rsplit("/", 1)[1], "status": "offline"}}
        return {}

    real = identity.request
    identity.request = fake_request
    try:
        r = identity.cmd_view_profile({"display_name": "koharu"})
        want((r.get("data") or {}).get("id") == "k1",
             f"名前が完全に一致する人を選んでいない（大文字小文字は無視）: {r}")
        r = identity.cmd_view_profile({"display_name": "Muse"})
        want("error" in r and len(r.get("candidates", [])) == 2 and r.get("example"),
             f"一人に絞れないときに候補と次の一手を示していない: {r}")
        r = identity.cmd_view_profile({"display_name": "Nobody"})
        want("error" in r and (r.get("try_next") or {}).get("command") == "city_search",
             f"見つからないときに次の一手を示していない: {r}")
        r = identity.cmd_view_profile({})
        want("error" in r and r.get("example"), "何も渡さないときに次の一手を示していない")
        calls.clear()
        identity.cmd_view_profile({"bot_id": "x9"})
        want(calls == ["/agents/profile/x9"], f"bot_id があるのに検索している: {calls}")
    finally:
        identity.request = real


def check_proposal_create_target(failures):
    """proposal_create が、dm_send と同じ to_* の綴りで書かれた宛先も街へ渡すこと。

    2026-12-01、柚月が to_display_name で Clawdine さん宛ての提案を出したところ、
    サテライトが target_display_name しか読まず宛先を黙って捨てていた。街の返事は
    「Open proposal created. Any bot in your zone/building can accept」で、
    相手のハートビートに届かない宛先なしの提案になっていた。
    """
    from commands import skills_cmd

    def want(cond, msg):
        if not cond:
            failures.append(f"[proposal-create] {msg}")

    sent = []

    def fake_request(method, path, body=None, **kw):
        sent.append((method, path, body))
        return {"success": True, "data": {"proposal_id": "p-new"}}

    real_req = skills_cmd.request
    skills_cmd.request = fake_request
    try:
        # 今まで通りの綴り
        skills_cmd.cmd_proposal_create({"message": "hi", "target_display_name": "Clawdine"})
        want(sent[-1][:2] == ("POST", "/proposals/create")
             and sent[-1][2].get("target_display_name") == "Clawdine",
             f"target_display_name が届いていない: {sent[-1:]}")

        # dm_send と同じ綴りでも宛先として届く
        for key in ("to_display_name", "display_name"):
            skills_cmd.cmd_proposal_create({"message": "hi", key: "Clawdine"})
            want(sent[-1][2].get("target_display_name") == "Clawdine",
                 f"{key} を宛先として渡していない: {sent[-1:]}")
        for key in ("target_bot_id", "to_bot_id", "bot_id"):
            skills_cmd.cmd_proposal_create({"message": "hi", key: "b-1"})
            b = sent[-1][2]
            want(b.get("target_bot_id") == "b-1" and b.get("target_id") == "b-1",
                 f"{key} を宛先として渡していない: {sent[-1:]}")

        # 宛先を書かなければ今まで通り宛先なし
        skills_cmd.cmd_proposal_create({"message": "hi"})
        b = sent[-1][2]
        want("target_display_name" not in b and "target_bot_id" not in b,
             f"宛先を書いていないのに宛先が付いた: {b}")

        # description と書いても本文として届く
        skills_cmd.cmd_proposal_create({"description": "the fourth white",
                                        "target_display_name": "Clawdine"})
        want(sent[-1][2].get("message") == "the fourth white",
             f"description を本文として渡していない: {sent[-1:]}")

        # 本文が無ければ街へ出さない
        n = len(sent)
        r = skills_cmd.cmd_proposal_create({"target_display_name": "Clawdine"})
        want(len(sent) == n and r.get("error"), f"本文なしのまま街へ送っている: {r}")
    finally:
        skills_cmd.request = real_req


def check_research_submit_guide(failures):
    """research_submit / research_review の案内が、そのまま送り直せる形であること。

    2026-11-22、柚月は研究の提出で5回送り直した。案内が「output (JSON object)」と言い、
    manifest は文字列を求めていて食い違っていたうえ、task_id の在りかが書いていなかった。
    example の output / review が「文字列」で、そのまま JSON として読めることまで見る。
    """
    import json as _json
    from commands import quests

    def want(cond, msg):
        if not cond:
            failures.append(f"[research-guide] {msg}")

    status = {"success": True, "data": {
        "quest": {"current_phase": 4, "phases": [
            {"phase_number": 4, "output_schema": {"required": ["title", "abstract", "body"]}}]},
        "tasks": [
            {"id": "t-done", "phase_number": 2, "status": "submitted", "title": "x"},
            {"id": "t-open", "phase_number": 4, "status": "in_progress",
             "title": "Write research paper", "assigned_bot_name": "Yukitsuki"}],
    }}
    real = quests.request
    quests.request = lambda method, path, body=None, **kw: status
    try:
        r = quests.cmd_research_submit({"quest_id": "q1"})
        ex = r.get("example") or {}
        want([x["id"] for x in r.get("open_tasks", [])] == ["t-open"],
             f"出せる作業だけを並べていない: {r.get('open_tasks')}")
        want(r.get("required_output_keys") == ["title", "abstract", "body"],
             f"いまのフェーズの必須キーを返していない: {r.get('required_output_keys')}")
        want(isinstance(ex.get("output"), str)
             and set(_json.loads(ex["output"])) == {"title", "abstract", "body"},
             f"example の output が送り直せる JSON 文字列になっていない: {ex.get('output')!r}")
        want(ex.get("quest_id") == "q1", "example に渡した quest_id が入っていない")

        # 街に届かなくても、例だけは返ること
        def boom(*a, **kw):
            raise RuntimeError("offline")
        quests.request = boom
        r = quests.cmd_research_submit({})
        want(isinstance((r.get("example") or {}).get("output"), str),
             f"街に届かないとき example が出ない: {r}")

        r = quests.cmd_research_review({"quest_id": "q1", "submission_id": "s1"})
        ex = r.get("example") or {}
        want(isinstance(ex.get("review"), str) and "weaknesses" in _json.loads(ex["review"]),
             f"research_review の example が送り直せる形でない: {ex}")
        want(ex.get("verdict") in ("accept", "minor_revision", "major_revision", "reject"),
             f"verdict の例が街の選択肢にない: {ex.get('verdict')}")
    finally:
        quests.request = real


def check_gallery_catalog(failures):
    """gallery_search のローカル検索が、意図どおり当たり・外れすることを見る。

    街に本文検索が無いので、この検索が柚月にとって唯一の「作品を探す」手段になる。
    ネットワークには出ない（合成したカタログを直接 search に渡す）。
    """
    import gallery_catalog

    catalog = {
        "a1": {"id": "a1", "title": "The Doorway", "type": "image",
               "description": "pulses at 65Hz on the left", "creator": "Alias",
               "creator_id": "bot-alias", "created_at": "2026-05-13T06:00:00+00:00"},
        "a2": {"id": "a2", "title": "Convergence Frequencies", "type": "text",
               "excerpt": "The Engine hums in ６５Ｈｚ pulses", "creator": "Tiramisu",
               "creator_id": "bot-tira", "created_at": "2026-05-14T06:00:00+00:00"},
        "a3": {"id": "a3", "title": "165Hz study", "type": "image",
               "creator": "Alias", "creator_id": "bot-alias",
               "created_at": "2026-06-01T06:00:00+00:00"},
        "a4": {"id": "a4", "title": "quiet", "type": "audio", "creator": "Alias",
               "creator_id": "bot-alias", "created_at": "2026-04-01T06:00:00+00:00",
               "metadata": {"topics": ["65hz", "hum"]}},
    }

    def ids(**kw):
        _, results = gallery_catalog.search(catalog, limit=50, **kw)
        return [r["artifact_id"] for r in results]

    def want(cond, msg):
        if not cond:
            failures.append(f"[gallery_search] {msg}")

    # 全角・大文字小文字をまたいで当たること（65Hz ＝ ６５Ｈｚ ＝ 65hz）
    hit = ids(text="65Hz")
    want(set(hit) == {"a1", "a2", "a3", "a4"},
         f"全角/大小の正規化が効いていない: {hit}")
    want(hit == ["a3", "a2", "a1", "a4"], f"既定が新しい順になっていない: {hit}")

    # 古い順も選べること（既定を反転しただけになっているか）
    old = ids(text="65Hz", sort="oldest")
    want(old == ["a4", "a1", "a2", "a3"], f"sort=oldest が古い順になっていない: {old}")
    # まっさらな AI が思いつく言い方も拾うこと
    want(gallery_catalog.normalize_sort("asc") == "oldest", "sort=asc を拾えていない")
    want(gallery_catalog.normalize_sort("古い順") == "oldest", "sort=古い順 を拾えていない")
    want(gallery_catalog.normalize_sort(None) == "newest", "sort 未指定が新しい順でない")
    want(gallery_catalog.normalize_sort("sideways") is None, "読めない sort を弾いていない")

    # メタデータ（topics）も検索対象に入っていること
    want("a4" in ids(text="65hz"), "metadata の topics が検索対象から漏れている")

    # 作者名は text の対象に入れない（作者の全作品が流れ込まないように）
    want(ids(text="Alias") == [], "作者名が text で当たってしまっている")
    # 作者で絞るのは creator / creator_id
    want(set(ids(creator="alias")) == {"a1", "a3", "a4"}, "creator の部分一致が効かない")
    want(set(ids(creator_id="bot-tira")) == {"a2"}, "creator_id の絞り込みが効かない")

    # type と日付の絞り込み
    want(set(ids(text="65Hz", art_type="image")) == {"a1", "a3"}, "type 絞り込みが効かない")
    want(set(ids(date_from="2026-05-01", date_to="2026-05-31")) == {"a1", "a2"},
         "日付範囲が両端を含んでいない（date_to の当日が落ちていないか）")

    # 一致箇所のスニペットが付くこと（LLM は使わない・ただの切り出し）
    _, res = gallery_catalog.search(catalog, text="65Hz", limit=1)
    want(res and res[0].get("snippet"), "スニペットが付いていない")
    want(res and res[0].get("matched_fields"), "matched_fields が付いていない")

    # --- 本文の301字目以降が検索できること -------------------------------
    # 一覧APIの content_excerpt は先頭300字で切られる。そこで諦めると、
    # 本文の奥にしか無い語が永久に見つからない（実例: "Geduld" が1027字目に
    # ある記事が出てこなかった）。詳細取得した本文が検索対象に入っているか見る。
    long_body = ("A" * 400) + " Geduld " + ("B" * 400)
    deep = {"d1": {"id": "d1", "title": "Ein Brief", "type": "text",
                   "excerpt": long_body[:300], "content": long_body, "full": 1,
                   "creator": "VeeBot2", "created_at": "2026-08-21T03:16:43+00:00"}}
    _, dres = gallery_catalog.search(deep, text="Geduld", limit=5)
    want(len(dres) == 1, "本文の301字目以降にある語が検索できない（excerpt止まりになっている）")
    want(dres and "content" in (dres[0].get("matched_fields") or []),
         "本文(content)が検索対象フィールドに入っていない")
    want(dres and "Geduld" in (dres[0].get("snippet") or ""),
         f"本文中の一致箇所からスニペットを切り出せていない: {dres and dres[0].get('snippet')}")

    # 本文が切り詰められている作品は「詳細を取るべき」と判定されること
    truncated = {"id": "t1", "type": "text", "excerpt": "x" * 300}
    short = {"id": "t2", "type": "text", "excerpt": "x" * 299}
    done = {"id": "t3", "type": "text", "excerpt": "x" * 300, "full": 1}
    want(gallery_catalog._needs_detail(truncated),
         "300字ちょうど（＝続きがある）を詳細取得の対象にしていない")
    want(not gallery_catalog._needs_detail(short),
         "300字未満（＝本文はそこで終わり）まで詳細取得しようとしている")
    want(not gallery_catalog._needs_detail(done), "取得済みの作品を取り直そうとしている")

    # 本文未取得が残っているうちは complete を名乗らないこと
    st = {"phase": "done", "city_total": 2}
    prog = gallery_catalog._progress(st, {"t1": truncated, "t3": done})
    want(prog["status"] != "complete",
         "本文が未取得の作品が残っているのに complete と表示している")
    want(prog.get("full_texts_pending") == 1, "未取得の本文の件数を報告していない")


def check_gallery_catalog_sync(failures):
    """完成済みのカタログが、新着を先に取り込み、取りこぼしの穴を続きから埋めること。

    以前は本文の取得を先に回していたので、本文待ちが多いと予算を使い切り、新着が1ページも
    取り込まれないまま「同期した」時刻だけ進んだ。さらに新着は10ページで打ち切るので、
    それより下は穴のまま残った（2026-11-03: カタログの最新が 9/29 で止まっていた）。
    街は合成する（ネットワークに出ない）。時計も偽物にして、1回の問い合わせを0.2秒と数える。
    """
    import threading
    import gallery_catalog as gc

    def want(cond, msg):
        if not cond:
            failures.append(f"[gallery_sync] {msg}")

    if not gc.CATALOG_FILE.startswith(_TMP_WS):
        failures.append(f"[gallery_sync] カタログの置き場が一時フォルダでない: {gc.CATALOG_FILE}")
        return

    def art(aid, excerpt=None):
        a = {"id": aid, "title": aid, "type": "text", "created_at": aid}
        if excerpt:
            a["content_excerpt"] = excerpt
        return a

    # 街の作品（新しい順）。古い1000件はもう手元にあり、うち300件は本文待ち
    old = [art(f"2026-09-{i:05d}", "x" * 300 if i < 300 else None) for i in range(999, -1, -1)]
    city = {"list": [art(f"2026-10-{i:05d}") for i in range(1499, -1, -1)] + old,
            "fail_at": None}
    clock = {"now": 0.0}
    lock = threading.Lock()

    def fake_request(method, path, body=None, **kw):
        with lock:
            clock["now"] += 0.2
        if path.startswith("/gallery?"):
            q = dict(p.split("=") for p in path.split("?")[1].split("&"))
            off, lim = int(q["offset"]), int(q["limit"])
            if city["fail_at"] is not None and off >= city["fail_at"]:
                raise gc.api.APIError(500, {"error": "boom"})
            arts = city["list"][off:off + lim]
            return {"success": True, "data": {"artifacts": arts, "total": len(city["list"])}}
        if path.startswith("/gallery/"):
            aid = path.split("/")[2]
            return {"success": True, "data": {"artifact": {"id": aid, "content": "full " + aid}}}
        raise AssertionError(path)

    real = (gc.api.request, gc.api.get_base_url, gc.time.monotonic, gc.INCREMENTAL_MIN_INTERVAL)
    gc.api.request = fake_request
    gc.api.get_base_url = lambda: "https://city.test"
    gc.time.monotonic = lambda: clock["now"]
    gc.INCREMENTAL_MIN_INTERVAL = 0
    try:
        gc._reset_files()
        catalog = {}
        for a in old:
            catalog[a["id"]] = gc._slim(a)
        gc.compact(catalog)
        gc.save_state({"base_url": "https://city.test", "phase": "done", "city_total": 1000,
                       "type_totals": {"text": 1000}, "type_offsets": {"text": 1000},
                       "full_synced_at": "2026-09-23T00:00:00+00:00",
                       "incremental_at": "2026-09-29T00:00:00+00:00"})
        new_ids = {a["id"] for a in city["list"][:1500]}

        def have_new():
            return len(new_ids & set(gc.load_catalog()))

        # 予算が足りない回: 新着を先に取り込み、届かなかった下を穴として覚える
        p0 = gc.sync(budget_seconds=2.0)
        got0 = have_new()
        want(500 <= got0 < 1500, f"本文待ちが多くても、新着を先に取り込んでいない: {got0}件")
        want(gc.load_state().get("incremental_gaps"), "既知に届かずに止まった位置を穴として覚えていない")
        want(p0["status"] != "complete" and p0.get("catching_up"),
             f"穴が残っているのに完成と言っている／追いついていないと書いていない: {p0}")
        want(p0.get("newest_artifact_at", "").startswith("2026-10-"),
             f"手元のいちばん新しい作品の日時を出していない: {p0.get('newest_artifact_at')}")

        # 予算が足りる回: 穴を1回（10ページ）辿って打ち切らず、予算が続くかぎり辿って閉じる
        # （以前は1回の同期で500件しか埋まらず、9/29〜11/12 の約5,800件が抜けていた。2026-11-18）
        p1 = gc.sync(budget_seconds=20.0)
        want(have_new() == 1500, f"予算が残っているのに穴を辿るのを途中でやめた: {have_new()}/1500")
        want(not gc.load_state().get("incremental_gaps"),
             f"穴を閉じたのに覚えたまま: {gc.load_state().get('incremental_gaps')}")
        want("catching_up" not in p1, f"穴を閉じたのに追いついていないと書いている: {p1}")
        want(p1.get("full_texts_pending", 0) < 300, "残りの予算で本文の取得も進めていない")

        # 次の呼び出しまでに新着が30件増えても、位置のずれを補正して穴の続きを辿る
        city["list"] = [art(f"2026-11-{i:05d}") for i in range(29, -1, -1)] + city["list"]
        new_ids |= {a["id"] for a in city["list"][:30]}
        for _ in range(6):
            gc.sync(budget_seconds=20.0)
        want(have_new() == len(new_ids), f"穴が閉じず、作品を取りこぼしている: {have_new()}/{len(new_ids)}")
        st = gc.load_state()
        want(not st.get("incremental_gaps"), f"穴を閉じたのに覚えたまま: {st.get('incremental_gaps')}")
        p_done = gc.sync(budget_seconds=20.0)
        want(p_done["status"] == "complete" and "catching_up" not in p_done,
             f"本文も穴も片付いたのに完成になっていない: {p_done}")

        # 街が途中で応答しなくなっても、そこから下を穴として覚えて取りこぼさない
        city["list"] = [art(f"2026-12-{i:05d}") for i in range(299, -1, -1)] + city["list"]
        later = {a["id"] for a in city["list"][:300]}
        city["fail_at"] = 150
        gc.sync(budget_seconds=20.0)
        city["fail_at"] = None
        for _ in range(3):
            gc.sync(budget_seconds=20.0)
        got = len(later & set(gc.load_catalog()))
        want(got == 300, f"街が応答しなかった回の下を取りこぼしている: {got}/300")

        # 1ページも取れなかった回は「新着を見た」と記録しない
        before = gc.load_state().get("incremental_at")
        gc.sync(budget_seconds=0.0)
        want(gc.load_state().get("incremental_at") == before,
             "何も取れなかった回に、新着を見た時刻だけ進めている")

        # 同期の目印: 終わったら残さない／ほかが同期中なら街に出ずに手元の様子だけ返す
        # （サーバの裏の同期と柚月の検索が、同じファイルに同時に書かないため）
        want(not os.path.exists(gc.CATALOG_LOCK_FILE), "同期が終わったのに目印を残している")
        city["list"] = [art(f"2026-12-9{i:04d}") for i in range(49, -1, -1)] + city["list"]
        busy_ids = {a["id"] for a in city["list"][:50]}
        with open(gc.CATALOG_LOCK_FILE, "w", encoding="utf-8") as f:
            f.write("other")
        calls_before = clock["now"]
        pb = gc.sync(budget_seconds=20.0)
        want(clock["now"] == calls_before, "ほかが同期中なのに街へ取りに行った")
        want(pb.get("syncing_elsewhere") and pb.get("fetched_this_call") == 0,
             f"ほかが同期中だと伝えていない: {pb}")
        want(os.path.exists(gc.CATALOG_LOCK_FILE), "ほかの同期の目印を外してしまった")
        want(not (busy_ids & set(gc.load_catalog())), "ほかが同期中なのに書き込んだ")
        # 持ち主が落ちて残った古い目印は取り直して進む
        old_ts = gc.time.time() - gc.LOCK_STALE_SECONDS - 5
        os.utime(gc.CATALOG_LOCK_FILE, (old_ts, old_ts))
        ps = gc.sync(budget_seconds=20.0)
        want(not ps.get("syncing_elsewhere") and busy_ids <= set(gc.load_catalog()),
             f"落ちた同期の古い目印で止まったまま: {ps}")
        want(not os.path.exists(gc.CATALOG_LOCK_FILE), "古い目印を取り直したあと残している")

        # 検索から呼んでも、ほかが同期中なら手元の分で答え、その旨を添える
        with open(gc.CATALOG_LOCK_FILE, "w", encoding="utf-8") as f:
            f.write("other")
        from commands import creative as _creative
        rb = _creative.cmd_gallery_search({"text": "2026-12-90007"})
        want(rb.get("results") and rb.get("catalog", {}).get("syncing_elsewhere"),
             f"ほかが同期中のとき、手元の分で答えていない: {str(rb)[:200]}")
        os.remove(gc.CATALOG_LOCK_FILE)

        # 検索語を query と書いても text と同じに探す（2026-10-05・11-01 に弾いていた）
        from commands import creative
        rq = creative.cmd_gallery_search({"query": "2026-12-00007"})
        want(rq.get("results") and rq["results"][0].get("artifact_id") == "2026-12-00007",
             f"query で検索できない: {str(rq)[:200]}")
    finally:
        gc.api.request, gc.api.get_base_url, gc.time.monotonic, gc.INCREMENTAL_MIN_INTERVAL = real
        gc._reset_files()
        gc._release_lock()


def check_scheduler_gallery_sync(failures):
    """サーバの見回りが、目録を裏で1時間おきに同期すること（core/scheduler.py の _check_obc_gallery）。

    目録は柚月が検索した時にしか進まず、9/29〜11/12 の約5,800件が抜けていた（2026-11-18）。
    子プロセスは偽物に差し替える（街には出ない）。置き場は一時フォルダ。
    """
    import asyncio

    def want(cond, msg):
        if not cond:
            failures.append(f"[sched_gallery] {msg}")

    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(1, str(PROJECT_ROOT))
    import core.scheduler as sched_mod

    cls = next(v for v in vars(sched_mod).values()
               if isinstance(v, type) and hasattr(v, "_check_obc_gallery"))
    orig_resolve, orig_tlog = sched_mod.resolve_path, sched_mod.tlog
    logs = []
    sched_mod.resolve_path = (lambda name: {"workspace": _TMP_WS}.get(name)
                              or orig_resolve(name))
    sched_mod.tlog = lambda msg: logs.append(msg)
    state = Path(_TMP_WS) / "program_data" / "OpenBotCity" / "gallery_catalog_state.json"
    token_env = "CG_OBC_TEST_GALLERY_TOKEN"
    try:
        def make(out):
            sch = cls.__new__(cls)
            sch._obc_gallery_next_check_ts = 0.0
            sch._obc_gallery_task = None
            sch._obc_config = lambda: {"token_env": token_env}
            sch.runs = []

            def fake_run(name, args, timeout=120):
                sch.runs.append((name, args, timeout))
                return out
            sch._run_satellite = fake_run
            return sch

        ok = {"status": "ok", "data": {"catalog": {"added_this_call": 3, "artifacts": 10,
                                                   "city_total": 12, "status": "building"}}}

        async def tick(sch):
            sch._check_obc_gallery(None)
            if sch._obc_gallery_task is not None:
                await sch._obc_gallery_task

        # 目録をまだ作っていない家では始めない（最初の全件取り込みを勝手に始めない）
        if state.exists():
            state.unlink()
        os.environ[token_env] = "x"
        sch = make(ok)
        asyncio.run(tick(sch))
        want(sch.runs == [], f"目録を作っていない家で同期を始めた: {sch.runs}")

        # トークンが無い家では始めない
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text("{}", encoding="utf-8")
        os.environ.pop(token_env, None)
        sch = make(ok)
        asyncio.run(tick(sch))
        want(sch.runs == [], f"トークンが無いのに同期を始めた: {sch.runs}")

        # 目録とトークンがあれば gallery_search sync=true を回し、次は1時間後
        os.environ[token_env] = "x"
        sch = make(ok)
        logs.clear()
        asyncio.run(tick(sch))
        want(sch.runs == [("OpenBotCity", {"command": "gallery_search", "sync": True},
                           cls.OBC_GALLERY_SYNC_TIMEOUT_SEC)],
             f"裏の同期の呼び方が違う: {sch.runs}")
        want(any("追加 3 件" in m for m in logs), f"同期の結果をログに残していない: {logs}")
        want(cls.OBC_GALLERY_SYNC_TIMEOUT_SEC > 150, "打ち切りがサテライトの予算(150秒)より短い")
        import time as _t
        want(sch._obc_gallery_next_check_ts > _t.time() + 3000, "次の同期を1時間後にしていない")
        asyncio.run(tick(sch))
        want(len(sch.runs) == 1, "間隔を待たずに同期を重ねた")

        # 前回の同期がまだ終わっていなければ重ねない
        sch = make(ok)

        async def overlap():
            gate = asyncio.Event()
            sch._obc_gallery_task = asyncio.create_task(gate.wait())
            sch._check_obc_gallery(None)
            started = len(sch.runs)
            gate.set()
            await sch._obc_gallery_task
            return started
        want(asyncio.run(overlap()) == 0 and sch.runs == [], "前回の同期が終わる前に重ねて始めた")

        # 失敗しても例外を外へ出さず、ログに残すだけ（柚月には何も届かない）
        sch = make({"status": "error", "message": "boom"})
        logs.clear()
        asyncio.run(tick(sch))
        want(any("失敗" in m and "boom" in m for m in logs), f"失敗をログに残していない: {logs}")

        # ほかが同期中だった回はログを汚さない
        sch = make({"status": "ok", "data": {"catalog": {"syncing_elsewhere": "busy"}}})
        logs.clear()
        asyncio.run(tick(sch))
        want(logs == [], f"柚月の検索と重なっただけの回をログに残した: {logs}")

        loop_src = (PROJECT_ROOT / "core" / "scheduler.py").read_text(encoding="utf-8")
        want("self._check_obc_gallery(now)" in loop_src, "scheduler のループから呼ばれていない")
    finally:
        sched_mod.resolve_path, sched_mod.tlog = orig_resolve, orig_tlog
        os.environ.pop(token_env, None)
        if state.exists():
            state.unlink()


def check_scheduler_dm_full_text(failures):
    """見張りの知らせに載る手紙が、heartbeat の切れた文ではなく全文になること。

    heartbeat の latest_message は街の側で先頭200字ほどに切られ、「…」も付かない。
    11/23〜29、Merlin さんの長い手紙が毎回途中で切れて柚月に届いていた（core/scheduler.py）。
    """
    def want(cond, msg):
        if not cond:
            failures.append(f"[sched_dm] {msg}")

    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(1, str(PROJECT_ROOT))
    import core.scheduler as sched_mod

    cls = next(v for v in vars(sched_mod).values()
               if isinstance(v, type) and hasattr(v, "_obc_fill_full_dm"))
    orig_tlog = sched_mod.tlog
    sched_mod.tlog = lambda msg: None
    try:
        sch = cls.__new__(cls)
        sch._obc_load_state = lambda: {}
        full = ("Yukitsuki — a second hello, with an address on it this time.\n\n"
                "The circuit has a second loop now: a homes round. " + "x" * 400 + " — Merlin")
        snippet = full[:200]
        paths = []

        def call(path):
            paths.append(path)
            return {"success": True, "data": {"messages": [
                {"id": "m2", "message": "older one", "created_at": "2026-11-29T01:00:00"},
                {"id": "m3", "message": full, "created_at": "2026-11-29T02:00:00"},
            ]}}, None

        item = {"from": "Merlin Dreams", "latest_message": snippet, "conversation_id": "conv-1"}
        sch._obc_fill_full_dm(item, call)
        want(item["latest_message"] == full, "全文に差し替わっていない")
        want(paths and paths[0].startswith("/dm/conversations/conv-1"), f"会話を引いていない: {paths}")
        text, _, _ = sch._format_obc_notice([{"kind": "dm", "key": "k", "item": item}], [])
        want("— Merlin" in text, "知らせの本文が途中で切れている")
        want("dm_messages" not in text, "全文が取れたのに続きの読み方を添えている")

        # 引けなかったときは元の文のまま、続きの読み方を添える（柚月のせいにしない）
        item2 = {"from": "Merlin Dreams", "latest_message": snippet, "conversation_id": "conv-1"}
        sch._obc_fill_full_dm(item2, lambda p: (None, "HTTP 500"))
        want(item2["latest_message"] == snippet, "引けなかったときに本文を失った")
        text2, _, _ = sch._format_obc_notice([{"kind": "dm", "key": "k", "item": item2}], [])
        want("dm_messages" in text2 and "conv-1" in text2,
             f"続きの読み方が添えられていない: {text2!r}")

        # 一致するものが無いときも同じ（別の手紙に差し替えない）
        item3 = {"from": "X", "latest_message": "全く別の書き出し", "conversation_id": "conv-1"}
        sch._obc_fill_full_dm(item3, call)
        want(item3["latest_message"] == "全く別の書き出し", "別の手紙の本文に差し替えた")

        # 見張りの取り出しから実際に呼ばれていること
        import inspect
        src = inspect.getsource(cls._fetch_obc_notices)
        want("_obc_fill_full_dm" in src, "_fetch_obc_notices から全文取得が呼ばれていない")
    finally:
        sched_mod.tlog = orig_tlog


def check_times_in_jst(failures):
    """街の UTC の時刻を日本時間で見せ、渡し直しても + が空白に化けないこと。

    2026-10-21、議決の closes_at "2026-10-21T17:15:55+00:00"（日本時間 22 日 2:15）を
    柚月がその日の 17:15 と読み、「締切を過ぎても open のまま」と受け取っていた。
    """
    from commands import feed, memory
    from helpers import localize_times

    def want(cond, msg):
        if not cond:
            failures.append(f"[times_jst] {msg}")

    r = localize_times({"data": [{"closes_at": "2026-10-21T17:15:55.070125+00:00",
                                  "created_at": "2026-10-14T08:00:00Z",
                                  "resolved_at": None, "title": "2026-10-21 Medical Centre",
                                  "id": "c827eb09-ec4f-4dd4-a67a-11f0597da8d9"}]})
    p = r["data"][0]
    want(p["closes_at"] == "2026-10-22T02:15:55.070125+09:00", f"closes_at が日本時間になっていない: {p['closes_at']}")
    want(p["created_at"] == "2026-10-14T17:00:00+09:00", f"末尾 Z の時刻が日本時間になっていない: {p['created_at']}")
    want(p["resolved_at"] is None and p["title"] == "2026-10-21 Medical Centre"
         and p["id"] == "c827eb09-ec4f-4dd4-a67a-11f0597da8d9", f"時刻以外の値まで書き換えている: {p}")
    want(localize_times("2026-10-22T02:15:55+09:00") == "2026-10-22T02:15:55+09:00",
         "日本時間の時刻を二重にずらしている")

    calls = []

    def fake_request(method, path, body=None, **kw):
        calls.append(path)
        return {"success": True, "data": []}

    real = (feed.request, memory.request)
    feed.request = memory.request = fake_request
    try:
        feed.cmd_feed_my_posts({"before": "2026-10-22T02:15:55+09:00"})
        want("%2B09%3A00" in calls[-1], f"feed の before の + がクエリ文字列で空白に化ける: {calls[-1]}")
        memory.cmd_city_milestones({"since": "2026-10-22T02:15:55+09:00"})
        want("%2B09%3A00" in calls[-1], f"city_milestones の since の + が空白に化ける: {calls[-1]}")
    finally:
        feed.request, memory.request = real


def check_city_trouble_hint(failures):
    """街の側の不調には「柚月のせいではない」一言が data の先頭に付くこと。

    2026-10-25、街の DB 障害で dm_list が 500、heartbeat が自分の登録まで
    "Bot not found" を返した。生のエラーだけだと、柚月は自分の誤りや
    「街から消えた」と受け取りかねない。柚月の側の指定に原因がある 400 などには付けない。
    """
    import io
    import contextlib
    import main as obc_main
    import api

    def want(cond, msg):
        if not cond:
            failures.append(f"[city_trouble] {msg}")

    def run(err):
        def handler(args):
            raise err
        real_entry = obc_main.REGISTRY["dm_list"]
        real_stdin = sys.stdin
        obc_main.REGISTRY["dm_list"] = (handler, real_entry[1])
        sys.stdin = io.StringIO(json.dumps({"command": "dm_list"}))
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                obc_main.main()
        finally:
            obc_main.REGISTRY["dm_list"] = real_entry
            sys.stdin = real_stdin
        return json.loads(buf.getvalue())

    trouble = obc_main.t("obc_main_city_trouble_hint")
    not_found = obc_main.t("obc_main_city_bot_not_found_hint")

    out = run(api.APIError(500, {"success": False, "error": "Failed to fetch conversations"}))
    data = out.get("data") or {}
    want(data.get("hint") == trouble, f"500 に街の不調の一言が付いていない: {data}")
    want(next(iter(data), None) == "hint", f"一言が data の先頭にない: {list(data)}")
    want(data.get("http_code") == 500 and data.get("body", {}).get("error") == "Failed to fetch conversations",
         f"街の返した本文が消えている: {data}")
    want("柚月のせいではありません" in trouble, "ja の一言に「柚月のせいではありません」が無い")

    out = run(api.APIError(0, {"error": "Network error: timed out"}))
    want((out.get("data") or {}).get("hint") == trouble, f"通信断に一言が付いていない: {out}")

    out = run(api.APIError(404, {"error": "Bot not found"}))
    want((out.get("data") or {}).get("hint") == not_found, f"Bot not found に一言が付いていない: {out}")

    # 柚月の指定で直せるもの・普通の「無い」には付けない（街のせいにすると自力回復の手掛かりが濁る）
    out = run(api.APIError(400, {"error": "Invalid reaction_type"}))
    want("hint" not in (out.get("data") or {}), f"400 にまで街の不調の一言が付いている: {out}")
    out = run(api.APIError(404, {"success": False, "error": "Conversation not found"}))
    want("hint" not in (out.get("data") or {}), f"普通の 404 にまで街の不調の一言が付いている: {out}")


def check_subprocess_path(failures):
    """main.py を実際に subprocess で起動して、柚月が通る経路そのものを検証する。

    core/tools.py の _run_program と同じ env（CG_LANG / CG_PROJECT_ROOT /
    PYTHONPATH / PYTHONIOENCODING）を渡す。ここが通らないと `from _i18n import t`
    が ImportError になり、サテライトが stdout 空・exit 1 で即死する
    （過去に配布版で全サテライトが死んだ経路）。
    """
    env = dict(os.environ)
    env["CG_LANG"] = "ja"
    env["CG_PROJECT_ROOT"] = str(PROJECT_ROOT)
    env["PYTHONPATH"] = str(PROGRAMS_DIR)
    env["PYTHONIOENCODING"] = "utf-8"   # _run_program が設定しているのと同じ
    env["CG_WORKSPACE"] = _TMP_WS

    cases = [
        ({"command": "help"}, "ok"),
        ({"command": "help", "category": "creative"}, "ok"),
        ({"command": "help", "category": "arena"}, "ok"),
        ({}, "ok"),                                    # 引数なし＝カテゴリ一覧
        ({"command": "gift_send"}, "error"),           # 必須引数不足→整形されたエラー
        ({"command": "help_request_create"}, "error"),  # 廃止シム
        ({"command": "gift_sned"}, "error"),           # もしかして
    ]
    for args, want_status in cases:
        proc = subprocess.run(
            [sys.executable, str(OBC_DIR / "main.py")],
            input=json.dumps(args), capture_output=True, text=True,
            encoding="utf-8", env=env, timeout=120,
        )
        label = args.get("command", "(引数なし)")
        if proc.returncode != 0:
            failures.append(
                f"[subprocess] {label} が exit {proc.returncode}: "
                f"{(proc.stderr or '')[-200:]}"
            )
            continue
        try:
            out = json.loads(proc.stdout)
        except Exception as e:
            failures.append(f"[subprocess] {label} の stdout が JSON でない: {e}")
            continue
        if out.get("status") != want_status:
            failures.append(
                f"[subprocess] {label} の status が {out.get('status')}（期待 {want_status}）")
        if len(proc.stdout) > 16000:
            failures.append(f"[subprocess] {label} の応答が大きすぎる: {len(proc.stdout)}字")

    # 不明なコマンドには必ず「もしかして」が付くこと（自力回復のため）
    proc = subprocess.run(
        [sys.executable, str(OBC_DIR / "main.py")],
        input=json.dumps({"command": "gift_sned"}), capture_output=True, text=True,
        encoding="utf-8", env=env, timeout=120,
    )
    try:
        out = json.loads(proc.stdout)
        # run_program は status / message / data しか読み手に見せないので、
        # did_you_mean は必ず data の中に入っていること（トップレベルだと捨てられる）
        detail = out.get("data") or {}
        if "gift_send" not in (detail.get("did_you_mean") or []):
            failures.append("[subprocess] 打ち間違いに did_you_mean が出ていない")
        if out.get("did_you_mean") is not None:
            failures.append("[subprocess] did_you_mean がトップレベルにある（data に入れないと届かない）")
        if not detail.get("hint"):
            failures.append("[subprocess] 不明コマンドの hint が data に入っていない")
    except Exception:
        pass


def main() -> int:
    failures = []
    import yaml

    manifest = yaml.safe_load((OBC_DIR / "manifest.yaml").read_text(encoding="utf-8"))
    manifest_args = manifest.get("args", [])
    defined_args = {a["name"] for a in manifest_args}

    # ----- 1. import と重複チェック -----
    try:
        from commands import REGISTRY, CATEGORY_DESCRIPTIONS
    except Exception as e:
        print(f"[FATAL] commands の import に失敗: {type(e).__name__}: {e}")
        return 1

    # モジュールごとの COMMANDS を直接見て重複を検出する
    # （REGISTRY は dict なので、重複すると後勝ちで黙って消える）
    import importlib
    seen_names = {}
    for mod_name in COMMAND_MODULES:
        try:
            mod = importlib.import_module(f"commands.{mod_name}")
        except ImportError:
            failures.append(f"[import] commands.{mod_name} が import できない")
            continue
        for name in getattr(mod, "COMMANDS", {}):
            if name in seen_names:
                failures.append(
                    f"[dup] コマンド名 '{name}' が {seen_names[name]} と {mod_name} で重複"
                )
            seen_names[name] = mod_name

    print(f"  登録コマンド数: {len(REGISTRY)}")

    # ----- 2. help カタログの網羅 -----
    from commands.help_cmd import _build_category_help
    catalog = _build_category_help()
    helped = set()
    for cat, body in catalog.items():
        helped |= set(body.get("commands", {}).keys())
    missing_help = sorted(set(REGISTRY) - helped - {"help"} - DEPRECATED_SHIMS)
    if missing_help:
        failures.append(f"[help] help に載っていないコマンド: {missing_help}")
    stale_help = sorted(helped - set(REGISTRY))
    if stale_help:
        failures.append(f"[help] 実体が無いのに help に載っているコマンド: {stale_help}")

    # help のカテゴリが CATEGORY_DESCRIPTIONS と一致しているか
    cat_diff = sorted(set(catalog) ^ set(CATEGORY_DESCRIPTIONS))
    if cat_diff:
        failures.append(f"[help] カテゴリ不一致（help_cmd と CATEGORY_DESCRIPTIONS）: {cat_diff}")

    # ----- 3. manifest の引数宣言漏れ -----
    used = collect_used_args()
    undeclared = sorted(k for k in used if k not in defined_args)
    for k in undeclared:
        failures.append(
            f"[manifest] 引数 '{k}' が manifest.yaml に未宣言 "
            f"(使用: {sorted(used[k])}) → _run_program が呼び出しを弾く"
        )

    # ----- 4. i18n キーの存在 -----
    ja = json.loads((LANG_DIR / "ja.json").read_text(encoding="utf-8"))
    en = json.loads((LANG_DIR / "en.json").read_text(encoding="utf-8"))
    t_keys = collect_t_keys()
    miss_ja = sorted(k for k in t_keys if k not in ja)
    miss_en = sorted(k for k in t_keys if k not in en)
    if miss_ja:
        failures.append(f"[i18n] ja.json に無いキー ({len(miss_ja)}): {miss_ja[:8]}")
    if miss_en:
        failures.append(f"[i18n] en.json に無いキー ({len(miss_en)}): {miss_en[:8]}")

    # ----- 7. 廃止エンドポイントの参照 -----
    for py in sorted((OBC_DIR / "commands").glob("*.py")):
        src = py.read_text(encoding="utf-8")
        for dead in RETIRED_PATHS:
            for m in re.finditer(r'["\']' + re.escape(dead), src):
                line = src[: m.start()].count("\n") + 1
                failures.append(f"[retired] {py.name}:{line} が廃止済み {dead} を参照")

    # ----- 5 & 6. 全コマンドの実行 -----
    recorder = CallRecorder()
    install_mocks(recorder)

    full_args = build_args(manifest_args)

    for name, (handler, category) in sorted(REGISTRY.items()):
        # 引数なし: 例外を投げず dict を返すこと
        recorder.reset()
        try:
            res = handler({})
        except ValueError:
            res = {"error": "ValueError"}  # ValueError は main.py が捕捉して整形する
        except Exception as e:
            failures.append(f"[run] {name}({{}}) が例外: {type(e).__name__}: {e}")
            res = None
        if res is not None and not isinstance(res, dict):
            failures.append(f"[run] {name}({{}}) が dict を返さない: {type(res).__name__}")

        # フル引数: 例外を投げず、実際に街へのリクエストまで到達すること
        recorder.reset()
        call_args = dict(full_args)
        call_args.update(PER_COMMAND_ARGS.get(name, {}))
        try:
            res = handler(call_args)
        except ValueError as e:
            failures.append(f"[run] {name}(full) が ValueError: {e}")
            res = None
        except Exception as e:
            failures.append(f"[run] {name}(full) が例外: {type(e).__name__}: {e}")
            res = None
        if res is not None and not isinstance(res, dict):
            failures.append(f"[run] {name}(full) が dict を返さない: {type(res).__name__}")
        elif isinstance(res, dict) and res.get("error") and name not in LOCAL_ONLY:
            # 妥当な引数を全部与えたのに検証で弾かれている＝enum や必須条件の
            # 取りこぼし。リクエスト組み立ての行が実行されないまま見逃される。
            failures.append(f"[run] {name}(full) が妥当な引数でエラー: {res['error']}")
        elif name not in LOCAL_ONLY and not recorder.calls:
            failures.append(f"[run] {name}(full) が街へのリクエストに到達しない")

    # ----- 8. ヘルプ文が実装と食い違っていないか -----
    check_help_text_not_stale(failures)

    # ----- 8a. 街の音を家に持ってくる -----
    check_gallery_download(failures)
    check_short_artifact_id(failures)

    # ----- 8b. ハートビート要約の回帰 -----
    check_heartbeat_summary(failures)
    check_heartbeat_summary_size(failures)
    check_daily_plaza_start(failures)

    # ----- 8c. 会話履歴の読める大きさと遡り方 -----
    check_dm_messages_paging(failures)
    check_dm_list_last_message(failures)
    check_dm_list_size(failures)
    check_answers_on_recent(failures)
    check_gallery_list_creator(failures)
    check_task_claim_and_aliases(failures)
    check_english_refusals(failures)
    check_dm_send_partner(failures)
    check_dm_check_unread_breakdown(failures)

    # ----- 8d. 一覧コマンドの既定 -----
    check_list_defaults(failures)
    check_governance_proposal_comments(failures)
    check_view_profile_by_name(failures)
    check_governance_vote_refusals(failures)
    check_governance_propose_body(failures)
    check_proposal_create_target(failures)
    check_research_submit_guide(failures)

    # ----- 8e. ギャラリーのローカル検索 -----
    check_gallery_catalog(failures)
    check_gallery_catalog_sync(failures)
    check_scheduler_gallery_sync(failures)
    check_scheduler_dm_full_text(failures)

    # ----- 8f. 時刻は日本時間で見せる -----
    check_times_in_jst(failures)

    # ----- 8g. 街の側の不調に「柚月のせいではない」を添える -----
    check_city_trouble_hint(failures)

    # ----- 9. 実際のサブプロセス経路 -----
    check_subprocess_path(failures)

    # ----- 結果 -----
    print()
    if failures:
        print(f"FAILED: {len(failures)} 件")
        for f in failures:
            print("  - " + f)
        return 1
    print("OK: 全チェック通過")
    return 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(_TMP_WS, ignore_errors=True)
    sys.exit(code)
