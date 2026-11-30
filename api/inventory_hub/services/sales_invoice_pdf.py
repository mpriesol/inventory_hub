"""Print immutable invoice bytes using the Chromium already in the API image."""
from html import escape
import os

from playwright.sync_api import Error as BrowserError, sync_playwright

from inventory_hub.adapters.atomer_invoice_order import BillingOrderError


def label(value):
    return escape(str(value))


def money(value):
    return format(value, '.2f').replace('.', ',')


def address(lines):
    return '<br>'.join(label(value) for value in lines)


def render_html(snapshot, number, *, correction=None):
    issuer = snapshot['issuer']
    buyer = snapshot['buyer']['lines'] + [
        f'{key} {value}' for key, value in snapshot['buyer']['ids'].items()
    ]
    heading = 'Dobropis' if correction else 'Faktúra'
    note = (f'<p>Opravuje faktúru <strong>{label(correction["number"])}</strong> '
            f'z {label(correction["issued_on"])}. {label(correction["reason"])}</p>' if correction else '')
    if replacement := snapshot.get('replaces'):
        note = (f'<p>Nahrádza dobropisovanú faktúru <strong>{label(replacement["number"])}</strong> '
                f'z {label(replacement["issued_on"])}. {label(replacement["reason"])}</p>')
    rows = ''.join(
        f'<tr><td>{label(row["description"])}'
        + (f'<br><small>{label(row["code"])}</small>' if row['code'] else '')
        + '</td>'
        + ''.join(f'<td>{label(value)}</td>' for value in (
            format(row['quantity'].normalize(), 'f').replace('.', ','),
            format(row['unit_net'].normalize(), 'f').replace('.', ','),
            format(row['rate'].normalize(), 'f').replace('.', ',') + ' %',
            money(row['net']), money(row['gross']),
        )) + '</tr>' for row in snapshot['lines'])
    rates = ''.join(f'<tr><td>{label(rate)} %</td><td>{money(net)}</td><td>{money(tax)}</td></tr>'
                     for rate, (net, tax) in snapshot['rates'].items())
    dates = f'<p>Vystavené {label(snapshot["issued_on"])}'
    if not correction:
        dates += (f'<br>Dodané {label(snapshot["delivered_on"])}<br>Splatné {label(snapshot["due_on"])}'
                  f'<br>Objednávka {label(snapshot["order_number"])}')
    dates += '</p>'
    bank = f'<br>IBAN {label(issuer["iban"])}' if issuer.get('iban') and not correction else ''
    return f"""<!doctype html><html lang="sk"><meta charset="utf-8"><title>{heading} {label(number)}</title>
    <style>
    @page {{size: A4; margin: 15mm;}}
    body {{font: 12px "DejaVu Sans", Arial, sans-serif; color: #172129; line-height: 1.42;}}
    h1 {{font-size: 28px; margin: 0 0 10px;}}
    h2 {{font-size: 14px; margin: 0 0 5px;}}
    .parties {{display: grid; grid-template-columns: 1fr 1fr; gap: 22px; margin: 20px 0;}}
    .parties div {{overflow-wrap: anywhere;}}
    table {{width: 100%; border-collapse: collapse; table-layout: auto; margin: 16px 0;}}
    tr {{break-inside: avoid;}}
    th,td {{text-align: right; vertical-align: top; border-bottom: 1px solid #d7dfe4; padding: 6px 5px;}}
    th {{background: #eef2f5;}}
    td:first-child, th:first-child {{text-align: left; overflow-wrap: anywhere;}}
    td:not(:first-child), th:not(:first-child) {{white-space: nowrap;}}
    .summary {{break-inside: avoid; margin-left: auto; width: 54%;}}
    .gross {{font-size: 15px; text-align: right;}}
    </style>
    <h1>{heading} {label(number)}</h1>
    {dates}{note}
    <div class="parties"><div><h2>Dodávateľ</h2>{address((issuer['name'], issuer['street'],
        issuer['postal_code'] + ' ' + issuer['city'], 'Slovensko', 'IČO ' + issuer['company_id'],
        'DIČ ' + issuer['tax_id'], 'IČ DPH ' + issuer['vat_id'], issuer['registry_entry']))}{bank}</div>
    <div><h2>Odberateľ</h2>{address(buyer)}</div></div>
    <table><thead><tr><th>Položka</th><th>Množstvo</th><th>Jedn. bez DPH</th><th>DPH</th>
    <th>Bez DPH</th><th>S DPH</th></tr></thead><tbody>{rows}</tbody></table>
    <div class="summary"><table><thead><tr><th>Sadzba DPH</th><th>Základ v EUR</th><th>DPH v EUR</th>
    </tr></thead><tbody>{rates}</tbody></table>
    <p>Celkom bez DPH {money(snapshot['net'])} EUR<br>DPH spolu {money(snapshot['gross'] - snapshot['net'])} EUR</p>
    <p class="gross"><strong>Celkom {money(snapshot['gross'])} EUR</strong></p></div>
    </html>"""


def render(snapshot, number, *, correction=None):
    html = render_html(snapshot, number, correction=correction)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=os.environ.get(
                'PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH'))
            try:
                page = browser.new_page()
                page.route('**/*', lambda route: route.abort())
                page.set_content(html, wait_until='load', timeout=8000)
                return page.pdf(prefer_css_page_size=True, print_background=True)
            finally:
                browser.close()
    except BrowserError:
        raise BillingOrderError('pdf_failed') from None
