# Compression Cockpit · Team Hackenheimer

**Marvel Fusion challenge, The Next Experiment hackathon (1 Dec 2026)** · Vedang & Harisankar

A tool where a physicist and AI agents design laser-fusion targets together on MULTI-IFE. The physicist writes a hypothesis, an LLM agent turns it into a search, Bayesian optimisation decides which simulation is worth running next, and the results come back as charts and a short verdict.

## Submitted designs

Each file was re-run with the unmodified MULTI-IFE m150304 (standard `gfortran` build) at the scoring zoning: 400 uniform DT cells and ablator cells ≤ 0.15 µm. It was then read back by an independent rule checker.

| Laser | Input file | ρR (g/cm²) | Energy reported by MULTI | Peak power | Laser off | Target (centre → out) |
|---|---|---|---|---|---|---|
| **351 nm** | [`submission/351nm/design_351nm.input`](submission/351nm/design_351nm.input) | **1.298** | 998.6 / 1000 kJ | 330.0 TW | 14.998 ns | DT 619 µm · W 13.8 µm · Be 45.3 µm |
| **527 nm** | [`submission/527nm/design_527nm.input`](submission/527nm/design_527nm.input) | **1.042** | 1497.5 / 1500 kJ | 329.5 TW | 14.999 ns | DT 726 µm · W 21.5 µm · Be 194.4 µm |
| **1053 nm** | [`submission/1053nm/design_1053nm.input`](submission/1053nm/design_1053nm.input) | **0.693** | 1998.5 / 2000 kJ | 320.7 TW | 14.995 ns | DT 663 µm · W 13.9 µm · Be 77.0 µm |

ρR = 3·M(R)/(4πR²) with M(R) ≥ 50% of the DT mass, maximised over R and time (to 100 ns).

Each folder holds:
- the input file
- `tables/` with the tables it references (paths are relative: `tables/...`)
- `design.json`, the design parameters
- `report.json`, the verification result

**Tables:** DT, DT20keV and Be20keV are from the MULTI-IFE distribution. Tungsten2015 is from the MULTI material library in MULTI-3D.2026.2 (Zenodo record 21514501), as the organisers suggested.

## Which wavelength is most efficient?

**351 nm, by far.** It gives 1.30 ρR per MJ, against 0.69 at 527 nm and 0.35 at 1053 nm. Infrared gets twice the energy and still reaches about half the compression, so the extra energy at longer wavelength does not pay off.

UV light is absorbed at higher density (critical density ∝ 1/λ²), closer to the ablation front, so it drives more ablation pressure per watt. MULTI also leaves out laser–plasma instabilities, which grow with I·λ²; that's 5× higher in our 1053 nm design, so a real infrared shot would do even worse.

Full answer: [`docs/EFFICIENCY.md`](docs/EFFICIENCY.md).

## What we tried (about 2,000 simulations, all in [`results/all_simulations.csv`](results/all_simulations.csv))

| Idea | Result |
|---|---|
| 3-step pulse (after Shiroto 2026, solid-sphere implosions) | good start, plateaued near 0.75 at 351 nm |
| Very gentle first step | worse: a strong first push won |
| Smooth Kidder-type ramp, P = p₀/(1−(t/t_c)²)^β | best pulse at 351 nm (0.76 → 0.89) |
| Ramp at 527 / 1053 nm | worse: 1.5–2 MJ under 330 TW leaves no time for a slow ramp |
| **Thin tungsten pusher between DT and Be** | **biggest gain** (+7% to +40%). 3–20 µm is good; 30 µm is too heavy |
| Aluminium instead of beryllium | worse at every wavelength |
| Doped Be, Be/W/Be sandwich, double tungsten | all worse than the simple DT/W/Be stack |

What drives ρR, from a random-forest model of about 650 runs ([`results/importance.json`](results/importance.json)):
- **351 nm:** the ramp timescale (75% of the variation)
- **527 nm:** fuel radius (41%) and tungsten thickness (23%)

Every decision, with reasons and times: [`docs/DECISIONS.md`](docs/DECISIONS.md).

## How it works

- `fusion/`, the search engine:
  - MULTI input writer, `fort.10` reader and the brief's ρR formula
  - rule checker
  - pulse families
  - Bayesian optimisation: Gaussian process, log expected improvement, trust region, a model of which designs are legal, parallel workers
  - verification and export: `submit.py`, `finalists.py`, `check_file.py`
- `app/`, the cockpit:
  - FastAPI app with the "Compression cockpit" page (`/cockpit`)
  - the physicist agent role (`app/agents/physicist.md`) and its tools (`app/fusion_tools.py`)
  - large searches wait for a human approval

## Reproduce / verify

```bash
gfortran m150304.f95 -o multi_std.exe       # MULTI-IFE from the CPC/Mendeley release (doi 10.17632/cnrvy8czt7.1)
export MULTI_HOME=/path/to/multi-ife         # expects bin/multi_std.exe, standalone/tables/, tables_extra/
pip install -r requirements.txt
python -m fusion.submit --check submission/351nm/design_351nm.input     # every rule in the brief
python -m fusion.check_file submission/351nm/design_351nm.input --wavelength 351   # re-run + score
python -m uvicorn app.main:app --port 8000   # cockpit at http://localhost:8000/cockpit
```

## Future scope

- **Gold pusher + carbon ablator.** A teammate's separate CMA-ES search found gold inner layer + carbon ablator designs about **5% better on average** than ours: 1.32 vs 1.30 at 351 nm, 1.10 vs 1.04 at 527 nm, 0.71 vs 0.69 at 1053 nm. We **did not submit them**, because of two open concerns:
  - the MULTI gold table (CPC88) has no ionisation table
  - the carbon EOS is the diamond-like-carbon table at 2.7 g/cc, close to the excluded HDC

  With a proper gold ionisation table this is the next thing to verify.
- **More design options:** pulses with pauses and pickets, more layers, 2D runs for symmetry.
- **More compute:** today one laptop ran 16 simulations at once. The same queue on a cluster runs thousands. Coarse-to-exact zoning already cuts cost 5–7×.
- **More autonomy:** a neural-net stand-in for MULTI once there are thousands of runs, with the agent proposing campaigns and humans approving the expensive ones.

## Notes and credits

- MULTI-IFE: R. Ramis and J. Meyer-ter-Vehn, *Comput. Phys. Commun.* 203 (2016). Tables © their authors, redistributed unmodified under the MULTI licence (non-commercial, copyright retained).
- Two MULTI behaviours we found and handle:
  - it reads only 80 characters per input line, so long pulse tables are wrapped
  - it integrates laser energy as power × dt, which overshoots on steep ramps, so the exporter trims the pulse until MULTI's own reported energy is under budget
