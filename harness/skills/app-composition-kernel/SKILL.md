---
name: app-composition-kernel
description: >-
  Structure backend apps by surfaces with a single composition root, one
  infrastructure owner per resource (DB pool, HTTP clients, queues, workers),
  language-agnostic for web and non-web (CLI, batch, backtest, trading bots,
  optimizers). Covers FastAPI lifespan/Depends as web example, lean persistence,
  schema vs model placement, typed settings, health/readiness, idempotency,
  migrations, clock/uuid ports, jobs/integrations, fail-closed wiring. Use when
  designing or refactoring FastAPI/ASGI, Rust/Go/Python CLI or workers, folders,
  DI, schemas vs models, database sessions, queues, background jobs, exchange
  or LLM adapters, trading/backtest engines, or when the user mentions
  composition root, surfaces, infrastructure ownership, outbox, idempotent
  consumer, layered API, non-web app, or "не размазывать подключения".
  Complements clean-ddd-hexagonal and web-rbac-visibility; does not replace
  domain modeling, platform system design, or RBAC policy details.
---

# App Composition Kernel

Законы skill’а **language- и stack-agnostic**. FastAPI — удобный **пример web-поверхности**, не требование.

Этот skill фиксирует **как собрать приложение и жить с infra**, а не какой фреймворк выбрать.

**Дефолт для web:** FastAPI + Pydantic + lifespan + `Depends` + middleware.  
**Дефолт для non-web (CLI / batch / bot / backtest):** `main`/`cli`/`worker` + тот же composition root + ports.  
**Не цель:** свой ASGI «ради скорости», AI-framework, толстый ORM «на будущее», CQRS/саги без боли, копипаст `api/v1` в trading-бот.

Связанные skills (не дублировать сюда):

- границы домена → `clean-ddd-hexagonal` / `architecture-patterns`
- Authn → RBAC → Visibility → Object → `web-rbac-visibility` (в основном web; для CLI — свои credentials/ports)

---

## Outside vs inside

| Снаружи (platform / system design) | Внутри (этот skill) |
|------------------------------------|---------------------|
| Сколько сервисов, сеть, HA, multi-AZ | Кто owner ресурса в коде |
| Kafka vs Redis vs cloud queue | Где port, адаптер, retry, ack |
| Capacity / SLO платформы | Таймауты, идемпотентность, outbox в приложении |

Внешний дизайн **не** отменяет один composition root и явные порты.

---

## When to use / skip

| Use | Skip |
|-----|------|
| Новый backend / модуль API | Одноразовый скрипт |
| CLI / batch / backtest / trading bot / optimizer | Чистый CRUD без роста |
| Рефактор «engine в каждом файле» / god object | Спор FastAPI vs uvicorn |
| DB / queue / jobs / integrations wiring | Полный DDD/CQRS дизайн (другой skill) |
| Раскладка папок / поверхностей | Выбор брокера на уровне платформы |
| Анти-наворот слоёв и портов | |

---

## Surfaces (поверхности)

Поверхность = **вход в систему** с одним протоколом. Код поверхностей тонкий.

| Surface | Живёт в | Делает | Не делает |
|---------|---------|--------|-----------|
| HTTP API | `api/` или `presentation/` | parse → call use case → map errors | бизнес-правила, SQL |
| Worker / consumer | `workers/` | взять message/job → use case | свой пул БД / свой container |
| Cron / scheduler | `workers/` или `cli/` | trigger use case | бизнес-логика в cron-обёртке |
| CLI | `cli/` / `main` / `bin/` | args/env → use case | копипаста сервисов |
| Batch / backtest / optimize | `cli/` или `workers/` | job spec → use case → report/artifacts | свой pool «для прогона» |
| LLM / extraction / exchange adapter | `infrastructure/` | реализовать port | правила домена |

Один use case — с нескольких поверхностей. Поверхности **не** вызывают друг друга.

---

## Non-web apps (CLI / batch / bots / engines)

Для приложений вроде trading robots, backtest, genetic optimize, data pipelines — **те же законы**, другой набор поверхностей.

### Что обязательно (как в web)

1. Один composition root (`main` / `di` / `composition::build`).
2. Один owner на pool/client (Postgres, ClickHouse, Redis, exchange HTTP…).
3. Domain/application без драйверов БД и SDK биржи.
4. Длинный прогон = job с контрактом + terminal state (не «всё в одном 2k-LOC executor»).
5. Typed settings; Clock/Uuid ports там, где нужна детерминированность (бэктест!).
6. Fail-closed на обязательном infra.

### Что не копировать с web-layout

| Web (пример) | Non-web аналог |
|--------------|----------------|
| `api/schemas` | CLI args / job JSON schema / strategy config schema |
| FastAPI `Depends` | constructor injection / DI container / явная передача в `run(cmd)` |
| middleware + principal | credentials/port в composition (если нужна auth к API биржи) |
| `/health` `/ready` | process probe / sidecar / «ping deps» в CLI `doctor` (по необходимости) |
| Idempotency-Key HTTP | idempotency key job’а / unique run_id прогона |
| `api/v1/endpoints` | **не создавать** ради симметрии |

### Target layout (non-web lean)

Имена модулей могут быть доменными (`backtest/`, `optimization/`) как **вертикальные слайсы**, но роли внутри те же:

```text
composition/          # build: settings, pools, adapters, use cases
cli/ или bin/main     # поверхность: parse args → use case
application/          # RunBacktest, EvolvePopulation, …
domain/               # strategy, condition, position, risk (pure)
infrastructure/
  db/ cache/ broker/  # ONE owner each
  exchange/           # ACL к внешней бирже
  persistence/
migrations/
```

**FORBIDDEN:** второй pool «для бэктеста»; exchange SDK внутри domain strategy; god-object `executor.rs` = backtest + positions + indicators + I/O без разреза по use case/ports.

God objects резать по **capability** (как в skill anti-overengineering), не по «ещё одна папка ради DDD».

---

## Гранулярность модулей

- Разделяй крупные реализации по предметным возможностям и самостоятельным обязанностям. Держи связанные правила, данные и проверки рядом с их владельцем.
- Проверяй содержимое и связность конечных модулей, а не только структуру каталогов: каждая часть должна быть понятна и изменяться в рамках своей обязанности.
- Размер файла — сигнал к проверке декомпозиции, не самостоятельная цель. Ориентир: 300–500 строк; свыше 500 — проверь границы, свыше 1000 — явно разбери возможность разделения или зафиксируй причину исключения. Учитывай язык, сгенерированный код и особенности проекта.
- Каталоги и реестры собирают определения возможностей; реализации и их метаданные размещай рядом, если это улучшает связность. Общий код выделяй только при реальном переиспользовании и ясном владельце.
- Не дроби связную логику только ради лимита строк; не создавай дополнительные слои, абстракции и универсальные модули без необходимости.
- При структурном рефакторинге сохраняй публичные контракты и поведение; проверяй их существующими тестами и, где важно, сравнением результатов до и после изменений.

---

## Target layout (web / FastAPI-lean)

```text
app/
  main.py                 # entry + create_app only
  composition/            # Composition Root (единственная сборка графа)
    container.py          # build settings, pools, adapters, use cases
    lifespan.py           # startup/shutdown
    settings.py           # typed Settings (единственная загрузка env)
  api/                    # HTTP surface
    deps.py               # FastAPI Depends adapters → container
    middleware.py
    health.py             # /health /ready — без тяжёлой domain-логики
    schemas/              # HTTP request/response schemas
    v1/
      router.py
      endpoints/
  workers/                # queue/cron surface (same container)
  application/            # use cases / orchestration
    ports.py              # Protocols (Store, Clock, Uuid, Llm, JobEnqueue, UoW…)
    dto/                  # application commands/queries (если ≠ HTTP schema)
    services/             # or usecases/
  domain/                 # entities, VOs, domain errors (no FastAPI/SQL)
  infrastructure/
    db/                   # ONE pool/session factory
    queue/                # ONE broker client / publisher
    auth/                 # JWT/session adapters
    llm/                  # provider adapters
    http/                 # shared HTTP client(s) if needed
    persistence/          # ORM/row models + repositories / SQL gateways
    integrations/         # third-party ACL adapters (+ external DTOs)
    clock.py              # Clock / Uuid adapters (system time, uuid4)
  migrations/             # единственный DDL SoT (Alembic/etc.)
```

Имена папок можно сдвинуть под репо, **роли — нет**.

Вертикальные фичи (`modules/review/…`) допустимы, если те же роли и **общий** composition root / DB / queue owner снаружи.

---

## Schemas & models (HARD)

Не один `models.py` на всё. Разные артефакты — разные папки.

| Артефакт | Где | Роль |
|----------|-----|------|
| **HTTP schema** | `api/schemas/` | request/response транспорта (OpenAPI) |
| **Application DTO / Cmd / Query** | `application/dto/` или рядом с use case | вход/выход use case без HTTP |
| **Domain model** | `domain/` | entity / VO / domain error |
| **Persistence model** | `infrastructure/persistence/` | table / row / ORM mapping |
| **Integration DTO** | `infrastructure/integrations/…` | сырой ответ внешнего API/LLM |

Поток:

```text
HTTP schema → application DTO/use case → domain
                    ↓
            persistence model (только infra)
```

**FORBIDDEN:** ORM/SQL model в `domain/`; отдача persistence entity из роута; смешение User ORM = User domain = User response в одном классе.

Простой CRUD: HTTP schema может ≈ application input (тонкий map), но **persistence model** всё равно отдельно.

---

## Typed settings (HARD)

1. Один typed `Settings` (Pydantic Settings / аналог) загружается в composition.
2. `os.getenv` / чтение env **только** внутри загрузчика settings — не по use cases/adapters вразнобой.
3. В код передаётся `settings` / узкие срезы (`settings.db`, `settings.llm`), не сырые строки окружения.
4. Обязательные поля без default → fail на старте.

---

## Health / readiness

| Endpoint | Проверяет | Не делает |
|----------|-----------|-----------|
| `/health` (liveness) | процесс жив | DB/queue/LLM |
| `/ready` (readiness) | критичные зависимости (DB ping, …) | бизнес use cases, тяжёлый scan |

Держать в `api/health.py` (или аналог), **вне** versioned business routers. Readiness — лёгкие ping’и owner’ов infra, не domain orchestration.

---

## Idempotency-Key (мутации)

На мутирующих HTTP API, где клиент может retry:

1. Принимать `Idempotency-Key` (header) или эквивалент в контракте.
2. Один и тот же key + тот же эффект → тот же результат, без дубля side effects.
3. Хранить key в DB/store с TTL или unique constraint; связать с job/consumer idempotency при async.
4. Без ключа на опасных операциях — либо reject, либо явно задокументированный non-idempotent risk.

---

## Migration ownership (HARD)

1. DDL только через `migrations/` (Alembic или принятый в репо инструмент).
2. **FORBIDDEN:** `CREATE`/`ALTER` из runtime-кода, «подправим таблицу в gateway», dual schema sync.
3. Application start может **проверять** revision, но не мигрировать молча в prod без явного runbook/команды (политика репо).

---

## Clock / UUID ports

Для детерминированных тестов и контроля времени:

| Port | Application/Domain | Adapter (infra) |
|------|--------------------|-----------------|
| `Clock` | `now()` | system UTC |
| `UuidGen` | `new_id()` | uuid4 / ulid |

Use cases, которым нужны «сейчас» или id, получают port из composition — не зовут `datetime.now()` / `uuid.uuid4()` напрямую в доменной логике, которую тестируете. Тесты подставляют fixed clock / sequential ids.

---

## Composition root (HARD)

1. **Одна** функция/модуль собирает объектный граф: settings → infra adapters → use cases.
2. `lifespan`: open pool/clients на старте, close на стопе. Fail-closed: нет обязательного ресурса → **не стартуем**.
3. Роуты, workers и use cases **не** создают `Engine`, pool, `httpx.AsyncClient`, LLM/broker client.
4. Worker process использует **тот же** `build_container` (или shared factory), не параллельный граф.
5. Тесты: отдельный bootstrap с fake adapters; prod bootstrap не импортировать из domain.

```text
main/worker → composition.build() → app.state / runtime
                      ↓
     api.deps / worker bootstrap только достают собранное
```

**FORBIDDEN:** `create_engine` / `asyncpg.create_pool` / `httpx.AsyncClient()` / broker connect в endpoint, job handler, repository default, или на уровне модуля в нескольких файлах.

---

## Infrastructure ownership (HARD)

| Ресурс | Owner (один) | Потребители |
|--------|--------------|-------------|
| DB pool / session factory | `infrastructure/db` | repos через port / Depends |
| Queue / broker client | `infrastructure/queue` | publishers/consumers via port |
| HTTP client к внешним API | `infrastructure/http` или per-vendor adapter | use cases via port |
| LLM provider | `infrastructure/llm` | extraction via port |
| Auth principal | middleware + `deps.get_principal` | use cases / policies |
| Object store (S3…) | `infrastructure/integrations` | via port |

Правило: **кто создал — тот закрыл** (lifespan / worker shutdown).  
Сессия БД: scope на request или на use case (Unit of Work), не «открыл в хелпере и забыл».

---

## Database playbook

1. Один pool на процесс; session/UoW на use case.
2. **Write** через gateway/repository; **read** может быть отдельным SQL (без обязательного CQRS).
3. Миграции — единственный DDL-путь; runtime DDL запрещён.
4. Транзакции короткие; HTTP/LLM/очередь из открытой транзакции — **нет** (локальная запись outbox — исключение).
5. Идемпотентность записей там, где возможен retry (unique / idempotency key).
6. Fail-closed: нет `DATABASE_URL` → не стартуем.
7. Domain/application не импортируют SQL/ORM модели.

### Persistence lean

- Драйвер (asyncpg/psycopg) + явный SQL **или** тонкий query builder **за** repository.
- SQLAlchemy ORM — только если уже канон проекта; не тащить «на будущее».

---

## Queues / Jobs / Workers

1. Worker = поверхность; **тот же** container; **не** второй DB pool «для воркера».
2. Message/job = версионируемый контракт (schema), не свободный `dict`.
3. At-least-once → handler **идемпотентен**; ack/delete после успешного commit бизнес-эффекта.
4. Долгие операции (LLM, тяжёлый scan) → enqueue + status API; HTTP не блокируется без явного async-контракта.
5. Retry с лимитом + jitter; poison → DLQ или явный failed state, не вечный цикл.
6. Cron только триггерит use case; логики в scheduler-обёртке нет.
7. Publisher — port (`JobEnqueue` / `EventPublisher`); SDK брокера только в infrastructure.

---

## Integrations (HTTP / gRPC / S3 / LLM / …)

1. Один клиент на зависимость в container; timeouts/limits задаются при сборке.
2. Anti-corruption: внешняя DTO → внутренняя модель **в адаптере**.
3. Retry только на transient (+ 429 по политике); на прочие 4xx — нет.
4. Timeout обязателен; ошибка явная (fail-closed), не `None` / пустой успех.
5. Секреты только из settings; не в репо и не в логах.
6. LLM = обычный integration-port, не особый слой внутри domain.
7. Не вызывать внешнюю интеграцию внутри открытой DB-транзакции (кроме записи локального outbox).

---

## Cross-cutting (не в domain)

| Concern | Где |
|---------|-----|
| request / correlation id | middleware → context |
| logging / tracing | границы use case + adapters |
| metrics (latency, queue lag, pool) | adapters / workers |
| authn principal | middleware / deps |
| authorization policy | application (+ `web-rbac-visibility`) |
| feature flags | settings / port, не `if` в entity |

---

## Consistency patterns (тянуть только по боли)

| Паттерн | Когда | Когда не надо |
|---------|-------|----------------|
| Outbox | нужен reliable publish после commit | один процесс, достаточно синхронного вызова |
| Inbox / dedup key | at-least-once consumers | реально exactly-once и контракт это гарантирует |
| Saga / process manager | много шагов + компенсации | один aggregate, одна БД |
| Cache | read-heavy + явная инвалидация | «положили Redis потому что модно» |

---

## Anti-overengineering (HARD)

- Port = **capability** (`DocumentStore`, `JobEnqueue`), не интерфейс на каждый метод «на будущее».
- Одна реализация и не мокаете в тестах → можно concrete без Protocol.
- Не тащить CQRS / Event Sourcing / саги в простой CRUD.
- Слои = dependency rule, не «по папке на каждый класс».
- Вертикальный slice ок; **запрещён** скрытый второй composition в модуле со своим engine/broker.
- Не плодить abstract factory над одной кнопкой.

---

## Web wiring (FastAPI example)

Для non-web см. §Non-web — те же роли, другие хуки.

| Механизм | Роль | Non-web аналог |
|----------|------|----------------|
| `lifespan` | ресурсы процесса | `main` startup/shutdown |
| `Depends` | request-scope wiring | ctor inject / `AppContainer` fields |
| middleware | request-id, auth parse | tracing context в CLI/worker bootstrap |
| routers | только HTTP mapping | CLI command / job handler (тонкий) |
| exception handlers | map → HTTP | map → exit code / job failed state |

```text
principal = Depends(get_principal)
usecase = Depends(get_x_usecase)
→ result = await usecase(...)
→ return schema
```

Auth (web): слот под `web-rbac-visibility`. Здесь только **куда вешать**, не матрица ролей.

---

## Perf на краях (не вместо композиции)

- JSON: orjson / msgspec на encode/decode — ок.
- Не блокировать event loop тяжёлым sync без threadpool.
- Не оптимизировать «убрать FastAPI» без профиля: для LLM/DB/queue I/O фреймворк — шум.

---

## Decision tree: куда класть код

```text
Есть I/O к внешнему миру?
  нет + правило бизнеса → domain/
  да + оркестрация шагов → application/
  да + драйвер/SDK/SQL/broker → infrastructure/
HTTP/CLI/worker вход? → соответствующая surface (тонкая)
Сборка зависимостей? → composition/ только
```

---

## AC− (агент / ревью)

1. Нет второго владельца DB pool / HTTP client / LLM client / broker client.
2. Domain без `fastapi`, `sqlalchemy`, `httpx`, SDK брокеров и провайдеров.
3. Нет dual path «новый адаптер + старый вызов в обход» на одной границе.
4. Misconfig обязательного infra → явный fail на старте (или на первом Depends), не silent None.
5. Auth не размазан copy-paste по endpoints без общего `get_principal`.
6. Use case тестируется с fake ports без поднятия uvicorn / брокера.
7. Нет внешнего I/O из открытой DB-транзакции (кроме локального outbox write).
8. Job/consumer идемпотентен; retry ограничен; poison не крутится вечно.
9. Контракт job/event версионируется; ломающий change = новая версия, не тихий drift.
10. Нет fire-and-forget без владельца ошибки (кто ретраит / кто алертит / какой terminal state).
11. Нет единого «models.py»: HTTP schema ≠ domain ≠ persistence.
12. Нет `os.getenv` вне typed Settings loader.
13. DDL не из runtime; только `migrations/`.
14. `/health` без тяжёлой domain-логики; readiness ≠ liveness без причины.

---

## Quick checklist перед merge

- [ ] Поверхности тонкие; use case переиспользуем (HTTP и worker)
- [ ] Composition root один; lifespan/shutdown закрывает ресурсы
- [ ] Один pool / один broker client на процесс
- [ ] Schemas/DTO/domain/persistence разведены
- [ ] Settings typed, один loader
- [ ] Repositories/adapters только в infrastructure
- [ ] Depends/ports не протекают в domain
- [ ] Мутации с клиентским retry — Idempotency-Key (или явный отказ)
- [ ] Длинные задачи — async job + статус, не «вечный» HTTP
- [ ] Интеграции: timeout, ACL mapping, явные ошибки
- [ ] Clock/Uuid через ports там, где нужна детерминированность тестов
- [ ] Нет лишних CQRS/saga/cache без боли
- [ ] Крупные реализации проверены на предметную декомпозицию; исключения обоснованы
- [ ] Ошибки домена мапятся централизованно

Детали, скелеты, smell→fix: [reference.md](reference.md).
