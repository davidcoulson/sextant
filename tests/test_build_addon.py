"""The add-on's install tree (tools/build_addon.sh), and the workflows that publish it."""
import json
import re
import subprocess
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
ADDON = "sextant_pets_toybox"
SOURCE = REPO / "addons" / ADDON
MIN_SEXTANT = re.search(r'^MIN_SEXTANT = "(.+)"$', (SOURCE / "custom_components" / ADDON / "const.py").read_text(), re.M)[1]
# Never below the add-on's own minimum, which the build refuses.
VERSION = max("2026.12.27.1", MIN_SEXTANT, key=lambda v: [int(n) for n in v.split(".")])
PUBLISH = REPO / ".github/workflows/publish-addon.yaml"
RELEASE = REPO / ".github/workflows/release.yaml"


def build(domain, version, out):
    return subprocess.run(["tools/build_addon.sh", domain, version, str(out)], cwd=REPO, capture_output=True, text=True)


def test_the_built_tree_is_what_the_marketplace_needs(tmp_path):
    done = build(ADDON, VERSION, tmp_path / "tree")
    assert done.returncode == 0, done.stderr
    tree = tmp_path / "tree"
    manifest = json.loads((tree / "custom_components" / ADDON / "manifest.json").read_text())
    # Stamped: browsers keep the add-on's module for a month under a path that changes only with this version.
    assert manifest["version"] == VERSION
    assert {p.name for p in tree.iterdir()} == {"custom_components", "hacs.json", "README.md", "LICENSE"}   # no tests, no .github
    assert [p.name for p in (tree / "custom_components").iterdir()] == [ADDON]
    assert not list(tree.rglob("__pycache__"))
    with zipfile.ZipFile(tmp_path / f"{ADDON}.zip") as made:
        names = [n for n in made.namelist() if not n.endswith("/")]
        assert json.loads(made.read("manifest.json"))["version"] == VERSION
    package = tree / "custom_components" / ADDON
    assert sorted(names) == sorted(str(p.relative_to(package)) for p in package.rglob("*") if p.is_file())
    assert json.loads((tree / "hacs.json").read_text()) == {
        "name": "Sextant Pets Toybox", "zip_release": True, "filename": f"{ADDON}.zip", "homeassistant": "2026.10.0"}
    readme = (tree / "README.md").read_text()
    assert f"Sextant {MIN_SEXTANT} or later" in readme and "@MIN_SEXTANT@" not in readme


@pytest.mark.parametrize(("domain", "version"), [
    ("../sextant", VERSION), ("a;b", VERSION), ("", VERSION), ("no_such_addon", VERSION), (f"{ADDON}\nx", VERSION),
    (ADDON, "1.0$(id)"), (ADDON, "1"), (ADDON, f"v{VERSION}"), (ADDON, f"{VERSION}\nx"), (ADDON, ""),
])
def test_a_domain_or_version_that_is_not_one_is_refused(tmp_path, domain, version):
    assert build(domain, version, tmp_path / "tree").returncode != 0
    assert not list(tmp_path.iterdir())


def test_a_minimum_from_the_future_is_refused(tmp_path):
    done = build(ADDON, "2026.9.30.12", tmp_path / "tree")   # lower by number, higher as text
    assert done.returncode != 0
    assert "2026.9.30.12" in done.stderr and MIN_SEXTANT in done.stderr
    assert not list(tmp_path.iterdir())


def test_an_existing_folder_is_refused(tmp_path):
    (tmp_path / "tree").mkdir()
    assert build(ADDON, VERSION, tmp_path / "tree").returncode != 0


# The test requirements have no YAML parser, so these read the workflows as text.
@pytest.mark.parametrize("path", [PUBLISH, RELEASE, SOURCE / ".github/workflows/validate.yaml"], ids=lambda p: p.name)
def test_the_workflows_are_hardened(path):
    text = path.read_text()
    assert "pull_request_target" not in text
    assert "\npermissions:\n  contents: read\n" in text
    assert text.count("contents: write") == (path == RELEASE)   # the job that uploads sextant.zip
    for line in text.splitlines():
        if "${{" in line:   # a whole value of a key, never part of a script
            assert re.fullmatch(r"\s+(?!run:)[\w-]+: \$\{\{[^}]*\}\}( +#.*)?", line), line
        if uses := re.search(r"uses: *(\S+)", line):
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}|\./\.github/workflows/publish-addon\.yaml", uses[1]), line


def test_the_token_goes_only_to_the_step_that_publishes():
    text = PUBLISH.read_text()
    assert text.count("secrets.") == 1 and "environment: addons\n" in text
    assert "secrets." in text.split("- name: Push the tree and create the release\n")[1]


def test_a_release_publishes_every_addon():
    text = RELEASE.read_text()
    called = re.findall(r"uses: \./\.github/workflows/publish-addon\.yaml\n    with:\n      addon: (\w+)\n", text)
    assert sorted(called) == sorted(p.name for p in (REPO / "addons").iterdir() if p.is_dir())
    assert text.count("dry_run: false") == len(called)
