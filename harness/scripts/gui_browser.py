#!/usr/bin/env python3
"""gui_browser — состояние браузера и GUI-взаимодействие для DEVOPS CI SECURITY (режим Campaign).

Покрывает классы C5 (AuthN/AuthZ, сессии) и C8 (многошаговые цепочки),
которые нельзя закрыть HTTP-сканерами: нужен реальный DOM, куки и клики.

Профиль постоянный (out/security/campaign/browser/profile/) — состояние переживает
перезапуск. Есть два режима:
  serve  — поднять headed Chromium на $DISPLAY с CDP-портом (окно видно пользователю);
  <cmd>  — подключиться к живому браузеру (CDP) и выполнить действие.
Все действия пишутся в browser/actions.jsonl (evidence-лог для ledger).

Зависимости: playwright (pip), chromium из ~/.cache/ms-playwright; XTEST — python-xlib.
"""
import argparse, json, os, sys, time, urllib.request

BASE = os.path.expanduser("~/PyProject/dev-hub/out/security/campaign/browser")
PROFILE = os.path.join(BASE, "profile")
ACTIONS = os.path.join(BASE, "actions.jsonl")
STATE = os.path.join(BASE, "state.json")
NETLOG = os.path.join(BASE, "network.jsonl")
CDP_PORT = int(os.environ.get("GUI_BROWSER_PORT", "9333"))


def log(action, **kw):
    os.makedirs(BASE, exist_ok=True)
    rec = {"ts": int(time.time()), "action": action}
    rec.update({k: v for k, v in kw.items() if not isinstance(v, (bytes,))})
    with open(ACTIONS, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def cdp_alive():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/version", timeout=2) as r:
            return json.load(r)
    except Exception:
        return None


def pick_page(ctx):
    """Последняя страница с реальным http(s)-URL; иначе последняя."""
    pages = ctx.pages or []
    for pg in reversed(pages):
        try:
            if pg.url.startswith("http"):
                return pg
        except Exception:
            continue
    return pages[-1] if pages else ctx.new_page()


def safe_store(page):
    def _rd(which):
        try:
            return page.evaluate(f"Object.fromEntries(Object.entries({which}))")
        except Exception:
            return None
    return {"local": _rd("localStorage"), "session": _rd("sessionStorage")}


def get_browser(pw):
    """Подключиться к живому serve-браузеру, иначе поднять свой (isolated, профильный)."""
    if cdp_alive():
        b = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{CDP_PORT}")
        ctx = b.contexts[0] if b.contexts else b.new_context()
        return b, ctx, "cdp"
    os.makedirs(PROFILE, exist_ok=True)
    ctx = pw.chromium.launch_persistent_context(
        PROFILE, headless=False, viewport={"width": 1440, "height": 900},
        args=[f"--remote-debugging-port={CDP_PORT + 1}", "--no-first-run"])
    return ctx, ctx, "profile"


def net_watch(page, keep=()):
    reqs = []

    def on_resp(r):
        try:
            if any(k in r.url for k in keep) if keep else True:
                reqs.append({"url": r.url[:300], "status": r.status,
                             "ctype": (r.headers.get("content-type") or "")[:60]})
        except Exception:
            pass
    page.on("response", on_resp)
    return reqs


def cmd_serve():
    from playwright.sync_api import sync_playwright
    if cdp_alive():
        print(f"serve: уже слушает CDP {CDP_PORT}")
        return
    os.makedirs(PROFILE, exist_ok=True)
    log("serve.start")
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            PROFILE, headless=False, viewport={"width": 1440, "height": 900},
            args=[f"--remote-debugging-port={CDP_PORT}", "--no-first-run"])
        page = ctx.new_page()
        print(f"serve: CDP={CDP_PORT} профиль={PROFILE} (headed, окно на $DISPLAY). Ctrl-C — выйти.")
        try:
            while True:
                time.sleep(2)
        except KeyboardInterrupt:
            pass
        finally:
            ctx.close()


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve"); s.add_argument("--url", default="about:blank")
    o = sub.add_parser("open"); o.add_argument("url")
    c = sub.add_parser("click"); c.add_argument("selector"); c.add_argument("--timeout", type=int, default=15000)
    t = sub.add_parser("type"); t.add_argument("selector"); t.add_argument("text"); t.add_argument("--submit", action="store_true")
    sub.add_parser("state")
    sub.add_parser("screenshot")
    sub.add_parser("net")
    sub.add_parser("stop")
    a = ap.parse_args()

    if a.cmd == "serve":
        return cmd_serve()

    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b, ctx, mode = get_browser(pw)
        page = pick_page(ctx)
        reqs = net_watch(page)
        try:
            if a.cmd == "open":
                page.goto(a.url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(1500)
                log("open", url=a.url, title=page.title()[:120], mode=mode, net=len(reqs))
                print(json.dumps({"url": a.url, "title": page.title()[:120], "mode": mode,
                                  "requests": reqs[-10:]}, ensure_ascii=False))
            elif a.cmd == "click":
                page.click(a.selector, timeout=a.timeout)
                page.wait_for_timeout(1200)
                log("click", selector=a.selector, url=page.url, net=reqs[-8:])
                print(json.dumps({"clicked": a.selector, "url": page.url,
                                  "net": reqs[-8:]}, ensure_ascii=False))
            elif a.cmd == "type":
                page.fill(a.selector, a.text)
                if a.submit:
                    page.press(a.selector, "Enter")
                page.wait_for_timeout(1200)
                log("type", selector=a.selector, url=page.url, net=reqs[-8:])
                print(json.dumps({"typed": a.selector, "url": page.url}, ensure_ascii=False))
            elif a.cmd == "state":
                st = {"url": page.url, "cookies": page.context.cookies()}
                st.update(safe_store(page))
                json.dump(st, open(STATE, "w"), ensure_ascii=False, indent=1)
                log("state", url=page.url, cookies=len(st["cookies"]),
                    local_keys=len(st["local"] or {}), session_keys=len(st["session"] or {}))
                print(json.dumps(st, ensure_ascii=False)[:1500])
            elif a.cmd == "screenshot":
                p = os.path.join(BASE, f"shot-{int(time.time())}.png")
                page.screenshot(path=p, full_page=False)
                log("screenshot", url=page.url, file=p)
                print(p)
            elif a.cmd == "net":
                log("net", url=page.url, count=len(reqs))
                print(json.dumps(reqs, ensure_ascii=False))
            elif a.cmd == "stop":
                if mode == "profile":
                    ctx.close()
                    print("stopped profile browser")
                else:
                    print("stop: подключились к чужому CDP — не закрываем")
            log("done", cmd=a.cmd, mode=mode)
        finally:
            if mode == "profile":
                pass  # профильный браузер закрывается stop; здесь оставляем живым
            else:
                try: b.close()
                except Exception: pass


if __name__ == "__main__":
    main()
