import json
import zipfile

from scripts.package_extension import EXCLUDE, SOURCE, build


def test_store_zips_carry_a_per_browser_manifest_and_the_extension_files(tmp_path):
    packages = build(tmp_path)
    source = json.loads((SOURCE / "manifest.json").read_text())
    expected = sorted(
        p.relative_to(SOURCE).as_posix() for p in SOURCE.rglob("*")
        if p.is_file() and p.name not in EXCLUDE and "__pycache__" not in p.parts
    )
    for browser, package in zip(("chrome", "firefox"), packages, strict=True):
        assert package.name == f"dj-digger-{browser}-{source['version']}.zip"
        manifest = source.copy()
        del manifest["key"]
        if browser == "chrome":
            del manifest["browser_specific_settings"]
            manifest["background"] = {"service_worker": "background.js"}
        else:
            manifest["background"] = {"scripts": ["dom.js", "playlist-write.js", "background.js"]}
        with zipfile.ZipFile(package) as zf:
            assert zf.namelist() == expected
            assert json.loads(zf.read("manifest.json")) == manifest
            for name in expected:
                if name != "manifest.json":
                    assert zf.read(name) == (SOURCE / name).read_bytes(), name
    first = [path.read_bytes() for path in packages]
    assert [path.read_bytes() for path in build(tmp_path)] == first  # deterministic
