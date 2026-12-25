# Epic SECURITY execute shard — `epic-security/v1`

Канон: `epic-step.yaml` → `memory-bank/{role}/security/implement/<id>/aNN-<slug>.yaml`

S one-shot без yaml: `security/security-audit-YYYYMMDD-<slug>.md`

FINISH: `status: completed`, checkpoints `done`, evidence и `code_changed: no`. `findings[]` может быть пустым, если в артефакте явно обосновано отсутствие находок.

The `verify-security` boundary validates the security artifact and atomically advances an
accepted gate outcome `pass`. There is no second step validator or finalize command.

Decompose spec: `step.md` (plan slice). Implement result: `epic-step.yaml`.
