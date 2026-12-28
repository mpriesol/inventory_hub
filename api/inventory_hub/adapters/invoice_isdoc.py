"""Read a single bounded ISDOC original from a supplier PDF."""
import io

from lxml import etree
from pypdf import PdfReader

from inventory_hub.adapters.sk_profi_bike_invoice import InvoiceParseError


NAMESPACE = "http://isdoc.cz/namespace/2013"
NS = {"i": NAMESPACE}
MAX_ISDOC = 10 * 1024 * 1024


def read_invoice(content):
    if not content or len(content) > MAX_ISDOC:
        raise ValueError("Invalid ISDOC size")
    tree = etree.parse(io.BytesIO(content), etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False))
    root = tree.getroot()
    if tree.docinfo.doctype or root.tag != f"{{{NAMESPACE}}}Invoice":
        raise ValueError("Unsupported ISDOC")
    return root


def extract_pdf(content, supplier, *, optional=False):
    if not content.startswith(b"%PDF-") or len(content) > 20 * 1024 * 1024:
        raise InvoiceParseError(f"Očakáva sa pôvodné PDF {supplier} s vloženým ISDOC do 20 MB.")
    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted or not 1 <= len(reader.pages) <= 50:
            raise ValueError("Unsupported PDF")
        attachments = [data for name, values in reader.attachments.items()
                       if name.lower().endswith(".isdoc") for data in values]
        if optional and not attachments:
            return None
        if len(attachments) != 1 or len(attachments[0]) > MAX_ISDOC:
            raise ValueError("One ISDOC required")
    except Exception:
        raise InvoiceParseError(
            f"PDF {supplier} neobsahuje jeden čitateľný ISDOC. Nahrajte pôvodnú faktúru; obrazový sken nie je podporovaný."
        ) from None
    return attachments[0]


def fields(node, path):
    return node.findall("/".join("i:" + part for part in path.split("/")), NS)


def field(node, path, *, optional=False, allow_empty=False):
    found = fields(node, path)
    if not found and optional:
        return ""
    if len(found) != 1:
        raise ValueError("Missing or ambiguous field: " + path)
    value = (found[0].text or "").strip()
    if not value and not allow_empty:
        raise ValueError("Empty field: " + path)
    return value
