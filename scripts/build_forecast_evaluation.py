"""Train deterministic offline baselines and write a versioned evaluation artifact."""

from __future__ import annotations

import argparse
from pathlib import Path

from app.data_contracts import load_forecast_features
from app.forecast_training import train_evaluation

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FEATURES = (
    PROJECT_ROOT / "data" / "demo" / "north-central-forecast-features.v2.json"
)
DEFAULT_OUTPUT = (
    PROJECT_ROOT / "data" / "demo" / "north-central-forecast-evaluation.v2.json"
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", type=Path, default=DEFAULT_FEATURES)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(PROJECT_ROOT):
        raise SystemExit("--output must stay inside the project root")
    if output.exists() and not args.force:
        raise SystemExit("output already exists; pass --force to replace")

    evaluation = train_evaluation(load_forecast_features(args.features))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(evaluation.model_dump_json(indent=2) + "\n", encoding="utf-8")
    print(
        f"wrote {output} with {len(evaluation.holdout)} holdout predictions "
        f"and registry {evaluation.registry.version}"
    )


if __name__ == "__main__":
    main()
