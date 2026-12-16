import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sipath import designfile, schema
from sipath_bambu.hls import source_files, stage_sources, tool_identity


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "crc8.yaml"


class BambuPlugin(unittest.TestCase):
    def test_compiler_period_matches_the_selected_port(self):
        from sipath_bambu.hls import generate
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            c = root / "example.c"
            c.write_text("int example(int i) { return i; }\n")
            sdc = root / "top.sdc"
            sdc.write_text("create_clock -name virtual -period 2\ncreate_clock -period 1.25e1 [get_ports clk]\n")
            design = SimpleNamespace(top="example", generator_inputs=[str(c)], generator_tool={"binary": "bambu"},
                                     sdc=str(sdc), clock_ports=["clk"])
            ctx = SimpleNamespace(design=design, dir=td, path=lambda n: str(root / n), outputs={}, metrics={})
            (root / "example.v").write_text("module example; endmodule\n")
            with patch("sipath_bambu.hls.run_tool", return_value="test") as tool:
                generate(ctx)
            self.assertIn("--clock-period=12.5", tool.call_args.args[1])

    def test_generator_owns_the_rtl_and_tracks_its_headers(self):
        design, steps = designfile.load(str(EXAMPLE))
        self.assertEqual([s["step"] for s in steps[:2]], ["bambu_hls", "synth"])
        self.assertEqual([Path(p).name for p in design.generator_inputs], ["crc8_byte.c", "crc8.h"])
        self.assertTrue(set(design.generator_inputs) <= set(design.input_files()))
        self.assertIn("generated_rtl", " ".join(designfile.flow_problems(design, [{"step": "synth"}])))
        data = designfile.read_file(str(EXAMPLE))
        for conflicting in ("rtl", "netlist", "layout"):
            with self.subTest(conflicting), self.assertRaisesRegex(ValueError, "choose one input source"):
                schema.validate(dict(data, **{conflicting: ["a.v"] if conflicting == "rtl" else "a.v"}))

    def test_stage_preserves_relative_includes_and_rejects_undeclared_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "include").mkdir()
            src, header = root / "x.c", root / "include" / "x.h"
            header.write_text("/* #include \"ignored.h\" */\n")
            src.write_text('#include"include/x.h"\n#include <stdint.h>\n')
            files = source_files({"source": "x.c", "headers": ["include/x.h"]}, root)
            self.assertEqual(stage_sources(files, root / "out"), root.resolve() / "out" / "x.c")
            self.assertEqual((root / "out/include/x.h").read_bytes(), header.read_bytes())
            for directive in ('#include"missing.h"', '#include HDR', '#include_next <stdio.h>'):
                src.write_text(directive + "\n")
                with self.subTest(directive), self.assertRaises(ValueError):
                    stage_sources(files, root / "bad")
            with self.assertRaisesRegex(ValueError, "duplicate"):
                source_files({"source": "x.c", "headers": ["x.c"]}, root)

    def test_docker_cache_key_uses_the_resolved_platform_and_image_id(self):
        runner = SimpleNamespace(kind="docker")
        with patch("sipath_bambu.hls.subprocess.run") as run:
            run.return_value = SimpleNamespace(returncode=0, stdout="linux/amd64 sha256:first\n")
            self.assertEqual(tool_identity({}, runner), {"image": "sha256:first", "platform": "linux/amd64"})
            run.return_value.stdout = "linux/amd64 sha256:second\n"
            self.assertEqual(tool_identity({}, runner)["image"], "sha256:second")
            run.return_value.stdout = "linux/arm64 sha256:third\n"
            with self.assertRaisesRegex(ValueError, "amd64"):
                tool_identity({}, runner)
