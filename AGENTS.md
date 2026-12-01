# dev-hub

## Runtime entrypoint

Используй только entrypoint текущего runtime:

- Claude Code → `CLAUDE.md`
- Codex → `AGENTS.md`
- DSH → `AGENTS.md` with native `read`/`write`/`edit` tools

Не читай другой runtime entrypoint.

## Context contract

До анализа, изменений и основной работы:

- **IMPLEMENT / TASK / REFACTOR:** прочитай
 `.cursor/rules/shared/_lean/implement-bootstrap.mdc` и начальный shard.
- **BUGFIX / QA / DECOMPOSE / CREATIVE / SECURITY (loop):** начни с
  соответствующего `_lean/<mode>.mdc`, `activeContext` и текущего shard из
  `load_now`.
- **PLAN / brownfield VAN / прочие вне loop force-bootstrap:** entrypoint →
 `.cursor/rules/mainrule.mdc` → выбранная role/mode chain с Gates и `@`-ссылками.

Это стартовый контекст, а не жёсткий алгоритм. Если shard неполон, агент может
прочитать дополнительный релевантный файл или выполнить узкий поиск и указать
причину в handoff. Policy lazy-файлы и skills загружаются по необходимости.
Точные границы состояния, scope и gate payload остаются машинными boundary.

Классификация обязательности: `.cursor/rules/shared/agent-autonomy.mdc`.

## Workflow router

По таблице router выбери текущую команду, роль и режим. Используй bootstrap как
рекомендуемый стартовый маршрут, затем выбирай способ решения по acceptance
criteria текущего shard.

Не загружай нерелевантные workflow или skills и не меняй роль/режим без причины.
Пути и имена файлов определяются каноническими workflow, index и skills.

Роли вне BACK/FRONT/APP (указатели, не режимные правила):

- `EVAL …` → `.cursor/rules/eval/mainrule.mdc`
- `DEVOPS` / `DEVOPS <темы>` → `.cursor/rules/devops/mainrule.mdc`

Режимные boundary (QA / BUGFIX / DECOMPOSE / stack / Frappe) — в
`{role}/isolation_rules/_lean/<mode>.mdc` и shared gates после выбора команды.

## Workflow-owned skills

Единственный skill-root этого workflow — локальный `.agents/skills/` репозитория
(в dev-hub он указывает на `harness/skills/`). Автоматический skills-каталог
Codex отключён в `.codex/config.toml`, поэтому его полный список не является
частью стартового prompt.

Загружай только конкретные локальные `SKILL.md`, явно указанные выбранной
role/mode chain или текущим shard (`skills.impl`, `skills.design`,
`skills.design_skills`, audit skills). Если workflow или shard не назвал
skill-путь, не загружай skills и не угадывай соседние. Явный запрос пользователя
или runtime на конкретный skill имеет приоритет.

Для DSH ссылки `@file` — это навигация, а не готовый system prompt: прочитай
entrypoint, выбери текущую фазу, затем последовательно прочитай только файлы
выбранной цепочки и явно перечисленные `SKILL.md`.

## Session context

Для role command используй `memory-bank/activeContext.md` и только текущие
пути из `load_now`. Не подменяй текущий shard другим epic или режимом.
Write `activeContext` — `.cursor/rules/token-economy-stub.mdc` §0.7.

## Context ledger and budget enforcement

- Context ledger: durable metadata tracking для Read/Edit решений (allow, cached-ref, duplicate deny, split, fail.closed).
- Read semantics: duplicate Read неизменённого диапазона запрещён; при изменении файла (hash mismatch) перечитывается только новый диапазон.
- Plan jump: IMPLEMENT/TASK/BUGFIX используют ограниченные `plan_jumps`, чтение whole plan запрещено.
- Search allowlist: поиск по умолчанию ограничен файлами шага (`files:`). Для
  расширения сначала используй graphify, если он доступен и нужен для структуры;
  в hub/tooling repo или при недоступном graphify допустим bounded inventory/`rg`
  с краткой причиной в handoff. Write scope автоматически не расширяется.
- Derived identity: root и subagent соблюдают единый контракт ledger и derived_identity без provider drift.

## Общие правила

- Отвечай пользователю на русском языке.
- В конце ответа указывай название модели ИИ.
- Исправляй причину ошибки, не скрывай её fallback-логикой.
- Коммиты и PR выполняй только по явному запросу.
- Комментарии в коде добавляй только по запросу.
