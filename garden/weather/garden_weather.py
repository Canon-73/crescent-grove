# garden: 庭の天気。柚月の窓（CG の life_action「外を見る」）と同じ決め方で、旭川のいまの空を
# worlds/garden/assets/weather.json に書く。庭のサーバ（8280）がそのまま配り、renderer が読む。
#   python garden_weather.py            1回だけ取って書く
#   python garden_weather.py --loop 600 10分おきに取り続ける
#   python garden_weather.py --set rain [--cloud 95 --wind 20 --wind-dir 270]  確かめ用に天気を決め打ちで書く
#                            [--snow-depth 30 --temp -5 --sunny]               （積雪 cm・気温・日が差しているか）
#
# 書いた天気は、庭の本体（main.lua）にも渡す。Lua はファイルを読めないので、庭のサーバの保存庫
# （worlds/garden/.clawblox/local-8280.db の data_stores。store "garden"）に同じ値を書き、main.lua がそれを読む。
# 庭のサーバは起動のたびに game_id が変わるので、main.lua が起動時に書く "boot" の行で今の game_id を見つける。
# 起動し直しを見つけたら、前の起動の雪玉（"snow"）を今の起動へ写す（雪玉・雪だるまを庭に残すため）。
# 取った天気は毎回、時刻付きで weather_history.jsonl に足す（消さない）。雪玉が溶けるのはこの記録で数えるので、
# 足すたびに保存庫の "weather_log" も書き直す（start_garden.write_weather_log）。
# --set の決め打ちは記録に足さない（本番の記録を汚さないため）。GARDEN_WEATHER_HISTORY で置き場を変えたときだけ足す。
#
# 決め方（programs/life_action/main.py の observed_sky / sky_sub_key と同じ。庭は CG の外なので写して持つ）:
# - 天気の種類は気象台の実測（アメダス 12442 旭川の毎正時の「天気」）を優先し、取れない・古いときは予報モデル（open-meteo JMA）
# - 雲の量と風は実測に無いので、モデルの値を使う
#
# 場所は環境変数で変えられる（無ければ旭川のまま。配布版は core/garden_launcher.py が config.yaml の garden.place から渡す）:
#   GARDEN_LAT / GARDEN_LON        緯度・経度
#   GARDEN_AMEDAS_STATION          アメダスの地点番号（空にすると実測を見ず、予報モデルだけで決める。日本の外ならこれ）
#   GARDEN_WEATHER_MODEL           open-meteo の予報モデル（既定 jma＝日本の気象庁。日本の外は forecast）
#   GARDEN_TZ_OFFSET               時差（時間。既定 9）。fetched_at の時刻の表し方だけに使う
#   GARDEN_WORLD / GARDEN_PORT     庭の世界の置き場・庭のポート（weather.json と保存庫の場所）
import argparse
import json
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import start_garden  # noqa: E402  前の起動の写し方（carry_keys）を共有する
from datetime import datetime, timedelta, timezone

import requests

JST = timezone(timedelta(hours=float(os.environ.get("GARDEN_TZ_OFFSET") or 9)))  # 名前は旭川のときのまま（時差は場所に従う）
LAT = float(os.environ.get("GARDEN_LAT") or 43.7707)
LON = float(os.environ.get("GARDEN_LON") or 142.3650)
UA = "CrescentGrove-garden_lab/0.1"
WORLD = start_garden.WORLD
PORT = int(os.environ.get("GARDEN_PORT") or 8280)
OUT = os.path.join(WORLD, "assets", "weather.json")
GARDEN_DB = os.path.join(WORLD, ".clawblox", f"local-{PORT}.db")
WEATHER_MODEL = (os.environ.get("GARDEN_WEATHER_MODEL") or "jma").strip()
GARDEN_STORE = "garden"
BOOT_CHECK_SECONDS = 20

THICK_CLOUD = 90
WIND_KMH = 6.0
AMEDAS_BASE = "https://www.jma.go.jp/bosai/amedas/data"
AMEDAS_STATION = (os.environ.get("GARDEN_AMEDAS_STATION", "12442") or "").strip()  # 空なら実測を見ない
AMEDAS_FRESH_SECONDS = 90 * 60
AMEDAS_HEAVY_RAIN_MM = 2.5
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
KEYS =("clear", "cloudy", "fog", "rain", "heavy_rain", "snow", "thunder")


def weather_key_from_code(code):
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


def sky_sub_key(key, code=None, cloud=None, wind=None):
    windy = "wind" if wind is not None and wind >= WIND_KMH else "calm"
    if key == "clear":
        return f"{ {0: 'few', 1: 'some', 2: 'many'}.get(code, 'some') }_{windy}"
    if key == "cloudy":
        return f"{'thick' if cloud is not None and cloud >= THICK_CLOUD else 'thin'}_{windy}"
    if key in ("rain", "heavy_rain", "snow"):
        return windy
    return None


def _amedas_value(row, key):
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


def _amedas_get(path):
    res = requests.get(f"{AMEDAS_BASE}/{path}", timeout=5, headers={"User-Agent": UA})
    res.raise_for_status()
    return res


def observed_sky():
    """気象台がいま観測している空。{"key", "sunny", "snow_depth_cm", "at"} か None"""
    if not AMEDAS_STATION:
        return None
    try:
        latest = datetime.fromisoformat(_amedas_get("latest_time.txt").text.strip()).astimezone(JST)
        rows = {}
        for back in (0, 3):
            t0 = latest - timedelta(hours=back)
            data = _amedas_get(f"point/{AMEDAS_STATION}/{t0:%Y%m%d}_{t0.hour // 3 * 3:02d}.json").json()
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
        if (datetime.now(JST) - at).total_seconds() > AMEDAS_FRESH_SECONDS:
            return None
        key = refine_with_recent(AMEDAS_WEATHER_KEYS[_amedas_value(row, "weather")], at_key, timed)
        last = timed[-1][1]
        if key == "rain" and (_amedas_value(last, "precipitation1h") or 0) >= AMEDAS_HEAVY_RAIN_MM:
            key = "heavy_rain"
        sun = _amedas_value(last, "sun10m")
        snow_depth = next((_amedas_value(r, "snow") for _, r in reversed(timed) if _amedas_value(r, "snow") is not None), None)
        temp = next((_amedas_value(r, "temp") for _, r in reversed(timed) if _amedas_value(r, "temp") is not None), None)
        return {"key": key, "sunny": bool(sun and sun > 0), "snow_depth_cm": snow_depth, "temp_c": temp, "at": at.isoformat()}
    except Exception as e:
        print(f"アメダスが取れませんでした: {e}", file=sys.stderr)
        return None


def model_sky():
    try:
        current = "weather_code,cloud_cover,wind_speed_10m,wind_direction_10m,temperature_2m"
        if not AMEDAS_STATION:
            current += ",snow_depth"  # 積雪の実測が無い場所では、モデルの積雪の深さ（m）を使う
        res = requests.get(f"https://api.open-meteo.com/v1/{WEATHER_MODEL}", params={
            "latitude": LAT, "longitude": LON,
            "current": current,
            "timezone": "Asia/Tokyo" if WEATHER_MODEL == "jma" else "auto",
        }, timeout=5, headers={"User-Agent": UA})
        res.raise_for_status()
        return res.json()["current"]
    except Exception as e:
        print(f"open-meteo が取れませんでした: {e}", file=sys.stderr)
        return None


def current_weather():
    cur = model_sky() or {}
    code = cur.get("weather_code")
    cloud = cur.get("cloud_cover")
    wind = cur.get("wind_speed_10m")
    key = weather_key_from_code(code) if code is not None else "clear"
    source = "model" if cur else "none"
    sub = sky_sub_key(key, code=code, cloud=cloud, wind=wind)
    obs = observed_sky()
    snow_depth = None
    if not AMEDAS_STATION and isinstance(cur.get("snow_depth"), (int, float)):
        snow_depth = round(cur["snow_depth"] * 100, 1)  # m → cm（実測を見ない場所だけ）
    temp = cur.get("temperature_2m")
    sunny = None
    if obs:
        if obs["temp_c"] is not None:
            temp = obs["temp_c"]
        sunny = obs["sunny"]
        source = "amedas"
        key = obs["key"]
        snow_depth = obs["snow_depth_cm"]
        clear_code = code if code in (0, 1, 2) else None
        if key == "cloudy" and obs["sunny"]:
            key, clear_code = "clear", 2
        elif key == "clear" and code is not None and clear_code is None:
            clear_code = 2
        sub = sky_sub_key(key, code=clear_code, cloud=cloud, wind=wind)
    return {
        "key": key, "sub": sub, "cloud": cloud, "wind_kmh": wind, "wind_dir": cur.get("wind_direction_10m"),
        "snow_depth_cm": snow_depth, "temp_c": temp, "sunny": sunny,
        "source": source, "fetched_at": datetime.now(JST).isoformat(timespec="seconds"),
    }


def append_history(data):
    """天気の記録に1件足す（溶け方に要る値だけ）"""
    rec = {"t": data["fetched_epoch"], "key": data.get("key"), "temp_c": data.get("temp_c"), "sunny": data.get("sunny"),
           "snow_depth_cm": data.get("snow_depth_cm"), "cloud": data.get("cloud"), "source": data.get("source")}
    with open(start_garden.HISTORY, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def write(data, record=True):
    data.setdefault("fetched_epoch", int(time.time()))  # 庭の本体（Lua）が古さを測るため
    if record:
        try:
            append_history(data)
        except Exception as e:
            print(f"天気の記録に足せませんでした: {e}", file=sys.stderr)
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, OUT)
    print(json.dumps(data, ensure_ascii=False))
    push_to_garden(data)


def _garden_db():
    if not os.path.exists(GARDEN_DB):
        return None
    return sqlite3.connect(GARDEN_DB, timeout=5)


def current_game_id(con):
    """いま動いている庭の game_id（main.lua が起動時に書く "boot" の行のうち一番新しいもの）"""
    row = con.execute(
        "SELECT game_id FROM data_stores WHERE store_name = ? AND key = 'boot' ORDER BY updated_at DESC, rowid DESC LIMIT 1",
        (GARDEN_STORE,),
    ).fetchone()
    return row[0] if row else None


def _upsert(con, game_id, key, value):
    con.execute(
        "INSERT INTO data_stores (game_id, store_name, key, value) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (game_id, store_name, key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')",
        (game_id, GARDEN_STORE, key, json.dumps(value, ensure_ascii=False)),
    )


def push_to_garden(data, game_id=None):
    """weather.json と同じ値を庭の本体へ渡す。今の起動に雪玉の控えが無ければ、前の起動の分を写す"""
    try:
        con = _garden_db()
        if con is None:
            return None
        with con:
            game_id = game_id or current_game_id(con)
            if not game_id:
                return None
            _upsert(con, game_id, "weather", data)
        # 雪玉・物の置き場所の写しは、庭を起動する start_garden.py と同じ決まりで（今の起動に無い分だけ）
        start_garden.carry_keys(con, game_id)
        start_garden.write_weather_log(con, game_id)
        con.close()
        return game_id
    except Exception as e:
        print(f"庭へ天気を渡せませんでした: {e}", file=sys.stderr)
        return None


def read_written():
    try:
        with open(OUT, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", type=int, default=0, help="この秒数おきに取り続ける")
    ap.add_argument("--set", choices=KEYS, help="確かめ用: この天気を決め打ちで書く")
    ap.add_argument("--sub")
    ap.add_argument("--cloud", type=float, default=95)
    ap.add_argument("--wind", type=float, default=4)
    ap.add_argument("--wind-dir", type=float, default=270)
    ap.add_argument("--snow-depth", type=float, default=None, help="確かめ用: 積雪の深さ cm")
    ap.add_argument("--temp", type=float, default=None, help="確かめ用: 気温（度）")
    ap.add_argument("--sunny", action="store_true", help="確かめ用: 日が差している")
    a = ap.parse_args()
    if a.set:
        sub = a.sub or sky_sub_key(a.set, code=1, cloud=a.cloud, wind=a.wind)
        write({"key": a.set, "sub": sub, "cloud": a.cloud, "wind_kmh": a.wind, "wind_dir": a.wind_dir,
               "snow_depth_cm": a.snow_depth, "temp_c": a.temp, "sunny": True if a.sunny else None,
               "source": "set", "fetched_at": datetime.now(JST).isoformat(timespec="seconds")},
              record=bool(os.environ.get("GARDEN_WEATHER_HISTORY")))
        return
    # 天気は loop 秒おきに取る。その間も庭の起動し直しを見張り、新しい起動にはいまの天気をすぐ渡す
    last_fetch = None
    pushed_game = None
    while True:
        if last_fetch is None or time.time() - last_fetch >= a.loop:
            write(current_weather())
            last_fetch = time.time()
            pushed_game = None
        if a.loop <= 0:
            break
        try:
            con = _garden_db()
            game = current_game_id(con) if con else None
            if con:
                con.close()
        except Exception:
            game = None
        if game and game != pushed_game:
            data = read_written()
            if data:
                push_to_garden(data, game)
            pushed_game = game
        time.sleep(BOOT_CHECK_SECONDS)


if __name__ == "__main__":
    main()
