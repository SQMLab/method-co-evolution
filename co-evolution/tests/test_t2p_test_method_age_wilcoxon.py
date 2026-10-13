from pathlib import Path
import sys
import tempfile
import unittest

SRC_DIRECTORY = Path(__file__).resolve().parents[1] / "src"
MHC_SRC_DIRECTORY = Path(__file__).resolve().parents[2] / "method-history-collector" / "src"
for directory in (SRC_DIRECTORY, MHC_SRC_DIRECTORY):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

import pandas as pd

from ptc.generator.t2p_test_method_age_wilcoxon import (
    COMPARISONS,
    STAT_COLUMNS,
    build_stat_row,
    combined_small_method_frame,
    main,
)


class TestT2PTestMethodAgeWilcoxon(unittest.TestCase):
    def test_combines_projects_deduplicates_and_keeps_valid_small_ages(self):
        frames = [
            pd.DataFrame(
                [
                    self.row("a", "test://1", 10, "Small", 1, 0, 0),
                    self.row("a", "test://1", 10, "Small", 1, 0, 0),
                    self.row("a", "test://2", 20, "Medium", 0, 1, 1),
                ]
            ),
            pd.DataFrame(
                [
                    self.row("b", "test://1", 30, "Small", 0, 1, 1),
                    self.row("b", "test://missing", "", "Small", 1, 0, 0),
                ]
            ),
        ]

        output = combined_small_method_frame(frames).set_index(["project", "url"])

        self.assertEqual(2, len(output))
        self.assertEqual(0, output.loc[("a", "test://1"), "HTR"])
        self.assertEqual(30, output.loc[("b", "test://1"), "age"])

    def test_build_stat_row_reports_sizes_descriptives_and_effect(self):
        methods = pd.DataFrame(
            [
                self.row("a", "test://n1", 10, "Small", 1, 0, 0),
                self.row("a", "test://n2", 20, "Small", 1, 0, 0),
                self.row("b", "test://a", 30, "Small", 0, 1, 0),
                self.row("b", "test://h1", 40, "Small", 0, 1, 1),
                self.row("b", "test://h2", 50, "Small", 0, 1, 1),
            ]
        )

        row = build_stat_row(
            methods,
            group1="HTR",
            group2="NTR",
            strategy="nc",
            tool="historyFinder",
            smell_detector="jnose",
        )

        self.assertIsNotNone(row)
        self.assertEqual("HTR,NTR", row["groups"])
        self.assertEqual(2, row["g1_size"])
        self.assertEqual(2, row["g2_size"])
        self.assertEqual(45.0, row["g1_age_mean"])
        self.assertEqual(15.0, row["g2_age_mean"])
        self.assertEqual("+", row["d_sign"])
        self.assertGreater(row["d_value"], 0)

    def test_main_writes_three_all_project_comparisons(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            experiment_dir = Path(tmpdir) / "experiment" / "demo-exp"
            input_dir = (
                experiment_dir
                / "t2p-test-method-age-revision-group"
                / "nc"
                / "historyFinder"
                / "jnose"
            )
            input_dir.mkdir(parents=True)
            pd.DataFrame(
                [
                    self.row("a", "test://n", 10, "Small", 1, 0, 0),
                    self.row("a", "test://a", 20, "Small", 0, 1, 0),
                    self.row("a", "test://h", 30, "Small", 0, 1, 1),
                    self.row("a", "test://large", 1000, "Large", 0, 1, 1),
                ]
            ).to_csv(input_dir / "a.csv", index=False)
            pd.DataFrame(
                [
                    self.row("b", "test://n", 15, "Small", 1, 0, 0),
                    self.row("b", "test://h", 35, "Small", 0, 1, 1),
                ]
            ).to_csv(input_dir / "b.csv", index=False)

            main(
                [
                    "--workspace-directory",
                    tmpdir,
                    "--experiment-name",
                    "demo-exp",
                    "--tools",
                    "historyFinder",
                    "--strategies",
                    "nc",
                    "--smell-detector",
                    "jnose",
                    "--replace",
                ]
            )

            output_file = experiment_dir / "aggregate" / "t2p-test-method-small-age-wilcoxon--nc.csv"
            output = pd.read_csv(output_file, keep_default_na=False, na_filter=False)
            self.assertEqual(STAT_COLUMNS, output.columns.tolist())
            self.assertEqual([f"{a},{b}" for a, b in COMPARISONS], output["groups"].tolist())
            self.assertEqual([2, 2, 3], output["g1_size"].tolist())
            self.assertEqual([3, 2, 2], output["g2_size"].tolist())

    @staticmethod
    def row(project, url, age, size, ntr, mtr, htr):
        return {
            "project": project,
            "url": url,
            "age": age,
            "loc_init_size": size,
            "NTR": ntr,
            "MTR": mtr,
            "HTR": htr,
        }


if __name__ == "__main__":
    unittest.main()
