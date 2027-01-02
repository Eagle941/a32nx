# A32NX load calculator

Calculate passenger, cargo, and fuel LVars from **ZFW (kg), GW (kg), and GWCG (% MAC)**,
with an optional **ZFWCG (% MAC)** constraint.
Requires Python 3.8 or newer; no packages, installation, or simulator connection are required.

Run from the repository root:

```sh
python tools/a32nx-load-calculator/calculate.py --zfw 50000 --gw 56000 --zfwcg 30 --gwcg 30.5
python tools/a32nx-load-calculator/calculate.py --zfw 50000 --gw 56000 --zfwcg 30 --gwcg 30.5 --json
```

Omit `--zfwcg` to derive it from GWCG and the fuel load:

```sh
python tools/a32nx-load-calculator/calculate.py --zfw 50000 --gw 56000 --gwcg 30.5 --json
```

Here `30` means **30% MAC**, not `0.30`. Inputs remain in kg regardless of the EFB's display units.
Optional `--pax-weight` and `--bag-weight` change the defaults of 84 kg per passenger and 20 kg
of baggage per passenger. Cargo output **already includes baggage**: do not add it again.

For this example, the calculator selects 72 passengers, 1,452 kg of cargo including bags,
and exactly **6,000 kg of fuel**, giving GW 56,000 kg. Both AUX tanks are full, the
remaining fuel is split equally between the MAIN tanks, and CENTER is empty.
The resulting GWCG is approximately **30.50406704% MAC**.

`--gw` is required. The Python signature is
`calculate(zfw, gwcg, gw, zfwcg=None, pax_weight=84.0, bag_weight=20.0)`.
GW remains mandatory and can be passed positionally or by keyword:

```python
from calculate import WeightBalance, calculate, verify_targets, format_output, render_text, render_json

result: WeightBalance = calculate(50000, 30.5, 56000)  # Derive ZFWCG
result = calculate(50000, 30.5, 56000, zfwcg=30)  # Constrain ZFWCG explicitly

left_aux_gallons = result.fuel_left_aux
pax_a_mask = result.pax_a
achieved, errors = verify_targets(result)  # Explicit verification directly from WeightBalance
report = format_output(result)  # Dictionary with targets, requested/achieved values and errors
print(render_text(result))     # Human-readable output, including signed deltas
print(render_json(result))     # JSON with full numeric precision
```

`calculate()` returns an immutable `WeightBalance` instance without calling `verify_targets()`
or rendering a report. Input and solver constraints still apply. Call `verify_targets(result)`
explicitly to recompute and check the load; it returns `(achieved, errors)` dictionaries.
The report formatter also calls it, so CLI output remains verified.
Its `pax_a` through `pax_d` fields are integer seat masks; passenger/bag weights
and `cargo_*` fields are in kg, and `fuel_*` fields are in US gallons. It also retains
`requested_zfw`, `requested_gw`, `requested_gwcg`, `requested_zfwcg`, and `preferred_passengers`
for reporting. Output construction is handled separately by `format_output()`, `render_text()`,
and `render_json()`. Existing dictionary consumers should use `format_output(calculate(...))`;
the CLI text and JSON structures remain the same.

The solvers also return immutable dataclasses:

- `solve_payload(...)` returns `PayloadSolution` with `passenger_counts` (an A/B/C/D tuple),
  `cargo_weights` (a kg tuple in forward baggage, aft container, aft baggage, aft bulk order),
  and `preferred_passengers`. Passenger counts are converted to seat masks by `calculate()`.
- `solve_fuel(...)` returns `FuelLoad` with `left_aux`, `right_aux`, `left_main`, `right_main`,
  and `center`, all in US gallons.

The positional argument order has changed: update earlier calls using
`calculate(zfw, zfwcg, gwcg, gw)` to the signature above. Calls using named arguments remain compatible.
Omitting `zfwcg` or passing `None` derives the required payload CG by subtracting the fuel
moment from the requested gross-weight moment. If that payload CG is unreachable, the
calculation fails. When omitted, `requested.zfwcg_percent_mac` and `errors.zfwcg_percent_mac`
are JSON `null`; `achieved.zfwcg_percent_mac` reports the calculated value.

JSON includes `requested.gw_kg`, `achieved.gw_kg`, and `errors.gw_kg`. The earlier
`fuel_solutions` list has been removed: fuel quantity is now fixed by `GW - ZFW`.

## How solutions are selected

GW and ZFW fix fuel mass. The strict fuel-filling order then fixes the fuel moment, so
ZFWCG also determines GWCG. When ZFWCG is supplied, all four inputs must be consistent;
otherwise it is derived from the other three. The calculator does not
redistribute fuel or alter your weights to compensate. Passenger/cargo placement may still
have multiple solutions. This calculator uses these policies:

1. Prefer the A320 EFB's rounded passenger count, capped at 174. Try other counts in order
   of distance from that preference, using the lower count first for ties. Each passenger
   must fit their configured weight plus baggage allowance within the requested payload.
2. Enumerate integer passenger counts across the four cabin sections, respecting their
   capacities. Among feasible distributions at the selected count, minimize the sum of
   squared deviations from the EFB's distribution. Ties use ascending A/B/C/D counts.
3. Solve remaining cargo mass and moment exactly. For that cargo mass, find the forwardmost
   and aftmost capacity-compliant distributions, then interpolate between them to achieve
   the required moment. Cargo weights may be fractional kilograms.
4. Set fuel mass to `GW - ZFW` and fill tanks in strict order, with equal left/right loads:
   **AUX first** (228 US gal each), **MAIN next** (1,816 US gal each), and **CENTER last**
   (2,179 US gal). MAIN remains empty until both AUX tanks are full; CENTER remains empty
   until all four wing tanks are full. Check that the resulting GWCG matches the request
   within 0.01 percentage points MAC. Fuel volumes may be fractional US gallons.

The calculation uses longitudinal moments about the aircraft datum:

```text
CG arm (ft) = -5.383 - 13.464 * CG_percent / 100
ZFW         = 42500 + passenger mass + cargo mass
ZFW moment  = 42500 * -9.42 + passenger moment + cargo moment
GW          = ZFW + fuel mass
GW moment   = ZFW moment + fuel moment
Fuel mass   = requested GW - requested ZFW
Fuel moment = requested GW * GWCG arm - requested ZFW * ZFWCG arm
```

Passenger/cargo capacity, tank capacity, baggage allowance, ZFW 42,500–64,300 kg, and
GW between ZFW and 79,000 kg are enforced. With zero fuel, GWCG must equal ZFWCG within the
CG tolerance. An unreachable target returns exit code **2**, with an explanation and no
applicable load. Fuel-balance failures report the resulting GWCG for the specified weights
and ZFWCG. For example, requesting 30.5% with the example weights above is accepted: the
resulting 30.50406704% differs by about 0.00406704 percentage points. Text errors go to stderr. With `--json`, calculation
errors are JSON objects containing only `error`. Invalid command-line syntax uses argparse's
standard stderr error. Successful calculations return exit code **0**.

## Applying the output

The script **only prints values**. Use an existing LVar-capable interface to apply them after
the aircraft has initialized. There is no new aircraft API or background service to install.

1. Disable GSX payload and fuel synchronization. Finish or stop any existing boarding or
   refuelling operation before changing targets. Avoid importing SimBrief or editing the EFB
   load while applying the values; those actions can replace the targets.
2. Write **every** entry in `targets`, including zero values, using its `name`, `value`, and
   `unit`. Complete those writes before starting loading. The passenger and bag weight
   entries establish the weights used by the calculation.
3. Write the entries in `settings`: `L:A32NX_BOARDING_RATE = 0` and
   `L:A32NX_EFB_REFUEL_RATE_SETTING = 2`. These select instant loading and refuelling.
   EFB setting changes can overwrite them; apply them immediately before the triggers.
4. Write the `triggers` last: `L:A32NX_BOARDING_STARTED_BY_USR = 1` and
   `L:A32NX_REFUEL_STARTED_BY_USR = 1`. Allow aircraft update cycles to apply both operations.
5. Read the values below after loading and compare them with `achieved`. Use settled values:
   payload and fuel do not necessarily update in the same simulator frame.

| Readback LVar | JSON field under `achieved` | Meaning |
| --- | --- | --- |
| `L:A32NX_AIRFRAME_ZFW` | `zfw_kg` | kg |
| `L:A32NX_AIRFRAME_ZFW_CG_PERCENT_MAC` | `zfwcg_percent_mac` | % MAC |
| `L:A32NX_AIRFRAME_GW` | `gw_kg` | kg |
| `L:A32NX_AIRFRAME_GW_CG_PERCENT_MAC` | `gwcg_percent_mac` | % MAC |

`unit` is the unit argument for the LVar write. `value_unit` describes the number's physical
meaning; for example, cargo and fuel targets both use write unit `Number`, but contain kg
and US gallons respectively. `L:A32NX_FUEL_TOTAL_DESIRED` is also **gallons**, not kilograms.

The four `PAX_*_DESIRED` values are integer **seat masks**, not passenger counts. Preserve
them as full 64-bit floating-point values (all generated masks are below `2^53`) or decimal
strings through interfaces that support them; do not truncate them to 32-bit integers.
The encoder follows the EFB's current `BitFlags` mapping: seat indices 0–30 map to bits 0–30,
and seat indices 31–47 map to bits 32–48. Bit 31 is skipped. Passenger counts and moments
depend on the number of occupied seats in each section, not individual seats within a section.

### Optional fuel display synchronization

`L:A32NX_FUEL_DESIRED` is the EFB's **display input**, stored in the user's selected kg/lb
unit even though its write unit is `Number`. It is deliberately excluded from the operational
targets, because an offline script cannot know that setting. Leaving it unchanged can leave
the fuel page's requested/current display stale, although the tank targets and refuelling work.

For a consistent fuel-page display, optionally set it to the rounded requested fuel weight
in the EFB's current display unit before triggering refuelling. To mirror the EFB exactly,
compute that weight from the emitted total gallons and the live MSFS `FUEL WEIGHT PER GALLON`
value requested in `kilograms`, converting to pounds when necessary. This UI-only value
does not change the calculator's A32NX fuel-mass model.

Do not write calculated `A32NX_AIRFRAME_*` weight/CG LVars to apply a load. They are readbacks.

## Model and precision

This calculator targets this checkout's **A32NX airframe LVars** and EFB payload CG values.
It does not promise identical underlying MSFS weight/CG values. The A32NX airframe model
uses exactly 42,500 kg empty weight; the simulator configuration uses 93,697 lb (about
42,500.244292 kg). The A32NX fuel model also uses a fixed **3.039075693483925 kg/US gallon**,
which may differ from the live MSFS fuel-density value.

`verify_targets()` independently recomputes mass and moments directly from `WeightBalance`,
without LVar serialization. It runs when explicitly called or when formatting a report,
not inside `calculate()`. Maximum accepted absolute calculation error is **100 kg** in either weight and **0.01
percentage points MAC** in either CG, including the tolerance boundaries. Capacity limits and
the strict tank-fill order still apply. Use **`--json` for values to write**: it retains full
numeric precision. The text table and summaries round values for display and can lose enough
precision to miss the requested weight/CG tolerances. These are offline calculation tolerances,
not a claim of simulator measurement accuracy.

CG targets describe the loading instant. Fuel consumption or transfers can change GWCG
afterward. The output is a capacity-constrained load calculation, not a mission fuel plan
or full operational-envelope check.

The copied aircraft constants and behaviors are sourced from:

- [A320 airframe](../../fbw-a32nx/src/wasm/systems/a320_systems/src/airframe/mod.rs): empty mass/arm and MAC geometry.
- [A320 payload](../../fbw-a32nx/src/wasm/systems/a320_systems/src/payload/mod.rs): cabin/cargo arms and capacities.
- [A320 fuel](../../fbw-a32nx/src/wasm/systems/a320_systems/src/fuel/mod.rs) and [shared fuel model](../../fbw-common/src/wasm/systems/systems/src/fuel/mod.rs): tank arms, capacities, and density.
- [Airframe configuration](../../fbw-a32nx/src/base/flybywire-aircraft-a320-neo/config/a32nx/a320-251n/airframe.json5): maximum weights.
- [A320 EFB payload](../../fbw-common/src/systems/instruments/src/EFB/Ground/Pages/Payload/NarrowBody/A320Payload.tsx), [fuel page](../../fbw-common/src/systems/instruments/src/EFB/Ground/Pages/Fuel/A320_251N/A320Fuel.tsx), and [seat flags](../../fbw-common/src/systems/shared/src/bitFlags.ts): loading preferences and encoding.
- [Refuelling implementation](../../fbw-a32nx/src/systems/instruments/src/MCDU/legacy/A32NX_Core/A32NX_Refuel.ts): fuel targets, units, and instant-loading setting.

## Tests

From the repository root:

```sh
python -B -m unittest discover -s tools/a32nx-load-calculator -p "test_*.py" -v
```

Tests independently reconstruct both weights and CGs from serialized output, cover strict
tank-fill order, both sides of tank boundaries, invalid and unreachable targets, and verify passenger
encoding and loading constraints. Reference values and fixtures are embedded in the test file;
tests do not read aircraft source/configuration files. The source links above are documentation
only, not runtime or test dependencies.

The tests can also run outside the repository with only `calculate.py` and `test_calculate.py`
in a directory:

```sh
python -B -m unittest discover -s . -p "test_*.py" -v
```
