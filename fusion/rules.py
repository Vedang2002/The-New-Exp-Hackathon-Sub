"""Rule checks from the organisers' brief (hard violations) plus physics plausibility warnings (soft)."""
from __future__ import annotations

import json
import math
from functools import lru_cache
from pathlib import Path

from . import multi_io

RULES_PATH = Path(__file__).with_name("rules.json")


@lru_cache(maxsize=1)
def load() -> dict:
    return json.loads(RULES_PATH.read_text(encoding="utf-8"))


def design_violations(design: dict, rules: dict) -> list[str]:
    v = []
    lam = str(int(design.get("wavelength_nm", 0)))
    if lam not in rules["lasers"]:
        v.append(f"wavelength {lam} nm not one of {list(rules['lasers'])}")
    if float(design.get("r_fuel_um", 0)) <= 0:
        v.append("DT radius must be > 0")
    layers = multi_io.ablator_layers(design)
    for m, th in layers:
        if m not in rules["allowed_ablators"] + ["W"]:
            v.append(f"ablator {m} not allowed (allowed: {rules['allowed_ablators'] + ['W']})")
        if th <= 0:
            v.append(f"ablator layer {m} thickness must be > 0")
    if not v and multi_io.group_set(layers) is None:
        v.append(f"materials {[m for m, _ in layers]} use incompatible opacity tables (Be/W vs Al/C)")
    return v


def physics_warnings(design: dict, pulse: dict, info: dict, rules: dict) -> list[str]:
    """Not rule breaks: things a jury could call physically unreasonable."""
    w = []
    lam = str(int(design["wavelength_nm"]))
    area = 4 * math.pi * info["R0_cm"] ** 2
    i_peak = pulse["peak_TW"] * 1e12 / area
    lim = rules["intensity_warning_W_cm2"][lam]
    if i_peak > lim:
        w.append(f"peak intensity {i_peak:.2e} W/cm2 > {lim:.0e} (laser-plasma instabilities, not modelled by MULTI)")
    return w
