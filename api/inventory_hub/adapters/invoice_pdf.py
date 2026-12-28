"""Dispatch validated supplier originals across upload and receiving."""
from inventory_hub.adapters import (
    activent_invoice, adventure_menu_invoice, ariga_invoice, cyklo_zitny_invoice, gramino_invoice, husky_invoice, lasting_invoice,
    northfinder_invoice, sk_profi_bike_invoice, sloger_invoice, spokey_invoice, summit_trade_invoice,
    ticket_to_the_moon_invoice, total_outdoor_invoice, vavrys_invoice, vertone_invoice, warmpeace_invoice, zookee_invoice,
)


COMPLETABLE_PDFS = frozenset(("summit-trade", "adventure-menu", "northfinder", "activent-365", "vertone", "warmpeace", "total-outdoor",
                              "ticket-to-the-moon", "sloger", "husky", "cyklo-zitny", "sk-profi-bike", "gramino", "spokey"))

PARSERS = {
    "summit-trade": summit_trade_invoice,
    "adventure-menu": adventure_menu_invoice,
    "gramino": gramino_invoice, "spokey": spokey_invoice,
    "sloger": sloger_invoice, "husky": husky_invoice, "cyklo-zitny": cyklo_zitny_invoice,
    "activent-365": activent_invoice, "ariga": ariga_invoice, "lasting": lasting_invoice, "northfinder": northfinder_invoice,
    "sk-profi-bike": sk_profi_bike_invoice, "zookee": zookee_invoice, "vavrys": vavrys_invoice,
    "ticket-to-the-moon": ticket_to_the_moon_invoice,
    "vertone": vertone_invoice, "warmpeace": warmpeace_invoice, "total-outdoor": total_outdoor_invoice,
}


def parse_invoice_pdf(supplier, content):
    return PARSERS[supplier].parse_invoice_pdf(content)


ISDOC_PARSERS = {"lasting": lasting_invoice}


def supports_document(supplier, suffix):
    return (suffix == ".pdf" and supplier in PARSERS) or (suffix == ".isdoc" and supplier in ISDOC_PARSERS)


def parse_document(supplier, suffix, content):
    if suffix == ".isdoc":
        return ISDOC_PARSERS[supplier].parse_isdoc(content)
    return parse_invoice_pdf(supplier, content)
