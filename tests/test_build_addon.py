"""The add-on's install tree (tools/build_addon.sh), and the workflows that publish it."""
import json
import os
import re
import shutil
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


def test_only_what_git_tracks_is_built(tmp_path):
    """Built by hand, whatever lies in the add-on's folder would be published with it."""
    repo = tmp_path / "repo"
    ignored = shutil.ignore_patterns("__pycache__", ".pytest_cache")
    for part in ("addons", "tools"):
        shutil.copytree(REPO / part, repo / part, ignore=ignored)
    shutil.copy(REPO / "LICENSE", repo)
    for args in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    package = repo / "addons" / ADDON / "custom_components" / ADDON
    (package / ".env").write_text("SECRET=1")
    (package / "notes.txt").write_text("mine")
    (package / "frontend/scratch.js").write_text("mine")
    (package / "__pycache__").mkdir()
    (package / "__pycache__/x.pyc").write_text("")
    (repo / "addons" / ADDON / ".env").write_text("SECRET=1")
    done = subprocess.run(["tools/build_addon.sh", ADDON, VERSION, str(tmp_path / "tree")], cwd=repo, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    built = {str(p.relative_to(tmp_path / "tree")) for p in (tmp_path / "tree").rglob("*") if p.is_file()}
    tracked = subprocess.run(["git", "ls-files", "custom_components"], cwd=repo / "addons" / ADDON, check=True, capture_output=True, text=True)
    assert built == {*tracked.stdout.split(), "hacs.json", "LICENSE", "README.md"}
    with zipfile.ZipFile(tmp_path / f"{ADDON}.zip") as made:
        assert not {".env", "notes.txt", "frontend/scratch.js"} & set(made.namelist())


class _Publisher:
    """The workflows' own scripts, against a local install repository, a local Sextant and a stand-in for gh."""

    def __init__(self, tmp_path):
        self.root, self.remote = tmp_path, tmp_path / "sextant-pets-toybox.git"
        (tmp_path / "bin").mkdir()
        (tmp_path / "bin/gh").write_text(f'''#!/bin/sh
echo "$*" >> "{tmp_path}/gh.log"
case "$*" in "release create"*)
  [ ! -e "{tmp_path}/gh-fails" ] || exit 1
  git --git-dir="{self.remote}" tag "$3" ;;
esac
''')
        (tmp_path / "bin/gh").chmod(0o755)
        (tmp_path / "gh.log").write_text("")
        self.env = {**os.environ, "PATH": f"{tmp_path}/bin:{os.environ['PATH']}", "HOME": str(tmp_path),
                    "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"), "ADDON": ADDON, "GH_TOKEN": "none"}
        for name, value in (("init.defaultBranch", "main"), ("user.name", "t"), ("user.email", "t@example.com"),
                            (f"url.file://{tmp_path}/.insteadOf", "https://github.com/davidcoulson/")):
            self.git("config", "--global", name, value)
        self.sextant = tmp_path / "sextant"
        (self.sextant / "addons" / ADDON).mkdir(parents=True)
        (self.sextant / "tools").mkdir()
        self.git("init", "-q", cwd=self.sextant)
        self.change(f"addons/{ADDON}/code", "LICENSE", "tools/build_addon.sh")

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.root, env=self.env, check=True, capture_output=True, text=True).stdout.strip()

    def change(self, *paths):
        """A commit in Sextant that changes these files."""
        for path in paths:
            with (self.sextant / path).open("a") as file:
                file.write("x")
        self.git("add", "-A", cwd=self.sextant)
        self.git("commit", "-qm", "change", cwd=self.sextant)

    def make_install_repository(self, *tags, manifest=None):
        self.git("init", "-q", "--bare", str(self.remote))
        self.git("clone", "-q", str(self.remote), "seed")
        seed = self.root / "seed"
        (seed / ".github").mkdir()
        (seed / ".github/kept").write_text("theirs")
        (seed / "stale").write_text("old")
        if manifest:
            self.write_manifest(seed, manifest)
        self.git("add", "-A", cwd=seed)
        self.git("commit", "-qm", "seed", cwd=seed)
        for tag in tags:
            self.git("tag", tag, cwd=seed)
        self.git("push", "-q", "--tags", "origin", "HEAD", cwd=seed)

    def write_manifest(self, tree, version):
        path = tree / "custom_components" / ADDON / "manifest.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"version": version}))

    def run(self, workflow, step, **env):
        """A step's script, with pipefail too: a workflow gets that by naming its shell."""
        text = workflow.read_text().split(f"- name: {step}\n")[1].split("        run: |\n")[1]
        script = textwrap.dedent(re.match(r"(?: {10}.*\n|\n)+", text)[0])
        return subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=self.sextant, env={**self.env, **env}, capture_output=True, text=True)

    def publish(self, version):
        for left in ("install", "build"):   # each run of the workflow starts clean
            shutil.rmtree(self.sextant / left, ignore_errors=True)
        tree = self.sextant / "build/tree"
        tree.mkdir(parents=True)
        self.write_manifest(tree, version)
        (tree / "new").write_text((self.sextant / "addons" / ADDON / "code").read_text())
        done = self.run(PUBLISH, "Push the tree and create the release", VERSION=version)
        for left in ("install", "build"):
            shutil.rmtree(self.sextant / left, ignore_errors=True)
        return done

    def to_publish(self, version):
        """What the release of this version finds to publish."""
        self.git("tag", version, cwd=self.sextant)
        output = self.root / "output"
        output.write_text("")
        done = self.run(RELEASE, "Compare with what is published", TAG=version, GITHUB_OUTPUT=str(output))
        assert done.returncode == 0, done.stderr
        found = dict(line.split("=", 1) for line in output.read_text().splitlines())
        assert found["version"] == version
        return json.loads(found["addons"])

    def files(self):
        return self.git("ls-tree", "-r", "--name-only", "HEAD", cwd=self.remote).split()

    def released(self):
        return re.findall(r"^release create (\S+)", (self.root / "gh.log").read_text(), re.M)


@pytest.fixture
def publisher(tmp_path):
    return _Publisher(tmp_path)


BUILT = [".github/kept", f"custom_components/{ADDON}/manifest.json", "new"]


@pytest.mark.parametrize(("version", "tags", "newest"), [
    ("2026.12.10.1", [], None),   # the first publish
    ("2026.12.10.1", ["2026.12.9.1", "nightly"], None),
    ("2026.12.9.1", ["2026.12.10.1", "2026.12.8.1"], "2026.12.10.1"),   # lower by number, higher as text
    ("2026.12.10.1", ["2026.12.10.1"], "2026.12.10.1"),
    ("2026.12.10", ["2026.12.10.1"], "2026.12.10.1"),
])
def test_only_a_newer_version_is_pushed(publisher, version, tags, newest):
    publisher.make_install_repository(*tags)
    done = publisher.publish(version)
    if newest is None:
        assert done.returncode == 0, done.stderr
        assert publisher.files() == BUILT and publisher.released() == [version]
    else:
        assert done.returncode != 0
        assert f"{version} is not newer than {newest}" in done.stdout
        assert publisher.files() == [".github/kept", "stale"] and publisher.released() == []


def test_a_manifest_without_a_version_stops_nothing(publisher):
    publisher.make_install_repository(manifest="none")
    assert publisher.publish("2026.12.10.1").returncode == 0


def test_a_publish_names_the_commit_it_was_built_from(publisher):
    publisher.make_install_repository()
    assert publisher.publish("2026.12.10.1").returncode == 0
    trailer = publisher.git("log", "-1", "--format=%s|%(trailers:key=Source-Commit,valueonly)", cwd=publisher.remote)
    assert trailer == f"Sextant 2026.12.10.1|{publisher.git('rev-parse', 'HEAD', cwd=publisher.sextant)}"


def test_a_publish_that_pushed_but_did_not_release_is_finished_and_not_overtaken(publisher):
    publisher.make_install_repository("2026.12.8.1")
    (publisher.root / "gh-fails").touch()
    assert publisher.publish("2026.12.10.1").returncode != 0
    pushed = publisher.git("rev-parse", "HEAD", cwd=publisher.remote)
    (publisher.root / "gh-fails").unlink()
    (publisher.root / "gh.log").write_text("")
    done = publisher.publish("2026.12.9.1")   # newer than every tag, older than what was pushed
    assert done.returncode != 0 and "2026.12.9.1 is older than 2026.12.10.1" in done.stdout
    assert publisher.released() == [] and publisher.git("rev-parse", "HEAD", cwd=publisher.remote) == pushed
    done = publisher.publish("2026.12.10.1")   # the same again
    assert done.returncode == 0, done.stderr
    assert publisher.released() == ["2026.12.10.1"] and publisher.git("rev-parse", "HEAD", cwd=publisher.remote) == pushed


def test_a_release_publishes_what_is_not_published_yet(publisher):
    assert publisher.to_publish("2026.12.1.1") == [ADDON], "there is no install repository"
    publisher.make_install_repository()
    assert publisher.to_publish("2026.12.2.1") == [ADDON], "nothing was published"
    assert publisher.publish("2026.12.2.1").returncode == 0
    publisher.change("README.md")
    assert publisher.to_publish("2026.12.3.1") == []
    for number, path in enumerate((f"addons/{ADDON}/code", "LICENSE", "tools/build_addon.sh"), 4):
        publisher.change(path)
        assert publisher.to_publish(f"2026.12.{number}.1") == [ADDON], path
        publisher.change("README.md")   # and still in the next release, when that one's publish failed or never ran
        assert publisher.to_publish(f"2026.12.{number}.2") == [ADDON], path
        assert publisher.publish(f"2026.12.{number}.2").returncode == 0
        assert publisher.to_publish(f"2026.12.{number}.3") == []


def test_a_push_without_its_release_still_counts_as_unpublished(publisher):
    publisher.make_install_repository()
    assert publisher.publish("2026.12.1.1").returncode == 0
    publisher.change(f"addons/{ADDON}/code")
    (publisher.root / "gh-fails").touch()
    assert publisher.publish("2026.12.2.1").returncode != 0
    assert publisher.to_publish("2026.12.3.1") == [ADDON]


def test_an_add_on_published_from_elsewhere_is_published_again(publisher):
    """Its recorded commit is not one the release was made from: no comparison says what is in it."""
    publisher.make_install_repository()
    publisher.git("switch", "-qc", "side", cwd=publisher.sextant)
    publisher.change("README.md")
    assert publisher.publish("2026.12.1.1").returncode == 0
    publisher.git("switch", "-q", "main", cwd=publisher.sextant)
    assert publisher.to_publish("2026.12.2.1") == [ADDON]


def test_a_publish_waits_for_the_one_before_it():
    job = PUBLISH.read_text().split("\njobs:\n")[1]
    # A dry run has a group of its own: as the newest in line it could take a waiting publish's place.
    assert ("\n    concurrency:\n      group: ${{ inputs.dry_run && github.run_id || inputs.addon }}"
            "\n      cancel-in-progress: false\n") in job
