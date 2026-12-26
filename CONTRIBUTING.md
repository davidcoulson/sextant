# Contribution guidelines

Contributing to this project should be as easy and transparent as possible, whether it's:

- Reporting a bug
- Discussing the current state of the code
- Submitting a fix
- Proposing new features

## Github is used for everything

Github is used to host code, to track issues and feature requests, as well as accept pull requests.

Pull requests are the best way to propose changes to the codebase.

1. Fork the repo and create your branch from `main`.
2. If you've changed something, update the documentation.
3. Test your contribution (see [Testing](#testing)).
4. Issue that pull request!

## Any contributions you make will be under the MIT Software License

In short, when you submit code changes, your submissions are understood to be under the same [MIT License](http://choosealicense.com/licenses/mit/) that covers the project. Feel free to contact the maintainers if that's a concern.

## Report bugs using Github's [issues](../../issues)

GitHub issues are used to track public bugs.
Report a bug by [opening a new issue](../../issues/new/choose); it's that easy!

## Write bug reports with detail, background, and sample code

**Great Bug Reports** tend to have:

- A quick summary and/or background
- Steps to reproduce
  - Be specific!
  - Give sample code if you can.
- What you expected would happen
- What actually happens
- Notes (possibly including why you think this might be happening, or stuff you tried that didn't work)

People _love_ thorough bug reports. I'm not even kidding.

## Testing

The backend has a unit-test suite under [`tests/`](./tests) that runs against
the real integration modules with the Home Assistant runtime stubbed out (see
`tests/conftest.py`), so it needs no HA install — only the numeric libraries
the positioning/geometry code uses.

From the repository root:

```console
$ pip install -r requirements_test.txt
$ pytest tests/ -q
```

CI runs the same suite plus a byte-compile of the integration and a
`node --check` of the frontend on every push and pull request
(`.github/workflows/test.yaml`), alongside Hassfest/HACS validation
(`.github/workflows/validate.yaml`). Please keep the suite green and add tests
for new positioning, calibration, or election logic.

For end-to-end testing in a running Home Assistant, the
[integration_blueprint template](https://github.com/custom-components/integration_blueprint)
provides a VS Code dev-container with a standalone HA instance.

## What add-ons put on the pages

The panel, its pages and the where card draw lists that a built-in or an
add-on registers into: map layers, editor tools, Things sections and options,
room options, Live badges and details, card badges, tabs and pictures. The
header of `custom_components/sextant/frontend/sextant-addons.js` is the
contract: each list's fields, when they are called and what they are handed.
A feature of the core's own registers with `builtin()`, as
`sextant-layer-wifi.js` does.

`tests/frontend/fixtures/every-slot-addon.js` has a good and a failing
registration in every list, and `every-slot.test.mjs` runs the pages with
them. A new list, or a new function in one, gets a line in both.

## License

By contributing, you agree that your contributions will be licensed under its MIT License.

## Releasing

Publish a GitHub release whose tag is the new version (`2026.12.2.8`, no
`v`). The release workflow writes that version into `manifest.json` and
`frontend/sextant-version.js` before it builds `sextant.zip`, so nothing is
bumped by hand; the copies on `main` keep the last hand-set version. The frontend is served from disk, so a release that only
touches `frontend/` needs a page reload, not a Home Assistant restart; the
panel asks for a restart only when the Python sources on disk differ from
the ones that were loaded.

### Publishing an add-on

Sextant's release publishes only Sextant. Each add-on in `addons/` has an
install repository, where the Marketplace finds it (`sextant_pets_toybox` has
`davidcoulson/sextant-pets-toybox`), and that repository fetches the add-on
from here itself. No token is stored anywhere: its workflow reads this public
repository and writes to its own with the token GitHub gives every run.

After a Sextant release, open the install repository's Actions, choose
**Publish** and run it. Left empty, `ref` is Sextant's newest full release. It
also runs once a day, but GitHub switches off scheduled workflows in a
repository with no activity for 60 days, so running it by hand is the
dependable way.

- The add-on gets Sextant's version. When nothing it is built from (its folder,
  `LICENSE` and `tools/build_addon.sh`) has changed since its newest release,
  the run says so and publishes nothing. Each publish commit names the Sextant
  commit it was built from (`Source-Commit:`), and that is what is compared.
- Refused: anything but the tag of a full Sextant release, a release older than
  the add-on's `MIN_SEXTANT`, and a version not newer than what the install
  repository has.
- If a publish fails or breaks off, run it again: it looks at what the install
  repository has and does what is missing (push, tag, release, zip). Do that
  before copying workflow files there.
- Every run ends by validating what is published.

To try it from a branch, run Publish with the branch (or a full commit) as
`ref` and `dry_run` ticked. It says what a publish would do, keeps the tree and
the zip as an artifact of the run, and changes nothing. The version in a
branch's build is 9999.0.0.0. To only build on your own machine, run
`tools/build_addon.sh sextant_pets_toybox <version> <new folder>`; it builds
only files git tracks, so `git add` a new one first.

The work is done by `tools/publish_addon.sh`, taken from the release being
published. Only the two workflow files, in
`addons/<add-on>/.github/workflows/`, are copied to the install repository by
hand, because a publish never touches `.github` there. Copy both whenever
either changes here; a run warns when they differ.

Keep the Publish workflow in the install repository disabled until the first
Sextant release that contains `tools/publish_addon.sh`. With an older release
it fails, every day.

### Reloading while developing

While developing, the `sextant.reload_code` action (admins only) replaces
a restart: it unloads Sextant, imports the Python files from disk again
and sets it up. It leans on Home Assistant internals, so a restart remains
the supported way to load a release. Reload any open Sextant page
afterwards: a map that stays open keeps its old data feed. The `/api/sextant/...` HTTP endpoints,
the config flow and anything in `manifest.json` still need a restart.
So does a service or websocket command you removed or renamed (the old one
stays callable), and a setup that failed part-way: if `reload_code` reports
that the new code did not set up and a second call after the fix fails too,
restart.

With `integration: sextant_pets_toybox` the action reloads that add-on
instead, and leaves Sextant running. An add-on that was not running has no
previous code to go back to: a failure leaves it stopped, and the event's
`version` is then the one on disk.

Every call fires a `hot_reload` event when it finishes, with `domain`, `ok`,
`version` (the code now running), `previous_version` (the code that was running
when the action was called; the same as `version` when nothing changed) and `error`. It's the same event as
[ha-hot-reload](https://github.com/davidcoulson/ha-hot-reload#get-notified)'s,
so one automation can notify about every integration that has it.
