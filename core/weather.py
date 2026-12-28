import requests
import time
from datetime import datetime, timedelta, timezone
from core.i18n import t

# 旭川の設定
LAT = 43.7707
LON = 142.3650
JMA_CITY_CODE = "012010"

METEO_URL = "https://api.open-meteo.com/v1/jma"
JMA_URL = f"https://weather.tsukumijima.net/api/forecast/city/{JMA_CITY_CODE}"

# WMO 気象コード → i18n キー名のマッピング。表示文字列は t() で言語別に解決する。
_WMO_KEYS = {
    0: "wx_clear", 1: "wx_sunny", 2: "wx_partly_cloudy", 3: "wx_cloudy",
    45: "wx_fog", 48: "wx_freezing_fog",
    51: "wx_drizzle_light", 53: "wx_drizzle", 55: "wx_drizzle_heavy",
    61: "wx_rain_light", 63: "wx_rain", 65: "wx_rain_heavy",
    71: "wx_snow_light", 73: "wx_snow", 75: "wx_snow_heavy", 77: "wx_snow_grains",
    80: "wx_shower_light", 81: "wx_shower", 82: "wx_shower_violent",
    85: "wx_snow_shower_light", 86: "wx_snow_shower_violent",
    95: "wx_thunderstorm", 96: "wx_thunderstorm_hail", 99: "wx_thunderstorm_hail_heavy",
}

def _wmo_label(code) -> str:
    key = _WMO_KEYS.get(code)
    return t(key) if key else t("wx_unknown")


# ---- 「現在の空」「現在○℃」は、窓（life_action の外を見る）と同じ気象台の実測から決める ----
# 2026-11-24 カノン決定。それまでは予報モデル（open-meteo）の値で、窓・庭（どちらも実測）と食い違っていた
# （11/06〜11/23 の 409 時間で天気の種類が一致したのは 41%）。予報（今日の天気・最高/最低）は予報のまま。
# 決め方は programs/life_action/main.py の observed_sky と action_look_outside の後半を写したもの。
# サテライトから import はしない（core とサテライトは別々に持つ）。窓の決め方を変えたら、ここも合わせること。
# 実測が取れない・古いときは、これまでどおりモデルの値を出す。
JST = timezone(timedelta(hours=9))
AMEDAS_BASE = "https://www.jma.go.jp/bosai/amedas/data"
AMEDAS_STATION = "12442"   # 旭川。天気を観測しているのは気象台・測候所だけ
AMEDAS_TIMEOUT = 5
AMEDAS_FRESH_SECONDS = 90 * 60   # 天気は毎正時に1回。発表の遅れを見込み、これより古ければ使わない
AMEDAS_HEAVY_RAIN_MM = 2.5       # 1時間にこれ以上の雨は「強い雨」
AMEDAS_UA = "CrescentGrove/1.0"
# 気象庁の天気の番号 → 窓と同じ天気キー（みぞれは気象庁が雪として数えるので雪）
AMEDAS_WEATHER_KEYS = {
    0: "clear", 1: "cloudy", 2: "fog", 3: "fog",
    4: "rain", 5: "rain", 6: "rain", 7: "rain", 8: "rain",
    9: "snow", 10: "snow", 11: "snow", 12: "snow",
    13: "heavy_rain", 14: "snow",
    15: "thunder", 16: "thunder",
}
# 正時の天気のあとに出た10分ごとの実測で、いまの空に寄せる（2026-12-07。窓の refine_with_recent と同じ）。
# 天気は毎正時に1回で発表も遅れるので、そのままだと正時の少しあとは1時間前の空になる。
AMEDAS_FOG_VISIBILITY_M = 1000   # 見通しがこれ未満で降っていなければ霧
AMEDAS_SNOW_TEMP_C = 2.0         # 正時のあとに降り出したとき、気温がこれ未満なら雪、以上なら雨
AMEDAS_VIS_STREAK = 2            # 霧かどうかは、見通しが2回（20分）続けて同じ側のときだけ決める
AMEDAS_FALLING_KEYS = ("rain", "heavy_rain", "snow", "thunder")
# 晴れ以外の天気キー → 表示の i18n キー（晴れは窓と同じく雲の量で快晴/晴れ/一部曇りに分ける）
_KEY_LABELS = {
    "cloudy": "wx_cloudy", "fog": "wx_fog", "rain": "wx_rain", "heavy_rain": "wx_rain_heavy",
    "snow": "wx_snow", "thunder": "wx_thunderstorm",
}


def _now():
    """いまの時刻（JST）。テストではここを差し替える。"""
    return datetime.now(JST)


def _amedas_get(path):
    """気象庁のアメダスのデータを取る。テストではここを差し替える。"""
    res = requests.get(f"{AMEDAS_BASE}/{path}", timeout=AMEDAS_TIMEOUT, headers={"User-Agent": AMEDAS_UA})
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
    """正時の天気を、そのあとの10分ごとの見通し・降水でいまの空に寄せる（窓の同名の関数を写したもの）"""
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
    """気象台がいま観測している空。{"key", "sunny", "temp"} か None（窓の observed_sky と同じ決め方＋気温）"""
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
        sun = _amedas_value(last, "sun10m")
        temp = next((_amedas_value(r, "temp") for _, r in reversed(timed) if _amedas_value(r, "temp") is not None), None)
        return {"key": key, "sunny": bool(sun and sun > 0), "temp": temp}
    except Exception as e:
        print(f"[Weather] アメダス取得失敗: {e}")
        return None


def observed_label(obs, model_code=None) -> str:
    """実測の空 → 「現在の空」の語。晴れの分け方は窓と同じ（モデルが晴れの番号ならそれ、ほかは雲の多い晴れ）"""
    key = obs["key"]
    clear_code = model_code if model_code in (0, 1, 2) else None
    if key == "cloudy" and obs.get("sunny"):
        # 観測所の空は雲に覆われていても、日が差している（窓は雲の多い晴れの文を返す）
        key, clear_code = "clear", 2
    elif key == "clear" and model_code is not None and clear_code is None:
        clear_code = 2
    if key == "clear":
        return _wmo_label(clear_code if clear_code is not None else 1)
    return t(_KEY_LABELS.get(key, "wx_cloudy"))


_cache = {"data": None, "updated_at": 0}
CACHE_TTL = 600  # 10分（窓は開けるたびに取り直すので、ずれる時間を短くする。以前は30分）


def fetch_weather() -> dict:
    """天気情報を取得して辞書で返す"""
    result = {}
    model_code = None

    try:
        meteo_res = requests.get(METEO_URL, params={
            "latitude": LAT, "longitude": LON,
            "current_weather": True,
            "daily": "temperature_2m_max,temperature_2m_min,weathercode",
            "timezone": "Asia/Tokyo",
            "forecast_days": 1,
        }, timeout=5)
        meteo_res.raise_for_status()
        meteo = meteo_res.json()

        current = meteo["current_weather"]
        daily = meteo["daily"]

        model_code = current["weathercode"]
        result["current_temp"] = current["temperature"]
        result["current_weather"] = _wmo_label(model_code)
        result["today_max"] = daily["temperature_2m_max"][0]
        result["today_min"] = daily["temperature_2m_min"][0]
    except Exception as e:
        print(f"[Weather] Open-Meteo取得失敗: {e}")

    # 「現在の空」「現在○℃」は実測を優先する（取れなければ上のモデルの値のまま）
    obs = observed_sky()
    if obs:
        result["current_weather"] = observed_label(obs, model_code)
        if obs.get("temp") is not None:
            result["current_temp"] = obs["temp"]

    try:
        jma_res = requests.get(JMA_URL, timeout=5)
        jma_res.raise_for_status()
        jma = jma_res.json()
        result["today_forecast"] = jma["forecasts"][0]["telop"]
    except Exception as e:
        print(f"[Weather] JMA取得失敗: {e}")

    return result


def get_weather_string() -> str:
    """キャッシュ付きで天気情報文字列を返す"""
    now = time.time()
    if _cache["data"] is None or now - _cache["updated_at"] > CACHE_TTL:
        new_data = fetch_weather()
        if new_data:  # 取得成功時のみキャッシュ更新
            _cache["data"] = new_data
            _cache["updated_at"] = now
        elif _cache["data"] is None:
            return ""  # 初回取得失敗時は空文字
        # 失敗時は前回キャッシュをそのまま使う
    w = _cache["data"]
    if not w:
        return ""
    parts = []
    if "today_forecast" in w:
        parts.append(t("wx_today", weather=w['today_forecast']))
    elif "current_weather" in w:
        parts.append(t("wx_today", weather=w['current_weather']))
    if "today_max" in w and "today_min" in w:
        parts.append(t("wx_high_low", high=w['today_max'], low=w['today_min']))
    if "current_temp" in w:
        parts.append(t("wx_current_temp", temp=w['current_temp']))
    if "current_weather" in w:
        parts.append(t("wx_current_sky", sky=w['current_weather']))
    return "  ".join(parts)
