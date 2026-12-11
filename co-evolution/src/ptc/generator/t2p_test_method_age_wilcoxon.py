from __future__ import annotations

import os
import warnings
from pathlib import Path

import pandas as pd

import mhc.util as util
from mhc.command_util import (
    build_experiment_parser,
    list_csv_files,
    resolve_experiment_filters,
    resolve_experiment_paths,
    resolve_smell_detector,
    select_named_items,
)
from ptc.generator.artifact_revision_mww import SIZE_MARKER_COLUMNS
from ptc.generator.run_stats import GenerationStats, record_written_csv, should_generate
from ptc.generator.t2p_test_method_age_revision_group import OUTPUT_DIRECTORY_NAME as INPUT_DIRECTORY_NAME
from ptc.generator.t2p_test_smell_prevalence import strategy_output_file_name
from ptc.plot_util import man_utest

OUTPUT_FILE_PREFIX = "t2p-test-method-small-age-wilcoxon"
SMALL_METHOD_SIZE = "Small"
GROUPS = ["NTR", "MTR", "HTR"]
COMPARISONS = [("HTR", "MTR"), ("HTR", "NTR"), ("MTR", "NTR")]
INPUT_COLUMNS = ["project", "url", "age", "loc_init_size", *GROUPS]
STAT_COLUMNS = [
    "groups",
    "strategy",
    "tool",
    "smell_detector",
    "loc_init_size",
    "g1_size",
    "g2_size",
    "g1_age_mean",
    "g1_age_median",
    "g2_age_mean",
    "g2_age_median",
    "u_stat",
    "u_p",
    "d_value",
    "d_sign",
    "effect_size",
    "N",
    "S",
    "M",
    "L",
]


def build_parser():
    return build_experiment_parser(
        "Compare small test-method age distributions across revision groups over all projects.",
        include_projects=False,
        include_smell_detector=True,
        include_replace=True,
        projects_help=None,
        strategies_help="Comma-separated strategy names to include. Defaults to ME_STRATEGIES.",
    )


def combined_small_method_frame(frames: list[pd.DataFrame]) -> pd.DataFrame:
    valid_frames = []
    for frame in frames:
        if not set(INPUT_COLUMNS).issubset(frame.columns):
            continue
        valid_frames.append(frame[INPUT_COLUMNS].copy())
    if not valid_frames:
        return pd.DataFrame(columns=INPUT_COLUMNS)

    combined = pd.concat(valid_frames, ignore_index=True)
    combined["age"] = pd.to_numeric(combined["age"], errors="coerce")
    for group in GROUPS:
        combined[group] = pd.to_numeric(combined[group], errors="coerce").fillna(0).clip(lower=0, upper=1)

    combined = (
        combined.groupby(["project", "url"], sort=False, as_index=False)
        .agg(
            age=("age", "first"),
            loc_init_size=("loc_init_size", "first"),
            NTR=("NTR", "max"),
            MTR=("MTR", "max"),
            HTR=("HTR", "max"),
        )
    )
    combined = combined[
        combined["loc_init_size"].eq(SMALL_METHOD_SIZE) & combined["age"].notna() & combined["age"].ge(0)
    ].copy()
    return combined[INPUT_COLUMNS]


def build_stat_row(
    methods: pd.DataFrame,
    *,
    group1: str,
    group2: str,
    strategy: str,
    tool: str,
    smell_detector: str,
) -> dict | None:
    g1_ages = methods.loc[methods[group1].eq(1), "age"]
    g2_ages = methods.loc[methods[group2].eq(1), "age"]
    if g1_ages.empty or g2_ages.empty:
        return None

    u_stat, u_p, d_value, effect_size = man_utest(g1_ages, g2_ages)
    d_sign = "+" if d_value > 0 else ("-" if d_value < 0 else "=")
    marker_values = {column: "" for column in SIZE_MARKER_COLUMNS.values()}
    marker_column = SIZE_MARKER_COLUMNS.get(effect_size)
    if marker_column is not None:
        marker_values[marker_column] = "x"

    return {
        "groups": f"{group1},{group2}",
        "strategy": strategy,
        "tool": tool,
        "smell_detector": smell_detector,
        "loc_init_size": SMALL_METHOD_SIZE,
        "g1_size": len(g1_ages),
        "g2_size": len(g2_ages),
        "g1_age_mean": round(float(g1_ages.mean()), 2),
        "g1_age_median": round(float(g1_ages.median()), 2),
        "g2_age_mean": round(float(g2_ages.mean()), 2),
        "g2_age_median": round(float(g2_ages.median()), 2),
        "u_stat": round(float(u_stat), 2),
        "u_p": float(u_p),
        "d_value": round(float(d_value), 2),
        "d_sign": d_sign,
        "effect_size": effect_size,
        **marker_values,
    }


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    stats = GenerationStats("t2p_test_method_age_wilcoxon")
    experiment_directory = resolve_experiment_paths(
        getattr(args, "workspace_directory", None),
        args.experiment_name,
    ).experiment_directory
    selected_tools, _, selected_strategies = resolve_experiment_filters(
        tools=args.tools,
        strategies=args.strategies,
    )
    smell_detector = resolve_smell_detector(args.smell_detector)
    input_root = experiment_directory / INPUT_DIRECTORY_NAME
    if not input_root.exists():
        warnings.warn(f"Directory not found, skipping: {input_root}")
        stats.skipped_missing_input += 1
        stats.print_summary()
        return

    strategies = select_named_items(
        util.sorted_directory_names(input_root),
        selected_strategies,
        item_label="strategy",
        strict=False,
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
            util.sorted_directory_names(strategy_dir),
            selected_tools,
            item_label="tool",
            strict=False,
        )
        for tool in tools:
            input_dir = strategy_dir / tool / smell_detector
            if not input_dir.exists():
                warnings.warn(f"Directory not found, skipping: {input_dir}")
                continue
            frames = []
            for csv_file in list_csv_files(input_dir, None, strict=False):
                frame = pd.read_csv(csv_file, keep_default_na=False, na_filter=False, low_memory=False)
                missing = [column for column in INPUT_COLUMNS if column not in frame.columns]
                if missing:
                    warnings.warn(f"Skipping {csv_file}: missing required column(s): {', '.join(missing)}.")
                    continue
                frames.append(frame)
            methods = combined_small_method_frame(frames)
            for group1, group2 in COMPARISONS:
                row = build_stat_row(
                    methods,
                    group1=group1,
                    group2=group2,
                    strategy=strategy,
                    tool=tool,
                    smell_detector=smell_detector,
                )
                if row is not None:
                    rows.append(row)

    os.makedirs(output_file.parent, exist_ok=True)
    output_df = pd.DataFrame(rows, columns=STAT_COLUMNS)
    if not output_df.empty:
        comparison_order = {f"{group1},{group2}": index for index, (group1, group2) in enumerate(COMPARISONS)}
        output_df["_comparison_order"] = output_df["groups"].map(comparison_order)
        output_df = output_df.sort_values(
            ["strategy", "tool", "smell_detector", "_comparison_order"]
        ).drop(columns="_comparison_order").reset_index(drop=True)
    output_df.to_csv(output_file, index=False)
    record_written_csv(output_file, stats, rows=len(output_df))
    print(f"Wrote {output_file}")
    stats.print_summary()


if __name__ == "__main__":
    main()
