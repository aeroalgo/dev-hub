# Epic SECURITY execute shard — `epic-security/v1`

Канон: `epic-step.yaml` → `memory-bank/{role}/security/implement/<id>/aNN-<slug>.yaml`

S one-shot без yaml: `security/security-audit-YYYYMMDD-<slug>.md`

FINISH: `status: completed`, `findings[]` (минимум одна строка), checkpoints `done`. `code_changed: no`.

The `verify-security` boundary validates the security artifact and atomically advances an
accepted gate outcome `pass`. There is no second step validator or finalize command.

Decompose spec: `step.md` (plan slice). Implement result: `epic-step.yaml`.
