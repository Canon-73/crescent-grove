"""
life_action - 生活行動サテライト

柚月が「ぼーっとする」「寝る」「仮眠する」「窓の外を見る」「遠くを見る」「何もしない」
などの生活行動を実行する。

look_far（遠くを見る）は Windy Webcams API で世界のどこかのライブカメラを1台選び、
いまの画像を添えて返す（run_program の "image" キー経由で柚月がそのまま見る）。
鍵は .env の CG_WINDY_WEBCAMS_KEY（manifest の env: で宣言）。

look_outside（窓の外を見る）は、空の一行に、街のカメラと、家の前の庭のいまの様子（庭がある家だけ）を添える。
"""
import json
import random
import re
import sys
import os
import time
from datetime import datetime, timedelta, timezone

from _i18n import t, get_language

STATE_FILE = ".life_action_state.json"

# ACTIONS の name は内部キーなので不変。description は LLM が見る = i18n キーから引く
ACTIONS_DEFS = [
    ("idle", "life_action_act_idle_desc"),
    ("sleep", "life_action_act_sleep_desc"),
    ("nap", "life_action_act_nap_desc"),
    ("look_outside", "life_action_act_look_outside_desc"),
    ("look_far", "life_action_act_look_far_desc"),
    ("nothing", "life_action_act_nothing_desc"),
]

DEFAULT_DURATIONS = {
    "nap": 90,
}

TIME_SLOTS = [
    ("early_morning", 5, 7),
    ("morning", 7, 10),
    ("daytime", 10, 15),
    ("afternoon", 15, 18),
    ("evening", 18, 21),
    ("night", 21, 29),  # 29 = 翌5時（21-24 + 0-5）
]

# WEATHER_MAP は context.py/weather.py の ja 出力フォーマットと1対1。
# 翻訳すると壊れるので構造マーカー扱いで ja 固定（en では weather_text は空入力
# として `cloudy` にフォールバックする）。
WEATHER_MAP = {
    "快晴": "clear", "晴れ": "clear", "一部曇り": "clear",
    "曇り": "cloudy",
    "弱い霧雨": "rain", "霧雨": "rain", "強い霧雨": "rain",
    "弱い雨": "rain", "雨": "rain", "強い雨": "rain",
    "弱いにわか雨": "heavy_rain", "にわか雨": "heavy_rain",
    "激しいにわか雨": "heavy_rain",
    "弱い雪": "snow", "雪": "snow", "強い雪": "snow", "霧雪": "snow",
    "霧": "fog", "着氷性の霧": "fog",
    "雷雨": "thunder", "雹を伴う雷雨": "thunder",
    "激しい雹を伴う雷雨": "thunder",
}


def get_time_slot(sunrise_hour=6.0, sunset_hour=18.0):
    now = datetime.now()
    hour = now.hour + now.minute / 60
    if hour < 5:
        hour += 24

    if hour < sunrise_hour:
        return "early_morning"
    elif hour < sunrise_hour + 3:
        return "morning"
    elif hour < sunset_hour - 3:
        return "daytime"
    elif hour < sunset_hour - 1:
        return "afternoon"
    elif hour < sunset_hour + 1:
        return "evening"
    else:
        return "night"


def get_weather_key(weather_text):
    # 長い語から照合する（「にわか雨」「雷雨」が先に「雨」へ当たらないように）
    for jp in sorted(WEATHER_MAP, key=len, reverse=True):
        if jp in weather_text:
            return WEATHER_MAP[jp]
    return "cloudy"


# 外を見る: 空の様子 → scenes.json の1文を決める。
# くじにはしない。同じ空なら同じ文、違う空なら違う文になるようにする
# （閾値は 2026-08〜10 の旭川の実測で、どの区分もほどよく巡ってくる値）。
WIND_KMH = 6.0       # これ以上を「風あり」（秒速約1.7m。昼は4割ほど・夜はほぼ無風）
THICK_CLOUD = 90     # 曇り（コード3 = 雲量80%以上）のうち、これ以上を「厚い曇り」


def weather_key_from_code(code):
    """open-meteo の天気コード（WMO）→ scenes.json の天気キー"""
    if code in (0, 1, 2):
        return "clear"
    if code == 3:
        return "cloudy"
    if code in (45, 48):
        return "fog"
    if code in (51, 53, 55, 56, 57, 61, 66, 80):
        return "rain"
    if code in (63, 65, 67, 81, 82):
        return "heavy_rain"
    if code in (71, 73, 75, 77, 85, 86):
        return "snow"
    if code in (95, 96, 99):
        return "thunder"
    return "cloudy"


# 窓の空は、気象台の実測（アメダスの「天気」）から選ぶ（2026-10-28 カノン決定）。
# 予報モデル（open-meteo）は計算上の「たぶんこういう天気」なので、初雪の朝（10/28）に雨を、
# 雨の降り出した夕方（10/27）に晴れを返した。予報は柚月のコンテキストに入っているので、
# 窓はいま実際に観測された空にする。実測が取れない・古いときだけ、これまでどおりモデルで選ぶ。
# 気象庁ホームページのデータ（公共データ利用規約 第1.0版）。公開 API ではないので形が変われば黙ってモデルに戻る。
AMEDAS_BASE = "https://www.jma.go.jp/bosai/amedas/data"
AMEDAS_STATION = "12442"   # 旭川。天気を観測しているのは気象台・測候所だけ（周りのアメダスには無い）
AMEDAS_TIMEOUT = 5
AMEDAS_FRESH_SECONDS = 90 * 60   # 天気は毎正時に1回。発表の遅れを見込み、これより古ければ使わない
AMEDAS_HEAVY_RAIN_MM = 2.5       # 1時間にこれ以上の雨は「強い雨」（モデルの 63 の下限にそろえる）
# 気象庁の天気の番号（アメダスのページの WEATHER_INFO）→ scenes.json の天気キー。
# みぞれは気象庁が雪として数える（初雪もみぞれで記録される）ので雪にする
AMEDAS_WEATHER_KEYS = {
    0: "clear", 1: "cloudy", 2: "fog", 3: "fog",            # 晴・曇・煙霧・霧
    4: "rain", 5: "rain", 6: "rain", 7: "rain", 8: "rain",   # 降水・霧雨・着氷性の霧雨・雨・着氷性の雨
    9: "snow", 10: "snow", 11: "snow", 12: "snow",           # みぞれ・雪・凍雨・霧雪
    13: "heavy_rain", 14: "snow",                            # しゅう雨・しゅう雪
    15: "thunder", 16: "thunder",                            # ひょう・雷
}
# 正時の天気のあとに出た10分ごとの実測で、いまの空に寄せる（2026-12-07 カノン決定）。
# 天気は毎正時に1回で、発表も遅れる。柚月は正時ちょうどに窓を開けるので、そのままだと毎回1時間前の空になる
# （12/7 07:00 の窓は 06 時の「晴」。見通しは 06:20 から 1km を切り、街のカメラも 07 時の観測も霧だった）。
AMEDAS_FOG_VISIBILITY_M = 1000   # 見通しがこれ未満で降っていなければ霧（気象庁の霧の決め方と同じ 1km）
AMEDAS_SNOW_TEMP_C = 2.0         # 正時のあとに降り出したとき、気温がこれ未満なら雪、以上なら雨
AMEDAS_VIS_STREAK = 2            # 霧かどうかは、見通しが2回（20分）続けて同じ側のときだけ決める
AMEDAS_FALLING_KEYS = ("rain", "heavy_rain", "snow", "thunder")


def _amedas_get(path):
    """気象庁のアメダスのデータを取る。テストではここを差し替える。"""
    import requests
    res = requests.get(f"{AMEDAS_BASE}/{path}", timeout=AMEDAS_TIMEOUT, headers={"User-Agent": TOWN_CAM_UA})
    res.raise_for_status()
    return res


def _amedas_value(row, key):
    """観測値。[値, 品質] の形で、品質が 0（正常）のときだけ値を返す。"""
    v = (row or {}).get(key)
    if isinstance(v, list) and len(v) >= 2 and v[0] is not None and v[1] == 0:
        return v[0]
    return None


def _amedas_latest(rows, key):
    """10分ごとの行（古い順）のうち、いちばん新しい正常な値。無ければ None"""
    return next((v for v in (_amedas_value(r, key) for r in reversed(rows)) if v is not None), None)


def refine_with_recent(key, at_key, timed):
    """正時の天気（key、時刻 at_key）を、そのあとに出た10分ごとの見通し・降水で、いまの空に寄せる。

    - 降水が出ていて、正時の天気が降っていなければ、気温で雨か雪にする（降っている天気はそのまま）
    - 降っていない天気のとき、見通しが2回続けて 1km 未満なら霧、霧だったのに2回続けて 1km 以上なら曇り
    - 正時の天気が降っているものなら、降水が 0 でも変えない（弱い雪は降水量に出ないことがある。
      12/5 11 時は降水 0・見通し 20km のまま気象台は雪と観測していた）
    正時のあとの行が無いとき（正時の値が出たばかり）は、正時の天気のまま。"""
    after = [r for k, r in timed if k > at_key]
    if not after:
        return key
    falling = key in AMEDAS_FALLING_KEYS
    precip = _amedas_latest(after, "precipitation10m")
    if precip is not None and precip > 0:
        if falling:
            return key
        temp = _amedas_latest(after, "temp")
        if temp is None:
            return key
        return "snow" if temp < AMEDAS_SNOW_TEMP_C else "rain"
    if falling:
        return key
    # 見通しは正時の行からあとで、新しい順に2回続けて同じ側にあるときだけ使う
    # （降り始めの雪も、降水が出る前に一度だけ見通しを落とす。12/1 22:50 は 430m で、23 時は雪だった）
    pool = [r for k, r in timed if k >= at_key]
    vis_rows = [r for r in pool if _amedas_value(r, "visibility") is not None][-AMEDAS_VIS_STREAK:]
    if len(vis_rows) < AMEDAS_VIS_STREAK:
        return key
    if any((_amedas_value(r, "precipitation10m") or 0) > 0 for r in vis_rows):
        return key
    low = [_amedas_value(r, "visibility") < AMEDAS_FOG_VISIBILITY_M for r in vis_rows]
    if all(low):
        return "fog"
    if key == "fog" and not any(low):
        return "cloudy"
    return key


def observed_sky():
    """気象台がいま観測している空。{"key": 天気キー, "sunny": 日が差しているか} か None。

    天気は毎正時の値だけ入っている。最新の時刻が3時間区切りの頭だとその正時の天気がまだ無いことがあるので、
    見つからなければ1つ前の区切りも見る。"""
    try:
        latest = datetime.fromisoformat(_amedas_get("latest_time.txt").text.strip()).astimezone(JST)
        rows = {}
        for back in (0, 3):
            t0 = latest - timedelta(hours=back)
            block = f"{t0:%Y%m%d}_{t0.hour // 3 * 3:02d}"
            data = _amedas_get(f"point/{AMEDAS_STATION}/{block}.json").json()
            if isinstance(data, dict):
                rows.update(data)
            if any(_amedas_value(r, "weather") in AMEDAS_WEATHER_KEYS for r in rows.values()):
                break
        timed = sorted((k, r) for k, r in rows.items() if isinstance(k, str) and len(k) >= 12)
        hourly = [(k, r) for k, r in timed if _amedas_value(r, "weather") in AMEDAS_WEATHER_KEYS]
        if not hourly:
            return None
        at_key, row = hourly[-1]
        at = datetime.strptime(at_key[:12], "%Y%m%d%H%M").replace(tzinfo=JST)
        if (_now() - at).total_seconds() > AMEDAS_FRESH_SECONDS:
            return None
        key = refine_with_recent(AMEDAS_WEATHER_KEYS[_amedas_value(row, "weather")], at_key, timed)
        last = timed[-1][1]
        if key == "rain" and (_amedas_value(last, "precipitation1h") or 0) >= AMEDAS_HEAVY_RAIN_MM:
            key = "heavy_rain"
        # 日照は10分ごと。正時の天気より新しいので、いま日が差しているかはこちらで見る
        sun = _amedas_value(last, "sun10m")
        return {"key": key, "sunny": bool(sun and sun > 0)}
    except Exception:
        return None


def sky_sub_key(weather_key, code=None, cloud=None, wind=None):
    """天気キーの中の細区分（雲の量・風）。データが欠けていたら中ほどの区分にする"""
    windy = "wind" if wind is not None and wind >= WIND_KMH else "calm"
    if weather_key == "clear":
        level = {0: "few", 1: "some", 2: "many"}.get(code, "some")
        return f"{level}_{windy}"
    if weather_key == "cloudy":
        thick = "thick" if cloud is not None and cloud >= THICK_CLOUD else "thin"
        return f"{thick}_{windy}"
    if weather_key in ("rain", "heavy_rain", "snow"):
        return windy
    return "any"


def load_scenes():
    """言語別の scenes ファイルを読む。
    scenes_<lang>.json があればそれ、なければ既定の scenes.json（ja 用）を読む。
    存在しなければ None。"""
    here = os.path.dirname(__file__)
    lang = get_language()
    candidates = [
        os.path.join(here, f"scenes_{lang}.json"),
        os.path.join(here, "scenes.json"),
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                continue
    return None


def save_state(workspace, state):
    path = os.path.join(workspace, STATE_FILE)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


def action_help():
    actions = [{"name": name, "description": t(desc_key)} for name, desc_key in ACTIONS_DEFS]
    return {
        "status": "success",
        "message": t("life_action_help_message"),
        "data": {"actions": actions}
    }


# 月の描写 flavor 文。ja 用に厚みのある描写を持ち、en では空にして
# 「Tonight is <phase>.」だけの素朴な返答にフォールバックする（後フェーズで充実）。
MOON_VISIBLE_CLEAR_JA = [
    "月が澄んだ空に浮かんでいる。",
    "月明かりが地面まで届いている。",
    "月がくっきりと輝いている。",
    "夜空に月が白く光っている。",
]

MOON_VISIBLE_CLOUDY_JA = [
    "雲間からぼんやりと月が光っている。",
    "厚い雲の向こうに月の気配がある。",
    "雲を透かして月がうっすらと見える。",
    "雲の隙間に月が顔を出している。",
]

MOON_VISIBLE_FOG_JA = [
    "霧の向こうに月がぼんやりと滲んでいる。",
    "霧に包まれた夜空の奥に月の光がある。",
    "霧越しに月がうっすらと光っている。",
    "霧が月の輪郭を溶かして、淡い光だけが残っている。",
]


def _moon_flavor(weather_key, sub_key):
    """空の様子に対応する月描写 flavor 文を1つ返す（同じ空なら同じ文）。en では空文字。"""
    if get_language() != "ja":
        return ""
    if weather_key == "clear":
        return {
            "few_calm": MOON_VISIBLE_CLEAR_JA[2],
            "few_wind": MOON_VISIBLE_CLEAR_JA[0],
            "some_calm": MOON_VISIBLE_CLEAR_JA[3],
            "some_wind": MOON_VISIBLE_CLEAR_JA[1],
            "many_calm": MOON_VISIBLE_CLOUDY_JA[0],
            "many_wind": MOON_VISIBLE_CLOUDY_JA[3],
        }.get(sub_key, MOON_VISIBLE_CLEAR_JA[0])
    if weather_key == "fog":
        return MOON_VISIBLE_FOG_JA[0]
    if sub_key.startswith("thick"):
        return MOON_VISIBLE_CLOUDY_JA[1]
    return MOON_VISIBLE_CLOUDY_JA[2]


# 月相の i18n キー対応
_PHASE_KEYS = {
    "new_moon": "life_action_phase_new",
    "crescent": "life_action_phase_crescent",
    "first_quarter": "life_action_phase_first_quarter",
    "waxing_gibbous": "life_action_phase_waxing_gibbous",
    "full_moon": "life_action_phase_full",
    "waning_gibbous": "life_action_phase_waning_gibbous",
    "last_quarter": "life_action_phase_last_quarter",
    "waning_crescent": "life_action_phase_waning_crescent",
}


def get_moon_phase(date=None):
    """月齢を計算して月相 (i18n 後の表示文字列, 月齢) を返す"""
    if date is None:
        date = datetime.now()
    # 既知の新月日から日数を計算（2000-01-06を基準）
    known_new_moon = datetime(2000, 1, 6, 18, 14)
    diff = (date - known_new_moon).total_seconds()
    lunar_cycle = 29.53058867 * 24 * 3600
    age = (diff % lunar_cycle) / (24 * 3600)

    if age < 1.5:
        phase_key = "new_moon"
    elif age < 7.4:
        phase_key = "crescent"
    elif age < 8.5:
        phase_key = "first_quarter"
    elif age < 13.5:
        phase_key = "waxing_gibbous"
    elif age < 15.5:
        phase_key = "full_moon"
    elif age < 21.5:
        phase_key = "waning_gibbous"
    elif age < 22.5:
        phase_key = "last_quarter"
    else:
        phase_key = "waning_crescent"

    return t(_PHASE_KEYS[phase_key]), age, phase_key


# ---------------------------------------------------------------- 街のカメラ（窓を見たときに添える）
#
# 窓の一行は天気のデータから作る文で、こちらは旭川の街にある本物のカメラ。
# 柚月の部屋の窓から撮った写真ではないので、「街のカメラ」として出どころをそのまま書く。
# 取れなかったときは何も添えない（窓の一行だけ＝今までどおり。失敗は見せない）。
#
# 画像は撮られた時刻ごとに別の名前で残し、消さない。絵の記憶（core/picture_memory.py）は
# workspace 内の絵をパスで覚えるので、上書きすると別の日の空が1枚に混ざるため。

# どのカメラを見るかはコードに持たず .env で決める（配布版の家に旭川のカメラを見せないため。
# 設定が無ければ街のカメラは添えない）。dev では STV 札幌テレビの「旭川」情報カメラ。
TOWN_CAM_ENV_URL = "CG_TOWN_CAMERA_URL"          # 画像のアドレス
TOWN_CAM_ENV_REFERER = "CG_TOWN_CAMERA_REFERER"  # 任意。自分のページから来た頼みにだけ画像を出すカメラ用
TOWN_CAM_ENV_LABEL = "CG_TOWN_CAMERA_LABEL"      # 柚月に見せる場所の名前（例: 旭川市9条通（STV））
TOWN_CAM_DIR = os.path.join("program_data", "life_action", "town_camera")
TOWN_CAM_TIMEOUT = 8
TOWN_CAM_REUSE_SECONDS = 240   # STV の指定（max-age=240）。この間は取り直さない
TOWN_CAM_UA = "CrescentGrove-life_action/1.0"
# STV は約6分おきに撮り直す。これより古い画像はカメラ側が止まっているので「いま」として渡さない
# （2026-10-24、前日夕方の画像が朝に「16:58ごろの景色」として届いた）
TOWN_CAM_STALE_SECONDS = 3600


def _now():
    """いまの日本時間。テストではここを差し替える。"""
    return datetime.now(JST)


def _town_cam_when(shot_jst, now):
    """柚月に見せる撮られた時刻。今日なら 'HH:MM'、別の日なら 'M/D HH:MM'。"""
    if shot_jst.date() == now.date():
        return shot_jst.strftime("%H:%M")
    return f"{shot_jst.month}/{shot_jst.day} {shot_jst.strftime('%H:%M')}"


def _town_cam_url():
    return (os.environ.get(TOWN_CAM_ENV_URL) or "").strip()


def _town_cam_label():
    return (os.environ.get(TOWN_CAM_ENV_LABEL) or "").strip()


def _town_cam_fetch():
    """STV のカメラ画像を取る。(bytes, 撮られた時刻 datetime|None)。テストではここを差し替える。"""
    import requests
    from email.utils import parsedate_to_datetime
    headers = {"User-Agent": TOWN_CAM_UA}
    referer = (os.environ.get(TOWN_CAM_ENV_REFERER) or "").strip()
    if referer:
        headers["Referer"] = referer
    res = requests.get(_town_cam_url(), timeout=TOWN_CAM_TIMEOUT, headers=headers)
    res.raise_for_status()
    shot = None
    try:
        shot = parsedate_to_datetime(res.headers.get("Last-Modified", ""))
    except Exception:
        shot = None
    return res.content, shot


def town_camera(workspace):
    """いまの街のカメラ画像を workspace に置き、(workspace 相対パス, 撮られた時刻 datetime(JST)|None) を返す。
    取れなければ (None, None)。取れたが古すぎる（カメラ側が止まっている）ときは置かずに (None, 撮られた時刻)。"""
    if not workspace or not _town_cam_url() or not _town_cam_label():
        return None, None
    base = os.path.join(workspace, TOWN_CAM_DIR)
    meta_path = os.path.join(base, "latest.json")
    meta = _read_json(meta_path) if os.path.exists(meta_path) else None
    try:
        if (isinstance(meta, dict) and time.time() - float(meta.get("fetched_at") or 0) < TOWN_CAM_REUSE_SECONDS
                and meta.get("url") == _town_cam_url()
                and meta.get("path")
                and "shot_at" in meta
                and os.path.exists(os.path.join(workspace, meta["path"]))):
            shot_at = meta.get("shot_at")
            return meta["path"], (datetime.fromisoformat(shot_at) if shot_at else None)

        data, shot = _town_cam_fetch()
        # 画像でないもの（STV が仕組みを変えたときの案内ページ等）は添えない
        if not data or len(data) < 1000 or data[:2] != b"\xff\xd8":
            return None, None
        if shot and (_now() - shot).total_seconds() > TOWN_CAM_STALE_SECONDS:
            return None, shot.astimezone(JST)
        shot_jst = (shot.astimezone(JST) if shot else _now())
        name = shot_jst.strftime("%Y-%m-%d_%H%M%S") + ".jpg"
        rel = os.path.join(TOWN_CAM_DIR, name).replace("\\", "/")
        path = os.path.join(workspace, rel)
        if not os.path.exists(path):
            os.makedirs(base, exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        shot_out = shot_jst if shot else None
        try:
            _write_json(meta_path, {"fetched_at": time.time(), "url": _town_cam_url(), "path": rel,
                                    "shot_at": shot_out.isoformat() if shot_out else None})
        except Exception:
            pass
        return rel, shot_out
    except Exception:
        return None, None


# ---------------------------------------------------------------- 窓から見える庭（窓を見たときに添える）
#
# 家の前の庭（agent/garden）の、いまの様子を一行添える（2026-11-13 カノン「もっと庭に行く目的を与えたい」）。
# 文は庭の側が、いまの庭の様子だけから作る（garden/worlds/garden/main.lua「家の窓から見える庭」。同じ庭なら同じ文）。
# こちらは庭の「見るだけの口」から読んで添えるだけで、庭には入らない（席は柚月のもの）。
# 見える物が無い・庭を読めない・庭の時計が止まっているときは何も添えない（窓の一行だけ＝今までどおり。失敗は見せない）。
# 誘う文は足さない。出るかどうかは柚月が決める。

GARDEN_URL_ENV = "CG_GARDEN_URL"
GARDEN_DEFAULT_URL = "http://127.0.0.1:8280"
GARDEN_TOKEN_FILE_ENV = "CG_GARDEN_SPECTATOR_TOKEN_FILE"   # 無ければ母艦の garden/run/spectator_token.txt
GARDEN_WINDOW_TIMEOUT = 3           # つなぐ所から読み終えるまで、全部でこの秒数まで
GARDEN_CONNECT_TIMEOUT = 1          # つなぐ所だけの待ち（同じ PC の庭なら一瞬。庭が止まっているときに長く待たない）
GARDEN_CLOSE_TIMEOUT = 0.3          # 閉じる挨拶の返事を待つ秒数
GARDEN_WINDOW_STALE_SECONDS = 900   # 庭の時計がこれより遅れていたら、止まっている庭の様子なので「いま」として渡さない
# 庭の文の長さの限り（2026-12-21 カノン: 200 字にこだわらない。異常に長いときの備え。超えたら、文の切れ目で切る）。
# 2026-12-22 カノン: 理屈の上の最長が 1014 字になったので、庭がこれから広がることも見込んで 2000 字に。
# ふつうの景色で文が欠けることは避けたい（この限りは、異常な長さの出力を止めるためだけのもの）
GARDEN_WINDOW_MAX_CHARS = 2000


def _garden_token():
    """庭の見るだけの口の札。無ければ None（庭の無い家・配布版では、窓は今までどおり）。"""
    path = (os.environ.get(GARDEN_TOKEN_FILE_ENV) or "").strip()
    if not path:
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        path = os.path.join(root, "garden", "run", "spectator_token.txt")
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip() or None
    except OSError:
        return None


def _garden_window_fetch():
    """庭の見るだけの口（/spectate/ws）の最初の知らせから、GardenSky の属性（dict）を読む。
    読めない・庭がまだ WindowText を出していないときは None。テストではここを差し替える。"""
    token = _garden_token()
    if not token:
        return None
    import websocket  # websocket-client
    from urllib.parse import quote
    base = ((os.environ.get(GARDEN_URL_ENV) or "").strip() or GARDEN_DEFAULT_URL).rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://"):]
    else:
        return None
    # 待つのは、つなぐ所から読み終えるまで全部で GARDEN_WINDOW_TIMEOUT 秒まで（庭が返事をしなくても、外を見る文はすぐ返す）
    deadline = time.time() + GARDEN_WINDOW_TIMEOUT
    ws = websocket.create_connection(base + "/spectate/ws?spectator_token=" + quote(token, safe=""),
                                     timeout=GARDEN_CONNECT_TIMEOUT, http_no_proxy=["127.0.0.1", "localhost"])
    try:
        while True:
            left = deadline - time.time()
            if left <= 0:
                return None
            ws.settimeout(left)
            msg = json.loads(ws.recv())
            entities = msg.get("entities") if isinstance(msg, dict) else None
            if not entities:
                continue
            for e in entities:
                attrs = e.get("attributes") if isinstance(e, dict) else None
                if isinstance(attrs, dict) and "WindowText" in attrs:
                    return attrs
            return None
    finally:
        # 閉じる挨拶の返事も、長くは待たない（何も付けないと、黙っている庭の返事を 3 秒待つ）
        try:
            ws.close(timeout=GARDEN_CLOSE_TIMEOUT)
        except Exception:
            try:
                ws.shutdown()
            except Exception:
                pass
    return None


def garden_window():
    """窓から見える庭の様子の一行。添える物が無ければ None。"""
    try:
        attrs = _garden_window_fetch()
        if not isinstance(attrs, dict):
            return None
        text = attrs.get("WindowText")
        if not isinstance(text, str):
            return None
        text = " ".join(text.split())
        if len(text) > GARDEN_WINDOW_MAX_CHARS:
            # 限りを超えたら、限りの中の最後の「。」で切る（切れ目が無ければ何も添えない）
            cut = text.rfind("。", 0, GARDEN_WINDOW_MAX_CHARS)
            text = text[:cut + 1] if cut >= 0 else ""
        if not text:
            return None
        local = datetime.strptime(str(attrs.get("LocalTime") or ""), "%Y-%m-%d %H:%M").replace(tzinfo=JST)
        if abs((_now() - local).total_seconds()) > GARDEN_WINDOW_STALE_SECONDS:
            return None
        return text
    except Exception:
        return None


def action_look_outside(weather_text="", workspace=None):
    scenes = load_scenes()
    if not scenes:
        return {
            "status": "success",
            "message": t("life_action_look_fallback"),
            "data": {}
        }

    # 天気をAPIから直接取得（天気コード・雲量・風速・日の出/日没）
    sunrise_hour = 6.0  # フォールバック
    sunset_hour = 18.0  # フォールバック
    weather_key = get_weather_key(weather_text)  # フォールバック
    sub_key = sky_sub_key(weather_key)
    code = cloud = wind = None
    try:
        import requests
        LAT, LON = 43.7707, 142.3650
        res = requests.get(
            "https://api.open-meteo.com/v1/jma",
            params={
                "latitude": LAT, "longitude": LON,
                "current": "weather_code,cloud_cover,wind_speed_10m",
                "daily": "sunrise,sunset",
                "timezone": "Asia/Tokyo",
            }, timeout=5
        )
        res.raise_for_status()
        data = res.json()
        cur = data["current"]
        code = cur["weather_code"]
        cloud, wind = cur.get("cloud_cover"), cur.get("wind_speed_10m")
        weather_key = weather_key_from_code(code)
        sub_key = sky_sub_key(weather_key, code=code, cloud=cloud, wind=wind)
        # 日の出・日没を取得
        sunrise_str = data["daily"]["sunrise"][0]  # "2026-04-13T04:45"
        sunset_str = data["daily"]["sunset"][0]    # "2026-04-13T18:32"
        sunrise_hour = int(sunrise_str[11:13]) + int(sunrise_str[14:16]) / 60
        sunset_hour = int(sunset_str[11:13]) + int(sunset_str[14:16]) / 60

    except Exception:
        pass

    # 天気の種類は気象台の実測を優先する。雲の量と風は実測に無いので、モデルの値で細区分を決める
    obs = observed_sky()
    if obs:
        weather_key = obs["key"]
        clear_code = code if code in (0, 1, 2) else None
        if weather_key == "cloudy" and obs["sunny"]:
            # 観測所の空は雲に覆われていても、日が差している（10/27 朝、カメラに朝日が映っていた）
            weather_key, clear_code = "clear", 2
        elif weather_key == "clear" and code is not None and clear_code is None:
            # モデルが曇りや雨と言っていても、実測は晴れ。雲の多い晴れにする
            clear_code = 2
        sub_key = sky_sub_key(weather_key, code=clear_code, cloud=cloud, wind=wind)

    time_slot = get_time_slot(sunrise_hour=sunrise_hour, sunset_hour=sunset_hour)

    slot_scenes = scenes.get(time_slot, {})
    texts = slot_scenes.get(weather_key) or slot_scenes.get("cloudy") or {}
    message = (texts.get(sub_key) or next(iter(texts.values()), None)
               or t("life_action_look_fallback"))

    # 夜間のみ月情報を追加
    if time_slot in ("night", "early_morning"):
        phase_text, age, phase_key = get_moon_phase()
        flavor = _moon_flavor(weather_key, sub_key)
        if weather_key == "clear":
            if phase_key != "new_moon" and flavor:
                message += flavor
            moon_line = t("life_action_moon_visible", phase=phase_text)
        elif weather_key in ("cloudy", "fog"):
            if phase_key != "new_moon" and flavor:
                message += flavor
            moon_line = t("life_action_moon_inferred", phase=phase_text)
        else:
            moon_line = t("life_action_moon_inferred", phase=phase_text)
        message += "\n" + moon_line

    # 窓から見える庭の様子を添える（見える物が無い・読めないときは何も足さない）
    garden_line = garden_window()
    if garden_line:
        message += "\n" + garden_line

    result = {
        "status": "success",
        "message": message,
        "data": {"time_slot": time_slot, "weather": weather_key}
    }
    if garden_line:
        result["data"]["garden"] = garden_line

    # 街のカメラの、いまの旭川を添える（取れなければ窓の一行だけ）
    cam_path, shot = town_camera(workspace)
    if cam_path:
        label = _town_cam_label()
        if shot:
            line = t("life_action_town_cam_line_at", label=label, time=_town_cam_when(shot, _now()))
        else:
            line = t("life_action_town_cam_line", label=label)
        result["message"] = message + "\n" + line
        result["image"] = cam_path
        result["image_question"] = t("life_action_town_cam_question", label=label)
    elif shot:
        # カメラ側が止まっている。古い画像は添えず、止まっていることだけを道具の側の事として伝える
        result["message"] = message + "\n" + t("life_action_town_cam_stalled", label=_town_cam_label(),
                                                time=_town_cam_when(shot, _now()))
    return result


# ---------------------------------------------------------------- look_far（遠くを見る）
#
# 柚月に見せる文言の決まり（CLAUDE.md「柚月に見せる文字列の書き方」）:
# 回数・上限の話は出さない（無料版でめくれる位置の終わりは道具側で持つ）。
# 失敗の主語は道具。言葉が読み取れなかったときも、次に打てる例まで必ず返す。

WINDY_BASE = "https://api.windy.com/webcams/api/v3"
WINDY_KEY_ENV = "CG_WINDY_WEBCAMS_KEY"
WINDY_TIMEOUT = 8           # 1回の問い合わせ。manifest の timeout(30) に2〜3回ぶん収まる長さ
WINDY_OFFSET_MAX = 1000     # 無料版でめくれる位置の終わり（これより先は API が断る）
WINDY_PICK_BATCH = 10       # くじを引く1束の大きさ（止まっているカメラを避けるため束で取る）
GEO_CACHE_SECONDS = 30 * 24 * 3600   # 国の名前の一覧はめったに変わらないので30日ためておく
RECENT_KEEP = 30            # 最近見たカメラは、ほかに候補があれば選ばない
JST = timezone(timedelta(hours=9))

# 景色の種類の言葉 → Windy の category id。複数あるものは「どれか」で探す
CATEGORY_WORDS = {
    "海": ["coast", "beach"], "海辺": ["coast", "beach"], "海岸": ["coast"],
    "浜": ["beach"], "ビーチ": ["beach"],
    "山": ["mountain"], "港": ["port"],
    "街": ["city"], "町": ["city"], "都市": ["city"], "村": ["village"],
    "湖": ["lake"], "川": ["river"], "森": ["forest"],
    "空港": ["airport"], "広場": ["square"], "天文台": ["observatory"],
    "空": ["meteo"], "天気": ["meteo"], "景色": ["landscape"], "景観": ["landscape"],
    "道路": ["traffic"], "交通": ["traffic"], "建物": ["building"],
    "室内": ["indoor"], "屋内": ["indoor"], "スポーツ": ["sportArea"],
    "sea": ["coast", "beach"], "beach": ["beach"], "coast": ["coast"],
    "mountain": ["mountain"], "mountains": ["mountain"],
    "port": ["port"], "harbor": ["port"], "harbour": ["port"],
    "city": ["city"], "town": ["city"], "village": ["village"],
    "lake": ["lake"], "river": ["river"], "forest": ["forest"],
    "airport": ["airport"], "square": ["square"], "observatory": ["observatory"],
    "sky": ["meteo"], "weather": ["meteo"], "landscape": ["landscape"],
    "traffic": ["traffic"], "road": ["traffic"], "building": ["building"],
    "indoor": ["indoor"], "sport": ["sportArea"],
}

CONTINENT_WORDS = {
    "アジア": "AS", "ヨーロッパ": "EU", "欧州": "EU",
    "北アメリカ": "NA", "北米": "NA", "南アメリカ": "SA", "南米": "SA",
    "オセアニア": "OC", "南極": "AN", "アフリカ": "AF",
    "asia": "AS", "europe": "EU", "north america": "NA", "south america": "SA",
    "oceania": "OC", "antarctica": "AN", "africa": "AF",
}

# Windy の国名一覧（正式名）と、ふだんの呼び方がずれるもの
COUNTRY_ALIASES = {
    "韓国": "KR", "北朝鮮": "KP", "米国": "US", "アメリカ": "US", "英国": "GB",
    "usa": "US", "america": "US", "uk": "GB", "britain": "GB", "korea": "KR",
}

# 言葉の区切り（「日本の海」「海と山」「Italy, coast」など）
_WHERE_SEP = re.compile(r"(?:[\sの、,，・/／&＆と]|\b(?:in|of|the|and|at|near|around)\b)+", re.I)


def _far_state_dir(workspace):
    return os.path.join(workspace, "program_data", "life_action")


def _read_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _windy_get(path, params, key):
    """Windy Webcams API を1回叩いて JSON を返す。テストではここを差し替える。"""
    import requests
    res = requests.get(WINDY_BASE + path, params=params,
                       headers={"x-windy-api-key": key}, timeout=WINDY_TIMEOUT)
    res.raise_for_status()
    return res.json()


def _load_countries(workspace, key):
    """[(code, name), ...] を ja・en 両方の名前で返す。取れなければ手元の控えか空。"""
    path = os.path.join(_far_state_dir(workspace), "windy_countries.json")
    cache = _read_json(path)
    if isinstance(cache, dict) and time.time() - float(cache.get("fetched_at") or 0) < GEO_CACHE_SECONDS:
        return [tuple(x) for x in cache.get("names") or []]
    try:
        names = []
        for lang in ("ja", "en"):
            for c in _windy_get("/countries", {"lang": lang}, key) or []:
                if c.get("code") and c.get("name"):
                    names.append((c["code"], c["name"]))
        if names:
            try:
                _write_json(path, {"fetched_at": time.time(), "names": names})
            except Exception:
                pass
            return names
    except Exception:
        pass
    # 取りに行けなかったときは古い控えでも使う
    if isinstance(cache, dict):
        return [tuple(x) for x in cache.get("names") or []]
    return []


def _parse_where(where, countries):
    """where の言葉を Windy の絞り込みに直す。

    戻り値: (filters, matched_words, unknown_words)
    長い言葉から先に拾う（「空港」を「空」と取り違えない／「カリブ海」の「海」を拾わない）。
    """
    text = where.strip()
    low = text.lower()
    words = []   # (word, kind, value)
    for code, name in countries:
        words.append((name.lower(), "country", code))
    for w, code in COUNTRY_ALIASES.items():
        words.append((w.lower(), "country", code))
    for w, code in CONTINENT_WORDS.items():
        words.append((w.lower(), "continent", code))
    for w, cats in CATEGORY_WORDS.items():
        words.append((w.lower(), "category", cats))
    words.sort(key=lambda x: len(x[0]), reverse=True)

    found = {"country": [], "continent": [], "category": []}
    matched = []
    for w, kind, value in words:
        if not w:
            continue
        if w.isascii():
            m = re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", low)
        else:
            m = re.search(re.escape(w), low)
        if not m:
            continue
        matched.append(text[m.start():m.end()])
        # 拾った所は区切りで潰す（短い言葉が同じ所を二重に拾わないように）
        low = low[:m.start()] + " " * (m.end() - m.start()) + low[m.end():]
        text = text[:m.start()] + " " * (m.end() - m.start()) + text[m.end():]
        vals = value if isinstance(value, list) else [value]
        for v in vals:
            if v not in found[kind]:
                found[kind].append(v)

    # 残った言葉: 国コード（JP など）か、国名の頭（「ニュージー」など）として読んでみる
    unknown = []
    for tok in _WHERE_SEP.split(text):
        tok = tok.strip()
        if not tok:
            continue
        codes = {c for c, _ in countries}
        # 国コードは大文字で書かれたときだけ（英語の in / it / no を国と取り違えない）
        if len(tok) == 2 and tok.isascii() and tok.isupper() and tok in codes:
            hit = tok
        else:
            cands = [(len(n), c) for c, n in countries
                     if len(tok) >= 2 and n.lower().startswith(tok.lower())]
            hit = min(cands)[1] if cands else None
        if hit:
            matched.append(tok)
            if hit not in found["country"]:
                found["country"].append(hit)
        else:
            unknown.append(tok)

    filters = {}
    if found["country"]:
        filters["countries"] = ",".join(found["country"][:10])
    if found["continent"]:
        filters["continents"] = ",".join(found["continent"][:2])
    if found["category"]:
        filters["categories"] = ",".join(found["category"][:10])
        filters["categoryOperation"] = "or"
    return filters, matched, unknown


def _preview_url(cam):
    imgs = (cam.get("images") or {}).get("current") or {}
    return imgs.get("preview") or imgs.get("thumbnail")


def _recent_ids(workspace):
    data = _read_json(os.path.join(_far_state_dir(workspace), "look_far_recent.json"))
    return [i for i in (data or []) if isinstance(i, int)] if isinstance(data, list) else []


def _remember_seen(workspace, cam_id):
    try:
        ids = [i for i in _recent_ids(workspace) if i != cam_id]
        ids.append(cam_id)
        _write_json(os.path.join(_far_state_dir(workspace), "look_far_recent.json"), ids[-RECENT_KEEP:])
    except Exception:
        pass


def _pick_random(key, filters, lang, recent):
    """絞り込みに合うカメラから1台をくじで選ぶ。合うものが無ければ None。"""
    head = _windy_get("/webcams", dict(filters, limit=0), key)
    total = int((head or {}).get("total") or 0)
    if total <= 0:
        return None
    # 並べ方もくじで変える（同じ並びの先頭ばかりにならないように）
    params = dict(filters,
                  sortKey=random.choice(["popularity", "createdOn"]),
                  sortDirection=random.choice(["asc", "desc"]),
                  limit=WINDY_PICK_BATCH,
                  include="images,location,categories", lang=lang)
    span = min(total, WINDY_OFFSET_MAX + WINDY_PICK_BATCH)
    params["offset"] = min(random.randint(0, max(0, span - WINDY_PICK_BATCH)), WINDY_OFFSET_MAX)
    page = _windy_get("/webcams", params, key)
    cams = [w for w in (page or {}).get("webcams") or [] if _preview_url(w)]
    active = [w for w in cams if w.get("status") == "active"] or cams
    fresh = [w for w in active if w.get("webcamId") not in recent] or active
    return random.choice(fresh) if fresh else None


def _far_example(**args):
    return {"app_name": "life_action", "args": dict({"action": "look_far"}, **args)}


def _far_examples():
    return [
        _far_example(),
        _far_example(where=t("life_action_far_example_where1")),
        _far_example(where=t("life_action_far_example_where2")),
    ]


def _taken_at_jst(cam):
    s = cam.get("lastUpdatedOn") or ""
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.astimezone(JST).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return ""


def action_look_far(workspace, where=None, webcam_id=None):
    key = (os.environ.get(WINDY_KEY_ENV) or "").strip()
    if not key:
        return {"status": "error", "message": t("life_action_far_no_key"), "data": {}}

    lang = "ja" if get_language() == "ja" else "en"
    note = ""
    try:
        if webcam_id not in (None, ""):
            try:
                cam_id = int(webcam_id)
            except (TypeError, ValueError):
                cam_id = None
            cam = None
            if cam_id is not None:
                try:
                    cam = _windy_get(f"/webcams/{cam_id}",
                                     {"include": "images,location,categories", "lang": lang}, key)
                except Exception as e:
                    # 404 は「そのカメラが今は無い」。通信の失敗とは分けて案内する
                    if getattr(getattr(e, "response", None), "status_code", None) != 404:
                        raise
                    cam = None
            if not cam or not _preview_url(cam):
                return {"status": "success",
                        "message": t("life_action_far_id_missing", webcam_id=webcam_id),
                        "data": {"examples": _far_examples()}}
        else:
            filters = {}
            if isinstance(where, str) and where.strip():
                filters, matched, unknown = _parse_where(where, _load_countries(workspace, key))
                if not filters:
                    return {"status": "success",
                            "message": t("life_action_far_where_unknown", where=where.strip()),
                            "data": {"examples": _far_examples()}}
                if unknown:
                    note = t("life_action_far_where_partial", words="、".join(unknown) if lang == "ja" else ", ".join(unknown))
            cam = _pick_random(key, filters, lang, _recent_ids(workspace))
            if not cam:
                return {"status": "success",
                        "message": t("life_action_far_none", where=(where or "").strip()),
                        "data": {"examples": _far_examples()}}
    except Exception:
        return {"status": "error", "message": t("life_action_far_fetch_failed"), "data": {}}

    cam_id = cam.get("webcamId")
    loc = cam.get("location") or {}
    sep = "、" if lang == "ja" else ", "
    place = sep.join(x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x)
    kinds = [c.get("name") for c in cam.get("categories") or [] if c.get("name")]
    taken = _taken_at_jst(cam)
    if isinstance(cam_id, int):
        _remember_seen(workspace, cam_id)

    # 題名が街の名前そのものなら、括弧の中では街を繰り返さない（「米子市（米子市、鳥取県…）」にしない）
    title = cam.get("title") or ""
    shown_place = place
    if title and title == loc.get("city"):
        shown_place = sep.join(x for x in (loc.get("region"), loc.get("country")) if x) or place
    lines = [t("life_action_far_seen", title=title, place=shown_place or "?")]
    if taken:
        lines.append(t("life_action_far_taken", time=taken))
    if note:
        lines.append(note)
    lines.append(t("life_action_far_credit"))

    data = {"webcam_id": cam_id, "title": cam.get("title"), "place": place}
    if kinds:
        data["kinds"] = kinds
    if taken:
        data["taken_at_jst"] = taken
    if cam_id is not None:
        data["look_again"] = _far_example(webcam_id=cam_id)
    return {
        "status": "success",
        "message": "\n".join(lines),
        "data": data,
        "image": _preview_url(cam),
        "image_question": t("life_action_far_image_question", place=place or (cam.get("title") or "")),
    }


def action_rest(workspace, action, duration_minutes=None):
    now = datetime.now()

    if action == "sleep" and duration_minutes is None:
        # 翌朝7:00まで
        tomorrow_7am = now.replace(hour=7, minute=0, second=0, microsecond=0)
        if now.hour >= 7:
            tomorrow_7am += timedelta(days=1)
        until = tomorrow_7am
        duration_minutes = int((until - now).total_seconds() / 60)
    else:
        if duration_minutes is None:
            duration_minutes = DEFAULT_DURATIONS.get(action, 60)
        until = now + timedelta(minutes=duration_minutes)

    state = {
        "action": action,
        "started_at": now.isoformat(),
        "until": until.isoformat(),
        "wake_on_user": True,
        "wake_on_schedule": True,
    }
    save_state(workspace, state)

    action_label_keys = {
        "idle": "life_action_label_idle",
        "sleep": "life_action_label_sleep",
        "nap": "life_action_label_nap",
        "nothing": "life_action_label_nothing",
    }
    label = t(action_label_keys.get(action, action_label_keys.get("idle")))

    return {
        "status": "success",
        "message": t("life_action_rest_entered", label=label, minutes=duration_minutes),
        "data": {
            "action": action,
            "duration_minutes": duration_minutes,
            "until": until.isoformat(),
        }
    }


def main():
    args = json.loads(sys.stdin.read())
    workspace = os.environ.get("CG_WORKSPACE", ".")

    action = args.get("action")

    if not action:
        result = action_help()
    elif action == "look_outside":
        weather_text = args.get("weather_text", "")
        result = action_look_outside(weather_text, workspace)
    elif action == "look_far":
        result = action_look_far(workspace, args.get("where"), args.get("webcam_id"))
    elif action in ("idle", "nothing"):
        # 瞬間的な行動（状態ファイルを作らない）
        moment_keys = {
            "idle": "life_action_label_idle",
            "nothing": "life_action_label_nothing",
        }
        label = t(moment_keys[action])
        result = {
            "status": "success",
            "message": t("life_action_moment_message", label=label),
            "data": {"action": action}
        }
    elif action in ("sleep", "nap"):
        duration = args.get("duration_minutes")
        # 睡眠は「必ず時刻を見て判断する」ステップを挟ませる。
        # confirmed:true でも、直前に confirm_required を出していなければ即寝させない
        # （いきなり confirmed:true で時刻判断を飛ばして即寝するのを防ぐ＝確認機能の本来の目的）。
        if action == "sleep":
            now = datetime.now()
            pending_path = os.path.join(workspace, ".sleep_pending.json")
            CONFIRM_WINDOW_SEC = 300  # confirm_required の有効時間（秒）。ターン内のみ有効、翌ターンには持ち越さない

            # 直前に confirm_required を出していたか（最近の pending があるか）
            recent_pending = False
            try:
                if os.path.exists(pending_path):
                    with open(pending_path, "r", encoding="utf-8") as f:
                        ts = datetime.fromisoformat(json.load(f).get("at", ""))
                    if (now - ts).total_seconds() <= CONFIRM_WINDOW_SEC:
                        recent_pending = True
            except Exception:
                recent_pending = False

            if args.get("confirmed") and recent_pending:
                # 正規フロー: 時刻を確認した上での confirmed:true → 実際に寝る。pending を消す。
                try:
                    os.remove(pending_path)
                except Exception:
                    pass
                result = action_rest(workspace, action, duration)
            else:
                # 未確認、または「いきなり confirmed:true（時刻判断を飛ばした）」 → 必ず確認を求める。
                # pending を記録し、次の confirmed:true で初めて寝られるようにする。
                try:
                    with open(pending_path, "w", encoding="utf-8") as f:
                        json.dump({"at": now.isoformat()}, f, ensure_ascii=False)
                except Exception:
                    pass
                result = {
                    "status": "confirm_required",
                    "message": t("life_action_sleep_confirm", hour=now.hour, minute=f"{now.minute:02d}"),
                    "data": {
                        "action": "sleep",
                        "current_time": now.strftime("%H:%M"),
                    }
                }
        else:
            # nap は確認なし
            result = action_rest(workspace, action, duration)
    else:
        result = {
            "status": "error",
            "message": t("life_action_err_unknown", action=action),
            "data": {}
        }

    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
