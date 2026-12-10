# Surface verdict vocabulary (HARD — do not mix)

Each surface has its own name, field, casing, and consumer. Copying a value across surfaces is FORBIDDEN.

| Protocol name | Wire field | Values | Schema / artifact | Agents |
|---|---|---|---|---|
| **GATE_VERDICT** | `verdict` | `PASS` \| `FAIL` \| `BLOCKED` | `loop-gate-verdict/v1` JSON fence | verify-* |
| **YAML_VERDICT** | `verdict` | `pass` \| `fail` \| `blocked` | `qa-*.yaml` (`epic-qa/v1`, `app-qa/v1`) | parent writes; verify-qa reads |
| **STEP_STATUS** | `status` | `in_progress` \| `completed` \| … | implement/refactor/security shard | parent; verify-implement/security |
| **CP_STATUS** | `checkpoints[].status` | `pending` \| `done` | same shard | parent; verify-* |
| **REPAIR_STATUS** | `status` | `done` \| `partial` \| `fail` | `loop-repair-result/v1` | gate-repair, runtime-bootstrap |
| **FIX_STATUS** | `status` | `done` \| `fail` | `loop-bugfix-fix-result/v1` | bugfix-fix |
| **SYNC_STATUS** | `status` | `done` \| `fail` | `loop-context-sync-result/v1` | context-sync |
| **EVIDENCE_STATUS** | `status` | `pass` \| `fail` \| … | runtime evidence JSON | suite / lanes |
| **ITEM_STATUS** | `items[].status` | `open` \| `done` \| … | bugfix-queue.yaml | parent; verify-bugfix |
| **INVENTORY_OK** | `ok` | `true` \| `false` | inventory fence | sunset-inventory |

Anti-mix examples:
- `YAML_VERDICT=pass` ≠ `GATE_VERDICT=PASS`
- `GATE_VERDICT=PASS` ≠ `SYNC_STATUS=done` ≠ `REPAIR_STATUS=done`
- `STEP_STATUS=completed` ≠ `GATE_VERDICT=PASS`
- `EVIDENCE_STATUS=pass` ≠ `YAML_VERDICT=pass` (evidence feeds YAML; not a substitute)

Fence JSON keeps the wire key `verdict` / `status`; prose and prompts MUST say the protocol name above.
