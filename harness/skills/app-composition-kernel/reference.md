# App Composition Kernel — reference

Читать только когда нужны конкретные скелеты. Канон правил — в `SKILL.md`.

## Minimal composition (идея)

```python
# composition/container.py
from dataclasses import dataclass

@dataclass(frozen=True)
class AppContainer:
    settings: object
    db: object
    jobs: object
    create_document: object

def build_container(settings) -> AppContainer:
    db = build_db(settings.database_url)  # ONE pool
    jobs = build_job_publisher(settings.broker_url)  # ONE broker client
    docs = DocumentGateway(db)
    return AppContainer(
        settings=settings,
        db=db,
        jobs=jobs,
        create_document=CreateDocument(docs, jobs),
    )
```

```python
# composition/lifespan.py
from contextlib import asynccontextmanager

@asynccontextmanager
async def lifespan(app):
    container = build_container(load_settings())
    app.state.container = container
    await container.db.open()
    await container.jobs.open()
    try:
        yield
    finally:
        await container.jobs.close()
        await container.db.close()
```

```python
# api/deps.py
from fastapi import Request

def get_container(request: Request):
    return request.app.state.container

def get_create_document(request: Request):
    return get_container(request).create_document
```

Worker использует тот же `build_container`, не создаёт pool заново.

## Schemas vs models (пример путей)

```text
api/schemas/document.py
  DocumentCreateRequest   # HTTP in
  DocumentResponse        # HTTP out

application/dto/document.py
  CreateDocumentCmd       # если нужен отдельный app-контракт

domain/document.py
  Document                # entity / VO

infrastructure/persistence/documents.py
  DocumentRow / table map + DocumentGateway
```

Роут: `Request schema` → `Cmd`/`use case` → `Document` → gateway пишет `Row` → `Response schema`.

## Port vs adapter

```python
# application/ports.py
from typing import Protocol
from datetime import datetime
from uuid import UUID

class DocumentStore(Protocol):
    async def save(self, doc_id: str, payload: dict) -> None: ...

class JobEnqueue(Protocol):
    async def enqueue(self, name: str, payload: dict, *, idempotency_key: str) -> None: ...

class Clock(Protocol):
    def now(self) -> datetime: ...

class UuidGen(Protocol):
    def new_id(self) -> UUID: ...
```

```python
# infrastructure/persistence/documents.py
class DocumentGateway:
    def __init__(self, db):
        self._db = db

    async def save(self, doc_id: str, payload: dict) -> None:
        await self._db.execute(
            "insert into documents (id, payload) values ($1, $2::jsonb)",
            doc_id,
            payload,
        )
```

## Job handler (идемпотентность)

```text
receive message
→ parse/validate contract (versioned schema)
→ begin UoW
→ if already processed(idempotency_key): commit/ack; return
→ run use case
→ mark processed(idempotency_key)
→ commit
→ ack
on retryable error → nack/retry with limit
on poison → DLQ or failed state + alert
```

## Outbox (когда нужен)

```text
в одной DB-транзакции:
  1) бизнес-запись
  2) insert into outbox (payload, created_at)
после commit:
  publisher читает outbox → broker → mark sent
```

Не вызывать внешний HTTP/LLM внутри той же транзакции «вместо outbox».

## Smell → fix

| Smell | Fix |
|-------|-----|
| `engine = create_engine(...)` в 3 модулях | `infrastructure/db` + lifespan |
| Worker создаёт свой pool | тот же `build_container` |
| `AsyncClient()` внутри use case на каждый вызов | client в container |
| SQL / broker SDK в FastAPI endpoint | gateway + port |
| HTTP ждёт LLM 10 минут | enqueue job + status endpoint |
| Retry без лимита на consumer | max attempts + DLQ/failed |
| Внешний HTTP внутри `transaction:` | outbox или после commit |
| `if user.role == ...` в 20 роутах | deps + `web-rbac-visibility` |
| Protocol на каждый приватный метод | один capability-port |
| CQRS «потому что чисто» | отдельный read SQL без церемоний |
| Domain импортирует `UploadFile` | DTO на границе api |
| Один `models.py`: ORM = domain = response | развести schema / domain / persistence |
| `os.getenv` в service/adapter | typed Settings в composition |
| `/health` гоняет полный use case | liveness лёгкий; ready = ping infra |
| POST без Idempotency-Key при клиентских retry | header + store / unique |
| `CREATE TABLE` в gateway | только `migrations/` |
| `datetime.now()` в тестируемой domain-логике | Clock port |
| Тест use case поднимает TestClient/брокер | fake ports |
| Fire-and-forget task без статуса | job + terminal state + owner ошибки |
| Два формата одного event | версия контракта / новый тип |

## Vertical slice (допустимо, web)

```text
app/
  composition/
  api/v1/...
  workers/
  modules/
    review/
      application/
      domain/
      infrastructure/
    signing/
      application/
      domain/
      infrastructure/
```

`composition/` знает конкретные gateway classes (или модуль регистрирует factory в composition). Pool и broker — всё равно один на процесс.

## Non-web / trading-robot style (идея)

```text
composition/          # di::build — pools, exchange, use cases
bin/robots (main)     # CLI surface
application/
  run_backtest.rs
  evolve_population.rs
domain/
  strategy/ condition/ position/ risk/
infrastructure/
  data_access/        # postgres, clickhouse, redis — ONE owner each
  exchange/
backtest/             # vertical slice OK, but I/O only via ports
optimization/         # vertical slice OK
migrations/
```

Поверхность: `robots backtest --spec …` → `RunBacktest` → domain + gateways.  
Не: `api/schemas` ради галочки; не: connect к CH внутри `genetic.rs`.

## Что не смешивать с этим skill

| Тема | Куда |
|------|------|
| Aggregates, bounded contexts | clean-ddd-hexagonal |
| RBAC / visibility matrix | web-rbac-visibility |
| Generators FastAPI project | fastapi-templates (шаблон ≠ composition law) |
| Выбор Kafka/K8s/HA | platform / system design (снаружи) |
