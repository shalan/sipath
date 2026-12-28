"""Compare the two GCD8 layouts from the migration walkthrough in docs/gallery.md."""
import json
from pathlib import Path
import sys

from bench import flow_compare
from sipath.scheduler import run_chain


def main():
    root = Path("runs/classic").resolve()
    classic = json.loads((root / "gcd8/default/librelane.0/record.json").read_text())
    config = root / "gcd8/default/librelane.0/config.json"
    if classic["config_sha256"] != flow_compare.sha256(str(config)):
        raise ValueError("the source JSON changed since the Classic run")
    work = flow_compare.load_workload("gcd8")
    work["sdc"] = str(root / "gcd8/constraints.sdc")
    if classic["judge"]["inputs"]["sdc_sha256"] != flow_compare.sha256(work["sdc"]):
        raise ValueError("the constraints changed since the Classic run")
    graph = json.loads((root / "imported/graph.json").read_text())
    selected = run_chain(graph)[-1]
    if selected["step"] != "signoff" or graph["verification"]["verification"] != "passed":
        raise ValueError("the imported block must pass the reference flow first")
    result = {"netlist": selected["outputs"]["verilog"], "odb": selected["checkpoint"]}
    digests = {name: flow_compare.sha256(path) for name, path in result.items()}
    for name, path in result.items():
        expected = selected["artifacts"].get(path)
        if not expected or not digests[name].startswith(expected):
            raise ValueError(f"the imported {name} changed after signoff")
    out = root / "recheck"
    out.mkdir()
    sys.path.insert(0, str(Path("bench").resolve()))
    checked = flow_compare.judge(work, result, str(out), classic["budget"], classic["platform"])
    fields = ("pass", "setup_wns_ns", "hold_whs_ns", "cell_area_um2", "power_total_w", "wirelength_um",
              "drc", "antenna", "drv_slew", "drv_cap", "drv_fanout", "blocking")
    report = {name: {field: judge[field] for field in fields}
              for name, judge in [("classic", classic["judge"]), ("imported", checked)]}
    report["inputs"] = {
        "sdc_sha256": classic["judge"]["inputs"]["sdc_sha256"],
        "classic_config_sha256": classic["config_sha256"],
        "classic_image": classic["flow_result"]["image"],
        "classic_outputs_sha256": classic["outputs"],
        "imported_outputs_sha256": digests,
        "sipath_commit": graph["provenance"]["sipath"]["commit"],
        "sipath_image": graph["provenance"]["image"],
        "platform": classic["platform"], "budget": classic["budget"],
    }
    (out / "comparison.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
