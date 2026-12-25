"""The add-on's install tree (tools/build_addon.sh), and the workflows that publish it."""
import json
import os
import re
import subprocess
import textwrap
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
    assert "brand/icon.png" in names   # the Marketplace's check wants it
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
    # Job by job, so a job copied for another add-on cannot go on publishing the first.
    jobs = re.split(r"^  (?=[\w-]+:\n)", RELEASE.read_text().split("\njobs:\n")[1], flags=re.M)
    called = []
    for job in (j for j in jobs if "uses: ./.github/workflows/publish-addon.yaml\n" in j):
        addon = re.search(r"^      addon: (\w+)$", job, re.M)[1]
        condition = re.search(r"^    if: (.+)$", job, re.M)[1]
        assert condition == ("${{ !github.event.release.prerelease"
                             f" && contains(fromJSON(needs.changed-addons.outputs.addons), '{addon}') }}}}")
        assert "      dry_run: false\n" in job
        called.append(addon)
    assert sorted(called) == sorted(p.name for p in (REPO / "addons").iterdir() if p.is_dir())


def test_the_brand_images_are_the_cores():
    mine, cores = ({p.name: p.read_bytes() for p in (package / "brand").glob("*")}
                   for package in (SOURCE / "custom_components" / ADDON, REPO / "custom_components/sextant"))
    assert "icon.png" in mine and mine == cores


@pytest.mark.parametrize(("version", "tags", "newest"), [
    ("2026.12.10.1", [], None),   # the first publish
    ("2026.12.10.1", ["2026.12.9.1", "nightly"], None),
    ("2026.12.9.1", ["2026.12.10.1", "2026.12.8.1"], "2026.12.10.1"),   # lower by number, higher as text
    ("2026.12.10.1", ["2026.12.10.1"], "2026.12.10.1"),
    ("2026.12.10", ["2026.12.10.1"], "2026.12.10.1"),
])
def test_only_a_newer_version_is_pushed(tmp_path, version, tags, newest):
    """The publishing step's own script, against a local install repository and a stand-in for gh."""
    def git(*args, cwd=tmp_path):
        return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout

    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/gh").write_text(f'#!/bin/sh\necho "$*" >> "{tmp_path}/gh.log"\n')
    (tmp_path / "bin/gh").chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}/bin:{os.environ['PATH']}", "HOME": str(tmp_path), "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"),
           "ADDON": ADDON, "VERSION": version, "GH_TOKEN": "none"}
    git("config", "--global", "init.defaultBranch", "main")
    git("config", "--global", "user.name", "t")
    git("config", "--global", "user.email", "t@example.com")
    git("config", "--global", f"url.file://{tmp_path}/.insteadOf", "https://github.com/davidcoulson/")
    remote = tmp_path / "sextant-pets-toybox.git"
    git("init", "-q", "--bare", str(remote))
    git("clone", "-q", str(remote), "seed")
    (tmp_path / "seed/.github").mkdir()
    (tmp_path / "seed/.github/kept").write_text("theirs")
    (tmp_path / "seed/stale").write_text("old")
    git("add", "-A", cwd=tmp_path / "seed")
    git("commit", "-qm", "seed", cwd=tmp_path / "seed")
    for tag in tags:
        git("tag", tag, cwd=tmp_path / "seed")
    git("push", "-q", "--tags", "origin", "HEAD", cwd=tmp_path / "seed")
    (tmp_path / "build/tree").mkdir(parents=True)
    (tmp_path / "build/tree/new").write_text("new")

    step = PUBLISH.read_text().split("- name: Push the tree and create the release\n")[1]
    script = textwrap.dedent(step.split("        run: |\n")[1])
    done = subprocess.run(["bash", "-e", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
    files = git("ls-tree", "-r", "--name-only", "HEAD", cwd=remote).split()
    released = "release create" in (tmp_path / "gh.log").read_text()
    if newest is None:
        assert done.returncode == 0, done.stderr
        assert files == [".github/kept", "new"] and released
    else:
        assert done.returncode != 0
        assert f"{version} is not newer than {newest}" in done.stdout
        assert files == [".github/kept", "stale"] and not released
