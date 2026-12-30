"""Optional SiPath simulation-based power steps."""
from sipath import registry
from sipath import report as core_report
from sipath.params import Param

from .activity import power_activity
from .config import FIELDS, MODES
from .profile import power_profile
from .report import section

METRICS = ("power_activity_total_w", "power_activity_internal_w", "power_activity_switching_w",
           "power_activity_leakage_w", "power_activity_annotated_pins", "power_peak_w",
           "power_peak_cycle", "power_peak_time_ns", "power_profile_cycles", "power_base_w",
           "power_glitch_w", "power_glitch_ratio", "power_activity_coverage")


def power_analysis_done(metrics):
    return metrics.get("power_analysis_done")


def register():
    """Both explicit module loading and entry-point discovery can occur."""
    if registry.builtin_steps().get("power_activity") is power_activity:
        return
    registry.register_extension("power", FIELDS)
    registry.score(power_analysis_done)
    registry.step("power_activity", tool=True, requires={"netlist"}, provides={"power_activity"},
                  params=[Param("from_gls", "bool", False, "use the immediately preceding verified GLS waveform")],
                  score="power_analysis_done")(power_activity)
    power_profile.layout_read_only = True
    mode = Param("mode", "str", None, "Override the analysis mode without rebuilding stimulus", choices=MODES)
    registry.step("power_profile", requires={"parasitics", "power_activity"}, provides=(), params=[mode],
                  score="power_analysis_done")(power_profile)
    registry.report_section("Simulation-based power")(section)
    for key in METRICS:
        core_report.NAMES.setdefault(key, key)


register()
