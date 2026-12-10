# Промпт-план: упрощение surface-verdicts и gate-контрактов

**Статус:** pre-PLAN briefing (не `plan.md`, не очередь).  
**Как пользоваться:** передать в `BACK PLAN` / `BACK PLAN REFACTOR` как вход для нарезки. Формальные `md/prompt.md` и `md/plan.md` создаются только в фазе PLAN по осям ниже.  
**Решение:** машиночитаемый результат сохраняется; упрощается обвязка, а не fail-closed gate. Старые wire-схемы, aliases, fallback-читатели и дублирующие prompt-контракты после cutover удаляются.

---

## 0. Цель всей нарезки (Covering)

### Outcome

После нарезки loop имеет один строгий wire-envelope `loop-result/v1` с закрытым `kind`, единым полем `outcome` и типизированным `payload`. Checklist gate живёт в существующем artifact SoT, а не в длинной лекции agent-prompt. Verify-агенты собираются из общего шаблона и phase-pack. Lifecycle-инварианты enforced kernel’ом. QA-артефакт не использует имя `verdict`.

Целевая модель:

```text
worker пишет product artifact
judge проверяет artifact/checklist и пишет loop-result
boundary валидирует wire и identity
kernel принимает typed result и двигает state machine
```

### Axes — отдельные эпики, не склеивать

0. Ownership и recovery matrix: один владелец каждого состояния и одно действие на каждый boundary event.
1. Судья и state machine: статусы/index/checkpoints принадлежат kernel.
2. Единый strict wire `loop-result/v1`: envelope + discriminated typed payload.
3. Checklist SoT вне prompt body: использовать существующие shard/freeze/queue artifacts без создания второго равного SoT.
4. Один verify-template + phase packs.
5. Удаление casing/anti-mix vocabulary из активных instruction surfaces.
6. Переименование top-level QA-артефактного поля `verdict` → `qa_result`.

### Invariants

- Behavior freeze: смысл фаз и product lifecycle не меняется; accepted PASS/FAIL/blocked продолжает переходить только через kernel.
- Replace-not-wrap: новый путь заменяет старый. Runtime не принимает старую и новую схему одновременно.
- Никаких adapter, alias, silent fallback и «preferred new» режима после cutover.
- Если нужна миграция старых файлов, это отдельная одноразовая явная операция до cutover; runtime dual-read запрещён.
- Boundary может заполнить только transport-owned identity/timestamp из live cursor. `kind`, `outcome` и product payload не угадываются из prose.
- `accept_*` остаются семантически раздельными; единый envelope не превращает kernel в безтиповой dispatcher.
- Kind I: agents, generated Codex/Claude surfaces, spawn-hard, CLI parent protocol, templates, tests и docs меняются в том же эпике, что и контракт.
- Старые тестовые fixtures и obsolete assertions переписываются или удаляются в том же эпике.
- Исторические memory-bank/audit записи не являются runtime SoT и не добавляют compatibility path.
- Один эпик изменяет одну ось; mega-plan запрещён.

### Out всей нарезки

- Смена семантики PLAN/DECOMPOSE/IMPLEMENT/QA.
- Новые product-фичи managed projects.
- Перепись всего workflow hot path или role core «заодно».
- Удаление verify-gate агентов.
- Унификация product artifact schemas, кроме top-level QA field rename в оси 6.
- Сохранение video/workflow-pack subsystem: его нет в текущем active manifest и возвращать его нельзя.

### Done when

1. Для всех managed transition results существует один canonical envelope и строгая kind-specific validation.
2. Каждое состояние имеет одного owner’а и одну recovery action.
3. Agent prompt содержит роль, scope, checklist reference и emit contract, но не lifecycle-энциклопедию.
4. Старые schema names, QA field names, aliases и active instruction copies удалены.
5. `runtime_sync --check`, parity tests и full contract tests подтверждают отсутствие drift.

### Forbidden after

dual wire SoT · dual checklist SoT · eternal adapter · silent old-field fallback · prose PASS как transition · agent-owned lifecycle status · retry без нового machine event или изменения состояния.

### Chat decisions

- Машиночитаемый результат нужен.
- Worker ≠ judge ≠ boundary ≠ kernel.
- Упрощать vocabulary и prompt body; не ослаблять проверку.
- Практичный порядок: ownership/recovery → state machine → wire → checklist → template → vocabulary purge → `qa_result`.

---

## 1. Ось: ownership и recovery matrix

### Зачем

Схема сама по себе не устраняет циклы. Самоблокировка возникает, когда prompt, CLI и lifecycle по-разному трактуют один и тот же event: invalid fence, accepted FAIL, rejected PASS, product failure, runtime BLOCKED или stale child.

### Ownership SoT

Зафиксировать в kernel contract matrix:

| Объект | Единственный owner | Что делают остальные |
|---|---|---|
| product implement/QA/security artifact | worker/parent по текущему workflow | judge только читает и проверяет |
| judge result | managed subagent | parent не переписывает результат |
| result schema/identity | boundary | child не вызывает validator и не создаёт stamp |
| cursor, phase, attempt, session | kernel | agent не редактирует |
| index и step/checkpoint status | kernel transition | agent не ставит `completed` |
| QA queue routing | kernel по accepted QA result + artifact | parent только создаёт валидный artifact/queue |
| context-sync closure | context-sync result + kernel | parent не вызывает ручной finish после accepted done |

### Recovery matrix

Каждый machine event должен иметь ровно одну следующую action:

| Event class | Owner | Следующее действие | Повтор |
|---|---|---|---|
| invalid `loop-result` fence | boundary/parent | исправить emit и повторить тот же managed agent с тем же live identity | только bounded schema retry |
| wrong identity или missing required transport field | boundary/parent | исправить spawn identity/emit contract и повторить тот же agent | bounded; repair не вызывается |
| accepted gate `FAIL` с product blocker | parent/kernel | записать artifact + bugfix queue и идти в BUGFIX route | тот же gate не повторять |
| accepted QA `BLOCKED` из-за runtime gap | parent/kernel | direct fix или `runtime-bootstrap`, затем lane evidence | ≤2 bootstrap cycles |
| accepted QA `FAIL`/`BLOCKED` с route-ready queue | kernel | атомарно перевести QA → BUGFIX | verify-qa не повторять для того же результата |
| QA PASS rejected из-за product evidence | parent | записать `qa_result: fail` + queue и один QA finish → BUGFIX | verify-qa/gate-repair не повторять |
| QA PASS rejected из-за handoff/metadata contract | gate-repair/kernel | исправить конкретный artifact boundary, затем один verify-qa | только после accepted repair |
| repair/fix/sync result rejected | boundary | повторить только соответствующего worker | другие gates не запускать |
| stale child from old session/step | kernel | записать stale event и отбросить результат | не retry |
| no-progress повтор того же fingerprint | kernel | reclassify или `NEED_HUMAN`/bounded halt | бесконечный retry запрещён |

### Что сделать

1. Перенести таблицу в machine-readable kernel registry или typed transition table. Prompt только ссылается на outcome action.
2. Удалить из prompts самостоятельные трактовки recovery, если они не совпадают с registry.
3. Разделить protocol failure, product failure и runtime failure отдельными diagnostic/event codes.
4. Сделать idempotency ключом `(session_id, epic_id, step_id, kind, agent_id, result_digest)` и явно обрабатывать delayed results.
5. Добавить contract tests: каждый event имеет owner, action, retry policy и terminal condition.

### In

- Kernel recovery registry и transition tests.
- Parent/CLI recovery rendering из единого registry.
- APP/BACK/FRONT/INTEG parity tests на одинаковую классификацию событий.
- Stale, duplicate, no-progress и retry-budget characterization tests.

### Out

- Новый wire envelope (ось 3).
- Изменение product QA semantics.
- Новый prompt template (ось 5).

### Done when

1. Для каждого boundary event существует одно machine action.
2. Ни один active prompt не говорит одновременно «repair + retry» и «не retry» для одного event class.
3. Accepted product FAIL не превращается в schema retry.
4. Stale/no-progress результат не перезапускает живой шаг.
5. Retry budget принадлежит kernel, а не памяти модели.

### Forbidden after

generic «retry same gate» без event class · gate-repair для product QA failure · повтор accepted FAIL · ручной finish после accepted PASS · prose-only recovery.

### Заготовка `## Epic`

```markdown
## Epic

### Outcome
Каждый managed result event имеет одного owner, одну recovery action и bounded retry policy; contradictory recovery prose удалена.

### In
- Kernel ownership/recovery registry
- Event classification and idempotency
- Parent/CLI/APP instruction parity
- Contract tests for every route

### Out
- Новый result wire
- Checklist extraction
- Verify template merge

### Done when
1. Event → action → retry policy задаётся машинно
2. Product failure, protocol failure, runtime gap и stale child не смешиваются
3. Повтор без нового состояния невозможен

### Forbidden after
ambiguous recovery · unbounded retry · prose-only route · gate-repair for product FAIL
```

---

## 2. Ось: judge и state machine

### Зачем

Сейчас часть lifecycle уже enforced kernel’ом, но это всё ещё пересказывается в verify prompts. Это создаёт вторую authority surface и провоцирует ложные FAIL вокруг `in_progress`/`completed`.

### Что сделать

1. Зафиксировать в kernel: только accepted transition пишет `completed`, index status и checkpoint status.
2. `implement-flush` готовит evidence/checkpoint state перед judge; agent никогда не редактирует machine-owned status fields.
3. Verify checklist проверяет evidence, checkpoints и VERIFY; не FAIL только из-за легитимного pre-PASS `in_progress`.
4. Machine-owned violation даёт typed diagnostic code (`step_status_machine_owned`, `checkpoint_status_machine_owned`), а не prompt essay.
5. Удалить длинный status contract из verify agents и оставить одну ссылку на machine contract.
6. Запретить ручной `finish` после accepted PASS и ручной `completed` до accepted PASS.

### In

- `accept_*`/flush invariants и transaction tests.
- Удаление status lifecycle prose из agents, spawn-hard, CLI и APP rules.
- Machine blocker codes и route tests.

### Out

- Смена result wire.
- QA evidence pack redesign.
- Изменение фаз.

### Done when

1. Agent не может честно пройти FINISH ручной записью `completed`.
2. Kernel единолично меняет step/index/checkpoint lifecycle state.
3. Judge не FAIL-ит только из-за легитимного `in_progress`.
4. Status state diagram отсутствует из обязательного verify prompt.

### Forbidden after

agent-owned completion · dual status authority · prompt-only machine invariant · ручной finish после accepted result.

### Заготовка `## Epic`

```markdown
## Epic

### Outcome
Lifecycle status и completion принадлежат kernel; judge проверяет evidence, а не управляет state machine.

### In
- Machine invariants and tests
- Typed machine diagnostics
- Purge duplicated status lectures

### Out
- Result wire rename
- QA field rename

### Done when
1. Только kernel пишет completion state
2. `in_progress` до accepted PASS не является ошибкой
3. Prompt не содержит state diagram

### Forbidden after
agent-owned status · ручной completed · prose вместо machine check
```

---

## 3. Ось: единый strict wire `loop-result/v1`

### Зачем

Сейчас gate, sync, repair и fix имеют разные schema names и поля. Нужно схлопнуть transport vocabulary, но не превратить payload в безтиповой мешок optional fields.

### Canonical envelope

```json
{
  "schema": "loop-result/v1",
  "kind": "gate",
  "outcome": "pass",
  "agent_id": "verify-implement",
  "session_id": "<session_id>",
  "epic_id": "<epic_id>",
  "step_id": "<step_id>",
  "recorded_at": "<iso8601>",
  "payload": {
    "blockers": []
  }
}
```

`kind` — закрытый enum:

```text
gate | sync | repair | fix | inventory
```

`outcome` — одно имя поля с kind-specific enum:

| kind | допустимый outcome |
|---|---|
| gate | `pass`, `fail`, `blocked` |
| sync | `done`, `fail` |
| repair | `done`, `partial`, `fail` |
| fix | `done`, `fail` |
| inventory | `done`, `fail` |

Нельзя принимать `gate + done`, `repair + pass`, `fix + blocked` или неизвестные combinations.

### Identity policy

- Для loop-bound `gate/sync/repair/fix` identity сверяется с live cursor.
- `session_id`, `epic_id`, `step_id`, `agent_id` и `recorded_at` — transport-owned; boundary может заполнить только отсутствующее поле из live spawn/cursor context.
- Явное неправильное значение всегда reject.
- `kind`, `outcome` и `payload` boundary не угадывает и не исправляет.
- `recorded_at` создаётся boundary, если child его не указал.
- Inventory получает явный scope/session identity и не двигает cursor.

### Semantic split

Единый parser/envelope не означает единую transition function:

- `gate` → `accept_gate_result`;
- `sync` → `complete_context_sync`;
- `repair` → `record_repair`;
- `fix` → `record_fix`;
- `inventory` → `record_inventory_sidecar`.

Каждый handler остаётся fail-closed и проверяет свой typed payload.

### Что сделать

1. Ввести Pydantic discriminated models для envelope и каждого payload.
2. Перевести schema registry, boundary, lifecycle, runtime, engine и tests на `loop-result/v1`.
3. Перевести emit sites всех managed agents и parent protocol strings.
4. Удалить старые `loop-gate-verdict/v1`, `loop-context-sync-result/v1`, `loop-repair-result/v1`, `loop-bugfix-fix-result/v1` из active code, prompts, manifest-generated surfaces и tests.
5. Удалить отдельные parser branches, которые существуют только ради старых schema names.
6. Удалить agent-side validator instructions: child emit’ит один fence, boundary принимает или reject’ит.
7. Удалить CLI/parent protocol references, которые обучают старому wire. Diagnostic CLI не является agent protocol.

### In

- Envelope + discriminated payload models.
- Schema registry and typed accept handlers.
- Lifecycle/runtime/engine/parser cutover.
- Agent emit and parent spawn cutover.
- Characterization and negative tests for wrong kind/outcome/payload.

### Out

- Checklist content (ось 4).
- Verify template merge (ось 5).
- QA artifact field rename (ось 7).
- Product transition semantics.

### Done when

1. Managed agent result принимается только как valid `loop-result/v1`.
2. Старые schema names дают `schema_unknown`/`legacy_schema_rejected` и нигде не normalise’ятся.
3. Kind-specific payload validation сохраняет fail-closed semantics.
4. Нет active instruction с примерами старых fence names.
5. Accepted result idempotent; stale result не меняет живой cursor.

### Forbidden after

flat payload с десятками optional fields · dual schema acceptance · old-schema alias · prose PASS · automatic cross-kind outcome coercion.

### Заготовка `## Epic`

```markdown
## Epic

### Outcome
Все managed agent results принимаются через strict `loop-result/v1` envelope с kind-specific typed payload; старые fence names удалены.

### In
- Envelope and discriminated payloads
- Parser/accept/lifecycle cutover
- Agent and CLI emit cutover
- Positive and negative tests

### Out
- Checklist extraction
- Verify template merge
- QA artifact rename

### Done when
1. Новый envelope — единственный accepted agent-result wire
2. Wrong kind/outcome/payload rejects fail-closed
3. Старые schema names удалены из active runtime и instruction surfaces

### Forbidden after
dual schema · universal optional payload · old-schema alias · prose transition
```

---

## 4. Ось: checklist SoT вне prompt body

### Зачем

`verify-*` сейчас содержит role rules, lifecycle explanation, tool order, evidence semantics и anti-mix vocabulary. Часть этого уже существует в artifact SoT и kernel. Дублирование увеличивает prompt и создаёт drift.

### Правило SoT

Не создавать третий равный checklist source поверх существующих artifacts. Использовать текущий SoT:

| Gate | Checklist/evidence SoT |
|---|---|
| implement | decompose step `verify`/checkpoints + implement evidence |
| bugfix | bugfix queue + bugfix report |
| decompose | plan/index/shards + structural/semantic validators |
| security | security execute artifact + matching decompose step |
| QA | frozen QA checklist + suite/evidence packs |
| sync/repair/fix | typed operation contract и ALLOW scope |

Если нужен reusable machine contract, он содержит только `checklist_id`, assertion type и evidence class. Он не копирует AC text из shard/freeze.

### Что сделать

1. Добавить в spawn/result context `checklist_id`, source path и digest там, где это необходимо для identity.
2. Kernel проверяет наличие, parseability, digest и required evidence shape.
3. Judge читает checklist SoT и доказывает его пункты по ALLOW READ.
4. Parent-packed AC, не являющиеся SoT, игнорируются.
5. Из agent prompts удалить procedure, которую уже enforced kernel/CLI: scope, identity, status ownership, schema validation, retry routing.
6. QA evidence packs оставить в artifact как структуру parent результата; verify проверяет shape/eligibility, но не дублирует полный workflow.
7. Missing checklist item даёт typed blocker, а не prose-only FAIL.

### In

- Existing shard/freeze/queue contract validators.
- Optional metadata registry без копии acceptance wording.
- Урезание agent/spawn/CLI prompt bodies.
- Tests на missing/invalid checklist and digest mismatch.

### Out

- Wire schema cutover (ось 3).
- Физическое слияние agent files (ось 5).
- QA field rename (ось 7).

### Done when

1. Обязательная проверка задана artifact/kernel path, а не только prose.
2. В prompt нет второй копии AC/checklist как равного SoT.
3. Green gate без valid checklist/evidence невозможен.
4. Длина procedural body verify prompts существенно уменьшена.

### Forbidden after

новый третий checklist SoT · prompt AC как равный канон · silent missing checklist · возврат удалённых procedural простыней.

### Заготовка `## Epic`

```markdown
## Epic

### Outcome
Judge работает по существующему typed artifact/checklist SoT; prompt содержит только роль, scope и emit contract.

### In
- Checklist references/digests
- Kernel presence/shape checks
- Prompt slimming and tests

### Out
- Wire rename
- Verify template merge
- QA field rename

### Done when
1. Второго равного checklist SoT нет
2. Gate зависит от machine-readable checklist/evidence
3. Удалённые prompt sections не влияют на PASS

### Forbidden after
dual checklist · prose-as-SoT · missing evidence treated as PASS
```

---

## 5. Ось: один verify-template + phase packs

### Зачем

Восемь agent files копируют fence example, vocabulary, tool policy, budgets и FORBIDDEN blocks. Это источник prompt drift. После сокращения checklist нужно сделать общую структуру, иначе копипаста просто будет создана заново.

### Что сделать

1. Ввести один base verify template с минимальными блоками: role, read-only boundary, ALLOW READ, checklist reference, emit `loop-result/v1`.
2. Ввести phase-pack registry:
   - `agent_id`;
   - `kind`;
   - allowed outcomes;
   - checklist source;
   - required ALLOW classes;
   - maxTurns/tool policy;
   - recovery class.
3. Agent source хранит только role-specific delta; общий wire, identity и lifecycle text не копируются.
4. Manifest владеет pack id; runtime-sync materializes Codex/Claude surfaces из manifest + source.
5. Generated files не редактируются вручную; parity test проверяет source hash, pack id и отсутствие stale agents.
6. Все active agent families, включая `verify-security`, входят в inventory. Удалённые video/workflow-pack agents не добавляются обратно.

### In

- Base template + phase packs.
- Manifest/runtime-sync integration.
- Migration всех current gate agents.
- Codex/Claude parity and stale-pruning tests.

### Out

- Содержание конкретных AC/checklists (ось 4).
- Wire redesign (ось 3).
- Product QA semantics.

### Done when

1. Общий wire/tool/lifecycle block существует в одном source.
2. Добавление phase gate требует pack, а не fork большой инструкции.
3. Generated mirrors совпадают с source и не содержат старых agent ids.
4. Role-specific prompt остаётся коротким и проверяемым.

### Forbidden after

N полных копий · ручные generated edits · stale agent discovery · возвращение удалённого video subsystem.

### Заготовка `## Epic`

```markdown
## Epic

### Outcome
Verify agents собираются из одного base template и phase-pack; role-specific prompt не является копией общего protocol dictionary.

### In
- Base template
- Pack registry
- Manifest/runtime-sync cutover
- Parity tests

### Out
- Новый wire
- Checklist content
- Product semantics

### Done when
1. Один source владеет общим verify contract
2. Phase-specific различия заданы pack
3. Старые agent bodies и generated stale files удалены

### Forbidden after
copy-paste SoT · manual mirrors · soft compatibility templates
```

---

## 6. Ось: удалить casing/anti-mix vocabulary из активных prompts

### Зачем

Текущий `GATE_VERDICT/YAML_VERDICT/REPAIR_STATUS/...` dictionary компенсирует несколько wire schemas. После осей 2–5 он больше не должен быть обязательным знанием модели.

### Canonical policy

- `loop-result/v1` использует только lowercase `kind` и `outcome`.
- Canonical parser не uppercases/lowercases outcome и не преобразует один kind в другой.
- Неверный casing — schema reject с machine diagnostic.
- Boundary может удалить human prose только до typed payload parsing; неизвестные product payload keys не silent-drop’ятся.
- Нет отдельной команды, которую child обязан вызвать перед emit.

### Что сделать

1. Удалить full surface vocabulary из всех `harness/agents`, generated `.codex`, Claude mirrors и role prompts.
2. Удалить anti-mix tables из `spawn-hard`, CLI parent protocol и shared surface docs.
3. Удалить `surface-verdicts.md`, если после cutover на него не остаётся human-documentation потребности. Если оставить краткую справку, она не должна быть loaded/required на spawn и не является SoT.
4. Удалить prompt examples старых schema names и uppercase gate fields.
5. Оставить machine diagnostics (`kind_mismatch`, `outcome_invalid`, `legacy_schema_rejected`) в kernel/test output, а не в agent lecture.
6. Проверить `rg` inventory по active runtime/instructions; historical research/audit text не считается active path.

### In

- Strict enum validation and negative tests.
- Purge active anti-mix prose.
- Rewrite generated surfaces through runtime-sync.
- Parent/agent prompt snapshot tests.

### Out

- Lifecycle state ownership (ось 2).
- QA artifact field rename (ось 7).
- Product test semantics.

### Done when

1. Agent не должен знать чужие protocol names, чтобы вернуть valid result.
2. Неверный casing/schema отсекается кодом.
3. Ни один active prompt не содержит полный anti-mix dictionary.
4. Нет второго human-documentation SoT для wire.

### Forbidden after

prose-enforced casing · silent normalization canonical wire · duplicate surface dictionary · validator command in child protocol.

### Заготовка `## Epic`

```markdown
## Epic

### Outcome
Wire validity enforced parser’ом; active agent prompts не учат casing и чужие result vocabularies.

### In
- Strict canonical parsing
- Active prompt purge
- Generated surface refresh
- Negative/parity tests

### Out
- Lifecycle transition rules
- QA artifact rename

### Done when
1. Invalid wire machine-rejects
2. Agent body содержит только свой role/pack contract
3. Старый vocabulary удалён из active surfaces

### Forbidden after
dual docs · silent normalization · validator pre-emit ritual
```

---

## 7. Ось: top-level QA field `verdict` → `qa_result`

### Зачем

QA artifact — это product/parent evidence, а не agent result. Сейчас одинаковое имя `verdict` создаёт лишнее пересечение с judge result.

### Что сделать

1. В `epic-qa/v1` и `app-qa/v1` заменить top-level поле на `qa_result: pass|fail|blocked`.
2. Обновить schema registry, writers, readers, `qa_verdict()` equivalent, engine, CLI, templates, role rules и tests.
3. Удалить fallback на старое `verdict` и fallback на top-level `status`.
4. Внутренние lane statuses (`lanes[].status`, runtime evidence status, queue item status) не переименовывать: это другие typed fields и другие owners.
5. Переписать fixtures и удалить obsolete tests с `verdict`.
6. Старый top-level `verdict` после cutover даёт validation error. Runtime не делает dual-read.
7. Для уже существующих активных artifacts выполнить явную одноразовую rewrite/delete migration до включения strict reader; исторические artifacts не становятся compatibility source.

### In

- QA schemas and validators.
- Engine/CLI/index readers and writers.
- APP/BACK/FRONT/INTEG templates/rules.
- Fixtures, migration check and purge tests.

### Out

- Agent result envelope (ось 3).
- Lane/product test semantics.
- Rename every unrelated `status` field.

### Done when

1. Valid QA artifact требует `qa_result`.
2. `verdict` и top-level `status` не принимаются как alias.
3. Active instructions не используют `YAML_VERDICT`.
4. Kernel reads exactly one top-level QA result field.

### Forbidden after

вечный alias · dual field SoT · silent old-file acceptance · переименование unrelated lane statuses.

### Заготовка `## Epic`

```markdown
## Epic

### Outcome
QA artifacts используют `qa_result`, не пересекающийся по имени с agent result envelope.

### In
- Schema and reader/writer cutover
- Active instruction updates
- Explicit old artifact migration
- Purge tests

### Out
- Agent wire
- Product QA semantics

### Done when
1. Старое top-level `verdict` невалидно
2. `qa_result` — единственный QA outcome field
3. Top-level status fallback удалён

### Forbidden after
dual field · perpetual alias · silent migration
```

---

## 8. Рекомендуемый порядок batch

| Порядок | Ось | Почему |
|---:|---|---|
| 1 | Ownership/recovery | Сначала устранить conflicting routes и retry ambiguity |
| 2 | Judge/state machine | Убрать dual authority до сокращения prompts |
| 3 | `loop-result/v1` | Затем заменить transport contract без compatibility layer |
| 4 | Checklist SoT | Удалить procedural duplication, сохранив существующий artifact SoT |
| 5 | Verify template + packs | Не копировать уже сокращённые prompts заново |
| 6 | Anti-mix purge | Удалить vocabulary после canonical wire и packs |
| 7 | `qa_result` rename | Финально убрать последнее top-level пересечение имён |

### Dependencies

- Axis 1 precedes all recovery-related prompt changes.
- Axis 2 can start after ownership matrix and must land before deleting lifecycle prose.
- Axis 3 precedes Axis 6 and enables Axis 5.
- Axis 4 depends on existing artifact validators, not on a new parallel checklist SoT.
- Axis 5 depends on Axes 3–4.
- Axis 6 depends on strict wire and template packs.
- Axis 7 depends on Axis 3 and should land after active vocabulary purge.

---

## 9. Общий AC− / риски

### AC−

- Нет dual wire acceptance.
- Нет flat universal payload с необязательными полями всех kinds.
- Нет adapter, alias или runtime fallback.
- Нет dual checklist SoT.
- Нет agent-owned completion/status.
- Нет accepted product FAIL → повтор того же judge.
- Нет retry без нового event/state change.
- Нет full surface dictionary в active agents.
- Нет video/workflow-pack references в active manifest/instructions.
- Нет top-level QA `verdict` после cutover.

### Риски

- Большой blast radius в `loop/kernel/cli.py`, `lifecycle.py`, `engine.py`, `verdict.py`, registry и tests — резать по осям.
- Existing active cursors/artifacts могут иметь старую форму: нужна явная остановка/cutover migration, а не dual-read.
- Codex/Claude generated mirrors должны обновляться только через source + runtime-sync.
- `qa_result` rename затрагивает readers, writers, templates и многочисленные fixtures.
- Упрощение prompt не должно удалять проверку, которая ещё не реализована в kernel.
- Strict casing без хороших emit examples может увеличить invalid-result rate; это проверяется negative/behavior tests, а не fallback.

### Не делать в этой нарезке

- Убирать verify-агентов.
- Заменять kernel accept на «модель сказала ок».
- Сохранять старые схемы для старых consumers.
- Добавлять новую checklist систему поверх decompose/freeze/queue SoT без доказанной необходимости.
- Переписывать весь token-economy или role workflow.
- Возвращать удалённые video/workflow-pack gates.

---

## 10. Board (черновик для будущего PLAN)

```yaml
title: Упрощение результатов агентов loop
summary: |
  Сейчас результаты managed agents, QA artifacts и lifecycle statuses используют разные имена,
  а recovery actions частично размазаны между kernel, CLI и prompts. Это вызывает формальные
  reject, повтор одного и того же шага и самоблокирующиеся recovery loops.

  Зачем это бизнесу
  Надёжный автозапуск разработки без ручной расшифровки ответов агентов и без лишних перезапусков
  из-за формальной разницы между verdict/status/outcome.

  Технически
  1) Зафиксировать ownership и recovery matrix
  2) Оставить lifecycle state machine за kernel
  3) Заменить старые fence на один strict loop-result envelope с typed payload
  4) Убрать checklist и procedural duplication из prompts
  5) Собрать verify agents из base template + phase packs
  6) Удалить casing/anti-mix vocabulary из active surfaces
  7) Переименовать top-level QA verdict в qa_result
```

---

## 11. Covering-блок для всех будущих `prompt.md`

```markdown
## Covering

### Outcome
Managed agent results идут через strict `loop-result/v1` envelope с typed payload; ownership/recovery
заданы kernel matrix; checklist живёт в существующем artifact SoT; verify собирается из base template
и phase-pack; active prompts не содержат anti-mix vocabulary; lifecycle status owned kernel’ом;
QA artifact использует `qa_result`.

### Axes
- Ownership and recovery matrix
- Judge vs state machine
- Strict loop-result envelope
- Checklist SoT and prompt slimming
- Verify base template + phase packs
- Purge active casing/anti-mix vocabulary
- QA `verdict` → `qa_result`

### Invariants
- Fail-closed accept остаётся
- Replace-not-wrap: старое удаляется
- Никаких adapter/alias/fallback после cutover
- Kind I surfaces обновляются вместе с контрактом
- Kernel transition remains typed and transactional
- Не склеивать оси в mega-plan

### Out
- Продуктовые фичи
- Удаление verify-gate института
- Смена смысла lifecycle phases
- Возврат удалённого video/workflow-pack subsystem

### Done when
1. Старый обход не принимается без ошибки
2. Для каждого event есть один owner и один next action
3. Agent prompt не является вторым SoT
4. У каждого эпика есть negative tests на старый контракт

### Forbidden after
dual SoT · dual wire · eternal alias · unbounded retry · prose transition

### Chat decisions
- Machine result сохраняется
- Envelope унифицируется, payload остаётся typed
- Старое заменяется и удаляется
```

---

## 12. Следующий шаг оператора

1. Передать этот briefing в `BACK PLAN` или `BACK PLAN REFACTOR` с указанием: «нарезать строго по осям 1–7; ось 0 — обязательный covering gate, не объединять эпики».
2. В PLAN для каждой оси создать отдельные `plan/<epic>/md/plan.md` и `md/prompt.md`.
3. В каждый PLAN включить ownership/recovery impact и explicit delete list.
4. Для каждой оси указать exact old paths/symbols to delete, новые machine tests и отрицательные AC.
5. Записать зависимости в `roadmap/queue.yaml`.
6. После PLAN выполнить board sync по полным epic ids.
7. До реализации проверить, что нет активных старых sessions/results, которые могли бы пересечь cutover.

---

## Ожидаемый результат

Система должна стать не «умнее за счёт ещё большего prompt», а строже за счёт ownership и машинных контрактов:

```text
worker → artifact
judge → loop-result/v1
boundary → validate + identity
kernel → typed accept + transition
```

Если старый формат встречается после cutover, он не чинится fallback’ом и не отправляется в новый gate. Он даёт machine error, а старый source/test/artifact удаляется или явно мигрируется до включения нового reader.

**HARD RULE:** никаких fallback, adapter, alias, dual-read и «подержим старое на всякий случай». Только замена старого на новое и удаление старого.
