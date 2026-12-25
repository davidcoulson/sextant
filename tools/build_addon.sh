#!/usr/bin/env bash
# Build an add-on's install repository: tools/build_addon.sh <domain> <version> <out_dir>
# Writes the tree into <out_dir>, which must not exist yet, and the release's zip beside it as <domain>.zip.
# The add-on's .github is left out: its workflow is committed to the install repository by hand.
set -euo pipefail

fail() { echo "build_addon: $*" >&2; exit 1; }

[ $# -eq 3 ] || fail "usage: tools/build_addon.sh <domain> <version> <out_dir>"
domain="$1" version="$2" out="$3"
[[ "$domain" =~ ^[a-z0-9_]+$ ]] || fail "'$domain' is not an add-on's name"
[[ "$version" =~ ^[0-9]+(\.[0-9]+)+$ ]] || fail "'$version' is not a version"

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
addon="$root/addons/$domain"
package="$addon/custom_components/$domain"
[ -f "$addon/hacs.json" ] || fail "there is no addons/$domain/hacs.json"
# zip would follow one and pack what it points at.
[ -z "$(find "$addon" -type l)" ] || fail "addons/$domain holds a symbolic link"

minimum="$(sed -n 's/^MIN_SEXTANT = "\([0-9.]*\)"$/\1/p' "$package/const.py")"
[[ "$minimum" =~ ^[0-9]+(\.[0-9]+)+$ ]] || fail "no MIN_SEXTANT version in addons/$domain's const.py"
[ "$(printf '%s\n' "$minimum" "$version" | sort -V | tail -n 1)" = "$version" ] \
  || fail "$domain needs Sextant $minimum, which is newer than the version being published, $version"

[ ! -e "$out" ] || fail "$out exists already"
mkdir -p "$out/custom_components"
out="$(cd "$out" && pwd)"
cp -r "$package" "$out/custom_components/"
cp "$addon/hacs.json" "$root/LICENSE" "$out/"
sed "s/@MIN_SEXTANT@/$minimum/g" "$addon/README.md" > "$out/README.md"
find "$out" -name __pycache__ -prune -exec rm -rf {} +

cd "$out/custom_components/$domain"
jq --arg v "$version" '.version = $v' manifest.json > manifest.json.tmp
mv manifest.json.tmp manifest.json
grep -q "\"version\": \"$version\"" manifest.json
zip_file="$(dirname "$out")/$domain.zip"
rm -f "$zip_file"
zip -qr "$zip_file" .
