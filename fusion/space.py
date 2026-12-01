"""Search space per wavelength: bounds from space.json, human overrides, unit-cube encode/decode.

Encoding: every free float -> [0, 1] (log-scaled if "log"), the material -> one ordinal dim
(bin i of len(choices) equal bins). Fixed params are dropped from the vector and re-added on decode.
"""
import json
import math
import os
from pathlib import Path

import numpy as np

# FUSION_SPACE=fusion/space_ramp.json switches to another pulse family's search space
CONFIG = Path(os.getenv("FUSION_SPACE") or Path(__file__).with_name("space.json"))


def load_config(path=CONFIG) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def parse_overrides(fix: list[str] | None = None, bounds: list[str] | None = None, free: list[str] | None = None) -> dict:
    """CLI strings -> overrides. fix: ["ablator_material=Al"], bounds: ["ablator_um=20:60"], free: ["ablator_material"]."""
    out = {k.strip(): {"free": True} for k in free or []}
    for item in fix or []:
        k, v = item.split("=", 1)
        try:
            v = float(v)
        except ValueError:
            pass
        out.setdefault(k.strip(), {}).update({"fix": v})
    for item in bounds or []:
        k, v = item.split("=", 1)
        lo, hi = (float(s) for s in v.split(":"))
        out.setdefault(k.strip(), {}).update({"low": lo, "high": hi})
    return out


class Space:
    def __init__(self, wavelength: int, overrides: dict | None = None, config: dict | None = None):
        cfg = config or load_config()
        self.cfg, self.wavelength = cfg, int(wavelength)
        wl = cfg["wavelengths"][str(self.wavelength)]
        self.energy_MJ = wl["energy_MJ"]
        self.params = {k: dict(v) for k, v in cfg["params"].items()}
        merged = {k: dict(v) for k, v in wl.get("overrides", {}).items()}
        for k, o in (overrides or {}).items():  # campaign overrides win over space.json defaults
            m = merged.setdefault(k, {})
            if o.get("free") or "fix" in o:
                m.pop("fix", None)
            m.update({kk: vv for kk, vv in o.items() if kk != "free"})
        self.fixed = {}
        for k, o in merged.items():
            if k not in self.params:
                raise KeyError(f"unknown parameter {k!r}; known: {list(self.params)}")
            p = self.params[k]
            if "fix" in o:
                v = o["fix"]
                if p["type"] == "cat" and v not in p["choices"]:
                    raise ValueError(f"{k}={v!r} not in {p['choices']}")
                self.fixed[k] = v
            for b in ("low", "high"):
                if b in o:
                    p[b] = float(o[b])
            if p["type"] == "float" and not p["low"] < p["high"]:
                raise ValueError(f"bad bounds for {k}: {p['low']}..{p['high']}")
        self.names = [k for k in self.params if k not in self.fixed]
        self.dim = len(self.names)
        self.overrides = merged

    # -- per-parameter transforms -------------------------------------------------------
    def _to_unit(self, k, v):
        p = self.params[k]
        if p["type"] == "cat":
            n = len(p["choices"])
            return (p["choices"].index(v) + 0.5) / n
        lo, hi = p["low"], p["high"]
        if p.get("log"):
            return (math.log(v) - math.log(lo)) / (math.log(hi) - math.log(lo))
        return (v - lo) / (hi - lo)

    def _from_unit(self, k, u):
        p = self.params[k]
        u = min(max(float(u), 0.0), 1.0)
        if p["type"] == "cat":
            n = len(p["choices"])
            return p["choices"][min(int(u * n), n - 1)]
        lo, hi = p["low"], p["high"]
        if p.get("log"):
            return float(math.exp(math.log(lo) + u * (math.log(hi) - math.log(lo))))
        return float(lo + u * (hi - lo))

    # -- public API ----------------------------------------------------------------------
    def encode(self, design: dict) -> np.ndarray:
        """Design -> unit vector over free params (may fall outside [0,1] if bounds were narrowed)."""
        return np.array([self._to_unit(k, design[k]) for k in self.names], dtype=float)

    def decode(self, x) -> dict:
        d = {"wavelength_nm": self.wavelength}
        free = dict(zip(self.names, np.asarray(x, dtype=float)))
        for k in self.params:
            d[k] = self.fixed[k] if k in self.fixed else self._from_unit(k, free[k])
        return d

    def matches_fixed(self, design: dict) -> bool:
        """True if a stored design lives in this campaign's subspace (same wavelength, same fixed values)."""
        if int(design.get("wavelength_nm", -1)) != self.wavelength:
            return False
        return all(design.get(k) == v or (isinstance(v, float) and abs(design.get(k, 1e99) - v) < 1e-9)
                   for k, v in self.fixed.items())

    def clip(self, design: dict, base: bool = True) -> dict:
        """Clip floats into bounds (base=True: space.json bounds for this wavelength, ignoring campaign overrides)."""
        src = Space(self.wavelength, config=self.cfg).params if base else self.params
        out = dict(design)
        for k, p in src.items():
            if p["type"] == "float" and k in out:
                out[k] = float(min(max(out[k], p["low"]), p["high"]))
        return out

    def describe(self) -> str:
        parts = []
        for k, p in self.params.items():
            if k in self.fixed:
                parts.append(f"{k}={self.fixed[k]} (fixed)")
            elif p["type"] == "cat":
                parts.append(f"{k} in {p['choices']}")
            else:
                parts.append(f"{k} {p['low']:g}..{p['high']:g}{' log' if p.get('log') else ''}")
        return f"{self.wavelength} nm, {self.energy_MJ} MJ, {self.dim} free dims: " + "; ".join(parts)
