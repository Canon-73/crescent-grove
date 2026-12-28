"""庭の体の既定（素朴な人形）を Blender で組んで GLB に書き出す。

使い方（Blender 4.4 で確認）:
  "C:/Program Files/Blender Foundation/Blender 4.4/blender.exe" --background --factory-startup \
      --python make_doll.py -- <出力.glb> [見本の絵.png]

- 家と同じく手組み（球・筒・押し出しの組み合わせ）。乱数は使わないので、何度作っても同じ形になる。
- 色は頂点の色（COLOR_0）で持ち、素材は一つ（金属感なし・つやなし）。テクスチャは使わない。
  **体は必ず一つのメッシュ・一つの素材にする**（clawblox が最初のメッシュの高さで体の大きさを合わせるため。下の書き出しの前の説明）。
- 庭の体の決まりに合わせる: 正面は glTF の +Z（Blender の -Y）、高さ 2（-1〜1）、原点が真ん中。
  （clawblox の庭は体の GLB を assets/player.glb から読む。自分の体を作るときも同じ決まりにする。README.md 参照）
- 見本の絵を渡すと、斜め前から Cycles（CPU）で一枚描く（形の確かめ用）。
"""
import math
import sys

import bmesh
import bpy
from mathutils import Matrix, Vector

ARGV = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
OUT = ARGV[0] if ARGV else "player.glb"
PREVIEW = ARGV[1] if len(ARGV) > 1 else None


# ---- 色（sRGB の16進 → 素材の色） ----
def lin(hexstr):
    h = hexstr.lstrip("#")
    out = []
    for i in (0, 2, 4):
        c = int(h[i:i + 2], 16) / 255
        out.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return (*out, 1.0)


COLORS = {
    "skin": "#f7dcc8",
    "hair": "#9a6a48",
    "dress": "#8fc3ad",
    "dress_dark": "#79ad98",
    "collar": "#f6efdf",
    "eye": "#3b2c28",
    "cheek": "#f2aaa2",
    "shoe": "#6e5242",
    "leaf": "#86c66f",
}
_materials = {}


def mat(key):
    if key not in _materials:
        m = bpy.data.materials.new(key)
        m.use_nodes = True
        bsdf = m.node_tree.nodes["Principled BSDF"]
        bsdf.inputs["Base Color"].default_value = lin(COLORS[key])
        bsdf.inputs["Metallic"].default_value = 0.0
        bsdf.inputs["Roughness"].default_value = 1.0
        _materials[key] = m
    return _materials[key]


def finish(ob, key, smooth=True):
    ob.data.materials.clear()
    ob.data.materials.append(mat(key))
    if smooth:
        for p in ob.data.polygons:
            p.use_smooth = True
    return ob


def link(name, bm):
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    return ob


def sphere(name, r, loc, scale=(1, 1, 1), key="skin", segs=32, rings=16):
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=segs, v_segments=rings, radius=r)
    bmesh.ops.scale(bm, vec=Vector(scale), verts=bm.verts)
    bmesh.ops.translate(bm, vec=Vector(loc), verts=bm.verts)
    return finish(link(name, bm), key)


def lathe(name, profile, key, segs=40):
    """(半径, 高さ) の並びを Z 軸まわりに回した筒（上下はふさぐ）"""
    bm = bmesh.new()
    rings = []
    for r, z in profile:
        ring = [bm.verts.new((math.cos(2 * math.pi * k / segs) * r, math.sin(2 * math.pi * k / segs) * r, z))
                for k in range(segs)]
        rings.append(ring)
    for a, b in zip(rings, rings[1:]):
        for k in range(segs):
            bm.faces.new((a[k], a[(k + 1) % segs], b[(k + 1) % segs], b[k]))
    bm.faces.new(list(reversed(rings[0])))
    bm.faces.new(rings[-1])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    return finish(link(name, bm), key)


def capsule(name, a, b, r, key):
    """a から b へ伸びる丸い棒（腕）"""
    a, b = Vector(a), Vector(b)
    d = b - a
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=20, v_segments=12, radius=r)
    for v in bm.verts:
        # 球を上下に割って、上半分を棒の長さだけ持ち上げる
        if v.co.z > 0:
            v.co.z += d.length
    rot = Vector((0, 0, 1)).rotation_difference(d.normalized()).to_matrix().to_4x4()
    bmesh.ops.transform(bm, matrix=Matrix.Translation(a) @ rot, verts=bm.verts)
    return finish(link(name, bm), key)


def disc(name, r, loc, normal, key, thick=0.012):
    """頬の丸（顔の面に寄せた薄い円盤）"""
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, segments=24, radius1=r, radius2=r, depth=thick)
    rot = Vector((0, 0, 1)).rotation_difference(Vector(normal).normalized()).to_matrix().to_4x4()
    bmesh.ops.transform(bm, matrix=Matrix.Translation(Vector(loc)) @ rot, verts=bm.verts)
    return finish(link(name, bm), key)


def on_head(center, r, x, z, push=0.0):
    """頭（球）の前の面の、横 x・高さ z の点と、その向き（正面は -Y）"""
    dz = z - center[2]
    y = -math.sqrt(max(r * r - x * x - dz * dz, 0.0))
    p = Vector((x, y, z))
    n = (p - Vector(center)).normalized()
    return p + n * push, n


# ---- 組み立て（高さはおよそ 2。あとで -1〜1 にそろえる） ----
bpy.ops.wm.read_factory_settings(use_empty=True)
parts = []

# 服（すそ広がりの筒）と、首まわりの襟
parts.append(lathe("Dress", [(0.50, -1.00), (0.52, -0.94), (0.46, -0.60), (0.36, -0.25),
                             (0.27, -0.02), (0.20, 0.06), (0.0, 0.08)], "dress"))
parts.append(lathe("Hem", [(0.505, -0.99), (0.535, -0.95), (0.535, -0.90), (0.505, -0.87)], "dress_dark"))
parts.append(sphere("Collar", 0.24, (0, 0, 0.07), (1, 1, 0.32), "collar"))

# 足（すその下からのぞく）
for sx in (-1, 1):
    parts.append(sphere(f"Shoe{sx}", 0.13, (sx * 0.17, -0.12, -1.0), (1, 1.35, 0.6), "shoe"))

# 腕（少し開いた形）と手
for sx in (-1, 1):
    parts.append(capsule(f"Arm{sx}", (sx * 0.24, 0, -0.03), (sx * 0.42, -0.02, -0.46), 0.085, "dress"))
    parts.append(sphere(f"Hand{sx}", 0.095, (sx * 0.44, -0.03, -0.52), key="skin"))

# 頭
HEAD = (0.0, 0.0, 0.52)
HR = 0.44
parts.append(sphere("Head", HR, HEAD, key="skin", segs=40, rings=20))

# 髪: 頭より一回り大きい球から、顔の部分と首の下を切り取る（前髪の線は球の緯線に沿ってまっすぐ）
bm = bmesh.new()
bmesh.ops.create_uvsphere(bm, u_segments=48, v_segments=24, radius=HR * 1.06)
bmesh.ops.translate(bm, vec=Vector((0, 0.02, HEAD[2] + 0.02)), verts=bm.verts)
drop = [v for v in bm.verts
        if (v.co.y < -0.12 and v.co.z < HEAD[2] + 0.13)
        or v.co.z < HEAD[2] - 0.30
        or (v.co.y < 0.12 and v.co.z < HEAD[2] - 0.10)]
bmesh.ops.delete(bm, geom=drop, context="VERTS")
# 切り口に厚みを付ける（殻の裏が見えないように）
bmesh.ops.solidify(bm, geom=bm.faces[:], thickness=0.03)
hair = finish(link("Hair", bm), "hair")
parts.append(hair)

# 目と頬
for sx in (-1, 1):
    p, n = on_head(HEAD, HR, sx * 0.15, HEAD[2] - 0.03, push=-0.012)
    eye = sphere(f"Eye{sx}", 0.05, p, (1, 0.55, 1.25), "eye")
    eye.rotation_mode = "QUATERNION"
    eye.rotation_quaternion = Vector((0, -1, 0)).rotation_difference(n)
    parts.append(eye)
    p, n = on_head(HEAD, HR, sx * 0.25, HEAD[2] - 0.13, push=0.002)
    parts.append(disc(f"Cheek{sx}", 0.055, p, n, "cheek"))

# 頭の上の小さな芽（庭の人形の目印）
parts.append(capsule("Stem", (0, 0.02, HEAD[2] + HR * 1.05), (0.02, 0.02, HEAD[2] + HR * 1.05 + 0.12), 0.018, "leaf"))
TOP = HEAD[2] + HR * 1.05 + 0.12
for sx in (-1, 1):
    # 原点で作って傾けてから茎の先へ置く（葉の付け根が茎の先に来るように）
    leaf = sphere(f"Leaf{sx}", 0.09, (sx * 0.085, 0, 0), (1, 0.35, 0.42), "leaf", segs=20, rings=10)
    leaf.rotation_euler = (0, sx * math.radians(-28), 0)
    leaf.location = (0.02, 0.02, TOP)
    parts.append(leaf)

# ---- 一つにまとめ、変形を焼き込み、高さ 2・原点を真ん中にそろえる ----
for o in bpy.context.scene.objects:
    o.select_set(o.type == "MESH")
bpy.context.view_layer.objects.active = parts[0]
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
bpy.ops.object.join()
doll = bpy.context.view_layer.objects.active
doll.name = doll.data.name = "Doll"
vs = [v.co for v in doll.data.vertices]
lo = Vector((min(v.x for v in vs), min(v.y for v in vs), min(v.z for v in vs)))
hi = Vector((max(v.x for v in vs), max(v.y for v in vs), max(v.z for v in vs)))
s = 2.0 / (hi.z - lo.z)
mid = (lo + hi) / 2
doll.data.transform(Matrix.Scale(s, 4) @ Matrix.Translation(-mid))
doll.data.update()
tris = sum(len(p.vertices) - 2 for p in doll.data.polygons)
print(f"三角形 {tris}・幅 {(hi.x - lo.x) * s:.2f}・奥行き {(hi.y - lo.y) * s:.2f}・高さ 2.00")

# ---- 色を頂点の色へ移し、素材を一つにする ----
# clawblox は体の大きさを「GLB の最初のメッシュ一つ」の高さで合わせる（frontend_runtime の fitModelToSize）。
# 素材が部品ごとに分かれていると、glTF では素材ごとにメッシュが分かれ、最初の部品（服など）だけの高さを体の高さと
# 取り違えて何倍にも大きく描かれる（2026-11-07、家の屋根を超えた）。だから体は必ず一つのメッシュ・一つの素材にする
me = doll.data
col = me.color_attributes.new("Col", "FLOAT_COLOR", "CORNER")
for p in me.polygons:
    c = me.materials[p.material_index].node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value
    for li in p.loop_indices:
        col.data[li].color = (c[0], c[1], c[2], 1.0)
me.color_attributes.active_color = col
one = bpy.data.materials.new("Doll")
one.use_nodes = True
bsdf = one.node_tree.nodes["Principled BSDF"]
bsdf.inputs["Metallic"].default_value = 0.0
bsdf.inputs["Roughness"].default_value = 1.0
attr = one.node_tree.nodes.new("ShaderNodeVertexColor")
attr.layer_name = "Col"
one.node_tree.links.new(attr.outputs["Color"], bsdf.inputs["Base Color"])
me.materials.clear()
me.materials.append(one)
for p in me.polygons:
    p.material_index = 0

bpy.ops.export_scene.gltf(filepath=OUT, export_format="GLB", use_selection=True, export_apply=True,
                          export_yup=True, export_normals=True, export_texcoords=False,
                          export_materials="EXPORT", export_vertex_color="ACTIVE")
print("書き出し", OUT)

# ---- 見本の絵（確かめ用） ----
if PREVIEW:
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    sc.cycles.device = "CPU"
    sc.cycles.samples = 48
    sc.render.resolution_x = sc.render.resolution_y = 640
    sc.world = bpy.data.worlds.new("w")
    sc.world.use_nodes = True
    sc.world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.75, 0.82, 0.78, 1)
    sc.world.node_tree.nodes["Background"].inputs["Strength"].default_value = 0.9
    bpy.ops.object.light_add(type="SUN", rotation=(math.radians(50), 0, math.radians(-30)))
    bpy.context.active_object.data.energy = 3.0
    cam_data = bpy.data.cameras.new("cam")
    cam = bpy.data.objects.new("cam", cam_data)
    sc.collection.objects.link(cam)
    cam.location = (1.9, -4.6, 0.9)
    cam.rotation_euler = (Vector((0, 0, 0)) - cam.location).to_track_quat("-Z", "Y").to_euler()
    cam_data.lens = 55
    sc.camera = cam
    sc.render.filepath = PREVIEW
    bpy.ops.render.render(write_still=True)
    print("見本", PREVIEW)
