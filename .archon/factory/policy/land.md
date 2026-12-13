# Operator gates

Automatic landing is disabled. A passing validation command does not authorize
runtime changes or merging.

## This integration-pin refresh

The requirements below govern this integration-pin refresh only; they do not
set publication or operational policy for unrelated future work.

Keep this refresh draft until the operator approves deployment of the exact
independently reviewed head. Factory agents must never access Home Assistant,
credentials, vaults, deploy, restart or merge for this change. Publish only its
pilot branch, draft PR and relevant review comments; never create issues for it.

The operator confirms host prerequisites and a restorable backup, deploys that
head, and records live acceptance privately using
[the maintenance checklist](../../../docs/maintenance/integration-pins-2026-12.md).
Peak shaving must be disabled at rollout and after mode selection; the operator
accepted the upstream mode-selection change even if previously enabled. Preserve
all other commissioned battery behaviour.

Each live result must be pass, fail or unresolved; unresolved checks cannot imply
acceptance. After successful live acceptance, merge needs separate explicit
operator approval for the same head. Any later source change requires fresh
review and acceptance. Reverting pins does not reverse config-entry migrations.

Safe local validation: `scripts/validate-integration-pins.sh`. A passing command
is neither deployment authorization nor merge authorization.
