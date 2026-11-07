# garden: 庭（clawblox）を起動し、前の起動の雪玉と最後の天気を今の起動へ写す
#
# 庭の保存庫（worlds/garden/.clawblox/local-<port>.db の data_stores）は起動ごとに game_id が変わり、
# main.lua からは今の game_id の行しか読めない。そこで起動のたびに、前の起動の "objects"（動かせる物の置き場所）・
# "snow"（雪玉・雪だるま）・"weather"（最後に分かっていた天気）を今の起動へ写す。これを天気の台本（garden_weather.py）だけに任せると、
# 台本が止まっていたときに雪だるまが戻らなくなるので、庭を起動するこの台本でも必ず写す。
# 写すのは今の起動にまだ無い分だけ（main.lua や台本が先に書いた分は上書きしない）。前の起動の行は消さない。
#
#   python start_garden.py [--port 8280]   （PATH に clawblox.exe と同じ bin を通してから。ログは garden.log）
#
# 庭の本体が「道具の側の不具合」として print した行（[garden-problem]）は、logs/garden_problems.txt に時刻付きで追記する
# （柚月に「ご主人様に伝えておきますね」と言った分。CG につなぐときに、ここからカノンへ届ける）。
# GARDEN_DEBUG=1 で起動したときだけ、確かめ用の行動（Debug*）を通す印 "debug" を今の起動に書く。本番では書かない。
#
# 天気の記録: 天気の台本が取った天気は、時刻付きで weather/weather_history.jsonl に足していく（消さない）。
# 雪玉が溶けるのは、その記録のその時の天気で数える（main.lua）。そこで、雪玉を最後に溶かした時刻（snow の melted_at）
# から後の記録を、保存庫の "weather_log" に書いて main.lua に渡す。起動したときはこの台本が、動いている間は天気の台本が書く。
# 確かめのときは GARDEN_WEATHER_HISTORY で記録の置き場を変える（本番の記録を汚さないため）。
# 試験用の庭（garden_test.py）は GARDEN_LOG・GARDEN_PROBLEMS で、庭の出力と問題の記録を本番と別のファイルにする。
# GARDEN_ALLOW_NAMES（見張り役が本番にだけ渡す。カンマ区切り）があれば、庭に入ってよい名前として今の起動の "allow_names" に書く
# （main.lua がほかの名前の体を外す）。無ければ書かない＝誰でも入れる（試験用の庭）。
#
# 置き場と場所（無ければこのフォルダの世界・旭川のまま。配布版は core/garden_launcher.py が渡す）:
#   GARDEN_WORLD     庭の世界のフォルダ（clawblox は .clawblox/ と renderer/dist/ をここに書く）
#   GARDEN_CLAWBLOX  clawblox.exe の場所
#   GARDEN_PLACE     庭の場所（JSON。{"name", "lat", "lon", "tz_offset_hours"}）。あれば今の起動の "place" に書き、
#                    main.lua が空の計算（太陽・月・現地時刻）と空の一行の地名に使う。無ければ書かない＝旭川
import argparse
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WORLD = os.environ.get("GARDEN_WORLD") or os.path.join(HERE, "worlds", "garden")
CLAWBLOX = os.environ.get("GARDEN_CLAWBLOX") or os.path.join(HERE, "bin", "clawblox.exe")
LOG = os.environ.get("GARDEN_LOG") or os.path.join(HERE, "garden.log")
PROBLEMS = os.environ.get("GARDEN_PROBLEMS") or os.path.join(HERE, "logs", "garden_problems.txt")
PROBLEM_MARK = "[garden-problem]"
STORE = "garden"
CARRY_KEYS = ("objects", "snow", "weather")
# 前の起動に無かったときに書く値（None は書かない）。objects は「初めの並びのまま」の印
FIRST_VALUES = {"objects": {"keep_defaults": True}, "snow": {"items": []}, "weather": None}
WAIT_BOOT_SECONDS = 180
HISTORY = os.environ.get("GARDEN_WEATHER_HISTORY") or os.path.join(HERE, "weather", "weather_history.jsonl")
LOG_MAX_DAYS = 60  # 止まっていた間の追いつきに渡す長さの上限（これより前の分は凍らせたまま）
LOG_MARGIN = 3 * 3600  # 溶かした時刻の少し前の記録から渡す（一つの記録が効くのは長くて3時間）


def _db(port):
    path = os.path.join(WORLD, ".clawblox", f"local-{port}.db")
    if not os.path.exists(path):
        return None
    return sqlite3.connect(path, timeout=5)


def boot_ids(port):
    con = _db(port)
    if con is None:
        return set()
    try:
        return {r[0] for r in con.execute("SELECT game_id FROM data_stores WHERE store_name = ? AND key = 'boot'", (STORE,))}
    finally:
        con.close()


def carry_over(port, before):
    """新しい "boot" の行が現れるのを待ち、その起動に無い objects / snow / weather を前の起動から写す"""
    t0 = time.time()
    game = None
    while time.time() - t0 < WAIT_BOOT_SECONDS:
        try:
            con = _db(port)
            if con is not None:
                try:
                    row = con.execute(
                        "SELECT game_id FROM data_stores WHERE store_name = ? AND key = 'boot' "
                        "ORDER BY updated_at DESC, rowid DESC LIMIT 1", (STORE,)).fetchone()
                finally:
                    con.close()
                if row and row[0] not in before:
                    game = row[0]
                    break
        except Exception:
            pass
        time.sleep(0.5)
    if not game:
        print("start_garden: 新しい起動が見つからず、物の置き場所・雪玉・天気を写せませんでした", file=sys.stderr, flush=True)
        return
    con = _db(port)
    try:
        if os.environ.get("GARDEN_DEBUG") == "1":
            with con:
                con.execute(
                    "INSERT INTO data_stores (game_id, store_name, key, value) VALUES (?, ?, 'debug', ?) "
                    "ON CONFLICT (game_id, store_name, key) DO UPDATE SET value = excluded.value",
                    (game, STORE, json.dumps({"on": True})))
            print("start_garden: 確かめ用の行動（Debug*）を通す印を書きました", flush=True)
        names = [n.strip() for n in (os.environ.get("GARDEN_ALLOW_NAMES") or "").split(",") if n.strip()]
        if names:
            with con:
                con.execute(
                    "INSERT INTO data_stores (game_id, store_name, key, value) VALUES (?, ?, 'allow_names', ?) "
                    "ON CONFLICT (game_id, store_name, key) DO UPDATE SET value = excluded.value",
                    (game, STORE, json.dumps({"names": names}, ensure_ascii=False)))
            print(f"start_garden: 庭に入ってよい名前を書きました（{len(names)} 件）", flush=True)
        place = place_from_env()
        if place:
            with con:
                con.execute(
                    "INSERT INTO data_stores (game_id, store_name, key, value) VALUES (?, ?, 'place', ?) "
                    "ON CONFLICT (game_id, store_name, key) DO UPDATE SET value = excluded.value",
                    (game, STORE, json.dumps(place, ensure_ascii=False)))
            print("start_garden: 庭の場所を書きました", flush=True)
        # 天気の記録を先に書く（main.lua は雪玉を戻すとすぐ、記録で止まっていた間の分を溶かすので）
        n = write_weather_log(con, game)
        print(f"start_garden: 天気の記録を {n} 件渡しました", flush=True)
        carry_keys(con, game)
    finally:
        con.close()


def place_from_env():
    """GARDEN_PLACE（JSON）から庭の場所。読めない・無いときは None（main.lua は旭川のまま）"""
    raw = (os.environ.get("GARDEN_PLACE") or "").strip()
    if not raw:
        return None
    try:
        p = json.loads(raw)
        out = {"lat": float(p["lat"]), "lon": float(p["lon"])}
    except (ValueError, KeyError, TypeError):
        print("start_garden: GARDEN_PLACE が読めないので、場所は書きません", file=sys.stderr, flush=True)
        return None
    if not (-90 <= out["lat"] <= 90 and -180 <= out["lon"] <= 180):
        print("start_garden: GARDEN_PLACE の緯度・経度が範囲の外なので、場所は書きません", file=sys.stderr, flush=True)
        return None
    if isinstance(p.get("name"), str):
        out["name"] = p["name"].strip()
    try:
        tz = float(p.get("tz_offset_hours"))
        if -14 <= tz <= 14:
            out["tz_offset_hours"] = tz
    except (TypeError, ValueError):
        pass
    return out


def history_since(t):
    """天気の記録のうち、時刻 t 以降の分（時刻順）"""
    out = []
    try:
        with open(HISTORY, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict) and isinstance(r.get("t"), (int, float)) and r["t"] >= t:
                    out.append(r)
    except OSError:
        pass
    out.sort(key=lambda r: r["t"])
    return out


def melted_at(con, game):
    """雪玉を最後に溶かした時刻。今の起動の snow を先に、無ければ前の起動の一番新しい snow から"""
    row = con.execute(
        "SELECT value FROM data_stores WHERE store_name = ? AND key = 'snow' "
        "ORDER BY (game_id = ?) DESC, updated_at DESC, rowid DESC LIMIT 1", (STORE, game)).fetchone()
    try:
        return float(json.loads(row[0]).get("melted_at")) if row else None
    except (TypeError, ValueError, AttributeError):
        return None


def write_weather_log(con, game):
    """溶かした時刻から後の天気の記録を、今の起動の "weather_log" に書く。書いた件数を返す"""
    now = time.time()
    since = melted_at(con, game) or now
    since = max(since, now - LOG_MAX_DAYS * 86400) - LOG_MARGIN
    items = history_since(since)
    with con:
        con.execute(
            "INSERT INTO data_stores (game_id, store_name, key, value) VALUES (?, ?, 'weather_log', ?) "
            "ON CONFLICT (game_id, store_name, key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')",
            (game, STORE, json.dumps({"items": items}, ensure_ascii=False)))
    return len(items)


def carry_keys(con, game):
    """今の起動（game）に無い objects / snow / weather を、前の起動の一番新しい値から写す。写した key を返す"""
    done = []
    with con:
        for key in CARRY_KEYS:
            has = con.execute(
                "SELECT 1 FROM data_stores WHERE game_id = ? AND store_name = ? AND key = ?", (game, STORE, key)).fetchone()
            if has:
                continue
            prev = con.execute(
                "SELECT value FROM data_stores WHERE game_id != ? AND store_name = ? AND key = ? "
                "ORDER BY updated_at DESC, rowid DESC LIMIT 1", (game, STORE, key)).fetchone()
            if prev:
                value = prev[0]
            elif FIRST_VALUES.get(key) is not None:
                value = json.dumps(FIRST_VALUES[key])  # 一度も残したことが無い庭
            else:
                continue  # 一度も天気が分かっていない
            con.execute(
                "INSERT INTO data_stores (game_id, store_name, key, value) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (game_id, store_name, key) DO NOTHING", (game, STORE, key, value))
            how = "前の起動から写しました" if prev else "初めての値を書きました"
            print(f"start_garden: {key} を{how}（{len(value)} 字）", flush=True)
            done.append(key)
    return done


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8280)
    a = ap.parse_args()
    before = boot_ids(a.port)
    os.makedirs(os.path.dirname(PROBLEMS), exist_ok=True)
    with open(LOG, "w", encoding="utf-8") as log:
        # 窓の無い見張り役（pythonw）から起動されても黒い窓が開かないよう、CREATE_NO_WINDOW を付ける
        child = subprocess.Popen([CLAWBLOX, "run", ".", "--port", str(a.port)], cwd=WORLD,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        threading.Thread(target=carry_over, args=(a.port, before), daemon=True).start()

        def pump():
            for raw in child.stdout:
                line = raw.decode("utf-8", errors="replace")
                log.write(line)
                log.flush()
                if PROBLEM_MARK in line:
                    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
                    with open(PROBLEMS, "a", encoding="utf-8") as f:
                        f.write(f"{stamp} {line.split(PROBLEM_MARK, 1)[1].strip()}" + chr(10))

        # 出力は別の糸で読む。clawblox の撮影用 Chrome が出力の管を受け継いで握るので、clawblox が落ちても
        # 管の終わりは来ない。終わりを待たずに clawblox 本体の終了で抜ける（見張り役が落ちたと気づけるように）
        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        code = child.wait()
        reader.join(timeout=2)
        log.flush()
        sys.exit(code)


if __name__ == "__main__":
    main()
