"""The model reads every tool result, so results must stay small."""

import dataclasses
import json

import pytest

from conftest import run_with_client


@pytest.mark.parametrize("dry_run", [False, True])
def test_results_do_not_include_the_shell_commands(runner, dry_run):
    runner.settings = dataclasses.replace(runner.settings, dry_run=dry_run)
    results = {}

    async def scenario(call):
        results["move"] = await call("move_forward", duration_s=0.05)
        results["sequence"] = await call(
            "run_sequence",
            steps=[{"action": "move_forward", "duration_s": 0.05}, {"action": "stop"}],
        )

    run_with_client(scenario)

    assert results["move"]["ok"] and results["sequence"]["ok"]
    assert "tacho-motor" not in json.dumps(results)
    assert len(json.dumps(results["move"])) < 500
