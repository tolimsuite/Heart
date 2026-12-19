"""Run the production configuration preflight from the current environment."""

from __future__ import annotations

import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.config.preflight import evaluate_production_preflight  # noqa: E402
from app.core.config.settings import get_settings  # noqa: E402


def main() -> int:
    report = evaluate_production_preflight(get_settings())
    print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2))
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

