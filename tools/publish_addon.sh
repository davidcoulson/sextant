#!/usr/bin/env bash
# Publish an add-on: tools/publish_addon.sh <addon> <ref> <install checkout> <commit>|--dry-run
# The install repository's own Publish workflow (addons/<addon>/.github/workflows/publish.yaml) runs it. This checkout
# of Sextant must be at <ref>, with its history, and <install checkout> is the install repository's main, with its tags.
# The build is left in ./build, which must not exist yet: the tree, and the zip beside it.
# A publish is one commit pushed there and a release holding the zip. It needs GH_TOKEN, a full Sextant release as
# <ref>, and the commit that was approved as that release. A dry run takes any ref and needs no token: it builds and
# says what a publish would do.
# A publish can break off anywhere. Each run looks at what is there and does what is missing, so running it again is
# always the way to finish.
set -euo pipefail

fail() { echo "::error::$*" >&2; exit 1; }
# By number, field by field: 2026.12.10.1 is newer than 2026.12.9.1.
is_last() { [ "$(printf '%s\n' "$1" "$2" | sort -V | tail -n 1)" = "$1" ]; }

[[ $# -eq 4 && "$4" =~ ^([0-9a-f]{40}|--dry-run)$ ]] \
  || fail "usage: tools/publish_addon.sh <addon> <ref> <install checkout> <commit>|--dry-run"
addon="$1" ref="$2" approved="$4" dry_run=""
[ "$4" != --dry-run ] || dry_run=1
# Not shown when refused: GitHub's runner takes orders from the lines a script prints.
[[ "$addon" =~ ^[a-z0-9_]+$ ]] || fail "That is not an add-on's name"
[[ "$ref" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] || fail "That is not a ref"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
commit="$(git -C "$root" rev-parse HEAD)"
build="$PWD/build"
code="custom_components/$addon"
# The install repository belongs to whoever the add-on's manifest says owns Sextant.
documentation="$(jq -r .documentation "$root/addons/$addon/$code/manifest.json")"
[[ "$documentation" =~ ^https://github\.com/([A-Za-z0-9-]+)/ ]] || fail "The manifest's documentation is not on GitHub"
repo="${BASH_REMATCH[1]}/${addon//_/-}"
# Every file in it is replaced below, so it must be the right repository, with nothing in it that is not committed.
install="$(git -C "$3" rev-parse --show-toplevel)"
origin="$(git -C "$install" config remote.origin.url || true)"
[ "${origin%.git}" = "https://github.com/$repo" ] || fail "The folder is not a checkout of $repo"
[ -z "$(git -C "$install" status --porcelain --ignored)" ] || fail "The install checkout has files of its own"

# No leading zeros: 2026.012.1.1 would be another name for the same version.
if [[ "$ref" =~ ^20[0-9]{2}(\.(0|[1-9][0-9]?)){2}\.(0|[1-9][0-9]*)$ ]]; then
  version="$ref"
else
  version=9999.0.0.0   # a branch has none; this one passes every check on a version, and nobody takes it for a release
fi

if [ -z "$dry_run" ]; then
  [ "$version" = "$ref" ] || fail "Only a Sextant release tag can be published; try $ref with --dry-run"
  [ -n "${GH_TOKEN:-}" ] || fail "GH_TOKEN is empty"
  [ "$commit" = "$approved" ] || fail "This checkout of Sextant is not at the approved commit"
  [ "$(git -C "$root" rev-parse --verify --quiet "refs/tags/$ref^{commit}")" = "$commit" ] \
    || fail "This checkout of Sextant is not at the tag $ref"
  git -C "$root" diff --quiet HEAD -- || fail "This checkout of Sextant has uncommitted changes"
  [ "$(gh release view "$ref" -R davidcoulson/sextant --json isDraft,isPrerelease --jq '.isDraft or .isPrerelease')" = false ] \
    || fail "$ref is not a full Sextant release"
fi

# A warning only: the token may not push workflows, so a person has to copy them.
for file in publish.yaml validate.yaml; do
  cmp -s "$install/.github/workflows/$file" "$root/addons/$addon/.github/workflows/$file" \
    || echo "::warning::$repo's .github/workflows/$file differs from Sextant's addons/$addon/.github/workflows/$file at $ref: copy it by hand, unless the one there is newer"
done

"$root/tools/build_addon.sh" "$addon" "$version" "$build/tree"
[ ! -e "$build/tree/.github" ] || fail "The built tree holds .github"

cd "$install"
newest="$({ git tag | grep -E '^[0-9]+(\.[0-9]+)+$' || true; } | sort -V | tail -n 1)"
# What main holds: the version, the commit that last changed anything but .github, and the Sextant commit it names.
# Of that commit alone, so files edited by hand since do not pass for the published ones.
pushed="$(jq -r .version "$code/manifest.json" 2> /dev/null || true)"
[[ "$pushed" =~ ^[0-9]+(\.[0-9]+)+$ ]] || pushed=""
last_change() { git log -1 --format="$1" -- . ':!.github'; }
source="$(last_change '%(trailers:key=Source-Commit,valueonly)')"

# Unchanged only when nothing it is built from has changed since that commit.
if [ -n "$pushed" ] && [[ "$source" =~ ^[0-9a-f]{40}$ ]] && git -C "$root" merge-base --is-ancestor "$source" "$commit" \
  && git -C "$root" diff --quiet "$source" "$commit" -- "addons/$addon" LICENSE tools/build_addon.sh; then
  echo "Nothing new to publish: $addon has not changed since $pushed"
  [ -z "$dry_run" ] || exit 0
  version="$pushed"   # its release may still be missing
else
  if [ "$version" = "$newest" ] || ! is_last "$version" "$newest"; then
    fail "$version is not newer than $newest, which $repo has already"
  fi
  if [ -n "$pushed" ] && ! is_last "$version" "$pushed"; then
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
  git diff --cached --quiet || git commit -qm "Sextant $version" -m "Source-Commit: $commit"
  gh auth setup-git   # git asks gh for the token, so it is in no URL and no file
  GIT_TERMINAL_PROMPT=0 git push --quiet "https://github.com/$repo.git" HEAD:refs/heads/main
fi

# The release of what main holds now. GitHub makes the tag when the release is published.
made="$(last_change %H)"
tagged="$(git rev-parse --verify --quiet "refs/tags/$version^{commit}" || true)"
[ -z "$tagged" ] || [ "$tagged" = "$made" ] || fail "The tag $version in $repo is not at the commit that holds $version"
zip="$build/$addon.zip"
git archive --format=zip -o "$zip" "$made:$code"   # from the commit, which may be of an earlier run than this build
# From the list, which has drafts too and is empty when there is none, so an error is never taken for "none".
release="$(gh api --paginate "repos/$repo/releases" --jq ".[] | select(.tag_name == \"$version\")
  | \"\(.draft) \(any(.assets[]; .name == \"$addon.zip\" and .state == \"uploaded\"))\"" | sort | sed -n 1p)"
case "$release" in   # "<draft> <has its zip>"
  "false true") echo "$version is published already" ;;
  "false false") gh release upload "$version" "$zip" -R "$repo" --clobber ;;
  "true "*)   # its zip may be of another try
    gh release upload "$version" "$zip" -R "$repo" --clobber
    gh release edit "$version" -R "$repo" --draft=false --target "$made" ;;
  *) gh release create "$version" "$zip" -R "$repo" --target "$made" \
    --title "$version" --notes "Built from https://github.com/davidcoulson/sextant/releases/tag/$version" ;;
esac
echo "commit=$made" >> "${GITHUB_OUTPUT:-/dev/null}"   # for the workflow, which validates it
echo "$repo has $addon $version"
