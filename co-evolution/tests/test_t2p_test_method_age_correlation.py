from pathlib import Path
import sys
import tempfile
import unittest

import pandas as pd

SRC_DIRECTORY = Path(__file__).resolve().parents[1] / "src"
MHC_SRC_DIRECTORY = Path(__file__).resolve().parents[2] / "method-history-collector" / "src"
for directory in (SRC_DIRECTORY, MHC_SRC_DIRECTORY):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from ptc.generator.t2p_test_method_age_correlation import (
    OUTPUT_COLUMNS,
    correlation_rows,
    main,
    valid_pairs,
)


class TestT2PTestMethodAgeCorrelation(unittest.TestCase):
    def frame(self):
        return pd.DataFrame(
            [
                {"age": 1, "ch_diff": 1, "ch_diff_delta": 3, "sig_smells_n": 1},
                {"age": 2, "ch_diff": 2, "ch_diff_delta": 2, "sig_smells_n": 2},
                {"age": 3, "ch_diff": 3, "ch_diff_delta": 1, "sig_smells_n": 3},
            ]
        )

    def test_valid_pairs_excludes_missing_and_negative_age(self):
        frame = pd.DataFrame(
            [
                {"age": "1", "ch_diff": "2"},
                {"age": "", "ch_diff": "3"},
                {"age": "-1", "ch_diff": "4"},
                {"age": "2", "ch_diff": "bad"},
            ]
        )
        self.assertEqual(
            [{"age": 1.0, "ch_diff": 2.0}],
            valid_pairs(frame, "ch_diff").to_dict(orient="records"),
        )

    def test_correlation_rows_cover_variables_and_algorithms(self):
        rows = correlation_rows(
            self.frame(),
            strategy="omc--nc",
            tool="historyFinder",
            smell_detector="jnose",
        )
        self.assertEqual(9, len(rows))
        self.assertEqual(OUTPUT_COLUMNS, list(rows[0]))
        by_variable = {}
        for row in rows:
            by_variable.setdefault(row["variable"], []).append(row)
        self.assertTrue(all(row["correlation"] == 1.0 for row in by_variable["ch_diff"]))
        self.assertTrue(all(row["correlation"] == -1.0 for row in by_variable["ch_diff_delta"]))
        self.assertTrue(all(row["effect_size"] == "large" for row in rows))
        self.assertTrue(all(row["observations"] == 3 for row in rows))

    def test_constant_variable_produces_missing_statistics(self):
        frame = self.frame()
        frame["sig_smells_n"] = 1
        rows = correlation_rows(
            frame,
            strategy="nc",
            tool="historyFinder",
            smell_detector="jnose",
        )
        smell_rows = [row for row in rows if row["variable"] == "sig_smells_n"]
        self.assertTrue(all(pd.isna(row["correlation"]) for row in smell_rows))
        self.assertTrue(all(pd.isna(row["p_value"]) for row in smell_rows))
        self.assertTrue(all(row["effect_size"] == "" for row in smell_rows))

    def test_main_concatenates_projects_and_writes_9_rows(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            project_dir = (
                Path(tmpdir)
                / "experiment"
                / "demo-exp"
                / "t2p-test-method-age-revision-group"
                / "nc"
                / "historyFinder"
                / "jnose"
            )
            project_dir.mkdir(parents=True)
            self.frame().iloc[:2].to_csv(project_dir / "one.csv", index=False)
            self.frame().iloc[2:].to_csv(project_dir / "two.csv", index=False)

            main(
                [
                    "--workspace-directory", tmpdir,
                    "--experiment-name", "demo-exp",
                    "--strategies", "nc",
                    "--tools", "historyFinder",
                    "--smell-detector", "jnose",
                    "--replace",
                ]
            )

            output_file = (
                Path(tmpdir)
                / "experiment"
                / "demo-exp"
                / "aggregate"
                / "t2p-test-method-age-correlation--nc.csv"
            )
            output = pd.read_csv(output_file)
            self.assertEqual(OUTPUT_COLUMNS, output.columns.tolist())
            self.assertEqual(9, len(output))
            self.assertNotIn("revision_group", output.columns)
            self.assertTrue(output["observations"].eq(3).all())
            self.assertEqual({"kendall", "spearman", "pearson"}, set(output["correlation_algorithm"]))


if __name__ == "__main__":
    unittest.main()
