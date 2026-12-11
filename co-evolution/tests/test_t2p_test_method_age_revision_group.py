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

from ptc.generator.t2p_test_method_age_revision_group import (
    COMBINED_OUTPUT_COLUMNS,
    OUTPUT_COLUMNS,
    SIGNIFICANT_SMELLS,
    combined_group_frame,
    main,
    method_age_revision_group_frame,
    output_directory,
)


class TestT2PTestMethodAgeRevisionGroup(unittest.TestCase):
    def test_method_rows_deduplicate_links_and_set_membership_flags(self):
        frame = pd.DataFrame(
            [
                self.row("test://n", 365, "Small", "NTR", "prod://1"),
                self.row("test://n", 365, "Small", "NTR", "prod://2"),
                self.row("test://a", 730, "Medium", "ATR", "prod://3"),
                self.row("test://h", 1096, "Large", "HTR", "prod://4"),
                self.row("test://mtr-htr", 1200, "Small", "ATR", "prod://8"),
                self.row("test://mtr-htr", 1200, "Small", "HTR", "prod://9"),
                self.row("test://mixed", 1461, "Small", "NTR", "prod://5"),
                self.row("test://mixed", 1461, "Small", "HTR", "prod://6"),
                self.row("test://missing", "", "", "", "prod://7"),
            ]
        )

        output = method_age_revision_group_frame(frame, project="demo", revision_type="ch_diff")
        methods = output.groupby("url", sort=False).first()

        self.assertEqual(OUTPUT_COLUMNS, output.columns.tolist())
        self.assertEqual(4, len(output))
        self.assertEqual(2, int(output["url"].eq("test://n").sum()))
        self.assertEqual([1, 0, 0], methods.loc["test://n", ["NTR", "MTR", "HTR"]].tolist())
        self.assertEqual([0, 1, 0], methods.loc["test://a", ["NTR", "MTR", "HTR"]].tolist())
        self.assertEqual([0, 1, 1], methods.loc["test://h", ["NTR", "MTR", "HTR"]].tolist())
        self.assertNotIn("test://mixed", methods.index)
        self.assertNotIn("test://mtr-htr", methods.index)
        self.assertNotIn("test://missing", methods.index)
        self.assertEqual(2, methods.loc["test://n", "ch_diff"])
        self.assertEqual(-1, methods.loc["test://n", "ch_diff_delta"])
        self.assertEqual(2, methods.loc["test://n", "sig_smells_n"])
        self.assertEqual(11, len(SIGNIFICANT_SMELLS))

    def test_conflicting_metadata_warns_and_uses_first_valid_values(self):
        frame = pd.DataFrame(
            [
                self.row("test://a", "", "", "HTR", "prod://1"),
                self.row("test://a", 365, "Small", "HTR", "prod://2"),
                self.row("test://a", 730, "Large", "HTR", "prod://3"),
            ]
        )

        with self.assertWarnsRegex(UserWarning, "Conflicting from_age"):
            output = method_age_revision_group_frame(frame, project="demo", revision_type="ch_diff")

        self.assertEqual(365, output.loc[0, "age"])
        self.assertEqual("Small", output.loc[0, "loc_init_size"])

    def test_combined_group_frame_preserves_link_rows_and_selects_columns(self):
        frame = pd.DataFrame(
            [
                {"project": "p", "url": "test://a", "age": 365, "ch_diff": 10, "ch_diff_delta": -9, "sig_smells_n": 2, "NTR": 0, "MTR": 1, "HTR": 1},
                {"project": "p", "url": "test://a", "age": 365, "ch_diff": 10, "ch_diff_delta": -8, "sig_smells_n": 2, "NTR": 0, "MTR": 1, "HTR": 1},
                {"project": "p", "url": "test://b", "age": 730, "ch_diff": 4, "ch_diff_delta": -2, "sig_smells_n": 1, "NTR": 0, "MTR": 1, "HTR": 0},
            ]
        )

        mtr = combined_group_frame([frame], "MTR")
        self.assertEqual(COMBINED_OUTPUT_COLUMNS, mtr.columns.tolist())
        self.assertEqual(["test://a", "test://a", "test://b"], mtr["url"].tolist())
        self.assertEqual([-9, -8], combined_group_frame([frame], "HTR")["ch_diff_delta"].tolist())

    def test_main_reads_revision_files_and_writes_separate_output(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            experiment_dir = Path(tmpdir) / "experiment" / "demo-exp"
            input_dir = (
                experiment_dir
                / "t2p-test-smell-with-revision"
                / "nc"
                / "historyFinder"
                / "jnose"
            )
            input_dir.mkdir(parents=True)
            pd.DataFrame(
                [
                    self.row("test://a", 365, "Small", "HTR", "prod://1"),
                    self.row("test://a", 365, "Small", "HTR", "prod://2"),
                ]
            ).to_csv(input_dir / "demo.csv", index=False)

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
                    "--projects",
                    "demo",
                    "--revision-types",
                    "ch_diff",
                    "--smell-detector",
                    "jnose",
                    "--min-t2p-links",
                    "0",
                    "--replace",
                ]
            )

            output_file = output_directory(
                experiment_dir,
                "nc",
                "historyFinder",
                "jnose",
            ) / "demo.csv"
            self.assertTrue(output_file.exists())
            self.assertTrue((input_dir / "demo.csv").exists())
            output = pd.read_csv(output_file, dtype=str, keep_default_na=False, na_filter=False)
            self.assertEqual(OUTPUT_COLUMNS, output.columns.tolist())
            self.assertEqual("365", output.loc[0, "age"])
            self.assertEqual(2, len(output))
            self.assertEqual(["0", "1", "1"], output.loc[0, ["NTR", "MTR", "HTR"]].tolist())
            combined_dir = output_file.parent.parent / "jnose--all"
            self.assertEqual(
                COMBINED_OUTPUT_COLUMNS,
                pd.read_csv(combined_dir / "HTR.csv").columns.tolist(),
            )
            self.assertEqual(2, len(pd.read_csv(combined_dir / "HTR.csv")))

    @staticmethod
    def row(url: str, age, loc_init_size: str, group: str, to_url: str) -> dict:
        revisions = {
            "NTR": (2, 3),
            "ATR": (4, 2),
            "HTR": (10, 1),
            "": ("", ""),
        }
        from_revision, to_revision = revisions[group]
        return {
            "project": "demo",
            "from_url": url,
            "to_url": to_url,
            "from_age": age,
            "from_loc_init_size": loc_init_size,
            "from_ch_diff": from_revision,
            "to_ch_diff": to_revision,
            "smells": "AR UT VT AR",
            "rg_ch_diff": group,
        }


if __name__ == "__main__":
    unittest.main()
