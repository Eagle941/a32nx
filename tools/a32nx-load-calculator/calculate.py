#!/usr/bin/env python3
# Copyright (c) 2026 FlyByWire Simulations
# SPDX-License-Identifier: GPL-3.0
"""Offline A32NX loading calculator. Python 3.8+, standard library only."""

import argparse
import json
import math
import sys
from dataclasses import dataclass
from typing import Optional, Tuple

# Model sources and the distinction from MSFS's own values are in README.md.
EMPTY_KG = 42500.0
EMPTY_ARM_FT = -9.42
LEMAC_FT = -5.383
MAC_FT = 13.464
MAX_ZFW_KG = 64300.0
MAX_GW_KG = 79000.0
KG_PER_GALLON = 3.039075693483925
MASS_TOLERANCE_KG = 100.0
CG_TOLERANCE_PERCENT = 0.01
EPS = 1e-7
MOMENT_EPS = 1e-6


@dataclass(frozen=True)
class PayloadSolution:
    """Passenger counts in A/B/C/D order and cargo kg in CARGO station order."""
    passenger_counts: Tuple[int, int, int, int]
    cargo_weights: Tuple[float, float, float, float]
    preferred_passengers: int


@dataclass(frozen=True)
class FuelLoad:
    """Fuel volume in US gallons for each tank."""
    left_aux: float
    right_aux: float
    left_main: float
    right_main: float
    center: float


@dataclass(frozen=True)
class WeightBalance:
    """Calculated LVar values: weights in kg, PAX seat masks, fuel in US gallons."""
    pax_weight: float
    bag_weight: float
    pax_a: int
    pax_b: int
    pax_c: int
    pax_d: int
    cargo_fwd_baggage_container: float
    cargo_aft_container: float
    cargo_aft_baggage: float
    cargo_aft_bulk_loose: float
    fuel_left_aux: float
    fuel_right_aux: float
    fuel_left_main: float
    fuel_right_main: float
    fuel_center: float
    requested_zfw: float
    requested_gw: float
    requested_gwcg: float
    requested_zfwcg: Optional[float]
    preferred_passengers: int

@dataclass(frozen=True)
class Station:
    name: str
    arm: float
    capacity: float


PAX = (
    Station("A", 20.5, 36),
    Station("B", 1.5, 42),
    Station("C", -16.6, 48),
    Station("D", -35.6, 48),
)
CARGO = (
    Station("FWD_BAGGAGE_CONTAINER", 17.3, 3402),
    Station("AFT_CONTAINER", -24.1, 2426),
    Station("AFT_BAGGAGE", -34.1, 2110),
    Station("AFT_BULK_LOOSE", -42.4, 1497),
)
# Fuel capacity is in US gallons. Arms and the fixed density match A320Fuel.
FUEL = (
    Station("LEFT_AUX", -16.9, 228),
    Station("RIGHT_AUX", -16.9, 228),
    Station("LEFT_MAIN", -8.0, 1816),
    Station("RIGHT_MAIN", -8.0, 1816),
    Station("CENTER", -4.5, 2179),
)
MAX_PAX = int(sum(s.capacity for s in PAX))
MAX_CARGO_KG = sum(s.capacity for s in CARGO)
MAX_FUEL_GALLONS = sum(s.capacity for s in FUEL)


class CalculationError(ValueError):
    """Inputs cannot be satisfied by the selected aircraft/loading model."""


def exceeds_tolerance(error, tolerance):
    """Include the tolerance boundary despite floating-point subtraction roundoff."""
    return abs(error) > tolerance and not math.isclose(abs(error), tolerance, rel_tol=1e-12, abs_tol=1e-12)


def cg_to_arm(cg):
    return LEMAC_FT - MAC_FT * cg / 100.0


def arm_to_cg(arm):
    return -100.0 * (arm - LEMAC_FT) / MAC_FT


def seat_mask(count):
    """Match EFB BitFlags' 31-bit words, serialized with a 32-bit stride."""
    return sum(1 << (seat + seat // 31) for seat in range(count))


def moment(loads, stations):
    return math.fsum(load * station.arm for load, station in zip(loads, stations))


def extreme_load(total, stations, forward):
    """A bounded loading with the smallest/largest possible longitudinal moment."""
    loads = [0.0] * len(stations)
    for i in sorted(range(len(stations)), key=lambda i: stations[i].arm, reverse=forward):
        loads[i] = min(total, stations[i].capacity)
        total -= loads[i]
    return loads


def efb_passengers(total):
    """The A320 EFB's rounded-up capacity proportions, with the remainder in A."""
    loads = [0.0] * len(PAX)
    remaining = total
    for i in range(len(PAX) - 1, 0, -1):
        # Integer arithmetic avoids binary rounding at whole-seat boundaries.
        percent = (PAX[i].capacity * 100 + MAX_PAX - 1) // MAX_PAX
        loads[i] = min(total * percent // 100, PAX[i].capacity)
        remaining -= loads[i]
    loads[0] = remaining
    return loads


def solve_payload(zfw, zfwcg, pax_weight, bag_weight) -> PayloadSolution:
    payload = zfw - EMPTY_KG
    target_moment = zfw * cg_to_arm(zfwcg) - EMPTY_KG * EMPTY_ARM_FT
    combined_weight = pax_weight + bag_weight
    preferred = (MAX_PAX if payload >= MAX_PAX * combined_weight
                 else math.floor(payload / combined_weight + 0.5))
    reachable = []

    for total in sorted(range(MAX_PAX + 1), key=lambda n: (abs(n - preferred), n)):
        cargo_mass = payload - total * pax_weight
        if (cargo_mass < -EPS or cargo_mass > MAX_CARGO_KG + EPS
                or cargo_mass + EPS < total * bag_weight):
            continue
        cargo_mass = max(0.0, min(MAX_CARGO_KG, cargo_mass))
        aft_cargo = extreme_load(cargo_mass, CARGO, False)
        fwd_cargo = extreme_load(cargo_mass, CARGO, True)
        min_cargo_moment = moment(aft_cargo, CARGO)
        max_cargo_moment = moment(fwd_cargo, CARGO)
        min_moment = pax_weight * moment(extreme_load(total, PAX, False), PAX) + min_cargo_moment
        max_moment = pax_weight * moment(extreme_load(total, PAX, True), PAX) + max_cargo_moment
        reachable.extend((min_moment, max_moment))
        if not min_moment - MOMENT_EPS <= target_moment <= max_moment + MOMENT_EPS:
            continue

        desired = efb_passengers(total)
        best = None
        # The fourth count is determined, so this is at most 37 * 43 * 49 candidates.
        for a in range(max(0, total - 138), min(36, total) + 1):
            for b in range(max(0, total - a - 96), min(42, total - a) + 1):
                for c in range(max(0, total - a - b - 48), min(48, total - a - b) + 1):
                    counts = (a, b, c, total - a - b - c)
                    cargo_moment = target_moment - pax_weight * moment(counts, PAX)
                    if not min_cargo_moment - MOMENT_EPS <= cargo_moment <= max_cargo_moment + MOMENT_EPS:
                        continue
                    score = sum((n - ideal) ** 2 for n, ideal in zip(counts, desired))
                    key = (score, counts)
                    if best is None or key < best[0]:
                        best = (key, cargo_moment)
        if best is None:
            continue

        span = max_cargo_moment - min_cargo_moment
        fraction = 0.0 if span <= MOMENT_EPS else (best[1] - min_cargo_moment) / span
        fraction = max(0.0, min(1.0, fraction))
        cargo = [aft + fraction * (fwd - aft) for aft, fwd in zip(aft_cargo, fwd_cargo)]
        return PayloadSolution(passenger_counts=best[0][1], cargo_weights=tuple(cargo),
                               preferred_passengers=preferred)

    if reachable:
        cg_bounds = sorted(arm_to_cg((EMPTY_KG * EMPTY_ARM_FT + m) / zfw)
                           for m in (min(reachable), max(reachable)))
        bounds = " Overall ZFWCG bounds are {:.6f} to {:.6f}% MAC; integer seating may leave gaps.".format(*cg_bounds)
    else:
        bounds = " No passenger/cargo split satisfies the capacity and baggage constraints."
    raise CalculationError("Requested ZFW/ZFWCG is unreachable." + bounds)


def fuel_distribution(fuel_kg):
    """Fill both AUX tanks, then both MAIN tanks, then CENTER, in US gallons."""
    remaining = fuel_kg / KG_PER_GALLON
    outer = min(remaining, 456.0)
    remaining -= outer
    inner = min(remaining, 3632.0)
    remaining -= inner
    return [outer / 2, outer / 2, inner / 2, inner / 2, remaining]


def solve_fuel(zfw, zfwcg, gwcg, gw) -> FuelLoad:
    """Apply strict tank filling order and reject incompatible GWCG requests."""
    fuel_kg = gw - zfw
    if fuel_kg < 0 or fuel_kg > MAX_FUEL_GALLONS * KG_PER_GALLON + EPS:
        raise CalculationError("GW - ZFW must be nonnegative and within total fuel capacity.")
    if fuel_kg == 0:
        if exceeds_tolerance(gwcg - zfwcg, CG_TOLERANCE_PERCENT):
            raise CalculationError("Requested GWCG is unreachable: zero fuel requires GWCG to equal ZFWCG.")
        return FuelLoad(left_aux=0.0, right_aux=0.0, left_main=0.0, right_main=0.0, center=0.0)

    fuel = fuel_distribution(fuel_kg)
    zfw_moment = zfw * cg_to_arm(zfwcg)
    actual_gwcg = arm_to_cg((zfw_moment + moment(fuel, FUEL) * KG_PER_GALLON) / gw)
    if exceeds_tolerance(actual_gwcg - gwcg, CG_TOLERANCE_PERCENT):
        raise CalculationError(
            f"Requested GWCG is unreachable with AUX -> MAIN -> CENTER filling at GW {gw:.8f} kg "
            f"and {fuel_kg:.8f} kg fuel. Resulting GWCG is {actual_gwcg:.8f}% MAC (requested {gwcg:.8f}).")
    return FuelLoad(left_aux=fuel[0], right_aux=fuel[1], left_main=fuel[2],
                    right_main=fuel[3], center=fuel[4])


def lvar(name, value, unit="Number", value_unit="number"):
    return {"name": "L:A32NX_" + name, "value": value, "unit": unit, "value_unit": value_unit}


def calculate(zfw, gwcg, gw, zfwcg=None, pax_weight=84.0, bag_weight=20.0) -> WeightBalance:
    """Calculate a load, deriving an omitted ZFWCG from GWCG and fuel."""
    requested_zfwcg = zfwcg
    inputs = (zfw, gwcg, gw, pax_weight, bag_weight)
    if zfwcg is not None:
        inputs += (zfwcg,)
    if not all(math.isfinite(value) for value in inputs):
        raise CalculationError("All inputs must be finite numbers.")
    if not EMPTY_KG <= zfw <= MAX_ZFW_KG:
        raise CalculationError("ZFW must be between 42500 and 64300 kg.")
    if not zfw <= gw <= MAX_GW_KG:
        raise CalculationError("GW must be at least ZFW and no greater than 79000 kg.")
    if gw - zfw > MAX_FUEL_GALLONS * KG_PER_GALLON + EPS:
        raise CalculationError("GW - ZFW exceeds total fuel tank capacity.")
    if pax_weight <= 0 or bag_weight < 0 or not math.isfinite(pax_weight + bag_weight):
        raise CalculationError("Passenger weight must be positive and bag weight nonnegative, with a finite sum.")
    if zfwcg is None:
        fuel_moment = moment(fuel_distribution(gw - zfw), FUEL) * KG_PER_GALLON
        zfwcg = arm_to_cg((gw * cg_to_arm(gwcg) - fuel_moment) / zfw)
    if not all(math.isfinite(weight * cg_to_arm(cg)) for weight, cg in ((zfw, zfwcg), (gw, gwcg))):
        raise CalculationError("CG input is outside the numeric range of the aircraft model.")

    payload = solve_payload(zfw, zfwcg, pax_weight, bag_weight)
    counts, cargo = payload.passenger_counts, payload.cargo_weights
    fuel = solve_fuel(zfw, zfwcg, gwcg, gw=gw)
    result = WeightBalance(
        pax_weight=pax_weight, bag_weight=bag_weight,
        pax_a=seat_mask(counts[0]), pax_b=seat_mask(counts[1]),
        pax_c=seat_mask(counts[2]), pax_d=seat_mask(counts[3]),
        cargo_fwd_baggage_container=cargo[0], cargo_aft_container=cargo[1],
        cargo_aft_baggage=cargo[2], cargo_aft_bulk_loose=cargo[3],
        fuel_left_aux=fuel.left_aux, fuel_right_aux=fuel.right_aux,
        fuel_left_main=fuel.left_main, fuel_right_main=fuel.right_main, fuel_center=fuel.center,
        requested_zfw=zfw, requested_gw=gw, requested_gwcg=gwcg,
        requested_zfwcg=requested_zfwcg, preferred_passengers=payload.preferred_passengers,
    )
    return result


def verify_targets(result: WeightBalance):
    """Recompute weights and CGs directly from the load and verify its requested targets."""
    zfw, gw = result.requested_zfw, result.requested_gw
    zfwcg, gwcg = result.requested_zfwcg, result.requested_gwcg
    pw, bw = result.pax_weight, result.bag_weight
    counts = []
    for station in PAX:
        mask = getattr(result, "pax_" + station.name.lower())
        if not isinstance(mask, int) or mask < 0 or mask & ~seat_mask(station.capacity):
            raise CalculationError("Internal validation failed: invalid passenger mask.")
        # Keep Python 3.8 compatibility; int.bit_count() requires Python 3.10.
        counts.append(bin(mask).count("1"))
    cargo = [getattr(result, "cargo_" + s.name.lower()) for s in CARGO]
    fuel = [getattr(result, "fuel_" + s.name.lower()) for s in FUEL]
    for loads, stations in ((cargo, CARGO), (fuel, FUEL)):
        if any(not math.isfinite(v) or not 0 <= v <= s.capacity + EPS for v, s in zip(loads, stations)):
            raise CalculationError("Internal validation failed: station capacity exceeded.")
    if abs(fuel[0] - fuel[1]) > EPS or abs(fuel[2] - fuel[3]) > EPS:
        raise CalculationError("Internal validation failed: asymmetric fuel.")
    if ((fuel[2] > EPS or fuel[3] > EPS)
            and any(abs(fuel[i] - FUEL[i].capacity) > EPS for i in (0, 1))):
        raise CalculationError("Internal validation failed: MAIN fuel requires both AUX tanks full.")
    if fuel[4] > EPS and any(abs(fuel[i] - FUEL[i].capacity) > EPS for i in range(4)):
        raise CalculationError("Internal validation failed: CENTER fuel requires all wing tanks full.")
    pax_kg = sum(counts) * pw
    cargo_kg = math.fsum(cargo)
    if cargo_kg + EPS < sum(counts) * bw:
        raise CalculationError("Internal validation failed: baggage allowance not met.")
    actual_zfw = EMPTY_KG + pax_kg + cargo_kg
    actual_zfw_moment = EMPTY_KG * EMPTY_ARM_FT + pw * moment(counts, PAX) + moment(cargo, CARGO)
    fuel_kg = math.fsum(fuel) * KG_PER_GALLON
    actual_gw = actual_zfw + fuel_kg
    achieved = {
        "zfw_kg": actual_zfw,
        "zfwcg_percent_mac": arm_to_cg(actual_zfw_moment / actual_zfw),
        "gw_kg": actual_gw,
        "gwcg_percent_mac": arm_to_cg((actual_zfw_moment + moment(fuel, FUEL) * KG_PER_GALLON) / actual_gw),
        "fuel_kg": fuel_kg,
        "fuel_us_gallons": math.fsum(fuel),
        "passengers": sum(counts),
        "cargo_including_bags_kg": cargo_kg,
    }
    errors = {
        "zfw_kg": actual_zfw - zfw,
        "gw_kg": actual_gw - gw,
        "zfwcg_percent_mac": achieved["zfwcg_percent_mac"] - zfwcg if zfwcg is not None else None,
        "gwcg_percent_mac": achieved["gwcg_percent_mac"] - gwcg,
    }
    if (not all(math.isfinite(v) for v in achieved.values())
            or exceeds_tolerance(errors["zfw_kg"], MASS_TOLERANCE_KG)
            or exceeds_tolerance(errors["gw_kg"], MASS_TOLERANCE_KG)
            or (zfwcg is not None and exceeds_tolerance(errors["zfwcg_percent_mac"], CG_TOLERANCE_PERCENT))
            or exceeds_tolerance(errors["gwcg_percent_mac"], CG_TOLERANCE_PERCENT)
            or actual_gw > MAX_GW_KG + EPS):
        raise CalculationError("Computed solution failed weight/CG verification; no load was emitted.")
    return achieved, errors


def build_targets(result: WeightBalance):
    """Convert the load to exact LVar writes, without display rounding."""
    targets = [lvar("WB_PER_PAX_WEIGHT", result.pax_weight, "Kilograms", "kg"),
               lvar("WB_PER_BAG_WEIGHT", result.bag_weight, "Kilograms", "kg")]
    for prefix, stations, unit in (("PAX", PAX, "seat bitmask"),
                                   ("CARGO", CARGO, "kg"), ("FUEL", FUEL, "US gal")):
        targets.extend(lvar(prefix + "_" + s.name + "_DESIRED",
                            getattr(result, (prefix + "_" + s.name).lower()), value_unit=unit)
                       for s in stations)
    gallons = math.fsum(getattr(result, "fuel_" + s.name.lower()) for s in FUEL)
    targets.extend((lvar("FUEL_TOTAL_DESIRED", gallons, value_unit="US gal"),
                    lvar("FUEL_DESIRED_PERCENT", gallons / MAX_FUEL_GALLONS * 100, value_unit="percent")))
    return targets


def format_output(result: WeightBalance):
    """Build the report dictionary separately from the load calculation."""
    targets = build_targets(result)
    achieved, errors = verify_targets(result)
    return {
        "model": "A32NX A320-251N airframe LVars (offline model; see README)",
        "requested": {"zfw_kg": result.requested_zfw, "gw_kg": result.requested_gw,
                      "zfwcg_percent_mac": result.requested_zfwcg, "gwcg_percent_mac": result.requested_gwcg},
        "achieved": achieved,
        "errors": errors,
        "passengers_by_station": {s.name: bin(getattr(result, "pax_" + s.name.lower())).count("1") for s in PAX},
        "preferred_passengers": result.preferred_passengers,
        "targets": targets,
        "settings": [lvar("BOARDING_RATE", 0), lvar("EFB_REFUEL_RATE_SETTING", 2)],
        "triggers": [lvar("BOARDING_STARTED_BY_USR", 1, "Bool"), lvar("REFUEL_STARTED_BY_USR", 1, "Bool")],
        "application_order": [
            "Disable GSX payload/fuel synchronization; finish or stop current loading/refuelling.",
            "Write every targets entry (including zeros), then settings; wait for writes to complete.",
            "Write triggers last; allow aircraft updates to apply the targets.",
            ("Verify L:A32NX_AIRFRAME_ZFW, L:A32NX_AIRFRAME_ZFW_CG_PERCENT_MAC, "
            "L:A32NX_AIRFRAME_GW, and L:A32NX_AIRFRAME_GW_CG_PERCENT_MAC against achieved."),
        ],
    }


def render_text(result: WeightBalance) -> str:
    report = format_output(result)
    a = report["achieved"]
    r = report["requested"]
    e = report["errors"]
    lines = [report["model"],
             "ZFW:  desired {:.0f} kg | achieved {:.0f} kg (delta {:+.2f} kg)".format(
                 r["zfw_kg"], a["zfw_kg"], round(e["zfw_kg"], 2) + 0.0),
             "GW:   desired {:.0f} kg | achieved {:.0f} kg (delta {:+.2f} kg)".format(
                 r["gw_kg"], a["gw_kg"], round(e["gw_kg"], 2) + 0.0),
             "GWCG: desired {:.4f}% MAC | achieved {:.4f}% MAC (delta {:+.4f} percentage points)".format(
                 r["gwcg_percent_mac"], a["gwcg_percent_mac"], round(e["gwcg_percent_mac"], 4) + 0.0),
             "ZFWCG: {:.2f}% MAC".format(a["zfwcg_percent_mac"]),
             "Fuel: {:.0f} kg ({:.0f} US gal)".format(a["fuel_kg"], a["fuel_us_gallons"]),
             "Passengers: {} (preferred {}); A/B/C/D: {}".format(
                 a["passengers"], report["preferred_passengers"],
                 "/".join(str(v) for v in report["passengers_by_station"].values())),
             "Cargo including bags: {:.0f} kg".format(a["cargo_including_bags_kg"])]
    for group in ("targets", "settings", "triggers"):
        lines.append(f"\n{group.upper()}: LVar | value | write unit | value meaning")
        for entry in report[group]:
            # Text values are rounded for display; JSON preserves full precision.
            lines.append("{name} | {value:.0f} | {unit} | {value_unit}".format(**entry))
    return "\n".join(lines)


def render_json(result: WeightBalance) -> str:
    return json.dumps(format_output(result), indent=2, allow_nan=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zfw", type=float, required=True, help="Zero fuel weight in kg")
    parser.add_argument("--gw", type=float, required=True, help="Gross weight in kg; fuel mass is GW minus ZFW")
    parser.add_argument("--zfwcg", type=float, help="Zero fuel CG in percent MAC (default: derived from GWCG and fuel)")
    parser.add_argument("--gwcg", type=float, required=True, help="Gross weight CG in percent MAC")
    parser.add_argument("--pax-weight", type=float, default=84.0, help="Passenger weight in kg (default: 84)")
    parser.add_argument("--bag-weight", type=float, default=20.0, help="Baggage allowance per passenger in kg (default: 20)")
    parser.add_argument("--json", action="store_true", help="Print JSON, including structured errors")
    args = parser.parse_args(argv)
    try:
        result = calculate(args.zfw, args.gwcg, args.gw, zfwcg=args.zfwcg,
                           pax_weight=args.pax_weight, bag_weight=args.bag_weight)
        output = render_json(result) if args.json else render_text(result)
    except CalculationError as error:
        if args.json:
            print(json.dumps({"error": str(error)}, allow_nan=False))
        else:
            print("Error: " + str(error), file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
