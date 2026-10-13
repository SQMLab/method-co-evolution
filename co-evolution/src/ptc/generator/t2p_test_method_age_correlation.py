from __future__ import annotations

import math
import os
import warnings
from pathlib import Path

import pandas as pd
from scipy.stats import kendalltau, pearsonr, spearmanr

import mhc.util as util
from mhc.command_util import (
    build_experiment_parser,
    resolve_experiment_filters,
    resolve_experiment_paths,
    resolve_smell_detector,
    select_named_items,
)
from ptc.generator.run_stats import GenerationStats, should_generate
from ptc.generator.t2p_test_method_age_revision_group import (
    COMBINED_GROUPS,
    OUTPUT_DIRECTORY_NAME as INPUT_DIRECTORY_NAME,
)
from ptc.generator.t2p_test_smell_prevalence import strategy_output_file_name
from ptc.generator.t2p_test_smell_top_loc_correlation import effect_size_label

OUTPUT_FILE_PREFIX = "t2p-test-method-age-correlation"
AGE_COLUMN = "age"
VARIABLES = ["ch_diff", "ch_diff_delta", "sig_smells_n"]
ALGORITHMS = ["kendall", "spearman", "pearson"]
OUTPUT_COLUMNS = [
    "strategy",
    "tool",
    "smell_detector",
    "revision_group",
    "variable",
    "observations",
    "age_min",
    "age_median",
    "age_max",
    "variable_min",
    "variable_median",
    "variable_max",
    "correlation_algorithm",
    "correlation",
    "p_value",
    "effect_size",
]


def build_parser():
    return build_experiment_parser(
        "Correlate test-method age with revision and significant-smell measures.",
        include_projects=False,
        include_smell_detector=True,
        include_replace=True,
        projects_help=None,
        strategies_help="Comma-separated strategy names to process. Defaults to ME_STRATEGIES.",
        tools_help="Comma-separated history tool names to process. Defaults to ME_TOOLS.",
    )


def valid_pairs(frame: pd.DataFrame, variable: str) -> pd.DataFrame:
    required = {AGE_COLUMN, variable}
    if not required.issubset(frame.columns):
        return pd.DataFrame(columns=[AGE_COLUMN, variable])
    pairs = frame[[AGE_COLUMN, variable]].copy()
    pairs[AGE_COLUMN] = pd.to_numeric(pairs[AGE_COLUMN], errors="coerce")
    pairs[variable] = pd.to_numeric(pairs[variable], errors="coerce")
    pairs = pairs.dropna(subset=[AGE_COLUMN, variable])
    return pairs[pairs[AGE_COLUMN].ge(0)].reset_index(drop=True)


def correlation_rows(
    frame: pd.DataFrame,
    *,
    strategy: str,
    tool: str,
    smell_detector: str,
    revision_group: str,
) -> list[dict]:
    rows = []
    for variable in VARIABLES:
        pairs = valid_pairs(frame, variable)
        if pairs.empty:
            continue
        age = pairs[AGE_COLUMN]
        values = pairs[variable]
        if len(pairs) < 2 or age.nunique() < 2 or values.nunique() < 2:
            statistics = [(algorithm, math.nan, math.nan) for algorithm in ALGORITHMS]
        else:
            kendall = kendalltau(age, values)
            spearman = spearmanr(age, values)
            pearson = pearsonr(age, values)
            statistics = [
                ("kendall", float(kendall.statistic), float(kendall.pvalue)),
                ("spearman", float(spearman.statistic), float(spearman.pvalue)),
                ("pearson", float(pearson.statistic), float(pearson.pvalue)),
            ]
        common = {
            "strategy": strategy,
            "tool": tool,
            "smell_detector": smell_detector,
            "revision_group": revision_group,
            "variable": variable,
            "observations": len(pairs),
            "age_min": int(age.min()),
            "age_median": round(float(age.median()), 2),
            "age_max": int(age.max()),
            "variable_min": int(values.min()),
            "variable_median": round(float(values.median()), 2),
            "variable_max": int(values.max()),
        }
        rows.extend(
            {
                **common,
                "correlation_algorithm": algorithm,
                "correlation": round(correlation, 4) if pd.notna(correlation) else math.nan,
                "p_value": p_value,
                "effect_size": effect_size_label(correlation),
            }
            for algorithm, correlation, p_value in statistics
        )
    return rows


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    stats = GenerationStats("t2p_test_method_age_correlation")
    experiment_directory = resolve_experiment_paths(
        getattr(args, "workspace_directory", None), args.experiment_name
    ).experiment_directory
    selected_tools, _, selected_strategies = resolve_experiment_filters(
        tools=args.tools, strategies=args.strategies
    )
    smell_detector = resolve_smell_detector(args.smell_detector)
    input_root = experiment_directory / INPUT_DIRECTORY_NAME
    if not input_root.exists():
        warnings.warn(f"Directory not found, skipping: {input_root}")
        stats.skipped_missing_input += 1
        stats.print_summary()
        return

    strategies = select_named_items(
        util.sorted_directory_names(input_root), selected_strategies, item_label="strategy", strict=False
    )
    output_name = strategy_output_file_name(OUTPUT_FILE_PREFIX, strategies)
    output_file = experiment_directory / "aggregate" / output_name
    if not should_generate(output_file, replace=args.replace, label=output_name, stats=stats):
        stats.print_summary()
        return

    rows = []
    for strategy in strategies:
        strategy_dir = input_root / strategy
        tools = select_named_items(
            util.sorted_directory_names(strategy_dir), selected_tools, item_label="tool", strict=False
        )
        for tool in tools:
            combined_dir = strategy_dir / tool / f"{smell_detector}--all"
            if not combined_dir.exists():
                warnings.warn(f"Directory not found, skipping: {combined_dir}")
                continue
            for revision_group in COMBINED_GROUPS:
                input_file = combined_dir / f"{revision_group}.csv"
                if not input_file.exists():
                    warnings.warn(f"File not found, skipping: {input_file}")
                    continue
                frame = pd.read_csv(input_file, keep_default_na=False, na_filter=False, low_memory=False)
                missing = [column for column in [AGE_COLUMN, *VARIABLES] if column not in frame.columns]
                if missing:
                    warnings.warn(
                        f"Skipping {input_file}: missing required column(s): {', '.join(missing)}."
                    )
                    continue
                rows.extend(
                    correlation_rows(
                        frame,
                        strategy=strategy,
                        tool=tool,
                        smell_detector=smell_detector,
                        revision_group=revision_group,
                    )
                )

    output_df = pd.DataFrame(rows, columns=OUTPUT_COLUMNS)
    if not output_df.empty:
        group_order = {group: index for index, group in enumerate(COMBINED_GROUPS)}
        variable_order = {variable: index for index, variable in enumerate(VARIABLES)}
        algorithm_order = {algorithm: index for index, algorithm in enumerate(ALGORITHMS)}
        output_df["_group_order"] = output_df["revision_group"].map(group_order)
        output_df["_variable_order"] = output_df["variable"].map(variable_order)
        output_df["_algorithm_order"] = output_df["correlation_algorithm"].map(algorithm_order)
        output_df = output_df.sort_values(
            ["strategy", "tool", "_group_order", "_variable_order", "_algorithm_order"]
        ).drop(columns=["_group_order", "_variable_order", "_algorithm_order"])
    os.makedirs(output_file.parent, exist_ok=True)
    output_df.to_csv(output_file, index=False)
    if output_df.empty:
        stats.record_empty_output()
    stats.record_write(len(output_df))
    print(f"Wrote {output_file}")
    stats.print_summary()


if __name__ == "__main__":
    main()
