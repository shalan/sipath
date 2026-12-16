"""Run with SIPATH_PLUGIN_LIVE=1 and a qualified SiPath runtime."""
from contextlib import nullcontext
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from sipath import designfile


HERE = Path(__file__).resolve().parent


def verify_c_and_rtl(source, rtl):
    """Drive the real compiler's RTL using every possible pair of octets."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        vector_source = root / "vectors.c"
        vector_source.write_text(
            '#include <stdio.h>\nextern unsigned char crc8_byte(unsigned char, unsigned char);\n'
            'int main(void) { for (unsigned i = 0; i < 65536; ++i) '
            'printf("%02x\\n", (unsigned)crc8_byte(i >> 8, i)); return 0; }\n'
        )
        subprocess.run(["cc", str(vector_source), str(source), "-o", str(root / "vectors")], check=True)
        with (root / "vectors.hex").open("w") as output:
            subprocess.run([str(root / "vectors")], stdout=output, check=True)
        subprocess.run(["iverilog", "-g2012", "-s", "crc8_tb", "-o", "sim",
                        str(HERE / "crc8_tb.v"), *rtl], cwd=root, check=True)
        result = subprocess.run(["vvp", "sim"], cwd=root, capture_output=True, text=True, timeout=90)
        if result.returncode or "65536 C/RTL transactions matched" not in result.stdout:
            raise AssertionError(result.stdout + result.stderr)


@unittest.skipUnless(os.getenv("SIPATH_PLUGIN_LIVE") == "1", "set SIPATH_PLUGIN_LIVE=1 for physical signoff")
class LiveBambu(unittest.TestCase):
    def test_hls_signoff_resume_and_header_change(self):
        keep = os.environ.get("SIPATH_PLUGIN_KEEP")
        with (nullcontext(tempfile.mkdtemp(dir=keep)) if keep else tempfile.TemporaryDirectory()) as tmp:
            root = Path(tmp)
            fixture = root / "example"
            shutil.copytree(HERE.parent / "examples", fixture)
            run = root / "run"

            def execute():
                designfile.run(str(fixture / "crc8.yaml"), str(run), resume=(run / "graph.json").is_file())
                graph = json.loads((run / "graph.json").read_text())
                self.assertEqual(graph["verification"]["verification"], "passed")
                selected = {step: entry["selected"] for step, entry in graph["steps"].items()}
                attempt = next(a for a in graph["attempts"] if a["id"] == selected["bambu_hls"])
                return selected, attempt["outputs"]["generated_rtl"]

            first, rtl = execute()
            verify_c_and_rtl(fixture / "src/crc8_byte.c", rtl)
            self.assertEqual(first, execute()[0])
            header = fixture / "src/crc8.h"
            header.write_text(header.read_text().replace("0x07u", "0x1du"))
            changed, new_rtl = execute()
            for step in ("bambu_hls", "synth", "signoff"):
                self.assertNotEqual(first[step], changed[step])
            verify_c_and_rtl(fixture / "src/crc8_byte.c", new_rtl)
            self.assertEqual(changed, execute()[0])
