# SPDX-License-Identifier: MIT
#
# The crates-io-handler (pkgs/crates-io-handler) with cmake-purifier, the
# purifier whose lock run it serves.
#
# - `crates-io-handler` runs tests/test_crates_io_handler.py on the
#   handler's functions and on the packaged handler.
# - `cmake-cargo` builds tests/fixtures/cmake-cargo with cmake-purifier's
#   buildCMakeProject, from the lockfile that the lock run wrote with the
#   handler: the CMake build runs `cargo build` against crates.io, which
#   the sandbox replays, and the check runs the installed binary.
# - `cmake-cargo-tools` is what tests/relock-fixtures.sh locks the
#   fixture with: cmake-purifier with the handler in its scope, CMake and
#   the Rust toolchain.
{
  pkgs,
  # The overlay of this flake, for the handler, and the cmake-purifier flake.
  overlay,
  cmakePurifier,
  # tools/http_records.py of the purifier library.
  httpRecordsTool,
}:
let
  handler = (pkgs.extend overlay).cargo-purifier.crates-io-handler;
  cmakeScope = (pkgs.extend cmakePurifier.overlays.default).cmake-purifier;
  lockCommand = (cmakeScope.overrideScope (_: _: { httpHandlers = [ handler ]; })).cmake-purifier;

  # cargo writes its registry cache under CARGO_HOME, which must be
  # writable; the sandbox's HOME is not.
  project = cmakeScope.buildCMakeProject {
    src = ./fixtures/cmake-cargo;
    nativeBuildInputs = [
      pkgs.cargo
      pkgs.rustc
    ];
    preConfigure = ''
      export CARGO_HOME=$TMPDIR/cargo-home
    '';
  };
in
{
  crates-io-handler =
    pkgs.runCommand "crates-io-handler"
      {
        nativeBuildInputs = [ pkgs.python3 ];
      }
      ''
        cp ${./test_crates_io_handler.py} test_crates_io_handler.py
        export CRATES_IO_HANDLER=${pkgs.lib.getExe handler}
        PYTHONPATH=${../pkgs/crates-io-handler}:${dirOf httpRecordsTool} \
          python3 -m unittest -v test_crates_io_handler
        touch $out
      '';

  cmake-cargo = pkgs.runCommand "cmake-cargo" { } ''
    [ "$(${project.packages.purifier-cmake-cargo}/bin/hello)" = 42 ]
    touch $out
  '';

  cmake-cargo-tools = pkgs.buildEnv {
    name = "cargo-purifier-cmake-cargo-tools";
    paths = [
      lockCommand
      pkgs.cmake
      pkgs.gnumake
      pkgs.cargo
      pkgs.rustc
      pkgs.stdenv.cc
    ];
  };
}
