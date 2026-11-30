# SPDX-License-Identifier: MIT
#
# A CMake build that runs `cargo build` against crates.io, as TheRock
# builds Mirage: a custom target runs cargo on the crate beside this file,
# and the install copies the binary. The lock run of cmake-purifier locks
# what cargo downloads with the crates-io-handler of cargo-purifier.
cmake_minimum_required(VERSION 3.24)
project(purifier-cmake-cargo NONE)

find_program(CARGO cargo REQUIRED)
set(target_dir "${CMAKE_BINARY_DIR}/target")
add_custom_target(
  hello ALL
  COMMAND "${CARGO}" build --release --target-dir "${target_dir}"
  WORKING_DIRECTORY "${CMAKE_CURRENT_SOURCE_DIR}"
  BYPRODUCTS "${target_dir}/release/hello"
  VERBATIM)

install(PROGRAMS "${target_dir}/release/hello" DESTINATION bin)
