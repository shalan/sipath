"""Bound the standard-cell deck's simplification of empty fillers."""
import re

# Only the two masters in the public OpenFrame strip. A name alone never
# proves a cell is empty. Keep every layout shape, master and other instance.
def compact(text: str, allowed: list[str]) -> tuple[str, int]:
    """Omit calls that schematic.simplify would delete. Never used for full-device or Netgen LVS."""
    if not isinstance(allowed, list):
        raise ValueError("compact_empty_fill must be a list of master names")
    masters, seen = set(), set()
    for master, pins, body in re.findall(r"(?ims)^\.subckt[ \t]+(\S+)([^\n]*)\n(.*?)^\.ends\b", text):
        if master not in allowed:
            continue
        if master in seen:
            return text, 0
        seen.add(master)
        if pins.split() == ["VGND", "VNB", "VPB", "VPWR"]:
            if not all(not line.strip() or line.lstrip().startswith("*") for line in body.splitlines()):
                return text, 0
            masters.add(master)
    if not masters:
        return text, 0
    kept, removed = [], 0
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        fields = line.split()
        if (len(fields) == 6 and fields[0].startswith("XFILLER_") and fields[-1] in masters
                and fields[1] == fields[2] and fields[3] == fields[4] and fields[1] != fields[3]
                and i + 1 < len(lines) and not lines[i + 1].lstrip().startswith("+")):
            removed += 1
        else:
            kept.append(line)
    return "".join(kept), removed
