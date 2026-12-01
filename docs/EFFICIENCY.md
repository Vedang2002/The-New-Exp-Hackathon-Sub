# Which wavelength is most efficient, and does more energy pay off?

**Short answer: 351 nm is the most efficient, by a wide margin. The extra energy available at longer wavelengths does not pay off.** At 1053 nm, twice the energy gives about half the compression of 351 nm.

## Our best designs (MULTI-IFE, all rules met)

| Laser | Energy | Best ρR (g/cm²) | ρR per MJ delivered | Light absorbed | ρR per MJ absorbed | Peak implosion speed |
|---|---|---|---|---|---|---|
| **351 nm** | 1.0 MJ | **1.30** | **1.30** | 52% | **2.4** | 114 km/s |
| 527 nm | 1.5 MJ | 1.04 | 0.69 | 63% | 1.1 | 89 km/s |
| 1053 nm | 2.0 MJ | 0.69 | 0.35 | 36% | 0.9 | 61 km/s |

*(ρR: final designs re-run on the organisers' scoring zoning with the standard build, see each `submission/<λ>nm/report.json`. Absorption, implosion speed and ρR per absorbed MJ: from the search runs of the same design families.)*

## Why

1. **Light is absorbed closer to the fuel.** The critical density scales as 1/λ²: 9×10²¹ cm⁻³ at 351 nm versus 1×10²¹ cm⁻³ at 1053 nm. UV light penetrates to denser plasma and deposits its energy nearer the ablation front, so less heat leaks away into the expanding corona.
2. **More pressure per watt.** Ablation pressure scales roughly as (I/λ)^(2/3), about 2× higher at 351 nm than at 1053 nm for the same intensity.
3. **Absorption alone doesn't explain it.** Even per MJ actually *absorbed*, 351 nm compresses 2.6× better than 1053 nm. The rocket effect is more efficient, as the faster implosion (114 vs 61 km/s) shows.
4. **Frequency conversion is worth paying for.** 351 nm gets only 50% of the 1053 nm energy, but its 2.6× better use of each absorbed joule more than makes up for that.

## Caveat (makes the conclusion stronger)

MULTI models absorption by inverse bremsstrahlung only: no laser-plasma instabilities and no hot electrons. These grow with I·λ². In our best designs, I·λ² is about 7×10¹⁴ W µm²/cm² at 351 nm, 8×10¹⁴ at 527 nm and **4×10¹⁵ at 1053 nm**, five times higher, well above instability thresholds. Real infrared shots would lose light to scattering and pre-heat the fuel with fast electrons. **So the true gap between 351 nm and 1053 nm is larger than these simulations show.** All our absolute numbers are optimistic for the same reason, but the ranking is robust.

With a matched intensity cap (≤ 3×10¹⁵ W/cm²), 351 nm still gives the most compression per MJ: 0.88, against 0.67 for 527 nm and 0.29 for 1053 nm.

## How we found it

About 1,500 MULTI-IFE simulations, chosen by Bayesian optimisation and physicist hypotheses: 3-step pulse → Kidder-type ramp → thin tungsten pusher layer. Every number is in `runs/fusion.db`, and the decisions are in `docs/DECISIONS.md`.
