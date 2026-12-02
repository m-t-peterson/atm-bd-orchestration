#!/usr/bin/env bash
# Build the embedded-capable bd the package tests use (ATM_TEST_BD). CI and `just test` share this script.
set -euo pipefail
rev=22e91788612dfe46f9d3f2ca831aa1ced6602bb1
out="${1:-${XDG_CACHE_HOME:-$HOME/.cache}/atm-bd-orchestration/embedded-bd-$rev}"
if [ ! -x "$out" ]; then
  src="$(mktemp -d)"
  trap 'rm -rf "$src"' EXIT
  git -C "$src" init -q
  git -C "$src" fetch -q --depth 1 https://github.com/gastownhall/beads "$rev"
  git -C "$src" checkout -q --detach FETCH_HEAD
  mkdir -p "$(dirname "$out")"
  (cd "$src" && CGO_ENABLED=1 go build -tags gms_pure_go -o "$out" ./cmd/bd)
fi
echo "$out"
