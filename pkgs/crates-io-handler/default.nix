# SPDX-License-Identifier: MIT
#
# `crates-io-handler`: the HTTP handler of cargo registries
# (crates_io_handler.py), for a purifier whose lock run records a cargo
# build that the build runs itself. It reads the lock run's HTTP records
# on standard input and prints the URLs it claims and the entries that
# replace them, as tools/http_records.py of the purifier library has it.
# A project gives it to such a purifier through that purifier's scope:
#
#   cmake-purifier.overrideScope (_: _: {
#     httpHandlers = [ cargo-purifier.crates-io-handler ];
#   })
{
  lib,
  writeShellApplication,
  python3,
}:
writeShellApplication {
  name = "crates-io-handler";
  runtimeInputs = [ python3 ];
  text = ''
    PYTHONPATH=${dirOf lib.purifier.httpRecordsTool} exec python3 ${./crates_io_handler.py}
  '';
  meta.description = "The HTTP handler of cargo registries for purifier lock runs";
}
