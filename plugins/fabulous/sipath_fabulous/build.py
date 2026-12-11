"""Generate real FABulous HDL, harden each unique tile, then harden their parent."""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile

import yaml
from sipath import designfile


def publish_file(target, data):
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file() and target.read_bytes() == data:
        return
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        stream.write(data)
        tmp = stream.name
    os.replace(tmp, target)


def write_json(target, obj):
    publish_file(target, (json.dumps(obj, sort_keys=True, indent=2) + "\n").encode())


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_spec(path):
    path = Path(path).resolve()
    spec = yaml.safe_load(path.read_text())
    required = {"name", "pdk", "project", "fabric_csv", "tile_sdc", "fabric_sdc", "tile_size_um",
                "channel_um", "halo_um", "margin_um"}
    if not isinstance(spec, dict) or not required <= spec.keys() or spec.keys() - required - {"models"}:
        raise ValueError(f"expected fabric manifest keys {sorted(required)} and optional models")
    if spec["pdk"] != "sky130A":
        raise ValueError("this physical profile requires sky130A")
    if not isinstance(spec["name"], str) or not re.fullmatch(r"[A-Za-z_]\w*", spec["name"]):
        raise ValueError("the fabric name must be a Verilog identifier")
    if "models" in spec and (not isinstance(spec["models"], list) or
                             not all(isinstance(p, str) for p in spec["models"])):
        raise ValueError("models must be a list of project paths")
    size = spec["tile_size_um"]
    if not isinstance(size, list) or len(size) != 2:
        raise ValueError("tile_size_um needs two positive dimensions")
    for value in [*size, spec["channel_um"], spec["margin_um"], spec["halo_um"]]:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError("tile size, channel, margin and halo must be finite positive numbers")
    if spec["channel_um"] < 2 * spec["halo_um"] or spec["margin_um"] <= spec["halo_um"]:
        raise ValueError("channel must fit two halos and margin must exceed the halo")
    for key in ("tile_sdc", "fabric_sdc", "project"):
        spec[key] = (path.parent / spec[key]).resolve(strict=True)
    return spec


def inside(root, name):
    path = (root / name).resolve(strict=True)
    if not path.is_relative_to(root):
        raise ValueError(f"{name} is outside the FABulous project")
    return path


def physical_tile_rtl(text):
    """Give a one-track hard macro a scalar pin at both the Verilog and physical boundary.

    FABulous declares a single routing track as [0:0]. OpenSTA in the locked
    toolchain cannot link that singleton Liberty bus to the scalar mapped net.
    Wider channels keep their native bit numbering.
    """
    declaration = re.compile(r"^(\s*(?:input|output)\s+)\[0:0\]\s+([A-Za-z_]\w*)", re.M)
    ports = [match[2] for match in declaration.finditer(text)]
    text = declaration.sub(r"\1\2", text)
    for port in ports:
        text = re.sub(rf"\b{re.escape(port)}\s*\[0\]", port, text)
    return text


def generate(spec, work):
    from fabulous.fabulous_settings import init_context
    from fabulous.fabric_definition.configmem import ConfigMem
    from fabulous.fabric_definition.define import ConfigBitMode
    from fabulous.fabric_generator.parser.parse_csv import parseFabricCSV
    from fabulous.fabric_generator.code_generator.code_generator_Verilog import VerilogCodeGenerator
    from fabulous.fabric_generator.gen_fabric.gen_fabric import generateFabric
    from fabulous.fabric_generator.gen_fabric.gen_tile import generateTile
    from fabulous.fabric_generator.gen_fabric.gen_configmem import generate_tile_config_mem
    from fabulous.fabric_generator.gen_fabric.gen_switchmatrix import genTileSwitchMatrix

    root = spec["project"]
    if work.is_relative_to(root) or root.is_relative_to(work):
        raise ValueError("use a build directory separate from the FABulous project")
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        # The generator writes configuration maps beside tile CSVs. Keep its writes out of the input project.
        project = Path(tmp, "project")
        shutil.copytree(root, project)
        init_context(api_mode=True)
        fabric = parseFabricCSV(inside(project, spec["fabric_csv"]))
        fabric.name = spec["name"]
        if fabric.superTileDic:
            raise ValueError("this rectangular tile profile currently accepts ordinary tiles only")
        writer = VerilogCodeGenerator()
        models = [inside(project, p) for p in spec.get("models", [])]
        tile_rtl = {}
        grid = [[tile.name if tile else None for tile in row] for row in fabric.tile]
        for name in sorted({name for row in grid for name in row if name}):
            if not re.fullmatch(r"[A-Za-z_]\w*", name) or name == fabric.name:
                raise ValueError(f"invalid or conflicting tile module {name!r}")
            tile = fabric.tileDic[name]
            out = Path(tmp, "generated", name)
            out.mkdir(parents=True)
            switch = tile.switch_matrix.matrix_file
            if switch.suffix.lower() in (".v", ".sv"):
                sources = [inside(project, switch)]
            else:
                writer.outFileName = out / f"{name}_switch_matrix.v"
                genTileSwitchMatrix(writer, tile, False, fabric.multiplexerStyle, default_pip_delay=0)
                sources = [writer.outFileName]
            if fabric.configBitMode == ConfigBitMode.FLIPFLOP_CHAIN and tile.globalConfigBits:
                # The 2.3.1 parser leaves serial configuration memory unsized. Use the same ordering
                # and dimensions as FABulous's bitstream and chain RTL tests.
                tile.config_mem = ConfigMem.default(tile.globalConfigBits, frame_bits_per_row=fabric.frameBitsPerRow,
                                                    max_frames_per_col=fabric.maxFramesPerCol,
                                                    source=tile.config_mem.source)
            generate_tile_config_mem(writer, tile, config_bit_mode=fabric.configBitMode)
            if tile.globalConfigBits:
                sources.append(writer.outFileName)
            writer.outFileName = out / f"{name}.v"
            generateTile(writer, tile, frame_bits_per_row=fabric.frameBitsPerRow,
                         max_frame_per_col=fabric.maxFramesPerCol, disable_user_clk=fabric.disableUserCLK,
                         config_bit_mode=fabric.configBitMode)
            tile_module = writer.outFileName
            sources.extend([tile_module, *(inside(project, bel.src) for bel in tile.bels), *models])
            kept = []
            for src in dict.fromkeys(map(Path, sources)):
                dest = work / "rtl" / name / src.relative_to(tmp)
                data = physical_tile_rtl(src.read_text()).encode() if src == tile_module else src.read_bytes()
                publish_file(dest, data)
                kept.append(str(dest))
            tile_rtl[name] = kept
        if not tile_rtl:
            raise ValueError("fabric contains no active tiles")
        writer.outFileName = Path(tmp, "fabric.v")
        generateFabric(writer, fabric)
        parent = work / "rtl" / f"{fabric.name}.v"
        publish_file(parent, writer.outFileName.read_bytes())
    return tile_rtl, grid, parent


def harden(name, data, work):
    design = work / "designs" / f"{name}.yaml"
    publish_file(design, yaml.safe_dump(data, sort_keys=False).encode())
    views = work / "views" / name
    run = work / "runs" / name
    designfile.harden(str(design), str(views), str(run), resume=(run / "graph.json").is_file())
    return views


def run_locked(spec, work, only_tile):
    tile_rtl, grid, parent = generate(spec, work)
    if only_tile and only_tile not in tile_rtl:
        raise ValueError(f"unknown tile {only_tile!r}; choices: {sorted(tile_rtl)}")
    width, height = spec["tile_size_um"]
    # These sparse tile rows otherwise fill with almost solid LI1 decaps. The
    # parent's density deck checks all repeated tile geometry in the streamed GDS.
    fillers = [f"sky130_fd_sc_hd__fill_{size}" for size in (8, 4, 2, 1)]
    common = {"mode": "macro", "pdk": spec["pdk"], "plugins": ["sipath_fabulous"],
              "step_defaults": {"route_repair": {"fillers": fillers}}}
    views, digests = {}, {}
    for name, sources in tile_rtl.items():
        if only_tile and only_tile != name:
            continue
        data = dict(common, name=name, top=name, rtl=sources, sdc=str(spec["tile_sdc"]),
                    die=[0, 0, width, height], core_margin=6.0, is_core=False)
        views[name] = harden(name, data, work)
        exported = json.loads((views[name] / "sipath-export.json").read_text())
        files = {p: sha(views[name] / p) for p in sorted(exported["files"]) if p != "sipath-export.json"}
        source_ids = {str(Path(p).relative_to(work)): sha(p) for p in sources}
        digests[name] = hashlib.sha256(json.dumps([source_ids, files], sort_keys=True).encode()).hexdigest()
    if only_tile:
        return {"tile": only_tile, "views": str(views[only_tile]), "digest": digests[only_tile]}
    space, margin = spec["channel_um"], spec["margin_um"]
    rows, columns = len(grid), len(grid[0])
    expected, macros = {}, []
    for y, row in enumerate(grid):
        if len(row) != columns:
            raise ValueError("fabric grid must be rectangular")
        for x, name in enumerate(row):
            if name is None:
                continue
            inst = f"Tile_X{x}Y{y}_{name}"
            # FABulous Y grows towards the south. Physical Y grows towards the north.
            px = round(margin + x * (width + space), 3)
            py = round(margin + (rows - 1 - y) * (height + space), 3)
            expected[inst] = {"master": name, "x": px, "y": py}
            macros.append({"inst": inst, "views": str(views[name]), "location": [px, py], "halo": spec["halo_um"]})
    name = spec["name"]
    parent_design = dict(common, name=name, top=name, rtl=[str(parent)], sdc=str(spec["fabric_sdc"]),
                         extensions={"fabulous": {"grid": expected, "tile_digests": digests}},
                         die=[0, 0, 2 * margin + columns * width + (columns - 1) * space,
                              2 * margin + rows * height + (rows - 1) * space],
                         core_margin=6.0, is_core=True, macros=macros,
                         pdn={"straps": [{"layer": layer, "width": 1.6, "pitch": 40, "offset": 10}
                                         for layer in ("met4", "met5")],
                              "connects": [["met1", "met4"], ["met4", "met5"]], "macro_connects": [["met4", "met5"]]})
    published = harden(name, parent_design, work)
    return {"fabric": name, "views": str(published), "grid": expected, "tile_digests": digests}


def build(manifest, workdir, only_tile=None):
    spec, work = read_spec(manifest), Path(workdir).resolve()
    work.mkdir(parents=True, exist_ok=True)
    with (work / ".fabulous.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        status = work / ("tile-result.json" if only_tile else "fabric-result.json")
        write_json(status, {"status": "running"})
        try:
            result = run_locked(spec, work, only_tile)
        except Exception as exc:
            write_json(status, {"status": "failed", "error": str(exc)})
            raise
        write_json(status, {"status": "passed", **result})
        return result
