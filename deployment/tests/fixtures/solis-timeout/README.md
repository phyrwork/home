# Reviewed telemetry timeout source data

`const.py.txt` is the unmodified Apache-2.0 licensed `const.py` from
[hultenvp/solis-sensor v4.0.4](https://github.com/hultenvp/solis-sensor/blob/v4.0.4/custom_components/solis/const.py).
It is byte-identical to the previously pinned v4.0.3 file. Its complete bytes are needed to
test the actual deployment SHA-256 guard. The upstream LICENSE is included.

`precedence.json` contains minimal reviewed excerpts from `__init__.py`,
`config_flow.py` and `soliscloud_api.py` at the same tag. Tests parse these as
source data; never import or execute the fixture. The maintenance ledger records
hash derivation and the constructor/request-dispatch trace. When upgrading,
review upstream source again rather than updating a fixture to satisfy a test.
