"""庭の観察（/observe）を、柚月が読む短い文にする。

庭の観察はそのままだと1回約4.6万トークンある（物の角8点・回転・色など。renderer が使うので庭の側では削らない）。
削るのはこのサテライトの役目（2026-11-06 カノン決定）:
- 見回す（enter / look ＝ 柚月の道具では go_to_garden / garden_look）: 同じ説明は種類ごとに1回・柵は1行・木の実は木ごとにまとめた全一覧（約2,000トークン）
- 行動のたび（act）: 結果の一文・空・庭からの知らせ・動いた物・自分の位置（約125トークン）
"""
import json
import re
from collections import OrderedDict

# 見回しに出さない物（空の箱・見えない壁・体の部品・屋根の板）
_SKIP = re.compile(r"^(Boundary|GardenSky|HumanoidRootPart|HouseRoof_|HousePorch_|Head$|Torso$|Left |Right |UpperTorso|LowerTorso)")
_FENCE = re.compile(r"^Fence")
_RIPENESS = re.compile(r"(青い|色づきかけの|黄色い)")

# 位置が変わったと数える距離（これより小さい揺れは出さない）
MOVED_MIN = 0.3


def _p(pos):
    x, y, z = (float(v) for v in pos[:3])
    return f"({x:.1f}, {y:.1f}, {z:.1f})"


def _kind(name):
    return re.sub(r"_?\d+$", "", name)


def _attrs(e):
    a = e.get("attributes")
    return a if isinstance(a, dict) else {}


def player_attrs(obs):
    return _attrs((obs or {}).get("player") or {})


def body_pos(obs):
    """体の位置。y は足もとの高さにする（player.position の y は体の中心で、地面に立っていても 2.6 ほどある）。
    庭が体の属性 FeetY を出していればそれを使う。"""
    pos = list(((obs or {}).get("player") or {}).get("position") or [0, 0, 0])
    feet = player_attrs(obs).get("FeetY")
    if isinstance(feet, (int, float)) and len(pos) >= 3:
        pos[1] = float(feet)
    return pos


def _entities(obs):
    ents = (((obs or {}).get("world") or {}).get("entities")) or []
    return [e for e in ents if isinstance(e, dict) and isinstance(e.get("name"), str) and e.get("position")]


def _shown(e):
    # Absent … いまは無い物（つららの下がっていない軒など。庭の本体が属性で知らせる）
    return not _SKIP.match(e["name"]) and not _attrs(e).get("Absent")


def _is_tracks(e):
    """雪の上の足あと（庭の本体の「冬の庭」の節）。"""
    return _attrs(e).get("RenderRole") == "Tracks"


def sky(obs):
    return (player_attrs(obs).get("SkyText") or "").strip()


def facing(obs):
    """体の向きの一文（庭の体の属性 FacingText。例「南西を向いています（前へ 5 進んだ所は [-5, 0, -17.3]）」）。"""
    f = player_attrs(obs).get("FacingText")
    return f.strip() if isinstance(f, str) and f.strip() else ""


def holding(obs):
    """持っている物の名前（庭が体の属性 Holding を出していれば）。"""
    h = player_attrs(obs).get("Holding")
    return h.strip() if isinstance(h, str) and h.strip() else None


def sitting(obs):
    """腰かけているベンチの名前（庭の体の属性 Sitting。立っている間は空文字なので None）。"""
    s = player_attrs(obs).get("Sitting")
    return s.strip() if isinstance(s, str) and s.strip() else None


def overview(obs, fence_line):
    """見回したときの全一覧（文字列）。"""
    groups = OrderedDict()
    fence_done = False
    own_tracks = 0
    lines = []
    for e in _entities(obs):
        n = e["name"]
        at = _attrs(e)
        if not _shown(e):
            continue
        if _FENCE.match(n):
            if not fence_done:
                lines.append(fence_line)
                fence_done = True
            continue
        if at.get("OnTree") and at.get("FromTree"):
            groups.setdefault(("実", str(at.get("FromTree"))), []).append(e)
            continue
        if _is_tracks(e) and at.get("Maker") == "self":
            # 自分の歩いた跡は、歩くたびに増えるので一行にまとめる（動物の跡は、通った所が違うので一つずつ出す）
            own_tracks += 1
            continue
        groups.setdefault((_kind(n), at.get("Description") or ""), []).append(e)

    for (k, d), es in groups.items():
        if k == "実":
            by_h = OrderedDict()
            ripe = ""
            for e in es:
                dd = _attrs(e).get("Description") or ""
                m = _RIPENESS.search(dd)
                if m and not ripe:
                    ripe = m.group(1).rstrip("の")
                h = "低い" if "手を伸ばせば" in dd else ("中くらい" if "跳べば" in dd else "高い枝")
                by_h.setdefault(h, []).append(f"{e['name']} {_p(e['position'])}")
            parts = "／".join(f"{h}: " + "、".join(v) for h, v in by_h.items())
            label = f"{d} に付いている実" + (f"（{ripe}）" if ripe else "")
            lines.append(f"- {label}: {parts}")
            continue
        if len(es) == 1:
            e = es[0]
            lines.append(f"- {e['name']} {_p(e['position'])}" + (f" {d}" if d else ""))
        else:
            names = "、".join(f"{e['name']} {_p(e['position'])}" for e in es)
            lines.append(f"- {d} {names}" if d else f"- {names}")
    if own_tracks:
        lines.append(f"- 雪の上に、あなたが歩いた足あとが残っています（{own_tracks} 筋）。")
    return "\n".join(lines)


def _shown_entities(obs):
    # 足あとは「動いた物」に出さない（歩くたびに増えるので。見回したときの一覧には出る）
    return {e["name"]: e for e in _entities(obs)
            if _shown(e) and not _FENCE.match(e["name"]) and not _is_tracks(e)}


def _dist(pa, pb):
    return sum((float(x) - float(y)) ** 2 for x, y in zip(pa[:3], pb[:3])) ** 0.5


# 物置（Shed）に出し入れできる物の名前（2026-11-07。バケツ・ろうそくは 2026-11-12、ひまわりの種は 2026-11-13、巣箱は 2026-11-22）
_SHED_ITEM = re.compile(r"^(Block|CR_Box|Ball|Bucket|Candle|Seeds|NestBox|AsagaoSeeds|PumpkinSeeds)_\d+$")
# 庭に来る動物（リス・小鳥・キツネ、まれに来るシマリス・ウサギ・シカ・カエル）と、餌台で動物が食べるひまわりの種。
# 現れた・いなくなったを「新しく」「無くなりました」ではなく、来た・帰った・食べた、と書く（2026-11-13）
_ANIMAL = re.compile(r"^(Squirrel|Bird|Fox|Chipmunk|Hare|Deer|Frog)_\d+$")
_SEEDS = re.compile(r"^Seeds_\d+$")
# こぼれた種から育つひまわり（庭の本体の「こぼれた種のひまわり」の節。2026-11-22）。
# 芽が出た・去年の茎が無くなったを、「新しく」「無くなりました」ではなく、そのとおりに書く
_SUNFLOWER = re.compile(r"^Sunflower_\d+$")
# 落ち葉（庭の本体の「落ち葉の山」の節。2026-11-22）。木の下に積もった落ち葉（FallenLeaves_<木の名前>）と、落ち葉の山（LeafPile_N）。
# 積もった・集め終わった・雪に埋もれた・重ねた・土に還ったを、「新しく」「無くなりました」ではなく、そのとおりに書く
_FALLEN = re.compile(r"^FallenLeaves_")
_LEAF_PILE = re.compile(r"^LeafPile_\d+$")
# 畑と種まき（庭の本体の「畑と種まき」の節。2026-11-23）。畑（Field）の上に置いた種が芽を出す。
# 畑の株（ひまわり FieldSunflower_N・朝顔 Asagao_N・かぼちゃ PumpkinVine_N）、種（Seeds_N・AsagaoSeeds_N・PumpkinSeeds_N）、
# かぼちゃの実（Pumpkin_N）。芽が出た・種を落とした・実った・土に還ったを、「新しく」「無くなりました」ではなく、そのとおりに書く
_FIELD_PLANT = re.compile(r"^(FieldSunflower|Asagao|PumpkinVine)_\d+$")
_FIELD_SEEDS = re.compile(r"^(Seeds|AsagaoSeeds|PumpkinSeeds)_\d+$")
_PUMPKIN = re.compile(r"^Pumpkin_\d+$")


def _fallen_why(obs):
    """木の下の落ち葉が、いま見えていない訳（庭の本体が属性 Why に載せる: snow / taken / season）。名前 -> 訳。"""
    return {e["name"]: str(_attrs(e).get("Why") or "") for e in _entities(obs)
            if _FALLEN.match(e["name"]) and _attrs(e).get("Absent")}


def _buried(obs):
    """雪に埋もれている柚子の芽・苗の名前（庭の本体が属性 Absent を立てる。2026-11-20）。
    埋もれた・雪の下から出てきたを、「無くなりました」「新しく」ではなく、そのとおりに書くため。"""
    return {e["name"] for e in _entities(obs)
            if _attrs(e).get("RenderRole") == "YuzuSprout" and _attrs(e).get("Absent")}


def moved(before, after, shed_steps=()):
    """動いた物の一覧（文字列のリスト）。新しくできた物（雪玉・雪だるまなど）・無くなった物も出す。
    いま持っている物は体と一緒に動くだけなので出さない（「持っている物」の行で見せる）。
    手に持っていた物を置いた・投げたときは、頭の上の位置ではなく「手から」と書く。
    据え付けの物（ベンチ・池・木など）も見る。模様替え（Relocate）で動くので（2026-11-07）。
    模様替えした木に付いたまま一緒に動いた実は、実ごとに並べず、木の行に「実も一緒に」と書く。
    shed_steps: 並べた手の名前（小文字）。TakeOut で出てきた物・PutAway で庭から消えた物を「無くなりました」
    ではなく、物置から出した・物置にしまった、と書くため。"""
    took_out = "takeout" in shed_steps
    put_away = "putaway" in shed_steps
    b_all = _shown_entities(before)
    a_all = _shown_entities(after)
    held_before = holding(before)
    held = holding(after)
    buried_before = _buried(before)
    buried_after = _buried(after)
    fallen_before = _fallen_why(before)
    fallen_after = _fallen_why(after)

    def _pos(es, name):
        return es[name]["position"]

    moved_names = {n for n in a_all if n in b_all and _dist(_pos(a_all, n), _pos(b_all, n)) >= MOVED_MIN}
    riders = {}  # 木の名前 -> 一緒に動いた実の数
    for n in moved_names:
        at = _attrs(a_all[n])
        tree = str(at.get("FromTree") or "")
        if at.get("OnTree") and _attrs(b_all[n]).get("OnTree") and tree in moved_names:
            riders[tree] = riders.get(tree, 0) + 1

    out = []
    for name, e in a_all.items():
        pa = e["position"]
        if name == held:
            continue
        if name not in b_all:
            if _ANIMAL.match(name):
                out.append(f"{name} {_p(pa)}（庭に来ました）")
                continue
            if name in buried_before:
                out.append(f"{name} {_p(pa)}（雪の下から出てきました）")
                continue
            if _SUNFLOWER.match(name):
                out.append(f"{name} {_p(pa)}（芽が出ました）")
                continue
            if _FALLEN.match(name):
                out.append(f"{name} {_p(pa)}" + ("（雪の下から出てきました）" if fallen_before.get(name) == "snow"
                                                 else "（木の下に、落ち葉が積もりました）"))
                continue
            if _FIELD_PLANT.match(name):
                out.append(f"{name} {_p(pa)}（畑で芽が出ました）")
                continue
            # 枯れた株が畑に落とした種（庭の側が、種の属性 DroppedBy に株の名前を載せる）
            by = str(_attrs(e).get("DroppedBy") or "")
            if _FIELD_SEEDS.match(name) and by:
                out.append(f"{name} {_p(pa)}（{by} が、種を落としました）")
                continue
            # つるから離れたかぼちゃの実（属性 GrownOn に株の名前）
            on = str(_attrs(e).get("GrownOn") or "")
            if _PUMPKIN.match(name) and on:
                out.append(f"{name} {_p(pa)}（{on} の実が熟しました）")
                continue
            out.append(f"{name} {_p(pa)}" + ("（物置から出して）" if took_out and _SHED_ITEM.match(name) else "（新しく）"))
            continue
        if name == held_before:
            out.append(f"{name} 手から→{_p(pa)}")
            continue
        if name not in moved_names:
            continue
        at = _attrs(e)
        if at.get("OnTree") and str(at.get("FromTree") or "") in riders:
            continue
        line = f"{name} {_p(_pos(b_all, name))}→{_p(pa)}"
        if name in riders:
            line += "（付いている実も一緒に）"
        out.append(line)
    # ろうそくが入ったばかりの氷の殻（ろうそくは「無くなった」のではなく、その中に入った）
    filled = [n for n, e in a_all.items() if _attrs(e).get("HasCandle") and not _attrs(b_all.get(n) or {}).get("HasCandle")]
    # 動物が食べた種の名前（庭の側が、餌台の属性 Eaten に残す。main.lua「餌台とひまわりの種」）
    eaten = {x for x in str(_attrs(a_all.get("FeedTable") or {}).get("Eaten") or "").split(",") if x}
    # 畑で芽を出した種の名前（庭の側が、畑の属性 Sprouted に残す。main.lua「畑と種まき」）
    sprouted = {x for x in str(_attrs(a_all.get("Field") or {}).get("Sprouted") or "").split(",") if x}
    for name in b_all:
        if name not in a_all and name != held:
            if name.startswith("Candle_") and filled:
                out.append(f"{name}（{filled[0]} の中に入りました）")
                continue
            if name in buried_after:
                out.append(f"{name}（雪に埋もれて、見えなくなりました）")
                continue
            if _SEEDS.match(name) and name in eaten:
                # 同じ間に別の物を物置へしまっていても、動物が食べた種は「食べました」と書く
                out.append(f"{name}（庭に来た動物が食べました）")
            elif _FIELD_SEEDS.match(name) and name in sprouted:
                # 同じ間に別の物を物置へしまっていても、芽を出した種は「芽を出しました」と書く
                out.append(f"{name}（畑で芽を出しました）")
            elif put_away and _SHED_ITEM.match(name):
                out.append(f"{name}（物置にしまいました）")
            elif _ANIMAL.match(name):
                out.append(f"{name}（池の中へ帰りました）" if name.startswith("Frog_") else f"{name}（野原へ帰りました）")
            elif _SUNFLOWER.match(name):
                out.append(f"{name}（冬を越した茎が倒れて、土に戻りました。落とした種から、また芽が出ます）")
            elif _FIELD_PLANT.match(name):
                out.append(f"{name}（冬を越して、土に還りました）")
            elif _FALLEN.match(name):
                why = fallen_after.get(name)
                out.append(f"{name}（雪に埋もれて、見えなくなりました）" if why == "snow"
                           else f"{name}（集め終わりました）" if why == "taken"
                           else f"{name}（土に還りました）")
            elif _LEAF_PILE.match(name):
                # ほかの山に重ねた落ち葉は、その山の属性 Merged に名前が残る。そうでなければ、朽ちて土に還った
                into = [n for n, e in a_all.items() if name in str(_attrs(e).get("Merged") or "").split(",")]
                out.append(f"{name}（{into[0]} に重ねました）" if into else f"{name}（土に還りました）")
            else:
                out.append(f"{name}（無くなりました）")
    return out


def actions_report(obs):
    """体の属性 ActionsReport（JSON の文字列）を読む。読めなければ None。"""
    raw = player_attrs(obs).get("ActionsReport")
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        d = json.loads(raw)
        return d if isinstance(d, dict) else None
    except ValueError:
        return None


def as_list(v):
    """このエンジンは空の配列を {} にするので、リストとして読み直す。"""
    if isinstance(v, list):
        return v
    if isinstance(v, dict):
        if not v:
            return []
        try:
            return [v[k] for k in sorted(v, key=lambda s: int(s))]
        except (TypeError, ValueError):
            return list(v.values())
    return []
