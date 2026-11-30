# SPDX-License-Identifier: MIT
"""The crates-io-handler (pkgs/crates-io-handler) on records of lock runs.

The flake check `crates-io-handler` runs it with the handler's directory
and the purifier library's tools on PYTHONPATH, and the packaged handler
in CRATES_IO_HANDLER. The registries are made up: one is served by a
`fetch` that reads a dict, the other by a local HTTP server, for the
packaged handler.
"""
import base64
import hashlib
import http.server
import json
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

import crates_io_handler as handler

DEMO = b"the demo crate"
DEMO_SHA = hashlib.sha256(DEMO).hexdigest()
DEMO_SRI = "sha256-" + base64.b64encode(hashlib.sha256(DEMO).digest()).decode()
OTHER_SHA = "11" * 32


def line(name, version, cksum, deps=()):
    return json.dumps({"name": name, "vers": version, "deps": list(deps), "cksum": cksum, "features": {}, "yanked": False})


def cargo_lock(source, packages):
    text = "version = 4\n"
    for name, version, checksum in packages:
        text += f'\n[[package]]\nname = "{name}"\nversion = "{version}"\nsource = "{source}"\nchecksum = "{checksum}"\n'
    return text


CRATES_IO = handler.CRATES_IO_SOURCE
INDEX = "https://index.crates.io/"
REGISTRY = {
    INDEX + "config.json": '{"dl": "https://static.crates.io/crates", "api": "https://crates.io"}\n',
    # demo 1.1.0 was published after the lock; the other target's crate
    # is read and never downloaded.
    INDEX + "de/mo/demo": line("demo", "1.0.0", DEMO_SHA) + "\n" + line("demo", "1.1.0", "22" * 32) + "\n",
    INDEX + "3/w/win": line("win", "0.1.0", OTHER_SHA) + "\n",
}
LOCK = cargo_lock(CRATES_IO, [("demo", "1.0.0", DEMO_SHA), ("win", "0.1.0", OTHER_SHA)])


def records(*extra):
    return [
        {"method": "GET", "url": INDEX + "config.json", "status": 200, "hash": "sha256-config"},
        {"method": "GET", "url": INDEX + "de/mo/demo", "status": 200, "hash": "sha256-stale"},
        {"method": "GET", "url": INDEX + "3/w/win", "status": 200, "hash": "sha256-stale"},
        {"method": "GET", "url": "https://static.crates.io/crates/demo/1.0.0/download", "status": 200, "hash": DEMO_SRI},
        {"method": "GET", "url": "https://github.com/demo/archive/v1.tar.gz", "status": 200, "hash": "sha256-other"},
        *extra,
    ]


class Handle(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="cargo-home-")

    def handle(self, recorded, lock=LOCK, registry=REGISTRY):
        return handler.handle(recorded, [lock], self.home, fetch=registry.__getitem__)

    def test_claims_the_registry_and_keeps_the_locked_versions(self):
        claimed, entries = self.handle(records())
        self.assertNotIn("https://github.com/demo/archive/v1.tar.gz", claimed)
        self.assertEqual(len(claimed), 4)
        by_path = {entry["path"]: entry for entry in entries}
        self.assertEqual(
            sorted(by_path),
            [
                "https/index.crates.io/3/w/win",
                "https/index.crates.io/config.json",
                "https/index.crates.io/de/mo/demo",
                "https/static.crates.io/crates/demo/1.0.0/download",
            ],
        )
        self.assertEqual(by_path["https/index.crates.io/de/mo/demo"]["contents"], line("demo", "1.0.0", DEMO_SHA) + "\n")
        self.assertEqual(by_path["https/index.crates.io/3/w/win"]["contents"], line("win", "0.1.0", OTHER_SHA) + "\n")
        self.assertEqual(by_path["https/static.crates.io/crates/demo/1.0.0/download"]["hash"], DEMO_SRI)

    def test_a_build_without_cargo_claims_nothing(self):
        other = [{"method": "GET", "url": "https://github.com/demo/archive/v1.tar.gz", "status": 200, "hash": "sha256-other"}]
        self.assertEqual(handler.handle(other, [], self.home, fetch=REGISTRY.__getitem__), ([], []))

    def test_refuses_crates_io_without_a_cargo_lock(self):
        with self.assertRaisesRegex(handler.HandlerError, "no Cargo.lock"):
            handler.handle(records(), [], self.home, fetch=REGISTRY.__getitem__)

    def test_refuses_a_revalidated_index_file(self):
        with self.assertRaisesRegex(handler.HandlerError, "revalidated"):
            self.handle(records({"method": "GET", "url": INDEX + "ot/he/other", "status": 304}))

    def test_refuses_a_cache_the_lock_run_did_not_fill(self):
        cache = Path(self.home, "registry", "cache", "index.crates.io-1949cf8c6b5b557f")
        cache.mkdir(parents=True)
        (cache / "demo-1.0.0.crate").write_bytes(DEMO)
        index = Path(self.home, "registry", "index", "index.crates.io-1949cf8c6b5b557f", ".cache", "de", "mo")
        index.mkdir(parents=True)
        (index / "demo").write_text("cache")
        # What the lock run fetched itself.
        self.handle(records())
        (cache / "win-0.1.0.crate").write_bytes(b"win")
        with self.assertRaisesRegex(handler.HandlerError, "win-0.1.0.crate"):
            self.handle(records())

    def test_refuses_a_checksum_the_index_does_not_have(self):
        lock = cargo_lock(CRATES_IO, [("demo", "1.0.0", DEMO_SHA), ("win", "0.1.0", "33" * 32)])
        with self.assertRaisesRegex(handler.HandlerError, "checksum"):
            self.handle(records(), lock=lock)

    def test_refuses_a_locked_version_the_index_does_not_have(self):
        lock = cargo_lock(CRATES_IO, [("demo", "1.0.0", DEMO_SHA), ("win", "0.2.0", OTHER_SHA)])
        with self.assertRaisesRegex(handler.HandlerError, "no line for win 0.2.0"):
            self.handle(records(), lock=lock)

    def test_refuses_a_download_with_another_hash(self):
        lock = cargo_lock(CRATES_IO, [("demo", "1.0.0", OTHER_SHA)])
        registry = dict(REGISTRY)
        registry[INDEX + "de/mo/demo"] = line("demo", "1.0.0", OTHER_SHA) + "\n"
        with self.assertRaisesRegex(handler.HandlerError, "downloaded"):
            self.handle(records(), lock=lock, registry=registry)


class Names(unittest.TestCase):
    def test_download_urls(self):
        self.assertEqual(
            handler.download_url("https://static.crates.io/crates", "Serde", "1.0.0", "ab"),
            "https://static.crates.io/crates/Serde/1.0.0/download",
        )
        self.assertEqual(
            handler.download_url("https://r.test/{lowerprefix}/{crate}-{version}.crate?sha={sha256-checksum}", "Serde", "1.0.0", "ab"),
            "https://r.test/se/rd/Serde-1.0.0.crate?sha=ab",
        )
        self.assertEqual(handler.download_url("https://r.test/{prefix}/{crate}", "abc", "1", "ab"), "https://r.test/3/a/abc")
        self.assertEqual(handler.download_url("https://r.test/{prefix}/{crate}", "ab", "1", "ab"), "https://r.test/2/ab")

    def test_registry_sources(self):
        self.assertEqual(handler.registry_index(CRATES_IO), INDEX)
        self.assertEqual(handler.registry_index("sparse+https://r.test/index"), "https://r.test/index/")
        self.assertIsNone(handler.registry_index("git+https://github.com/demo/demo#0123"))


class Packaged(unittest.TestCase):
    """The packaged handler, with a registry served over HTTP and the
    directories and CARGO_HOME of a lock run in its environment."""

    def test_reads_the_cargo_locks_of_the_build(self):
        with tempfile.TemporaryDirectory(prefix="crates-io-handler-") as temporary:
            root = Path(temporary)
            served = root / "served"
            (served / "index" / "de" / "mo").mkdir(parents=True)
            (served / "crates").mkdir()
            (served / "crates" / "demo-1.0.0.crate").write_bytes(DEMO)
            (served / "index" / "de" / "mo" / "demo").write_text(line("demo", "1.0.0", DEMO_SHA) + "\n")
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), lambda *a: Quiet(*a, directory=str(served)))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{server.server_address[1]}"
            (served / "index" / "config.json").write_text(json.dumps({"dl": base + "/crates/{crate}-{version}.crate"}))
            try:
                source, build = root / "source", root / "build"
                (source / "crate").mkdir(parents=True)
                (source / "crate" / "Cargo.lock").write_text(cargo_lock(f"sparse+{base}/index/", [("demo", "1.0.0", DEMO_SHA)]))
                # A crate that cargo unpacked, whose Cargo.lock locks a
                # version the registry does not have.
                unpacked = build / "cargo-home" / "registry" / "src" / "r" / "tool-1.0.0"
                unpacked.mkdir(parents=True)
                (unpacked / ".cargo_vcs_info.json").write_text("{}")
                (unpacked / "Cargo.lock").write_text(cargo_lock(f"sparse+{base}/index/", [("demo", "9.9.9", DEMO_SHA)]))
                recorded = [
                    {"method": "GET", "url": f"{base}/index/config.json", "status": 200, "hash": "sha256-config"},
                    {"method": "GET", "url": f"{base}/index/de/mo/demo", "status": 200, "hash": "sha256-stale"},
                    {"method": "GET", "url": f"{base}/crates/demo-1.0.0.crate", "status": 200, "hash": DEMO_SRI},
                ]
                environment = {
                    **os.environ,
                    "CMAKE_PURIFIER_SOURCE_DIR": str(source),
                    "CMAKE_PURIFIER_BUILD_DIR": str(build),
                    "CARGO_HOME": str(root / "empty-cargo-home"),
                    "no_proxy": "127.0.0.1",
                }
                result = subprocess.run(
                    [os.environ["CRATES_IO_HANDLER"]],
                    input="".join(json.dumps(r) + "\n" for r in recorded),
                    capture_output=True,
                    text=True,
                    env=environment,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                output = json.loads(result.stdout)
                self.assertEqual(output["claimed"], sorted(r["url"] for r in recorded))
                contents = {e["path"]: e.get("contents") for e in output["entries"]}
                self.assertEqual(contents["http/127.0.0.1:" + str(server.server_address[1]) + "/index/de/mo/demo"], line("demo", "1.0.0", DEMO_SHA) + "\n")
                self.assertEqual(len(output["entries"]), 3)
            finally:
                server.shutdown()
                server.server_close()


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


if __name__ == "__main__":
    unittest.main()
