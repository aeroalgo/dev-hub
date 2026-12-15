# dev-hub

## Runtime entrypoint

Используй только entrypoint текущего runtime:

- Claude Code → `CLAUDE.md`
- Codex → `AGENTS.md`
- DSH → `AGENTS.md` with native `read`/`write`/`edit` tools

Не читай другой runtime entrypoint.

## Context contract

До анализа, изменений и основной работы:

- **IMPLEMENT / TASK / REFACTOR:** начни с `.cursor/rules/shared/_lean/implement-bootstrap.mdc`
  и текущего shard.
- **BUGFIX / QA / DECOMPOSE / CREATIVE / SECURITY (loop):** начни с `_lean/<mode>.mdc`,
  `activeContext` и путей текущего `load_now`.
- **PLAN / brownfield VAN / прочие:** entrypoint → `.cursor/rules/mainrule.mdc` →
  role/mode chain с Gates и `@`-ссылками.

Это рекомендуемый порядок загрузки, а не фиксированный сценарий решения. Если
контекста недостаточно, агент может сделать дополнительный узкий поиск или
прочитать релевантный файл и зафиксировать причину. Machine boundary, scope и
форматы gate/evidence остаются обязательными. Политика уровней:
`.cursor/rules/shared/agent-autonomy.mdc`.

## Workflow router

По таблице router выбери текущую команду, роль и режим. Затем прочитай только
выбранную role/mode chain, её Gates и связанные `@`-ссылки.

Не загружай workflow или skills заранее и не выбирай другую роль или режим.
Пути и имена файлов определяются каноническими workflow, index и skills.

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

## Root classification & Testing

- Hub (dev-hub self-test) / **BACK**: Python tests — `bin/pytest …` (300s встроен) или `timeout -k 10s 300s .venv/bin/pytest …`.
- **FRONT** (IMPLEMENT/TASK/QA): Vitest + Playwright (`timeout -k 10s 300s npm --prefix frontend exec vitest|playwright …`). **FORBIDDEN:** `bin/pytest` / backend pytest как FRONT suite.
- Managed projects: верификация через stack profile `capability_checks` и typed execution evidence; без generic fallback к raw pytest. Role surface сохраняется (front checks ≠ backend suite).
