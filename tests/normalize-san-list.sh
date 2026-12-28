#!/usr/bin/env bash

# Exercise SAN normalization with the current locale and sort implementation.
# For example, run with LC_ALL=en_US.UTF-8 and uutils 0.8.0's sort in PATH.
set -euo pipefail
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DEHYDRATED_NOOP=NOOP
# shellcheck source=../dehydrated
source "${script_dir}/../dehydrated"

failed=0
check() {
  local actual
  actual="$(printf '%s\n' "$1" | normalize_san_list)"
  if [[ "${actual}" != "$2" ]]; then
    printf 'FAIL: %s\n  expected: %s\n  actual:   %s\n' "$1" "$2" "${actual}" >&2
    failed=1
  else
    printf 'PASS: %s\n' "$1"
  fi
}

check 'domain.com *.domain.com domain.com' '*.domain.com domain.com'
check '*.domain.com domain.com' '*.domain.com domain.com'
check 'domain.com' 'domain.com'
check '*.domain.com' '*.domain.com'
check 'B.example.com a.example.com b.example.com' 'a.example.com b.example.com'
check '2001:0DB8:0:0:0:0:0:1 2001:db8::1 A.example.com' '2001:db8::1 a.example.com'
exit "${failed}"
