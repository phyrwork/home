"""Run only the Core preflight in a local Ansible play with a stub HA CLI."""

import json
import os
from pathlib import Path
import subprocess
import sys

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
def test_integration_install_requires_compatible_installed_core(tmp_path, core_info, allowed):
    deployment = yaml.safe_load(
        (Path(__file__).parents[1] / "config.yaml").read_text()
    )[0]
    probe, preflight = deployment["pre_tasks"][:2]
    assert probe["ansible.builtin.command"] == "ha core info --raw-json"
    assert "ansible.builtin.assert" in preflight

    # Only the synthetic HA command can resolve in the task's PATH.
    (tmp_path / "core-info.json").write_text(json.dumps({"result": "ok", "data": core_info}))
    stub = tmp_path / "ha"
    stub.write_text(
        '#!/bin/sh\n'
        '[ "$*" = "core info --raw-json" ] || exit 2\n'
        'exec /bin/cat "${0%/*}/core-info.json"\n'
    )
    stub.chmod(0o700)

    continuation = tmp_path / "reached-install"
    playbook = tmp_path / "preflight.yaml"
    playbook.write_text(yaml.safe_dump([{
        "hosts": "localhost",
        "gather_facts": False,
        "vars": {"ansible_python_interpreter": sys.executable},
        "environment": {"PATH": str(tmp_path)},
        "pre_tasks": [probe, preflight],
        "tasks": [{
            "ansible.builtin.copy": {"content": "reached", "dest": str(continuation)}
        }],
    }]))

    config = tmp_path / "ansible.cfg"
    config.write_text(
        f"[defaults]\nlocal_tmp = {tmp_path}/local-tmp\nremote_tmp = {tmp_path}/remote-tmp\n"
    )
    result = subprocess.run(
        ["ansible-playbook", "-i", "localhost,", "--connection=local", playbook.name],
        cwd=tmp_path,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "TMPDIR": str(tmp_path),
            "ANSIBLE_CONFIG": str(config),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    output = result.stdout + result.stderr
    assert (result.returncode == 0) is allowed, output
    assert continuation.exists() is allowed, output
    if not allowed:
        assert "required before installing the pinned integrations" in output
