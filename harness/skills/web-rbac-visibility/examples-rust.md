# Examples — Rust (Axum / Actix)

Канон слоёв тот же, что в `SKILL.md`. Здесь — открытые паттерны wiring.

## Источники

- Axum policy + typed permissions: https://kingsleydaprime.github.io/knowledgebase/backend/frameworks/axum/13-authorization
- Axum role extractors + IDOR: https://www.irurueta.com/backend/axum/authorization.html
- Auth extractor patterns: https://rs4ts.dev/16-web-apis/12-authentication/
- Casbin + Axum tutorial: https://casbin.apache.org/docs/rust-rbac-tutorial/
- axum-casbin layer: https://github.com/apache/casbin-axum-casbin
- actix-casbin-auth: https://github.com/apache/casbin-actix-casbin-auth
- Bulletproof Rust Web auth: https://gruberb.github.io/bulletproof-rust-web/authentication.html

## Рекомендуемый default (без Casbin)

1. Одна функция/таблица политики `allows(who, action, owner?)` или permission set из БД.
2. Capability на handler через **extractor** (`Can<MenuWrite>` / `RequirePerm`) — видно в сигнатуре, нельзя забыть.
3. Группа маршрутов: `.route_layer(...)` (Axum) — unknown path остаётся **404**, не 401.
4. Object/IDOR: `WHERE id = $1 AND tenant_id = $2` или service assert; тест чужого id.
5. Permissions additive; superuser явный + audit.

Casbin — когда нужен внешний policy pack / domains на много сервисов.

---

## 1. Axum — Action + policy table

```rust
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Action {
    UsersRead,
    UsersRevokeDevice,
    FleetDeploy,
}

pub fn allows(who: &Identity, action: Action, owner: Option<&str>) -> bool {
    let perms = &who.permissions; // resolved frozenset from roles
    match action {
        Action::UsersRead => perms.contains("users.read"),
        Action::UsersRevokeDevice => perms.contains("users.revoke_device"),
        Action::FleetDeploy => perms.contains("fleet.deploy"),
    }
    // ownership-sensitive actions: also check owner == Some(who.user_id)
}
```

Тест «каждая клетка матрицы» — как в Axum knowledgebase lesson.

## 2. Axum — Permission as type + extractor

```rust
pub trait Permission: Send + Sync + 'static {
    const ACTION: Action;
}

pub struct UsersRead;
impl Permission for UsersRead {
    const ACTION: Action = Action::UsersRead;
}

/// Handler that takes `Can<UsersRead>` cannot run without that capability.
pub struct Can<P>(pub Identity, PhantomData<P>);

#[async_trait]
impl<S, P> FromRequestParts<S> for Can<P>
where
    S: Send + Sync,
    P: Permission,
{
    type Rejection = AuthzError;

    async fn from_request_parts(parts: &mut Parts, state: &S) -> Result<Self, Self::Rejection> {
        let identity = Identity::from_request_parts(parts, state).await?; // 401 if missing
        if identity.is_superuser || allows(&identity, P::ACTION, None) {
            Ok(Can(identity, PhantomData))
        } else {
            Err(AuthzError::Forbidden)
        }
    }
}

async fn list_users(Can(user): Can<UsersRead>) -> impl IntoResponse {
    // visibility applied in service
    ()
}
```

## 3. Axum — route group default authn

```rust
use axum::middleware::from_extractor_with_state;

let ops = Router::new()
    .route("/users", get(list_users))
    .route("/users/{id}/actions", post(user_action))
    // capability still per-handler via Can<P>
    .route_layer(from_extractor_with_state::<AuthUser, AppState>(state.clone()));
// use route_layer, not layer — unmatched paths stay 404
```

## 4. Object guard / IDOR (сильнейший приём)

```rust
// Prefer scope in SQL — foreign id finds nothing
sqlx::query_as!(
    Account,
    "SELECT * FROM accounts WHERE account_id = $1 AND tenant_id = $2",
    account_id,
    principal.tenant_id,
)
.fetch_optional(&pool)
.await?
.ok_or(AuthzError::NotFound)?; // or Forbidden — product axiom
```

## 5. Visibility list

```rust
pub async fn list_accounts(principal: &Identity, pool: &PgPool) -> Result<Vec<Account>, Error> {
    if principal.is_superuser {
        return Ok(Account::list_all(pool).await?);
    }
    let Some(tenant) = principal.tenant_id.as_deref() else {
        return Ok(vec![]);
    };
    Account::list_for_tenant(pool, tenant).await
}
```

## 6. Casbin-rs + Axum (optional)

Policy как в других языках Casbin: `(sub, obj, act)` = user × path × method.

- Tutorial: https://casbin.apache.org/docs/rust-rbac-tutorial/
- Layer: https://github.com/apache/casbin-axum-casbin — auth middleware кладёт `CasbinVals { subject, domain? }` в extensions, затем `CasbinAxumLayer`.

**В каноне skill:** Casbin закрывает capability по path/method; visibility/object guard всё равно нужны в service/SQL. Prefer permission names (`users.read`) mapped to routes, не path как SoT навсегда.

## 7. Actix-web

- `actix-casbin-auth`: https://github.com/apache/casbin-actix-casbin-auth  
  Auth middleware → `CasbinVals` in extensions → `CasbinService` wrap → 401/403.
- Без Casbin: `Guard` / middleware, проверяющий resolved permissions; scope в handlers/services так же.

## 8. Минимальные тесты

```rust
#[tokio::test]
async fn viewer_cannot_revoke() { /* 403 */ }

#[tokio::test]
async fn other_tenant_account_id_denied() { /* 403 or 404 */ }

#[tokio::test]
async fn empty_scope_returns_empty_list() { /* 200 [] */ }
```
