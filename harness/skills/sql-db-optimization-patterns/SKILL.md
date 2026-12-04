---
name: sql-db-optimization-patterns
description: >-
  General Microsoft SQL Server / Azure SQL optimization patterns for APIs, jobs,
  reports, and sync. Use for set-based writes, read models, dirty inboxes,
  backfills, indexed views vs app facts, CDC catch-up, transactional outbox,
  consistency/lag SLO, concurrency, and diagnosing hangs with low SQL CPU.
---

# DB optimization patterns (MSSQL / Azure SQL)

Универсальные паттерны работы с БД. Стек: SQL Server / Azure SQL (и типичный app-слой на ORM/jobs). Советы «как в Postgres» без адаптации не применять.

---

## 0. Сначала классифицируй нагрузку

| Тип | Симптом | Типичное лечение |
|-----|---------|------------------|
| A. Chatty writer | N+1 ORM, один бизнес-факт = десятки round-trips | set-based batch SQL |
| B. Heavy reader | UI/API тяжело JOIN’ит OLTP на каждый request | read model / facts |
| C. Recompute storm | каждый event пересчитывает большой aggregate | dirty inbox + отложенный rebuild |
| D. Backfill wall | полный scan + длинная транзакция | batch + resume + короткий commit |
| E. Contention | lock waits, UI hangs при низком CPU | короче TRAN, меньше concurrency |
| F. Retry poison | ошибка схемы/SQL → бесконечный retry очереди | fail-closed: схема до включения consumer |
| G. Dual-write | БД закоммитили, событие в брокер потеряли (или наоборот) | transactional outbox |
| H. No app events | OLTP меняют без вашего message bus | CDC / rowversion catch-up |

---

## Pattern catalog

### P1 — Set-based write

Вместо цикла «прочитал строку → upsert в ORM» один SQL-пакет на набор ключей.

Как делают:
- на вход — список id (JSON/OPENJSON, TVP или temp-таблица);
- собирают рабочий набор во временные таблицы;
- пишут целевые таблицы одним `INSERT…SELECT` / `MERGE` / `DELETE`+`INSERT`;
- счётчики успеха берут из того же batch.

Запрещено: select/add на каждую дочернюю строку; оставлять старый ORM-путь рядом как fallback.

---

### P2 — Read model / fact table

UI и тяжёлые отчёты читают узкие заранее подготовленные таблицы фактов, а не живые OLTP-join’ы.

Как делают:
- отдельный write-путь наполняет fact/read model;
- API почти только фильтрует и агрегирует уже готовые факты;
- OLTP остаётся источником для sync, не hot path дашборда.

Запрещено: навсегда читать OLTP «пока факты пустые» без явного cutover.

---

### P3 — Dirty inbox + deferred rebuild

Событие не пересчитывает тяжёлый aggregate сразу. Оно пишет быстрый L1 (если нужен) и кладёт ключ в inbox «пересчитать».

Как делают:
- event: лёгкая запись + идемпотентная пометка dirty-ключа;
- отдельный timer/worker: забрать порцию ключей с блокировкой, пересобрать факты, очистить inbox;
- на тик — лимит размера порции и числа порций (не «выгребать inbox до нуля» под живым UI).

Запрещено: на каждый message полный пересчёт большого среза; включить consumer до создания таблицы inbox.

---

### P4 — Grain key

Единица инвалидации — бизнес-срез (partner + дата + измерения…), не «вся таблица» и не случайная строка UI.

Как делают:
- явный составной ключ grain;
- в SQL сравнение NULL-полей: равны, если оба NULL или значения совпали;
- если измерения сущности сменились — в dirty попадают и старый, и новый grain.

---

### P5 — Batch backfill + resume

Историческая заливка идёт пакетами с возможностью продолжить с места остановки.

Как делают:
- брать следующий batch кандидатов (`TOP` / keyset);
- пропускать уже залитое (`NOT EXISTS` в target или watermark);
- commit на каждый batch; пауза между batch на shared DB;
- ops-скрипты писать так, чтобы клиент SQL не ломал scope переменных (часто — temp-таблицы конфига вместо кучи `@vars`).

Запрещено: одна транзакция на весь период; параллельный тяжёлый backfill при высоком concurrency live-writer’ов.

---

### P6 — Short transactions

Exclusive-lock держат только на запись целевых строк, не на весь расчёт.

Как делают:
- тяжёлую подготовку (чтение OLTP → temp) выносят до короткого write-TRAN или держат вне длинного write;
- commit после message/batch;
- не оставлять открытый TRAN в интерактивном клиенте надолго.

---

### P7 — Writer / reader isolation

Readers не должны долго ждать writers.

Как делают:
- учитывать RCSI/snapshot на Azure SQL: чистый SELECT часто не блокируется X-lock’ом, но writer vs writer всё равно конфликтует;
- один активный consumer на очередь/таблицы фактов или низкий concurrency;
- не дублировать обработчики (два host’а на одну очередь и одну БД) без нужды.

Симптом «нагрузки на БД нет, всё висит»: смотреть waits/blocking, retry storm, отсутствие объекта → rollback, неверный endpoint UI.

---

### P8 — Concurrency throttle

Параллелизм ограничен стоимостью одного write, не желанием «быстрее разгрести очередь».

Как делают:
- начать с 1 (или очень малого) concurrent handler;
- после set-based и стабильных latency — осторожно поднять с замером UI;
- размер connection pool согласовать с concurrency.

Запрещено: раздувать concurrency на chatty ORM, чтобы «догнать backlog».

---

### P9 — Schema fail-closed

Consumer и job не включают, пока нет всех нужных таблиц/индексов.

Как делают:
- миграции fact/dirty/sync — до старта подписки;
- smoke на одном сообщении: write → dirty → drain → read;
- отсутствие объекта = громкий fail и стоп, не «пропустить и жить».

Иначе: дорогая работа → ошибка на хвосте → rollback → бесконечный retry очереди при «пустом» CPU.

---

### P10 — Covering / filter indexes for read model

Индекс строится под реальный фильтр и выдачу UI, не «на все колонки».

Как делают:
- ведущие колонки = типичный `WHERE` (tenant, дата, …);
- INCLUDE — меры/поля select-list;
- unique на grain даёт и целостность, и seek;
- новый индекс — только после plan/Query Store evidence.

---

### P11 — Idempotent upsert

Повтор того же события безопасен.

Как делают:
- natural/unique ключ на факт;
- `DELETE` по ключам batch + `INSERT`, либо `MERGE`;
- dirty: если ключ уже есть — обновить/снять lock, не плодить дубликаты.

---

### P12 — Sync watermark

Отдельная маленькая таблица/строка «докуда догнали», без скана всех фактов.

Как делают:
- после успешного drain обновить watermark по tenant/потоку;
- использовать для мониторинга отставания и resume политики.

---

### P13 — Indexed view vs application facts

Два способа материализовать агрегат в SQL Server.

**Indexed view (движок):**
- `SCHEMABINDING` + unique clustered index → SQL Server сам обновляет агрегат в том же DML, что и база;
- плюс: сильная консистентность, без отдельного job;
- минус: стоимость на каждый write, жёсткие ограничения синтаксиса, contention на группах, боль при смене схемы;
- когда: стабильный GROUP BY, много одинаковых чтений, умеренный write rate.

**Application-maintained facts (job/event):**
- отдельные таблицы фактов + P1/P3;
- плюс: контроль refresh, несколько grain, eventual consistency, проще эволюционировать shape под UI;
- минус: сами отвечаете за lag, rebuild и идемпотентность;
- когда: горячий OLTP/очередь событий, сложные меры, частая смена измерений отчёта.

Правило выбора: если write path уже под давлением — не вешать indexed view; если один стабильный итог и редкие записи — indexed view может быть проще pipeline.

---

### P14 — CDC / rowversion catch-up

Проекция без прикладного event bus: изменения забирают из БД.

Как делают:
- **CDC:** читать change tables / LSN-диапазон, применять в read model, хранить bookmark LSN;
- **rowversion / «Is Dirty» catch-up:** помечать или выбирать строки `WHERE rowversion > @last`, проектировать, двигать курсор;
- полный rebuild = сброс bookmark / поднять dirty на все нужные ключи;
- между CDC-строкой и контрактом потребителя — слой перевода (не светить сырую схему OLTP наружу).

Когда: источники пишут в OLTP без ваших сообщений; ETL/read model должен догонять факты.  
Не вместо outbox, если вам нужно **надёжно уведомить** внешние системы о доменном событии с вашим контрактом.

---

### P15 — Transactional outbox

Атомарно зафиксировать «состояние + намерение опубликовать», потом отдельно доставить в брокер.

Как делают:
- в одной локальной TRAN: бизнес-строки + строка outbox (тип события, ключ, payload, стабильный event id);
- relay: claim batch (`UPDLOCK, READPAST`), publish, отметить sent / lease для retry;
- доставка **at-least-once** → consumer идемпотентен (P11); event id **не** генерировать заново на каждом retry успешной бизнес-записи;
- failed/poison парковать с лимитом попыток, не крутить вечно.

Связь с P3: outbox решает dual-write в брокер; dirty inbox решает отложенный тяжёлый пересчёт. Часто нужны оба.

---

### P16 — Consistency mode + lag SLO

Явно выбрать, насколько read model может отставать.

**Inline projection:** обновить read model в той же TRAN, что write → сильная консистентность, дороже и дольше write, больше locks.  
**Async projection:** event/CDC/dirty → отдельный worker → eventual consistency.

Как делают:
- для UI после действия пользователя: либо читать write-модель для «моего только что сохранённого», либо inline для критичного куска;
- для дашбордов: async + объявленный lag SLO (например «факты ≤ N секунд»);
- мониторить watermark/CDC lag / размер dirty; алерт при превышении SLO;
- в API не обещать «мгновенно по всем tenants», если выбран async.

Запрещено: async без наблюдения за отставанием и без понимания, что увидит пользователь.

---

## Advanced (по необходимости)

### Wide / denormalized response row

Одна «толстая» строка (или документ-shaped table) под конкретный экран/API: поля уже склеены, без join-взрыва на request. Отдельно от дневных cubes: shape = query, не нормализованный grain отчёта.

### Event payload: state transfer vs thin notify

В событии сразу нужные поля для проекции (event-carried state) vs «id изменился — иди читай OLTP». Thin notify проще слать, но даёт callback storm и гонки версий; для проекций предпочтителен payload + version/key.

### Partitioning large facts

Крупные fact-таблицы режут по дате/tenant (partition / sliding window): проще purge, бэкап, scan по актуальному диапазону. Включать, когда объём/ops уже болят, не как первый шаг sync.

### SCD / historical facts

Если нужна «как было на дату» (медленно меняющиеся измерения / история среза), хранят validity interval или versioned rows. Для операционного dashboard «текущий grain» обычно достаточно без полной SCD-модели.

---

## Decision tree

```
UI / job slow?
  ├─ request JOIN’ит OLTP                 → P2 (+ P10); shape экрана → Wide row
  ├─ writer chatty / N+1                  → P1
  ├─ каждый event тяжёлый aggregate       → P3 + P4 (+ P16 async)
  ├─ один стабильный итог, умеренный write → рассмотреть P13 indexed view
  ├─ нет app-событий, только смена OLTP   → P14
  ├─ потеря/дубль сообщений в брокер      → P15 (+ P11)
  ├─ догон истории / backlog              → P5 + P8
  ├─ hangs, low CPU, waits                → P6 + P7 + проверить P9
  ├─ «данные устарели» / споры о консист. → P16
  └─ нужна доказательная доводка плана    → actual plan / Query Store / STATISTICS IO
```

---

## Anti-patterns

1. ORM-цикл на hot path  
2. Два пути записи (новый SQL + старый ORM fallback)  
3. Длинная транзакция вокруг чтения и записи  
4. Полный пересчёт большого среза на каждый event  
5. Включение consumer до миграции target-объектов  
6. Рост concurrency вместо уменьшения работы на сообщение  
7. «Оптимизация» = только индекс при chatty writer  
8. Ops-скрипт, который клиент режет так, что переменные/батчи ломаются  
9. Indexed view на самом горячем OLTP «чтобы не писать job»  
10. Publish в брокер вне TRAN без outbox (dual-write)  
11. Async проекция без lag SLO и без мониторинга watermark/dirty  
12. Thin «id changed» события + синхронный callback в OLTP на каждый projection  

---

## Verification

- Один типичный write: успех; второй такой же — идемпотентен  
- Dirty/backlog не растёт быстрее drain (если есть P3)  
- UI-запрос идёт в read model seek’ом, без взрыва OLTP  
- При UI + одном writer нет долгого blocking  
- В логах consumer нет retry storm из-за missing object / deadlock loop  
- На целевой среде есть все нужные объекты схемы  
- Если async (P16): lag в пределах SLO; алерт настроен  
- Если outbox (P15): нет «бизнес есть — события нет»; consumer переносит дубликаты  
- Если CDC (P14): bookmark двигается; полный rebuild документирован  

Проверка blocking:

```sql
SELECT r.session_id, r.blocking_session_id, r.wait_type,
       r.wait_time / 1000.0 AS wait_sec
FROM sys.dm_exec_requests r
WHERE r.blocking_session_id <> 0;
```

---

## Когда применять в работе

- Планирование нового отчёта, sync, facts, «ускорить SQL»  
- Декомпозиция/реализация, если surface = sql или job пишет агрегаты  
- Bugfix hangs/timeouts при работе с БД  
- QA: схема на месте + smoke write/drain + замер UI query  

Внешние skills (plan/index evidence для MSSQL) можно подключать дополнительно; этот файл — SoT по **паттернам организации работы с БД**, не замена чтению execution plan.
