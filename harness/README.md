# Harness

`harness/` is the canonical Source of Truth (SoT) for agents, instructions, skills, commands, and rules.

- `harness/` contains the behavior and business logic of execution rules.
- `.claude/` in dev-hub acts as a thin symlink shell referencing `harness/` (`harness/agents/`, `harness/claude/commands/`, `harness/claude/skills/`, `harness/claude/rules/`).
- `.agents/skills` in dev-hub is a thin symlink shell referencing `harness/skills/`.
- `harness/cursor/rules/` is the canonical Source of Truth for cursor rules; `@.cursor/rules` references remain functional via symlinks.

## Target Layout

| Component | Source of Truth (SoT) | Shell / Consumer symlink (dev-hub & product) |
|---|---|---|
| Shared Instructions | `harness/instructions/` | Runtime adapters consume shared policy; Claude overlay lives in `harness/claude/instructions/` |
| Claude Commands | `harness/claude/commands/` | `.claude/commands` -> `harness/claude/commands` |
| Claude Skills | `harness/claude/skills/` | `.claude/skills` -> `harness/claude/skills` |
| Claude Rules | `harness/claude/rules/` | `.claude/rules` -> `harness/claude/rules` |
| Agent Skills | `harness/skills/` | `.agents/skills` -> `harness/skills` |
| Claude Agents | `harness/agents/` | `.claude/agents` -> `harness/agents` |
| Cursor Rules | `harness/cursor/rules/` | `.cursor/rules` -> `harness/cursor/rules` |
| Cursor Templates | `harness/cursor/templates/` | `.cursor/templates` -> `harness/cursor/templates` |

## Install Modes

`bin/hub-link` provides two installation modes for integrating harness tooling into target repositories: `alongside` (default) and `full`.

### 1. Alongside Mode (`--mode alongside`, default)

Non-destructive integration designed for external product repositories. It layers the dev-hub harness alongside existing repository configuration without replacing product files.

```bash
# From dev-hub
./bin/hub-link [/path/to/product]
./bin/hub-link --mode alongside [/path/to/product]

# Unlink / uninstall
./bin/hub-unlink [/path/to/product]
./bin/hub-unlink --mode alongside [/path/to/product]
```

#### What alongside mode does:
- Symlinks `harness/` → `$DEV_HUB/harness`
- Writes relative path to `$DEV_HUB` in `.dev-hub` (one-line pointer, never YAML/config directory)
- Copies router stub to `.cursor/rules.d/dev-hub-harness-router.mdc` (installer-owned refresh only)
- Symlinks `AGENTS.md` / `CLAUDE.md` → `$DEV_HUB/…`; `CLAUDE.harness.md` → harness overlay
- If product already has **regular** `AGENTS.md` / `CLAUDE.md`: move aside to
  `AGENTS.<slug>.md` / `CLAUDE.<slug>.md` (slug = имя папки продукта), затем:
  - пишет `AGENTS.override.md` (только если ещё нет) — Codex читает продукт вместо hub
  - пишет `.cursor/rules.d/<slug>.mdc` (только если ещё нет) — Cursor alwaysApply → продукт
  - пишет `CLAUDE.<slug>.md` (только если ещё нет) — короткий указатель на продукт
  Содержимое продукта **не удаляется** и существующие overlay-файлы **не перезаписываются**.
- Mirrors consumer layout (fail-closed if destination exists as regular file/dir):
  - `.cursor/rules` → `harness/cursor/rules`
  - `.cursor/templates`, `.cursor/hooks`, `.cursor/hooks-artifacts`, `.cursor/schemas`
  - `.claude/{agents,commands,instructions,rules,skills}` → harness / hub shells
  - `.codex` → `$DEV_HUB/.codex` (если каталог есть)
- Optional `--with-skills`: `.agents/skills` → `harness/skills` (`make hub-link` передаёт этот флаг)
- Upsert managed `.gitignore` block from `harness/templates/managed-project.gitignore` (markers `# >>>/# <<< dev-hub managed-project ignore`)
- Seeds Bitrix/Plane board kit **once if missing** from `harness/templates/board/`:
  - `.loop/board-projection.yaml` (+ `.example`) — рабочая копия в managed ignore
  - `.loop/board-actors.yaml` (+ `.example`) — per-epic creator/assignee (tracked)
  - `scripts/board-sync.sh`
  - `memory-bank/product/board-publish.md`
  - Rules (via symlink): `shared/workflow-board-sync.mdc`, `shared/workflow-board-after-plan.mdc`

Project targets / workflow pack — только корневой `dev-hub.project.yaml` (`dev-hub-project/v1`). Старые `project.yaml` / `.dev-hub/project.yaml` не читаются. Шаблон: `harness/templates/dev-hub.project.yaml`.
Шаблоны product overlay: `harness/templates/product-overlay/`.

#### Fail-closed:
- Existing **regular** `.cursor/rules` / `.agents/skills` / прочие shell-пути → ERROR (не затираем чужие деревья)
- Existing **regular** `AGENTS.md` / `CLAUDE.md` → **aside** в `*.<slug>.md`, не ERROR
- Existing **symlink** → refresh (`ln -sfn`)
- Не трогает `.claude/settings.json` permissions в alongside (в отличие от `--mode full`)
- Не трогает `Makefile`, скрипты и прочие команды продукта

> **Note:** Never run `alongside` against dev-hub root. In hub, harness is dogfooded natively.

Operator install guide: [`docs/install.md`](../docs/install.md).

---

### 2. Full Mode (`--mode full`)

Full replacement mode used for dev-hub dogfooding and complete environment replication. Requires explicit `--mode=full`.

```bash
# Link full environment
./bin/hub-link --mode full [/path/to/product]

# Unlink full environment
./bin/hub-unlink --mode full [/path/to/product]
```

#### What full mode does:
- Symlinks `.cursor/rules`, `.cursor/templates`, `.agents`, `CLAUDE.md`, and `harness/` directly to dev-hub
- Symlinks all active `.claude/` subdirectories (`agents`, `skills`, `commands`, `instructions`, `rules`) and the Claude `settings.json`; loop settings stay in the hub root `.env`.
- Sets up `.claude/runtime` and `.claude/worktrees`
- Replaces configuration with hub-managed symlinks

#### Regression & Testing Note:
- CI and test suites testing full integration fixture layouts must pass `--mode=full` explicitly.
