"""core/garden_launcher.py（配布版などでサーバと一緒に庭を起動する役）のテスト。

    venv\\Scripts\\python.exe tests\\test_garden_launcher.py

clawblox は起動しない（起動の通しの試しは garden/README.md の手順で、別のポートの使い捨ての data-root で行う）。
確かめること:
- dev（config に garden: が無い）では何もしない: 庭の道具の見せ方も、環境変数も、文の名前も変えない
- garden.enabled: false で庭へ出る道具を隠す。ポートが重なる・clawblox.exe が無いときも隠す（壊れた道具を見せない）
- 庭の世界を写すとき、コードと許可した素材だけを写し、自分で置いた体（assets/player.glb）は上書きしない
- 場所の既定は旭川、設定で変えられる
本物の data/・workspace/・庭（8280）には触らない（置き場は全部一時フォルダ）。
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)
os.environ.setdefault("CG_TEST_LOG", "1")  # テストの記録をサーバのコンソールログに混ぜない
for _k in [k for k in os.environ if k.startswith("CG_GARDEN")]:
    del os.environ[_k]

from core import garden_launcher as L  # noqa: E402
from core import garden_mode as gm  # noqa: E402
from core import paths  # noqa: E402

TEST_DIR = tempfile.mkdtemp(prefix="cg_test_garden_launcher_")
paths.set_data_root(TEST_DIR)


def _reset():
    L._started = False
    L._runner = None
    gm.DISABLED = False
    gm.AGENT_NAME, gm.HONORIFIC = "柚月", "ご主人様"
    for k in [k for k in os.environ if k.startswith("CG_GARDEN")]:
        del os.environ[k]


def test_dev_config_does_nothing():
    _reset()
    assert L.start_from_config({"server": {"port": 8080}, "profile": {"agent": {"name": "柚月"}}}) is None
    assert gm.DISABLED is False
    assert gm.AGENT_NAME == "柚月" and gm.HONORIFIC == "ご主人様"
    assert not any(k.startswith("CG_GARDEN") for k in os.environ)
    assert "旭川の本物の時刻と天気" in gm.home_tool_definitions()[0]["function"]["description"] if gm.published() else True


def test_disabled_hides_enter_tool():
    _reset()
    L.start_from_config({"garden": {"enabled": False, "launch": True}})
    assert gm.DISABLED is True
    assert gm.published() is False
    assert gm.home_tool_definitions() == []
    _reset()


def test_port_clash_hides_and_does_not_start():
    _reset()
    for port in (8080, 8280, 43117):
        _reset()
        r = L.start_from_config({"garden": {"enabled": True, "launch": True, "port": port}, "server": {"port": 43117}})
        assert r is None and gm.DISABLED is True, port
        assert "CG_GARDEN_URL" not in os.environ
    _reset()


def test_missing_clawblox_hides(monkey_bundle=None):
    _reset()
    bundle = Path(TEST_DIR) / "bundle_nobin"
    (bundle / "garden").mkdir(parents=True, exist_ok=True)
    orig = L.bundle_root
    L.bundle_root = lambda: bundle
    try:
        r = L.start_from_config({"garden": {"enabled": True, "launch": True, "port": 43191},
                                 "profile": {"agent": {"name": "ミナト"}, "user": {"honorific": "マスター"}}})
    finally:
        L.bundle_root = orig
    assert r is None and gm.DISABLED is True
    assert gm.AGENT_NAME == "ミナト" and gm.HONORIFIC == "マスター"
    log = (Path(TEST_DIR) / "garden" / "logs" / "launcher.log").read_text(encoding="utf-8")
    assert "clawblox.exe が見つからない" in log
    _reset()


def test_launch_false_still_sets_names_and_place():
    _reset()
    r = L.start_from_config({"garden": {"enabled": True, "launch": False, "place": {"name": "テスト町"}},
                             "profile": {"agent": {"name": "ミナト"}, "user": {"honorific": "マスター"}}})
    assert r is None and gm.DISABLED is False
    assert gm.AGENT_NAME == "ミナト" and gm.HONORIFIC == "マスター"
    assert gm._place_no() == "テスト町の"
    assert "CG_GARDEN_URL" not in os.environ  # 自分で起動した庭の URL は .env の CG_GARDEN_URL に任せる
    _reset()


def test_launch_points_url_to_launched_garden():
    _reset()
    os.environ["CG_GARDEN_URL"] = "http://127.0.0.1:8280"
    bundle = Path(TEST_DIR) / "bundle_nobin2"
    (bundle / "garden").mkdir(parents=True, exist_ok=True)
    orig = L.bundle_root
    L.bundle_root = lambda: bundle
    try:
        L.start_from_config({"garden": {"enabled": True, "launch": True, "port": 43193}})
    finally:
        L.bundle_root = orig
    assert os.environ["CG_GARDEN_URL"] == "http://127.0.0.1:43193"
    _reset()


def test_job_failure_does_not_run_and_hides():
    """子をジョブに入れられないときは、子を動かさずに止め、庭の道具を隠す（サーバを止めても庭が残る形にしない）"""
    _reset()
    bundle = Path(TEST_DIR) / "bundle_fakebin"
    g = bundle / "garden"
    (g / "bin").mkdir(parents=True, exist_ok=True)
    (g / "weather").mkdir(parents=True, exist_ok=True)
    (g / "bin" / "clawblox.exe").write_bytes(b"")
    marker = Path(TEST_DIR) / "child_ran.txt"
    code = f"open({str(marker)!r}, 'w').write('ran')\n"
    (g / "start_garden.py").write_text(code, encoding="utf-8")
    (g / "weather" / "garden_weather.py").write_text(code, encoding="utf-8")
    orig_root, orig_assign = L.bundle_root, L._assign
    L.bundle_root = lambda: bundle
    L._assign = lambda job, proc: False
    try:
        r = L.start_from_config({"garden": {"enabled": True, "launch": True, "port": 43194}})
    finally:
        L.bundle_root, L._assign = orig_root, orig_assign
    assert r is None and gm.DISABLED is True
    import time as _t
    _t.sleep(1.0)
    assert not marker.exists(), "ジョブに入れられなかった子が動いた"
    _reset()


def test_place_defaults_to_asahikawa_and_follows_config():
    p = L.place_of({})
    assert p["name"] == "旭川" and abs(p["lat"] - 43.7707) < 1e-6 and p["amedas_station"] == "12442" and p["tz_offset"] == 9
    p = L.place_of({"time": {"tz_offset": 1}, "garden": {"place": {"name": "", "lat": "51.5", "lon": -0.12,
                                                                  "amedas_station": "", "weather_model": "forecast"}}})
    assert p == {"name": "", "lat": 51.5, "lon": -0.12, "amedas_station": "", "weather_model": "forecast", "tz_offset": 1.0}


def test_place_name_in_texts():
    _reset()
    os.environ["CG_GARDEN_PLACE_NAME"] = "テスト町"
    assert gm._place_no() == "テスト町の"
    os.environ["CG_GARDEN_PLACE_NAME"] = ""
    assert gm._place_no() == ""
    del os.environ["CG_GARDEN_PLACE_NAME"]
    assert gm._place_no() == "旭川の"


def test_sync_world_copies_only_code_and_listed_assets():
    src = Path(REPO_ROOT) / "garden"
    world = Path(TEST_DIR) / "home" / "worlds" / "garden"
    done = L.sync_world(src, world, "テスト町")
    assert (world / "main.lua").is_file() and (world / "renderer" / "src" / "index.js").is_file()
    assert (world / "assets" / "player.glb").read_bytes() == (src / "public_assets" / "player.glb").read_bytes()
    assert sorted(p.name for p in (world / "assets" / "props").iterdir()) == sorted(
        p.name for p in (src / "public_assets" / "props").glob("*.glb"))
    files = {p.relative_to(world).as_posix() for p in world.rglob("*") if p.is_file()}
    assert all(not f.lower().endswith((".ply", ".bin")) and "yuzuki" not in f.lower() for f in files), files
    assert "テスト町の本物の時刻と天気" in (world / "API.md").read_text(encoding="utf-8")
    assert "main.lua" in done
    # 自分で置いた体は上書きしない。保存庫にも触らない
    (world / "assets" / "player.glb").write_bytes(b"my own body")
    (world / ".clawblox").mkdir(exist_ok=True)
    (world / ".clawblox" / "local-43180.db").write_bytes(b"save")
    done = L.sync_world(src, world, "テスト町")
    assert (world / "assets" / "player.glb").read_bytes() == b"my own body"
    assert (world / ".clawblox" / "local-43180.db").read_bytes() == b"save"
    assert "assets/player.glb" not in done


def test_public_files_list_has_no_body():
    import importlib.util
    spec = importlib.util.spec_from_file_location("pf", os.path.join(REPO_ROOT, "garden", "public_files.py"))
    pf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pf)
    for rel in pf.DIST_FILES:
        low = rel.lower()
        assert not any(w in low for w in ("yuzuki", "tripo", "hunyuan", "splat", ".ply")), rel
        assert not rel.startswith("worlds/garden/assets/"), rel
    assert pf.is_public_garden_path("public_assets/player.glb")
    assert not pf.is_public_garden_path("worlds/garden/assets/player.glb")
    assert not pf.is_public_garden_path("public_assets/other.glb")
    assert not pf.is_public_garden_path("garden_inputs.md")


def main():
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
    failed = 0
    for n, f in tests:
        try:
            f()
            print(f"ok   {n}")
        except Exception as e:
            failed += 1
            import traceback
            print(f"FAIL {n}: {type(e).__name__}: {e}")
            traceback.print_exc()
    _reset()
    shutil.rmtree(TEST_DIR, ignore_errors=True)
    print(f"\n{len(tests) - failed}/{len(tests)} 通りました")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
