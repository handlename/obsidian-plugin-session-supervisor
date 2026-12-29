#!/usr/bin/env bash
# Creates or updates a supervisor directory: gets the svctl that belongs to this skill and runs its `setup`, which puts
# that svctl into the directory. Nothing in the directory changes before there is an svctl of the expected version.
set -euo pipefail
unset CDPATH # with it, cd prints the path

skill=$(cd "$(dirname "$0")/.." && pwd)
releases=https://github.com/handlename/obsidian-plugin-session-supervisor/releases/download
usage='usage: setup.sh --dir <supervisor directory> [--vault <vault>] [--build]
  --build  build svctl from the source in the skill, also when it could be downloaded (needs Go)'

fail() { echo "error: $*" >&2; exit 1; }
sha256() { if command -v shasum >/dev/null; then shasum -a 256; else sha256sum; fi | cut -d ' ' -f 1; }

dir='' build='' take_dir='' args=()
for arg in "$@"; do
  if [ -n "$take_dir" ]; then dir=$arg take_dir=''; fi
  case $arg in
    --build) build=1; continue ;;
    --dir) take_dir=1 ;;
    --dir=*) dir=${arg#--dir=} ;;
    -h | --help) echo "$usage"; exit 0 ;;
  esac
  args+=("$arg")
done
[ -n "$dir" ] || { echo "$usage" >&2; exit 2; }
case $dir in '~' | '~/'*) dir=$HOME${dir#'~'} ;; esac

json=$skill/svctl.json
[ -f "$json" ] || fail "$json is missing: reload the plugin, or in a checkout run \`npm run build\`"
field() { sed -n "s/.*\"$1\": *\"\([^\"]*\)\".*/\1/p" "$json"; }
expected=$(field hash) release=$(field release)
[ -n "$expected" ] || fail "$json names no version of svctl"

is_expected() { [ -x "$1" ] && [ "$("$1" version 2>/dev/null)" = "$expected" ]; }

tmp=$(mktemp -d "${TMPDIR:-/tmp}/svctl-setup.XXXXXX")
trap 'rm -rf "$tmp"' EXIT

# Succeeds with a checked $tmp/svctl. A file with another hash ends setup: building instead would hide the change.
download() {
  local os arch asset want
  os=$(uname -s | tr '[:upper:]' '[:lower:]') arch=$(uname -m)
  case $arch in x86_64) arch=amd64 ;; aarch64) arch=arm64 ;; esac
  asset=svctl-$os-$arch.gz want=$(field "$asset")
  if [ -z "$release" ] || [ -z "$want" ]; then
    [ -z "$release" ] || echo "release $release has no svctl for $os/$arch" >&2
    return 1
  fi
  echo "downloading $releases/$release/$asset" >&2
  curl -fsSL --proto '=https' --proto-redir '=https' --connect-timeout 10 --max-time 240 --retry 2 \
    -o "$tmp/$asset" "$releases/$release/$asset" || return 1
  [ "$(sha256 <"$tmp/$asset")" = "$want" ] ||
    fail "the SHA-256 of the downloaded $asset is not the one this plugin expects; nothing was installed"
  gunzip -c "$tmp/$asset" >"$tmp/svctl" && chmod 755 "$tmp/svctl"
}

# The version of the source in the skill, computed as in scripts/build-svctl.mjs.
source_hash() {
  (cd "$skill/svctl" && find . -type f | sed 's|^\./||' |
    LC_ALL=C grep -Ev '(^|/)\.|^cmd/|_test\.go$|_guardcrash\.go$|(^|/)compare_[A-Za-z0-9_]+\.go$' | LC_ALL=C sort |
    while IFS= read -r path; do printf '%s\0' "$path"; cat "$path"; printf '\0'; done) | sha256 | cut -c 1-12
}

build_here() {
  command -v go >/dev/null || return 1
  local hash
  hash=$(source_hash)
  [ "$hash" = "$expected" ] || fail "the source in $skill/svctl is version $hash, but svctl.json expects $expected: reload the plugin, or in a checkout run \`npm run build\`"
  echo "building svctl from $skill/svctl" >&2
  # Everything it needs is in the source, so nothing is fetched.
  (cd "$skill/svctl" && CGO_ENABLED=0 GOOS='' GOARCH='' GOFLAGS='' GOENV=off GOWORK=off GOPROXY=off GOTOOLCHAIN=local \
    go build -trimpath -buildvcs=false -ldflags "-s -w -X main.sourceHash=$hash" -o "$tmp/svctl" .)
}

svctl=$tmp/svctl
if [ -z "$build" ] && is_expected "$dir/.supervisor/svctl"; then
  svctl=$dir/.supervisor/svctl
elif [ -z "$build" ] && is_expected "$skill/../build/svctl"; then
  svctl=$skill/../build/svctl # made by `npm run build` in a checkout
elif { [ -n "$build" ] || ! download; } && ! build_here; then
  fail "there is no svctl for this machine: it could not be downloaded, and it could not be built (that needs Go, https://go.dev/dl/, in the version of $skill/svctl/go.mod or later). Nothing was changed"
fi
is_expected "$svctl" || fail "the new svctl does not run on this machine as version $expected; nothing was installed"
"$svctl" setup --skill "$skill" "${args[@]}"
