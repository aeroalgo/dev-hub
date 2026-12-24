# Epic REFACTOR implement shard — `epic-refactor/v1`

Канон: `epic-step.yaml` → `memory-bank/{role}/refactor/implement/<id>/rNN-<slug>.yaml`

Один `rNN` за сессию. FINISH: `status: completed`, все checkpoints `done`, `behavior_freeze`, `done`, `files`, `tests`.

The `verify-implement` boundary validates the refactor artifact and atomically advances an
accepted gate outcome `pass`. There is no second step validator or finalize command.
