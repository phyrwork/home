# Integration refresh review — December 2026

Status: **draft for independent review and the human merge gate**.
All eleven declarations were checked against current public upstream releases;
eight versions advance and three remain at their latest stable tags.
`deployment/config.yaml` remains the sole pin owner; this ledger is descriptive.

Base: `b17461fc6a55bc9db0196150d9d420b2d5c81f31`, fetched again from current
main on completion. This continues the same pilot and draft PR; no other
branch or change was reused. Public release/archive recheck: **2026-12-13
16:07:40–16:07:46 UTC**. The independent recheck completed at 16:07:41–16:07:46 UTC.
Intervening public release pages were also refreshed through the old pins.

## Accepted Solis compatibility boundary

Solis Cloud Control changes storage-mode selection between v2.21.0 and v2.24.0.
In [the old implementation](https://github.com/mkuthan/solis-cloud-control/blob/v2.21.0/custom_components/solis_cloud_control/domain/storage_mode.py),
`set_self_use` and `set_feed_in_priority` preserve bit 11 (peak shaving). In
[the selected implementation](https://github.com/mkuthan/solis-cloud-control/blob/v2.24.0/custom_components/solis_cloud_control/domain/storage_mode.py),
both clear it. The operator expressly accepted this change even if peak shaving
was previously enabled: **peak shaving must never be enabled here**. Live state
is unknown. Verify it is disabled at rollout and remains disabled after operator
mode selection; this is a live acceptance check, not a build blocker.

The current V2 adapter observes storage mode as a read-only prerequisite; its
managed writer includes only slot enable/time/current/SOC entities. No battery
policy, schedule, reserve rule or service argument is changed by this PR. No
compatibility patch is added for the accepted peak-shaving change. All other
battery behaviour remains required to match the commissioned policy at rollout.

## Eleven upstream checks

Drafts, prereleases and releases described by their author as beta are excluded.
The independent reviewer checked all eleven archives/manifests separately; the
builder compared their hashes and manifests with a second download. Git tag
refs were resolved separately from release pages. Archives were inspected as
data, never imported or executed. Public API rate limiting was handled by
reading public release pages, paginating to the old pin, and `git ls-remote`.

| Integration | Old pin | New pin | Release evidence |
| --- | --- | --- | --- |
| HACS | `2.0.5` | `2.0.5` | [release](https://github.com/hacs/integration/releases/tag/2.0.5) · [history](https://github.com/hacs/integration/releases) |
| Local Tuya | `v5.2.5` | `v5.2.5` | [release](https://github.com/rospogrigio/localtuya/releases/tag/v5.2.5) · [history](https://github.com/rospogrigio/localtuya/releases) |
| Octopus Energy | `v19.2.1` | `v19.4.0` | [release](https://github.com/BottlecapDave/HomeAssistant-OctopusEnergy/releases/tag/v19.4.0) · [history](https://github.com/BottlecapDave/HomeAssistant-OctopusEnergy/releases) |
| Solis Inverter | `v4.0.3` | `v4.0.4` | [release](https://github.com/hultenvp/solis-sensor/releases/tag/v4.0.4) · [history](https://github.com/hultenvp/solis-sensor/releases) |
| Solis Cloud Control | `v2.21.0` | `v2.24.0` | [release](https://github.com/mkuthan/solis-cloud-control/releases/tag/v2.24.0) · [history](https://github.com/mkuthan/solis-cloud-control/releases) |
| Pirate Weather | `v1.9.2` | `v1.9.5` | [release](https://github.com/Pirate-Weather/pirate-weather-ha/releases/tag/v1.9.5) · [history](https://github.com/Pirate-Weather/pirate-weather-ha/releases) |
| ZHA Toolkit | `v1.2.2` | `v2.1.0` | [release](https://github.com/mdeweerd/zha-toolkit/releases/tag/v2.1.0) · [history](https://github.com/mdeweerd/zha-toolkit/releases) |
| Anglian Water | `2025.10.0` | `2025.10.0` | [release](https://github.com/Mycrosys-Solutions/haanglianwater/releases/tag/2025.10.0) · [history](https://github.com/Mycrosys-Solutions/haanglianwater/releases) |
| Waste Collection Schedule | `v2.34.2` | `v2.36.0` | [release](https://github.com/mampfes/hacs_waste_collection_schedule/releases/tag/v2.36.0) · [history](https://github.com/mampfes/hacs_waste_collection_schedule/releases) |
| NissanConnect | `v0.8.2` | `v0.9.0` | [release](https://github.com/dan-r/HomeAssistant-NissanConnect/releases/tag/v0.9.0) · [history](https://github.com/dan-r/HomeAssistant-NissanConnect/releases) |
| Versatile Thermostat | `10.4.0` | `12.0.0` | [release](https://github.com/jmcollin78/versatile_thermostat/releases/tag/12.0.0) · [history](https://github.com/jmcollin78/versatile_thermostat/releases) |

ZHA Toolkit v2.1.1 is marked latest/non-prerelease by GitHub but its release
prose explicitly calls it beta; v2.1.0 is selected under the stable-only rule.
The independent reviewer agreed. VTherm 12.1.0 and waste 3.x are prereleases and
excluded. HACS, Local Tuya and Anglian Water remain explicit unchanged rows.

## Archive and prerequisite ledger

For source tarballs the installer selects only
`<archive-root>/custom_components/<domain>` and strips three path components.
Each selected archive has that manifest layout. HACS's actual release ZIP has
`manifest.json` at its root. No selected installation subtree contains links,
absolute paths or parent traversal. VTherm has a development symlink outside
its installation subtree; the role's restricted extraction excludes it.
Hashes describe reviewed downloads; they are not a new installer checksum owner.

### HACS

- [Archive](https://github.com/hacs/integration/releases/download/2.0.5/hacs.zip), SHA-256 `97be6b824a4f38e683728cc6dd72367f6b8bad0a43428b1b3b987a3087adf413`.
- [Tag commit](https://github.com/hacs/integration/commit/c0dfd8b44297c3673c21973e2539375a53687a9c): `c0dfd8b44297c3673c21973e2539375a53687a9c`.
- Manifest domain `hacs`, version `2.0.5`; requirements: `aiogithubapi>=22.10.1`.
- Minimum HA: `2024.4.1 (release ZIP const.py)`. Python minimum is not separately declared in the integration manifest; host and dependency compatibility remain operator prerequisites.

### Local Tuya

- [Archive](https://codeload.github.com/rospogrigio/localtuya/tar.gz/v5.2.5), SHA-256 `210478fa02cf9e1037049f4687987080c099c5a9ee6603235e9ca85567a93c4d`.
- [Tag commit](https://github.com/rospogrigio/localtuya/commit/59c95cd06c2696afc98f6bc52d5fa060f3c517da): `59c95cd06c2696afc98f6bc52d5fa060f3c517da`.
- Manifest domain `localtuya`, version `5.2.3`; requirements: none declared.
- Minimum HA: `2024.1.0` (hacs.json). Python minimum is not separately declared in the integration manifest; host and dependency compatibility remain operator prerequisites.

### Octopus Energy

- [Archive](https://codeload.github.com/BottlecapDave/HomeAssistant-OctopusEnergy/tar.gz/v19.4.0), SHA-256 `dda5683ed5b8523526c83917a6a0478ab6a42c1c12b0f602dccc0861f97421b0`.
- [Tag commit](https://github.com/BottlecapDave/HomeAssistant-OctopusEnergy/commit/85909fe40de3025b16ca1be1f6112e384c98add1): `85909fe40de3025b16ca1be1f6112e384c98add1`.
- Manifest domain `octopus_energy`, version `19.4.0`; requirements: `pydantic`.
- Minimum HA: `2025.11.0` (hacs.json). Python minimum is not separately declared in the integration manifest; host and dependency compatibility remain operator prerequisites.

### Solis Inverter

- [Archive](https://codeload.github.com/hultenvp/solis-sensor/tar.gz/v4.0.4), SHA-256 `de01fb5f694214555b722e4951bc01ecbf507e213e0a04019d522e0770bb64f0`.
- [Tag commit](https://github.com/hultenvp/solis-sensor/commit/9cd9bf75e4b94e04ede927666f6889221810ab63): `9cd9bf75e4b94e04ede927666f6889221810ab63`.
- Manifest domain `solis`, version `4.0.4`; requirements: `aiofiles>=24.1.0`.
- Minimum HA: `2024.9.0` (hacs.json). Python minimum is not separately declared in the integration manifest; host and dependency compatibility remain operator prerequisites.

### Solis Cloud Control

- [Archive](https://codeload.github.com/mkuthan/solis-cloud-control/tar.gz/v2.24.0), SHA-256 `b6da41578d0198a803539a38fd58e263bd82f6f49ad49c90e5da8b5612bc097c`.
- [Tag commit](https://github.com/mkuthan/solis-cloud-control/commit/e3293deafacc9b8accce2eac943dd79f005071a5): `e3293deafacc9b8accce2eac943dd79f005071a5`.
- Manifest domain `solis_cloud_control`, version `999.0.0`; requirements: none declared.
- Minimum HA: `2026.10.4` (hacs.json). Python minimum is not separately declared in the integration manifest; host and dependency compatibility remain operator prerequisites.

### Pirate Weather

- [Archive](https://codeload.github.com/Pirate-Weather/pirate-weather-ha/tar.gz/v1.9.5), SHA-256 `540d9f06b5c6994d81bef72a9b3ebb87c8a495c203382584c0770e9570183049`.
- [Tag commit](https://github.com/Pirate-Weather/pirate-weather-ha/commit/c104b9bca0c284bfa4b512cf495d7b5f0fe762ed): `c104b9bca0c284bfa4b512cf495d7b5f0fe762ed`.
- Manifest domain `pirateweather`, version `1.9.5`; requirements: none declared.
- Minimum HA: `2026.10.0` (hacs.json). Python minimum is not separately declared in the integration manifest; host and dependency compatibility remain operator prerequisites.

### ZHA Toolkit

- [Archive](https://codeload.github.com/mdeweerd/zha-toolkit/tar.gz/v2.1.0), SHA-256 `95b36ac9d2827301fc3c2a7300c770d699d4a57c05b9c7cf73e5a1c0a08ff605`.
- [Tag commit](https://github.com/mdeweerd/zha-toolkit/commit/0b72264136f27ebaba55d842d24ca5410699a270): `0b72264136f27ebaba55d842d24ca5410699a270`.
- Manifest domain `zha_toolkit`, version `1.0.0`; requirements: `aiofiles>=0.4.0`, `pytz>=2016.10`, `zigpy>=2.4.1`.
- Minimum HA: `2026.12.0` (hacs.json). Python minimum is not separately declared in the integration manifest; host and dependency compatibility remain operator prerequisites.

### Anglian Water

- [Archive](https://codeload.github.com/Mycrosys-Solutions/haanglianwater/tar.gz/2025.10.0), SHA-256 `a6936844ce423c9cf2038b54021e79449c726c46e7ae8faf212b3c62a75215c0`.
- [Tag commit](https://github.com/Mycrosys-Solutions/haanglianwater/commit/0439b47a05552807af19aa24e3219d575b34f78d): `0439b47a05552807af19aa24e3219d575b34f78d`.
- Manifest domain `anglian_water`, version `0.0.0`; requirements: `pyanglianwater==2025.6.0`.
- Minimum HA: `2025.6.0` (hacs.json). Python minimum is not separately declared in the integration manifest; host and dependency compatibility remain operator prerequisites.

### Waste Collection Schedule

- [Archive](https://codeload.github.com/mampfes/hacs_waste_collection_schedule/tar.gz/v2.36.0), SHA-256 `21c02394f4efe908fc3e61a3a9c826d988c2eb3b9cf48ab1940ede3f777a6826`.
- [Tag commit](https://github.com/mampfes/hacs_waste_collection_schedule/commit/67cb32c01a65331cc0acc51eaa4311225a908e90): `67cb32c01a65331cc0acc51eaa4311225a908e90`.
- Manifest domain `waste_collection_schedule`, version `2.36.0`; requirements: `pdfminer.six`, `icalendar`, `icalevents>=0.2.1`, `beautifulsoup4`, `lxml`, `pycryptodome`, `pypdf`, `curl_cffi>=0.7.0`.
- Minimum HA: `2024.4.0` (hacs.json). Python minimum is not separately declared in the integration manifest; host and dependency compatibility remain operator prerequisites.

### NissanConnect

- [Archive](https://codeload.github.com/dan-r/HomeAssistant-NissanConnect/tar.gz/v0.9.0), SHA-256 `fa7886c6dddac9477fa5130f8f416b61b4540b076fffd4b3d93c8a99d1d4e815`.
- [Tag commit](https://github.com/dan-r/HomeAssistant-NissanConnect/commit/5c25a20dfb004d1b7ce133f8de781e0df6a71c41): `5c25a20dfb004d1b7ce133f8de781e0df6a71c41`.
- Manifest domain `nissan_connect`, version `1.0.0`; requirements: `requests-oauthlib>=2.0.0,<3`.
- Minimum HA: `2024.2.0` (hacs.json). Python minimum is not separately declared in the integration manifest; host and dependency compatibility remain operator prerequisites.

### Versatile Thermostat

- [Archive](https://codeload.github.com/jmcollin78/versatile_thermostat/tar.gz/12.0.0), SHA-256 `435db1d69b74aa9c3ed8af04073804ac8f156be86a8e8e4f06c098a21041023b`.
- [Tag commit](https://github.com/jmcollin78/versatile_thermostat/commit/d7c1079346af31cca49bf70a7a4699150ce27af7): `d7c1079346af31cca49bf70a7a4699150ce27af7`.
- Manifest domain `versatile_thermostat`, version `12.0.0`; requirements: `numpy`, `scipy`, `vtherm_api>=0.14.1`.
- Minimum HA: `2026.10.4` (hacs.json). Python minimum is not separately declared in the integration manifest; host and dependency compatibility remain operator prerequisites.

Local Tuya's v5.2.5 tag deliberately remains recorded separately from its
manifest's 5.2.3. Other source archives also contain placeholder versions
(Solis Cloud Control 999.0.0, ZHA Toolkit/Nissan 1.0.0, Anglian Water 0.0.0).
These are the actual source manifests installed by this role. Installed source markers and actual files must corroborate
version sensors; do not treat these manifest strings as the selected tag. Anglian Water's original repository redirects to
`Mycrosys-Solutions/haanglianwater`; both lookups lead to the same 2025.10.0
release and available archive. The canonical repository is archived. The existing
repository declaration now uses the canonical owner, so the source marker changes
and triggers a reinstall even though the version is unchanged.

VTherm hacs.json says HA 2026.10.4, but intervening 10.6.5 release notes say
HA 2026.11.0. Use the stricter prerequisite. Its new `vtherm_api>=0.14.1`
dependency requires Python >=3.13 according to [public PyPI metadata](https://pypi.org/pypi/vtherm-api/0.14.1/json). [ZHA Toolkit's v2.1.0 metadata](https://github.com/mdeweerd/zha-toolkit/blob/v2.1.0/hacs.json)
requires HA >=2026.12.0, the highest minimum among the selected releases.
The deployment play reads the installed Core version and enforces that minimum
before the integration roles run. Home Assistant 2026.12.0 itself
[requires Python >=3.14.2](https://github.com/home-assistant/core/blob/2026.12.0/pyproject.toml).
Confirm the operator's host meets HA >=2026.12.0 and its supported Python runtime
(at least 3.14.2 for that release) before approving deployment. The local locked
HA test version is not evidence about the host; unpinned transitive dependency
resolution and all eleven integrations booting together remain unresolved.

The unchanged uv lock selects HA 2026.1.3, numpy 2.3.2 and pydantic 2.12.2 on
the test interpreter (Python 3.14.2); older interpreters have older HA branches.
The selected upstream integrations are not imported by these tests. Their
additional runtime requirements (including zigpy, scipy and vtherm_api) are not
installed by validation. No test dependency change is needed, so the lock is
preserved. These consumer regressions do not establish full upgraded runtime
dependency compatibility.

## Migration review against repository consumers

Release history was read through the old pins (including intervening pages:
VTherm four, waste two, other changed integrations one). Beta notes were kept
separate from stable migration requirements.

| Integration | Intervening changes and repository impact |
| --- | --- |
| HACS / Local Tuya | No selected version change. Retain IaC ownership; HACS must not replace the managed pins. Manifest/source-marker mismatch for Local Tuya is a verification caveat. |
| Octopus 19.3 / 19.4 | Event setup on HA 2026.11, rate refresh without tariff change, managed HTTP session and intelligent switch restore fixes. Some expensive/destructive services become admin-only; no caller found here. Reviewed current/next-day rate events and intelligent target, dispatch and smart-charge contracts used by fused-rate templates and car/battery consumers; no required consumer rename found. New features/defaults must not be enabled as part of this refresh. |
| Solis 4.0.4 | Retains last-known inverter list after cloud failures and relaxes aiofiles constraint. Stale telemetry risk remains; inspect freshness as well as availability. Default-only timeout patch still needed; see below. |
| Solis Cloud Control 2.22 / 2.23 / 2.24 | Added inverter models and Peak-Shaving base mode, config-entry v2→v3 removes the old grid-peak-shaving entity in favour of a separate switch on supported devices. Current V2 reads storage mode, allow-grid-charging and inverter time as prerequisites; persistent controls are not writable through its managed map. services.yaml is unchanged. Mode bit clearing is accepted above. Discharge current entities now advertise max-discharge rather than max-charge current; the setter still writes the same CID and value format. V2 already reads separate discharge capabilities; verify advertised bounds/readback and resulting schedule currents live. Coordinator callbacks, initialization error handling and transient-only retries also change. Battery policy/schedules/service arguments remain untouched; physical behaviour remains operator verified. |
| Pirate Weather 1.9.3–1.9.5 | API-key options, removed setup name fields, grouped settings, async forecast access and incomplete-data handling. No YAML setup-name consumer found; verify existing weather entity identity and forecast consumers live. |
| ZHA Toolkit 1.x→2.1.0 | zigpy >=2.4.1, bellows compatibility, binding/timeout fixes and YAML-to-config-entry migration. No toolkit YAML block or service caller exists here; operator must create/confirm the UI integration entry and check services. Do not remove ZHA configuration or change device settings. v2.1.1's YAML import fix is excluded as author-described beta. |
| Anglian Water | Unchanged archived upstream; no new migration. Confirm data freshness and setup, with no public account evidence. |
| Waste 2.35 / 2.36 | Stable notes state no breaking changes; configured source and exact bin-type filters remain legacy-compatible. Canonical labels/pipeline migration belong to excluded 3.x beta, not this upgrade. |
| Nissan 0.9 | Minimum HA, bounded OAuth dependency, immediate poll-interval option updates, request timeouts, transport-only retries and no command resends. No new authentication migration stated for 0.8.2→0.9; verify account setup, polling and car entities without issuing car commands. |
| VTherm 10.5–12 | Repair/failure-detection plugin extraction, startup/off-state and valve-floor fixes, optional inhibition/manual-override timer, cycle-scheduler valve writes, central boiler sync, HA 2026.11 migration, Auto-TPI rewrite, and auto-start/stop delegation. 12 removes Follow underlying temp change to an optional plugin. Documented control uses explicit valve regulation, Auto-TPI disabled, central mode and vacancy/window control. No plugin or tuning is added. Operator must confirm persisted optional features are not required; if Follow underlying or another extracted feature is in use, stop for a compatibility decision. |

Heating automations, templates, blueprints, commissioning settings, battery
adapter/planner, reserves, schedules and service arguments remain unchanged.
Repository searches do not establish persisted UI settings. Operator checks
must cover central Auto/Frost protection, vacancy, target copying, valve writes
and boiler coordination through scheduled cycles.

## Solis timeout reassessment

Pristine v4.0.4 `const.py` is byte-identical to the previously reviewed v4.0.3
source:
original SHA-256
`d710319cf46fb204e42270e154daa100fafeba68d4f7b6e8305c51830cb46518`,
patched SHA-256
`afa1e8a61f86106ae8a68383c83509b1364d33cca9b0ab44f3fc9cbe63e1c23e`.
Replacing only `DEFAULT_REQUEST_TIMEOUT = 30` with `45` reproduces the latter.
The existing fail-closed guard and idempotent replacement stay intact.

Setup reads `entry.data`, assigns the default, then takes an explicit
`request_timeout` unchanged. The options flow takes user input first, existing
persisted data second, fallback last, and writes entry data. Construction passes
that value into `SoliscloudConfig`; both GET/POST use it for `ClientTimeout` and
`async_timeout`. A persisted explicit 30 therefore remains 30; the patch does
not forcibly increase configured timeouts. Source fixture excerpts are parsed as
data only. Tests exercise actual guard evaluation, hashes, idempotence, drift
rejection, fallback and precedence structure, without importing upstream code.

## Safe local validation

From repository root:

```sh
scripts/validate-integration-pins.sh
```

Prerequisites, installed separately: Ansible with `ansible.posix` available on
its normal system collection path, and the locked deployment dev environment
already available offline to uv. The script installs no Ansible prerequisites and downloads no dependencies;
uv may synchronize the environment only from available locked offline packages.
Missing offline dependencies fail. An isolated temporary `.cfg`, local temp
and inline synthetic inventory are used for syntax-only Ansible; no real
inventory, vault helper, operational lookup or deployment play execution is
used. Tests use scratch HOME/temp data, in-memory HA fixtures and mocked
services. The
selected tests and imported local battery modules were inspected for operational
subprocess/network use. The existing mock-only Solis adapter tests also cover
persistent-mode write rejection, capability bounds and slot command/readback
behaviour. No live/history-backed suites run. `git diff --check`
and nonzero failure propagation are included. Pack settings invoke this same
command; `archon validate workflows` checks the installed settings schema.

The preflight regression tests run the two deployment preflight tasks in an
isolated local Ansible play with a stub Core command and a harmless continuation
task. Synthetic version responses cover an older installation with an
available update, a beta below the minimum, the minimum, a newer release and a
missing version.

Results: the script passed isolated Ansible syntax validation and **75 tests**;
`git diff --check` passed. The same command was also run through the parsed pack
`settings.validate_command`. `archon validate workflows` reported 55 valid, zero
errors and 31 workflow warnings about existing stage/outcome wiring. No pack
settings schema error was reported. These local checks cannot prove upgraded integrations work
live.

## Operator-only acceptance and rollback

All live checks are **unresolved**. Factory agents never access Home Assistant,
credentials, vaults, deployment, restarts or merges. The operator controls each
step and records private evidence privately; publish only sanitized outcomes.

1. Keep this PR draft until the human merge gate. After independent approval
   and passing offline validation, the operator may merge the exact reviewed
   head. Any source change requires fresh review and validation.
2. Deployment and live acceptance are deferred until the next separately
   authorized deployment. This merge approval grants no deployment approval.
   Before deploying, confirm the installed Core is 2026.12.0 or newer and its
   Python runtime is supported. An available Core update does not satisfy the
   minimum. Confirm compatibility of any optional persisted heating features
   and take a restorable backup including integration config entries before any
   migration. Verify peak shaving is disabled at rollout and after operator mode
   selection, even if it was previously enabled.
3. Operator deploys/restarts; verify installed manifests and source markers for
   all eleven against the final ledger. Version sensors are corroboration only.
4. Check startup/setup/migration logs; check heating central modes, frost,
   vacancy, valve regulation and boiler control through protection transitions.
5. Check Zigbee devices and Toolkit setup/services; energy rate freshness,
   intelligent dispatch contracts and unchanged battery mode/slot/reserve
   behaviour through relevant charging/discharging cycles, including advertised
   charge/discharge current bounds and slot readback. Verify Solis telemetry
   freshness and explicit/default timeout handling.
6. Check HACS, Local Tuya devices, weather forecasts, water, waste source/bin
   labels and Nissan setup/polling. Record each pass/fail/unresolved; unresolved
   is not a pass. Do not issue unnecessary actuator/car commands for validation.
7. Record the deployed revision and the acceptance outcome after scheduled
   checks.

Before deployment, the operator can revert the refresh to withdraw it. After
deployment, use base commit `b17461fc6a55bc9db0196150d9d420b2d5c81f31` to
restore the previous pins and guarded Solis patch. Restore installed source
markers and recover migrated integration config entries from the pre-migration
backup as needed. Verify prior heating, Zigbee, energy and battery behaviour.
