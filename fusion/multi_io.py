"""MULTI-IFE (m150304) input writer and fort.10 reader.

Input: a design dict + a pulse table -> the text of fort.12 (Fortran namelists), plus the list of table files it needs.
Output: fort.10 is plain text, one value per line (see write_output_record / write_vect in m150304.f95):
  section 1 (static):  count, count labels, count indices, count values
  section 2 (dynamic): count, count labels, count indices, count values for the first frame,
                       then only count values for every later frame.
"""
from __future__ import annotations

import math
import re

import numpy as np

# Materials and the MULTI tables that describe them. Two radiation group structures exist and cannot be mixed:
#   g30 = 30 groups, 1 eV-20 keV (DT20keV, Be20keV, Tungsten2015)    g20 = 20 groups (DT, Al, Carbon)
MATERIALS = {
    "g30": {
        "DT": dict(zi=1, ai=2.5, eeos=("DT", 52711), ieos=("DT", 52712), z=None,
                   planck=("DT20keV.PLANCK", None), ross=("DT20keV.ROSS", None), eps=None),
        "Be": dict(zi=4.0, ai=9.012, rho=1.85, eeos=("BE_eos_e", None), ieos=("BE_eos_i", None), z=None,
                   planck=("Be20keV.PLANCK", None), ross=("Be20keV.ROSS", None), eps=None),
        # doped Be (75% Be, 15% Br, 10% Na by mass), from the MULTI-IFE 2015IND example ("Cocktail")
        "Mix": dict(zi=4.0, ai=9.0, rho=1.85, eeos=("BE_eos_e", None), ieos=("BE_eos_i", None), z=None,
                    planck=("Mix20keV.PLANCK", None), ross=("Mix20keV.ROSS", None), eps=("Mix20keV.EPS", None)),
        "W": dict(zi=74.0, ai=183.84, rho=19.25, eeos=("Tungsten2015.i304", None), ieos=("Tungsten2015.i305", None),
                  z=("Tungsten2015.ZKEV", None), planck=("Tungsten2015.PLANCK", None),
                  ross=("Tungsten2015.ROSS", None), eps=("Tungsten2015.EPS", None)),
    },
    "g20": {
        "DT": dict(zi=1, ai=2.5, eeos=("DT", 52711), ieos=("DT", 52712), z=None,
                   planck=("DT", 10003000), ross=("DT", 10004000), eps=None),
        "Al": dict(zi=13.0, ai=26.98, rho=2.70, eeos=("Al", 10000304), ieos=("Al", 10000305), z=("Al", 10002000),
                   planck=("Al", 10003000), ross=("Al", 10004000), eps=None),
        "C": dict(zi=6.0, ai=12.011, rho=2.2, eeos=("Carbon", 50001001), ieos=("Carbon", 50001002),
                  z=("Carbon", 50002000), planck=("Carbon", 50003000), ross=("Carbon", 50004000), eps=None),
    },
}


def ablator_layers(design: dict) -> list[tuple[str, float]]:
    """Ablator layers inner -> outer as (material, thickness_um)."""
    if design.get("ablator_layers"):
        return [(str(m), float(th)) for m, th in design["ablator_layers"]]
    layers = []
    if float(design.get("pusher_um") or 0) > 0:  # dense inner layer (e.g. W) between the DT and the ablator
        layers.append((str(design.get("pusher_material", "W")), float(design["pusher_um"])))
    return layers + [(str(design["ablator_material"]), float(design["ablator_um"]))]


def group_set(layers) -> str | None:
    mats = {m for m, _ in layers}
    for g, table in MATERIALS.items():
        if mats <= set(table):
            return g
    return None


def _material_block(name: str, m: dict) -> str:
    def pair(key, label):
        if m.get(key) is None:
            return f"   {label}_id = -1,\n"
        f, i = m[key]
        s = f"   {label}_file = 'tables/{f}',\n"
        return s + (f"   {label}_id = {i},\n" if i is not None else "")
    return ("&material\n"
            f"   name = '{name}',\n   zi = {m['zi']},\n   ai = {m['ai']},\n"
            + pair("eeos", "eeos") + pair("ieos", "ieos") + pair("z", "z")
            + pair("planck", "planck") + pair("ross", "ross") + pair("eps", "eps") + "/\n")


def table_files(design: dict) -> list[str]:
    layers = ablator_layers(design)
    g = group_set(layers)
    out = set()
    for name in ["DT"] + [m for m, _ in layers]:
        for key in ("eeos", "ieos", "z", "planck", "ross", "eps"):
            if MATERIALS[g][name].get(key):
                out.add(MATERIALS[g][name][key][0])
    return sorted(out)


def zoning(design: dict, fid: dict) -> dict:
    """Cell counts: DT uniform, ablator cells no thicker than fid['ablator_cell_um']."""
    layers = ablator_layers(design)
    n_abl = [max(1, math.ceil(th / fid["ablator_cell_um"] - 1e-9)) for _, th in layers]
    if fid.get("max_ablator_cells"):  # search fidelities only: cap cost of thick ablators (scoring has no cap)
        total = sum(n_abl)
        if total > fid["max_ablator_cells"]:
            n_abl = [max(4, round(n * fid["max_ablator_cells"] / total)) for n in n_abl]
    n_total = fid["n_dt"] + sum(n_abl)
    nreduce = max(1, math.ceil(n_total / fid["max_saved_values"]))
    return {"n_dt": fid["n_dt"], "n_abl": n_abl, "n_total": n_total, "nreduce": nreduce}


def write_input(design: dict, pulse: dict, rules: dict, fid: dict) -> tuple[str, dict]:
    """Return (fort.12 text, info). All fixed settings come from rules.json."""
    lam = str(int(design["wavelength_nm"]))
    layers = ablator_layers(design)
    g = group_set(layers)
    if g is None:
        raise ValueError(f"materials {[m for m, _ in layers]} mix incompatible opacity group structures")
    z = zoning(design, fid)
    r_dt_cm = float(design["r_fuel_um"]) * 1e-4
    R0 = r_dt_cm + sum(th for _, th in layers) * 1e-4
    fx, beam = rules["fixed_parameters"], rules["beam"]
    txt = [f"! Generated by fusion/multi_io.py  design={design.get('id', '')}\n",
           "&parameters\n",
           f"   igeo = {fx['igeo']},\n   xmin = 0.,\n   texit = {rules['texit_ns']}e-9,\n   nfuel = {z['n_dt']},\n",
           f"   iright = {fx['iright']},\n   ileft = {fx['ileft']},\n",
           "   alphal = 0.,\n   alphar = 0.,\n   betal = 0.,\n   betar = 0.,\n   itype = 2,\n   tau = 0.,\n   trad = 0.,\n",
           f"   iradia = {fx['iradia']},\n   ihydro = 1,\n   iheation = 1,\n   model = {fx['model']},\n",
           "   fheat = 8.0,\n   fei = 2.0,\n   flaser = 26.0,\n",
           f"   zmin = {fx['zmin']},\n   flf = {fx['flf']},\n   inegpre = 1,\n",
           "   nsplit = 5,\n   dtmin = 1e-18,\n   dtmax = 100e-12,\n   dtinit = 1e-12,\n   dtrvar = 0.1,\n",
           "   dttevar = 1.e12,\n   dttivar = 1.e12,\n   dtbreak = 2.,\n   dtfactor = 2.,\n   nexit = 100000000,\n",
           "   iwctrl = 1,\n",
           "   dt_aout = 1000000.,\n   ns_aout = 1000000000,\n",
           f"   dt_bout = {fid['dt_bout_ns']}e-9,\n   ns_bout = 1000000000,\n",
           f"   irad_left = 1,\n   irad_right = {z['n_total'] + 1},\n   nreduce = {z['nreduce']},\n/\n"]
    # layers from the centre outwards: solid DT, then ablators
    txt.append(f"&layer\n   nc = {z['n_dt']},\n   thick = {r_dt_cm:.6e},\n   r0 = {rules['dt_density']},\n"
               "   te0 = 0.00001,\n   ti0 = 0.00001,\n   zonpar = 1.0,\n   material = 'DT',\n/\n")
    for (m, th), nc in zip(layers, z["n_abl"]):
        txt.append(f"&layer\n   nc = {nc},\n   thick = {th * 1e-4:.6e},\n   r0 = {MATERIALS[g][m]['rho']},\n"
                   f"   te0 = 0.00001,\n   ti0 = 0.00001,\n   zonpar = 1.0,\n   material = '{m}',\n/\n")
    for name in dict.fromkeys(["DT"] + [m for m, _ in layers]):
        txt.append(_material_block(name, MATERIALS[g][name]))
    txt.append("&pulse_3d\n   pimax = 1e19,\n   pitime = 1e-9,\n"
               f"   wl = {rules['lasers'][lam]['wl_cm']},\n   itype = 4,\n   nr = {beam['nr']},\n"
               f"   rmax = {beam['rmax_over_R0'] * R0:.6e},\n   fwhm = {beam['fwhm_over_R0'] * R0:.6e},\n"
               f"   bexp = {beam['bexp']},\n/\n")
    t, p = pulse["t_ns"], pulse["p_TW"]
    txt.append(f"&pulse_shape\n   ntab = {len(t)},\n   mtab = 1,\n   expo = 1,\n"
               f"   ttab = {_wrap(t)},\n   ptab = {_wrap(p)},\n/\n")
    text = "".join(txt)
    too_long = [ln for ln in text.splitlines() if len(ln) > 80]
    if too_long:  # MULTI's namelistblock reads 80-character lines and silently drops the rest
        raise ValueError(f"input line longer than 80 characters: {too_long[0]!r}")
    info = {**z, "group_set": g, "R0_cm": R0, "r_dt_cm": r_dt_cm, "layers": layers,
            "m_dt_g": 4.0 / 3.0 * math.pi * r_dt_cm ** 3 * rules["dt_density"]}
    return text, info


def _wrap(vals, per_line=5) -> str:
    """Namelist list split over several short lines (MULTI truncates input lines at 80 characters)."""
    chunks = [", ".join(f"{x:g}" for x in vals[i:i + per_line]) for i in range(0, len(vals), per_line)]
    return ",\n          ".join(chunks)


_FIX = re.compile(r"(\d)([+-]\d{3})$")  # Fortran drops the 'E' for 3-digit exponents: 0.12345-100


def _floats(tokens) -> np.ndarray:
    try:
        return np.asarray(tokens, dtype=np.float64)
    except ValueError:
        return np.asarray([float(_FIX.sub(r"\1E\2", s)) for s in tokens], dtype=np.float64)


def read_fort10(path, keep=("X", "R", "TE", "V")) -> dict:
    """Parse fort.10. Returns {"static": {name: array}, "scalars": {name: array[Nt]}, "vectors": {name: array[Nt, m]}}."""
    with open(path, "r", encoding="ascii", errors="replace") as fh:
        tok = fh.read().split()
    pos = 0

    def section():
        nonlocal pos
        n = int(tok[pos]); pos += 1
        labels = tok[pos:pos + n]; pos += n
        pos += n  # indices
        return n, labels

    n1, lab1 = section()
    v1 = _floats(tok[pos:pos + n1]); pos += n1
    static = _group(lab1, v1)
    n2, lab2 = section()
    body = tok[pos:]
    nt = len(body) // n2
    vals = _floats(body[:nt * n2]).reshape(nt, n2)
    spans = _spans(lab2)
    scalars = {k: vals[:, a] for k, (a, b) in spans.items() if b - a == 1}
    vectors = {k: vals[:, a:b] for k, (a, b) in spans.items() if b - a > 1 and k in keep}
    return {"static": static, "scalars": scalars, "vectors": vectors, "frames": nt,
            "truncated": len(body) % n2 != 0}


def _spans(labels):
    out, start = {}, 0
    for i in range(1, len(labels) + 1):
        if i == len(labels) or labels[i] != labels[start]:
            out[labels[start]] = (start, i)
            start = i
    return out


def _group(labels, values):
    return {k: values[a:b] for k, (a, b) in _spans(labels).items()}
