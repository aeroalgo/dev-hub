# Установка и подключение продукта к dev-hub

Краткий runbook. Полный контекст: корневой [`README.md`](../README.md).  
Детали layout harness: [`harness/README.md`](../harness/README.md).

## 1. Установить хаб (один раз на машину)

```bash
git clone <url-dev-hub> ~/PyProject/dev-hub
cd ~/PyProject/dev-hub

python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt

cp .env.example .env
# при необходимости: EPIC_RUNTIME=claude|codex, LOOP_MODEL*, LOOP_BOARD_*, Bitrix/Plane keys

bin/pytest -q --tb=line   # опционально: self-test хаба
```

**Нужно:** Python 3.12+, git, jq; для loop — Claude CLI и/или Codex CLI (≥ 0.152).

Для Codex после clone: `bin/runtime-sync` (hooks/materialize `.codex` в хабе).  
Пилот: [`runbooks/codex-loop-pilot.md`](runbooks/codex-loop-pilot.md).

## 2. Подключить продукт

```bash
cd ~/PyProject/my-product

cp ~/PyProject/dev-hub/make/Makefile.product.example ./Makefile
# опционально (targets / workflow_pack):
cp ~/PyProject/dev-hub/harness/templates/dev-hub.project.yaml ./dev-hub.project.yaml

make hub-link
# = DEV_HUB/.../bin/hub-link --with-skills  (режим alongside)

mkdir -p memory-bank
cursor .
# Developer → Reload Window
```

Если хаб **не** сосед (`../dev-hub`):

```bash
echo '/abs/path/to/dev-hub' > .dev-hub
# или: DEV_HUB=/abs/path/to/dev-hub make hub-link
```

**Открывать только папку продукта** (не multi-root «продукт + hub») — два `memory-bank/` путают агентов.

## 3. Что делает `make hub-link` (alongside)

| Действие | Результат |
|----------|-----------|
| Symlink `harness/` | → `$DEV_HUB/harness` |
| Пишет `.dev-hub` | одна строка — путь к хабу (не YAML, не каталог) |
| Router stub | `.cursor/rules.d/dev-hub-harness-router.mdc` |
| Entrypoints | `AGENTS.md` / `CLAUDE.md` → hub; свой текст → aside `AGENTS.<slug>.md` / `CLAUDE.<slug>.md` + overlays (`AGENTS.override.md`, `.cursor/rules.d/<slug>.mdc`) |
| Consumer layout | `.cursor/rules|templates|hooks…`, `.claude/{agents,commands,…}`, `.codex` → harness/hub |
| `--with-skills` | `.agents/skills` → `harness/skills` (`make hub-link` всегда передаёт) |
| `.gitignore` | upsert блока `# >>> dev-hub managed-project ignore` из `harness/templates/managed-project.gitignore` |
| Board kit (если нет) | `.loop/board-*.yaml` (+ `.example`), `scripts/board-sync.sh`, `memory-bank/product/board-publish.md` |

Fail-closed: существующий **обычный** каталог (`.cursor/rules`, `.agents/skills`, …) → ERROR; symlink → refresh.  
Свой `AGENTS.md`/`CLAUDE.md` **не** затирается — уходит в aside + overlay.

Режим **`full`** (`bin/hub-link --mode full`) — полная реплика shell хаба (dogfood / CI). Обычным продуктам не нужен.

Снять:

```bash
make hub-unlink
# или: bin/hub-unlink [--mode alongside|full]
```

## 4. Проверка

```bash
make hub-info
ls -la .dev-hub harness .cursor/rules AGENTS.md CLAUDE.md .agents/skills
# managed ignore + board seed:
grep -n 'dev-hub managed-project' .gitignore
ls -la .loop scripts/board-sync.sh memory-bank/product/board-publish.md

python3 "$(sed -n '1p' .dev-hub)/bin/loop.py" doctor --project "$PWD" --json
```

В Cursor видны rules/skills; команды вроде `APP VAN`, `BACK PLAN`, `DEVOPS` распознаются роутером.

## 5. Первый workflow и loop

Канон для смешанного vertical slice — **`APP …`** (`memory-bank/app/`).  
Поверхностные роли `BACK` / `FRONT` — когда работа только backend или только UI.  
`INTEG` как отдельная роль **удалена** (wire внутри APP/FRONT).

```bash
# из продукта, после PLAN/DECOMPOSE
make loop ARGS="codex <epic_id> <model> [low|medium|high|xhigh]"

# или напрямую
python3 "$DEV_HUB/bin/loop.py" run \
  --project "$PWD" \
  --epic <epic_id> \
  --runtime codex \
  --model <model> \
  --role app
```

Канон CLI: [`loop/README.md`](../loop/README.md).  
Deploy-check (если в хабе есть `projects/<basename>/deploy.json`):

```bash
"$DEV_HUB/bin/devops-deploy" --project "$PWD" check --json
```

## 6. Обновление хаба

```bash
cd ~/PyProject/dev-hub
git pull
source .venv/bin/activate
pip install -r requirements-dev.txt
# Codex: bin/runtime-sync

cd ~/PyProject/my-product
make hub-link          # обновить symlinks, router stub, managed .gitignore
# Reload Window в Cursor
```

`product.mk` подтягивается через `include` — копировать его в продукт не нужно.

## 7. Частые сбои

| Симптом | Действие |
|---------|----------|
| `DEV_HUB not found` | `.dev-hub` или `DEV_HUB=` или соседний `../dev-hub` |
| `exists and is not a symlink` (`.cursor/rules`, skills, …) | убрать/переименовать локальный конфликт каталога, повторить link |
| был свой `AGENTS.md` / `CLAUDE.md` | `hub-link` переносит в `AGENTS.<slug>.md` / `CLAUDE.<slug>.md` и пишет overlay (не затирает) |
| rules не видны в Cursor | `make hub-link` + Reload Window; не multi-root с хабом |
| `model_required` у loop | задать `--model` или `LOOP_MODEL*` в `.env` хаба |
| два `memory-bank/` | открыта только папка продукта |
| `DEVOPS` / board sync «не видит» скрипты | повторный `make hub-link` (seed только если файлов ещё нет) |

## 8. Board / Bitrix|Plane (после hub-link)

`make hub-link` один раз кладёт в продукт (если файлов ещё нет):

| Путь | Назначение | В git продукта |
|------|------------|----------------|
| `.loop/board-projection.yaml.example` | шаблон фаз → колонки | да |
| `.loop/board-projection.yaml` | рабочая копия | **нет** (managed ignore) |
| `.loop/board-actors.yaml` (+ `.example`) | постановщик/исполнитель по эпику | да |
| `scripts/board-sync.sh` | sync с учётом актёров | да |
| `memory-bank/product/board-publish.md` | правило «после PLAN → доска» | да |

Дальше:

```bash
# в .env хаба (или локально): LOOP_BOARD_* / BITRIX_* / PLANE_* из .env.example
# отредактировать .loop/board-actors.yaml (epics → актёры)
./scripts/board-sync.sh --all
# или: ./scripts/board-sync.sh <full-epic-id>
```

Rules (через symlink harness): `workflow-board-sync.mdc`, `workflow-board-after-plan.mdc`, `workflow-board-docs.mdc`.

## Конфиг, который можно коммитить в продукт

- `Makefile` (тонкий wrapper)
- `.dev-hub` (путь к tooling)
- `dev-hub.project.yaml` (targets / workflow_pack)
- `.gitignore` (в т.ч. managed-блок)
- `.loop/board-actors.yaml` (+ examples), `scripts/board-sync.sh`, `memory-bank/product/board-publish.md`
- `AGENTS.<slug>.md` / `CLAUDE.<slug>.md`, `AGENTS.override.md`, `.cursor/rules.d/<slug>.mdc` (product overlay)

**Не коммитить:** `.env` / secrets, `.deploy.env` с секретами, `.loop/board-projection.yaml` (local), `memory-bank/activeContext.md` (генерирует loop), `runtime/`.
