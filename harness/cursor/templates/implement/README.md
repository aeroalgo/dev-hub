# Implement templates

**Shard (BACK / FRONT / APP / INTEG):** [epic-step.yaml](epic-step.yaml) — `schema: epic-implement/v1`, `role: back|front|app|integration`

| Роль | Путь shard |
|------|------------|
| BACK / FRONT | `memory-bank/{back\|front}/implement/<plan_id>/sNN-<slug>.yaml` |
| APP | `memory-bank/app/implement/<plan_id>/sNN-<slug>.yaml` |
| INTEG | `memory-bank/integration/implement/<plan_id>/eNN-<slug>.yaml` |

Implement index **не создавать**. Навигация — колонка `implement` в decompose index + сами YAML-шарды.

**Machine seed (preferred):** `python3 $DEV_HUB/bin/loop.py implement-seed --project <repo>`  
creates/backfills identity + APP `wire_complete` scaffold from cursor/decompose.  
**Validate structure (evidence optional):** `… implement-validate --project <repo>`  
**Flush for verify:** `… implement-flush --project <repo>` (requires non-empty wire evidence for APP).

The boundary validates the artifact when `verify-implement` emits its gate. There is no second
step validator or finalize command.

**FINISH status:** accepted `verify-implement` PASS atomically writes the completed artifact,
index transition, cursor projection and transition history.

Legacy `.md` implement shards — **FAIL** (loop after-hook).
