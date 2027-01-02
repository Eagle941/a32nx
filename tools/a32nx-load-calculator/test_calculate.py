# Copyright (c) 2026 FlyByWire Simulations
# SPDX-License-Identifier: GPL-3.0

import json
from dataclasses import replace
import math
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import calculate as calc


def reference_cg(weight, longitudinal_moment):
    return (-5.383 - longitudinal_moment / weight) * 100 / 13.464


def fixture(counts, cargo, fuel):
    """Forward calculation from a known loading, independent of the inverse solver."""
    zfw = 42500 + sum(counts) * 84 + sum(cargo)
    z_moment = (-400350 + 84 * sum(n * x for n, x in zip(counts, (20.5, 1.5, -16.6, -35.6)))
                + sum(m * x for m, x in zip(cargo, (17.3, -24.1, -34.1, -42.4))))
    fuel_kg = sum(fuel) * 3.039075693483925
    fuel_moment = sum(m * x for m, x in zip(fuel, (-16.9, -16.9, -8, -8, -4.5))) * 3.039075693483925
    return {"zfw": zfw, "gw": zfw + fuel_kg,
            "zfwcg": reference_cg(zfw, z_moment),
            "gwcg": reference_cg(zfw + fuel_kg, z_moment + fuel_moment)}


class CalculatorTests(unittest.TestCase):
    def test_payload_solution(self):
        payload = calc.solve_payload(50000, 30, 84, 20)
        self.assertIsInstance(payload, calc.PayloadSolution)
        self.assertEqual(payload.passenger_counts, (14, 18, 20, 20))
        self.assertEqual(payload.preferred_passengers, 72)
        self.assertIsInstance(payload.cargo_weights, tuple)
        forward = fixture(payload.passenger_counts, payload.cargo_weights, (0, 0, 0, 0, 0))
        self.assertAlmostEqual(forward["zfw"], 50000)
        self.assertAlmostEqual(forward["zfwcg"], 30)

    def test_fuel_load_named_tanks(self):
        for volumes in ((0, 0, 0, 0, 0), (100, 100, 0, 0, 0),
                        (228, 228, 1000, 1000, 0), (228, 228, 1816, 1816, 1500)):
            with self.subTest(volumes=volumes):
                inputs = fixture((15, 18, 20, 20), (400, 500, 300, 300), volumes)
                fuel = calc.solve_fuel(**inputs)
                self.assertIsInstance(fuel, calc.FuelLoad)
                for field, expected in zip(("left_aux", "right_aux", "left_main", "right_main", "center"), volumes):
                    self.assertAlmostEqual(getattr(fuel, field), expected)

    def test_calculate_returns_weight_balance_without_rendering(self):
        with patch.object(calc, "format_output", side_effect=AssertionError("Unexpected formatting")), \
                patch.object(calc, "verify_targets", side_effect=AssertionError("Unexpected verification")), \
                patch.object(calc, "build_targets", side_effect=AssertionError("Unexpected LVar serialization")), \
                patch.object(calc, "render_text", side_effect=AssertionError("Unexpected text rendering")), \
                patch.object(calc, "render_json", side_effect=AssertionError("Unexpected JSON rendering")), \
                patch("builtins.print", side_effect=AssertionError("Unexpected output")):
            result = calc.calculate(50000, 30.5, 56000, zfwcg=30)
        self.assertIsInstance(result, calc.WeightBalance)
        self.assertEqual((result.pax_weight, result.bag_weight), (84, 20))
        self.assertEqual((result.pax_a, result.pax_b, result.pax_c, result.pax_d),
                         (2**14 - 1, 2**18 - 1, 2**20 - 1, 2**20 - 1))
        self.assertAlmostEqual(result.cargo_fwd_baggage_container + result.cargo_aft_container
                               + result.cargo_aft_baggage + result.cargo_aft_bulk_loose, 1452)
        self.assertEqual((result.fuel_left_aux, result.fuel_right_aux, result.fuel_center), (228, 228, 0))
        self.assertAlmostEqual((result.fuel_left_main + result.fuel_right_main + 456)
                               * 3.039075693483925, 6000)
        self.assertEqual((result.requested_zfw, result.requested_gw, result.requested_gwcg,
                          result.requested_zfwcg), (50000, 56000, 30.5, 30))
        report = calc.format_output(result)
        self.assertEqual(json.loads(calc.render_json(result)), report)
        self.assertIn("achieved 30.5041% MAC (delta +0.0041 percentage points)", calc.render_text(result))
        self.check_output(result)

    def test_verify_weight_balance_without_serialization(self):
        result = calc.calculate(50000, 30.5, 56000)
        with patch.object(calc, "build_targets", side_effect=AssertionError("Unexpected LVar serialization")):
            achieved, errors = calc.verify_targets(result)
        self.assertAlmostEqual(achieved["zfw_kg"], 50000)
        self.assertAlmostEqual(achieved["gw_kg"], 56000)
        self.assertAlmostEqual(achieved["gwcg_percent_mac"], 30.5)
        self.assertIsNone(errors["zfwcg_percent_mac"])
        with self.assertRaisesRegex(calc.CalculationError, "invalid passenger mask"):
            calc.verify_targets(replace(result, pax_a=1 << 31))

    def check_output(self, result):
        # Test the serialized values an API client receives, not internal solver state.
        if isinstance(result, calc.WeightBalance):
            result = json.loads(calc.render_json(result))
        else:
            result = json.loads(json.dumps(result, allow_nan=False))
        values = {v["name"]: v["value"] for v in result["targets"]}
        counts = []
        for station, limit in zip("ABCD", (36, 42, 48, 48)):
            mask = values["L:A32NX_PAX_" + station + "_DESIRED"]
            self.assertIsInstance(mask, int)
            self.assertLess(mask, 2**53)
            self.assertEqual(mask & (1 << 31), 0)
            visible_seats = sum(bool(mask & (1 << (i if i < 31 else i + 1))) for i in range(limit))
            self.assertEqual(visible_seats, bin(mask).count("1"))
            counts.append(visible_seats)
        cargo = [values["L:A32NX_CARGO_" + name + "_DESIRED"] for name in (
            "FWD_BAGGAGE_CONTAINER", "AFT_CONTAINER", "AFT_BAGGAGE", "AFT_BULK_LOOSE")]
        fuel = [values["L:A32NX_FUEL_" + name + "_DESIRED"] for name in (
            "LEFT_AUX", "RIGHT_AUX", "LEFT_MAIN", "RIGHT_MAIN", "CENTER")]
        for v, cap in zip(cargo + fuel, (3402, 2426, 2110, 1497, 228, 228, 1816, 1816, 2179)):
            self.assertGreaterEqual(v, 0)
            self.assertLessEqual(v, cap + 1e-7)
        self.assertEqual(fuel[0], fuel[1])
        self.assertEqual(fuel[2], fuel[3])
        if fuel[2] > 1e-7 or fuel[3] > 1e-7:
            self.assertAlmostEqual(fuel[0], 228)
            self.assertAlmostEqual(fuel[1], 228)
        if fuel[4] > 1e-7:
            for value, capacity in zip(fuel[:4], (228, 228, 1816, 1816)):
                self.assertAlmostEqual(value, capacity)
        pw = values["L:A32NX_WB_PER_PAX_WEIGHT"]
        bw = values["L:A32NX_WB_PER_BAG_WEIGHT"]
        self.assertGreaterEqual(sum(cargo) + 1e-7, sum(counts) * bw)
        zfw = 42500 + sum(counts) * pw + sum(cargo)
        z_moment = (-400350 + pw * sum(n * x for n, x in zip(counts, (20.5, 1.5, -16.6, -35.6)))
                    + sum(m * x for m, x in zip(cargo, (17.3, -24.1, -34.1, -42.4))))
        fuel_kg = sum(fuel) * 3.039075693483925
        fuel_moment = sum(m * x for m, x in zip(fuel, (-16.9, -16.9, -8, -8, -4.5))) * 3.039075693483925
        requested = result["requested"]
        self.assertAlmostEqual(zfw, requested["zfw_kg"], delta=100)
        self.assertAlmostEqual(zfw + fuel_kg, requested["gw_kg"], delta=100)
        self.assertAlmostEqual(fuel_kg, requested["gw_kg"] - requested["zfw_kg"], delta=0.01)
        self.assertAlmostEqual(reference_cg(zfw, z_moment), result["achieved"]["zfwcg_percent_mac"])
        if requested["zfwcg_percent_mac"] is not None:
            self.assertAlmostEqual(reference_cg(zfw, z_moment), requested["zfwcg_percent_mac"], delta=0.01 + 1e-12)
        else:
            self.assertIsNone(result["errors"]["zfwcg_percent_mac"])
        self.assertAlmostEqual(reference_cg(zfw + fuel_kg, z_moment + fuel_moment), requested["gwcg_percent_mac"], delta=0.01 + 1e-12)
        self.assertLessEqual(zfw + fuel_kg, 79000 + 1e-7)
        self.assertAlmostEqual(sum(fuel), values["L:A32NX_FUEL_TOTAL_DESIRED"])
        self.assertAlmostEqual(sum(fuel) / 6267 * 100, values["L:A32NX_FUEL_DESIRED_PERCENT"])
        self.assertAlmostEqual(result["errors"]["gw_kg"], zfw + fuel_kg - requested["gw_kg"])

    def test_documented_example_with_fixed_fuel(self):
        result = calc.calculate(50000, 30.5, 56000, zfwcg=30)
        self.check_output(result)
        self.assertEqual(calc.format_output(result)["achieved"]["passengers"], 72)
        self.assertAlmostEqual(calc.format_output(result)["achieved"]["cargo_including_bags_kg"], 1452)
        self.assertAlmostEqual(calc.format_output(result)["achieved"]["fuel_kg"], 6000)
        self.assertAlmostEqual(calc.format_output(result)["achieved"]["gw_kg"], 56000)
        self.assertNotIn("fuel_solutions", calc.format_output(result))
        self.assertNotIn("smallest selected", calc.render_text(result))

    def test_empty_aircraft(self):
        empty_cg = reference_cg(42500, -400350)
        result = calc.calculate(42500, empty_cg, 42500, zfwcg=empty_cg)
        self.check_output(result)
        self.assertEqual(calc.format_output(result)["achieved"]["passengers"], 0)
        self.assertEqual(calc.format_output(result)["achieved"]["cargo_including_bags_kg"], 0)
        self.assertEqual(calc.format_output(result)["achieved"]["fuel_kg"], 0)

    def test_optional_zfwcg_all_fuel_stages(self):
        for fuel in ((0, 0, 0, 0, 0), (100, 100, 0, 0, 0), (228, 228, 0, 0, 0),
                     (228, 228, 1000, 1000, 0), (228, 228, 1816, 1816, 0),
                     (228, 228, 1816, 1816, 1000), (228, 228, 1816, 1816, 2179)):
            with self.subTest(fuel=fuel):
                inputs = fixture((15, 18, 20, 20), (400, 500, 300, 300), fuel)
                expected_zfwcg = inputs.pop("zfwcg")
                result = calc.calculate(**inputs)
                self.check_output(result)
                self.assertIsNone(calc.format_output(result)["requested"]["zfwcg_percent_mac"])
                self.assertAlmostEqual(calc.format_output(result)["achieved"]["zfwcg_percent_mac"], expected_zfwcg)

    def test_optional_zfwcg_empty_aircraft(self):
        empty_cg = reference_cg(42500, -400350)
        result = calc.calculate(42500, empty_cg, 42500)
        self.check_output(result)
        self.assertEqual(calc.format_output(result)["achieved"]["passengers"], 0)
        self.assertAlmostEqual(calc.format_output(result)["achieved"]["zfwcg_percent_mac"], empty_cg)

    def test_optional_zfwcg_explicit_none_and_positional_arguments(self):
        result = calc.calculate(50000, 30.5, 56000)
        self.check_output(result)
        self.assertEqual(result, calc.calculate(50000, 30.5, 56000, None))
        self.check_output(calc.calculate(50000, 30.5, 56000, 30, 90, 25))

    def test_optional_zfwcg_invalid_or_unreachable(self):
        for overrides in ({"gwcg": 99}, {"gwcg": math.nan}, {"gwcg": math.inf},
                          {"gwcg": 1e308}, {"gw": 49999}, {"gw": 70000}, {"zfw": 0}):
            with self.subTest(overrides=overrides), self.assertRaises(calc.CalculationError):
                calc.calculate(**dict({"zfw": 50000, "gwcg": 30.5, "gw": 56000}, **overrides))

    def test_increase_decrease_and_determinism(self):
        first = calc.calculate(50000, 30.50406704, 56000, zfwcg=30)
        empty_cg = reference_cg(42500, -400350)
        empty = calc.calculate(42500, empty_cg, 42500, zfwcg=empty_cg)
        self.assertEqual(calc.format_output(empty)["achieved"]["passengers"], 0)
        self.assertEqual(calc.calculate(50000, 30.50406704, 56000, zfwcg=30), first)

    def test_baggage_constraint_adjusts_rounded_passenger_preference(self):
        # EFB rounding prefers one passenger, but 60 kg cannot fit an 84 kg person.
        cg = reference_cg(42560, -400350 + 60 * 17.3)
        result = calc.calculate(42560, cg, 42560, zfwcg=cg)
        self.check_output(result)
        self.assertEqual(calc.format_output(result)["preferred_passengers"], 1)
        self.assertEqual(calc.format_output(result)["achieved"]["passengers"], 0)

    def test_custom_passenger_and_bag_weights(self):
        result = calc.calculate(50000, 30.50406704, 56000, zfwcg=30, pax_weight=90, bag_weight=25)
        self.check_output(result)
        self.assertEqual(calc.format_output(result)["achieved"]["passengers"], 65)

    def test_cg_constraint_changes_passenger_preference(self):
        # This forward-heavy load cannot be reached with the preferred 72 passengers.
        inputs = fixture((36, 14, 0, 0), (3300, 0, 0, 0), (0, 0, 0, 0, 0))
        result = calc.calculate(**inputs)
        self.check_output(result)
        self.assertEqual(calc.format_output(result)["preferred_passengers"], 72)
        self.assertLess(calc.format_output(result)["achieved"]["passengers"], 72)

    def test_full_cabin_masks_and_high_zfw(self):
        inputs = fixture((36, 42, 48, 48), (2400, 2400, 1500, 884), (228, 228, 1200, 1200, 0))
        result = calc.calculate(**inputs)
        self.check_output(result)
        self.assertEqual(calc.format_output(result)["achieved"]["zfw_kg"], 64300)
        self.assertEqual(calc.format_output(result)["passengers_by_station"], {"A": 36, "B": 42, "C": 48, "D": 48})

    def test_seat_encoding_at_word_boundary(self):
        self.assertEqual(calc.seat_mask(0), 0)
        self.assertEqual(calc.seat_mask(1), 1)
        self.assertEqual(calc.seat_mask(31), 2**31 - 1)
        self.assertEqual(calc.seat_mask(32), 2**32 + 2**31 - 1)
        self.assertEqual(calc.seat_mask(48), 2**49 - 2**31 - 1)

    def test_forward_fixtures_all_fuel_stages_and_boundaries(self):
        for fuel in ((0, 0, 0, 0, 0), (100, 100, 0, 0, 0),
                     (227.9995, 227.9995, 0, 0, 0), (228, 228, 0, 0, 0),
                     (228, 228, 0.0005, 0.0005, 0), (228, 228, 1000, 1000, 0),
                     (228, 228, 1815.9995, 1815.9995, 0), (228, 228, 1816, 1816, 0),
                     (228, 228, 1816, 1816, 0.001), (228, 228, 1816, 1816, 1500),
                     (228, 228, 1816, 1816, 2179)):
            with self.subTest(fuel=fuel):
                inputs = fixture((15, 18, 20, 20), (400, 500, 300, 300), fuel)
                result = calc.calculate(**inputs)
                self.check_output(result)
                values = {v["name"]: v["value"] for v in calc.format_output(result)["targets"]}
                for name, gallons in zip(("LEFT_AUX", "RIGHT_AUX", "LEFT_MAIN", "RIGHT_MAIN", "CENTER"), fuel):
                    self.assertAlmostEqual(values["L:A32NX_FUEL_" + name + "_DESIRED"], gallons)

    def test_constant_cg_stage_still_uses_requested_gw(self):
        outer_kg = 456 * 3.039075693483925
        # At the start of main-tank filling, the whole aircraft is at the main-tank arm.
        initial_moment = -8 * (50000 + outer_kg) - outer_kg * -16.9
        zfwcg = reference_cg(50000, initial_moment)
        gwcg = reference_cg(1, -8)
        result = calc.calculate(50000, gwcg, 56000, zfwcg=zfwcg)
        self.check_output(result)
        self.assertAlmostEqual(calc.format_output(result)["achieved"]["fuel_kg"], 6000)

    def test_gw_limit(self):
        zfw = 64300
        fuel_kg = 79000 - zfw
        gallons = fuel_kg / 3.039075693483925
        fuel_moment = (456 * -16.9 + 3632 * -8 + (gallons - 4088) * -4.5) * 3.039075693483925
        target = reference_cg(79000, zfw * (-5.383 - 13.464 * 0.30) + fuel_moment)
        result = calc.calculate(zfw, target, 79000, zfwcg=30)
        self.check_output(result)
        self.assertAlmostEqual(calc.format_output(result)["achieved"]["gw_kg"], 79000)
        with self.assertRaisesRegex(calc.CalculationError, "79000"):
            calc.calculate(zfw, target, 79000.1, zfwcg=30)

    def test_incompatible_gwcg_is_rejected_instead_of_redistributing(self):
        for target in (30.49, 29):
            with self.subTest(target=target), self.assertRaisesRegex(
                    calc.CalculationError, r"AUX -> MAIN -> CENTER.*Resulting GWCG is 30\.50406704"):
                calc.calculate(50000, target, 56000, zfwcg=30)

    def test_center_only_loading_is_rejected(self):
        inputs = fixture((15, 18, 20, 20), (400, 500, 300, 300),
                         (0, 0, 0, 0, 6000 / 3.039075693483925))
        with self.assertRaisesRegex(calc.CalculationError, "AUX -> MAIN -> CENTER"):
            calc.calculate(**inputs)

    def test_verification_rejects_out_of_order_tanks(self):
        result = calc.calculate(50000, 30.50406704, 56000, zfwcg=30)
        for changes, reason in (
                ({"LEFT_AUX": -10, "RIGHT_AUX": -10, "LEFT_MAIN": 10, "RIGHT_MAIN": 10}, "MAIN fuel"),
                ({"LEFT_MAIN": -10, "RIGHT_MAIN": -10, "CENTER": 20}, "CENTER fuel")):
            changed = replace(result, **{
                "fuel_" + tank.lower(): getattr(result, "fuel_" + tank.lower()) + delta
                for tank, delta in changes.items()
            })
            with self.subTest(reason=reason), self.assertRaisesRegex(calc.CalculationError, reason):
                calc.verify_targets(changed)

    def test_nonzero_fuel_cg_tolerance(self):
        actual_cg = reference_cg(56000, 50000 * (-5.383 - 13.464 * 0.30)
                                 - 456 * 3.039075693483925 * 16.9
                                 - (6000 - 456 * 3.039075693483925) * 8)
        for delta in (-0.01, -0.009999, 0.009999, 0.01):
            self.check_output(calc.calculate(50000, actual_cg + delta, 56000, zfwcg=30))
        for delta in (-0.010001, 0.010001):
            with self.assertRaisesRegex(calc.CalculationError, "unreachable"):
                calc.calculate(50000, actual_cg + delta, 56000, zfwcg=30)

    def test_zero_fuel_cg_tolerance(self):
        for delta in (-0.01, -0.009999, 0.009999, 0.01):
            self.check_output(calc.calculate(50000, 30 + delta, 50000, zfwcg=30))
        for delta in (-0.010001, 0.010001):
            with self.assertRaisesRegex(calc.CalculationError, "zero fuel"):
                calc.calculate(50000, 30 + delta, 50000, zfwcg=30)

    def test_verification_weight_tolerances(self):
        result = calc.calculate(50000, 30.50406704, 56000, zfwcg=30)
        for field in ("requested_zfw", "requested_gw"):
            for delta in (-100, -99.99, 99.99, 100, -100.01, 100.01):
                changed = replace(result, **{field: getattr(result, field) + delta})
                with self.subTest(weight=field, delta=delta):
                    if abs(delta) <= 100:
                        calc.verify_targets(changed)
                    else:
                        with self.assertRaisesRegex(calc.CalculationError, "verification"):
                            calc.verify_targets(changed)

    def test_verification_cg_tolerances(self):
        result = calc.calculate(50000, 30.5, 56000, zfwcg=30)
        achieved = calc.format_output(result)["achieved"]
        for field, actual in (("requested_zfwcg", achieved["zfwcg_percent_mac"]),
                              ("requested_gwcg", achieved["gwcg_percent_mac"])):
            for delta in (-0.01, 0.01, -0.010001, 0.010001):
                changed = replace(result, **{field: actual + delta})
                with self.subTest(cg=field, delta=delta):
                    if abs(delta) <= 0.01:
                        calc.verify_targets(changed)
                    else:
                        with self.assertRaisesRegex(calc.CalculationError, "verification"):
                            calc.verify_targets(changed)

    def test_unreachable_targets(self):
        for args in ((42500, 30, 30), (50000, 99, 99), (50000, 30, 35)):
            with self.subTest(args=args), self.assertRaisesRegex(calc.CalculationError, "unreachable"):
                calc.calculate(zfw=args[0], zfwcg=args[1], gwcg=args[2], gw=56000)

    def test_invalid_inputs(self):
        defaults = {"zfw": 50000, "zfwcg": 30, "gwcg": 30.50406704, "gw": 56000}
        for overrides in ({"zfw": 42499}, {"zfw": 64301}, {"zfw": math.nan},
                          {"zfwcg": math.inf}, {"gwcg": -math.inf}, {"gw": math.nan},
                          {"gw": math.inf}, {"gw": 49999}, {"gw": 79001},
                          {"gw": 70000}, {"pax_weight": 0}, {"pax_weight": -1},
                          {"bag_weight": -1}, {"pax_weight": math.nan},
                          {"pax_weight": 1e308, "bag_weight": 1e308}, {"zfwcg": 1e308}):
            with self.subTest(overrides=overrides), self.assertRaises(calc.CalculationError):
                calc.calculate(**dict(defaults, **overrides))

    def test_gw_is_required(self):
        with self.assertRaises(TypeError):
            calc.calculate(zfw=50000, gwcg=30.50406704, zfwcg=30)
        command = [sys.executable, "-B", str(Path(calc.__file__)), "--zfw", "50000", "--zfwcg", "30", "--gwcg", "30.50406704"]
        missing = subprocess.run(command, capture_output=True, text=True)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("--gw", missing.stderr)
        self.assertEqual(missing.stdout, "")

    def test_cli_json_and_failure_without_load(self):
        command = [sys.executable, "-B", str(Path(calc.__file__)), "--zfw", "50000", "--gw", "56000", "--zfwcg", "30", "--gwcg"]
        success = subprocess.run(command + ["30.50406704", "--json"], capture_output=True, text=True)
        self.assertEqual(success.returncode, 0, success.stderr)
        self.check_output(json.loads(success.stdout))
        failed = subprocess.run(command + ["35", "--json"], capture_output=True, text=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(list(json.loads(failed.stdout)), ["error"])
        failed_text = subprocess.run(command + ["35"], capture_output=True, text=True)
        self.assertEqual(failed_text.stdout, "")
        self.assertIn("unreachable", failed_text.stderr)

    def test_cli_without_zfwcg(self):
        command = [sys.executable, "-B", str(Path(calc.__file__)), "--zfw", "50000",
                   "--gw", "56000", "--gwcg"]
        success = subprocess.run(command + ["30.5", "--json"], capture_output=True, text=True)
        self.assertEqual(success.returncode, 0, success.stderr)
        result = json.loads(success.stdout)
        self.assertIsNone(result["requested"]["zfwcg_percent_mac"])
        self.check_output(result)
        failed = subprocess.run(command + ["99", "--json"], capture_output=True, text=True)
        self.assertEqual(failed.returncode, 2)
        self.assertEqual(list(json.loads(failed.stdout)), ["error"])

    def test_application_settings_and_text_format(self):
        result = calc.calculate(50000, 30.50406704, 56000, zfwcg=30)
        self.assertEqual([v["value"] for v in calc.format_output(result)["settings"]], [0, 2])
        self.assertEqual([v["value"] for v in calc.format_output(result)["triggers"]], [1, 1])
        rendered = calc.render_text(result)
        for entry in calc.format_output(result)["targets"]:
            self.assertIn("{} | {:.0f} |".format(entry["name"], entry["value"]), rendered)

if __name__ == "__main__":
    unittest.main()
