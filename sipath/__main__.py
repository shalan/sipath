"""Command line.

    python3 -m sipath validate          inputs present + scheduler graph rules (FakeSession; no design)
    python3 -m sipath gen-inputs        (re)write sipath/examples/inputs
    python3 -m sipath import librelane config.json [--analyze | --output design.yaml] [--strict]
                                      [--resolved resolved.json] [--report report.json|report.html] [--pdk name]
    python3 -m sipath tune <design.yaml|example> <search.yaml> <workdir> [--config file] [--workers N] [--resume]
                                      optimize step parameters and write tuning.json
    python3 -m sipath tradeoffs <study> [--x metric] [--y metric] [-o out.html|out.svg]
                                      plot a tuning study's trials, constraints and best trade-offs
    python3 -m sipath refine <study>  collect a tuning study's evidence and propose a follow-up search space
    python3 -m sipath refine <study> --accept proposal.json -o next.yaml [--max-trials N] [--note text]
    python3 -m sipath refine <study> --reject proposal.json [--note text]
                                      decide on a proposal, log the decision, write the accepted search file
    python3 -m sipath run <design.yaml|example> [workdir] [--resume|--fresh] [--explore]
                                      [--snapshots[=all]] [--plan] [--config file] [-v]
                                      real OpenROAD run -> routed DEF + SPEF; --resume continues the
                                      attempt graph in workdir (finished steps are not run again);
                                      --explore: a fast first cut at PPA (typical corner, global routing,
                                      no signoff) with a suggested clock period; a workdir that holds a
                                      run needs --resume (continue) or --fresh (start over); exit 0 when
                                      no required check failed, 1 when the run or a check failed, 3
                                      when a check is inconclusive or a budget/cancel stopped it
    python3 -m sipath harden <design.yaml|example> <outdir> [workdir] [--resume|--fresh] [-v]
                                      run through signoff + views; copy the hardened macro views
                                      (LEF, Liberty per corner, GDS, CDL, macro.yaml) to outdir
    python3 -m sipath templates         design templates (a starter project per target, sipath/templates)
    python3 -m sipath new <dir> --template <name> [--set key=value ...] [--force]
                                      write a project from a template (design file, RTL, SDC)
    python3 -m sipath pdks              PDK descriptions available (sipath/pdks)
    python3 -m sipath plugins [module ...]   what plugins (entry points and the given modules) register
    python3 -m sipath docs [out.md]     reference: design-file keys, step parameters, config, PDK keys
                                      (default: docs/reference.md in a checkout, else stdout)
    python3 -m sipath schema [out.json] JSON Schema of a design file (stdout without a file)
    python3 -m sipath render <workdir> [step|attempt|all] [-o out.png]
                                      OpenROAD layout render (save_image) of a run's checkpoint: a step's
                                      selected attempt, an attempt id (place.1), or every selected step;
                                      default the last step; to <workdir>/_pictures/<attempt>.png
    python3 -m sipath draw <workdir> [step|attempt|all] [-o out.svg] [--ring]
                                      schematic SVG of the same (--ring: IO ring only); either command also
                                      takes a checkpoint: <checkpoint.odb> [out]
    python3 -m sipath report <workdir> [--render]   run report (report.md, report.html; --render: layout.png)
    python3 -m sipath mcp               MCP server on stdio (tools: open_run, run_step, run_eco, ...)
    python3 -m sipath quickstart [directory] [--install-pdk]  place GCD8 with the quickstart extra
    python3 -m sipath doctor [--deep]   is this machine ready, and what would a run use (runtime, images,
                                      native tools, PDK release and views, optional tools); exit 1 when
                                      not (--deep: also each locked image's tool versions)
    python3 -m sipath toolchain [--check]   locked images, tool versions and PDK releases (--check: the
                                      configured images and installed PDK trees against the lock,
                                      sipath/toolchain.json)
    python3 -m sipath qualify [--image REF] [--platform p] [--suite quick|full] [-j N] [--out f]
                                      qualify a tools image for this architecture: its tool versions
                                      against the lock, then live designs through the flow on it; writes
                                      the record that goes into toolchain.json (images.sipath.qualified)
    python3 -m sipath install-pdk [family] [--pdk-root dir] [--dry-run]   the locked open_pdks release
                                      through ciel (downloads it; default: the first locked family,
                                      into $PDK_ROOT or ~/.ciel)
    python3 -m sipath install-tools [dir] [--force]   the locked ORFS image's tools without Docker
                                      (OpenROAD, Yosys, KLayout; Linux x86_64, glibc 2.35+, e.g. Colab):
                                      the image's layers, digest-checked, unpacked into dir (default
                                      ~/.cache/sipath/orfs-root) with wrappers in dir/sipath-bin, which
                                      runs then use (runtime auto)
    python3 -m sipath setup-placer [dir] [--python p]   the macro placer's Python (PyTorch CPU, numpy) for
                                      the macros method cdlns (default ~/.cache/sipath/placer-venv)
    python3 -m sipath lvs <gds> <top> <schematic.spice ...> --pdk p [--lib cells.spice] [--out dir]
                                      full-device LVS (the PDK's KLayout deck) of a layout, e.g. a macro
    python3 -m sipath limits <workdir> <design> [--file f] [--suggest [--until step]]
                                      a run's results against its regression limits
                                      (sipath/tests/limits.yaml; --suggest: an entry from this run)
    python3 -m sipath --version         the installed version
    python3 -m sipath <command> --help  that command's usage (nothing is run)
"""
from __future__ import annotations

import os
import sys
import tempfile


def install_pdk(argv) -> int:
    """``ciel enable`` of the open_pdks release locked in toolchain.json."""
    import shlex
    import shutil
    import subprocess
    from .toolchain import install_command, lock
    rest, opts = options(argv, flags=("--dry-run",), values=("--pdk-root",))
    root = opts.get("--pdk-root")
    cmd = install_command(rest[0] if rest else next(iter(lock().get("pdks", {})), ""), root)
    print(" ".join(shlex.quote(c) for c in cmd))
    if "--dry-run" in opts:
        return 0
    if not shutil.which("ciel"):
        import importlib.util
        if importlib.util.find_spec("ciel") is None:
            print("ciel is not installed: `python3 -m pip install ciel==2.6.1`, then run this again", file=sys.stderr)
            return 1
        cmd = [sys.executable, "-m", "ciel", *cmd[1:]]  # installed, its command not on PATH (pip --user)
    return subprocess.run(cmd).returncode


def optional_pdk_family(variant: str) -> str | None:
    """The locked PDK family of ``variant`` when it is not the default (first) one, else None."""
    from .toolchain import lock
    fams = list(lock().get("pdks", {}).items())
    return next((f for f, e in fams[1:] if variant in e.get("variants", [])), None)


def validate() -> int:
    import glob
    from . import demo, designfile
    from .design import Design
    from .pdk import load as load_pdk
    from .scheduler import EcoRefused, Flow, StepFailed
    from .tools.openroad.session import ORFS_PLATFORMS, find_openroad

    from .tools.openroad.session import VersionError
    runner = find_openroad()
    version = None
    if runner is not None:
        try:  # first: an OpenROAD that is found but does not start fails every run
            version = runner.version()
        except VersionError as e:
            print(f"openroad: {runner.kind}, but it does not start: {e}", file=sys.stderr)
            return 1
    prefixes = runner.runner_prefixes() if runner else (os.path.dirname(ORFS_PLATFORMS),)
    examples = os.path.join(os.path.dirname(os.path.abspath(__file__)), "examples")
    pdk = None
    for path in sorted(glob.glob(os.path.join(examples, "*.yaml"))):
        try:
            d, spec = designfile.load(path)
        except FileNotFoundError as e:  # e.g. a parent of a macro not hardened yet
            print(f"skipped: {os.path.basename(path)}: {e}")
            continue
        try:
            pdk = load_pdk(d.pdk, runner) if runner else load_pdk(d.pdk, platforms=ORFS_PLATFORMS)
        except ValueError as e:  # an optional PDK family (not the lock's first) that is not installed
            fam = optional_pdk_family(d.pdk)
            if fam is None:
                raise
            print(f"skipped: {os.path.basename(path)}: {e} (install it: python3 -m sipath install-pdk {fam})")
            continue
        designfile.resolve_srams(d, pdk)  # as a run does: sram: names the PDK's macro views
        d.validate(pdk, runner_prefixes=prefixes)
        problems = designfile.flow_problems(d, spec if spec else designfile.default_flow(d, pdk), pdk)
        if problems:
            raise SystemExit(f"{os.path.basename(path)}: " + "; ".join(problems))
        print(f"inputs ok: {d.name} ({d.mode}, {pdk.name}, corners {pdk.corner_source}) {len(d.input_files())} files, "
              "flow prerequisites met")

    # scheduler rules, with stand-in sessions (no design is produced)
    with tempfile.TemporaryDirectory() as td:
        d = Design("fake", "fake", os.path.join(td, "x.v"), os.path.join(td, "x.sdc"), "macro",
                   floorplan_def=os.path.join(td, "x.def"))
        conc = demo.Concurrency()
        f = Flow(d, pdk, td, demo.fake_factory(), validate_inputs=False)
        a = f.step("a", demo.fake_step(conc), variants=[{"k": i} for i in range(5)], parallel=2)
        assert conc.peak <= 2, conc.peak
        assert sum(x.status == "rejected" for x in a.attempts) == 4
        try:
            f.step("b", demo.fake_step(), parent=a.attempts[0] if a.attempts[0].status == "rejected"
                   else a.attempts[1])
            raise AssertionError("continued from a rejected attempt")
        except ValueError:
            pass
        try:
            f.step("c", demo.fake_step(fail_if=lambda p: True), parent=a.selected)
            raise AssertionError("failed step not reported")
        except StepFailed:
            pass
        e1 = f.eco("e1", a.selected, [], fn=demo.fake_step(), score="setup_wns")
        for parent in (a.selected, [x for x in a.attempts if x.status == "rejected"][0]):
            try:
                f.eco("e2", parent, [], fn=demo.fake_step(), score="setup_wns")
                raise AssertionError("sibling/stale ECO accepted")
            except EcoRefused:
                pass
        assert e1.selected is not None
        print("scheduler rules ok (FakeSession stand-in; this is not a design run)")
    print(f"openroad: {runner.kind + ' ' + version if runner else 'NOT AVAILABLE'}")
    return 0


class Usage(Exception):
    """A command line the command cannot take: printed with its usage, exit 2."""


def usage(cmd: str) -> str:
    """The module docstring's entry for ``cmd`` (its line and the indented ones under it)."""
    out, on = [], False
    for ln in __doc__.splitlines():  # the docstring's indentation may be stripped (Python 3.13)
        body = ln.lstrip()
        indent = len(ln) - len(body)
        if body.startswith("python3 -m sipath ") and indent < 8:
            on = body.split()[3] == cmd
        elif indent < 8:
            on = False
        if on:
            out.append(ln)
    return "\n".join(out) or __doc__


def options(argv, flags=(), values=()) -> tuple[list, dict]:
    """(positional arguments, {option: value or True}) of a command's arguments; Usage for an option it does not
    take or one missing its value (``--snapshots=all`` style values are split)."""
    pos, opts, it = [], {}, iter(argv)
    for a in it:
        if not a.startswith("-") or a == "-":
            pos.append(a)
            continue
        key, eq, val = a.partition("=")
        if key in values:
            v = val if eq else next(it, None)
            if v is None or (not eq and v.startswith("-")):
                raise Usage(f"{key} needs a value")
            if key in opts and key == "--set":
                opts[key] = [*opts[key], v]
            else:
                opts[key] = [v] if key == "--set" else v
        elif key in flags and not eq:
            opts[key] = True
        elif key in flags and key == "--snapshots":
            opts[key] = val
        else:
            raise Usage(f"unknown option {a}")
    return pos, opts


def _read_graph(wd: str) -> dict:
    import json
    with open(os.path.join(wd, "graph.json")) as f:
        return json.load(f)


def _stops():
    from .scheduler import BudgetExceeded, EcoRefused, MissingPrerequisite, StepCancelled, StepFailed
    return (StepFailed, StepCancelled, BudgetExceeded, MissingPrerequisite, EcoRefused)


def _graph_version(wd):
    """Flow.save_graph replaces graph.json atomically, even for identical results."""
    try:
        st = os.stat(os.path.join(wd, "graph.json"))
    except FileNotFoundError:
        return None
    return st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size


def _stopped(e: Exception, wd: str, previous=None) -> int:
    """A run that stopped (a step failed, a budget ran out, a cancel, a flow that cannot run): one line for
    it, the verdict of what it recorded, and its exit status (verdict.exit_code; 1 when nothing was recorded)."""
    from . import verdict
    print(f"{type(e).__name__}: {e}")
    current = _graph_version(wd)
    if current is None or current == previous:
        return 1
    v = verdict.verify(_read_graph(wd))
    print("graph:", os.path.join(wd, "graph.json"))
    print(verdict.line(v))
    return verdict.exit_code(v) or 1  # it stopped: never success


def main(argv) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if argv[0] == "--version":
        from . import __version__
        print(__version__)
        return 0
    if any(a in ("-h", "--help") for a in argv[1:]):  # a command's usage; nothing runs (downloads, installs)
        print(usage(argv[0]))
        return 0
    try:
        return _main(argv)
    except Usage as e:
        print(f"sipath {argv[0]}: {e}\n{usage(argv[0])}", file=sys.stderr)
        return 2
    except FileNotFoundError as e:
        from .design import MissingInput
        from .tools.openroad.session import OpenROADNotFound
        if not isinstance(e, (MissingInput, OpenROADNotFound)):
            raise
        print(f"sipath {argv[0]}: {e}", file=sys.stderr)  # it could not start
        return 1


def _design_file(name: str) -> str:
    """The design file ``name``, or the shipped example of that name."""
    example = os.path.join(os.path.dirname(os.path.abspath(__file__)), "examples", name + ".yaml")
    path = name if os.path.isfile(name) else example
    if not os.path.isfile(path):
        raise Usage(f"no design file or example named {name!r}")
    return path


def _fresh_or_resume(wd: str, opts: dict) -> bool:
    """Whether to resume: a workdir that holds a run is continued (--resume) or started over (--fresh), never
    overwritten because an option was mistyped or left out."""
    if "--resume" in opts and "--fresh" in opts:
        raise Usage("--resume and --fresh exclude each other")
    if "--resume" not in opts and "--fresh" not in opts and os.path.isfile(os.path.join(wd, "graph.json")):
        raise Usage(f"{wd} holds a run (graph.json): --resume continues it, --fresh starts over")
    return "--resume" in opts


def _main(argv) -> int:
    cmd = argv[0]
    if cmd == "import":
        from .classic import command
        pos, opts = options(argv[1:], flags=("--analyze", "--strict"), values=("--output", "--report", "--resolved", "--pdk"))
        if len(pos) != 2 or pos[0] != "librelane":
            raise Usage("expected librelane config.json")
        if "--output" in opts and "--analyze" in opts:
            raise Usage("--analyze excludes --output")
        return command(pos[1], opts)
    if cmd == "validate":
        return validate()
    if cmd in ("draw", "render"):
        from . import viz
        try:
            todo = viz.picture_args(argv[1:], "svg" if cmd == "draw" else "png")
        except (ValueError, FileNotFoundError) as e:
            print(f"sipath {cmd}: {e}", file=sys.stderr)
            return 2
        for odb, out in todo:
            os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
            print(viz.draw(odb, out, ring_only="--ring" in argv) if cmd == "draw" else viz.render(odb, out))
        return 0
    if cmd == "report":
        import json
        from . import registry, report
        wd = os.path.abspath(argv[1]) if len(argv) > 1 else os.getcwd()
        try:  # the run's plugins, for their report sections (#219)
            with open(os.path.join(wd, "graph.json")) as fh:
                names = ((json.load(fh).get("provenance") or {}).get("plugins") or {}).get("plugins") or []
        except (OSError, ValueError, AttributeError):
            names = []  # report.write says what is wrong with graph.json
        for name in names:
            try:
                registry.load_plugins([name])
            except Exception as e:  # noqa: BLE001 - a plugin that does not load costs its sections, not the report
                print(f"warning: {e}; its report sections are left out", file=sys.stderr)
        if "--render" in argv:  # the last selected checkpoint that is a database
            from .viz import checkpoints, render
            try:
                odbs = checkpoints(wd)
            except ValueError:
                odbs = []
            if odbs:
                print(render(odbs[-1][1], os.path.join(wd, "layout.png")))
        print("\n".join(report.write(wd, lambda note: print(f"note: {note} See report.md.", file=sys.stderr))))
        return 0
    if cmd == "mcp":
        from .mcp_server import serve
        serve()
        return 0
    if cmd == "gen-inputs":
        from .examples import designs
        from .examples import ihp_add8
        for k, v in {**designs.write_dp8(), **designs.write_mcu8(), **ihp_add8.write_inputs()}.items():
            if isinstance(v, str) and os.path.isfile(v):
                print(v)
        return 0
    if cmd == "tune":
        from .tune import command
        args, opts = options(argv[1:], flags=("--resume",), values=("--config", "--workers"))
        if len(args) != 3:
            raise Usage("expected a design file or example name, tuning file and workdir")
        try:
            workers = int(opts.get("--workers", 1))
        except ValueError:
            raise Usage("--workers needs a number") from None
        return command(*args, config_path=opts.get("--config"), resume="--resume" in opts, workers=workers)
    if cmd == "tradeoffs":
        from .tradeoffs import write
        args, opts = options(argv[1:], values=("--x", "--y", "-o"))
        if len(args) != 1:
            raise Usage("expected the directory of one tuning study")
        try:
            print(write(args[0], opts.get("-o"), x=opts.get("--x"), y=opts.get("--y")))
        except (ValueError, KeyError, TypeError, OSError) as exc:
            print(f"sipath tradeoffs: {exc}", file=sys.stderr)
            return 2
        return 0
    if cmd == "refine":
        from .refine import command
        args, opts = options(argv[1:], values=("--accept", "--reject", "-o", "--max-trials", "--note"))
        accept, reject, limit = opts.get("--accept"), opts.get("--reject"), opts.get("--max-trials")
        if len(args) != 1 or (accept and reject):
            raise Usage("expected one tuning study and at most one of --accept and --reject")
        if bool(accept) != ("-o" in opts) or (limit and not accept) or ("--note" in opts and not (accept or reject)):
            raise Usage("--accept needs -o for the new search file, --max-trials needs --accept, "
                        "--note needs --accept or --reject")
        if limit is not None and not (limit.isascii() and limit.isdigit() and int(limit)):
            raise Usage("--max-trials: expected a positive integer")
        return command(args[0], accept=accept, reject=reject, out=opts.get("-o"),
                       max_trials=int(limit) if limit else None, note=opts.get("--note", ""))
    if cmd == "run":
        import logging
        from . import designfile
        from .config import Config
        args, opts = options(argv[1:], flags=("--resume", "--fresh", "-v", "--explore", "--plan", "--snapshots"),
                             values=("--config",))
        if not args or len(args) > 2:
            raise Usage("a design file (or example name) and at most one workdir")
        verbose, explore = "-v" in opts, "--explore" in opts
        snap = opts.get("--snapshots")
        if snap not in (None, True, "all", "selected"):
            raise Usage(f"--snapshots={snap}: all or selected")
        snapshots = "selected" if snap is True else snap
        cfg_file = opts.get("--config")
        argv = ["run", *args]
        cfg = Config.load(cfg_file)
        logging.basicConfig(level="INFO" if verbose else cfg.log_level,
                            format="%(asctime)s %(name)s %(levelname)s %(message)s")
        path = _design_file(argv[1])
        name = os.path.splitext(os.path.basename(path))[0]
        wd = argv[2] if len(argv) > 2 else os.path.join(os.getcwd(), "runs", name)
        fcfg = designfile.file_config(path)
        run_cfg = Config.load(cfg_file, **fcfg) if (cfg_file or fcfg) else cfg
        if snapshots:
            run_cfg = run_cfg.replace(snapshots=snapshots)
        if "--plan" in opts:  # what the run would do, nothing run
            try:
                p = designfile.plan(path, wd, run_cfg, explore=explore)
            except ValueError as exc:
                print(f"Cannot plan {name}: {exc}", file=sys.stderr)
                return 1
            print(designfile.plan_text(p))
            return 1 if p["problems"] else 0
        resume = _fresh_or_resume(wd, opts)
        previous = _graph_version(wd) if "--fresh" in opts else None
        try:
            flow = designfile.run(path, wd, config=run_cfg, resume=resume, explore=explore)
        except _stops() as exc:  # MissingPrerequisite is also a ValueError.
            return _stopped(exc, wd, previous)
        except ValueError as exc:
            print(f"Cannot run {name}: {exc}", file=sys.stderr)
            return 1
        last = flow.result()  # the run's head: after a bounded search, the winner's chain
        ppa_md = (last.outputs.get("reports") or {}).get("ppa")
        if ppa_md and os.path.isfile(ppa_md):
            with open(ppa_md) as f:
                print(f.read())
        for k in ("def_", "spef"):
            if k in last.outputs:
                print(f"{k.rstrip('_').upper():4}:", last.outputs[k])
        for s in flow.stale:  # a resume that did not reuse a recorded step says why
            print(f"ran again: {s['step']}: {s['reason']}")
        for s in flow.reused:  # and one that kept a step although its parent ran again (#220)
            print(f"reused: {s['step']}: {s['reason']}")
        print("graph:", os.path.join(wd, "graph.json"))
        from . import verdict
        v = flow.verification()
        print(verdict.line(v))  # what the run established, not just that it finished
        return verdict.exit_code(v)
    if cmd == "harden":
        import logging
        from . import designfile
        args, opts = options(argv[1:], flags=("--resume", "--fresh", "-v"))
        verbose = "-v" in opts
        if not 2 <= len(args) <= 3:
            raise Usage("a design file (or example name), an output directory and at most one workdir")
        logging.basicConfig(level="INFO" if verbose else "WARNING",
                            format="%(asctime)s %(name)s %(levelname)s %(message)s")
        path = _design_file(args[0])
        wd = args[2] if len(args) > 2 else os.path.join(os.getcwd(), "runs", designfile.load(path)[0].name + "_harden")
        resume = _fresh_or_resume(wd, opts)
        previous = _graph_version(wd) if "--fresh" in opts else None
        try:
            out = designfile.harden(path, os.path.abspath(args[1]), wd, resume=resume)
        except _stops() as exc:
            return _stopped(exc, wd, previous)
        print("views:", out)
        from . import verdict
        v = verdict.verify(_read_graph(wd))
        print(verdict.line(v))
        return verdict.exit_code(v)
    if cmd == "templates":
        from . import templates
        for t in templates.listing():
            print(f"{t['name']:14s} harness {t['harness'] or '-':10s} {t['description']}")
            print(f"{'':14s} params {t['params']}")
        return 0
    if cmd == "new":
        from . import templates
        args, opts = options(argv[1:], flags=("--force",), values=("--template", "--set"))
        if len(args) != 1 or "--template" not in opts:
            raise Usage("one output directory and --template <name>")
        sets = {}
        for item in opts.get("--set", []):
            key, eq, val = item.partition("=")
            if not eq or not key:
                raise Usage(f"--set {item}: key=value")
            sets[key] = val
        try:
            files = templates.get(opts["--template"]).render(args[0], sets, force="--force" in opts)
        except (KeyError, ValueError) as e:
            raise Usage(str(e).strip("'\"")) from None
        outdir = args[0]
        print("\n".join(files))
        print(f"run it: python3 -m sipath run {os.path.join(outdir, 'design.yaml')}")
        return 0
    if cmd == "pdks":
        from .pdk import PDK_DIR
        for f in sorted(os.listdir(PDK_DIR)):
            if f.endswith((".yaml", ".yml", ".json")):
                print(f"{os.path.splitext(f)[0]:16s} {os.path.join(PDK_DIR, f)}")
        return 0
    if cmd == "plugins":
        import json
        from . import registry
        registry.load_plugins(argv[1:])
        print(json.dumps(registry.loaded(), indent=1))
        return 0
    if cmd == "setup-placer":
        return setup_placer(argv[1:])
    if cmd == "lvs":
        from .lvs_full import main as lvs_main
        return lvs_main(argv[1:])
    if cmd == "limits":
        from .limits import main as lm
        return lm(argv[1:])
    if cmd == "quickstart":
        from .quickstart import main as quickstart
        return quickstart(argv[1:])
    if cmd == "doctor":
        from .tools.doctor import main as doctor
        return doctor(argv[1:])
    if cmd == "qualify":
        from .tools.qualify import main as qualify
        return qualify(argv[1:])
    if cmd == "toolchain":
        from .tools.toolchain import main as tc
        return tc(argv[1:])
    if cmd == "install-pdk":
        return install_pdk(argv[1:])
    if cmd == "install-tools":
        from .tools.native import main as nt
        return nt(argv[1:])
    if cmd == "docs":
        from .reference import write
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if len(argv) > 1:
            out = argv[1]
        elif os.path.exists(os.path.join(root, ".git")):  # a checkout or worktree: its reference page
            out = os.path.join(root, "docs", "reference.md")
        else:  # an installed package: never into site-packages
            with tempfile.TemporaryDirectory() as td:
                with open(write(os.path.join(td, "reference.md"))) as f:
                    print(f.read())
            return 0
        print(write(out))
        return 0
    if cmd == "schema":
        import json
        from .schema import json_schema
        text = json.dumps(json_schema(), indent=1)
        if len(argv) > 1:
            with open(argv[1], "w") as f:
                f.write(text + "\n")
            print(argv[1])
        else:
            print(text)
        return 0
    print(f"unknown command {cmd}\n{__doc__}")
    return 2


def setup_placer(argv) -> int:
    """Create the macro placer's Python (PyTorch CPU + numpy), for the macros
    method cdlns: ~/.cache/sipath/placer-venv, or the directory given. Uses a
    Python PyTorch supports (3.10-3.13; --python to choose)."""
    import shutil
    import subprocess
    dest = os.path.expanduser(next((a for a in argv if not a.startswith("-")), "~/.cache/sipath/placer-venv"))
    py = argv[argv.index("--python") + 1] if "--python" in argv else next(
        (p for p in ("python3.12", "python3.13", "python3.11", "python3.10") if shutil.which(p)), None)
    if not py:
        print("no Python 3.10-3.13 found for PyTorch; give one with --python")
        return 2
    subprocess.run([py, "-m", "venv", dest], check=True)
    pip = os.path.join(dest, "bin", "pip")
    subprocess.run([pip, "install", "-q", "--upgrade", "pip"], check=True)
    subprocess.run([pip, "install", "-q", "torch", "numpy", "--index-url", "https://download.pytorch.org/whl/cpu"],
                   check=True)
    print(f"placer Python: {os.path.join(dest, 'bin', 'python')} (set placer_python to use another)")
    return 0


def cli():
    """Console script ``sipath`` (pyproject.toml)."""
    sys.exit(main(sys.argv[1:]))


if __name__ == "__main__":
    cli()
