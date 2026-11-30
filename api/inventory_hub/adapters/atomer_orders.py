"""Read the native xTrek Atomer order export for an inclusive last-modified window."""
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import re
import time
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup
from lxml import etree
from playwright.sync_api import Error as BrowserError, TimeoutError as BrowserTimeout, sync_playwright

ORIGIN = "https://www.atomer.com"
ADMIN = ORIGIN + "/admin/index.php"
ORDERS = ADMIN + "?modul=eshop-objednavky"
MAX_HTML = 12 * 1024 * 1024
MAX_EXPORT = 32 * 1024 * 1024
MAX_SECONDS = 120


class AtomerOrderSourceError(ValueError):
    """A fixed diagnostic safe for job history. Response bodies contain personal data."""

    def __init__(self, reason):
        self.code = "atomer_orders_" + reason
        super().__init__(self.code)


@dataclass(frozen=True)
class ExportResult:
    order_count: int
    content: bytes | None = field(repr=False)


def same_origin(url):
    parsed = urlsplit(url)
    return parsed.scheme == "https" and parsed.netloc == "www.atomer.com" and not parsed.fragment and "\\" not in url


def order_page(document):
    title = document.title.get_text(" ", strip=True) if document.title else ""
    if title != PROJECT_TITLE:
        raise AtomerOrderSourceError("wrong_shop")
    form = document.select('form#formularAkcii')
    if len(form) != 1 or form[0].get("method", "").lower() != "post":
        raise AtomerOrderSourceError("unexpected_page")
    return form[0]


def selected_rows(form):
    rows = {}
    for node in form.select('[name^="chbOznacObjednavka"]'):
        name = node.get("name", "")
        matched = re.fullmatch(r"chbOznacObjednavka([1-9][0-9]{0,19})", name)
        if (not matched or node.name != "input" or node.get("type", "").lower() != "checkbox"
                or node.has_attr("disabled") or name in rows):
            raise AtomerOrderSourceError("incomplete")
        rows[name] = node.get("value", "on")
    return rows


def parse_order_xml(content, expected=None):
    if not content or len(content) > MAX_EXPORT:
        raise AtomerOrderSourceError("invalid_export")
    try:
        root = etree.fromstring(content, etree.XMLParser(resolve_entities=False, load_dtd=False,
                                                         no_network=True, huge_tree=False))
        if root.getroottree().docinfo.doctype or root.tag != "ORDERS" or not len(root):
            raise AtomerOrderSourceError("invalid_export")
        numbers = []
        for order in root:
            if order.tag != "ORDER" or len(order.findall("ORDER_NUMBER")) != 1:
                raise AtomerOrderSourceError("invalid_export")
            number = order.find("ORDER_NUMBER")
            value = (number.text or "").strip()
            if len(number) or not re.fullmatch(r"[1-9][0-9]{0,19}", value):
                raise AtomerOrderSourceError("invalid_export")
            numbers.append(value)
        if len(numbers) != len(set(numbers)) or expected is not None and set(numbers) != expected:
            raise AtomerOrderSourceError("incomplete")
    except AtomerOrderSourceError:
        raise
    except (ValueError, etree.XMLSyntaxError):
        raise AtomerOrderSourceError("invalid_export") from None
    return root


LOGIN = ORIGIN + "/admin/"
PROJECT_TITLE = "xtrek.sk - Atomer - Content Management System"
EMPTY = "Vyhľadávaniu nevyhovuje žiadna objednávka."
RANGE = re.compile(r"(?<![0-9])([0-9]+)\s*[-–]\s*([0-9]+)\s+z\s+([0-9]+)(?![0-9])", re.I)
LIMIT_ROWS = 5000
ADMIN_PATHS = ("/admin/", "/admin/index.php")


def export_request(request, names, action):
    if request.method != "POST" or not same_origin(request.url) or request.url not in (action, ORDERS):
        return False
    fields = parse_qs(request.post_data or "", keep_blank_values=True)
    if fields.get("cbAkcii") != ["35"]:
        return False
    selected = {k for k in fields if k.startswith("chbOznacObjednavka")}
    if selected and (selected != names or any(fields[key] != ["1"] for key in selected)):
        return False
    raw_ids = fields.get("hIdObjednavok", [""])
    if len(raw_ids) != 1:
        return False
    if raw_ids[0]:
        # Match complete decimal tokens only. An unexpected/opaque representation
        # cannot establish that this download contains the chosen page of orders.
        ids = re.findall(r"[0-9]+", raw_ids[0])
        expected = {name.removeprefix("chbOznacObjednavka") for name in names}
        if len(ids) != len(expected) or set(ids) != expected:
            return False
    return bool(selected or raw_ids[0])


def check_shop(page):
    if page.title().strip() != PROJECT_TITLE:
        raise AtomerOrderSourceError("wrong_shop")


def wait_for_list(page):
    page.wait_for_function(r"""empty => document.body.innerText.includes(empty)
        || (/\d+\s*[-–]\s*\d+\s+z\s+\d+/i.test(document.body.innerText)
            && document.querySelector('input[type=checkbox][name^="chbOznacObjednavka"]'))""", arg=EMPTY)
    check_shop(page)
    content = page.content()
    if len(content) > MAX_HTML:
        raise AtomerOrderSourceError("too_large")
    doc = BeautifulSoup(content, "html.parser")
    body = page.locator("body").inner_text()
    visible_ranges = set(RANGE.findall(body))
    if EMPTY in body:
        page.wait_for_load_state("networkidle")
        # The verified empty template replaces both the results and the bulk action form.
        page.wait_for_load_state("load")
        empty = page.locator("div#admin-obsah > p.hlaska.modra")
        if (empty.count() != 1 or not empty.is_visible() or empty.inner_text().strip() != EMPTY
                or page.locator('[aria-busy=true]:visible').count()
                or page.locator('#formularAkcii, #formOdosliPocetUp, #formOdosliPocetDown, '
                                '[name^="chbOznacObjednavka"]').count()):
            raise AtomerOrderSourceError("incomplete")
        if any(int(n) for _, _, n in RANGE.findall(page.locator("body").inner_text())):
            raise AtomerOrderSourceError("incomplete")
        return doc, 0
    if len(visible_ranges) != 1:
        raise AtomerOrderSourceError("incomplete")
    start, _, count = map(int, visible_ranges.pop())
    if start != 1 or count <= 0:
        raise AtomerOrderSourceError("incomplete")
    if count > LIMIT_ROWS:
        raise AtomerOrderSourceError("too_large")
    return doc, count


def verify_filter(page, start, end):
    search = parse_qs(urlsplit(page.url).query, keep_blank_values=True)
    for key, value in (("modul", "eshop-objednavky"), ("akcia", "hladaj-objednavku"),
                       ("datum-od-zmena", start), ("datum-do-zmena", end)):
        if search.get(key) != [value]:
            raise AtomerOrderSourceError("incomplete")
    for key, value in (("datum-od-zmena", start), ("datum-do-zmena", end), ("datum-od", ""), ("datum-do", "")):
        entries = page.locator(f'input[name="{key}"]')
        if not entries.count() or any(actual != value for actual in entries.evaluate_all("(xs) => xs.map(x => x.value)")):
            raise AtomerOrderSourceError("incomplete")


def order_location(url):
    if not same_origin(url) or urlsplit(url).path not in ADMIN_PATHS:
        return False
    q = parse_qs(urlsplit(url).query)
    return q.get("modul", [""]) in ([""], ["eshop-objednavky"]) and q.get("akcia", [""]) in ([""], ["hladaj-objednavku"])


def redirect_ok(url, method, status, location):
    target = urljoin(url, location or "")
    if (not location or not same_origin(target) or status not in (301, 302, 303, 307, 308)
            or method == "POST" and status in (307, 308)):
        return False
    return order_location(target)


def guard_redirects(context, page, allowed=redirect_ok):
    # Playwright routes see the first request in a redirect chain. Intercept
    # actual Chromium redirect responses before it can follow/replay them.
    session = context.new_cdp_session(page)
    def intercept(event):
        identifier = event["requestId"]
        status = event.get("responseStatusCode", 0)
        if 300 <= status < 400 and status != 304:
            locations = [h["value"] for h in event.get("responseHeaders", []) if h["name"].lower() == "location"]
            request = event["request"]
            if len(locations) != 1 or not allowed(request["url"], request["method"], status, locations[0]):
                session.send("Fetch.failRequest", {"requestId": identifier, "errorReason": "BlockedByClient"})
                return
        session.send("Fetch.continueRequest", {"requestId": identifier})

    session.on("Fetch.requestPaused", intercept)
    session.send("Fetch.enable", {"patterns": [{"urlPattern": "*", "requestStage": "Response"}]})
    return session


def login_fields(page):
    page.goto(LOGIN, wait_until="domcontentloaded")
    password = page.locator('input[type="password"][name="password"]:visible')
    if password.count() != 1:
        raise AtomerOrderSourceError("authentication_failed")
    form = password.locator("xpath=ancestor::form[1]")
    if form.count() != 1 or (form.get_attribute("method") or "get").lower() != "post":
        raise AtomerOrderSourceError("authentication_failed")
    target = form.evaluate("(f) => f.action")
    if target != LOGIN:
        raise AtomerOrderSourceError("authentication_failed")
    if page.locator('iframe[src*="captcha" i]:visible, [class*="captcha" i]:visible').count():
        raise AtomerOrderSourceError("authentication_failed")
    email = form.locator('input[type="text"][name="email"]:visible')
    submit = form.locator('input[type="submit"][name="btnAdminLogin"]:visible')
    if email.count() != 1 or submit.count() != 1:
        raise AtomerOrderSourceError("authentication_failed")
    return email, password, submit


def collect(context, credentials, date_from, date_to, *, order_number=None):
    deadline = time.monotonic() + MAX_SECONDS
    context.set_default_timeout(15000)
    page = context.new_page()
    phase = "open"
    login_target = None
    login_sent = False
    selection = set()
    export_action = None
    submitted = False
    failure = None

    def route_request(route):
        nonlocal failure, login_sent, submitted
        request = route.request
        if not same_origin(request.url):
            route.abort()
            return
        path = urlsplit(request.url).path
        if phase == "export" and request.method == "POST":
            if submitted or not export_request(request, selection, export_action):
                failure = AtomerOrderSourceError("invalid_export")
                route.abort()
            else:
                submitted = True
                route.fallback()
            return
        if request.method == "POST":
            if phase != "login" or login_sent or request.url != login_target:
                route.abort()
                return
            login_sent = True
        elif request.method != "GET":
            route.abort()
            return
        elif request.is_navigation_request() or request.resource_type in ("xhr", "fetch"):
            # Only normal login/landing, the order listing and its date filter.
            if not order_location(request.url):
                route.abort()
                return
        elif not re.search(r"\.(?:js|css|woff2?|ttf|gif|png|svg|jpe?g|ico)$", path, re.I):
            route.abort()
            return
        route.fallback()

    context.route("**/*", route_request)
    guarded = [guard_redirects(context, page)]
    try:
        email, password, submit = login_fields(page)
        login_target = LOGIN
        phase = "login"
        email.fill(credentials["username"])
        password.fill(credentials["password"])
        submit.click()
        if not login_sent or password.count():
            raise AtomerOrderSourceError("authentication_failed")
        check_shop(page)
        phase = "list"
        if order_number is not None:
            params = {'modul': 'eshop-objednavky', 'id_order': order_number}
            page.goto(ADMIN + '?' + urlencode(params), wait_until='domcontentloaded')
            check_shop(page)
            if parse_qs(urlsplit(page.url).query).get('id_order') != [order_number]:
                raise AtomerOrderSourceError('unexpected_page')
            page.locator('.detailObjednavky #nakupny-kosik').wait_for(state='attached')
            content = page.content()
            if len(content) > MAX_HTML:
                raise AtomerOrderSourceError('too_large')
            return content
        start, end = date_from.isoformat(), date_to.isoformat()
        page.goto(ORDERS, wait_until="domcontentloaded")
        check_shop(page)
        filter_input = page.locator('input[name="datum-od-zmena"]')
        if not filter_input.count():
            raise AtomerOrderSourceError("unexpected_page")
        search = filter_input.first.locator("xpath=ancestor::form[1]")
        if (search.count() != 1 or (search.get_attribute("method") or "get").lower() != "get"
                or urlsplit(search.evaluate("(f) => f.action")).path not in ADMIN_PATHS):
            raise AtomerOrderSourceError("unexpected_page")
        params = {"modul": "eshop-objednavky", "akcia": "hladaj-objednavku", "hladaj": "true",
                  "advanced": "1", "datum-od": "", "datum-do": "", "datum-od-zmena": start, "datum-do-zmena": end}
        page.goto(ADMIN + "?" + urlencode(params), wait_until="domcontentloaded")
        doc, count = wait_for_list(page)
        verify_filter(page, start, end)
        if not count:
            return ExportResult(0, None)
        rows = selected_rows(doc)
        if len(rows) < count:
            page_size = page.locator('select[name="cbPocetNaStranu"]')
            if page_size.count() != 1:
                raise AtomerOrderSourceError("incomplete")
            all_options = [(option.get_text(strip=True).casefold(), option.get("value"))
                           for option in doc.select('select[name="cbPocetNaStranu"] option')]
            choices = [value for label, value in all_options if label == "všetky" and value is not None]
            if len(choices) != 1:
                choices = [value for label, value in all_options if label == "500" and count <= 500]
            if len(choices) != 1:
                raise AtomerOrderSourceError("incomplete")
            page_size.select_option(choices[0])
            page.wait_for_function("""n => document.querySelectorAll('input[name^="chbOznacObjednavka"]').length === n""", arg=count)
            doc, repeated_count = wait_for_list(page)
            verify_filter(page, start, end)
            if repeated_count != count:
                raise AtomerOrderSourceError("incomplete")
            rows = selected_rows(doc)
        if len(rows) != count or any(value != "1" for value in rows.values()):
            raise AtomerOrderSourceError("incomplete")

        bulk = order_page(doc)
        action = urljoin(page.url, bulk.get("action") or page.url)
        if action not in (page.url, ORDERS) or not order_location(action):
            raise AtomerOrderSourceError("unexpected_page")
        options = bulk.select('select[name="cbAkcii"] option[value="35"]')
        if len(options) != 1 or not re.fullmatch(r"exportovať do xml(?:\s*(?:\.{3}|…))?",
                                                  options[0].get_text(" ", strip=True).casefold()):
            raise AtomerOrderSourceError("xml_action_missing")
        selection.update(rows)
        boxes = page.locator('input[type="checkbox"][name^="chbOznacObjednavka"]')
        boxes.evaluate_all("(xs) => xs.forEach(x => { if (!x.checked) x.click(); })")
        chosen = boxes.evaluate_all("(xs) => xs.filter(x => x.checked && !x.disabled).map(x => x.name)")
        if len(chosen) != count or set(chosen) != selection:
            raise AtomerOrderSourceError("incomplete")
        bulk = page.locator("#formularAkcii")
        export_action = action
        # Atomer targets a named second window. Open the blank target first so
        # Chromium can report even an immediate download on the native change event.
        with context.expect_page() as popup:
            page.evaluate("window.open('about:blank', '_new')")
        guarded.append(guard_redirects(context, popup.value))
        with TemporaryDirectory(prefix="atomer-orders-") as directory:
            browser_session = context.browser.new_browser_cdp_session()
            page_session = context.new_cdp_session(page)
            context_id = page_session.send("Target.getTargetInfo")["targetInfo"]["browserContextId"]
            page_session.detach()
            progress = {}
            def started(event):
                nonlocal failure
                if (not submitted or progress or not same_origin(event["url"])
                        or not re.fullmatch(r"[a-fA-F0-9-]{36}", event["guid"])):
                    failure = AtomerOrderSourceError("invalid_export")
                    return
                progress.update(guid=event["guid"], complete=False)

            def advanced(event):
                nonlocal failure
                if event["guid"] != progress.get("guid"):
                    return
                if event.get("receivedBytes", 0) > MAX_EXPORT or event.get("totalBytes", 0) > MAX_EXPORT:
                    failure = AtomerOrderSourceError("too_large")
                elif event["state"] == "canceled":
                    failure = AtomerOrderSourceError("invalid_export")
                elif event["state"] == "completed":
                    progress["complete"] = True

            browser_session.on("Browser.downloadWillBegin", started)
            browser_session.on("Browser.downloadProgress", advanced)
            browser_session.send("Browser.setDownloadBehavior", {"behavior": "allowAndName",
                "browserContextId": context_id, "downloadPath": directory, "eventsEnabled": True})
            phase = "export"
            try:
                bulk.locator('select[name="cbAkcii"]').select_option("35")
                confirm = bulk.get_by_role("button", name="Potvrdiť", exact=True)
                # Some native actions post immediately; others reveal a confirm control.
                # Never submit twice, even if both events arrive at the same time.
                if not submitted and failure is None and confirm.count() == 1 and confirm.is_visible():
                    confirm.click()
                while not progress.get("complete") and failure is None and time.monotonic() < deadline:
                    page.wait_for_timeout(100)
                if failure is not None:
                    raise failure
                if not progress.get("complete"):
                    raise AtomerOrderSourceError("timeout")
                with (Path(directory) / progress["guid"]).open("rb") as file:
                    content = file.read(MAX_EXPORT + 1)
                if len(content) > MAX_EXPORT:
                    raise AtomerOrderSourceError("too_large")
                parse_order_xml(content, {name.removeprefix("chbOznacObjednavka") for name in selection})
                return ExportResult(count, content)
            finally:
                if progress.get("guid") and not progress.get("complete"):
                    browser_session.send("Browser.cancelDownload", {"guid": progress["guid"], "browserContextId": context_id})
                browser_session.detach()
    except BrowserTimeout:
        raise AtomerOrderSourceError("authentication_failed" if phase == "login" else "timeout") from None
    except BrowserError:
        raise AtomerOrderSourceError("authentication_failed" if phase == "login" else "unexpected_page") from None
    finally:
        for session in guarded:
            session.detach()
        context.unroute("**/*", route_request)


def with_order_session(credentials, action):
    if not isinstance(credentials, dict) or not all(isinstance(credentials.get(key), str) and credentials[key]
                                                   for key in ("username", "password")):
        raise AtomerOrderSourceError("credentials_missing")
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                context = browser.new_context(locale="sk-SK", timezone_id="Europe/Bratislava", service_workers="block")
                return action(context)
            finally:
                browser.close()
    except BrowserError:
        raise AtomerOrderSourceError("source_unavailable") from None


def download_orders(credentials, date_from: date, date_to: date):
    if type(date_from) is not date or type(date_to) is not date or date_from > date_to:
        raise AtomerOrderSourceError("invalid_window")
    return with_order_session(credentials, lambda context: collect(context, credentials, date_from, date_to))


def read_order_html(credentials, order_number):
    if not isinstance(order_number, str) or re.fullmatch(r'[1-9][0-9]{0,19}', order_number) is None:
        raise AtomerOrderSourceError('invalid_order_number')
    return with_order_session(credentials, lambda context: collect(context, credentials, None, None, order_number=order_number))
