"""The product library: which catalogue or spec sheet to send (S-132). Never contains a price.

Each document is a PDF: your own file if its link is in DOCUMENT_URLS (backend/fake_data.py), else a demo PDF made
here from PRODUCT_SHEETS. The demo PDFs are sent as files with the agent's reply (on the page and in Telegram).
"""

import re
from datetime import date
from pathlib import Path

from backend import fake_data as fd
from backend.core import pdf

BASE_URL = "http://localhost:8081"  # server.py sets this to its own address
FILE_DIR: Path | None = None        # server.py: where the demo PDFs are written (data/catalogue)


def _library() -> dict[str, dict]:
    docs = {"catalogue": {"id": "catalogue", "title": "Full catalogue", "lines": list(fd.CATALOGUE)}}
    for line in fd.CATALOGUE:
        name = line.split(" - ")[0]
        doc_id = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        docs[doc_id] = {"id": doc_id, "title": f"{name} spec sheet", "lines": [line]}
    return docs


LIBRARY = _library()


def _words(text: str) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z]{3,}", text.lower())} - {"inch", "pipe", "water"}


def matching_lines(text: str) -> list[str]:
    """Catalogue lines that share a product word with the text."""
    wanted = _words(text)
    return [line for line in fd.CATALOGUE if wanted & _words(line)]


def matching(text: str) -> list[dict]:
    lines = matching_lines(text)
    return [d for d in LIBRARY.values() if d["id"] != "catalogue" and d["lines"][0] in lines]


def link(doc: dict) -> str:
    return fd.DOCUMENT_URLS.get(doc["id"]) or f"{BASE_URL}/docs/{doc['id']}"


def own_file(doc: dict) -> bool:
    """True when the business gave its own link for this document."""
    return bool(fd.DOCUMENT_URLS.get(doc["id"]))


def links_text(docs: list[dict]) -> str:
    """For the reply: demo PDFs go with the message as files; the business's own documents as links."""
    attached = [d["title"] for d in docs if not own_file(d) and FILE_DIR]
    linked = [f"{d['title']}: {link(d)}" for d in docs if own_file(d) or not FILE_DIR]
    parts = ([f"the PDF {' and '.join(attached)} (attached to this message as file{'s' if len(attached) > 1 else ''})"] if attached else []) + linked
    return "; ".join(parts)


def files(docs: list[dict]) -> list[dict]:
    """The demo PDFs that go with a reply, as files for a message."""
    if not FILE_DIR:
        return []
    FILE_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for d in docs:
        if own_file(d):
            continue
        path = FILE_DIR / f"{d['id']}.pdf"
        path.write_bytes(pdf_of(d["id"]))
        out.append({"path": str(path), "name": f"{d['title']}.pdf", "type": "document"})
    return out


# --- the demo PDFs ------------------------------------------------------------------------

def _sheet(p: pdf.Page, y: float, sheet: dict, compact: bool = False) -> float:
    """One product: title, table, features. Returns where the next thing can start."""
    left, right = pdf.MARGIN, pdf.W - pdf.MARGIN
    if y < 330:
        p.new_page()
        y = pdf.H - pdf.MARGIN
    p.text(left, y, sheet["title"], 15 if compact else 18, bold=True)
    p.text(left, y - 17, sheet["subtitle"], 10, gray=True)
    p.text(right, y, f"Standard: {sheet['standard']}", 9, right=True)
    y -= 42
    cols = sheet["columns"]
    width = (right - left) / len(cols)
    p.box(left - 4, y - 6, right - left + 8, 20)
    for n, c in enumerate(cols):
        p.text(left + n * width, y, c, 9, bold=True)
    y -= 20
    for row in sheet["rows"]:
        for n, value in enumerate(row):
            p.text(left + n * width, y, value, 9.5)
        y -= 16
    p.line(left, y + 8, right, y + 8)
    y -= 12
    p.text(left, y, "Features", 10, bold=True)
    y -= 15
    for f in sheet["features"]:
        p.text(left + 8, y, f"- {f}", 9.5)
        y -= 14
    for label in ("uses", "packing"):
        y -= 4
        p.text(left, y, f"{label.title()}: {sheet[label]}", 9.5)
        y -= 14
    return y - 22


def _footer(p: pdf.Page):
    p.text(pdf.MARGIN, pdf.MARGIN, f"{fd.BUSINESS['name']}, {fd.BUSINESS['city']}. Prices and stock: ask our sales team "
                                   "on WhatsApp. Demo document made for testing.", 8, gray=True)


def pdf_of(doc_id: str) -> bytes:
    """A spec sheet, or the full catalogue ("catalogue"). Raises KeyError for an unknown id."""
    doc = LIBRARY[doc_id]
    p = pdf.Page()
    top = pdf.H - pdf.MARGIN
    p.text(pdf.MARGIN, top, fd.BUSINESS["name"], 11, bold=True)
    p.text(pdf.W - pdf.MARGIN, top, "PRODUCT CATALOGUE" if doc_id == "catalogue" else "SPECIFICATION SHEET", 9, bold=True, right=True)
    p.line(pdf.MARGIN, top - 10, pdf.W - pdf.MARGIN, top - 10)
    y = top - 40
    if doc_id == "catalogue":
        p.text(pdf.MARGIN, y, "Pipes, fittings and water tanks", 22, bold=True)
        p.text(pdf.MARGIN, y - 22, f"{fd.BUSINESS['city']} · {date.today():%B %Y}", 11, gray=True)
        y -= 50
        for n, line in enumerate(fd.CATALOGUE, 1):
            p.text(pdf.MARGIN, y, f"{n}. {line}", 10.5)
            y -= 16
        y -= 20
        for sheet in fd.PRODUCT_SHEETS.values():
            y = _sheet(p, y, sheet, compact=True)
    else:
        sheet = fd.PRODUCT_SHEETS.get(doc_id)
        if sheet:
            _sheet(p, y, sheet)
        else:  # a product without a sheet: its catalogue line
            p.text(pdf.MARGIN, y, doc["title"], 18, bold=True)
            p.text(pdf.MARGIN, y - 24, doc["lines"][0], 10.5)
    for page in range(len(p.pages)):
        p.pages[page], p.pages[-1] = p.pages[-1], p.pages[page]
        _footer(p)
        p.pages[page], p.pages[-1] = p.pages[-1], p.pages[page]
    return p.bytes(f"{fd.BUSINESS['name']} - {doc['title']}")
