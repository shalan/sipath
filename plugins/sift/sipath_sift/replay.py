"""sift_replay: every pattern through the routed gate-level netlist, shifted in and out of the real chains.

One testbench (Icarus Verilog, the PDK's functional cell models with unit
delays) loads pattern p through the scan-in ports while unloading pattern
p-1's captured response, applies the primary inputs, compares the primary
outputs, and pulses the clock once with scan enable low. Patterns are split
over several simulator processes. Chains are traced again on the final
netlist, so buffers or inverters added after stitching are accounted for.
"""
from __future__ import annotations

import concurrent.futures as cf
import glob
import json
import os
import re
import time

from sipath import registry
from sipath.params import Param
from sipath.tools.run import run_tool

from . import config, db as sdb
from .atpg import final_netlist
from .netgraph import Graph
from .steps import library, liberty_files, trace_all

RESULT = re.compile(r"SIFT_RESULT patterns=(\d+) failed=(\d+) mismatches=(\d+)")
FAIL = re.compile(r"SIFT_FAIL (.*)")
PERIOD = 20  # ns


def cell_models(ctx) -> list[str]:
    """The standard cells' functional Verilog: <lib>/../verilog/*.v next to the Liberty (open_pdks layout)."""
    std = liberty_files(ctx)[0]
    vdir = os.path.join(os.path.dirname(os.path.dirname(std)), "verilog")
    files = sorted(f for f in glob.glob(os.path.join(vdir, "*.v")) if "blackbox" not in os.path.basename(f))
    prim = [f for f in files if os.path.basename(f) == "primitives.v"]
    rest = [f for f in files if f not in prim]
    if not rest:
        raise RuntimeError(f"no cell models found in {vdir}")
    from sipath.tools.run import runner
    try:
        r = runner(ctx, RuntimeError)
    except RuntimeError:
        r = None
    if r is not None and hasattr(r, "mount"):  # visible inside the tools container
        r.mount(vdir)
    return prim + rest


def _bits(width: int, values: dict[int, int]) -> str:
    """A $readmemb word, most significant bit first; unset bits are 0."""
    return "".join(str(values.get(i, 0)) for i in range(width - 1, -1, -1))


def plan(chains: list[dict], pat: dict) -> dict:
    """Per pattern: load words per chain, primary-input word, expected outputs and unload words with care masks."""
    ins, outs, m = pat["inputs"], pat["outputs"], pat["map"]
    pos_in = {n: k for k, n in enumerate(ins)}
    pos_out = {n: k for k, n in enumerate(outs)}
    ff_k = {inst: k for k, inst in enumerate(m["ff"])}
    L = max(ch["length"] for ch in chains)
    nc = len(chains)
    # parity of inversions from scan-in to each cell, and from each cell to scan-out
    par_in, par_out = [], []
    for ch in chains:
        inv = set(ch["inverted"])
        acc, pin = 0, []
        for j in range(ch["length"]):
            acc ^= j in inv
            pin.append(acc)
        total = acc ^ (ch["length"] in inv)
        par_in.append(pin)
        par_out.append([total ^ pin[j] for j in range(ch["length"])])
    loads, unloads, ucare, piw, pow_, pocare = [], [], [], [], [], []
    npi, npo = len(m["pi"]), len(m["po"])
    for bits, resp in zip(pat["patterns"], pat["responses"]):
        for c, ch in enumerate(chains):
            ld, ul, uc = {}, {}, {}
            for j, inst in enumerate(ch["cells"]):
                k = ff_k[inst]
                v = int(bits[pos_in[f"sift_ppi_{k}"]])
                ld[j] = v ^ par_in[c][j]  # shifted in at cycle L-1-j, read as bit L-1-t
                t = ch["length"] - 1 - j  # seen at scan-out on unload cycle t
                ul[t] = int(resp[pos_out[f"sift_ppo_{k}"]]) ^ par_out[c][j]
                uc[t] = 1
            loads.append(_bits(L, ld))
            unloads.append(_bits(L, ul))
            ucare.append(_bits(L, uc))
        piw.append(_bits(max(npi, 1), {k: int(bits[pos_in[f"sift_pi_{k}"]]) for k in range(npi)}))
        pow_.append(_bits(max(npo, 1), {k: int(resp[pos_out[f"sift_po_{k}"]]) for k in range(npo)}))
        pocare.append(_bits(max(npo, 1), {k: 1 for k in range(npo)}))
    return {"L": L, "nc": nc, "npi": npi, "npo": npo, "load": loads, "unload": unloads, "ucare": ucare,
            "pi": piw, "po": pow_, "pocare": pocare}


def _ref(bit: str) -> str:
    m = re.match(r"^(.+)\[(\d+)\]$", bit)
    if m and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", m.group(1)):
        return bit
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", bit):
        return bit
    return "\\" + bit + " "


def testbench(g: Graph, top: str, db_: dict, pat: dict, chains: list[dict], p: dict) -> str:
    m = pat["map"]
    se = db_["ports"]["se"]
    clocks = db_["constraints"].get("clocks") or []
    held = m["held"]
    L, nc, npi, npo = p["L"], p["nc"], max(p["npi"], 1), max(p["npo"], 1)
    out = ["`timescale 1ns/1ps", "`default_nettype wire", "module sift_tb;"]
    for port in g.mod.ports:
        rng = f" [{port.lsb + port.width - 1}:{port.lsb}]" if port.width else ""
        kind = "wire" if port.direction == "output" else "wire"
        out.append(f"  {kind}{rng} {_ref(port.name) if not port.width else port.name};")
    out += [f"  reg clk_r = 0, se_r = 1;", f"  reg [{nc - 1}:0] si_r = 0;", f"  reg [{npi - 1}:0] piv = 0;",
            f"  reg [{L - 1}:0] load_mem [0:{len(p['load']) - 1}];",
            f"  reg [{L - 1}:0] unload_mem [0:{len(p['load']) - 1}];",
            f"  reg [{L - 1}:0] ucare_mem [0:{len(p['load']) - 1}];",
            f"  reg [{npi - 1}:0] pi_mem [0:{len(p['pi']) - 1}];",
            f"  reg [{npo - 1}:0] po_mem [0:{len(p['pi']) - 1}];",
            f"  reg [{npo - 1}:0] pocare_mem [0:{len(p['pi']) - 1}];"]
    # drive inputs
    for port in g.mod.ports:
        if port.direction != "input":
            continue
        for b in port.bits():
            if b in clocks:
                out.append(f"  assign {_ref(b)} = clk_r;")
            elif b == se:
                out.append(f"  assign {_ref(b)} = se_r;")
            elif b in db_["ports"]["si"] and b in [ch["si"] for ch in chains]:
                c = [ch["si"] for ch in chains].index(b)
                out.append(f"  assign {_ref(b)} = si_r[{c}];")
            elif b in held:
                out.append(f"  assign {_ref(b)} = 1'b{held[b]};")
            elif b in m["pi"]:
                out.append(f"  assign {_ref(b)} = piv[{m['pi'].index(b)}];")
            else:
                out.append(f"  assign {_ref(b)} = 1'b0;")
    pov = ", ".join(_ref(b) for b in reversed(m["po"])) if m["po"] else "1'b0"
    sov = ", ".join(_ref(ch["so"]) for ch in reversed(chains))
    out += [f"  wire [{npo - 1}:0] pov = {{{pov}}};", f"  wire [{nc - 1}:0] sov = {{{sov}}};"]
    conns = ", ".join(f".{_ref(pt.name) if not pt.width else pt.name}({_ref(pt.name) if not pt.width else pt.name})"
                      for pt in g.mod.ports)
    out.append(f"  {top} dut ({conns});")
    lengths = ", ".join(str(ch["length"]) for ch in chains)
    out.append(f"""
  integer np, p, t, c, fails, mism, bad;
  reg pof;
  reg [8*512-1:0] dir;
  initial begin
    if (!$value$plusargs("dir=%s", dir)) dir = ".";
    if (!$value$plusargs("np=%d", np)) np = {len(p['pi'])};
    $readmemb({{dir, "/load.mem"}}, load_mem);
    $readmemb({{dir, "/unload.mem"}}, unload_mem);
    $readmemb({{dir, "/ucare.mem"}}, ucare_mem);
    $readmemb({{dir, "/pi.mem"}}, pi_mem);
    $readmemb({{dir, "/po.mem"}}, po_mem);
    $readmemb({{dir, "/pocare.mem"}}, pocare_mem);
    fails = 0; mism = 0; pof = 0;
    se_r = 1; #({PERIOD});
    for (p = 0; p <= np; p = p + 1) begin
      bad = 0;
      // shift: load pattern p, unload the response of pattern p-1
      for (t = 0; t < {L}; t = t + 1) begin
        for (c = 0; c < {nc}; c = c + 1)
          si_r[c] = (p < np) ? load_mem[p*{nc}+c][{L - 1}-t] : 1'b0;
        #({PERIOD // 2});
        if (p > 0) for (c = 0; c < {nc}; c = c + 1)
          if (ucare_mem[(p-1)*{nc}+c][t] && sov[c] !== unload_mem[(p-1)*{nc}+c][t]) begin
            if (bad < 4) $display("SIFT_FAIL pattern=%0d chain=%0d shift=%0d got=%b want=%b", p-1, c, t, sov[c],
                                  unload_mem[(p-1)*{nc}+c][t]);
            bad = bad + 1; mism = mism + 1;
          end
        clk_r = 1; #({PERIOD // 2}); clk_r = 0;
      end
      if (p > 0 && (bad || pof)) fails = fails + 1;
      if (p < np) begin
        // capture
        se_r = 0; piv = pi_mem[p]; #({PERIOD // 2});
        pof = 0;
        if (((pov ^ po_mem[p]) & pocare_mem[p]) !== {npo}'b0) begin
          $display("SIFT_FAIL pattern=%0d outputs got=%b want=%b", p, pov, po_mem[p]);
          mism = mism + 1; pof = 1;
        end
        clk_r = 1; #({PERIOD // 2}); clk_r = 0; se_r = 1;
      end
    end
    $display("SIFT_RESULT patterns=%0d failed=%0d mismatches=%0d", np, fails, mism);
    $finish;
  end
  // chain lengths: {lengths}
endmodule
""")
    return "\n".join(out)


def _write_mem(path: str, words: list[str]):
    with open(path, "w") as fh:
        fh.write("\n".join(words) + "\n")


@registry.step("sift_replay", tool=True, requires={"test_patterns"}, params=[
    Param("jobs", "int", None, "simulator processes (default extensions.sift.replay.jobs, else 8)", min=1),
    Param("sample", "int", None, "replay only the first N patterns (default extensions.sift.replay.sample; 0: all)",
          min=0),
])
def sift_replay(ctx):
    """Replay the patterns through the routed gate-level netlist (Icarus Verilog, functional cell models):
    shift in and out of the real chains, compare outputs and scan-outs. Fails on any mismatch."""
    s = config.settings(ctx.design)
    pats_path = ctx.ancestor_output("patterns") if s["enable"] else None
    if not pats_path:
        ctx.outputs["checkpoint"] = final_netlist(ctx)
        return
    db_ = sdb.from_ctx(ctx)
    with open(pats_path) as fh:
        pat = json.load(fh)
    top = ctx.design.top
    net = final_netlist(ctx)
    g = Graph.read(net, top, library(ctx))
    chains, problems = trace_all(g, db_)
    if problems["errors"]:
        raise RuntimeError("sift_replay: chains broken on the final netlist: " + "; ".join(problems["errors"][:5]))
    want = [c["cells"] for c in db_["chains"]]
    if [c["cells"] for c in chains] != want:
        raise RuntimeError("sift_replay: the final netlist's chains differ from sift.json's")
    sample = ctx.params.get("sample")
    sample = s["replay"]["sample"] if sample is None else sample
    if sample:
        pat = {**pat, "patterns": pat["patterns"][:sample], "responses": pat["responses"][:sample]}
    jobs = int(ctx.params.get("jobs") or s["replay"]["jobs"] or 8)
    n = len(pat["patterns"])
    jobs = max(1, min(jobs, n))
    p_all = plan(chains, pat)
    tb = ctx.path("sift_tb.v")
    with open(tb, "w") as fh:
        fh.write(testbench(g, top, db_, pat, chains, p_all))
    vvp = ctx.path("sift_tb.vvp")
    t0 = time.time()
    run_tool(ctx, ["iverilog", "-g2012", "-DFUNCTIONAL", "-DUNIT_DELAY=#1", "-o", vvp, "-s", "sift_tb", tb, net,
                   *cell_models(ctx)], ctx.path("iverilog.log"))
    t_compile = time.time() - t0
    nc = p_all["nc"]
    chunks = [(k * n // jobs, (k + 1) * n // jobs) for k in range(jobs)]
    dirs = []
    for k, (a, b) in enumerate(chunks):
        d = ctx.path(f"replay_{k}")
        os.makedirs(d, exist_ok=True)
        for name in ("load", "unload", "ucare"):
            _write_mem(os.path.join(d, f"{name}.mem"), p_all[name][a * nc:b * nc])
        for name in ("pi", "po", "pocare"):
            _write_mem(os.path.join(d, f"{name}.mem"), p_all[name][a:b])
        dirs.append((d, b - a))

    def one(arg):
        d, count = arg
        return run_tool(ctx, ["vvp", "-n", vvp, f"+dir={d}", f"+np={count}"], os.path.join(d, "vvp.log"))

    t1 = time.time()
    with cf.ThreadPoolExecutor(jobs) as ex:
        logs = list(ex.map(one, dirs))
    t_sim = time.time() - t1
    replayed = failed = mism = 0
    fails = []
    for (d, _), log in zip(dirs, logs):
        r = RESULT.search(log)
        if not r:
            raise RuntimeError(f"sift_replay: no result from the simulator ({d}/vvp.log)")
        replayed += int(r.group(1))
        failed += int(r.group(2))
        mism += int(r.group(3))
        fails += FAIL.findall(log)[:10]
    res = {"replayed": replayed, "failed": failed, "mismatches": mism, "of": len(pat["patterns"]) if not sample
           else sample, "jobs": jobs, "compile_s": round(t_compile, 1), "sim_s": round(t_sim, 1),
           "first_failures": fails[:20]}
    rpath = ctx.path("sift_replay.json")
    with open(rpath, "w") as fh:
        json.dump(res, fh, indent=1)
    ctx.metrics.update(sift_replayed=replayed, sift_replay_failed=failed, sift_replay_s=round(t_compile + t_sim, 1))
    ctx.outputs.update(checkpoint=rpath, sift_replay=rpath)
    if failed:
        raise RuntimeError(f"sift_replay: {failed} of {replayed} patterns failed ({rpath}); e.g. {fails[:3]}")
