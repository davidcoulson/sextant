#!/usr/bin/env bash
# Publish an add-on: tools/publish_addon.sh <addon> <ref> <install checkout> [--dry-run]
# The install repository's own Publish workflow (addons/<addon>/.github/workflows/publish.yaml) runs it. This checkout
# of Sextant must be at <ref>, with its history, and <install checkout> is the install repository, with its tags.
# The build is left in ./build, which must not exist yet: the tree, and the zip beside it.
# A publish is one commit pushed there and a release holding the zip. It needs GH_TOKEN, and a full Sextant release as
# <ref>. A dry run takes any ref and needs no token: it builds and says what a publish would do.
set -euo pipefail

fail() { echo "::error::$*" >&2; exit 1; }
# By number, field by field: 2026.12.10.1 is newer than 2026.12.9.1.
is_last() { [ "$(printf '%s\n' "$1" "$2" | sort -V | tail -n 1)" = "$1" ]; }

[ $# -eq 3 ] || { [ $# -eq 4 ] && [ "$4" = --dry-run ]; } \
  || fail "usage: tools/publish_addon.sh <addon> <ref> <install checkout> [--dry-run]"
addon="$1" ref="$2" dry_run="${4:-}"
# Not shown when refused: GitHub's runner takes orders from the lines a script prints.
[[ "$addon" =~ ^[a-z0-9_]+$ ]] || fail "That is not an add-on's name"
[[ "$ref" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] || fail "That is not a ref"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
commit="$(git -C "$root" rev-parse HEAD)"
build="$PWD/build"
repo="davidcoulson/${addon//_/-}"
# Every file in it is replaced below, so it must be the right repository.
install="$(git -C "$3" rev-parse --show-toplevel)"
[[ "$(git -C "$install" remote get-url origin)" =~ /"${repo#*/}"(\.git)?$ ]] || fail "The folder is not a checkout of $repo"

if [[ "$ref" =~ ^20[0-9]{2}\.[0-9]{1,2}\.[0-9]{1,2}\.[0-9]+$ ]]; then
  version="$ref"
else
  version=9999.0.0.0   # a branch has none; this one passes every check on a version, and nobody takes it for a release
fi

if [ -z "$dry_run" ]; then
  [ "$version" = "$ref" ] || fail "Only a Sextant release tag can be published; try $ref with --dry-run"
  [ -n "${GH_TOKEN:-}" ] || fail "GH_TOKEN is empty"
  [ "$(git -C "$root" rev-parse --verify --quiet "refs/tags/$ref^{commit}")" = "$commit" ] \
    || fail "This checkout of Sextant is not at the tag $ref"
  git -C "$root" diff --quiet HEAD -- || fail "This checkout of Sextant has uncommitted changes"
  [ "$(gh release view "$ref" -R davidcoulson/sextant --json isDraft,isPrerelease --jq '.isDraft or .isPrerelease')" = false ] \
    || fail "$ref is not a full Sextant release"
fi

"$root/tools/build_addon.sh" "$addon" "$version" "$build/tree"
# The token may not push workflows, and the install repository keeps its own.
[ ! -e "$build/tree/.github" ] || fail "The built tree holds .github"

cd "$install"
# The Sextant commit its newest release was built from. Of the release, not of the last push: a publish that stopped
# between the two is still to be made. Empty when there is none.
newest="$({ git tag | grep -E '^[0-9]+(\.[0-9]+)+$' || true; } | sort -V | tail -n 1)"
source=""
[ -z "$newest" ] || source="$(git log -1 --grep='^Source-Commit: ' \
  --format='%(trailers:key=Source-Commit,valueonly)' "refs/tags/$newest" --)"
# Left out only when nothing it is built from has changed since that commit.
if [[ "$source" =~ ^[0-9a-f]{40}$ ]] && git -C "$root" merge-base --is-ancestor "$source" "$commit" \
  && git -C "$root" diff --quiet "$source" "$commit" -- "addons/$addon" LICENSE tools/build_addon.sh; then
  echo "Nothing to publish: $addon has not changed since $newest"
  exit 0
fi

if [ "$version" = "$newest" ] || ! is_last "$version" "$newest"; then
  fail "$version is not newer than $newest, which $repo has already"
fi
# A publish that stopped between the push and the release has no tag yet. The same version may finish it.
pushed="$(jq -r .version "custom_components/$addon/manifest.json" 2> /dev/null || true)"
if [[ "$pushed" =~ ^[0-9]+(\.[0-9]+)+$ ]] && ! is_last "$version" "$pushed"; then
  fail "$version is older than $pushed, which was pushed to $repo but not released"
fi

if [ -n "$dry_run" ]; then
  echo "Dry run: $addon would be published from $ref ($commit); its newest release is ${newest:-none}"
  exit 0
fi

# Everything but .github is replaced, so a file the add-on dropped goes from here too.
git rm -rq --ignore-unmatch -- . ':!.github'
cp -r "$build/tree/." .
git add -A
git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
# Nothing to commit when an earlier try pushed and then failed to release.
git diff --cached --quiet || git commit -qm "Sextant $version" -m "Source-Commit: $commit"
gh auth setup-git   # git asks gh for the token, so it is in no URL and no file
export GIT_TERMINAL_PROMPT=0
git push --quiet origin HEAD
made="$(git rev-parse HEAD)"
gh release create "$version" "$build/$addon.zip" -R "$repo" --target "$made" \
  --title "$version" --notes "Built from https://github.com/davidcoulson/sextant/releases/tag/$version"
echo "commit=$made" >> "${GITHUB_OUTPUT:-/dev/null}"   # for the workflow, which validates it
echo "Published $addon $version"
