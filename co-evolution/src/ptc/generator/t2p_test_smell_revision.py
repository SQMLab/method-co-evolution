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
    resolve_experiment_paths,
    resolve_revision_types,
    resolve_smell_detector,
    select_named_items,
    select_revision_columns,
)
from ptc.constants import MethodChangeType
from ptc.generator.run_stats import GenerationStats, should_generate, unlink_stale_output
from ptc.generator.t2p_test_smell_loc_group import fixed_loc_size, valid_loc

CHANGE_COLUMNS = [
    "ch_all",
    "ch_diff",
    *[f"ch_{change_type.name.lower()}" for change_type in MethodChangeType],
]

DEFAULT_MIN_T2P_REVISION = 5
OUTPUT_DIRECTORY_NAME = "t2p-test-smell-with-revision"

REVISION_GROUP_1 = "NTR"
REVISION_GROUP_2 = "ATR"
REVISION_GROUP_3 = "HTR"
REVISION_GROUP_ORDER = [REVISION_GROUP_1, REVISION_GROUP_2, REVISION_GROUP_3]
REVISION_GROUP_LABELS = {
    REVISION_GROUP_1: "Normal Test Revision (NTR)",
    REVISION_GROUP_2: "Average Test Revision (ATR)",
    REVISION_GROUP_3: "High Test Revision (HTR)",
}
REVISION_GROUP_ALIASES = {
    "AHTR": "MTR",
    "MHTR": "MTR",
}
METHOD_METADATA_COLUMNS = [
    "from_age",
    "to_age",
    "from_loc_init",
    "to_loc_init",
    "from_loc_init_size",
    "to_loc_init_size",
]


def normalize_revision_group(group: str) -> str:
    normalized = str(group).strip()
    return REVISION_GROUP_ALIASES.get(normalized, normalized)


def build_parser():
    parser = build_experiment_parser(
        "Generate linked test smell rows with test-production revision groups.",
        include_revision_types=True,
        include_smell_detector=True,
        include_replace=True,
        projects_help="Comma-separated project names to process. Defaults to ME_PROJECTS.",
        strategies_help="Comma-separated strategy names to process. Defaults to ME_STRATEGIES.",
        revision_types_help="Comma-separated revision types to include. Defaults to ME_REVISION_TYPES.",
    )
    parser.add_argument(
        "--min-t2p-revision",
        dest="min_t2p_revision",
        type=non_negative_int,
        default=DEFAULT_MIN_T2P_REVISION,
        help=f"Minimum test-production revision delta for {REVISION_GROUP_3}. Defaults to {DEFAULT_MIN_T2P_REVISION}.",
    )
    return parser


def assign_revision_group(
    test_revision: int | float,
    production_revision: int | float,
    *,
    min_t2p_revision: int = DEFAULT_MIN_T2P_REVISION,
) -> str:
    revision_delta = test_revision - production_revision
    if test_revision <= production_revision:
        return REVISION_GROUP_1
    if revision_delta >= min_t2p_revision:
        return REVISION_GROUP_3
    return REVISION_GROUP_2


def smell_summary(smell_df: pd.DataFrame) -> pd.DataFrame:
    if smell_df.empty:
        return pd.DataFrame(columns=["from_url", "smells"])

    if "url" not in smell_df.columns or "smell" not in smell_df.columns:
        raise ValueError("Test smell CSV must include 'url' and 'smell' columns.")

    rows = []
    for url, group in smell_df.groupby("url", sort=False):
        smells = sorted({str(smell) for smell in group["smell"].dropna() if str(smell)})
        rows.append({"from_url": url, "smells": " ".join(smells)})
    return pd.DataFrame(rows, columns=["from_url", "smells"])


def smell_file_path(
    experiment_directory: Path,
    smell_detector: str,
    strategy: str,
    project: str,
) -> Path:
    return experiment_directory / "test-smell" / smell_detector / strategy / f"{project}.csv"


def read_smell_file(
    experiment_directory: Path,
    smell_detector: str,
    strategy: str,
    project: str,
) -> pd.DataFrame:
    smell_file = smell_file_path(experiment_directory, smell_detector, strategy, project)
    if not smell_file.exists():
        raise FileNotFoundError(f"Test smell CSV not found: {smell_file}")
    return pd.read_csv(smell_file, keep_default_na=False, na_filter=False)


def selected_complete_revision_types(project_df: pd.DataFrame, revision_types: list[str]) -> list[str]:
    return [
        revision_type
        for revision_type in revision_types
        if f"from_{revision_type}" in project_df.columns and f"to_{revision_type}" in project_df.columns
    ]


def valid_age(value) -> int | None:
    try:
        age = int(float(str(value)))
    except (TypeError, ValueError):
        return None
    return age if age >= 0 else None


def method_metadata_frame(history_df: pd.DataFrame | None) -> pd.DataFrame:
    columns = ["url", "age", "loc_init"]
    if history_df is None or history_df.empty or "url" not in history_df.columns:
        return pd.DataFrame(columns=columns)

    metadata_by_url: dict[str, dict] = {}
    for row in history_df.to_dict("records"):
        url = str(row.get("url") or "")
        if not url:
            continue
        metadata = metadata_by_url.setdefault(url, {"url": url, "age": None, "loc_init": None})
        if metadata["age"] is None:
            metadata["age"] = valid_age(row.get("age"))
        if metadata["loc_init"] is None:
            metadata["loc_init"] = valid_loc(row.get("loc_init"))

    frame = pd.DataFrame(metadata_by_url.values(), columns=columns)
    for column in ("age", "loc_init"):
        frame[column] = pd.array(frame[column], dtype="Int64")
    return frame


def add_method_metadata(project_df: pd.DataFrame, history_df: pd.DataFrame | None) -> pd.DataFrame:
    output_df = project_df.copy()
    metadata = method_metadata_frame(history_df)
    for side in ("from", "to"):
        side_metadata = metadata.rename(
            columns={
                "url": f"{side}_url",
                "age": f"{side}_age",
                "loc_init": f"{side}_loc_init",
            }
        )
        output_df = output_df.merge(side_metadata, on=f"{side}_url", how="left")
        age_column = f"{side}_age"
        loc_column = f"{side}_loc_init"
        size_column = f"{side}_loc_init_size"
        output_df[age_column] = pd.array(output_df[age_column], dtype="Int64")
        output_df[loc_column] = pd.array(output_df[loc_column], dtype="Int64")
        output_df[size_column] = output_df[loc_column].map(
            lambda loc: fixed_loc_size(int(loc)) if pd.notna(loc) else ""
        )
    return output_df


def build_project_frame(
    project_df: pd.DataFrame,
    smell_df: pd.DataFrame,
    revision_types: list[str],
    *,
    project: str,
    min_t2p_revision: int,
    history_df: pd.DataFrame | None = None,
) -> pd.DataFrame:
    complete_revision_types = selected_complete_revision_types(project_df, revision_types)
    output_columns = [
        "project",
        "from_url",
        "to_url",
        *METHOD_METADATA_COLUMNS,
        *[
            prefixed_column
            for revision_type in complete_revision_types
            for prefixed_column in (f"from_{revision_type}", f"to_{revision_type}")
        ],
        "smells",
        *[f"rg_{revision_type}" for revision_type in complete_revision_types],
    ]
    if not complete_revision_types:
        return pd.DataFrame(columns=output_columns)

    missing_base_columns = [column for column in ["from_url", "to_url"] if column not in project_df.columns]
    if missing_base_columns:
        raise ValueError(f"Missing required column(s): {', '.join(missing_base_columns)}")

    output_df = add_method_metadata(project_df, history_df)
    output_df["project"] = project
    output_df = output_df.merge(smell_summary(smell_df), on="from_url", how="left")
    output_df["smells"] = output_df["smells"].fillna("")

    for revision_type in complete_revision_types:
        from_column = f"from_{revision_type}"
        to_column = f"to_{revision_type}"
        group_column = f"rg_{revision_type}"
        pair_df = output_df[[from_column, to_column]].apply(pd.to_numeric, errors="coerce")
        valid_mask = pair_df[from_column].notna() & pair_df[to_column].notna()
        output_df[group_column] = ""
        output_df.loc[valid_mask, group_column] = [
            assign_revision_group(
                test_revision,
                production_revision,
                min_t2p_revision=min_t2p_revision,
            )
            for test_revision, production_revision in zip(
                pair_df.loc[valid_mask, from_column],
                pair_df.loc[valid_mask, to_column],
            )
        ]

    return output_df[output_columns].copy()


def output_directory(experiment_directory: Path, strategy: str, tool: str, smell_detector: str) -> Path:
    return experiment_directory / OUTPUT_DIRECTORY_NAME / strategy / tool / smell_detector


def process_strategy(
    project_files: list[Path],
    *,
    experiment_directory: Path,
    output_dir: Path,
    tool: str,
    strategy: str,
    smell_detector: str,
    revision_types: list[str],
    min_t2p_revision: int,
    replace: bool,
    stats: GenerationStats,
) -> None:
    for project_file in project_files:
        project = project_file.stem
        output_file = output_dir / f"{project}.csv"
        smell_file = smell_file_path(experiment_directory, smell_detector, strategy, project)
        if not smell_file.exists():
            unlink_stale_output(
                output_file,
                reason=(
                    f"Skipping project={project}, tool={tool}, strategy={strategy}, "
                    f"smell_detector={smell_detector}: Test smell CSV not found: {smell_file}"
                ),
                stats=stats,
            )
            continue
        project_df = pd.read_csv(project_file, keep_default_na=False, na_filter=False)

        missing_base_columns = [column for column in ["from_url", "to_url"] if column not in project_df.columns]
        if missing_base_columns:
            unlink_stale_output(
                output_file,
                reason=(
                    f"Skipping project={project}, tool={tool}, strategy={strategy}: "
                    f"missing required column(s): {', '.join(missing_base_columns)}"
                ),
                stats=stats,
            )
            continue

        missing_revision_types = [
            revision_type
            for revision_type in revision_types
            if f"from_{revision_type}" not in project_df.columns or f"to_{revision_type}" not in project_df.columns
        ]
        if missing_revision_types:
            warnings.warn(
                f"Skipping missing revision type(s) for project={project}, tool={tool}, strategy={strategy}: "
                f"{', '.join(missing_revision_types)}."
            )
        complete_revision_types = selected_complete_revision_types(project_df, revision_types)
        if not complete_revision_types:
            unlink_stale_output(
                output_file,
                reason=(
                    f"Skipping project={project}, tool={tool}, strategy={strategy}: "
                    "no selected revision types have both from/to columns"
                ),
                stats=stats,
            )
            continue

        if not should_generate(
            output_file,
            replace=replace,
            label=f"{project} [{tool}/{strategy}/{smell_detector}]",
            stats=stats,
        ):
            continue

        print(f"Processing: {project} [{tool}/{strategy}/{smell_detector}]")
        smell_df = read_smell_file(experiment_directory, smell_detector, strategy, project)
        history_file = experiment_directory / "method-history" / tool / f"{project}.csv"
        history_df = None
        if not history_file.exists():
            warnings.warn(f"Method-history CSV not found; metadata will be blank: {history_file}")
        else:
            history_df = pd.read_csv(history_file, keep_default_na=False, na_filter=False, low_memory=False)
            missing_history_columns = [
                column for column in ["url", "age", "loc_init"] if column not in history_df.columns
            ]
            if missing_history_columns:
                warnings.warn(
                    f"Method-history CSV {history_file} is missing column(s); corresponding metadata will be blank: "
                    f"{', '.join(missing_history_columns)}"
                )

        try:
            output_df = build_project_frame(
                project_df,
                smell_df,
                complete_revision_types,
                project=project,
                min_t2p_revision=min_t2p_revision,
                history_df=history_df,
            )
        except ValueError as exc:
            unlink_stale_output(
                output_file,
                reason=f"Skipping project={project}, tool={tool}, strategy={strategy}: {exc}",
                stats=stats,
            )
            continue
        if output_df.empty:
            unlink_stale_output(
                output_file,
                reason=f"Skipping project={project}, tool={tool}, strategy={strategy}: generated frame is empty",
                stats=stats,
            )
            stats.record_empty_output()
            continue

        os.makedirs(output_file.parent, exist_ok=True)
        output_df.to_csv(output_file, index=False)
        stats.record_write(len(output_df))
        print(
            f"project={project}, tool={tool}, strategy={strategy}, smell_detector={smell_detector}: "
            f"rows={len(output_df)}, revisions={','.join(complete_revision_types)}"
        )


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    stats = GenerationStats("t2p_test_smell_revision")
    experiment_directory = resolve_experiment_paths(
        getattr(args, "workspace_directory", None),
        args.experiment_name,
    ).experiment_directory
    selected_tools, selected_projects, selected_strategies = resolve_experiment_filters(
        tools=args.tools,
        projects=args.projects,
        strategies=args.strategies,
    )
    selected_revision_types = resolve_revision_types(args.revision_types) or []
    selected_revision_types = select_revision_columns(
        CHANGE_COLUMNS,
        selected_revision_types,
        preferred_order=CHANGE_COLUMNS,
        include_extra=False,
    )
    if not selected_revision_types:
        warnings.warn("No revision types selected; nothing to generate.")
        return

    smell_detector = resolve_smell_detector(args.smell_detector)
    t2p_change_dir = experiment_directory / "t2p-change"
    if not t2p_change_dir.exists():
        warnings.warn(f"Directory not found, skipping: {t2p_change_dir}")
        stats.print_summary()
        return

    tools = select_named_items(util.sorted_directory_names(t2p_change_dir), selected_tools, item_label="tool")
    for tool in tools:
        tool_dir = t2p_change_dir / tool
        strategies = select_named_items(
            util.sorted_directory_names(tool_dir),
            selected_strategies,
            item_label="strategy",
        )
        for strategy in strategies:
            input_dir = tool_dir / strategy
            project_files = list_csv_files(input_dir, selected_projects, strict=False)
            if not project_files:
                warnings.warn(f"No csv files found, skipping: {input_dir}")
                continue
            process_strategy(
                project_files,
                experiment_directory=experiment_directory,
                output_dir=output_directory(experiment_directory, strategy, tool, smell_detector),
                tool=tool,
                strategy=strategy,
                smell_detector=smell_detector,
                revision_types=selected_revision_types,
                min_t2p_revision=args.min_t2p_revision,
                replace=args.replace,
                stats=stats,
            )
    stats.print_summary()


if __name__ == "__main__":
    main()
