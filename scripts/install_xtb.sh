#!/usr/bin/env bash
# Install the pinned xtb release into $HOME/.local.
#
# xtb is a pinned external binary, not a pip dependency: tblite has no external point charges, so the GFN2 tier
# shells out to this build (smeltery.tiers.xtb_singlepoint). `_xtb_env` looks under $XTB_PREFIX, else $HOME/.local,
# and reads the GFN2 parameters from $prefix/share/xtb, which is where the release tarball's layout puts them.
#
# Pinned by version AND digest: a re-tagged asset cannot silently change the engine a measurement was made with.
# Bump both together, and say in the pull request what moved.
set -euo pipefail

VERSION=6.7.1
SHA256=62a8d18778286e815292ee53d76ce447daf460a4dea3782c0f25cbac7019b5df
URL="https://github.com/grimme-lab/xtb/releases/download/v${VERSION}/xtb-${VERSION}-linux-x86_64.tar.xz"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

curl -fsSL --retry 3 --retry-delay 5 --max-time 600 -o "$tmp/xtb.tar.xz" "$URL"
echo "${SHA256}  ${tmp}/xtb.tar.xz" | sha256sum -c -

mkdir -p "$HOME/.local"
tar -xJf "$tmp/xtb.tar.xz" -C "$HOME/.local" --strip-components=1

"$HOME/.local/bin/xtb" --version
if [ -n "${GITHUB_PATH:-}" ]; then
  echo "$HOME/.local/bin" >> "$GITHUB_PATH"
fi
