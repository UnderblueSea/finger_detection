#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
build_dir=$(mktemp -d)
trap 'unlink "$build_dir/test_motion" 2>/dev/null || true; rmdir "$build_dir"' EXIT
"${CC:-cc}" -std=c11 -Wall -Wextra -Werror -Imain \
    tests/test_motion.c main/motion.c main/measure.c -o "$build_dir/test_motion"
"$build_dir/test_motion"
