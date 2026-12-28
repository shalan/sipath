"""Prepare the placement studies and unshielded control in docs/gallery.md. Run from the repository root."""
from pathlib import Path

import yaml

from bench.flow_compare import common_sdc, load_workload
from sipath import designfile


def aes():
    # Keep the workload's timing constraints. The picture ends at placement.
    d = Path("runs/gallery-aes")
    d.mkdir(parents=True)
    w = load_workload("aes_8ns")
    config = {k: w[k] for k in ("top", "rtl", "name", "core_utilization", "is_core", "max_route_layer")}
    config.update(mode="macro", pdk="sky130A", sdc=str(Path(common_sdc(w, str(d))).resolve()),
                  core_margin=w["core_margin_um"], flow=[
                      {"step": "synth", "variants": [{"equiv": "off"}]},
                      {"step": "floorplan"}, {"step": "physical"}, {"step": "place"}])
    path = d / "design.yaml"
    path.write_text(yaml.safe_dump(config))
    designfile.run(str(path), str(d / "run")).close()


def sram8():
    # The optional CD-LNS environment is not needed for these two seeded placements.
    design, steps = designfile.load("sipath/examples/sram8.yaml")
    steps[-1]["variants"] = steps[-1]["variants"][:2]
    designfile.run(design, "runs/gallery-sram8", flow_steps=steps).close()


def unguarded():
    design, steps = designfile.load("sipath/examples/mcu8.yaml")
    design.analog_shield = []
    designfile.run(design, "runs/unguarded", flow_steps=steps,
                   overrides={"route_analog": {"variants": [{"guard": False}]}}).close()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", choices=["aes", "sram8", "unguarded"])
    {"aes": aes, "sram8": sram8, "unguarded": unguarded}[parser.parse_args().name]()
