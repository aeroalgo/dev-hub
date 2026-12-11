# Epic QA — redirect

**Канон FINISH:** `.cursor/templates/qa/epic-step.yaml` (`epic-qa/v1`)

Путь: `memory-bank/{back|front|app|integration}/qa/<epic>/qa-YYYYMMDD-<slug>.yaml`

Поля: `qa_result` (`pass`|`fail`|`blocked`), `scope[]`, `checks[]`, `fix_plan[]` (при fail/blocked), `issues[]`, `blockers[]`, `suite[]`. Это artifact fields; agent result использует отдельный typed envelope.

The `verify-qa` boundary validates the QA artifact and owns the accepted transition.

Human-readable outline (legacy reference):

- Verdict: pass | fail | blocked
- Scope / Checks / Issues / Blockers / Fix plan — см. поля yaml-шаблона
