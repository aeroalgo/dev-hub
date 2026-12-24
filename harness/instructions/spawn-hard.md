# Shared agent collaboration contract

Этот файл — общая политика gate/subagent для Claude Code, Codex, DSH и loop.
Runtime adapter добавляет только транспортный dialect запуска и ожидания
субагента; он не меняет карту gate-агентов, repair-loop или finish-инварианты.

Parent **MAY** spawn любых Agent по нужде. Gate agents are mandatory only when
the loop boundary for the current phase requires their machine-readable result.
`explorer`, `runtime-bootstrap` and `bugfix-fix` are recommended tools, not an
automatic delegation requirement. See
`.cursor/rules/shared/agent-autonomy.mdc`.

| `subagent_type` | Phase / Когда | Обязателен? |
|-----------------|---------------|-------------|---------------------|
| `explorer` | codebase search / discovery в code-режимах | по необходимости | — |
| `verify-implement` | loop-bound IMPLEMENT / REFACTOR / TASK pre-FINISH (`code_changed: yes`) | **да** (если gate active в loop) |
| `verify-bugfix` | BUGFIX pre-FINISH (`code_changed: yes`) | **да** (если gate active в loop) |
| `bugfix-fix` | BUGFIX swarm — fix **one** queue item | по необходимости |
| `context-sync` | QA pass — root canon sync only (no `sync-*.md`) | **да** after accepted `verify-qa` outcome `pass` |
| `verify-qa` | BACK/FRONT/INTEG/APP QA после suite | **да** (если gate active в loop) |
| `verify-decompose` | DECOMPOSE structural + semantic closure gate | **да** (если gate active в loop) |
| `verify-security` | SECURITY pre-FINISH audit gate | **да** (если gate active в loop) |
| `gate-repair` | после accepted FAIL/BLOCKED с конкретным repairable product/gate-file blocker | **да**; product `verify-qa` FAIL/BLOCKED маршрутизируется в BUGFIX | — |
| `sunset-inventory` | discovery / scan sunset targets (legacy fallbacks, dual-paths, shims) | **да** (если shard `sunset_scope.required: true`) |
| built-in / др. | когда parent считает нужным | нет |

## Phase → Expected Verify Agent Map

| Phase / Role Mode | Expected Agent |
|-------------------|----------------|
| BACK/FRONT/INTEG/APP IMPLEMENT | `verify-implement` |
| BACK/FRONT/INTEG/APP REFACTOR | `verify-implement` |
| BACK/FRONT/INTEG/APP loop-bound TASK | `verify-implement` |
| BACK/FRONT/INTEG/APP BUGFIX | `verify-bugfix` (pre-FINISH) + optional `bugfix-fix`×≤3 |
| BACK/FRONT/INTEG/APP QA | `verify-qa` + `context-sync` (after PASS) |
| BACK/FRONT/INTEG/APP DECOMPOSE | `verify-decompose` |
| BACK/FRONT/INTEG/APP SECURITY | `verify-security` |

## Политика

| Режим | Поведение |
|-------|-----------|
| loop-bound IMPLEMENT · REFACTOR · BUGFIX · TASK (code) | начинай с текущего scope; см. §Parent concurrency / explorer fan-out ниже |
| Shard с `sunset_scope.required: true` | перед первым prod Write нового SoT → **`@sunset-inventory`** (`subagent_type=sunset-inventory`), scan sunset targets → fenced JSON `loop-sunset-inventory/v1` |
| Перед FINISH (`code_changed: yes` loop-bound IMPLEMENT/REFACTOR/TASK) | **`@verify-implement` ОБЯЗАТЕЛЬНО** (`ALLOW READ`: implement yaml + decompose yaml + code; checklist SoT = decompose); FAIL/DENY → fix → retry до PASS; после PASS — не повторять |
| BUGFIX work | runtime-class → direct fix or **`runtime-bootstrap`≤2**; product → direct fix or optional **`bugfix-fix`≤3** (1 item / child, root-cause allowlist / `scope_expand_required`); затем **`@verify-bugfix`** |
| Перед FINISH (`code_changed: yes` BUGFIX) | **`@verify-bugfix` ОБЯЗАТЕЛЬНО** (`ALLOW READ` с bugfix queue + report; queue SoT статусов, report SoT Changes/Verification); FAIL/DENY → fix → retry до PASS |
| Перед DECOMPOSE promotion | **`@verify-decompose` ОБЯЗАТЕЛЬНО** (`ALLOW READ`: plan.md + decompose-index.yaml + shards; coverage/semantic closure SoT = ALLOW READ); PASS атомарно продвигает фазу |
| После `@verify-*` VERDICT: FAIL или QA contract finding | product `verify-qa` FAIL/BLOCKED → fail/blocked QA artifact + open bugfix-queue; accepted route-ready queue atomically enters BUGFIX, queue-not-ready → fix queue + one `finish --step QA`; повтор `verify-qa` только после принятого repair/bootstrap результата. Protocol/contract/broken fence → **`@gate-repair`** → retry same gate. Product blockers на IMPLEMENT/BUGFIX → parent отвечает за исправление (в IMPLEMENT допускаются scoped workers), затем снова verify (**GATE CLOSE CONTRACT**) |
| После accepted `verify-qa` outcome `pass` | **`@context-sync` ОБЯЗАТЕЛЬНО** → parent pack: `DELTA`≤8 + `EVIDENCE` paths + `ALLOW WRITE` → root canon only (`maxTurns: 10`); **FORBIDDEN** `context-sync/` / `sync-*.md`; sync outcome `done` атомарно закрывает QA (parent не вызывает finish). **FORBIDDEN** full live-smoke/wire JSON monolith in worker reads |
| BACK/FRONT/INTEG/APP QA после suite | **`@verify-qa` ОБЯЗАТЕЛЬНО** (Suite results + ALLOW + Frozen checklist); suite — у parent |
| Любой режим | доп. Agent — свободно |

### Generic registry policy

`*_MODEL` — только модель. `*_MODEL_CHAT` / `*_MODEL_LOOP` — **только** boolean selectors (0/1), не model id. Absent selector → `loop=1`, `chat=0`. Disabled → `scope_disabled` / bypass; invalid required gate → fail-closed.

**Search scope (общее):** default = текущий scope шага (ALLOW в prompt). Если
другие каталоги действительно нужны для root cause, агент может расширить
чтение/поиск и указать причину; write scope при этом не расширяется автоматически.

## Parent concurrency / explorer fan-out (HARD)

Цель: не долбить модель/рантайм пачкой параллельных parent-tool’ов; параллелить
**разведку по разным поверхностям** через `explorer`, когда parent сам так решает.

| Ситуация | Поведение |
|----------|-----------|
| Bootstrap / load_now / узкое чтение 1–2 известных path | **последовательно** (или ≤2 независимых `cat`/`Read` в одном turn). **FORBIDDEN** «прочитать всё параллельно» ≥3 bash/`rg`/`find` ради bootstrap |
| Один модуль / один blocker / один verify command | parent сам, без fan-out |
| Нужна одновременная разведка **≥2 независимых** горизонтальных поверхностей (разные domain-модули, back↔front, wire vs inventory, непересекающиеся деревья) | parent **MAY** `spawn_agent` `explorer` ×**2..3** с **непересекающимися** `ALLOW READ` / `path=` / Цель на модуль → **один** `wait` по всем children → краткий merge отчётов → дальше parent |
| Широкий неизвестный ownership/callers без явных швов | один `@explorer` (не рой) |
| Gate (`verify-*` / `gate-repair` / `context-sync`) | **строго 1 child**: spawn → wait → close; параллельные gates **FORBIDDEN** |

**FORBIDDEN:** заменять multi-surface discovery штормом параллельных parent-`bash` (≥3 overlapping `command_execution` на чтение/поиск).  
**FORBIDDEN:** параллельные `explorer` с пересекающимся ALLOW / одной и той же Цель.  
**FORBIDDEN:** `explorer` вместо gate или для правок кода.  
**OK:** после merge отчётов parent пишет код сам (или scoped `worker`); explorers read-only.

**FAIL:** FINISH без `verify-implement`/`verify-bugfix` в loop-bound IMPLEMENT/REFACTOR/TASK/BUGFIX с `code_changed: yes`. Direct ad-hoc TASK не входит в этот gate.
**FAIL:** SECURITY FINISH без accepted `verify-security` PASS.
**FAIL:** `@verify-implement` / `@verify-bugfix` повторно после `VERDICT: PASS` (retry только при `FAIL` / spawn DENY).  
**FAIL:** BACK/FRONT/INTEG/APP QA FINISH без `Agent`→`verify-qa`.
**FAIL:** code-режим сделал неоправданный широкий codebase search без scope/причины в handoff. `explorer` — рекомендуемый инструмент; он обязателен только когда это требует текущий shard или выбранный graph/discovery gate.
**FAIL:** `isolation=worktree` / `model=` на phase gate/explorer — hooks снимают.
**FAIL:** spawn `verify-implement` без `ALLOW READ` или без implement+decompose yaml paths в ALLOW / path нет на диске; spawn `verify-bugfix` без bugfix queue + report paths; spawn `verify-decompose` без plan.md + decompose-index.yaml; spawn `verify-qa` без Suite results / ALLOW / freeze; spawn gate-repair без обязательных секций / ALLOW = дерево / >max файлов (10 default; 40 verify-qa) / globs `**` в ALLOW.
**FAIL:** verify-qa fail-fast (FAIL до полного AC+/AC−/§0.11) или partial `## BLOCKERS (complete)`.
  ├─ product verify-qa FAIL/BLOCKED → qa-*.yaml + open bugfix-queue + accepted atomic route; queue-not-ready → one finish QA → BUGFIX; не gate-repair
  ├─ protocol/contract boundary или concrete gate-file blocker → parent @gate-repair (`- id | path | fix` + ALLOW WRITE + VERIFY) → retry same gate
  ├─ gate-repair fail → parent расширяет ALLOW WRITE / уточняет path|fix и повторно запускает gate-repair → retry
Hooks: `stop-gate` блокирует обычный FINISH при gate FAIL/BLOCKED или actionable QA contract finding; product `verify-qa` FAIL/BLOCKED с route-ready qa-артефактом и bugfix queue маршрутизируется boundary атомарно, а queue-not-ready требует один `finish --step QA`. `agent-pretool` DENY `@gate-repair` без prior repairable gate blocker; DENY повторного phase gate после PASS.
**FAIL:** `@gate-repair` с голыми blocker id без `| path | fix` или path ∉ ALLOW WRITE.

**FAIL:** «проверь шаг» / QA review / search без секций (для `verify-implement` — без ALLOW READ + обоих yaml).  
**FAIL:** `ALLOW READ` = дерево / glob `dir/**` (нужны конкретные пути файлов; ≤10 default, ≤40 для verify-qa).
   **FAIL:** секции без перевода строки / без этих заголовков.

**FAIL:** `spawn_agent` gate с пустым/`null` prompt (`prompt_empty`) или без verbatim `CHECKLIST_REF id=… source=… digest=… evidence_class=…` в теле prompt (`checklist_ref_mismatch`) — rebuild pack via `loop.py checklist-ref` и respawn в том же turn.
**HARD:** в IMPLEMENT parent может делегировать product work и исправление product blockers workers в пределах текущего shard; назначить конкретный scope, не перезаписывать работу других, проверить результат перед независимым verifier. Worker не является gate и не продвигает cursor.
**FAIL:** после отклонения gate spawn ждать user / idle вместо той же жизни GATE CLOSE CONTRACT (rebuild pack → spawn verify).
**FAIL:** писать verify FAIL/PASS/Готово без accepted child fence `loop-result/v1` в этой сессии (в т.ч. после rejected spawn).
**FAIL:** open-ended coding после spawn DENY «потому что контракт не сошёлся» — сначала accepted verify с blockers, потом fix.
**HARD:** продолжать GATE CLOSE CONTRACT в same step life.

## Codex / parent spawn (HARD)

- **GATE CLOSE CONTRACT (HARD, one life):** verify → accepted PASS (done) | accepted FAIL → fix concrete blockers in parent or scoped IMPLEMENT workers (gate-repair for protocol) → verify again until PASS | gate DENY → rebuild pack → verify. Pack: `checklist-ref` + GATE_IDENTITY + CHECKLIST_REF + ALLOW READ. Empty prompt → DENY; on DENY rebuild+respawn same turn, in the same step life. Machine text: `gate_spawn_ritual_block` in `loop/kernel/repair_policy.py`.

- `spawn_agent` для gate: `agent_type`/`subagent_type` = canonical gate id **и** `fork_context=false` (self-contained prompt с GATE_IDENTITY + ALLOW READ).
- **FORBIDDEN:** full-history fork вместе с `agent_type` (Codex: «Full-history forked agents inherit the parent agent type»).
- **FORBIDDEN:** invent agent types вне таблицы выше (`parent-driven-audit`, `managed-audit`, ad-hoc names). Для FRONT/BACK QA contract findings принадлежат `verify-qa`; при `fail|blocked` → только `@gate-repair`, без отдельного review-gate.
- Перед новым `spawn_agent`: **close** completed children. `agent thread limit reached` → close → spawn; не крутить wait бесконечно.
- **Исключение (explorer fan-out):** можно открыть **≤3** `explorer` подряд **без** промежуточного wait, затем **один** `wait` по всем `receiver_thread_ids`, затем `close` всех. Не смешивать explorer-batch с gate/worker в одном fan-out.
- Parent uses only the canonical hub runner: `python3 $DEV_HUB/bin/loop.py …`.
- Parent не проверяет gate JSON отдельной командой и **не** требует `evidence_sha256`; child возвращает один финальный fence, boundary сама валидирует его.
- После boundary-accepted protocol/contract `FAIL` → `gate-repair`, не повторный verify «из‑за схемы». Product QA `FAIL` идёт в bugfix queue → BUGFIX.
- Для CRM e2e / shared-token FAIL: repair обязан чинить **runtime delivery** (`crm/scripts/e2e-preflight.sh`, `crm/crm/hooks.py` → `frappe-bench/apps/crm`, `bench start`), а не крутить дополнительные gate-сессии.

## Gate Verdict Contract (JSON Fenced Block) — machine SoT

Субагенты `verify-implement`, `verify-bugfix`, `verify-qa`, `verify-decompose`, `verify-security` возвращают ровно один fenced JSON `loop-result/v1`: fence marker — буквально `json` (````json`), а `loop-result/v1` — значение поля `schema`, не имя языка fence. Boundary на SubagentStop сама валидирует схему, заполняет пустые технические поля из live GATE_IDENTITY и проверяет identity.

```json
{
  "schema": "loop-result/v1",
  "kind": "gate",
  "outcome": "pass",
  "agent_id": "verify-implement",
  "step_id": "s01",
  "session_id": "<session_id>",
  "epic_id": "<epic_id>",
  "recorded_at": "<iso8601>",
  "payload": {"blockers": []}
}
```

- Allowed keys only: `schema`, `kind`, `outcome`, `agent_id`, `session_id`, `epic_id`, `step_id`, `recorded_at`, `payload`.
- Gate `outcome` is `pass`, `fail`, or `blocked` (blocked only verify-qa). `payload.blockers` is empty only for `pass`.
- Unknown top-level or payload keys are rejected.
- После fence — **ноль** tool calls.
- repair results use `kind: repair` and a typed payload.

## Budget (custom overlay)

| Agent | maxTurns | notes |
|-------|----------|-------|
| explorer | 20 | ≤12 Read · ≤6 Bash · ≤8 Grep/Glob; после graphify только `path=`; re-read >1× FORBIDDEN; plan/creative вне ALLOW FORBIDDEN; repo-wide `rg`/`find`/`ls` FORBIDDEN |
| verify-implement / verify-bugfix | 12 | ≤12 read (цель ≤6) · ≤10 ALLOW · re-read запрещён; финал = fenced JSON `loop-result/v1` |
| verify-qa | 30 | ≤16 rg · ≤40 read · ≤40 ALLOW · exhaustive AC matrix · полный `## BLOCKERS (complete)` · финал = fenced JSON `loop-result/v1` |
| verify-decompose | 12 | ≤12 read · ≤10 ALLOW · re-read запрещён; финал = fenced JSON `loop-result/v1` |

## Hooks

| Event | Эффект |
|-------|--------|
| PreToolUse Agent | HARD RULE на все Agent; strip worktree/model на overlay; deny неполного prompt на phase gate/explorer |
| SubagentStop | verify-*: boundary валидирует единственный JSON fence; invalid fence → block (+ schema retry / halt) |
| Stop | FINISH без требуемого для текущей фазы gate / QA без verify-qa / QA без Handoff → block; CREATIVE — явная no-gate фаза; **исключение:** no-VERDICT retries исчерпаны + Handoff `NEED_HUMAN: verify_no_verdict` → allow stop |

State: `.claude/runtime/spawn-gate/<session>.json` (gitignore).
