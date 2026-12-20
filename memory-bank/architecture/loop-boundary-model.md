# Контракт границ loop

**Статус:** каноническая архитектурная модель для изменений loop и managed-agent surfaces.
**Проверено по коду:** 2026-12-13.
**Область:** `loop/kernel/**`, `harness/agents/**`, `harness/instructions/**`, `harness/manifest.yaml`, `loop/cli/runtime_sync.py` и их тесты.
**Не область:** product-фичи managed-проектов и смысл фаз PLAN/DECOMPOSE/IMPLEMENT/QA.

Этот документ — конституция для boundary-изменений. Он фиксирует не конкретный
implementation detail, а распределение власти: кто создаёт факт, кто его
валидирует, кто меняет lifecycle и кто восстанавливает ошибку. Если изменение
противоречит модели, сначала меняется эта модель и её contract tests, а не
добавляется локальная «удобная» ветка.

## Короткий контекст для агента

```text
Для loop-bound изменений соблюдай memory-bank/architecture/loop-boundary-model.md.
Worker создаёт только свой product artifact; judge только проверяет artifact;
boundary принимает один typed result и владеет transport identity; kernel один
меняет cursor/index/checkpoint lifecycle. Не добавляй aliases, fallback,
dual-read, prompt-as-SoT, agent-owned status или retry без нового event. Новый
verify contract идёт через existing checklist SoT, phase pack, manifest,
runtime-sync и contract tests; новый recovery route — через recovery registry.
```

## 1. Архитектурная аксиома

```mermaid
flowchart LR
    W[Worker / parent\nпишет phase artifact] --> J[Judge\nread-only проверяет SoT]
    J -->|один loop-result/v1| B[Boundary\nparse + identity + fence]
    B -->|typed record| K[Kernel\ntransaction + state machine]
    K --> A[Cursor, index, checkpoints,\nrecovery event, next route]
    A --> W

    C[Checklist / evidence SoT\nshard, QA freeze, queue] -.read only.-> J
    C -.validate shape + digest.-> K
```

Диаграмма показывает иерархию, чтобы не смешивать роли:

| Роль | Единственная ответственность | Не делает |
|---|---|---|
| Worker / parent | Создаёт и обновляет свой phase artifact, evidence и product queue в разрешённом scope | Не меняет cursor, index/checkpoint status и не принимает свой результат |
| Judge (`verify-*`) | Читает checklist/evidence SoT и возвращает один typed result | Не пишет product files, не запускает nested agent, не маршрутизирует recovery |
| Boundary | Извлекает один JSON fence, валидирует closed schema, штампует только отсутствующую transport identity | Не угадывает `kind`, `outcome` или product payload; не исправляет явное неверное значение |
| Kernel | Единолично принимает typed record, делает atomic transition, ведёт idempotency и recovery budgets | Не доверяет prose «готово», не принимает старую схему и не делегирует lifecycle модели |
| Prompt/materialization layer | Собирает краткую инструкцию judge из base template, phase pack и manifest | Не становится вторым SoT checklist или lifecycle |

## 2. Неизменяемые правила

1. **Один runtime path.** После cutover нет dual-read, aliases, adapter, default
   fallback и режима «new preferred». Старый контракт либо мигрирован разовой
   операцией до включения strict reader, либо отвергается.
2. **Тип до перехода.** Prose `PASS`, текст ответа, наличие файла или зелёный
   unit test не является transition. Переход получает только validated typed
   record и phase-specific evidence.
3. **Closed contracts.** `kind`, `outcome`, payload и допустимые ключи закрыты.
   Нельзя компенсировать новый случай десятком optional-полей в общем payload.
4. **Artifact SoT.** Acceptance/checklist живёт в phase-owned artifact. Prompt
   передаёт только ссылку, digest, разрешённое чтение и emit contract.
5. **Machine-owned lifecycle.** `Cursor`, phase, session, attempt,
   `completed`, index/checkpoint status и retry budget принадлежат kernel.
6. **Один event — один route.** Recovery определяется registry, а не
   воспоминанием агента, текстом prompt или несколькими независимыми `if`.
7. **Replace, then purge.** Producer, first consumer, parser, spawn protocol,
   generated runtime surfaces, fixtures и active docs меняются в одном
   boundary-эпике. Historical research/audit не является compatibility source.
8. **Generated surfaces не редактируются вручную.** Source → manifest/pack →
   `runtime-sync`; сгенерированные `.codex/agents/*.toml` только материализуются.

## 3. Wire boundary

### 3.1 Canonical managed result

Для advancing managed results используется ровно `loop-result/v1`:

```json
{
  "schema": "loop-result/v1",
  "kind": "gate",
  "outcome": "pass",
  "agent_id": "verify-implement",
  "session_id": "<live session>",
  "epic_id": "<live epic>",
  "step_id": "<live step>",
  "recorded_at": "<ISO-8601>",
  "payload": {"blockers": []}
}
```

Внешний wire не использует `GATE_VERDICT`, `YAML_VERDICT`, top-level `status`
или `verdict`. Внутреннее свойство `GateVerdict.verdict` и journal field
`verdict` допустимы как kernel representation; это не новый agent contract.

| `kind` | Agent family | Допустимый `outcome` | Typed payload | Kernel handler |
|---|---|---|---|---|
| `gate` | `verify-*` | `pass`, `fail`; `blocked` только `verify-qa` | `blockers`, optional evidence digest | `accept_verdict` |
| `sync` | `context-sync` | `done`, `fail` | optional `sync_path` | `complete_context_sync` |
| `repair` | `gate-repair`, `runtime-bootstrap` | `done`, `partial`, `fail` | parent evidence, fixed/remaining blockers, structured repair | repair record/route |
| `fix` | `bugfix-fix` | `done`, `fail` | queue item, paths, evidence | fix record/route |

Каждая model в `loop/kernel/verdict.py` имеет `extra="forbid"`; cross-kind
outcome, чужой agent_id, unknown key и неверный casing должны fail-closed.
`loop/kernel/schema_registry.py` хранит обязательные top-level fields, но не
заменяет kind-specific Pydantic validation.

### 3.2 Transport identity

Live cursor — единственный identity SoT. Boundary может заполнить только
отсутствующие `session_id`, `epic_id`, `step_id`, `agent_id` и `recorded_at`.
Явно переданное значение сравнивается с live identity; mismatch отвергается с
machine diagnostic. Boundary не выводит `kind`, `outcome`, blockers, evidence
или product state из prose.

Idempotency key строится из identity, kind, agent и digest canonical result.
Delayed/stale child не получает новый шанс изменить живой cursor: kernel пишет
diagnostic и отбрасывает его. Повтор уже принятого record — no-op.

### 3.3 Inventory — отдельный не-переходный контракт

`sunset-inventory` сегодня хранится как typed sidecar
`loop-sunset-inventory/v1` в `loop/kernel/inventory.py`, а не как
`loop-result/v1 kind=inventory`; он не двигает cursor. Это явное текущее
исключение, а не образец для новых agent results.

- Не создавай второй inventory schema или второй sidecar path без отдельного
  architecture decision и migration.
- Не позволяй inventory report менять lifecycle.
- Если отдельный cutover переведёт inventory в `loop-result/v1`, он обязан
  заменить этот sidecar reader/validator целиком — не добавить dual acceptance.

## 4. Artifact и checklist boundary

Checklist уже имеет owner; новый «универсальный checklist.yml» поверх него
запрещён. `loop/kernel/checklist.py` формирует reference
`{checklist_id, source_path, digest, evidence_class}` и валидирует shape до
принятия PASS.

| Gate | Checklist/evidence SoT |
|---|---|
| `verify-decompose` | decompose index, plan и indexed shards |
| `verify-implement` | текущий decompose step/checkpoints + implement evidence |
| `verify-security` | matching decompose step + security execute artifact |
| `verify-bugfix` | bugfix queue + report |
| `verify-qa` | frozen QA fields + QA evidence packs |
| repair / fix / sync | typed operation contract + explicit ALLOW scope |

Правила:

- Judge читает только `ALLOW READ` и `CHECKLIST_REF`; copied AC или status prose
  в spawn prompt не становятся каноном.
- У `ALLOW READ` допустима однострочная parenthetical scope note, например
  `ALLOW READ (bounded, repo-relative):`. Она не меняет разрешения: учитываются
  только конкретные `- path` строки, а обязательный `CHECKLIST_REF.source`
  сверяется с ними точно; иной заголовок не считается read scope.
- PASS невозможен при missing source, unparseable artifact, digest mismatch или
  invalid required evidence shape.
- Для QA top-level field — только `qa_result: pass|fail|blocked`. Старые
  top-level `verdict` и `status` не являются aliases. Внутренние
  `lanes[].status` — отдельные typed fields, их не переименовывают «для
  единообразия».
- Worker может подготовить evidence; kernel только после accepted result меняет
  lifecycle state. Legitimate pre-PASS `in_progress` не является judge failure.

## 5. Lifecycle state machine

### Feature / refactor path

```text
PLAN → DECOMPOSE --verify-decompose/pass--> IMPLEMENT|TASK|REFACTOR
     → [worker artifact → verify-implement/pass] × N
     → QA artifact → verify-qa/pass → context-sync/done → DONE
                         ├─ fail|blocked + route-ready queue → BUGFIX
                         └─ pass rejected by product evidence → parent writes
                            qa_result=fail + queue → BUGFIX

BUGFIX → queue item fixes → verify-bugfix/pass → QA (new artifact/evidence)
```

Один цикл **QA FAIL → BUGFIX → re-QA** не означает «один баг за раз».
Kernel требует **route-ready queue** (все открытые product items + coherent
verification), а не по одному item на сессию. Повторный BUGFIX после
`verify-bugfix/pass` допустим только после **нового** re-QA с **новым**
`qa-*.yaml`, когда accepted `verify-qa` снова `fail`/`blocked` или product
evidence отклоняет PASS — не потому что предыдущий BUGFIX «забыли».

### 5.1 QA и BUGFIX: fixture charter, полная очередь, без лишнего ping-pong

Правила снижают лишние заходы QA↔BUGFIX; они не отменяют re-QA после закрытой
очереди и не ослабляют `verify-qa`.

**До первого spawn `verify-qa` (parent, один прогон):**

1. **Charter + `test_plan` + `lanes`** описывают именно **этот** QA run.
   `suite_scope: app_lanes`, AC и charter paths согласованы с implement diff и
   owner decisions из plan/decompose.
2. **Appetite cut / scope narrow** (fixture-only, live wire deferred, peer out
   of epic) фиксируется в **`plan.md` + `decompose-index.yaml` appetite/cut_list
   до первого «закрывающего» QA**, когда это уже известно. Смена критерия
   после blocked QA почти всегда даёт лишний re-QA + BUGFIX; это product
   decision, не автоматический retry loop.
3. **Fixture-only:** required lane `wire_journey` (и поглощённые live/browser,
   если charter так объявляет) — `not_applicable` / `skipped` с явной ссылкой
   на owner cut в plan, **не** `blocked` из-за отсутствующего peer, если peer
   вынесен из release. Иначе QA закономерно уходит в `runtime_bootstrap_failed`
   и human boundary.
4. **Запрещено** копировать verdict/blockers/lanes из **предыдущего**
   `qa-*.yaml` как SoT (в т.ч. старый `qa_result: blocked`). Prior qa — history;
   parent пишет **новый** файл под текущий charter. Kernel после BUGFIX→QA
   отклоняет finish PASS на stale baseline (`qa_new_artifact_required`).
5. **Parent-owned evidence до judge:** один targeted прогон всего, что входит
   в AC по charter — например contract pytest, promtool/static/parse checks,
   конфиги из `charter.code_under_test.paths`. Записать lanes/commands/evidence;
   затем **один** `verify-qa`. Не spawn judge на неполном charter и не
   догонять lanes после FAIL тем же artifact path без нового qa-файла.

**При accepted `verify-qa` `fail` / `blocked` (product):**

1. В **одной** сессии QA: обновить `qa-*.yaml` (`qa_result: fail|blocked`,
   blockers/issues согласованы с payload judge), **merge** все machine blockers
   в `bugfix-queue.yaml` — по одному `items[]` на blocker id, без искусственного
   дробления «один item — один `make loop`».
2. Coherence: `source_qa` указывает на **этот** qa-файл; class/report согласованы
   с queue; `finish --step QA` **один раз** → kernel маршрутизирует в BUGFIX.
3. **Запрещено** повторять `verify-qa` для того же accepted product failure;
   **запрещено** gate-repair вместо очереди, если failure — product/evidence, не
   handoff.

**BUGFIX → re-QA:**

1. `verify-bugfix/pass` закрывает **текущую** очередь и **только** переводит в
   QA для re-validation. Это не «эпик DONE» и не отмена следующего `verify-qa`.
2. Re-QA снова следует §5.1: новый qa-файл, charter под текущий plan (включая
   cuts), полный parent-owned прогон, один judge, при FAIL — **полная** очередь
   разом.

| Анти-паттерн | Почему ping-pong |
|---|---|
| blocked `wire_journey` при уже принятом fixture-only cut | QA → human/BUGFIX по env, хотя код уже в scope |
| appetite cut только в prose агента, не в plan/decompose | re-QA с другим charter; judge находит новые AC gaps |
| копирование старого blocked qa | stale baseline / неверные lanes; лишние repair/finish |
| один blocker в queue за FAIL с несколькими id в payload | второй BUGFIX после re-QA на «дозабытые» дефекты |
| повторный `verify-qa` без нового qa при product FAIL | thrash; kernel route — queue + finish |

### Security path

```text
PLAN → DECOMPOSE → SECURITY artifact → verify-security/pass → DONE
```

Security does not acquire QA/context-sync merely because another phase has
them. CREATIVE is a workflow/artifact phase without a generic verify gate;
adding a gate requires an explicit phase contract, not reuse of a nearby one.

### Ownership at phase boundaries

| Boundary | Preconditions | Sole transition owner | Prohibited shortcut |
|---|---|---|---|
| DECOMPOSE → work | accepted `verify-decompose/pass`, complete tree | kernel | agent sets index `completed` |
| work step → next | valid implement/security artifact + accepted expected gate | kernel | manual finish, file existence, prose PASS |
| QA PASS → close | valid `qa_result: pass`, accepted `verify-qa/pass`, `context-sync/done` | kernel | QA parent calls finish after PASS |
| QA FAIL/BLOCKED → BUGFIX | QA artifact and route-ready bugfix queue (**all** judge blockers merged in `items[]`, one finish) | kernel | repeating `verify-qa` for same accepted product failure; one blocker per session |
| BUGFIX → re-QA | closed queue + accepted `verify-bugfix/pass` (or session-auto-finish when queue ready) | kernel | exit `make loop` / treat live advance as `COMMITTED` |
| appetite / lane contract before closing QA | plan `cut_list` + charter lanes match release (fixture vs live wire) | product + parent QA artifact | `wire_journey` blocked after peer deferred; cut only in chat |
| recovery retry | registry action and live identity | kernel/boundary | arbitrary respawn or retry without event |

Live phase advances inside one `loop.py run` invocation (including
session-auto-finish QA→BUGFIX and BUGFIX→QA) emit `STATE_CHANGED` so the
supervisor starts the next phase session immediately. `COMMITTED` is reserved
for epic completion (`DONE` / status complete), not for routing into BUGFIX.

`loop/kernel/engine.py` owns the phase-to-agent map and transactional
acceptance; `loop/kernel/lifecycle.py` is the hook/native-runtime seam;
`loop/kernel/preflight.py` validates semantic preconditions before a record can
consume a kernel transition.

## 6. Recovery is a finite state machine

### GATE CLOSE CONTRACT — same step life

Пока cursor текущей gate-сессии не перешёл после принятого kernel результата,
parent продолжает работу в той же сессии: `FAIL` → fix concrete blockers in parent or scoped IMPLEMENT workers
(или `gate-repair` только для protocol/fence) → тот же verifier;
`repair_recorded/done` — не PASS и не повод завершать parent. Неверный fence,
неполный handoff и отклонённый spawn исправляются в этой же сессии. Stop boundary
должна блокировать обычное завершение живой gate-сессии и возвращать следующий
разрешённый route из registry. Новый FAIL после ремонта снова требует ремонта;
старый FAIL не должен перекрывать более поздний принятый repair.

Нормальное завершение — принятый kernel переход; таймаут завершает работу без
присвоения PASS. Явное прерывание пользователя, отказ провайдера и невозможность
безопасно продолжать остаются отдельными аварийными остановками, а не успехом.
Не ослаблять проверку identity, evidence или security ради продолжения.

`loop/kernel/recovery.py::RECOVERY_REGISTRY` is the only recovery routing
authority. Prompts render the route; they do not reinterpret it. A recovery
event has one owner, action, retry budget and terminal action.

| Event class | Owner | Required next action | Never do |
|---|---|---|---|
| invalid fence / wrong schema / missing transport data | boundary | fix the fence and re-emit the same agent in the same step life | route product BUGFIX, silently normalise, or halt solely on a retry count |
| explicit wrong identity | boundary | correct spawn/identity and re-emit same agent | stamp over the wrong value |
| accepted non-QA product gate `fail` | parent/kernel | classify blockers: **A_scope_expand** (project-local code dependency ∉ `files:` → add ≤5 to shard+implement `files:` then fix), **B_runtime** (project deps/local runtime gap → Environment bootstrap, not expand), **D_in_scope_fix**, **C_need_human**; then same verifier | diary-stop / Stop-at-scope while A/B remain; expand unrelated repo paths; treat env/deps gaps as scope_expand |
| parent exits without accepted gate (prose / diary blocker / pre-gate bailout) on DECOMPOSE/IMPLEMENT/TASK/REFACTOR/SECURITY | parent/kernel | WRITE blockers into artifact **and** `step_open_blockers` machine carry; `gate_close_continue:phase_incomplete` — fix OPEN BLOCKERS (incl. Environment bootstrap) then spawn verifier; same step life | `finish_not_committed` exhaust → `STEP_RESTART`; diary-only exit; ignore carried blockers |
| limit restart (`STEP_RESTART` after exhausted budget) | parent/kernel | new session_id, but carry OPEN BLOCKERS into handoff; fix them then spawn gate | treat restart as clean-slate; discard blockers; re-declare same blocker as out-of-scope without a fix attempt |
| native Codex still finishes a denied child | runtime/kernel | discard the child fence; emit `PRE_KERNEL_CORRECTION` with exact required `agent_type` and pack | treat the denied child's FAIL/PASS as accepted; vague correction |
| accepted QA `fail`/`blocked` with route-ready queue | kernel | atomically route QA → BUGFIX | rerun QA gate for that result |
| QA blocked by runtime gap | kernel | `runtime-bootstrap`, at most configured cycles, then lane evidence | endless bootstrap / verifier spin |
| QA PASS rejected by product evidence | parent | write `qa_result: fail`, open queue, finish once to BUGFIX | `gate-repair` or a new verify gate |
| QA PASS rejected by handoff/metadata | kernel/repair | keep parent session alive; spawn `gate-repair` (or write NEW qa artifact for `qa_new_artifact_required`), then one `verify-qa` | end parent via `managed_gate_committed`; classify as `finish_not_committed` / `runtime_exit_1`; restart product QA lanes |
| repair/fix contract reject | boundary | re-emit the corresponding worker | rerun unrelated gate |
| `repair_recorded` fail / `prompt_incomplete:*` / `repair_result_rejected` | parent/kernel | same GATE CLOSE CONTRACT: fresh verifier blockers when handoff was malformed, else another `gate-repair`; keep phase/step | classify parent exit as `finish_not_committed` and restart product QA/IMPLEMENT |
| stale result | kernel | record and discard | retry it |
| duplicate result | kernel | no-op | apply a second transition |
| repeated unchanged failure | kernel | bounded halt / `NEED_HUMAN` | create progress only in evidence text |

Retry budgets belong to kernel constants and registry. A retry must have a new
machine event or changed input. The same fingerprint with unchanged input is
not progress.

## 7. Prompt and generated-surface architecture

The verifier prompt is assembled, not copied:

```text
harness/agents/templates/verify-base.md
        + harness/agents/verify-packs.yaml[pack]
        + harness/agents/verify-<phase>.md (phase delta)
        + harness/manifest.yaml
        └─ runtime-sync ─→ .codex/agents/*.toml and Claude mirrors
```

- Base template owns common read-only boundary, `CHECKLIST_REF` and one JSON
  fence example.
- Phase pack owns canonical `agent_id`, kind, outcomes, checklist source,
  allowed classes, max turns/tool policy and recovery class.
- Phase delta contains only the phase-specific judgement. It must not copy
  global wire dictionary, identity rules, retry policy or state diagram.
- Manifest owns discovery and runtime targets. `runtime-sync --check` detects
  source/pack drift and stale generated agents.
- Adding a verify gate means adding a closed pack, manifest entry, lifecycle
  expectation, typed handler/contract and tests. Forking a full prompt is not
  an alternative.

## 8. Change decision tree

Before writing code, classify the requested change at the first matching
boundary:

1. **Product evidence or acceptance condition?** Change its phase artifact,
   validator and checklist reference. Do not add a prompt-only check.
2. **Wire shape, identity or agent result semantics?** Change
   `verdict.py`, registry, boundary/lifecycle hook, all emit sources and
   negative contract tests in one cutover. Do not add an alias.
3. **Lifecycle transition, owner or retry?** Change engine + recovery registry
   + transition tests. Do not put the rule only in an agent prompt.
4. **Verifier instruction duplication?** Change base template or phase pack,
   then materialize with runtime-sync. Do not edit generated files.
5. **New phase/gate?** Define the checklist owner, expected agent, allowed
   result kind/outcomes, accept handler, recovery row and independent test
   before creating a prompt.
6. **One-time historical migration?** Make it explicit, bounded and completed
   before strict read. Delete migration code after use; runtime dual-read is
   forbidden.

## 9. Required change closure

Any boundary change is incomplete until all affected layers close together.

| Change | Minimum files/surfaces to review |
|---|---|
| `loop-result/v1` / payload / identity | `verdict.py`, `schema_registry.py`, `lifecycle.py`, `preflight.py`, `engine.py`, emit templates/agents, `spawn-hard.md`, tests |
| recovery route | `recovery.py`, `session.py`, `engine.py`, `lifecycle.py`, recovery/session/kernel tests |
| lifecycle state | `model.py`, `engine.py`, `lifecycle.py`, phase artifact validator and transition tests |
| checklist/evidence | `checklist.py`, relevant artifact schema/index reader, gate prompt pack and positive/negative tests |
| verifier prompt/pack | base, pack, phase delta, manifest, `runtime_sync.py`, generated drift/parity tests |
| QA result field | `schema_registry.py`, QA readers/writers, templates/rules, fixtures, tests; old field must be invalid |

Before handoff, run the smallest relevant test set and always include negative
coverage for the old/invalid path. For boundary work the normal minimum is the
affected subset of:

```bash
bin/pytest loop/tests/test_schema_registry.py loop/tests/test_recovery_registry.py \
  loop/tests/test_checklist.py loop/tests/test_kernel.py loop/tests/test_role_parity.py \
  loop/tests/test_workflow_contract.py loop/tests/test_app_lifecycle.py -q --tb=short
python3 bin/runtime-sync --check
```

Use narrower tests only when they cover the entire touched contract; run the
full contract subset for cross-layer wire, recovery or generated-surface work.

## 10. Architecture review checklist

An agent must answer all applicable items before declaring a loop-bound change
done:

- [ ] Is every new fact owned by exactly one layer?
- [ ] Does the transition enter kernel only as a valid typed record?
- [ ] Can an explicit malformed/old/wrong-identity input be rejected without
      fallback or normalisation?
- [ ] Does the evidence/checklist already have a phase-owned SoT? If not, is a
      new owner justified rather than a prompt copy?
- [ ] Is the recovery event in `RECOVERY_REGISTRY` with one route and bounded
      terminal behavior?
- [ ] Are stale, duplicate and no-progress behavior explicit?
- [ ] Did all canonical emitters and generated runtime surfaces move together?
- [ ] Is a newly added status/result name unambiguous (`outcome` for agent
      result, `qa_result` for QA artifact, machine state only in kernel)?
- [ ] Does the independent test prove both success and denial of the obsolete
      path, rather than merely import a module or inspect a field?
- [ ] For QA→BUGFIX: appetite cut in plan/decompose before closing QA when known;
      new qa file (not copied blocked baseline), parent-owned AC evidence before
      `verify-qa`, and all FAIL blockers merged into one route-ready queue?

## 11. Current code map

| Concern | Canonical implementation |
|---|---|
| cursor/state transaction | `loop/kernel/model.py`, `loop/kernel/store.py`, `loop/kernel/engine.py` |
| typed result envelope and fence validation | `loop/kernel/verdict.py`, `loop/kernel/schema_registry.py` |
| hook/native boundary and pre-kernel semantics | `loop/kernel/lifecycle.py`, `loop/kernel/preflight.py`, `loop/kernel/runtime.py` |
| recovery registry and session budgets | `loop/kernel/recovery.py`, `loop/kernel/session.py`, `loop/kernel/thrash_guard.py` |
| phase-owned checklist references | `loop/kernel/checklist.py` |
| QA and bugfix evidence/queue routing | `loop/kernel/index.py`, `loop/kernel/engine.py`, `loop/kernel/qa_bootstrap.py` |
| verifier source/packs/materialization | `harness/agents/`, `harness/manifest.yaml`, `loop/cli/runtime_sync.py` |
| parent spawn contract | `harness/instructions/spawn-hard.md` |
| contract/parity regression tests | `loop/tests/test_schema_registry.py`, `test_recovery_registry.py`, `test_checklist.py`, `test_kernel.py`, `test_role_parity.py`, `test_workflow_contract.py`, `test_app_lifecycle.py` |

## 12. Explicit non-goals

- Do not simplify the model by removing judges or letting a worker accept
  itself.
- Do not turn kernel into an untyped dispatcher.
- Do not make a second checklist registry just to shorten a prompt.
- Do not restore deleted video/workflow-pack agents or stale generated agents.
- Do not rename unrelated lane/evidence `status` fields to `outcome`.
- Do not expand a local change into a rewrite of all role workflows unless the
  boundary contract itself changed.
