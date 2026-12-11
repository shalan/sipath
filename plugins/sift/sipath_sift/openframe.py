"""The ``openframe_sift`` template: a design in the ChipFoundry OpenFrame with SiFT, its scan chains reached through
JTAG alone (``access: jtag``) on five of the frame's pads, so the wrapper keeps the frame's ports exactly."""
from __future__ import annotations

import os

from sipath import registry
from sipath.templates import derive

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates", "openframe_sift")
PADS = 15  # the east edge, next to the row strip: pads 0-14
JTAG = ("tck", "tms", "tdi", "trst", "tdo")


@derive("openframe_sift_pads")
def pads(v: dict) -> dict:
    """Pad 0 the clock, then the core's inputs and outputs, then TCK, TMS, TDI, TRST_N (inputs) and TDO."""
    n, m = v["inputs"], v["outputs"]
    if v["core"] in ("openframe_project_wrapper", f"{v['name']}_wrapper"):
        raise ValueError(f"core {v['core']!r} is the name of a wrapper module: two modules would share it")
    if 1 + n + m + len(JTAG) > PADS:
        raise ValueError(f"1 clock + {n} inputs + {m} outputs + {len(JTAG)} JTAG = {1 + n + m + len(JTAG)} pads: the "
                         f"east edge has {PADS} (0-{PADS - 1})")
    try:
        code = int(str(v["idcode"]), 16)
    except ValueError:
        raise ValueError(f"idcode {v['idcode']!r} is not hex") from None
    if not 0 < code < 1 << 32 or not code & 1:
        raise ValueError(f"idcode {v['idcode']}: 32 bits with bit 0 set (IEEE 1149.1)")
    ins = [f"gpio_in[{i}]" for i in range(1, n + 1)]
    outs = [f"gpio_out[{i}]" for i in range(n + 1, n + m + 1)]
    out = {"in_hi": n, "out_lo": n + 1, "out_hi": n + m, "inputs_m1": n - 1, "inputs_w": n - 1,
           "outputs_m1": m - 1, "in_bits": f"gpio_in[{n}:1]", "in_ports": " ".join(ins), "out_ports": " ".join(outs),
           "include": ", ".join(f'"{b}"' for b in ins + outs)}
    out.update({k: n + m + 1 + j for j, k in enumerate(JTAG)})
    return out


registry.register_template("openframe_sift", HERE)
