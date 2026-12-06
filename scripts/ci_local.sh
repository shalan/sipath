#!/usr/bin/env bash
# The GitHub Actions checks, run on this machine instead.
#
#   scripts/ci_local.sh            unit: what .github/workflows/unit.yml runs
#   scripts/ci_local.sh live [C..] live: doctor, validate and the live test classes C (default: the
#                                  workflow's blocks group), as .github/workflows/live.yml runs them
#   scripts/ci_local.sh all        both
#
# unit runs the unit tests on the host Python (PYTHON, default python3) and on the locked ORFS image's
# Python 3.10 (the oldest supported), the example RTL simulations (iverilog), the reference-docs check
# and the wheel check (built in the ORFS image, which has setuptools). A step whose tool is missing is
# reported SKIPPED, never passed. Exit 1 when any step failed.
set -uo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
mode="${1:-unit}"; shift || true
results=()
failed=0

step() {  # step <name> <command...>
  local name="$1"; shift
  printf '\n=== %s\n' "$name"
  local t0=$SECONDS
  if "$@"; then results+=("PASS     $name ($((SECONDS - t0)) s)")
  else results+=("FAIL     $name ($((SECONDS - t0)) s)"); failed=1; fi
}
skip() { results+=("SKIPPED  $1: $2"); printf '\n=== %s: SKIPPED (%s)\n' "$1" "$2"; }

orfs_image() { "$PY" -c 'from sipath.toolchain import image; print(image("orfs"))'; }
in_orfs() {  # a command in the locked ORFS image, the checkout at /work, as this user
  docker run --rm --init --platform linux/amd64 -u "$(id -u):$(id -g)" -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e PIP_DISABLE_PIP_VERSION_CHECK=1 \
    -v "$PWD:/work" -w /work "$ORFS" bash -c "$1"
}
have_orfs() { command -v docker >/dev/null && ORFS="$(orfs_image)" && docker image inspect "$ORFS" >/dev/null 2>&1; }

docs_current() {
  local keep; keep="$(mktemp)"; cp docs/reference.md "$keep"
  "$PY" -m sipath docs >/dev/null || return 1
  if ! diff -q "$keep" docs/reference.md >/dev/null; then
    echo "docs/reference.md was stale; regenerated (review and commit it):"; diff "$keep" docs/reference.md | head -20
    rm -f "$keep"; return 1
  fi
  rm -f "$keep"
}

wheel() {
  # The checkout is bind-mounted at /work. Keep setuptools' build and
  # egg-info directories in the container along with the wheel.
  in_orfs 'set -e
           d=$(mktemp -d)
           mkdir "$d/project" "$d/dist"
           cp -R pyproject.toml README.md LICENSE sipath "$d/project/"
           python3 -m pip wheel -q --no-deps --no-build-isolation -w "$d/dist" "$d/project" >/dev/null
           scripts/check_wheel.sh "$d"/dist/*.whl && echo "wheel ok: $(basename "$d"/dist/*.whl)"'
}

unit() {
  step "unit tests, $("$PY" --version 2>&1)" "$PY" -m unittest sipath.tests.test_unit
  if have_orfs; then
    step "unit tests, Python 3.10 (ORFS image)" in_orfs "python3 -m unittest sipath.tests.test_unit"
  else
    skip "unit tests, Python 3.10" "the locked ORFS image is not pulled"
  fi
  if command -v iverilog >/dev/null; then
    step "example RTL simulations" "$PY" -m unittest sipath.tests.test_route_search.RouteSearchRtl
  else
    skip "example RTL simulations" "no iverilog"
  fi
  step "reference docs are current" docs_current
  if have_orfs; then step "wheel carries the package data" wheel
  else skip "wheel carries the package data" "the locked ORFS image is not pulled"; fi
}

live() {
  local classes=("$@")
  if [ ${#classes[@]} -eq 0 ]; then
    read -r -a classes <<<"$("$PY" -c 'import yaml
w = yaml.safe_load(open(".github/workflows/live.yml"))
print(next(m["classes"] for m in w["jobs"]["live"]["strategy"]["matrix"]["include"] if m["group"] == "blocks"))')"
  fi
  step "readiness (sipath doctor)" "$PY" -m sipath doctor
  step "inputs and scheduler rules (sipath validate)" "$PY" -m sipath validate
  step "live tests: ${classes[*]}" env SIPATH_LIMITS_IGNORE=max_runtime_s \
    "$PY" -m sipath.tests.run_live -j "${LIVE_JOBS:-2}" "${classes[@]}"
}

case "$mode" in
  unit) unit ;;
  live) live "$@" ;;
  all) unit; live "$@" ;;
  *) echo "usage: $0 [unit|live [classes...]|all]"; exit 2 ;;
esac

printf '\n=== summary\n'; printf '%s\n' "${results[@]}"
exit $failed
