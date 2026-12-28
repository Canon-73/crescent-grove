# 3D 化 AI（Tripo など）で作った体の GLB を、庭で使える形に整える（Blender 4.4 の --background で回す）。
#   blender --background --factory-startup --python fit_body.py -- <入力.glb> <出力.glb> [三角形の数=150000] [テクスチャの辺=2048] [正面の向き=+x]
# - 三角形を減らす（庭は CPU で描くので、150 万は重すぎる）
# - 向き: 庭の体は正面が glTF の +Z。Tripo の書き出しは正面が glTF の +X なので、既定ではそれを +Z へ回す。
#   もともと正面が +Z の GLB なら、5つ目の引数に +z を渡す（回さない）
# - 大きさ: 高さ 2（-1〜1）・原点が真ん中にそろえる（public_assets/player.glb の人形と同じ決まり）
# - テクスチャを縮める
# 作り方の全体は garden/README.md の「自分の体を作る」
import sys
import math
import bpy

argv = sys.argv[sys.argv.index("--") + 1:]
src, dst = argv[0], argv[1]
target_tris = int(argv[2]) if len(argv) > 2 else 150000
tex_size = int(argv[3]) if len(argv) > 3 else 2048
front = (argv[4] if len(argv) > 4 else "+x").lower()
if front not in ("+x", "+z"):
    sys.exit("正面の向きは +x か +z で渡してください")

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=src)
meshes = [o for o in bpy.context.scene.objects if o.type == "MESH"]
assert len(meshes) == 1, f"メッシュが1つではありません: {len(meshes)}"
ob = meshes[0]
# 素材が2つ以上あると glTF ではメッシュが素材ごとに分かれ、clawblox が最初の一つの高さで体の大きさを合わせて
# 何倍にも大きく描く（README.md「体の決まり」）。Tripo の体は素材が一つなので、ここに来たら作り方が違う
assert len(ob.data.materials) <= 1, f"素材が {len(ob.data.materials)} つあります。一つにまとめてください（README.md「体の決まり」）"
bpy.context.view_layer.objects.active = ob
ob.select_set(True)

# 親（空のノード）があれば外して、変形を焼き込む
if ob.parent:
    mw = ob.matrix_world.copy()
    ob.parent = None
    ob.matrix_world = mw
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

tris = sum(len(p.vertices) - 2 for p in ob.data.polygons)
ratio = min(1.0, target_tris / tris)
print(f"三角形 {tris} -> 目標 {target_tris}（比 {ratio:.3f}）")
if ratio < 1.0:
    mod = ob.modifiers.new("dec", "DECIMATE")
    mod.ratio = ratio
    mod.use_collapse_triangulate = True
    bpy.ops.object.modifier_apply(modifier=mod.name)
print("減らした後", sum(len(p.vertices) - 2 for p in ob.data.polygons))

# glTF の +X（Blender の +X）を glTF の +Z（Blender の -Y）へ: Blender の Z 軸まわりに -90 度。
# rotation_euler＋transform_apply では効かなかったので、頂点に直接掛ける
from mathutils import Matrix
if front == "+x":
    ob.data.transform(Matrix.Rotation(math.radians(-90), 4, "Z"))
    ob.data.update()
zs = [v.co.z for v in ob.data.vertices]
h = max(zs) - min(zs)
s = 2.0 / h
ob.scale = (s, s, s)
bpy.ops.object.transform_apply(scale=True)
zs = [v.co.z for v in ob.data.vertices]
mid = (max(zs) + min(zs)) / 2
xs = [v.co.x for v in ob.data.vertices]
ys = [v.co.y for v in ob.data.vertices]
ob.location = (-(max(xs) + min(xs)) / 2, -(max(ys) + min(ys)) / 2, -mid)
bpy.ops.object.transform_apply(location=True)

for img in bpy.data.images:
    if img.size[0] > tex_size:
        print(f"テクスチャ {img.name} {tuple(img.size)} -> {tex_size}")
        img.scale(tex_size, tex_size)
        img.pack()

bpy.ops.export_scene.gltf(filepath=dst, export_format="GLB", use_selection=True, export_image_format="AUTO")
print("書き出し", dst)
