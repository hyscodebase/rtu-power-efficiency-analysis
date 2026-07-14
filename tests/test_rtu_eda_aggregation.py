from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

import rtu_eda


class PrioritySamplingTests(unittest.TestCase):
    def sample_with_boundaries(
        self,
        frame: pd.DataFrame,
        chunk_sizes: list[int],
        *,
        capacity: int,
        seed: int,
    ) -> tuple[pd.DataFrame, np.ndarray, np.ndarray, list[int]]:
        self.assertEqual(sum(chunk_sizes), len(frame))
        sample = None
        priorities = np.empty(0, dtype=np.uint64)
        positions = np.empty(0, dtype=np.int64)
        observed_sizes = []
        offset = 0
        for chunk_size in chunk_sizes:
            chunk = frame.iloc[offset:offset + chunk_size].copy()
            sample, priorities, positions = rtu_eda.update_priority_sample(
                sample,
                priorities,
                positions,
                chunk,
                rows_seen=offset,
                capacity=capacity,
                seed=seed,
            )
            observed_sizes.append(len(sample))
            offset += chunk_size
        assert sample is not None
        return sample, priorities, positions, observed_sizes

    def test_priority_sample_is_bounded_and_chunk_boundary_invariant(self) -> None:
        frame = pd.DataFrame({"row_id": np.arange(100), "value": np.arange(100) * 10})
        capacity = 10
        seed = 42

        uneven = self.sample_with_boundaries(
            frame,
            [47, 48, 5],
            capacity=capacity,
            seed=seed,
        )
        alternate = self.sample_with_boundaries(
            frame,
            [3, 17, 80],
            capacity=capacity,
            seed=seed,
        )
        one_chunk = self.sample_with_boundaries(
            frame,
            [100],
            capacity=capacity,
            seed=seed,
        )

        pd.testing.assert_frame_equal(uneven[0], alternate[0])
        pd.testing.assert_frame_equal(uneven[0], one_chunk[0])
        np.testing.assert_array_equal(uneven[1], alternate[1])
        np.testing.assert_array_equal(uneven[2], alternate[2])
        self.assertTrue(all(size <= capacity for size in uneven[3]))
        self.assertEqual(len(uneven[0]), capacity)

        all_priorities = rtu_eda.deterministic_row_priorities(0, len(frame), seed=seed)
        expected_positions = np.sort(np.argsort(all_priorities)[:capacity])
        np.testing.assert_array_equal(uneven[2], expected_positions)
        self.assertListEqual(uneven[0]["row_id"].tolist(), expected_positions.tolist())

        # A short final chunk receives no quota of its own.  Its rows compete
        # with every preceding row by the same global priority rule.
        final_chunk_ids = set(range(95, 100))
        self.assertFalse(final_chunk_ids.issubset(set(uneven[0]["row_id"])))

    def test_sample_keeps_every_row_when_stream_is_below_capacity(self) -> None:
        frame = pd.DataFrame({"row_id": range(7)})
        sample, _, positions, sizes = self.sample_with_boundaries(
            frame,
            [2, 1, 4],
            capacity=10,
            seed=9,
        )

        self.assertListEqual(sample["row_id"].tolist(), list(range(7)))
        np.testing.assert_array_equal(positions, np.arange(7))
        self.assertListEqual(sizes, [2, 3, 7])


class HourlyAggregationTests(unittest.TestCase):
    @staticmethod
    def fixture() -> pd.DataFrame:
        return pd.DataFrame({
            rtu_eda.MODULE_COL: ["A"] * 11,
            "hour": [pd.Timestamp("2025-01-01 09:00:00")] * 11,
            "activePower": list(range(1, 10)) + [np.nan, 11.0],
            "currentR": [0.0] * 10 + [110.0],
            "currentS": [10.0] * 10 + [120.0],
            "currentT": [1.0] * 9 + [np.nan, 21.0],
        })

    @staticmethod
    def combine_with_boundaries(frame: pd.DataFrame, chunk_sizes: list[int]) -> pd.DataFrame:
        parts = []
        offset = 0
        for chunk_size in chunk_sizes:
            parts.append(rtu_eda.aggregate_hourly_chunk(frame.iloc[offset:offset + chunk_size]))
            offset += chunk_size
        return rtu_eda.combine_hourly_parts(parts)

    def test_current_means_use_global_sums_and_counts(self) -> None:
        frame = self.fixture()
        hourly = self.combine_with_boundaries(frame, [10, 1])
        result = hourly.iloc[0]

        self.assertEqual(result["rows"], 11)
        self.assertAlmostEqual(result["currentR_mean"], frame["currentR"].mean())
        self.assertAlmostEqual(result["currentS_mean"], frame["currentS"].mean())
        self.assertAlmostEqual(result["currentT_mean"], frame["currentT"].mean())
        self.assertAlmostEqual(result["activePower_mean"], frame["activePower"].mean())
        self.assertNotAlmostEqual(
            result["activePower_mean"],
            frame["activePower"].sum() / len(frame),
        )

        old_mean_of_partial_means = (
            frame.iloc[:10]["currentR"].mean() + frame.iloc[10:]["currentR"].mean()
        ) / 2
        self.assertNotAlmostEqual(result["currentR_mean"], old_mean_of_partial_means)

    def test_hourly_result_is_invariant_to_uneven_chunk_boundaries(self) -> None:
        frame = self.fixture()
        uneven = self.combine_with_boundaries(frame, [10, 1])
        alternate = self.combine_with_boundaries(frame, [2, 3, 6])
        one_chunk = self.combine_with_boundaries(frame, [11])

        pd.testing.assert_frame_equal(uneven, alternate)
        pd.testing.assert_frame_equal(uneven, one_chunk)
        self.assertListEqual(
            list(uneven.columns),
            [
                rtu_eda.MODULE_COL,
                "hour",
                "rows",
                "activePower_sum",
                "activePower_mean",
                "currentR_mean",
                "currentS_mean",
                "currentT_mean",
                "activePower_mean_weighted",
            ],
        )


if __name__ == "__main__":
    unittest.main()
