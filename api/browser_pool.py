import argparse
import asyncio
import ipaddress
import socket
import statistics
import time
from pathlib import Path
from urllib.parse import SplitResult, urlsplit

from playwright.async_api import Browser, Error as PlaywrightError, async_playwright

MAX_CONTEXTS = 20
READ_TIMEOUT_SECONDS = 20
CARDS_TIMEOUT_SECONDS = 35
MAX_TEXT_CHARS = 8000
MAX_CARDS = 120
BLOCKED_RESOURCE_TYPES = {"image", "media", "font"}
MEMORY_CURRENT = Path("/sys/fs/cgroup/memory.current")
MEMORY_PEAK = Path("/sys/fs/cgroup/memory.peak")
BROWSER_ARGS = ["--no-sandbox", "--disable-dev-shm-usage"]

_slots = asyncio.Semaphore(MAX_CONTEXTS)
_browser_lock = asyncio.Lock()
_playwright = None
_browser: Browser | None = None


class SSRFError(ValueError):
    pass


def _require_public_address(value: str) -> None:
    if "%" in value:
        raise SSRFError("scoped IP addresses are not allowed")
    try:
        address = ipaddress.ip_address(value)
    except ValueError as exc:
        raise SSRFError("invalid resolved address") from exc
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if (
        not address.is_global
        or address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    ):
        raise SSRFError("non-public address")


def validate_public_url(url: str) -> SplitResult:
    try:
        parsed = urlsplit(url)
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        port = parsed.port
    except (TypeError, ValueError) as exc:
        raise SSRFError("invalid URL") from exc
    if scheme not in {"http", "https"}:
        raise SSRFError("only HTTP and HTTPS are allowed")
    if parsed.username is not None or parsed.password is not None:
        raise SSRFError("URL credentials are not allowed")
    if not host:
        raise SSRFError("URL host is required")
    if port is not None and port not in {80, 443}:
        raise SSRFError("only ports 80 and 443 are allowed")
    if "%" in host:
        raise SSRFError("scoped hostnames are not allowed")

    resolved_port = port if port is not None else (80 if scheme == "http" else 443)
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        try:
            records = socket.getaddrinfo(host, resolved_port, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError) as exc:
            raise SSRFError("hostname resolution failed") from exc
        addresses = []
        try:
            addresses = [record[4][0] for record in records]
        except (IndexError, TypeError) as exc:
            raise SSRFError("invalid DNS response") from exc
        if not addresses:
            raise SSRFError("hostname did not resolve")
        for resolved in addresses:
            _require_public_address(resolved)
    else:
        _require_public_address(str(address))
    return parsed


async def _launch_browser() -> Browser:
    global _browser, _playwright
    async with _browser_lock:
        if _browser is not None and _browser.is_connected():
            return _browser
        if _browser is not None:
            try:
                await _browser.close()
            except PlaywrightError:
                pass
            _browser = None
        if _playwright is None:
            _playwright = await async_playwright().start()
        _browser = await _playwright.chromium.launch(headless=True, args=BROWSER_ARGS)
        return _browser


async def _discard_crashed_browser(browser: Browser) -> None:
    global _browser
    if browser.is_connected():
        return
    async with _browser_lock:
        if _browser is browser:
            _browser = None
            try:
                await browser.close()
            except PlaywrightError:
                pass


async def _deny_websocket(websocket) -> None:
    await websocket.close(code=1008, reason="WebSockets are disabled")


async def _guarded_page(browser: Browser):
    context = await browser.new_context(accept_downloads=False, service_workers="block")
    try:
        async def guard_request(route) -> None:
            try:
                request = route.request
                await asyncio.to_thread(validate_public_url, request.url)
                if request.resource_type in BLOCKED_RESOURCE_TYPES:
                    await route.abort()
                else:
                    await route.continue_()
            except SSRFError:
                try:
                    await route.abort("blockedbyclient")
                except PlaywrightError:
                    pass
            except PlaywrightError:
                try:
                    await route.abort("blockedbyclient")
                except PlaywrightError:
                    pass
            except Exception:
                try:
                    await route.abort("blockedbyclient")
                except PlaywrightError:
                    pass

        await context.route("**/*", guard_request)
        await context.route_web_socket("**/*", _deny_websocket)
        page = await context.new_page()
        return context, page
    except BaseException:
        try:
            await context.close()
        except PlaywrightError:
            pass
        raise


async def _read_in_context(browser: Browser, url: str) -> dict[str, str]:
    context = None
    try:
        context, page = await _guarded_page(browser)
        await page.goto(url, wait_until="domcontentloaded", timeout=READ_TIMEOUT_SECONDS * 1000)
        for _ in range(4):
            try:
                document = await page.evaluate(
                    "() => ({url: location.href, title: document.title, "
                    "text: (document.body?.innerText || '').trim().slice(0, 8000)})"
                )
                final_url = document["url"]
                await asyncio.to_thread(validate_public_url, final_url)
                return {
                    "url": final_url,
                    "title": document["title"],
                    "text": document["text"][:MAX_TEXT_CHARS],
                }
            except PlaywrightError as exc:
                if "Execution context was destroyed" not in str(exc):
                    raise
        raise RuntimeError("page kept navigating while its text was read")
    finally:
        if context is not None:
            try:
                await context.close()
            except PlaywrightError:
                pass


async def _cards_in_context(browser: Browser, url: str) -> dict[str, object]:
    context = None
    try:
        context, page = await _guarded_page(browser)
        await page.goto(url, wait_until="domcontentloaded", timeout=READ_TIMEOUT_SECONDS * 1000)
        try:
            await page.wait_for_load_state("networkidle", timeout=8000)
        except PlaywrightError:
            pass
        for _ in range(2):
            await page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
            await page.wait_for_timeout(800)
        document = await page.evaluate(
            """() => {
              const cards = [];
              const seen = new Set();
              for (const anchor of document.querySelectorAll('a[href]')) {
                let target;
                try { target = new URL(anchor.href, location.href); } catch { continue; }
                if (!['http:', 'https:'].includes(target.protocol) ||
                    target.hostname.toLowerCase() !== location.hostname.toLowerCase()) continue;
                const href = target.href;
                if (seen.has(href)) continue;
                let container = anchor.closest('li,article,[class*=card],[class*=item]') || anchor;
                let text = (container.innerText || '').trim();
                const host = location.hostname.toLowerCase();
                const hasBracketTag = value =>
                  value.split(/\\n/).some(line => /^\\s*\\[[^\\]]+\\]/.test(line));
                if ((host === 'www.reviewnote.co.kr' || host === 'reviewnote.co.kr') &&
                    !hasBracketTag(text)) {
                  for (let level = 0; level < 4 && container.parentElement; level++) {
                    const parent = container.parentElement;
                    const parentText = (parent.innerText || '').trim();
                    if (parentText.length > 400) break;
                    container = parent;
                    text = parentText;
                    if (hasBracketTag(text)) break;
                  }
                }
                if (text.length < 8 || text.length > 400) continue;
                seen.add(href);
                cards.push({text, href});
                if (cards.length >= 120) break;
              }
              return {url: location.href, title: document.title, cards};
            }"""
        )
        final_url = document.get("url")
        if not isinstance(final_url, str):
            raise RuntimeError("page URL is unavailable")
        await asyncio.to_thread(validate_public_url, final_url)
        cards = document.get("cards")
        if not isinstance(cards, list):
            cards = []
        return {
            "url": final_url,
            "title": str(document.get("title") or ""),
            "cards": cards[:MAX_CARDS],
        }
    finally:
        if context is not None:
            try:
                await context.close()
            except PlaywrightError:
                pass


async def _read_with_deadline(url: str) -> dict[str, str]:
    async with _slots:
        await asyncio.to_thread(validate_public_url, url)
        for attempt in range(2):
            browser = None
            try:
                browser = await _launch_browser()
                return await _read_in_context(browser, url)
            except PlaywrightError:
                if attempt == 0 and (browser is None or not browser.is_connected()):
                    if browser is not None:
                        await _discard_crashed_browser(browser)
                    continue
                raise
        raise RuntimeError("browser could not be restarted")


async def _cards_with_deadline(url: str) -> dict[str, object]:
    async with _slots:
        await asyncio.to_thread(validate_public_url, url)
        for attempt in range(2):
            browser = None
            try:
                browser = await _launch_browser()
                return await _cards_in_context(browser, url)
            except PlaywrightError:
                if attempt == 0 and (browser is None or not browser.is_connected()):
                    if browser is not None:
                        await _discard_crashed_browser(browser)
                    continue
                raise
        raise RuntimeError("browser could not be restarted")


async def read(url: str) -> dict[str, str]:
    return await asyncio.wait_for(_read_with_deadline(url), timeout=READ_TIMEOUT_SECONDS)


async def cards(url: str) -> dict[str, object]:
    return await asyncio.wait_for(_cards_with_deadline(url), timeout=CARDS_TIMEOUT_SECONDS)


async def close_browser() -> None:
    global _browser, _playwright
    async with _browser_lock:
        if _browser is not None:
            try:
                await _browser.close()
            except PlaywrightError:
                pass
            _browser = None
        if _playwright is not None:
            await _playwright.stop()
            _playwright = None


def _read_memory(path: Path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


async def _sample_memory(stop: asyncio.Event, stats: dict[str, int | None]) -> None:
    def capture() -> None:
        current = _read_memory(MEMORY_CURRENT)
        if current is not None and (stats["peak"] is None or current > stats["peak"]):
            stats["peak"] = current

    capture()
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=0.2)
        except asyncio.TimeoutError:
            capture()
    capture()


def _memory_text(value: int | None) -> str:
    if value is None:
        return "unavailable"
    return f"{value} bytes ({value / (1024 * 1024):.1f} MiB)"


async def _measure(count: int, urls: list[str]) -> None:
    if count < 1 or count > MAX_CONTEXTS:
        raise ValueError(f"N must be between 1 and {MAX_CONTEXTS}")
    if not urls:
        raise ValueError("at least one URL is required")

    stop = asyncio.Event()
    memory_stats: dict[str, int | None] = {"peak": None}
    sampler = asyncio.create_task(_sample_memory(stop, memory_stats))

    async def run_one(index: int) -> dict[str, object]:
        url = urls[index % len(urls)]
        started = time.perf_counter()
        try:
            result = await read(url)
            return {"index": index + 1, "url": url, "ok": True, "seconds": time.perf_counter() - started, "title": result["title"]}
        except Exception as exc:
            return {
                "index": index + 1,
                "url": url,
                "ok": False,
                "seconds": time.perf_counter() - started,
                "error": f"{type(exc).__name__}: {str(exc)[:180]}",
            }

    results = []
    try:
        tasks = [asyncio.create_task(run_one(i)) for i in range(count)]
        for task in asyncio.as_completed(tasks):
            result = await task
            results.append(result)
            if result["ok"]:
                print(f"read {result['index']}: success {result['seconds']:.3f}s {result['url']}", flush=True)
            else:
                print(
                    f"read {result['index']}: failure {result['seconds']:.3f}s "
                    f"{result['url']} ({result['error']})",
                    flush=True,
                )
    finally:
        stop.set()
        await sampler
        await close_browser()

    durations = []
    successes = 0
    for result in results:
        seconds = float(result["seconds"])
        durations.append(seconds)
        if result["ok"]:
            successes += 1
    median = statistics.median(durations) if durations else 0
    maximum = max(durations, default=0)
    print(f"summary: success={successes}/{count} median={median:.3f}s max={maximum:.3f}s", flush=True)
    print(f"memory.current observed peak: {_memory_text(memory_stats['peak'])}", flush=True)
    print(f"memory.peak: {_memory_text(_read_memory(MEMORY_PEAK))}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m browser_pool")
    commands = parser.add_subparsers(dest="command", required=True)
    measure_parser = commands.add_parser("measure")
    measure_parser.add_argument("count", type=int)
    measure_parser.add_argument("urls", nargs="+")
    args = parser.parse_args()
    if args.command == "measure":
        asyncio.run(_measure(args.count, args.urls))


if __name__ == "__main__":
    main()
