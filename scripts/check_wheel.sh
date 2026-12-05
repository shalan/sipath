#!/usr/bin/env bash
# The wheel carries the package data and nothing that is not the package's.
# Usage: scripts/check_wheel.sh <wheel>   (used by .github/workflows/unit.yml and scripts/ci_local.sh)
set -euo pipefail
whl="$1"
list="$(python3 -m zipfile -l "$whl")"
missing=0
for f in sipath/toolchain.json sipath/third_party/run_cdlns.py sipath/pdks/sky130A.yaml \
         sipath/harnesses/openframe.yaml sipath/examples/gcd8.yaml sipath/tests/limits.yaml \
         sipath/examples/openframe_gcd8_route_search.yaml sipath/examples/gcd8_macro_route_search.yaml \
         sipath/examples/tb/gcd8_tb.v sipath/examples/tb/openframe_gcd8_tb.v \
         sipath/examples/uart_fifo.yaml sipath/examples/openframe_uart.yaml \
         sipath/examples/rtl/uart_fifo.v sipath/examples/rtl/openframe_uart.v \
         sipath/examples/rtl/uart_fifo.sdc sipath/examples/rtl/openframe_uart.sdc \
         sipath/examples/tb/uart_fifo_tb.v sipath/examples/tb/openframe_uart_tb.v; do
  grep -q "$f" <<<"$list" || { echo "missing from the wheel: $f"; missing=1; }
done
if grep -E "__pycache__|\.pyc|examples/hardened/|examples/tut_|caravel/chip_io" <<<"$list"; then
  echo "the wheel carries files that are not the package's (above)"; exit 1
fi
exit $missing
