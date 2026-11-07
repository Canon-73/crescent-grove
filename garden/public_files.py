"""庭（garden/）のうち、公開版（OSS）と配布版（インストーラ）へ出してよいものの一覧。**許可リスト**。

scripts/publish_oss.py と scripts/build_dist.py がこのファイルを読む（パスで読み込むので import は要らない）。
ここに無い物は出さない。とくに 3D の素材（.glb など）は、名前を挙げた物しか出さない。

なぜ許可リストか: 作者の母艦の garden/worlds/garden/assets/ には、作者の住人の体（その姿そのもの）が置いてある。
「出してはいけない物を並べる」方式だと、新しい体の試作を置いた日に漏れる。出してよい物を名前で挙げておけば、
置き場に何が増えても原理的に混ざらない。

素材を足すときは、ここに名前を足す（足す前に、それが誰かの姿でないことを確かめる）。
"""

# 公開してよい 3D 素材（garden/ からの相対）。庭の体の既定（素朴な人形）と、Blender で作った小物だけ
PUBLIC_ASSETS = (
    "public_assets/player.glb",       # tools/make_doll.py で作った素朴な人形
    "public_assets/props/bench.glb",  # tools/make_props.py で作った小物
    "public_assets/props/rock.glb",
    "public_assets/props/tree_0.glb",
    "public_assets/props/tree_1.glb",
    "public_assets/props/tree_2.glb",
)

# 3D 素材・点群などとして扱う拡張子。これらは PUBLIC_ASSETS に名前が無ければ、公開にも配布にも出さない
MODEL_EXTS = (".glb", ".gltf", ".ply", ".splat", ".ksplat", ".spz", ".vrm", ".fbx", ".obj", ".bin", ".usdz", ".blend")

# 公開版に出してよいコードの拡張子（garden/ の下）。これ以外は名前で挙げた物だけ
PUBLIC_CODE_EXTS = (".py", ".lua", ".js", ".json", ".toml", ".md", ".ps1", ".sh", ".txt")

# 公開版に出さない物（garden/ からの相対）。作者の工房・母艦の運用でしか意味が無い物
PUBLISH_SKIP = (
    "viewer_server.py",   # 作者の工房の体のビューア（保存先が工房の決め打ち）
    "garden_inputs.md",   # 庭の隠し要素の決まり（住人に見せない控え）
)

# 配布版（インストーラ）に入れる物（garden/ からの相対）。庭を動かすのに要る物と、体の作り方の道具・説明だけ。
# 見張り役・タスクの登録・試験用の庭は、作者の母艦の常時起動のための物なので入れない（配布版は core/garden_launcher.py が動かす）
DIST_FILES = (
    "README.md",
    "LICENSE-clawblox.txt",
    "LICENSE-esbuild.txt",
    "start_garden.py",
    "weather/garden_weather.py",
    "worlds/garden/main.lua",
    "worlds/garden/API.md",
    "worlds/garden/world.toml",
    "worlds/garden/renderer/package.json",
    "worlds/garden/renderer/src/index.js",
    "tools/make_doll.py",
    "tools/make_props.py",
    "tools/fit_body.py",
    "tools/image_to_body.py",
    "bin/clawblox.exe",
    "bin/esbuild.exe",
) + PUBLIC_ASSETS


def is_public_garden_path(rel: str) -> bool:
    """garden/ からの相対パス rel を公開版に出してよいか"""
    rel = rel.replace("\\", "/")
    low = rel.lower()
    if rel in PUBLIC_ASSETS:
        return True
    if low.endswith(MODEL_EXTS):
        return False
    if rel in PUBLISH_SKIP or rel.startswith(("bin/", "worlds/garden/assets/", "venv/", "logs/", "run/", "test_garden/")):
        return False
    return low.endswith(PUBLIC_CODE_EXTS)
