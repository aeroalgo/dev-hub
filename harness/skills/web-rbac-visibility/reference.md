# Reference — RBAC + Visibility (идеал)

Сопровождает skill `web-rbac-visibility` (alias: `fastapi-rbac-visibility`).  
Развёрнутая модель, антипаттерны, FEC, FastAPI, **Rust (Axum/Actix)**, каталог ссылок.

## 1. Зачем четыре слоя

| Слой | Вопрос | Примеры отказа |
|------|--------|----------------|
| Authn | Кто ты? | Нет/битый token → 401 |
| Capability RBAC | Можно ли действие? | Viewer POST deploy → 403 |
| Visibility | Какие данные в принципе? | Чужой tenant не в SELECT |
| Object guard | Этот id? | Угаданный UUID чужого user → 403/404 |

RBAC отвечает на *вид пользователя*, не на *конкретный объект*.  
«Редактировать свои посты» чистым RBAC не выразить — нужен ownership/scope (см. FastAPI RBAC primitive sheet).

## 2. Capability RBAC в идеале

### 2.1 Сущности

- **Permission** — атомарная capability: `domain.resource.action`.
- **Role** — именованный набор permissions (данные, не хардкод в if).
- **User↔Role** — M2M; пользователь может иметь несколько ролей.
- **Assignment rules** (опционально) — кто какие роли вправе назначать.

Permissions **additive**: итог = union. Deny-override и priority — только если compliance явно требует; иначе политика становится неаудируемой.

### 2.2 SoT прав

SoT = **имя permission**, не URL.

```text
users.revoke_device     ← SoT
POST /v1/ops/users/{id}/actions  ← transport; map → users.revoke_device
```

Так рефакторинг path не ломает матрицу ролей. Frontend и gateway используют тот же словарь имён.

### 2.3 Deny-by-default

Protected surface (например `/v1/ops/*` кроме healthz):

| Ситуация | Результат |
|----------|-----------|
| Нет authn | 401 |
| Authn ок, нет permission на действие | 403 |
| Protected route без map на permission | 403 (+ метрика/alert «unmapped route») |
| `is_rbac_enabled=false` на production resource | **запрещено** как продуктовый режим |
| Superuser | allow + audit event |

**Антипаттерн fec-web-acc:** resource не найден в registry → allow. В каноне этого skill — **deny**.

### 2.4 Где enforce (FastAPI)

1. Authentication dependency → principal.
2. Authorization dependency → permission check (route `dependencies=[...]` или общий context).
3. Service layer → ownership / business authz.
4. Data layer → visibility filter и/или RLS.

Route-only проверки недостаточны: jobs, workers, admin scripts обходят HTTP. Defense in depth обязателен.

## 3. Visibility / data scope в идеале

### 3.1 Модель

```text
Principal.scope = {
  tenant_id?,
  group_ids[],
  attributes...   # partner, region, product lines
}

VisibilityPolicy(entity) →
  all_in_tenant | team | owner | custom_predicate
```

Примеры продуктовых политик:

- Ops Users list: `all_in_tenant` (один операторский tenant) или `team` если несколько support-групп.
- Customer account devices: `owner` = свой `account_id`.
- Partner dashboard: visibility group по `prefix` / product (как FEC).

### 3.2 Enforce list

Каждый list/query:

1. Берёт scope из principal (не из query-string клиента как единственный фильтр).
2. Применяет предикат **до** возврата строк.
3. Пустой scope / нет membership → пустой список, не полный dump.

Клиентский `?tenant_id=` без сверки с principal = IDOR.

### 3.3 Postgres RLS (рекомендуется для денег/PII/multi-tenant)

Идея:

```sql
-- session: SET LOCAL app.tenant_id = '...';
CREATE POLICY tenant_isolation ON accounts
  USING (tenant_id = current_setting('app.tenant_id', true));
```

- Absent setting → 0 rows (fail-closed).
- `FORCE ROW LEVEL SECURITY` на table owner.
- App-filter + RLS = defense in depth.

RLS **не** заменяет capability RBAC («можно ли вызвать deploy»). Только visibility строк.

### 3.4 Visibility vs FEC VisibilityGroup

FEC: app-level groups, entity tags (`parent|owner|...`), column exclusion.  
Канон skill: тот же *смысл*, плюс:

- group membership проверяется server-side;
- list path обязан фильтровать;
- для hard isolation — RLS;
- column exclusion — отдельный output DTO layer (не «вырезать в UI»).

## 4. Object guard в идеале

Для любого идентификатора в path/body:

```text
1. Permission на действие уже проверен
2. Load resource (или resolver)
3. Assert tenant/group/owner match
4. Optional: custom policy hooks
5. Return resource to handler (не грузить дважды)
```

Рекомендуемый порядок дешёвых проверок: roles/scopes → existence → tenant → ownership → custom.

Missing resource: выбрать axiom продукта:

- **403** — меньше enumeration;
- **404** — привычнее для UX публичных API.

Зафиксировать в plan Technology axiom и не смешивать в одном API.

## 5. Surfaces (operator / customer / partner)

Orthogonal к RBAC:

```text
Surface A cookie/principal  ✗  Surface B routes
```

Примеры:

- Secure Access: `ops_session` vs `customer_session`.
- Partner portal vs internal admin.

Не строить «одну сессию на всех» с role=customer|operator без жёсткого route allowlist.

## 6. Frontend

- Получает **resolved permissions** (или roles + умеет резолвить тем же словарём).
- `can('users.revoke_device')` прячет кнопку.
- Любой mutate обязан упасть на backend, если FE обошли.
- Карта `API_ENDPOINTS_MAP` (как FEC) допустима как UX helper, если SoT имён permissions общий.

## 7. Хранение ролей: JWT claims vs DB

Канон:

- JWT/session: `user_id`, опционально `roles[]` / `tenant_id` для удобства.
- **Permissions резолвить на request** (или короткий cache с invalidation), не класть полный ACL в долгоживущий JWT.
- Смена роли → немедленная invalidation session/cache.

FEC кладёт `roles: {id: title}` в access token и резолвит permissions из DB cache — приемлемо, если TTL короткий и revoke сессий работает.

## 8. Сравнение с открытыми стеками

| Подход | Суть | Когда брать |
|--------|------|-------------|
| Hand-rolled Role→Permission + Depends | Просто, прозрачно | Большинство продуктов (default этого skill) |
| Casbin / fastapi-authz | Policy engine `(sub,obj,act)` | Много сервисов, domains, частые смены policy |
| Oso / policy-as-code | Код политик | Сложный ReBAC |
| Postgres RLS | Visibility в БД | Multi-tenant / regulated data |
| fastapi-route-guard | Object-level Depends | Явный BOLA toolkit |

**Default продукта:** hand-rolled 4-layer + optional RLS. Casbin — когда hand-rolled матрица разъезжается.

## 9. Сравнение с fec-web-acc

| | fec-web-acc | Этот канон |
|--|-------------|------------|
| Permission target | Resource endpoint+method | `domain.resource.action` |
| Missing resource | **allow** | **deny** |
| Visibility | VisibilityGroup app-level | Visibility + prefer RLS |
| Enforce | `get_auth_context` | то же + deny-default + object guard |
| FE | PermissionChecker | то же, UX only |
| Superuser | bypass | bypass + audit |

FEC — хороший **prototype** Role×Resource; канон skill = FEC + hardening из OWASP/Fastro/RLS.

## 10. Связь с Secure Access (на сегодня)

Уже есть:

- surface split operator/customer;
- storage contour RBAC (не human);
- зачатки `operator_*` frozensets (login пока всегда `operator`).

Целевой next step по этому skill:

1. Permission registry для `/v1/ops/*`.
2. Deny-default unmapped.
3. Реальный assign ролей при login/user admin.
4. Users list scope axiom (сейчас all-accounts = single-tenant ops).
5. Object guard на account_id/device_id в mutate.

## 11. Rust (Axum / Actix) — как должен выглядеть wiring

Канон слоёв не меняется. Идиомы Rust web:

| Задача | Axum | Actix |
|--------|------|-------|
| Capability на handler | `FromRequestParts` / typed `Can<P>` | Guard / middleware + extensions |
| Default auth на группу | `.route_layer(...)` (сохраняет 404) | `.wrap` на `web::scope` |
| Policy | одна `allows()` или permission set из БД | то же |
| IDOR | `WHERE id AND tenant_id` в SQL / service | то же |
| Policy engine | casbin-rs + axum-casbin layer | actix-casbin-auth |

**Prefer (open sources):** extractor в сигнатуре handler’а — нельзя забыть check; `route_layer` вместо глобального `layer` на весь app (иначе unknown path → 401 вместо 404).

Ownership/BOLA не выразить одним role-extractor — только service/SQL (Irurueta / Kingsley Axum docs).

Casbin-rs: тот же `(sub, obj, act)`, что Python/Go; authn отдельно, в extensions кладётся subject. Visibility/object guard всё равно свои.

Подробные сниппеты: `examples-rust.md`.

## 12. Каталог ссылок

### FastAPI / OWASP

- https://cheatsheetseries.owasp.org/cheatsheets/FastAPI_Security_Cheat_Sheet.html
- https://fastapi.tiangolo.com/tutorial/security/
- https://fastapi.tiangolo.com/tutorial/dependencies/

### RBAC patterns (Python / general)

- https://benavlabs.github.io/FastAPI-boilerplate/user-guide/authentication/permissions/
- https://harut8.github.io/system-design/primitives/fastapi-rbac/
- https://chanhle.dev/en/blog/authorization-in-fastapi-rbac-permissions
- https://github.com/MehranDashti/fastapi-role-permission

### Rust / Axum / Actix

- https://kingsleydaprime.github.io/knowledgebase/backend/frameworks/axum/13-authorization
- https://www.irurueta.com/backend/axum/authorization.html
- https://rs4ts.dev/16-web-apis/12-authentication/
- https://gruberb.github.io/bulletproof-rust-web/authentication.html
- https://casbin.apache.org/docs/rust-rbac-tutorial/
- https://github.com/apache/casbin-axum-casbin
- https://github.com/apache/casbin-actix-casbin-auth
- https://github.com/casbin-rs/actix-casbin

### Policy engines

- https://casbin.apache.org/docs/python-rbac-tutorial/
- https://github.com/pycasbin/fastapi-authz
- https://github.com/casbin/pycasbin
- https://github.com/casbin/casbin-rs

### Visibility / RLS / object-level

- https://fastapi-rls.com/docs/intro
- https://fastapi-rls.com/docs/concepts/policies
- https://fastapi-tenancy.readthedocs.io/en/stable/guides/isolation/rls/
- https://github.com/kdpisda/fastapi-rls
- https://github.com/erick9125/fastapi-route-guard

### OWASP authz classes

- https://owasp.org/www-community/attacks/Broken_Access_Control
- BOLA/IDOR в API Security Top 10

## 13. Глоссарий

| Термин | Смысл |
|--------|-------|
| Capability | Именованное действие (`users.read`) |
| Scope / visibility | Множество допустимых строк/сущностей |
| Object guard | Проверка конкретного ресурса |
| Surface | Изолированный UX/API контур (ops vs customer) |
| Storage role | PG role сервиса; не человек |
| Deny-by-default | Нет явного allow → deny |
