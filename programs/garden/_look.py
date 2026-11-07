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
_SKIP = re.compile(r"^(Boundary|GardenSky|HumanoidRootPart|HouseRoof_|Head$|Torso$|Left |Right |UpperTorso|LowerTorso)")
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
    return not _SKIP.match(e["name"])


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


def overview(obs, fence_line):
    """見回したときの全一覧（文字列）。"""
    groups = OrderedDict()
    fence_done = False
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
    return "\n".join(lines)


def _shown_entities(obs):
    return {e["name"]: e for e in _entities(obs) if _shown(e) and not _FENCE.match(e["name"])}


def _dist(pa, pb):
    return sum((float(x) - float(y)) ** 2 for x, y in zip(pa[:3], pb[:3])) ** 0.5


# 物置（Shed）に出し入れできる物の名前（2026-11-07）
_SHED_ITEM = re.compile(r"^(Block|CR_Box|Ball)_\d+$")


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
    for name in b_all:
        if name not in a_all and name != held:
            out.append(f"{name}" + ("（物置にしまいました）" if put_away and _SHED_ITEM.match(name) else "（無くなりました）"))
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
