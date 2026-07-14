import json
import unittest
from pathlib import Path

from rtu_units import (
    UnitConfig,
    assert_meter_integral_consistency,
    meter_integral_record,
)


ROOT = Path(__file__).resolve().parents[1]


class UnitConfigTests(unittest.TestCase):
    def test_default_keeps_native_values_without_si_semantics(self) -> None:
        config = UnitConfig()
        record = meter_integral_record(
            counter_native_delta=12_500,
            integrated_power_native_hours=12_499.5,
            config=config,
        )

        self.assertEqual(config.mode, "unconfirmed/native")
        self.assertFalse(config.meter_integral_comparison_enabled)
        self.assertIn("native unit", config.active_power_axis_label)
        self.assertIn("not validated energy", config.power_time_label)
        self.assertNotIn("counter_energy_wh", record)
        self.assertNotIn("integrated_energy_kwh", record)
        self.assertNotIn("relative_error_pct", record)
        self.assertFalse(
            assert_meter_integral_consistency(
                [999.0], config=config, max_abs_error_pct=0.1
            )
        )

    def test_confirmed_w_wh_preserves_historical_numeric_results(self) -> None:
        config = UnitConfig.confirmed_w_wh()
        record = meter_integral_record(
            counter_native_delta=12_500,
            integrated_power_native_hours=12_499.5,
            config=config,
        )

        self.assertTrue(config.meter_integral_comparison_enabled)
        self.assertEqual(record["counter_energy_wh"], 12_500)
        self.assertEqual(record["integrated_energy_wh"], 12_499.5)
        self.assertEqual(record["counter_energy_kwh"], 12.5)
        self.assertEqual(record["integrated_energy_kwh"], 12.4995)
        self.assertAlmostEqual(record["relative_error_pct"], -0.004)
        self.assertTrue(
            assert_meter_integral_consistency(
                [record["relative_error_pct"]],
                config=config,
                max_abs_error_pct=0.1,
            )
        )

    def test_conversion_scales_require_explicit_confirmation(self) -> None:
        with self.assertRaises(ValueError):
            UnitConfig(active_power_to_watts=1.0, accumulated_energy_to_wh=1.0)

    def test_notebook_defaults_to_unconfirmed_and_guards_assertion(self) -> None:
        notebook = json.loads(
            (ROOT / "RTU_Power_Efficiency_Analysis.ipynb").read_text(encoding="utf-8")
        )
        source = "\n".join("".join(cell.get("source", [])) for cell in notebook["cells"])
        analysis_source = (ROOT / "rtu_efficiency_analysis.py").read_text(
            encoding="utf-8"
        )

        self.assertIn("UNIT_CONFIG = UnitConfig()", source)
        self.assertIn("validate_analysis(", source)
        self.assertNotIn("assert_meter_integral_consistency(", source)
        self.assertIn(
            "if unit_config.meter_integral_comparison_enabled:", analysis_source
        )
        self.assertIn("assert_meter_integral_consistency(", analysis_source)
        self.assertNotIn('set_ylabel("W")', source)


if __name__ == "__main__":
    unittest.main()
