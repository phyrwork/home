"""Evaluate the deployment preflight against synthetic Core info responses."""

import json
from pathlib import Path

from jinja2 import Environment, StrictUndefined
from packaging.version import Version
import pytest
import yaml


@pytest.mark.parametrize(
    ("core_info", "allowed"),
    [
        ({"version": "2026.11.9", "version_latest": "2026.12.0"}, False),
        ({"version": "2026.12.0b1"}, False),
        ({"version": "2026.12.0"}, True),
        ({"version": "2026.12.1"}, True),
        ({}, False),
    ],
)
def test_integration_install_requires_compatible_installed_core(core_info, allowed):
    play = yaml.safe_load(
        (Path(__file__).parents[1] / "config.yaml").read_text()
    )[0]
    probe, preflight = play["pre_tasks"][:2]
    assert probe["ansible.builtin.command"] == "ha core info --raw-json"
    assert probe["changed_when"] is False
    assert "when" not in preflight

    # Ansible's pep440 version test uses packaging.Version for comparison.
    def version_at_least(actual, minimum, operator, *, version_type):
        assert operator == ">="
        assert version_type == "pep440"
        return Version(actual) >= Version(minimum)

    env = Environment(undefined=StrictUndefined)
    env.filters["from_json"] = json.loads
    env.tests["version"] = version_at_least
    values = dict(preflight["vars"])
    values["ha_core_info"] = {
        "stdout": json.dumps({"result": "ok", "data": core_info}),
    }
    values["installed_ha_core"] = env.from_string(
        values["installed_ha_core"]
    ).render(values)
    assert all(
        env.compile_expression(condition)(values)
        for condition in preflight["ansible.builtin.assert"]["that"]
    ) is allowed
