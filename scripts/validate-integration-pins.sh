#!/bin/sh
# Local syntax/tests only. Never invoke deployment tasks or the real inventory.
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT HUP INT TERM
mkdir -p "$scratch/home" "$scratch/ansible-local"
printf '[defaults]\nlocal_tmp = %s/ansible-local\n' "$scratch" > "$scratch/ansible.cfg"
cd "$root/deployment"
# An empty environment prevents inherited inventory/vault/plugin settings.
env -i PATH="$PATH" HOME="$scratch/home" \
  ANSIBLE_CONFIG="$scratch/ansible.cfg" \
  ansible-playbook --syntax-check -i 'homeassistant,' --connection=local config.yaml
# Existing locked dependencies are prerequisites; no downloads or unlocked fallback.
env -i PATH="$PATH" HOME="$scratch/home" TMPDIR="$scratch" \
  UV_OFFLINE=1 UV_PYTHON_DOWNLOADS=never \
  uv run --locked --group dev env PYTHONPATH=files python -m pytest -q \
    tests/test_ha_core_preflight.py \
    tests/test_solis_timeout_patch.py \
    tests/test_solis_component_config.py \
    tests/test_octopus_fused_day_rates.py \
    tests/test_car_battery_automation.py \
    files/custom_components/house_battery_control/tests/test_solis.py
cd "$root"
git diff --check
