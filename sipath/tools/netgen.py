"""The Netgen adapter: LVS by Magic's extraction and Netgen's comparison, the
open sky130 path (OpenLane, LibreLane, ChipFoundry's precheck), as a second
LVS engine beside SiPath's KLayout deck (signoff check ``lvs_netgen``).

Magic reads the GDS and extracts the devices and their connections
(``ext2spice lvs``) in the Magic image; Netgen compares that netlist with the
design's powered netlist (``write_verilog -include_pwr_gnd``) over the PDK's
cell SPICE, with the PDK's Netgen setup, in the image that carries Netgen
(``config.precheck_image``, the locked precheck image by default).
"""
from __future__ import annotations

import os
import re

from .run import ToolFailed, run_tool

VERSION = ("echo quit | netgen -batch", r"Netgen (\S+)")


def image(ctx) -> str:
    """The image Netgen runs in: the configured precheck image, else the locked one."""
    cfg = getattr(ctx, "config", None)
    ref = getattr(cfg, "precheck_image", None)
    if ref:
        return ref
    from ..toolchain import lock
    return lock()["images"].get("precheck", {}).get("ref", "")


def extract_script(gds: str, top: str, out_dir: str, spice: str) -> str:
    """Magic: the GDS's devices and connections as a SPICE netlist for LVS (no parasitics)."""
    return f"""crashbackups stop
drc off
gds readonly true
gds read {{{gds}}}
puts "SIPATH_MAGIC_CELL [tech name] [cellname list exists {{{top}}}]"
load {{{top}}} -dereference
select top cell
cd {{{out_dir}}}
extract do local
extract no capacitance
extract no coupling
extract no resistance
extract no adjust
extract unique
extract all
ext2spice lvs
ext2spice -o {{{spice}}} {top}.ext
quit -noprompt
"""


def compare_script(layout: str, cell_spice: list[str], verilog: str, top: str, setup: str, report: str,
                   macro_verilog=()) -> str:
    """Netgen: the extracted layout against the powered netlist over the cell SPICE."""
    reads = "".join(f"readnet spice {{{f}}} $source\n" for f in cell_spice)
    reads += "".join(f"readnet verilog {{{f}}} $source\n" for f in macro_verilog)
    return f"""set layout [readnet spice {{{layout}}}]
set source [readnet spice /dev/null]
{reads}readnet verilog {{{verilog}}} $source
lvs "$layout {top}" "$source {top}" {{{setup}}} {{{report}}} -json
quit
"""


def result(output: str) -> dict:
    """Netgen's verdict from its output: the final result, and property errors (a match with different device
    sizes is not a match)."""
    final = output[output.rfind("Final result:"):] if "Final result:" in output else ""
    unique = "Circuits match uniquely" in final
    properties = "Property errors were found" in final
    reason = None
    if not final:
        reason = "Netgen gave no final result"
    elif not unique:
        reason = " ".join(final.split("\n", 2)[1:2]).strip() or "netlists do not match"
    elif properties:
        reason = "device properties differ"
    return {"match": bool(unique and not properties), "reason": reason}


def lvs(ctx, gds: str, top: str, verilog: str, cell_spice: list[str], setup: str, magic_rc: str,
        error: type = ToolFailed, macro_verilog=()) -> dict:
    """Magic extraction then Netgen comparison of ``gds`` (cell ``top``) against ``verilog``."""
    from . import magic
    work = ctx.path("lvs_netgen")
    os.makedirs(work, exist_ok=True)
    spice = os.path.join(work, f"{top}.layout.spice")
    out = magic.run(ctx, magic_rc, extract_script(gds, top, work, spice), "lvs_netgen_extract", error=error)
    m = re.search(r"SIPATH_MAGIC_CELL (\S+) (\S+)", out)
    if not m or m.group(1) == "minimum" or m.group(2) in ("0", ""):
        raise error(f"Magic did not load {top} with the PDK's technology (log {ctx.path('lvs_netgen_extract.log')})")
    if not os.path.isfile(spice) or os.path.getsize(spice) == 0:
        raise error(f"Magic wrote no extracted netlist (log {ctx.path('lvs_netgen_extract.log')})")
    report = os.path.join(work, "lvs.report")
    script = ctx.path("lvs_netgen.tcl")
    with open(script, "w") as f:
        f.write(compare_script(spice, cell_spice, verilog, top, setup, report, macro_verilog))
    log = ctx.path("lvs_netgen.log")
    text = run_tool(ctx, ["netgen", "-batch", "source", script], log, image=image(ctx), error=error)
    return {**result(text), "report": report, "json": report.rsplit(".", 1)[0] + ".json", "log": log,
            "layout_netlist": spice, "reference": verilog}
