"""Guard and source contract for the reviewed, default-only telemetry patch."""

import ast
import hashlib
import json
from pathlib import Path
import re
import textwrap

import yaml
from jinja2 import Environment, StrictUndefined

ROOT = Path(__file__).parents[1]
FIXTURE = Path(__file__).parent / 'fixtures/solis-timeout'


def _patch():
    tasks = yaml.safe_load((ROOT / 'roles/custom_component/tasks/main.yaml').read_text())
    return next(t for t in tasks if t['name'] == 'Allow slow SolisCloud telemetry responses')


def _accepted(source):
    guard = _patch()['block'][1]['ansible.builtin.assert']['that'][0]
    return Environment(undefined=StrictUndefined).compile_expression(guard)(
        solis_timeout_source={'stat': {'checksum': hashlib.sha256(source).hexdigest()}}
    )


def test_timeout_patch_accepts_reviewed_source_is_idempotent_and_rejects_drift():
    patch = _patch()
    assert patch['when'] == "component_domain == 'solis'"
    before, _guard, mutation, validation = patch['block']
    assert before['ansible.builtin.stat']['checksum_algorithm'] == 'sha256'
    assert before['ansible.builtin.stat']['path'].endswith('/solis/const.py')
    edit = mutation['ansible.builtin.replace']
    assert edit['path'] == before['ansible.builtin.stat']['path']
    source = (FIXTURE / 'const.py.txt').read_bytes()
    assert _accepted(source)
    result = re.sub(edit['regexp'], edit['replace'], source.decode(), flags=re.MULTILINE)
    assert result == source.decode().replace('DEFAULT_REQUEST_TIMEOUT = 30\n', 'DEFAULT_REQUEST_TIMEOUT = 45\n')
    assert _accepted(result.encode())
    assert re.sub(edit['regexp'], edit['replace'], result, flags=re.MULTILINE) == result
    assert not _accepted(source + b'\n# unfamiliar upstream content\n')
    assert mutation['notify'] == 'restart ha'
    assert validation['ansible.builtin.command'] == 'ha core check'
    assert validation['when'] == 'solis_timeout_patch.changed'


def test_reviewed_timeout_source_contract_preserves_explicit_and_persisted_options():
    # Source excerpts are data: parse their structure without importing/executing
    # upstream code. Setup assigns fallback, then overrides it from entry.data;
    # options use explicit input, persisted data, fallback in that order.
    source = json.loads((FIXTURE / 'precedence.json').read_text())
    setup = ast.parse(textwrap.dedent(source['setup'])).body
    assert ast.unparse(setup[0]) == 'request_timeout = DEFAULT_REQUEST_TIMEOUT'
    override = setup[1]
    assert isinstance(override, ast.Try)
    assert ast.unparse(override.body[0]) == 'request_timeout = config[CONF_REQUEST_TIMEOUT]'
    assert len(override.handlers) == 1
    assert ast.unparse(override.handlers[0].type) == 'KeyError'
    assert isinstance(override.handlers[0].body[0], ast.Pass)
    options = ast.parse(textwrap.dedent(source['options'])).body[0]
    assert ast.unparse(options) == (
        'updated_config[CONF_REQUEST_TIMEOUT] = user_input.get(CONF_REQUEST_TIMEOUT, '
        'updated_config.get(CONF_REQUEST_TIMEOUT, DEFAULT_REQUEST_TIMEOUT))'
    )
    constructor = ast.parse(textwrap.dedent(source['constructor'])).body[0].value
    assert isinstance(constructor, ast.Call)
    assert ast.unparse(constructor.func) == 'SoliscloudConfig'
    assert ast.unparse(constructor.args[-1]) == 'request_timeout'
    assert source['dispatch'] == [
        'timeout = ClientTimeout(total=self.config.request_timeout)',
        'async with async_timeout.timeout(self.config.request_timeout):',
    ] * 2


def test_patched_default_is_45():
    edit = _patch()['block'][2]['ansible.builtin.replace']
    source = (FIXTURE / 'const.py.txt').read_text()
    patched = re.sub(edit['regexp'], edit['replace'], source, flags=re.MULTILINE)
    assignment = next(
        node for node in ast.parse(patched).body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == 'DEFAULT_REQUEST_TIMEOUT'
    )
    assert ast.literal_eval(assignment.value) == 45
