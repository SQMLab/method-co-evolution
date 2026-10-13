from __future__ import annotations

import os
import warnings
from pathlib import Path

import pandas as pd

import mhc.util as util
from mhc.command_util import (
    build_experiment_parser,
    list_csv_files,
    non_negative_int,
    resolve_experiment_filters,
    resolve_min_t2p_links,
    resolve_experiment_paths,
    resolve_revision_types,
    resolve_smell_detector,
    select_named_items,
    select_revision_columns,
)
from ptc.generator.run_stats import GenerationStats, should_generate, unlink_stale_output
from ptc.generator.t2p_test_smell_revision import (
    CHANGE_COLUMNS,
    OUTPUT_DIRECTORY_NAME as INPUT_DIRECTORY_NAME,
    REVISION_GROUP_1,
    REVISION_GROUP_2,
    REVISION_GROUP_3,
    normalize_revision_group,
    valid_age,
)

OUTPUT_DIRECTORY_NAME = "t2p-test-method-age-revision-group"
OUTPUT_COLUMNS = [
    "project",
    "url",
    "age",
    "loc_init_size",
    "ch_diff",
    "ch_diff_delta",
    "sig_smells_n",
    "NTR",
    "MTR",
    "HTR",
]
REQUIRED_INPUT_COLUMNS = ["from_url", "from_age", "from_loc_init_size"]
SIGNIFICANT_SMELLS = {"AR", "VT", "MNT", "ET", "EH", "CTL", "DA", "SE", "MG", "RO", "ST"}
COMBINED_GROUPS = ["NTR", "MTR", "HTR"]
COMBINED_OUTPUT_COLUMNS = [
    "project",
    "url",
    "age",
    "ch_diff",
    "ch_diff_delta",
    "sig_smells_n",
]


def build_parser():
    parser = build_experiment_parser(
        "Generate one age and revision-group membership row per test method.",
        include_revision_types=True,
        include_smell_detector=True,
        include_replace=True,
        projects_help="Comma-separated project names to process. Defaults to ME_PROJECTS.",
        strategies_help="Comma-separated strategy names to process. Defaults to ME_STRATEGIES.",
        revision_types_help="Comma-separated revision types to include. Defaults to ME_REVISION_TYPES.",
    )
    parser.add_argument(
        "--min-t2p-links",
        dest="min_t2p_links",
        type=non_negative_int,
        default=resolve_min_t2p_links(),
        help="Minimum linked rows required for a project. Defaults to ME_MIN_T2P_LINKS.",
    )
    return parser


def method_age_revision_group_frame(
    revision_df: pd.DataFrame,
    *,
    project: str,
    revision_type: str,
) -> pd.DataFrame:
    group_column = f"rg_{revision_type}"
    from_revision_column = f"from_{revision_type}"
    to_revision_column = f"to_{revision_type}"
    required = [
        *REQUIRED_INPUT_COLUMNS,
        from_revision_column,
        to_revision_column,
        "smells",
        group_column,
    ]
    missing = [column for column in required if column not in revision_df.columns]
    if missing:
        raise ValueError(f"Missing required column(s): {', '.join(missing)}")

    rows = []
    for url, method_rows in revision_df.groupby("from_url", sort=False):
        url = str(url or "")
        if not url:
            continue

        raw_ages = [valid_age(value) for value in method_rows["from_age"]]
        ages = list(dict.fromkeys(age for age in raw_ages if age is not None))
        sizes = list(
            dict.fromkeys(
                str(value).strip()
                for value in method_rows["from_loc_init_size"]
                if pd.notna(value) and str(value).strip()
            )
        )
        if len(ages) > 1:
            warnings.warn(f"Conflicting from_age values for project={project}, url={url}; using {ages[0]}.")
        if len(sizes) > 1:
            warnings.warn(
                f"Conflicting from_loc_init_size values for project={project}, url={url}; using {sizes[0]}."
            )

        atomic_groups = {
            normalize_revision_group(value)
            for value in method_rows[group_column]
            if pd.notna(value) and str(value).strip()
        }
        atomic_groups &= {REVISION_GROUP_1, REVISION_GROUP_2, REVISION_GROUP_3}
        if len(atomic_groups) != 1:
            continue
        atomic_group = next(iter(atomic_groups))
        significant_smells = {
            smell
            for value in method_rows["smells"]
            for smell in str(value).split()
            if smell in SIGNIFICANT_SMELLS
        }
        for link in method_rows.itertuples(index=False):
            from_revision = valid_age(getattr(link, from_revision_column))
            to_revision = valid_age(getattr(link, to_revision_column))
            rows.append(
                {
                    "project": project,
                    "url": url,
                    "age": ages[0] if ages else pd.NA,
                    "loc_init_size": sizes[0] if sizes else "",
                    "ch_diff": from_revision if from_revision is not None else pd.NA,
                    "ch_diff_delta": (
                        from_revision - to_revision
                        if from_revision is not None and to_revision is not None
                        else pd.NA
                    ),
                    "sig_smells_n": len(significant_smells),
                    "NTR": int(atomic_group == REVISION_GROUP_1),
                    "MTR": int(atomic_group in {REVISION_GROUP_2, REVISION_GROUP_3}),
                    "HTR": int(atomic_group == REVISION_GROUP_3),
                }
            )

    output_df = pd.DataFrame(rows, columns=OUTPUT_COLUMNS)
    if not output_df.empty:
        for column in ("age", "ch_diff", "ch_diff_delta", "sig_smells_n"):
            output_df[column] = pd.array(output_df[column], dtype="Int64")
    return output_df


def combined_group_frame(frames: list[pd.DataFrame], group: str) -> pd.DataFrame:
    candidates = []
    for frame in frames:
        required = {*COMBINED_OUTPUT_COLUMNS, group}
        if not required.issubset(frame.columns):
            continue
        selected = frame[pd.to_numeric(frame[group], errors="coerce").eq(1)][
            COMBINED_OUTPUT_COLUMNS
        ].copy()
        selected["age"] = pd.to_numeric(selected["age"], errors="coerce")
        candidates.append(selected.dropna(subset=["age"]))
    if not candidates:
        return pd.DataFrame(columns=COMBINED_OUTPUT_COLUMNS)

    combined = pd.concat(candidates, ignore_index=True)
    combined = combined[combined["url"].astype(str).str.len().gt(0) & combined["age"].ge(0)].copy()
    combined = combined[COMBINED_OUTPUT_COLUMNS].reset_index(drop=True)
    for column in ("age", "ch_diff", "ch_diff_delta", "sig_smells_n"):
        combined[column] = pd.array(pd.to_numeric(combined[column], errors="coerce"), dtype="Int64")
    return combined


def write_combined_group_files(
    experiment_directory: Path,
    strategy: str,
    tool: str,
    smell_detector: str,
) -> None:
    project_output_dir = output_directory(experiment_directory, strategy, tool, smell_detector)
    frames = [
        pd.read_csv(csv_file, keep_default_na=False, na_filter=False, low_memory=False)
        for csv_file in sorted(project_output_dir.glob("*.csv"))
    ]
    combined_dir = (
        experiment_directory
        / OUTPUT_DIRECTORY_NAME
        / strategy
        / tool
        / f"{smell_detector}--all"
    )
    os.makedirs(combined_dir, exist_ok=True)
    for group in COMBINED_GROUPS:
        combined_group_frame(frames, group).to_csv(combined_dir / f"{group}.csv", index=False)


def output_directory(
    experiment_directory: Path,
    strategy: str,
    tool: str,
    smell_detector: str,
) -> Path:
    return experiment_directory / OUTPUT_DIRECTORY_NAME / strategy / tool / smell_detector


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    stats = GenerationStats("t2p_test_method_age_revision_group")
    experiment_directory = resolve_experiment_paths(
        getattr(args, "workspace_directory", None),
        args.experiment_name,
    ).experiment_directory
    selected_tools, selected_projects, selected_strategies = resolve_experiment_filters(
        tools=args.tools,
        projects=args.projects,
        strategies=args.strategies,
    )
    selected_revision_types = select_revision_columns(
        CHANGE_COLUMNS,
        resolve_revision_types(args.revision_types) or [],
        preferred_order=CHANGE_COLUMNS,
        include_extra=False,
    )
    if not selected_revision_types:
        warnings.warn("No revision types selected; nothing to generate.")
        stats.print_summary()
        return
    if len(selected_revision_types) != 1:
        warnings.warn(
            "Exactly one revision type must be selected because revision-group output filenames "
            "do not include the revision type."
        )
        stats.print_summary()
        return

    smell_detector = resolve_smell_detector(args.smell_detector)
    input_root = experiment_directory / INPUT_DIRECTORY_NAME
    if not input_root.exists():
        warnings.warn(f"Directory not found, skipping: {input_root}")
        stats.print_summary()
        return

    strategies = select_named_items(
        util.sorted_directory_names(input_root),
        selected_strategies,
        item_label="strategy",
    )
    for strategy in strategies:
        strategy_dir = input_root / strategy
        tools = select_named_items(
            util.sorted_directory_names(strategy_dir),
            selected_tools,
            item_label="tool",
        )
        for tool in tools:
            input_dir = strategy_dir / tool / smell_detector
            if not input_dir.exists():
                warnings.warn(f"Directory not found, skipping: {input_dir}")
                continue
            project_files = list_csv_files(input_dir, selected_projects, strict=False)
            for project_file in project_files:
                project = project_file.stem
                revision_df = pd.read_csv(project_file, keep_default_na=False, na_filter=False, low_memory=False)
                for revision_type in selected_revision_types:
                    output_file = output_directory(
                        experiment_directory,
                        strategy,
                        tool,
                        smell_detector,
                    ) / f"{project}.csv"
                    group_column = f"rg_{revision_type}"
                    if len(revision_df) < args.min_t2p_links:
                        unlink_stale_output(
                            output_file,
                            reason=(
                                f"Skipping project={project}: t2p_links={len(revision_df)} is below "
                                f"min_t2p_links={args.min_t2p_links}"
                            ),
                            stats=stats,
                        )
                        continue
                    if group_column not in revision_df.columns:
                        unlink_stale_output(
                            output_file,
                            reason=f"Skipping project={project}: missing required column: {group_column}",
                            stats=stats,
                        )
                        continue
                    if not should_generate(
                        output_file,
                        replace=args.replace,
                        label=f"{project} [{strategy}/{tool}/{smell_detector}/{revision_type}]",
                        stats=stats,
                    ):
                        continue
                    try:
                        output_df = method_age_revision_group_frame(
                            revision_df,
                            project=project,
                            revision_type=revision_type,
                        )
                    except ValueError as exc:
                        unlink_stale_output(
                            output_file,
                            reason=f"Skipping project={project}: {exc}",
                            stats=stats,
                        )
                        continue
                    if output_df.empty:
                        unlink_stale_output(
                            output_file,
                            reason=f"Skipping project={project}: generated frame is empty",
                            stats=stats,
                        )
                        stats.record_empty_output()
                        continue

                    os.makedirs(output_file.parent, exist_ok=True)
                    output_df.to_csv(output_file, index=False)
                    stats.record_write(len(output_df))
                    print(
                        f"project={project}, strategy={strategy}, tool={tool}, "
                        f"smell_detector={smell_detector}, revision_type={revision_type}: "
                        f"methods={len(output_df)}"
                    )
            write_combined_group_files(
                experiment_directory,
                strategy,
                tool,
                smell_detector,
            )
    stats.print_summary()


if __name__ == "__main__":
    main()
