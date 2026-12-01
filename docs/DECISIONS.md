# Decisions (newest on top, append-only)

Format: `HH:MM — DECIDED / NOT DOING / ASSUMPTION — what — why — who`

15:05 — DECIDED — Submit the top-score designs (no intensity cap) — judges: "if nothing is mentioned in the PDF and it makes sense, it's fine" (asked about intensity and carbon); the brief caps power (330 TW), not intensity. The efficiency answer still states the I·λ² / laser-plasma-instability caveat — team
15:05 — NOTE — Carbon (diamond-like-carbon EOS from the distributed Carbon table, ~2.2 g/cc) is allowed per the same answer; CH (polystyrene EOS 75901/2) stays banned by the brief.

13:50 — DECIDED — Tungsten pusher layer (2-10 um, between DT and Be) gets full searches at 527 and 1053 nm — probes gave +7% at both (527: 0.684 -> 0.732 at 10 um; 1053: 0.489 -> 0.522), score still rising with thickness — agent + Claude
13:50 — NOT DOING — Aluminium ablator — worse at every wavelength (351: 0.58 vs 0.88, 527: 0.48 vs 0.68, 1053: 0.46 vs 0.49) although it absorbs more light; Be stays — probe runs al351/al527/al1053
13:48 — DECIDED — Coarse search numbers are conservative — best 351 nm design scores 0.858 coarse, 0.884 at the organisers' exact zoning with the standard build (993.8 kJ reported, valid) — scoring re-run
13:48 — NOTE — MULTI also prints a line-integral rhoR (∫rho dr): 0.603 for that same design vs 0.884 with the brief's 3M/(4 pi R^2). Never compare the two.
13:45 — FINDING — Ramp + thin tungsten at 351 nm: 3 um 0.874, 10 um 0.862, 20 um 0.705, 30 um 0.597. More W absorbs more light (56% -> 75%) but the heavier pusher peaks later and compresses less: thin layer is the sweet spot — seeds rp351
13:40 — FINDING — Hypothesis "ramp also wins at 527/1053" (physicist agent, ~58 runs): FALSE. Ramp best at 351 (0.88) but 3-step better at 527 (0.68 vs 0.58) and 1053 (0.49 vs 0.39) — agent runs h527_*/h1053_*, ramp527, ramp1053
13:37 — FIX — Worker crashes were Windows commit-memory exhaustion (OpenBLAS reserving buffers for 16 threads in each of ~50 processes, 39.6 GB). One BLAS thread per process (fusion/__init__.py): 1.4 GB.
13:30 — FIX — "database is locked" crashes: campaign DB writes now retry; busy timeout 120 s.
13:20 — FINDING — Search hits hard limits: best designs sit at the 330 TW cap and end at ~15 ns. Gains must come from physics (absorption, adiabat), not more search.
12:55 — FINDING — Optimiser (not us) found: fuel radius ~0.7-0.95 mm at all wavelengths; thick Be shell acts as a pusher; strong first step beats a gentle one (contradicted our literature-based guess); compression peaks after the laser turns off (coasting).
12:50 — FIX — MULTI reads only 80 characters per input line (namelistblock): long pulse tables were silently truncated -> pulse tables now wrapped and checked. No 3-step run was affected (reported vs designed energy matched in all 95 runs).
12:50 — FIX — MULTI integrates laser energy as power*dt and overshoots on steep ramps (+0.4%): search tolerates <1%, submit.py trims the pulse until MULTI's own reported energy is under budget.
12:45 — DECIDED — Added Kidder-type continuous ramp pulse family (Kidder 1974; Shiroto 2026) after diagnosing that the 3-step pulse drives a strong converging shock that heats the core to ~1.3 keV at 3 g/cc and stalls compression.
12:40 — DECIDED — Peak power is a design knob; main-step duration derived from the energy budget — 1-2 MJ under 330 TW needs >= 3-6 ns at peak, so most 3-step designs from the paper's shape were illegal.
12:30 — DECIDED — Search at coarse zoning (100 DT cells, ablator <= 0.5 um, ~15-60 s/run); verify finalists at scoring zoning (400 DT, <= 0.15 um, standard build).
12:25 — FIX — Windows Smart App Control blocked the self-compiled MULTI binary; turned off by the user (Defender stays on).
12:20 — DECIDED — MULTI-IFE m150304 from the CPC/Mendeley release (doi 10.17632/cnrvy8czt7.1), built with gfortran 16 (standard build for scoring, -O2 for search); verified against the authors' 2015DIR example output. Tungsten2015 tables from MULTI-3D.2026.2 (Zenodo 21514501), as the organisers suggested.
ASSUMPTION — DT ice density 0.25 g/cm3; deliver 99.8% of the energy budget; R0 in the beam formula = outer radius incl. ablator (matches the 2015DIR example: fwhm/R0 = 1.776).
ASSUMPTION — Carbon ablator not used: our only carbon EOS is diamond-like carbon, too close to the banned HDC.

