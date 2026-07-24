import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.data_contracts import ImportRegistry, load_bundle


def main() -> None:
    bundle = load_bundle(Path("data/demo/north-central-demo.v1.json"))
    outcome = ImportRegistry().import_bundle(bundle)
    print(f"{outcome.status}: {bundle.dataset.dataset.id} ({outcome.content_hash})")
    for issue in outcome.report.issues:
        print(f"{issue.severity}: {issue.code}: {issue.message}")
    if not outcome.report.is_valid:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
