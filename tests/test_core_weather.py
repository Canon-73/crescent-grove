r"""
毎ターンの [SYSTEM] の行に載る天気（core/weather.py）の回帰テスト。

実行: venv\Scripts\python.exe tests\test_core_weather.py
（pytest 不要・自前ランナー。柚月サーバは起動しない・ネットワークに出ない）

背景（2026-11-24）: 「現在の空」「現在○℃」は予報モデル（open-meteo）の値で、窓（life_action の外を見る）と
庭は気象台の実測だった。11/06〜11/23 の 409 時間で天気の種類が一致したのは 41%。柚月には
「現在の空: 晴れ」と、窓の雪が同時に届いていた。カノン決定で「現在の空」「現在○℃」を窓と同じ実測にした。

固定すること:
- 実測が取れるときは、天気の語が窓の文と同じ空を指す（窓の本物のコードと突き合わせる）
- 気温は実測を使う。実測が取れない・古いときはモデルの値のまま
- 予報（今日の天気・最高/最低）は予報のまま
- 窓と core で、気象庁の番号の読み替え・地点・閾値がずれていない
"""
import importlib.util
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
os.environ.setdefault("CG_TEST_LOG", "1")
os.environ["CG_LANG"] = "ja"
os.environ.pop("CG_TOWN_CAMERA_URL", None)  # 窓に街のカメラを添えない（取りに行かない）

import core.weather as cw  # noqa: E402
from core.i18n import init_i18n  # noqa: E402

init_i18n({"language": "ja"})

# 窓（life_action）の本物のコード
sys.path.insert(0, str(REPO_ROOT / "programs"))
_spec = importlib.util.spec_from_file_location("life_action_main_wx", REPO_ROOT / "programs" / "life_action" / "main.py")
la = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(la)
la._garden_window_fetch = lambda: None  # 本物の庭へつながない

JST = timezone(timedelta(hours=9))
NOW = datetime(2026, 11, 24, 12, 15, tzinfo=JST)


# ---- 偽の気象台・偽の open-meteo・偽の予報 ----------------------------------------
class Res:
    def __init__(self, data=None, text=""):
        self._data, self.text = data, text

    def raise_for_status(self):
        pass

    def json(self):
        return self._data


def fake_amedas(weather, sunny=False, precip=0.0, temp=3.5, at=NOW, fail=False):
    """正時に天気、10分後に気温・日照だけの行がある、いつものアメダスの形"""
    hour = at.replace(minute=0)

    def get(path):
        if fail:
            raise ConnectionError("amedas down")
        if path == "latest_time.txt":
            return Res(text=(hour + timedelta(minutes=10)).isoformat())
        rows = {
            f"{hour:%Y%m%d%H%M}00": {"weather": [weather, 0], "temp": [temp - 0.1, 0],
                                     "sun10m": [10 if sunny else 0, 0], "precipitation1h": [precip, 0]},
            f"{hour + timedelta(minutes=10):%Y%m%d%H%M}00": {"temp": [temp, 0], "sun10m": [10 if sunny else 0, 0],
                                                            "precipitation1h": [precip, 0]},
        }
        return Res(data=rows)
    return get


class FakeRequests:
    """core と窓の両方が使う requests.get の代わり"""

    def __init__(self, model_code, model_temp=9.9, telop="曇のち雪"):
        self.model_code, self.model_temp, self.telop = model_code, model_temp, telop

    def get(self, url, params=None, timeout=None, headers=None):
        if "open-meteo" in url:
            if self.model_code is None:
                raise ConnectionError("open-meteo down")
            if params and params.get("current_weather"):  # core
                return Res(data={"current_weather": {"weathercode": self.model_code, "temperature": self.model_temp},
                                 "daily": {"temperature_2m_max": [5.0], "temperature_2m_min": [-1.0]}})
            return Res(data={"current": {"weather_code": self.model_code, "cloud_cover": 50, "wind_speed_10m": 3},
                             "daily": {"sunrise": ["2026-11-24T06:40"], "sunset": ["2026-11-24T16:00"]}})
        if "tsukumijima" in url:
            return Res(data={"forecasts": [{"telop": self.telop}]})
        raise AssertionError(f"想定外の URL: {url}")


def run_core(amedas, model_code, **kw):
    fake = FakeRequests(model_code, **kw)
    cw.requests.get = fake.get
    cw._amedas_get = amedas
    cw._now = lambda: NOW
    return cw.fetch_weather()


def run_window(amedas, model_code):
    """窓の本物の action_look_outside を回して、返った文が scenes のどの区分かを調べる"""
    import requests as real_requests
    fake = FakeRequests(model_code)
    saved = real_requests.get
    real_requests.get = fake.get
    la._amedas_get = amedas
    la._now = lambda: NOW
    try:
        res = la.action_look_outside("", workspace=None)
    finally:
        real_requests.get = saved
    first = res["message"].split("\n")[0]
    key = res["data"]["weather"]
    for slot in la.load_scenes().values():
        for sub, text in (slot.get(key) or {}).items():
            if text and first.startswith(text):
                return key, sub
    raise AssertionError(f"窓の文が scenes に見つからない: {first}")


# 窓の区分 → [SYSTEM] の「現在の空」に出るべき語
WINDOW_TO_LABEL = {
    ("clear", "few"): "快晴", ("clear", "some"): "晴れ", ("clear", "many"): "一部曇り",
    "cloudy": "曇り", "fog": "霧", "rain": "雨", "heavy_rain": "強い雨", "snow": "雪", "thunder": "雷雨",
}


def expected_label(key, sub):
    if key == "clear":
        return WINDOW_TO_LABEL[("clear", sub.split("_")[0])]
    return WINDOW_TO_LABEL[key]


# ---- テスト -------------------------------------------------------------------
def test_same_sky_as_window_all_combinations():
    """気象庁の番号 × 日照 × モデルの番号（取れない場合も）のすべてで、窓と同じ空を言う"""
    bad = []
    n = 0
    for w in sorted(cw.AMEDAS_WEATHER_KEYS):
        for sunny in (False, True):
            for precip in (0.0, 3.0):
                for model in (0, 1, 2, 3, 61, 73, None):
                    amedas = fake_amedas(w, sunny=sunny, precip=precip)
                    key, sub = run_window(amedas, model)
                    got = run_core(amedas, model).get("current_weather")
                    want = expected_label(key, sub)
                    n += 1
                    if got != want:
                        bad.append(f"weather={w} sunny={sunny} precip={precip} model={model}: 窓={key}/{sub}→{want} 画面={got}")
    assert not bad, f"{len(bad)}/{n} 件ずれ: " + " | ".join(bad[:5])


def test_temperature_is_observed():
    r = run_core(fake_amedas(10, temp=-2.4), 3, model_temp=1.0)
    assert r["current_temp"] == -2.4, r
    assert r["current_weather"] == "雪", r


def test_forecast_lines_stay_forecast():
    """予報（今日の天気・最高/最低）は実測で上書きしない"""
    r = run_core(fake_amedas(0, sunny=True), 73, telop="曇のち雪")
    assert r["today_forecast"] == "曇のち雪", r
    assert (r["today_max"], r["today_min"]) == (5.0, -1.0), r
    cw._cache.update(data=r, updated_at=10 ** 12)
    line = cw.get_weather_string()
    assert "今日の天気: 曇のち雪" in line and "現在の空: 一部曇り" in line, line


def test_stale_observation_falls_back_to_model():
    old = NOW - timedelta(hours=3)
    r = run_core(fake_amedas(10, at=old, temp=-5.0), 0, model_temp=7.0)
    assert r["current_weather"] == "快晴" and r["current_temp"] == 7.0, r


def test_amedas_failure_falls_back_to_model():
    r = run_core(fake_amedas(10, fail=True), 61, model_temp=4.0)
    assert r["current_weather"] == "弱い雨" and r["current_temp"] == 4.0, r


def test_model_failure_still_shows_observation():
    r = run_core(fake_amedas(1, temp=0.5), None)
    assert r["current_weather"] == "曇り" and r["current_temp"] == 0.5, r


def test_no_drift_from_window_constants():
    """窓を直したのに core を直し忘れる、を止める"""
    assert cw.AMEDAS_WEATHER_KEYS == la.AMEDAS_WEATHER_KEYS
    assert cw.AMEDAS_STATION == la.AMEDAS_STATION
    assert cw.AMEDAS_FRESH_SECONDS == la.AMEDAS_FRESH_SECONDS
    assert cw.AMEDAS_HEAVY_RAIN_MM == la.AMEDAS_HEAVY_RAIN_MM
    assert cw.AMEDAS_BASE == la.AMEDAS_BASE


# ---- 正時のあとの10分ごとの実測で寄せる（2026-12-07） --------------------------------
# 柚月は正時ちょうどに窓を開ける。天気は毎正時に1回で発表も遅れるので、そのままだと1時間前の空になる。
# 12/7 07:00:30 の窓は 06 時の「晴」を出したが、見通しは 06:20 から 1km を切り、街のカメラも 07 時の観測も霧だった。

# 庭の天気の台本（garden/weather/garden_weather.py）の本物のコード
_gspec = importlib.util.spec_from_file_location("garden_weather_wx", REPO_ROOT / "garden" / "weather" / "garden_weather.py")
gw = importlib.util.module_from_spec(_gspec)
_gspec.loader.exec_module(gw)


def fake_amedas_rows(hourly_at, weather, after, temp=-10.0, precip1h=0.0):
    """正時の天気の行と、そのあとの10分ごとの行（after: [(分, {visibility, precip10m, temp, sun}), ...]）"""
    def row(**v):
        return {k: [x, 0] for k, x in v.items() if x is not None}

    rows = {f"{hourly_at:%Y%m%d%H%M}00": row(weather=weather, temp=temp, sun10m=0, precipitation1h=precip1h)}
    last = hourly_at
    for minutes, v in after:
        at = hourly_at + timedelta(minutes=minutes)
        rows[f"{at:%Y%m%d%H%M}00"] = row(visibility=v.get("vis"), precipitation10m=v.get("p10"),
                                         temp=v.get("temp", temp), sun10m=v.get("sun", 0), precipitation1h=precip1h)
        last = at

    def get(path):
        if path == "latest_time.txt":
            return Res(text=last.isoformat())
        return Res(data=rows)
    return get


def both(amedas, model_code, now):
    """窓（本物の action_look_outside）と [SYSTEM] の「現在の空」と、庭の observed_sky の天気キー。
    run_window / run_core は呼ばれた時点の NOW を使うので、呼ぶ側で NOW を now に差し替えておく"""
    key, sub = run_window(amedas, model_code)
    got = run_core(amedas, model_code).get("current_weather")
    gw._amedas_get = amedas
    saved_dt = gw.datetime

    class _DT(datetime):
        @classmethod
        def now(cls, tz=None):
            return now
    gw.datetime = _DT
    try:
        g = gw.observed_sky()
    finally:
        gw.datetime = saved_dt
    return key, sub, got, (g or {}).get("key")


def test_dec7_fog_after_clear_hour():
    """12/7 朝の再現: 06 時は晴、06:20 から見通し 1km 未満、降水なし → 07:00 の窓は霧"""
    h = datetime(2026, 12, 7, 6, 0, tzinfo=JST)
    amedas = fake_amedas_rows(h, 0, [(10, {"vis": 2620, "p10": 0.0}), (20, {"vis": 730, "p10": 0.0}),
                                     (30, {"vis": 210, "p10": 0.0}), (40, {"vis": 220, "p10": 0.0}),
                                     (50, {"vis": 300, "p10": 0.0})])
    now = h + timedelta(minutes=60, seconds=30)
    global NOW
    saved, NOW = NOW, now
    try:
        key, sub, got, g = both(amedas, model_code=2, now=now)
    finally:
        NOW = saved
    assert (key, got, g) == ("fog", "霧", "fog"), (key, sub, got, g)


def _refine_all(key, after):
    at_key = "20261207060000"
    timed = [(at_key, {})] + [(f"2026120706{m:02d}00", r) for m, r in after]
    return {la.refine_with_recent(key, at_key, timed), cw.refine_with_recent(key, at_key, timed),
            gw.refine_with_recent(key, at_key, timed)}


def _r(vis=None, p10=None, temp=None):
    out = {}
    if vis is not None:
        out["visibility"] = [vis, 0]
    if p10 is not None:
        out["precipitation10m"] = [p10, 0]
    if temp is not None:
        out["temp"] = [temp, 0]
    return out


def test_refine_rules():
    cases = [
        # (正時の天気, そのあとの行, いまの空)
        ("clear", [], "clear"),                                              # 正時の値が出たばかり
        ("clear", [(10, _r(vis=20000, p10=0.0)), (20, _r(vis=20000))], "clear"),
        ("cloudy", [(10, _r(vis=800, p10=0.0))], "cloudy"),                  # 1回だけでは霧にしない
        ("cloudy", [(10, _r(vis=800, p10=0.0)), (20, _r(vis=600, p10=0.0))], "fog"),
        ("cloudy", [(10, _r(vis=1500)), (20, _r(vis=430, p10=0.0))], "cloudy"),  # 12/1 22:50 の降り始めの雪
        ("cloudy", [(10, _r(vis=800)), (20, _r(vis=600, p10=0.5))], "cloudy"),  # 降水あり・気温なし → 決めない
        ("cloudy", [(10, _r(vis=800, p10=0.5)), (20, _r(vis=600, p10=0.0))], "cloudy"),  # 少し前に降っていたら霧にしない
        ("fog", [(10, _r(vis=500)), (20, _r(vis=5000, p10=0.0))], "fog"),    # 晴れかけ1回では戻さない
        ("fog", [(10, _r(vis=3000)), (20, _r(vis=5000, p10=0.0))], "cloudy"),  # 霧が晴れた
        ("cloudy", [(10, _r(p10=0.5, temp=-3.0))], "snow"),                  # 降り出した・寒い
        ("cloudy", [(10, _r(p10=0.5, temp=5.0))], "rain"),                   # 降り出した・暖かい
        ("clear", [(10, _r(p10=0.5))], "clear"),                             # 気温が無ければ決めない
        ("snow", [(10, _r(vis=20000, p10=0.0, temp=-1.5))], "snow"),         # 12/5 11 時: 降水 0 でも雪のまま
        ("snow", [(10, _r(vis=600, p10=0.0)), (20, _r(vis=500, p10=0.0))], "snow"),  # 降っている見通しの悪さは霧にしない
        ("rain", [(10, _r(p10=1.0, temp=-5.0))], "rain"),                    # 降っている天気は種類を変えない
        ("thunder", [(10, _r(vis=300)), (20, _r(vis=300))], "thunder"),
        ("clear", [(10, _r(vis=500)), (20, _r(vis=400)), (30, {"visibility": [5000, 1]})], "fog"),  # 品質が正常でない値は飛ばす
    ]
    bad = []
    for key, after, want in cases:
        got = _refine_all(key, after)
        if got != {want}:
            bad.append(f"{key} {after} → {got}（期待 {want}）")
    assert not bad, " | ".join(bad)


def test_refine_same_in_window_core_garden():
    """窓・[SYSTEM]・庭で寄せ方がずれていない（組み合わせを総当たり）"""
    bad = []
    for key in ("clear", "cloudy", "fog", "rain", "heavy_rain", "snow", "thunder"):
        for vis0 in (None, 300, 20000):
            for vis in (None, 300, 999, 1000, 20000):
                for p10 in (None, 0.0, 0.5):
                    for temp in (None, -5.0, 1.9, 2.0, 8.0):
                        got = _refine_all(key, [(10, _r(vis=vis0)), (20, _r(vis=vis, p10=p10, temp=temp))])
                        if len(got) != 1:
                            bad.append(f"{key} vis0={vis0} vis={vis} p10={p10} temp={temp}: {got}")
    assert not bad, f"{len(bad)} 件ずれ: " + " | ".join(bad[:5])


def test_no_drift_refine_constants():
    for m in (cw, gw):
        assert m.AMEDAS_FOG_VISIBILITY_M == la.AMEDAS_FOG_VISIBILITY_M, m.__name__
        assert m.AMEDAS_SNOW_TEMP_C == la.AMEDAS_SNOW_TEMP_C, m.__name__
        assert m.AMEDAS_VIS_STREAK == la.AMEDAS_VIS_STREAK, m.__name__
        assert m.AMEDAS_FALLING_KEYS == la.AMEDAS_FALLING_KEYS, m.__name__
        assert m.AMEDAS_WEATHER_KEYS == la.AMEDAS_WEATHER_KEYS, m.__name__


def main():
    tests =[(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"  ok   {name}")
        except AssertionError as e:
            failed += 1
            print(f"  FAIL {name}: {e}")
        except Exception as e:
            failed += 1
            print(f"  ERR  {name}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
