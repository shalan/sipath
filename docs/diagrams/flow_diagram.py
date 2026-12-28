"""Generate the nine documentation SVGs. No engine, fonts or network required.

Run python3 docs/diagrams/flow_diagram.py [--check] from the root.
See README.md in this directory for the sources of the measurements.
"""
import argparse
from html import escape
from pathlib import Path

HERE = Path(__file__).parent
INK, NAVY, PURPLE, ORANGE = "#171736", "#242172", "#5646c6", "#ff781e"
TEAL, DIM, LINE = "#00695e", "#505773", "#d6d9e9"
WHITE, SKY, COOL, MINT, WARM = "#ffffff", "#f0efff", "#f6f7fb", "#e2f7ef", "#fff0e3"
RUST = "#9e400a"
FONT = "Arial, Helvetica, sans-serif"
MONO = "ui-monospace, Menlo, Consolas, monospace"


class Figure:
    def __init__(self, number, section, title, description, height):
        assert 760 <= height <= 1140
        self.h = height
        self.lines = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="760" height="{height}" '
            f'viewBox="0 0 760 {height}" role="img" aria-labelledby="title desc" font-family="{FONT}">',
            f'<title id="title">{escape(title)}</title><desc id="desc">{escape(description)}</desc>']
        self.rect(1, 1, 758, height - 2, WHITE, LINE, 24)
        self.rect(38, 38, 12, 12, ORANGE, ORANGE, 1)
        self.text(64, 50, section.upper(), 16, NAVY, 700, "start", mono=True)
        self.text(721, 50, f"SiPath  /  {number:02d}", 16, DIM, 500, "end", mono=True)
        self.text(38, 101, title, 34, INK, 700, "start")
        self.path("M38 128H722", LINE, 1)

    def rect(self, x, y, w, h, color=COOL, stroke=LINE, r=13, dashed=False):
        dash = ' stroke-dasharray="6 5"' if dashed else ""
        self.lines.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{color}" '
                          f'stroke="{stroke}" stroke-width="1.5"{dash}/>')

    def text(self, x, y, label, size=19, color=INK, weight=400, align="middle", mono=False):
        family = f' font-family="{MONO}"' if mono else ""
        self.lines.append(f'<text x="{x}" y="{y}" text-anchor="{align}" font-size="{size}" '
                          f'font-weight="{weight}" fill="{color}"{family}>{escape(str(label))}</text>')

    def path(self, d, color=PURPLE, width=2.5, fill="none", dashed=False):
        dash = ' stroke-dasharray="7 6"' if dashed else ""
        self.lines.append(f'<path d="{d}" fill="{fill}" stroke="{color}" stroke-width="{width}" '
                          f'stroke-linejoin="round" stroke-linecap="round"{dash}/>')

    def arrow(self, x, y, end, color=PURPLE):
        self.path(f"M{x} {y}V{end - 2}", color)
        self.path(f"M{x - 6} {end - 8}l6 7 6 -7", color)

    def node(self, x, y, w, title, caption, color=SKY, ink=NAVY, dashed=False):
        self.rect(x, y, w, 86, color, LINE if not dashed else DIM, dashed=dashed)
        self.text(x + w/2, y + 34, title, 22, ink, 700)
        self.text(x + w/2, y + 63, caption, 17, WHITE if color == NAVY else ink)

    def note(self, title, text):
        self.rect(38, self.h - 122, 684, 88, NAVY, NAVY)
        self.text(62, self.h - 86, title, 22, WHITE, 700, "start")
        self.text(62, self.h - 56, text, 18, "#e0e1ff", 400, "start")

    def branch(self, top, bottom, xs, merge=False):
        # Fan out to all x positions or gather to the centre.
        mid = (top + bottom) / 2
        self.path(f"M{xs[0]} {mid}H{xs[-1]}")
        if merge:
            for x in xs:
                self.path(f"M{x} {top}V{mid}")
            self.arrow(380, mid, bottom)
        else:
            self.path(f"M380 {top}V{mid}")
            for x in xs:
                self.arrow(x, mid, bottom)

    def file(self):
        return "\n".join(self.lines + ["</svg>", ""])


def ecosystem():
    d = Figure(1, "Architecture", "One design, three ways to run it",
               "The CLI, Python and agents over MCP use one attempt graph. SiPath measures designs. "
               "SiPath Lab can suggest settings for a new run.", 865)
    for x, title, second in [(38, "Engineer", "YAML + CLI"), (272, "Application", "Python API"),
                            (506, "AI agent", "MCP tools")]:
        d.node(x, 155, 216, title, second)
    d.branch(241, 288, [146, 380, 614], merge=True)
    d.rect(60, 288, 640, 200, NAVY, NAVY, 16)
    d.text(380, 331, "SiPath implementation", 27, WHITE, 700)
    d.text(380, 365, "Attempts, budgets, checkpoints and selection", 19, "#dedcff")
    for x, name in [(84, "Yosys"), (286, "OpenROAD"), (488, "KLayout")]:
        d.rect(x, 393, 188, 65, WHITE, WHITE, 9)
        d.text(x + 94, 433, name, 21, NAVY, 700)
    d.arrow(380, 488, 522)
    d.node(141, 522, 478, "Measured result", "Layout, metrics and verification scope", MINT, TEAL)
    d.branch(608, 650, [203, 557])
    d.node(38, 650, 330, "Engineer review", "Trace the selected layout")
    d.node(392, 650, 330, "SiPath Lab", "Index trusted experiments", WARM, RUST)
    d.text(380, 790, "Reuse a suggestion in a new run", 21, INK, 700)
    d.text(380, 821, "The target design supplies the constraints and the measurements.", 18, DIM)
    return d.file()


def search():
    d = Figure(2, "Placement search", "Which placement should we keep?",
               "GCD8. Retain the top two and the default. Density 70 percent has the largest "
               "extracted setup slack. Only its branch continues to signoff.", 937)
    d.node(96, 151, 568, "Shared implementation", "Synthesis, floorplan and physical preparation")
    xs = [146, 380, 614]
    d.branch(237, 285, xs)
    values = [("55%  ·  default", "4.155", "3.854", "0.175"), ("50%", "4.338", "4.069", "0.122"),
              ("70%", "4.581", "4.337", "0.177")]
    for i, (x, (name, wns, setup, hold)) in enumerate(zip(xs, values)):
        bg, ink = (MINT, TEAL) if i == 2 else (COOL, NAVY)
        d.node(x - 108, 285, 216, name, f"+{wns} ns setup", bg, ink)
        d.arrow(x, 371, 408)
        d.rect(x - 108, 408, 216, 174, bg, ink if i == 2 else LINE)
        d.text(x, 441, "CTS + routing", 19, ink, 700)
        d.text(x, 467, "and extraction", 18, ink)
        d.path(f"M{x - 90} 484h180", LINE, 1.5)
        d.text(x, 518, f"+{setup} ns setup", 20, ink, 700)
        d.text(x, 552, f"+{hold} ns hold", 18, ink)
    d.branch(582, 630, xs, merge=True)
    d.node(112, 630, 536, "70% wins on extracted setup slack", "Signoff follows selection", MINT, TEAL)
    d.arrow(380, 716, 760)
    d.node(112, 760, 536, "Verify the selected branch", "Export macro views after the checks pass", NAVY, WHITE)
    d.text(380, 894, "GCD8  /  SKY130A  /  10 ns clock  /  placement density", 17, DIM, mono=True)
    return d.file()


def agents():
    d = Figure(3, "MCP", "Investigate a routing concern",
               "An agent compares two measured UART FIFO maps. Placement density peaks at 97 percent. "
               "Routing peaks at 60 percent. A person reviews proposed search changes.", 852)
    d.node(63, 153, 634, "Engineer", "Does the densest region need a routing change?", NAVY, WHITE)
    d.arrow(380, 239, 275)
    d.node(129, 275, 502, "Agent inspects the run", "open_run   /   list_attempts   /   query_heatmap")
    d.branch(361, 402, [203, 557])
    for x, name, value, limit, c, bg in [(38, "Placement density", 97, 90, RUST, WARM),
                                         (392, "Routing demand", 60, 100, TEAL, MINT)]:
        d.rect(x, 402, 330, 165, bg)
        d.text(x+165, 438, name, 21, c, 700)
        d.text(x+165, 478, f"{value}% peak", 28, c, 700)
        d.rect(x+30, 496, 270, 10, WHITE, LINE, 4)
        d.rect(x+30, 496, 2.7*value, 10, c, c, 4)
        tick = x+30+2.7*limit
        d.path(f"M{tick} 490v22", INK, 2)
        d.text(x+165, 543, f"Hotspot threshold {limit}%", 17, DIM)
    d.branch(567, 611, [203, 557], merge=True)
    d.node(63, 611, 634, "No routing bins reached capacity", "Check the maps before changing the layout.", MINT, TEAL)
    d.note("Who decides?", "The agent can propose a revised search. A person accepts or rejects it.")
    return d.file()


def flow():
    d = Figure(4, "Reference flow", "From RTL to an implementation",
               "Follow the numbered chain. Netlists enter at floorplan, routed databases at extraction. "
               "Dashed stages depend on macros or the selected PDK. An individual step can try alternatives.", 1130)
    stages = [
        ("Synthesis", "Map RTL and check equivalence", "RTL"),
        ("Floorplan", "Die, rows, IO and optional pad ring", "Netlist"),
        ("Macros", "Place hard macros when present", ""),
        ("Physical", "Build the power grid, taps and endcaps", ""),
        ("Placement", "Place cells and inspect congestion", ""),
        ("Clock tree", "Build and balance clock distribution", ""),
        ("Analog route", "Protect designated analog nets", ""),
        ("Digital route", "Route signals and check antennas", ""),
        ("Route repair", "Repair timing on extracted parasitics", ""),
        ("Fill", "Apply available PDK fill rules", ""),
        ("Extraction", "Extract RC and analyze the power grid", "ODB"),
        ("Signoff", "Stream GDS and run configured checks", "")]
    for index, (title, body, entry) in enumerate(stages):
        y = 152 + index * 66
        ink = TEAL if index in (10, 11) else NAVY
        bg = MINT if index >= 10 else SKY if index % 2 == 0 else COOL
        d.rect(152, y, 570, 54, bg, DIM if index in (2, 9, 11) else LINE, 9,
               dashed=index in (2, 9, 11))
        if entry:
            d.text(38, y + 33, entry, 17, RUST, 700, "start")
            d.path(f"M126 {y + 27}h20m-7 -6l7 6-7 6", RUST, 2)
        if index:
            d.path(f"M179 {y - 12}v12", PURPLE, 2)
        d.text(179, y + 33, f"{index + 1:02d}", 16, DIM, mono=True)
        d.text(205, y + 33, title, 18, ink, 700, "start")
        d.text(352, y + 33, body, 17, INK, 400, "start")
    d.text(380, 974, "Dashed steps depend on the design or PDK.", 18, DIM)
    d.note("One path through a graph of attempts", "A step can try variants. An ECO can start from the selected checkpoint.")
    return d.file()


def transfer():
    d = Figure(5, "SiPath Lab", "Will a setting transfer?",
               "A density selected on GCD8 is tested on a held-out UART FIFO. Both trials passed. "
               "The 55% baseline won on setup slack and area. Recording the result prevents a repeated transfer.", 914)
    d.node(70, 154, 620, "GCD8 study on SKY130A", "Of the three densities tested, 65% had the most setup slack.")
    d.arrow(380, 240, 279)
    d.node(70, 279, 620, "Lab suggests a starting point", "Opt in to reuse the setting and measure it again.", WARM, RUST)
    d.arrow(380, 365, 407)
    d.text(380, 440, "Run both settings on UART FIFO", 24, NAVY, 700)
    d.text(380, 469, "One full trial per arm, under the same target constraints", 18, DIM)
    for x, title, slack, area, c, col in [(38, "Baseline  /  55%", "13.062", "6,497.48", MINT, TEAL),
                                          (392, "From Lab  /  65%", "12.741", "6,577.56", COOL, NAVY)]:
        d.rect(x, 502, 330, 146, c)
        d.text(x+165, 543, title, 21, col, 700)
        d.text(x+165, 582, f"+{slack} ns setup", 21, INK)
        d.text(x+165, 619, f"{area} µm² cell area", 18, DIM)
    d.branch(648, 690, [203, 557], merge=True)
    d.text(380, 722, "Keep the baseline", 24, TEAL, 700)
    d.text(380, 754, "Both passed. The baseline had more setup slack and less area.", 18, DIM)
    d.note("Record the regression in Lab", "Exclude this transfer for the same target and goals next time.")
    return d.file()


def tradeoffs():
    # Original 8 GCD trials in docs/diagrams/tuning-tradeoffs.svg at 2744d1d.
    # Coincident trials share a marker. Pareto labels use all three objectives.
    points = [
        ("4, 8", 1690.37, 3.8536, "55% area", "rejected", 31, 19),
        ("5", 1667.85, 4.2876, "75% area", "feasible", 26, 26),
        ("1", 2033.20, 4.7713, "75% speed", "Pareto", -27, 26),
        ("2, 7", 1662.84, 4.3233, "65% area", "Pareto", 26, -15),
        ("6", 2040.71, 5.1092, "65% speed", "Pareto", -28, -7),
        ("3", 2076.99, 5.2492, "55% speed", "chosen", -28, -9)]
    d = Figure(6, "Tuning", "More slack can cost area",
               "Eight GCD8 trials, six distinct points. Trial 3 maximizes setup slack. "
               "Cell area increases to the right. Slack increases upward.", 821)
    d.text(52, 172, "Worst setup slack at signoff (ns)", 19, INK, 700, "start")
    def x(area):
        return round(95 + (area-1600)*1.17, 2)

    def y(slack):
        return round(585 - (slack-3.6)*210, 2)

    for a in range(1600, 2101, 100):
        d.path(f"M{x(a)} 207V585", LINE, 1)
        d.text(x(a), 613, f"{a:,}", 16, DIM)
    for s in [3.6, 4.0, 4.4, 4.8, 5.2]:
        d.text(78, y(s)+5, f"{s:.1f}", 16, DIM, 400, "end")
        d.path(f"M95 {y(s)}H680", RUST if s == 4 else LINE, 1.5, dashed=s == 4)
    d.text(673, 492, "4 ns minimum", 16, RUST, 500, "end")
    d.text(380, 652, "Extracted cell area (µm²)", 19, INK, 700)
    d.path(f"M{x(1662.84)} {y(4.3233)}H{x(2033.2)}V{y(4.7713)}H{x(2040.71)}"
           f"V{y(5.1092)}H{x(2076.99)}V{y(5.2492)}", "#8c84df", 2.5)
    for ids, area, slack, param, kind, dx, dy in points:
        u, v = x(area), y(slack)
        d.lines.append(f"<g><title>Trials {ids} · {param} · {kind} · {area} µm² · {slack} ns</title>")
        if kind == "chosen":
            d.path(f"M{u} {v-12}l12 12-12 12-12-12Z", RUST, 1.5, ORANGE)
        elif kind == "rejected":
            d.path(f"M{u-7} {v-7}l14 14m-14 0l14-14", RUST, 4)
        else:
            d.rect(u-5.5, v-5.5, 11, 11, WHITE if kind == "feasible" else PURPLE, NAVY, 6)
        align = "end" if dx < 0 else "start"
        d.text(u+dx, v+dy, f"#{ids} · {param}", 17, INK, 600, align)
        d.lines.append("</g>")
    d.text(380, 683, "Filled dots are Pareto optimal including power. The line uses two axes.", 17, DIM)
    d.note("Trial 3 wins  /  5.249 ns at 2,077 µm²", "Diamond = selected. Open circle = feasible. Cross = rejected.")
    return d.file()


def migration():
    d = Figure(7, "Migration", "Bring a LibreLane Classic block",
               "Analyze config.json. Review differences and resolve unsupported inputs before export. "
               "Preview the design plan, implement the block and compare under the same policy.", 899)
    d.node(92, 150, 576, "Classic config.json and SDC", "SKY130A HD embedded block", NAVY, WHITE)
    d.arrow(380, 236, 270)
    d.node(92, 270, 576, "Analyze the original configuration", "Optional context from resolved.json")
    d.branch(356, 400, [203, 557])
    d.node(38, 400, 330, "Supported inputs", "RTL, floorplan and constraints", MINT, TEAL)
    d.node(392, 400, 330, "Review differences", "Defaults and partial mappings", WARM, RUST)
    d.branch(486, 528, [203, 557], merge=True)
    d.node(92, 528, 576, "Resolve blockers and export", "Write a new design.yaml with strict checking")
    d.arrow(380, 614, 650)
    d.node(92, 650, 576, "Plan and run in SiPath", "Inspect the new layout and verification report")
    d.note("Compare the physical results", "Check pin geometry, power connectivity and timing at matched corners.")
    return d.file()


def dft():
    d = Figure(8, "SiFT plug-in", "Design for test in the flow",
               "SiFT inserts scan logic, stitches chains after placement, checks functional equivalence "
               "and test timing, and replays patterns on the routed netlist.", 932)
    d.node(75, 153, 610, "Design rules and scan insertion", "Use the synthesized netlist to identify test-mode issues.")
    d.arrow(380, 239, 273)
    d.node(75, 273, 610, "Place the cells, then stitch the chains", "Chain order follows placement. Use pins or the JTAG TAP.")
    d.arrow(380, 359, 393)
    d.node(75, 393, 610, "Clock tree, routing and signoff", "Check chain continuity, functional equivalence and test timing.", NAVY, WHITE)
    d.branch(479, 524, [203, 557])
    d.node(38, 524, 330, "ATPG and grading", "Generate patterns and grade faults")
    d.node(392, 524, 330, "Optional TAP test", "Test JTAG and boundary cells")
    d.branch(610, 660, [203, 557], merge=True)
    d.node(75, 660, 610, "Replay on the routed netlist", "Exercise the configured scan paths and compare responses.", MINT, TEAL)
    d.note("Test evidence in the SiPath report", "Required replays and coverage limits contribute to the run verdict.")
    return d.file()


def analog():
    d = Figure(9, "Mixed-signal routing", "Protect a sensitive net",
               "Conceptual cross section. Guard space and tied shield wires protect an analog trace. "
               "Digital routing must preserve its geometry. Extract coupling and check limits.", 902)
    d.node(72, 150, 616, "Route analog nets first", "Use dedicated width and spacing rules, then freeze the wires.")
    d.arrow(380, 236, 272)
    d.rect(38, 272, 684, 245)
    d.text(380, 310, "Same-layer guard and grounded shields", 21, NAVY, 700)
    d.rect(214, 336, 332, 118, "#e8e7ff", PURPLE, 9, True)
    for x, w, title, color in [(66, 118, "Digital", DIM), (236, 65, "GND", TEAL),
                               (323, 114, "Analog", RUST), (459, 65, "GND", TEAL), (576, 118, "Digital", DIM)]:
        d.rect(x, 363, w, 64, color, color, 4)
        d.text(x+w/2, 402, title, 18, WHITE, 700)
    d.text(380, 490, "Conceptual cross section   /   dashed boundary = keep-out", 17, DIM)
    d.arrow(380, 517, 550)
    d.node(72, 550, 616, "Route digital signals", "Check that the analog wire shapes are unchanged.")
    d.arrow(380, 636, 670)
    d.node(72, 670, 616, "Extract and check coupling", "Identify the largest aggressors across extracted corners.", MINT, TEAL)
    d.note("Look at total capacitance too", "Grounded shields can reduce coupling while increasing the load.")
    return d.file()


DRAWINGS = {"ecosystem": ecosystem, "route-aware-search": search, "ai-workflow": agents,
            "flow": flow, "lab-transfer": transfer, "tuning-tradeoffs": tradeoffs,
            "librelane": migration, "dft": dft, "analog": analog}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check generated files without writing")
    args = parser.parse_args()
    stale = []
    for name, draw in DRAWINGS.items():
        path = HERE / f"{name}.svg"
        svg = draw()
        if args.check:
            if not path.exists() or path.read_text(encoding="utf-8") != svg:
                stale.append(path.name)
        else:
            path.write_text(svg, encoding="utf-8")
    if stale:
        raise SystemExit("Regenerate " + ", ".join(stale))


if __name__ == "__main__":
    main()
