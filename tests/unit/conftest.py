import copy
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session")
def demo_baseline() -> dict:
    """The repository's real accepted demo results (baselines/demo-baseline.json)."""
    return json.loads((ROOT / "baselines" / "demo-baseline.json").read_text(encoding="utf-8"))


@pytest.fixture
def make_run(demo_baseline):
    """Create a run folder from the demo baseline, with its own id, start time and project."""

    def make(runs_dir: Path, run_id: str, started_at: str, project="demo", events=True, edit=None):
        results = copy.deepcopy(demo_baseline)
        results["run_id"] = run_id
        results["metadata"].update(started_at=started_at, project=project)
        if edit:
            edit(results)
        run_dir = runs_dir / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "results.json").write_text(json.dumps(results), encoding="utf-8")
        if events:
            lines = [
                {"event_id": f"e{i}", "run_id": run_id, "scenario_id": sid, "trial": 1}
                | {"event_type": "scenario_start"}
                for i, sid in enumerate(["AG-001", "AG-002"])
            ]
            text = "\n".join(json.dumps(e) for e in lines) + "\n"
            (run_dir / "events.jsonl").write_text(text, encoding="utf-8")
        return results

    return make
