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
# 花の季節: 起動したときに、天気の記録の全部から「花が冬の雪で終わっているか・春からどれだけ育ったか」を数えて、
# 保存庫の "flowers" に書く（flower_state）。main.lua はその続きを weather_log で数える（main.lua の「花の季節」の節）。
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
# 花の季節（main.lua の「花の季節」の節と同じ決まり。数字や月を変えるときは両方を変える。tests/test_garden.py が見比べる）
FLOWER_COVER_CM = 2.5  # これ以上の積雪で、花は雪に埋もれる
FLOWER_BLOOM = 20 * 86400  # 3月1日から、雪の無い時間がこれだけ重なると咲く（芽は 3 日・つぼみは 10 日。段階は main.lua が決める）
FLOWER_REC_MAX = 1 * 3600  # 花の季節では、一つの記録が効くのは次の記録まで、長くても 1 時間
# main.lua は、直近のこの時間ぶんを確定させずに毎回数え直す（遅れて届いた記録を取りこぼさないため）。
# だから渡すのは「起動のこの時間前まで」を数えた値。
# 数え直しに要る記録（数え直しの始まりに効いている記録まで）が weather_log に入っているよう、
# FLOWER_SETTLE + FLOWER_REC_MAX を LOG_MARGIN より 10 分短くしておく（tests/test_garden.py が見張る）。
# 10 分の余裕は、main.lua が花を数える時刻と、雪玉を溶かした時刻（weather_log の始まりを決める）が数秒ずれるため。
# LOG_MARGIN は、動きっぱなしの天気の台本が読み込んだ値のまま使われるので、こちらを縮めても本番にはすぐ効かない
FLOWER_SETTLE = 2 * 3600 - 600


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
        try:
            fl = write_flowers(con, game, (place or {}).get("tz_offset_hours", 9.0))
            print(f"start_garden: 花の季節を渡しました（冬の雪で終わっている: {fl['ended']}・育った日数: {fl['grow'] / 86400:.1f}）", flush=True)
        except Exception as e:  # 渡せなくても庭は動かす（main.lua は「雪が無ければ咲いている」のまま）
            print(f"start_garden: 花の季節を渡せませんでした: {e}", file=sys.stderr, flush=True)
        carry_keys(con, game)
        try:  # 物の引き継ぎのあとで。書けなくても庭は動かす（表情が選べないだけ）
            write_faces(con, game)
        except Exception as e:
            print(f"start_garden: 体の表情を調べられませんでした: {e}", file=sys.stderr, flush=True)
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


def body_faces():
    """庭の体（assets/player.glb と player_sit.glb）の両方に入っている変形の名前。main.lua が「選べる表情」を決めるのに使う。
    体のファイルが無い・変形が入っていないときは空（表情の無い体）。あるのに読めなかったときは例外（無いとは言わない）。"""
    names = None
    for f in ("player.glb", "player_sit.glb"):
        try:
            with open(os.path.join(WORLD, "assets", f), "rb") as fh:
                data = fh.read()
        except FileNotFoundError:
            return []
        # 見出しだけ読めて、形のデータが途中で切れている物を「読めた」としない（絵の側では体を読み込めない）
        if data[:4] != b"glTF" or len(data) < 20 or int.from_bytes(data[8:12], "little") != len(data):
            raise ValueError(f"{f} が途中で切れているか、GLB ではありません（{len(data)} バイト）")
        at, chunks = 12, []
        while at + 8 <= len(data):
            size = int.from_bytes(data[at:at + 4], "little")
            chunks.append(data[at + 8:at + 8 + size])
            if len(chunks[-1]) != size:
                raise ValueError(f"{f} の中身が足りません")
            at += 8 + size
        if at != len(data) or data[16:20] != b"JSON":
            raise ValueError(f"{f} の中身の長さが合いません")
        doc = json.loads(chunks[0])
        got = {n for m in doc.get("meshes", []) for n in (m.get("extras") or {}).get("targetNames") or [] if isinstance(n, str)}
        names = got if names is None else names & got
    return sorted(names or [])


def write_faces(con, game, waits=(2, 5, 10, 30, 60)):
    """体に入っている変形の名前を、今の起動の "faces" に書く。読めない・書けないときは、少し待ってやり直す。
    最後まで駄目なら書かない（main.lua は「まだ用意できていない」と答える。表情が無い体だとは言わない）"""
    for i, wait in enumerate((*waits, None)):
        try:
            faces = body_faces()
            with con:
                con.execute(
                    "INSERT INTO data_stores (game_id, store_name, key, value) VALUES (?, ?, 'faces', ?) "
                    "ON CONFLICT (game_id, store_name, key) DO UPDATE SET value = excluded.value",
                    (game, STORE, json.dumps({"names": faces})))
            print(f"start_garden: 体に入っている変形の名前を書きました（{len(faces)}）", flush=True)
            return True
        except Exception as e:
            print(f"start_garden: 体の表情を調べられませんでした（{i + 1} 回目）: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            if wait is not None:
                time.sleep(wait)
    return False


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


def flower_state(items, until, tz_hours=9.0):
    """天気の記録（時刻順）から、時刻 until での花の季節を数える。main.lua の「花の季節」の節の seg と同じ決まり:
    - 9〜2月に雪に埋もれたら（積雪 FLOWER_COVER_CM 以上）、その冬は花が終わる
    - 3月1日に「花の年」が替わり、終わっていた花は育ち直す。3〜8月の雪の無い時間だけ育つ（雪は隠すだけ）
    - 一つの記録が効くのは次の記録まで、長くても 1 時間（FLOWER_REC_MAX）。記録の無い間は進めない
    - 月（季節）は、その記録の時刻で見る（main.lua が細かい区切りで数えても、同じ結果になるように）
    返すのは {"ended": 冬の雪で終わっているか, "grow": 育った秒数（0〜FLOWER_BLOOM）, "year": 花の年, "at": until}"""
    ended, grow, year = False, FLOWER_BLOOM, None
    for i, rec in enumerate(items):
        t0 = rec["t"]
        next_t = items[i + 1]["t"] if i + 1 < len(items) else float("inf")
        a, b = t0, min(until, next_t, t0 + FLOWER_REC_MAX)
        if a >= b:
            continue
        d = time.gmtime(int(a) + int(round(tz_hours * 3600)))
        m = d.tm_mon
        y = d.tm_year if m >= 3 else d.tm_year - 1
        try:
            depth = float(rec.get("snow_depth_cm") or 0)
        except (TypeError, ValueError):
            depth = 0.0
        covered = depth >= FLOWER_COVER_CM
        cold = m >= 9 or m <= 2
        if year is None:
            year = y
            if covered and 3 <= m <= 5:  # 記録の始まりで、春なのにもう雪に埋もれていた庭: 芽の前から始める
                grow = 0
        elif y != year:
            year = y
            if ended:
                ended, grow = False, 0
        if covered:
            if cold:
                ended = True
        elif not ended and not cold:
            grow = min(FLOWER_BLOOM, grow + (b - a))
    return {"ended": ended, "grow": grow, "year": year, "at": until}


def write_flowers(con, game, tz_hours=9.0):
    """天気の記録の全部から数えた花の季節（起動の FLOWER_SETTLE 前まで）を、今の起動の "flowers" に書く。書いた値を返す。
    そこから今までの分は、main.lua が weather_log で数え足す"""
    fl = flower_state(history_since(float("-inf")), int(time.time()) - FLOWER_SETTLE, tz_hours)
    with con:
        con.execute(
            "INSERT INTO data_stores (game_id, store_name, key, value) VALUES (?, ?, 'flowers', ?) "
            "ON CONFLICT (game_id, store_name, key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')",
            (game, STORE, json.dumps(fl)))
    return fl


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
