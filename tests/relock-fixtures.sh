#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
#
# Relocks the test fixtures with this checkout's `cargo-purifier lock`.
#
# The workspace fixture is locked from its manifests. The registry and ssh
# fixtures have hand-written lockfiles, because the registry they name does
# not exist and the SSH host needs keys, so only their content hash is
# written again. Last, tests/fixtures/stale/Cargo.lock is the workspace's
# Cargo.lock with one extra line, which no purifier lockfile was made from.
# A lock of a copy of the workspace fixture, with both lockfiles outside
# it, checks `--lockfile` and `--tool-lockfile`.
#
# Run it from the repository root: tests/relock-fixtures.sh
set -euo pipefail
# The checkout stays as it was, without Python bytecode.
export PYTHONDONTWRITEBYTECODE=1

tools=$(nix build --no-link --print-out-paths '.#cargo-purifier')

"$tools/bin/cargo-purifier" lock --manifest-path tests/fixtures/workspace/Cargo.toml
"$tools/bin/cargo-purifier" lock --manifest-path tests/fixtures/outside/app/Cargo.toml
"$tools/bin/cargo-purifier" lock --manifest-path tests/fixtures/update/Cargo.toml

python3 - tests/fixtures/registry/cargo-purifier.lock.json tests/fixtures/ssh/cargo-purifier.lock.json <<'EOF'
import json, sys
sys.path.insert(0, "pkgs/cargo-purifier")
import cargo_purifier
for path in sys.argv[1:]:
    with open(path) as file:
        lock = json.load(file)
    lock["contentHash"] = cargo_purifier.content_hash(lock)
    with open(path, "w") as file:
        file.write(json.dumps(lock, indent=2, sort_keys=True) + "\n")
EOF

mkdir -p tests/fixtures/stale
{
  cat tests/fixtures/workspace/Cargo.lock
  echo '# changed after cargo-purifier lock'
} >tests/fixtures/stale/Cargo.lock

# A lock with both lockfiles outside the tree starts from the outside
# Cargo.lock, writes the same lockfiles as the lock in the tree, and leaves
# the tree's Cargo.lock as it was.
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp -r tests/fixtures/workspace "$work/tree"
chmod -R u+w "$work/tree"
rm "$work/tree/cargo-purifier.lock.json"
echo '# the tree copy' >>"$work/tree/Cargo.lock"
cp tests/fixtures/workspace/Cargo.lock "$work/Cargo.lock"
"$tools/bin/cargo-purifier" lock --manifest-path "$work/tree/Cargo.toml" \
  --lockfile "$work/cargo-purifier.lock.json" --tool-lockfile "$work/Cargo.lock"
cmp "$work/Cargo.lock" tests/fixtures/workspace/Cargo.lock
cmp "$work/cargo-purifier.lock.json" tests/fixtures/workspace/cargo-purifier.lock.json
test "$(tail -n 1 "$work/tree/Cargo.lock")" = '# the tree copy'
test ! -e "$work/tree/cargo-purifier.lock.json"

# The cmake-cargo fixture is a CMake build that runs cargo. cmake-purifier
# locks it with the crates-io-handler, as the check cmake-cargo-tools has
# them, and an empty CARGO_HOME, so that cargo fetches everything it reads.
system=$(nix eval --impure --raw --expr builtins.currentSystem)
cmakeCargoTools=$(nix build --no-link --print-out-paths ".#checks.$system.cmake-cargo-tools")
CARGO_HOME="$work/cargo-home" PATH="$cmakeCargoTools/bin:$PATH" \
  cmake-purifier lock -S tests/fixtures/cmake-cargo
