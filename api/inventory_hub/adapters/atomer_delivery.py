"""Publish only reviewed catalogue fields or append a Hub reference to one xTrek order."""

import re
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from inventory_hub.adapters import atomer_orders as native


class DeliveryError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def one(locator):
    if locator.count() != 1:
        raise DeliveryError("field_missing")
    return locator


def get_page(page, url):
    page.goto(url, wait_until="domcontentloaded")
    native.check_shop(page)


def catalog_row(page, job):
    code = job["code"]
    get_page(
        page,
        native.ADMIN
        + "?"
        + urlencode(
            {"modul": "eshop-tovar-kategorie", "akcia": "hladaj", "catalog": code, "btn-search": "Hľadať"}
        ),
    )
    codes = page.locator('.ed-editable[rel*="btnUpravKatalogoveCislo"]')
    exact = codes.filter(has_text=re.compile(r"^\s*" + re.escape(code) + r"\s*$"))
    parent_id = None
    if job.get("parent"):
        parent = codes.filter(has_text=re.compile(r"^\s*" + re.escape(job["parent"]) + r"\s*$"))
        parent_row = one(parent).locator("xpath=ancestor::tr[1]")
        match = re.fullmatch(r"tr_parent_([1-9][0-9]*)", parent_row.get_attribute("id") or "")
        if not match:
            raise DeliveryError("identity_changed")
        parent_id = match.group(1)
        if not exact.count() or not exact.first.is_visible():
            one(parent_row.locator('a[id^="link_parent_"]')).click()
            exact.first.wait_for(state="visible")
    target = one(exact)
    remote = parse_qs(target.get_attribute("rel") or "").get("id_item", [])
    if len(remote) != 1 or not re.fullmatch(r"[1-9][0-9]*", remote[0]):
        raise DeliveryError("identity_changed")
    row = target.locator("xpath=ancestor::tr[1]")
    if parent_id and "tab_parent_" + parent_id not in (row.get_attribute("class") or "").split():
        raise DeliveryError("identity_changed")

    def field(action):
        return one(row.locator('[rel*="' + action + '"][rel$="id_item=' + remote[0] + '"]'))

    if job.get("ean") and field("btnUpravEAN").inner_text().strip() != job["ean"]:
        raise DeliveryError("identity_changed")
    return field, remote[0]


def label_value(node):
    return " ".join(node.inner_text().split())


def visible_field(field):
    title = (field.get_attribute("title") or "").strip().casefold()
    classes = (field.get_attribute("class") or "").split()
    if title == "viditeľný" or title == "neviditeľný":
        return title == "viditeľný"
    if "tovar-visible" in classes and ("on" in classes) != ("off" in classes):
        return "on" in classes
    raise DeliveryError("field_missing")


def catalog(page, job, verify_only):
    def read():
        field, native_id = catalog_row(page, job)
        values = {}
        if "availability" in job["after"]:
            values["availability"] = label_value(field("btnUpravDodaciuDobu"))
        if "visibility" in job["after"]:
            values["visibility"] = visible_field(field("btnUpravViditelnost"))
        return field, native_id, values

    field, native_id, observed = read()
    if observed == job["after"]:
        return
    if verify_only:
        raise DeliveryError("not_observed")
    for key, value in observed.items():
        if value not in (job["before"][key], job["after"][key]):
            raise DeliveryError("remote_changed")
    # Single-field editors preserve other attributes, stock, prices and sibling variants.
    if "availability" in observed and observed["availability"] != job["after"]["availability"]:
        field("btnUpravDodaciuDobu").click()
        choice = one(page.locator("select[name=ajax_value]:visible"))
        form = choice.locator("xpath=ancestor::form[1]")
        if (
            one(form.locator("[name=ajax_id_item]")).input_value() != native_id
            or one(form.locator("[name=ajax_edit_action]")).input_value() != "btnUpravDodaciuDobu"
            or form.locator("[name=ajax_nastavenia_variant]:checked").count()
        ):
            raise DeliveryError("identity_changed")
        label = job["after"]["availability"]
        options = choice.locator("option").filter(has_text=re.compile(r"^\s*" + re.escape(label) + r"\s*$"))
        choice.select_option(value=one(options).evaluate("(o) => o.value"))
        one(form.locator("input[name=btnSaveEditable]:visible")).click()
        choice.wait_for(state="hidden")
        field, _, observed = read()
        if observed["availability"] != label:
            raise DeliveryError("not_observed")
    if "visibility" in observed and observed["visibility"] != job["after"]["visibility"]:
        toggle = field("btnUpravViditelnost")
        old = visible_field(toggle)
        if old == job["before"]["visibility"]:
            cls, title, el = (
                toggle.get_attribute("class"),
                toggle.get_attribute("title"),
                toggle.element_handle(),
            )
            toggle.click()
            page.wait_for_function(
                "(e) => !e.el.isConnected || e.el.title !== e.title || e.el.className !== e.cls",
                arg={"el": el, "title": title, "cls": cls},
                timeout=6000,
            )
    if read()[2] != job["after"]:
        raise DeliveryError("not_observed")


def order_note(page, job, verify_only):
    number = job["order"]
    url = native.ORDERS + "&id_order=" + number
    marker = job["note"]

    def observed():
        get_page(page, url)
        heading = one(page.locator(".detailObjednavky .hlavicka .cislo")).inner_text()
        if re.findall(r"(?<!\d)\d+(?!\d)", heading) != [number]:
            raise DeliveryError("identity_changed")
        note = one(
            page.locator(
                '[rel="ajaxeditaction=btnUpravDetailNoteAdmin&modul=eshop-objednavky&id_item='
                + number
                + '"]'
            )
        )
        return re.search(re.escape(marker) + r"(?![0-9A-Za-z/_-])", note.inner_text()) is not None

    if observed():
        return
    if verify_only:
        raise DeliveryError("not_observed")
    box_name = "chbOznacObjednavka" + number
    if not page.locator('input[name="' + box_name + '"]').count():
        # The detail page can show only the latest page's selection boxes.
        one(page.get_by_role("link", name="hľadať objednávku", exact=True)).click()
        native.check_shop(page)
        field = one(page.locator("input#id_order_search"))
        field.fill(number)
        one(
            field.locator("xpath=ancestor::form[1]").get_by_role("button", name="Hľadať", exact=True)
        ).click()
        native.check_shop(page)
    form = one(page.locator("form#formularAkcii"))
    if form.locator('input[name^="chbOznacObjednavka"]:checked').count():
        raise DeliveryError("identity_changed")
    one(form.locator('input[name="' + box_name + '"]')).check()
    action = one(form.locator("#cbAkcii"))
    action.select_option(label="doplniť text do internej poznámky...")
    overwrite = one(form.locator("#chbPrepis"))
    if overwrite.is_checked() or form.locator('input[name^="chbOznacObjednavka"]:checked').count() != 1:
        raise DeliveryError("identity_changed")
    one(form.locator("textarea[name=tbNotation]:visible")).fill(marker)
    one(form.get_by_role("button", name="Potvrdiť", exact=True).filter(visible=True)).click()
    page.wait_for_load_state("domcontentloaded")
    if not observed():
        raise DeliveryError("not_observed")


def apply(context, credentials, job, verify_only):
    page = context.new_page()
    page.set_default_timeout(10000)
    phase = "login"
    login_sent = False

    def gate(route):
        nonlocal login_sent
        r = route.request
        if not native.same_origin(r.url):
            return route.abort()
        if r.method == "POST" and phase == "login":
            if r.url != native.LOGIN or login_sent:
                return route.abort()
            login_sent = True
        if r.method not in ("POST", "GET") or (
            r.method == "POST" and phase != "login" and not urlsplit(r.url).path.startswith("/admin/")
        ):
            return route.abort()
        return route.fallback()

    context.route("**/*", gate)

    def redirect(url, method, status, location):
        dest = urljoin(url, location or "")
        return (
            bool(location)
            and native.same_origin(dest)
            and urlsplit(dest).path in native.ADMIN_PATHS
            and not (method == "POST" and status in (307, 308))
        )

    stop = native.guard_redirects(context, page, redirect)
    try:
        username, password, submit = native.login_fields(page)
        username.fill(credentials["username"])
        password.fill(credentials["password"])
        submit.click()
        if not login_sent or password.count():
            raise DeliveryError("credentials")
        native.check_shop(page)
        phase = "work"
        if job["kind"] == "note":
            order_note(page, job, verify_only)
        else:
            catalog(page, job, verify_only)
    finally:
        stop.detach()
        context.unroute("**/*", gate)
        page.close()


def send(credentials, job, verify_only=False):
    return native.with_order_session(credentials, lambda ctx: apply(ctx, credentials, job, verify_only))
