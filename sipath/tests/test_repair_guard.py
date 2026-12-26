"""Acceptance and rollback of a post-route repair, independent of OpenROAD."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
import unittest
from unittest.mock import Mock, patch

from sipath import repair_guard as guard
from sipath.scheduler import LayoutRejected, RetryWith


def reading(setup=-0.3, hold=0.05, *violators):
    text = "\n".join(f"max slew\nu{n}/Y 0.800 1.000 {slack} (VIOLATED)" for n, slack in enumerate(violators))
    return dict(setup_ns=setup, hold_ns=hold, **guard.electrical(text))


class RepairGuard(unittest.TestCase):
    def test_categories_and_worst_magnitude(self):
        before = reading(-0.3, 0.05, -0.11, -0.12)
        self.assertTrue(guard.decide(before, reading(-0.2, 0.01, -0.10))[0])
        self.assertFalse(guard.decide(before, reading(-0.2, 0.01, -0.15))[0])
        self.assertFalse(guard.decide(before, before)[0])
        self.assertFalse(guard.decide(before, reading(-0.2, -0.0001))[0])
        self.assertFalse(guard.decide(reading(-0.3, -0.05), reading(-0.2, -0.06))[0])
        moved = reading(-0.2)
        moved["cap"] = {"count": 1, "worst": -0.02}
        self.assertFalse(guard.decide(before, moved)[0])
        # a re-route moves the slew of untouched pins by femtoseconds: neither a loss nor a gain
        noise = reading(-0.3, 0.05, -0.11, -0.120001)
        self.assertTrue(guard.decide(before, reading(-0.2, 0.05, -0.11, -0.120001))[0])
        self.assertEqual(guard.decide(noise, before), (False, "no measured violation improved"))
        self.assertFalse(guard.decide(before, reading(-0.2, 0.05, -0.11, -0.122))[0])
        self.assertFalse(guard.decide(reading(-0.3), reading(-0.2, 0.05, -0.0001))[0])
        with self.assertRaises(ValueError):
            guard.electrical("max fanout\nu/P 10 11 NaN (VIOLATED)")
        with self.assertRaises(ValueError):
            guard.electrical("malformed (VIOLATED)")
        with self.assertRaises(ValueError):
            guard.electrical("analysis failed")

    def test_extracted_retry(self):
        with TemporaryDirectory() as tmp:
            ctx = SimpleNamespace(path=lambda name: str(Path(tmp, name)), parent=SimpleNamespace(id="route.0"),
                                  outputs={"post_route_repair": {"rounds": [{"moved": 2}]}})
            with patch.object(guard, "snapshot", side_effect=[reading(), reading(-0.1, -0.01)]), \
                    patch("sipath.steps.common.run_rcx") as extract:
                with self.assertRaisesRegex(RetryWith, "hold_ns") as exc:
                    guard.guarded(ctx, Mock())
                self.assertEqual(exc.exception.params, {"rounds": 0})
                extract.assert_called_once()
                record = json.loads(Path(tmp, "repair_guard.json").read_text())
                self.assertEqual(record["decision"], "rollback")
                self.assertEqual(record["before"]["setup_ns"], -0.3)
                self.assertEqual(record["after"]["hold_ns"], -0.01)
            with patch.object(guard, "snapshot", side_effect=[reading(), reading(-0.1)]), \
                    patch("sipath.steps.common.run_rcx"):
                guard.guarded(ctx, Mock())
                self.assertEqual(ctx.outputs["repair_guard"]["decision"], "accept")
            repair = Mock()
            with patch.object(guard, "snapshot", side_effect=ValueError("missing slack")):
                with self.assertRaisesRegex(RetryWith, "missing slack"):
                    guard.guarded(ctx, repair)
                repair.assert_not_called()
            with patch.object(guard, "snapshot", return_value=reading()):
                with self.assertRaisesRegex(RetryWith, "routing") as exc:
                    guard.guarded(ctx, Mock(side_effect=RetryWith({"max_patch_nets": 0}, "routing")))
                self.assertEqual(exc.exception.params, {"rounds": 0})
                # a repaired layout the routing checks refuse goes back to the parent and leaves its evidence
                with self.assertRaisesRegex(RetryWith, "5 DRC violations") as exc:
                    guard.guarded(ctx, Mock(side_effect=LayoutRejected("5 DRC violations after patch route")))
                self.assertEqual(exc.exception.params, {"rounds": 0})
                self.assertEqual(json.loads(Path(tmp, "repair_guard.json").read_text())["decision"], "rollback")
                with self.assertRaisesRegex(RuntimeError, "not equivalent"):  # a wrong netlist still fails the step
                    guard.guarded(ctx, Mock(side_effect=RuntimeError("not equivalent")))
