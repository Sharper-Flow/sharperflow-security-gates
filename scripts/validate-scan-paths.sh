#!/usr/bin/env bash
# Semgrep accepts explicit targets even when --exclude matches them.
set -euo pipefail

rules="$(realpath -m -- .sharperflow-security-gates)"
for target in "$@"; do
  resolved="$(realpath -m -- "${target}")"
  case "${resolved}" in
    "${rules}"|"${rules}"/*)
      echo "::error::scan-paths must not target the packaged rules checkout: ${target}" >&2
      exit 1
      ;;
  esac
done
