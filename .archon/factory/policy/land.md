# Operator gates

Automatic landing is disabled. Keep this integration refresh draft until the
operator approves deployment of the exact independently reviewed head.
Factory agents must never access Home Assistant, credentials, vaults, deploy,
restart or merge. They may publish only the pilot branch, draft PR and relevant
review comments; never create issues.

The operator confirms host prerequisites and a restorable backup, deploys that
head, and records live acceptance privately using
[the maintenance checklist](../../../docs/maintenance/integration-pins-2026-12.md).
Each result must be pass, fail or unresolved; unresolved checks cannot imply
acceptance. After successful live acceptance, merge needs separate explicit
operator approval for the same head. Any later source change requires fresh
review and acceptance. Reverting pins does not reverse config-entry migrations.

Safe local validation: `scripts/validate-integration-pins.sh`. A passing command
is neither deployment authorization nor merge authorization.
