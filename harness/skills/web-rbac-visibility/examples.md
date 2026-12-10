# Examples — FastAPI / Python wiring

Стек-специфичные иллюстрации канона `web-rbac-visibility`.  
Для Rust см. `examples-rust.md`. Не копипаст без адаптации.

## 1. Permission registry (SoT имён)

```python
# auth/permissions.py
USERS_READ = "users.read"
USERS_REVOKE_DEVICE = "users.revoke_device"
FLEET_DEPLOY = "fleet.deploy"
AUDIT_READ = "audit.read"

ALL_PERMISSIONS = frozenset({
    USERS_READ,
    USERS_REVOKE_DEVICE,
    FLEET_DEPLOY,
    AUDIT_READ,
})
```

## 2. require_permissions (deny-by-default)

```python
from collections.abc import Callable
from fastapi import Depends, HTTPException, status

from .principal import Principal, get_principal
from .permissions import ALL_PERMISSIONS


def require_permissions(*needed: str) -> Callable:
    unknown = set(needed) - ALL_PERMISSIONS
    if unknown:
        raise RuntimeError(f"unknown permissions at import: {unknown}")

    def dependency(principal: Principal = Depends(get_principal)) -> Principal:
        if principal.is_superuser:
            return principal
        missing = [name for name in needed if name not in principal.permissions]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "permission_denied", "missing": missing},
            )
        return principal

    return dependency
```

```python
from fastapi import APIRouter, Depends

from .auth import require_permissions
from .permissions import USERS_READ

router = APIRouter(
    prefix="/v1/ops/users",
    dependencies=[Depends(require_permissions(USERS_READ))],
)
```

## 3. Principal + resolved permissions

```python
from dataclasses import dataclass


@dataclass(frozen=True)
class Principal:
    user_id: str
    roles: frozenset[str]
    permissions: frozenset[str]
    tenant_id: str | None
    group_ids: frozenset[str]
    is_superuser: bool = False
```

Резолв: загрузить user roles → join role_permissions → frozenset.  
Кэш с invalidation при смене ролей; не полагаться на вечный JWT ACL.

## 4. Visibility на list

```python
def list_accounts(principal: Principal, repo: AccountRepo) -> list[Account]:
    if principal.is_superuser:
        return repo.list_all()
    if not principal.tenant_id:
        return []
    return repo.list_for_tenant(principal.tenant_id)
```

Клиентский `?tenant_id=` принимается **только если** равен `principal.tenant_id` (или subset scope).

## 5. Object guard

```python
def require_account(
    account_id: str,
    principal: Principal = Depends(require_permissions(USERS_READ)),
    repo: AccountRepo = Depends(get_repo),
) -> Account:
    account = repo.get(account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="not_found")
    if principal.is_superuser:
        return account
    if account.tenant_id != principal.tenant_id:
        raise HTTPException(status_code=403, detail="out_of_scope")
    return account
```

## 6. Surface isolation (operator vs customer)

```python
def require_operator(request: Request, sessions: SessionService = Depends(...)) -> Principal:
    if request.cookies.get("customer_session"):
        raise HTTPException(
            status_code=403,
            detail={"code": "customer_session_forbidden"},
        )
    identity = sessions.validate(request.cookies.get("ops_session"))
    if identity is None:
        raise HTTPException(status_code=401, detail="operator_auth_required")
    return identity
```

## 7. Router deny-by-default

```python
ops_router = APIRouter(
    prefix="/v1/ops",
    dependencies=[Depends(require_operator)],
)

# healthz — отдельный router БЕЗ ops dependencies
public_router = APIRouter(prefix="/v1/ops")
public_router.add_api_route("/healthz", healthz, methods=["GET"])
```

Новый endpoint под `ops_router` не может «забыть» operator authn. Permission всё равно указывать per-route/per-group.

## 8. Postgres RLS (эскиз)

```python
async def db_with_rls(principal: Principal, session: AsyncSession):
    if principal.tenant_id:
        await session.execute(
            text("SELECT set_config('app.tenant_id', :tid, true)"),
            {"tid": principal.tenant_id},
        )
    yield session
```

```sql
ALTER TABLE accounts ENABLE ROW LEVEL SECURITY;
ALTER TABLE accounts FORCE ROW LEVEL SECURITY;
CREATE POLICY accounts_tenant ON accounts
  USING (tenant_id::text = NULLIF(current_setting('app.tenant_id', true), ''));
```

## 9. Минимальные тесты

```python
def test_viewer_cannot_revoke(client, viewer_cookie):
    r = client.post("/v1/ops/users/acc-1/actions", cookies=viewer_cookie, json={...})
    assert r.status_code == 403

def test_operator_cannot_read_other_tenant(client, op_a):
    r = client.get("/v1/ops/users/acc-from-tenant-b", cookies=op_a)
    assert r.status_code in {403, 404}

def test_customer_cookie_forbidden_on_ops(client, customer_cookie):
    r = client.get("/v1/ops/users", cookies=customer_cookie)
    assert r.status_code == 403
```
