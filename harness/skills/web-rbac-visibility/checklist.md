# Checklist — приёмка authz по канону

Использовать в PLAN review, IMPLEMENT done, SECURITY/QA authz pass.

## A. Модель

- [ ] Permissions именованы `domain.resource.action`, не сырым URL
- [ ] Roles → permissions через таблицы/данные, не только if в коде
- [ ] User может иметь несколько ролей; итог = union
- [ ] Superuser/bypass явный и аудируется
- [ ] Storage/DB service roles отделены от human RBAC
- [ ] Surface split (если есть) задокументирован (cookies/principals)

## B. Pipeline

- [ ] Нет authn → 401
- [ ] Нет permission → 403
- [ ] Unmapped protected route → 403 (не allow)
- [ ] List endpoints применяют visibility/scope
- [ ] Path/`body` id проходят object guard
- [ ] Workers/jobs/scripts не обходят authz без эквивалентной проверки

## C. Visibility

- [ ] Scope берётся из principal, не доверяется клиентскому filter alone
- [ ] Пустой membership → пустой list
- [ ] Multi-tenant: RLS или эквивалентный fail-closed filter
- [ ] Нет «забыли WHERE = видят все»

## D. Object / IDOR

- [ ] Каждый `{id}` mutate/read имеет ownership или scope assert
- [ ] Cross-account/cross-tenant тест красный без доступа
- [ ] Выбран axiom 403 vs 404 для missing/forbidden

## E. FastAPI wiring

- [ ] Protected routers имеют default Depends
- [ ] Новые endpoints наследуют authz (не opt-in тишиной)
- [ ] Ownership checks в service layer, не только UI
- [ ] Customer cookie на operator routes → 403 (если surfaces разделены)

## F. Frontend

- [ ] UI gated by same permission names
- [ ] Обход UI всё равно 403 на API
- [ ] Нет секретов/PII в permission debug в prod

## G. Tests (минимум)

- [ ] 401 anonymous
- [ ] 403 wrong role / missing permission
- [ ] 403/404 cross-tenant or cross-account id
- [ ] Empty scope → empty list 200
- [ ] Unmapped route policy (deny) покрыт тестом или generator check

## H. Анти-регрессии из FEC

- [ ] Нет production allow при «resource not found»
- [ ] Нет долгоживущего JWT с полным ACL без revoke path
- [ ] Role assignment сама по себе защищена permission’ом
