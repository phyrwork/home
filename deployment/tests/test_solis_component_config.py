"""Deployment contract for the pinned Solis Inverter component."""

from pathlib import Path

import yaml


DEPLOYMENT_ROOT = Path(__file__).parents[1]


def test_solis_inverter_uses_pristine_pinned_release_without_overlay() -> None:
    roles = yaml.safe_load((DEPLOYMENT_ROOT / "config.yaml").read_text())[0]["roles"]
    components = [role["vars"] for role in roles if role["role"] == "custom_component"]
    solis, = [component for component in components if component["component_domain"] == "solis"]
    assert solis["component_full_name"] == "hultenvp/solis-sensor"
    assert solis["component_version"].startswith("v")
    assert "component_source_revision" not in solis
    assert "component_overlay_dir" not in solis


def test_custom_component_source_identity_includes_optional_revision() -> None:
    role = (
        DEPLOYMENT_ROOT / "roles" / "custom_component" / "tasks" / "main.yaml"
    ).read_text()

    assert "component_source_revision is defined" in role
    assert "'#' ~ component_source_revision" in role
