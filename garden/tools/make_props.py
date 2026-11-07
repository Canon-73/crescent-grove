"""庭の小物（ベンチ・木・岩）を Blender で作って GLB に書き出す（public_assets/props/*.glb はこれで作ったもの）。

使い方:
  "C:/Program Files/Blender Foundation/Blender 4.4/blender.exe" --background --factory-startup \
      --python make_props.py -- <出力フォルダ>

- 乱数は名前から決まる（何度作っても同じ形になる）。
- 色は頂点ごとの色（COLOR_0）で持つ。庭のレンダラーがトゥーンの素材で描く。
- 物陰の暗さ（AO）を Cycles（CPU）で頂点の色へ焼き込む。GPU は使わない。
- 原点と大きさは main.lua の当たり判定の箱に合わせる（Blender は Z 上・-Y が glTF の +Z）。
"""
import math
import os
import random
import sys

import bmesh
import bpy
from mathutils import Vector, noise

OUT = sys.argv[sys.argv.index("--") + 1] if "--" in sys.argv else "."
os.makedirs(OUT, exist_ok=True)


# ---- 色 ----
def lin(hexstr):
    """sRGB の16進色 → glTF が持つ線形の色"""
    h = hexstr.lstrip("#")
    out = []
    for i in (0, 2, 4):
        c = int(h[i:i + 2], 16) / 255
        out.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return Vector(out)


def mix(a, b, t):
    return a.lerp(b, max(0.0, min(1.0, t)))


# ---- 下ごしらえ ----
def reset():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    sc.cycles.device = "CPU"
    sc.cycles.samples = 64
    sc.cycles.bake_type = "AO"


def new_obj(name, bm):
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    return ob


def box(name, size, loc, bevel=0.0, rot_z=0.0, rot_x=0.0):
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.scale(bm, vec=Vector(size), verts=bm.verts)
    ob = new_obj(name, bm)
    ob.location = loc
    ob.rotation_euler = (rot_x, 0, rot_z)
    if bevel > 0:
        m = ob.modifiers.new("bevel", "BEVEL")
        m.width = bevel
        m.segments = 2
        m.limit_method = "NONE"
    return ob


def apply_all(ob):
    bpy.context.view_layer.objects.active = ob
    for o in bpy.context.scene.objects:
        o.select_set(o == ob)
    for m in list(ob.modifiers):
        bpy.ops.object.modifier_apply(modifier=m.name)
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)


def join(objs, name):
    for o in objs:
        apply_all(o)
    for o in bpy.context.scene.objects:
        o.select_set(o in objs)
    bpy.context.view_layer.objects.active = objs[0]
    bpy.ops.object.join()
    ob = bpy.context.view_layer.objects.active
    ob.name = name
    ob.data.name = name
    return ob


def paint(ob, color_of_face, per_vertex=False):
    """色を塗る（角ごとの色属性）。color_of_face(位置, 法線, 番号) → 線形色。
    per_vertex=False は面ごと（面の中心・面の法線）、True は頂点ごと（なめらかにつながる）"""
    me = ob.data
    attr = me.color_attributes.new("Col", "FLOAT_COLOR", "CORNER")
    vcache = {}
    for p in me.polygons:
        if not per_vertex:
            c = color_of_face(p.center.copy(), p.normal.copy(), p.index)
        for li in p.loop_indices:
            if per_vertex:
                vi = me.loops[li].vertex_index
                if vi not in vcache:
                    v = me.vertices[vi]
                    vcache[vi] = color_of_face(v.co.copy(), v.normal.copy(), vi)
                c = vcache[vi]
            attr.data[li].color = (c.x, c.y, c.z, 1.0)
    me.color_attributes.active_color = attr
    return attr


def bake_ao(ob, strength=0.55, distance=1.5):
    """物陰の暗さを焼いて、色に掛ける。地面の代わりに大きな板を下に置いて足元も暗くする"""
    me = ob.data
    base = me.color_attributes["Col"]
    if not me.uv_layers:
        me.uv_layers.new(name="uv")  # 焼き付けの決まりで要るだけ（書き出さない）
    ao = me.color_attributes.new("AO", "FLOAT_COLOR", "CORNER")
    me.color_attributes.active_color = ao
    mat = bpy.data.materials.new("bake")
    mat.use_nodes = True
    me.materials.clear()
    me.materials.append(mat)
    floor_z = min((ob.matrix_world @ v.co).z for v in me.vertices)
    bpy.ops.mesh.primitive_plane_add(size=40, location=(0, 0, floor_z))
    floor = bpy.context.active_object
    bpy.context.scene.world = bpy.data.worlds.new("w") if bpy.context.scene.world is None else bpy.context.scene.world
    bpy.context.scene.world.light_settings.distance = distance
    for o in bpy.context.scene.objects:
        o.select_set(o == ob)
    bpy.context.view_layer.objects.active = ob
    bpy.ops.object.bake(type="AO", target="VERTEX_COLORS")
    bpy.data.objects.remove(floor)
    for i, d in enumerate(base.data):
        a = ao.data[i].color[0]
        k = 1.0 - strength * (1.0 - a)
        c = d.color
        d.color = (c[0] * k, c[1] * k, c[2] * k, 1.0)
    me.color_attributes.remove(ao)
    me.color_attributes.active_color = me.color_attributes["Col"]
    me.materials.clear()


def export(ob, fname, smooth_deg=180):
    """smooth_deg より緩い角はなめらかに陰をつなぐ（庭はなめらかな陰で描く）"""
    for o in bpy.context.scene.objects:
        o.select_set(o == ob)
    bpy.context.view_layer.objects.active = ob
    bpy.ops.object.shade_auto_smooth(angle=math.radians(smooth_deg))
    path = os.path.join(OUT, fname)
    bpy.ops.export_scene.gltf(
        filepath=path, export_format="GLB", use_selection=True, export_apply=True,
        export_yup=True, export_vertex_color="ACTIVE", export_normals=True,
        export_materials="NONE", export_texcoords=False,
    )
    print("saved", path, "faces", len(ob.data.polygons))


# ---- ベンチ（当たり判定 3.2×0.9×1.1、中心が原点。背もたれは glTF の +Z = Blender の -Y） ----
def make_bench():
    reset()
    rnd = random.Random("bench")
    W, H, D = 3.2, 0.9, 1.1
    top = H / 2
    B = -1  # 背もたれの側（Blender の -Y ＝ glTF の +Z。コードで組んでいたベンチと同じ向き）
    wood = [lin("#eab37f"), lin("#e2a672"), lin("#edbd8d")]
    dark = lin("#bf8760")
    parts = []
    tags = {}

    def add(o, c):
        tags[o.name] = c
        parts.append(o)
    # 座面の板3枚（厚め・すき間あり。少しずつ色を変える）
    pw = (D * 0.9 - 0.1) / 3
    for i in range(3):
        y = -D * 0.45 + pw / 2 + i * (pw + 0.05)
        add(box(f"seat{i}", (W, pw, 0.16), (0, y, top - 0.08), bevel=0.04), wood[i])
    for sx in (-1, 1):
        x = sx * (W / 2 - 0.3)
        # 脚（太め）と、前後の脚をつなぐ横木
        for fy in (1, -1):
            add(box(f"leg{sx}{fy}", (0.22, 0.22, H - 0.16), (x, fy * D * 0.33, -0.08), bevel=0.035), dark)
        add(box(f"rail{sx}", (0.14, D * 0.66, 0.14), (x, 0, -H / 2 + 0.22), bevel=0.025), dark)
        # 背の柱と肘掛け
        add(box(f"post{sx}", (0.2, 0.2, 0.95), (x, B * (D * 0.33 + 0.05), top + 0.4), bevel=0.035, rot_x=math.radians(B * -8)), dark)
        add(box(f"arm{sx}", (0.24, D * 0.95, 0.14), (sx * (W / 2 - 0.22), 0.02 * B, top + 0.42), bevel=0.045), wood[1])
        add(box(f"armpost{sx}", (0.16, 0.16, 0.4), (sx * (W / 2 - 0.22), -B * D * 0.33, top + 0.2), bevel=0.03), dark)
    # 背もたれの板2枚（厚め）
    for j, z in enumerate((top + 0.36, top + 0.7)):
        add(box(f"back{j}", (W - 0.36, 0.14, 0.24), (0, B * (D * 0.42 + 0.08 + j * 0.05), z), bevel=0.04, rot_x=math.radians(B * -8)), wood[j])
    # 部品ごとの色を、合体前に面へ記録する（上を向いた面は少し明るく、下は暗く）
    for o in parts:
        apply_all(o)
        c = tags[o.name]
        jitter = rnd.uniform(-0.03, 0.03)
        paint(o, lambda ctr, n, i, c=c, j=jitter: c * (1 + j) * (1.06 if n.z > 0.7 else 0.92 if n.z < -0.5 else 1.0))
    ob = join(parts, "Bench")
    bake_ao(ob, strength=0.5, distance=0.6)
    export(ob, "bench.glb", smooth_deg=50)


# ---- 木（幹の高さ 4、幹の中心が原点。葉の塊は1つにつないで角ばらせる） ----
def make_tree(variant):
    reset()
    rnd = random.Random(f"tree{variant}")
    h = 4.0
    # 幹: 7角の筒、根元を広げて少し傾ける
    bm = bmesh.new()
    segs = 7
    rings = [(-h / 2, 0.5), (-h / 2 + 0.3, 0.42), (0.0, 0.37), (h / 2 + 0.6, 0.28)]
    lean = Vector((rnd.uniform(-0.15, 0.15), rnd.uniform(-0.15, 0.15), 0))
    vrings = []
    for z, r in rings:
        t = (z + h / 2) / (h + 0.6)
        ring = []
        for k in range(segs):
            a = 2 * math.pi * k / segs + rnd.uniform(-0.1, 0.1)
            rr = r * (1 + (0.12 if z == rings[0][0] and k % 2 == 0 else 0))
            ring.append(bm.verts.new(Vector((math.cos(a) * rr, math.sin(a) * rr, z)) + lean * t))
        vrings.append(ring)
    for a_ring, b_ring in zip(vrings, vrings[1:]):
        for k in range(segs):
            bm.faces.new((a_ring[k], a_ring[(k + 1) % segs], b_ring[(k + 1) % segs], b_ring[k]))
    bm.faces.new(list(reversed(vrings[0])))
    trunk = new_obj("trunk", bm)
    apply_all(trunk)
    bark = lin("#b07c55")
    paint(trunk, lambda c, n, i: bark * (0.85 + 0.25 * (c.z + h / 2) / h) * (1 + rnd.uniform(-0.04, 0.04)))
    # 枝: 幹の上から葉の塊へ向けて2本
    parts = [trunk]
    top = Vector((0, 0, h / 2 + 0.4)) + lean
    # 葉: 塊を真ん中の上に1つ、まわりに3〜4つ。塊ごとに形を崩し、少しずつ色を変える
    count = 4 + rnd.randint(0, 1)
    centers = []
    for i in range(count):
        if i == 0:
            c = top + Vector((0, 0, 2.3))
            r = 1.75
        else:
            a = 2 * math.pi * (i - 1) / (count - 1) + rnd.uniform(-0.35, 0.35)
            c = top + Vector((math.cos(a) * 1.45, math.sin(a) * 1.45, 1.1 + rnd.uniform(-0.2, 0.5)))
            r = 1.25 + rnd.uniform(0, 0.3)
        centers.append((c, r))
    for bi, (cc, r) in enumerate(centers[1:3]):
        d = (cc - top)
        L = d.length * 0.8
        bm = bmesh.new()
        bmesh.ops.create_cone(bm, cap_ends=True, segments=5, radius1=0.18, radius2=0.09, depth=L)
        ob_b = new_obj(f"branch{bi}", bm)
        ob_b.location = top + d.normalized() * L / 2
        ob_b.rotation_mode = "QUATERNION"
        ob_b.rotation_quaternion = Vector((0, 0, 1)).rotation_difference(d.normalized())
        apply_all(ob_b)
        paint(ob_b, lambda c, n, i: bark * 0.95)
        parts.append(ob_b)
    leaf_lo, leaf_hi = lin("#76c35c"), lin("#c9ee95")
    leaf_rnd = random.Random(f"leaf{variant}")
    z0 = min(c.z - r for c, r in centers)
    z1 = max(c.z + r for c, r in centers)
    for i, (cc, r) in enumerate(centers):
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=3, radius=r, location=cc)
        b = bpy.context.active_object
        seed = Vector((variant * 7.1 + i * 3.3, i * 1.7, 0))
        for v in b.data.vertices:
            p = v.co.normalized()
            v.co = p * r * (1 + 0.16 * noise.noise(p * 1.6 + seed))
            v.co.z *= 0.88
        apply_all(b)
        tint = leaf_rnd.uniform(-0.06, 0.06)

        def leaf(c, n, fi, tint=tint):
            t = 0.55 * (c.z - z0) / (z1 - z0) + 0.45 * max(0.0, n.z)
            return mix(leaf_lo, leaf_hi, t) * (1 + tint)
        paint(b, leaf, per_vertex=True)
        parts.append(b)
    ob = join(parts, f"Tree{variant}")
    bake_ao(ob, strength=0.45, distance=2.0)
    export(ob, f"tree_{variant}.glb", smooth_deg=70)


# ---- 岩（当たり判定 3.2×2.1×2.8、中心が原点） ----
def make_rock():
    reset()
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=4, radius=1.0)
    ob = bpy.context.active_object
    for v in ob.data.vertices:
        p = v.co.normalized()
        d = 0.18 * noise.noise(p * 1.3 + Vector((3.1, 0, 0))) + 0.08 * noise.noise(p * 3.0 + Vector((0, 7.7, 0)))
        v.co = p * (1 + d)
        if v.co.z < -0.55:
            v.co.z = -0.55 + (v.co.z + 0.55) * 0.3  # 底を平らに近づける
    m = ob.modifiers.new("dec", "DECIMATE")
    m.ratio = 0.06
    apply_all(ob)
    # 当たり判定の箱にぴったり合わせる
    vs = [v.co for v in ob.data.vertices]
    lo = Vector((min(v.x for v in vs), min(v.y for v in vs), min(v.z for v in vs)))
    hi = Vector((max(v.x for v in vs), max(v.y for v in vs), max(v.z for v in vs)))
    size = Vector((3.2, 2.8, 2.1))  # glTF の x, z, y = Blender の x, y, z
    for v in ob.data.vertices:
        for k in range(3):
            v.co[k] = ((v.co[k] - lo[k]) / (hi[k] - lo[k]) - 0.5) * size[k]
    stone_lo, stone_hi = lin("#b9b2a8"), lin("#e2dcd2")
    rnd = random.Random("rock")
    paint(ob, lambda c, n, i: mix(stone_lo, stone_hi, 0.35 + 0.5 * n.z + 0.15 * c.z) * (1 + rnd.uniform(-0.04, 0.04)), per_vertex=True)
    bake_ao(ob, strength=0.4, distance=1.0)
    export(ob, "rock.glb", smooth_deg=50)


make_bench()
for vi in range(3):
    make_tree(vi)
make_rock()
print("done")
