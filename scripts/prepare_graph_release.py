"""Validate a canonical bundle and create its checksum-pinned graph declaration."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Literal, cast

from app.build_pipeline import prepare_graph_release


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--id", required=True)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--coverage-label", required=True)
    parser.add_argument("--coverage-note", required=True)
    parser.add_argument(
        "--use-scope", choices=("demo", "pilot", "operational"), required=True
    )
    parser.add_argument("--approval-reference")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    result = prepare_graph_release(
        Path(__file__).parents[1],
        declaration_id=args.id,
        input_path=args.input,
        output_path=args.output,
        declaration_path=args.manifest,
        coverage_label=args.coverage_label,
        coverage_note=args.coverage_note,
        use_scope=cast(Literal["demo", "pilot", "operational"], args.use_scope),
        approval_reference=args.approval_reference,
        overwrite=args.force,
    )
    print(result.model_dump_json())


if __name__ == "__main__":
    main()
