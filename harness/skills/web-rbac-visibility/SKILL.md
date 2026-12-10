---
name: web-rbac-visibility
description: >-
  Canonical product authorization for any web stack (FastAPI, Axum, Actix,
  Nest, Django, Express, Go chi/fiber): Authn → Capability RBAC →
  Visibility/scope → Object guard (IDOR). Use when designing or implementing
  roles, permissions, RBAC, ABAC, ReBAC, visibility groups, row-level security,
  tenant isolation, auth middleware/extractors/Depends, BOLA/IDOR fixes, or
  fec-web-acc-style access control — regardless of language.
---

# Web RBAC + Visibility (канон)

Продуктовый стандарт авторизации **независимо от фреймворка**.  
FastAPI / Axum / Actix / Nest / Django / Express — меняется только wiring; модель одна.

| Файл | Содержание |
|------|------------|
| `reference.md` | Идеал, антипаттерны, FEC, каталог ссылок |
| `checklist.md` | Приёмка PLAN/IMPLEMENT/QA |
| `examples.md` | FastAPI / Python Depends |
| `examples-rust.md` | Axum / Actix / casbin-rs |

**Alias:** старое имя `fastapi-rbac-visibility` → этот skill.

## Несжимаемое правило

```text
Authn (кто ты)
  → Capability RBAC (что тебе можно делать)
    → Visibility / data scope (какие строки/сущности видны)
      → Object guard (можно ли ЭТОТ id)
        → Business logic
```

Слои **не смешивать**. Storage/DB service-roles ≠ human RBAC.

## Когда применять (auto)

- Любой web API: roles, permissions, RBAC, visibility, tenant, IDOR
- PLAN/IMPLEMENT/SECURITY authz
- «как в fec-web-acc» / Casbin / RLS
- Secure Access ops operator roles
- Rust Axum/Actix auth extractors / route_layer

## Целевая модель данных

```text
auth.users
auth.roles
auth.permissions                   # UNIQUE: domain.resource.action
auth.role_permissions
auth.user_roles
auth.route_permission_map          # optional: HTTP → permission (не SoT)
auth.visibility_groups             # optional
auth.visibility_membership
auth.role_assignment_rules         # optional
```

Permission SoT: `users.read`, `fleet.deploy` — **не** сырой URL.

## Pipeline (идеал)

1. Authenticate → principal (401)
2. Resolve permissions = union(roles) — additive
3. Require permission — нет / unmapped protected route → **403 deny-default**
4. Apply visibility на list (tenant/group/owner; ideally Postgres RLS)
5. Object guard на `/{id}`
6. Business logic

FE прячет кнопки по тем же permission names — **не SoT**.

## Wiring map (фреймворк → механизм)

| Стек | Authn + capability | Router default | Object / scope |
|------|--------------------|----------------|----------------|
| **FastAPI** | `Depends(require_permissions(...))` | `APIRouter(dependencies=[...])` | service + optional RLS |
| **Axum** | `FromRequestParts` / `Can<P>` extractor | `.route_layer(...)` (не `.layer` на 404) | service; query `AND owner_id` |
| **Actix** | middleware + extensions / guards | `.wrap(...)` на scope | service |
| **Nest** | Guards + `@Permissions()` | global/APP guard | interceptors/services |
| **Django** | permissions / DRF permission classes | mixin + queryset filter | object permissions / RLS |
| **Express** | middleware `requirePermission` | router.use | service |
| **Casbin** (*) | enforce(sub, obj, act) | middleware/layer | ABAC/owner в matcher или service |

(*) Casbin — optional policy engine; default продукта = hand-rolled Role→Permission + scope.

## Visibility

| Паттерн | Когда |
|---------|-------|
| Tenant | multi-company |
| Visibility group | команды/партнёры (FEC-style) |
| Owner | «только свои» |
| ReBAC | sharing/folders — не день 1 |

Absent scope → **0 rows**, не dump.

## AC+ / AC−

**AC+:** mapped permissions; deny unmapped; scoped lists; object guard; 401/403/IDOR tests.  
**AC−:** allow on missing resource; URL as permission SoT; FE-only authz; DB roles = human RBAC.

## Agent workflow

1. Detect stack (FastAPI / Axum / …) → load matching `examples*.md`.
2. Inventory as-built authz.
3. Matrix `permission × role` + visibility rules.
4. Technology axiom: deny-default, permission names, RLS yes/no.
5. IMPLEMENT + `checklist.md`.
6. Never copy FEC allow-on-missing-resource.

## Ссылки (минимум)

Полный каталог: `reference.md`.

- OWASP FastAPI Security: https://cheatsheetseries.owasp.org/cheatsheets/FastAPI_Security_Cheat_Sheet.html
- Fastro permissions: https://benavlabs.github.io/FastAPI-boilerplate/user-guide/authentication/permissions/
- Axum authz (policy + extractors): https://kingsleydaprime.github.io/knowledgebase/backend/frameworks/axum/13-authorization
- Axum IDOR / route_layer: https://www.irurueta.com/backend/axum/authorization.html
- Casbin Rust+Axum: https://casbin.apache.org/docs/rust-rbac-tutorial/
- axum-casbin: https://github.com/apache/casbin-axum-casbin
- actix-casbin-auth: https://github.com/apache/casbin-actix-casbin-auth
- Postgres RLS: https://fastapi-rls.com/docs/intro
