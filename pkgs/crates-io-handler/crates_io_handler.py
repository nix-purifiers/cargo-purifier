# SPDX-License-Identifier: MIT
"""The HTTP handler of cargo registries, for a purifier whose lock run
records a cargo build that the build runs itself, as a CMake build that
runs `cargo build` does (tools/http_records.py of the purifier library
describes the protocol).

cargo reads a registry over its sparse protocol: the registry's
config.json, which names the download URL of the crates, an index file
per crate, and the .crate files it builds. An index file holds a line
per published version of its crate, so it changes whenever the crate
publishes one, and a file entry of it would go stale. cargo also reads
the index files of crates it never downloads, such as the crates for
another target, because it resolves the whole Cargo.lock.

The handler takes the locked packages from the Cargo.lock files under
the lock run's source and build directories (CMAKE_PURIFIER_SOURCE_DIR
and CMAKE_PURIFIER_BUILD_DIR). For each registry of those packages that
the lock run read, it claims every response under the registry's index
and every download of a locked crate. Each .crate file becomes a file
entry. config.json and each index file become inline entries, fetched
again from the registry: an index file keeps only the lines of the
locked versions, each with the checksum that Cargo.lock has. A relock of
the same Cargo.lock writes the same entries, as long as the registry
yanks none of them.

A cargo with a cache, $CARGO_HOME/registry, reads no index file and
downloads no crate that the cache holds, so the lock run would miss them.
The handler refuses a lock run whose CARGO_HOME holds a crate or an index
file that the lock run did not fetch, and one in which cargo revalidated
an index file (a 304 response). It reads CARGO_HOME as cargo does, from
the environment or as ~/.cargo.
"""
import base64
import glob
import json
import os
import sys
import tomllib
import urllib.parse
import urllib.request

import http_records

# The Cargo.lock source of crates.io, whatever protocol cargo reads it
# with, and the index cargo reads it from over the sparse protocol.
CRATES_IO_SOURCE = "registry+https://github.com/rust-lang/crates.io-index"
CRATES_IO_INDEX = "https://index.crates.io/"

USER_AGENT = "cargo-purifier crates-io-handler"


class HandlerError(Exception):
    pass


def registry_index(source):
    """The sparse index URL of a Cargo.lock source, with a trailing slash,
    or None for a source that is not a registry read over HTTP."""
    if source == CRATES_IO_SOURCE:
        return CRATES_IO_INDEX
    if source.startswith("sparse+"):
        return source[len("sparse+") :].rstrip("/") + "/"
    return None


def cargo_locks(directories):
    """The Cargo.lock files under the directories. A directory with a
    .cargo_vcs_info.json is a crate that cargo unpacked, whose Cargo.lock
    cargo does not read, so it is left out with everything under it."""
    found = []
    for top in directories:
        for root, dirs, files in os.walk(top):
            if ".cargo_vcs_info.json" in files:
                dirs[:] = []
                continue
            dirs[:] = sorted(d for d in dirs if d != ".git")
            if "Cargo.lock" in files:
                found.append(os.path.join(root, "Cargo.lock"))
    return sorted(found)


def locked_packages(lock_texts):
    """The registry packages of Cargo.lock texts: {index URL: {(name,
    version): hex SHA-256}}."""
    packages = {}
    for text in lock_texts:
        lock = tomllib.loads(text)
        # Cargo.lock version 1 keeps the checksums in [metadata].
        metadata = lock.get("metadata", {})
        for package in lock.get("package", []):
            index = registry_index(package.get("source", ""))
            if index is None:
                continue
            name, version = package["name"], package["version"]
            checksum = package.get("checksum") or metadata.get(f"checksum {name} {version} ({package['source']})")
            if checksum is None:
                raise HandlerError(f"Cargo.lock has no checksum of {name} {version}")
            packages.setdefault(index, {})[(name, version)] = checksum
    return packages


def index_prefix(name):
    """The directory of a crate's file in a sparse index, as cargo names it,
    with the crate name's case."""
    if len(name) <= 2:
        return str(len(name))
    if len(name) == 3:
        return f"3/{name[0]}"
    return f"{name[:2]}/{name[2:4]}"


def download_url(dl, name, version, checksum):
    """The URL cargo downloads a crate from, by the `dl` of the registry's
    config.json (the registry index format of the Cargo book)."""
    markers = {
        "{crate}": name,
        "{version}": version,
        "{prefix}": index_prefix(name),
        "{lowerprefix}": index_prefix(name).lower(),
        "{sha256-checksum}": checksum,
    }
    if not any(marker in dl for marker in markers):
        return f"{dl}/{name}/{version}/download"
    for marker, value in markers.items():
        dl = dl.replace(marker, value)
    return dl


def sri(checksum):
    """The SRI hash of a hex SHA-256."""
    return "sha256-" + base64.b64encode(bytes.fromhex(checksum)).decode()


def fetch(url):
    """The body of a URL, through the proxy of the environment, if any."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read().decode()
    except OSError as error:
        raise HandlerError(f"cannot fetch {url} again: {error}") from error


def index_file(url, body, locked):
    """The index file at `url` with only the lines of the locked versions
    of its crate, in the registry's order."""
    lines = []
    seen = set()
    for line in body.splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        key = (entry["name"], entry["vers"])
        if key not in locked:
            continue
        if entry["cksum"] != locked[key]:
            raise HandlerError(f"{url} has the checksum {entry['cksum']} for {key[0]} {key[1]}, and Cargo.lock {locked[key]}")
        lines.append(line)
        seen.add(key)
    missing = sorted(key for key in locked if key not in seen)
    if missing:
        raise HandlerError(f"{url} has no line for {', '.join(f'{n} {v}' for n, v in missing)}")
    return "".join(line + "\n" for line in lines)


def cached(cargo_home):
    """The cache of a CARGO_HOME: the file names of its crates, and the
    paths of its index files in their index."""
    crates, index_files = set(), set()
    registry = os.path.join(cargo_home, "registry")
    for directory in glob.glob(os.path.join(registry, "cache", "*")):
        crates.update(name for name in os.listdir(directory) if name.endswith(".crate"))
    for directory in glob.glob(os.path.join(registry, "index", "*", ".cache")):
        for root, _, files in os.walk(directory):
            index_files.update(os.path.relpath(os.path.join(root, f), directory) for f in files)
    return crates, index_files


def handle(records, lock_texts, cargo_home, fetch=fetch):
    """The claimed URLs and the entries, from the records of a lock run,
    the texts of the Cargo.lock files of its build and its CARGO_HOME."""
    packages = locked_packages(lock_texts)
    if CRATES_IO_INDEX not in packages and any(r["url"].startswith(CRATES_IO_INDEX) for r in records):
        raise HandlerError(f"the lock run read {CRATES_IO_INDEX}, and no Cargo.lock under the source and build directories locks a crate of it")
    gets = http_records.successful_gets(records)
    claimed, entries = [], []
    fetched_crates, fetched_index_files = set(), set()
    for index, locked in sorted(packages.items()):
        under = [r for r in records if r["url"].startswith(index)]
        if not under:
            continue
        revalidated = sorted({r["url"] for r in under if r.get("status") == 304})
        if revalidated:
            raise HandlerError(
                f"cargo revalidated {len(revalidated)} index files of {index} from its cache, such as {revalidated[0]};"
                " lock with an empty CARGO_HOME, so that cargo fetches everything it reads"
            )
        claimed += [r["url"] for r in under]
        config_url = index + "config.json"
        config = fetch(config_url)
        entries.append(http_records.inline_entry(http_records.url_path(config_url), config))
        by_name = {}
        for (name, version), checksum in locked.items():
            by_name.setdefault(name.lower(), {})[(name, version)] = checksum
        for url in sorted({r["url"] for r in under if r["url"] in gets and r["url"] != config_url}):
            name = urllib.parse.urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
            text = index_file(url, fetch(url), by_name.get(name, {}))
            entries.append(http_records.inline_entry(http_records.url_path(url), text))
            fetched_index_files.add(url[len(index) :])
        dl = json.loads(config)["dl"]
        for (name, version), checksum in sorted(locked.items()):
            url = download_url(dl, name, version, checksum)
            if url not in gets:
                continue
            if gets[url]["hash"] != sri(checksum):
                raise HandlerError(f"the lock run downloaded {url} with the hash {gets[url]['hash']}, and Cargo.lock has {sri(checksum)}")
            claimed.append(url)
            entries.append(http_records.file_entry(url, gets[url]["hash"]))
            fetched_crates.add(f"{name}-{version}.crate")
    if packages:
        crates, index_files = cached(cargo_home)
        stale = sorted(crates - fetched_crates) + sorted(index_files - fetched_index_files)
        if stale:
            raise HandlerError(
                f"the cache of {cargo_home} holds {len(stale)} files that the lock run did not fetch, such as {stale[0]};"
                " lock with an empty CARGO_HOME, so that cargo fetches everything it reads"
            )
    return claimed, entries


def main():
    directories = [os.environ[v] for v in ("CMAKE_PURIFIER_SOURCE_DIR", "CMAKE_PURIFIER_BUILD_DIR") if os.environ.get(v)]
    if not directories:
        sys.exit("crates-io-handler: CMAKE_PURIFIER_SOURCE_DIR and CMAKE_PURIFIER_BUILD_DIR name no directories to find Cargo.lock in")
    texts = []
    for path in cargo_locks(directories):
        with open(path) as f:
            texts.append(f.read())
    cargo_home = os.environ.get("CARGO_HOME") or os.path.join(os.path.expanduser("~"), ".cargo")

    def run(records):
        try:
            return handle(records, texts, cargo_home)
        except HandlerError as error:
            sys.exit(f"crates-io-handler: {error}")

    http_records.run(run)


if __name__ == "__main__":
    main()
