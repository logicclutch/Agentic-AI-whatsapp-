"""PDF files, standard library only.

- Page: draws text and lines on A4 pages and gives back the bytes of a simple PDF.
- statement(): the "statement of outstanding invoices" sent with a payment reminder.
- invoice_of(): which invoice an uploaded PDF belongs to: by its file name, else by the text inside it.
"""

import re
import zlib
from datetime import date
from decimal import Decimal

W, H = 595, 842  # A4 in points
MARGIN = 50


def _clean(text: str) -> str:
    """The built-in PDF fonts know only Western letters: ₹ becomes Rs., other scripts become ?."""
    text = str(text).replace("₹", "Rs. ").replace("–", "-").replace("—", "-").replace("•", "-")
    text = text.encode("cp1252", "replace").decode("cp1252")
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _width(text: str, size: float) -> float:
    """About how wide Helvetica text is (good enough to right-align numbers)."""
    return sum(0.278 if c in " .,;:il1|'!()[]" else 0.556 if c.isdigit() or c.islower() else 0.667 for c in text) * size


class Page:
    def __init__(self):
        self.pages: list[list[str]] = [[]]

    def new_page(self):
        self.pages.append([])

    def text(self, x, y, s, size=10, bold=False, right=False, gray=False):
        if right:
            x -= _width(str(s).replace("₹", "Rs. "), size)
        color = "0.4 g " if gray else ""
        self.pages[-1].append(f"BT {color}/{'F2' if bold else 'F1'} {size} Tf {x:.1f} {y:.1f} Td ({_clean(s)}) Tj ET"
                              + (" 0 g" if gray else ""))

    def line(self, x1, y1, x2, y2, width=0.6):
        self.pages[-1].append(f"{width} w {x1:.1f} {y1:.1f} m {x2:.1f} {y2:.1f} l S")

    def box(self, x, y, w, h, gray=0.94):
        self.pages[-1].append(f"{gray} g {x:.1f} {y:.1f} {w:.1f} {h:.1f} re f 0 g")

    def bytes(self, title: str = "") -> bytes:
        objects: list[bytes] = []
        n_pages = len(self.pages)
        # 1 catalog, 2 pages, 3 font, 4 bold font, 5 info, then a page and its content for each page
        kids = " ".join(f"{6 + 2 * i} 0 R" for i in range(n_pages))
        objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
        objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode())
        objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
        objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
        objects.append(f"<< /Title ({_clean(title)}) /Producer (Agent Console) >>".encode("cp1252", "replace"))
        for i, ops in enumerate(self.pages):
            stream = "\n".join(ops).encode("cp1252", "replace")
            objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {W} {H}] "
                           f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {7 + 2 * i} 0 R >>".encode())
            objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode() + stream + b"\nendstream")
        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for n, obj in enumerate(objects, 1):
            offsets.append(len(out))
            out += f"{n} 0 obj\n".encode() + obj + b"\nendobj\n"
        xref = len(out)
        out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
        out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
        out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 5 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
        return bytes(out)


def _money(amount) -> str:
    """Indian grouping: 1,20,000.00"""
    a = Decimal(amount).quantize(Decimal("0.01"))
    whole, paise = f"{a:.2f}".split(".")
    sign, whole = ("-", whole[1:]) if whole.startswith("-") else ("", whole)
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        head = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head)
        whole = f"{head},{tail}"
    return f"{sign}Rs. {whole}.{paise}"


def statement(business: dict, customer: dict, invoices: list[dict], on: date, link: str | None = None,
              copies: list[str] = (), source: str = "") -> bytes:
    """invoices: [{"ref", "date", "due", "amount" (still due), "days" (overdue; minus = not due yet)}]."""
    p = Page()
    y = H - MARGIN
    p.text(MARGIN, y, business.get("name", ""), 16, bold=True)
    if business.get("city"):
        p.text(MARGIN, y - 16, business["city"], 9, gray=True)
    p.text(W - MARGIN, y, "STATEMENT OF OUTSTANDING INVOICES", 10, bold=True, right=True)
    p.text(W - MARGIN, y - 14, f"Date: {on:%d-%m-%Y}", 9, right=True)
    y -= 50
    p.line(MARGIN, y, W - MARGIN, y)
    y -= 20
    p.text(MARGIN, y, "To", 9, gray=True)
    p.text(MARGIN, y - 14, customer.get("name", ""), 11, bold=True)
    if customer.get("contact") and customer.get("contact") != customer.get("name"):
        p.text(MARGIN, y - 28, f"Kind attention: {customer['contact']}", 9)
    y -= 56

    cols = [(MARGIN, "Invoice", False), (MARGIN + 130, "Invoice date", False), (MARGIN + 220, "Due date", False),
            (MARGIN + 310, "Status", False), (W - MARGIN, "Amount due", True)]

    def header(y):
        p.box(MARGIN - 4, y - 6, W - 2 * MARGIN + 8, 20)
        for x, label, right in cols:
            p.text(x, y, label, 9, bold=True, right=right)
        return y - 22

    y = header(y)
    total = Decimal(0)
    for i in invoices:
        if y < MARGIN + 120:
            p.new_page()
            y = header(H - MARGIN)
        days = i["days"]
        status = f"{days} days overdue" if days > 1 else "1 day overdue" if days == 1 else "due today" if days == 0 else f"due in {-days} days"
        for (x, _, right), value in zip(cols, [i["ref"], f"{i['date']:%d-%m-%Y}", f"{i['due']:%d-%m-%Y}", status, _money(i["amount"])]):
            p.text(x, y, value, 9.5, right=right)
        total += Decimal(i["amount"])
        y -= 18
    p.line(MARGIN, y + 8, W - MARGIN, y + 8)
    y -= 8
    p.text(cols[3][0], y, "Total due", 11, bold=True)
    p.text(W - MARGIN, y, _money(total), 11, bold=True, right=True)
    y -= 36
    if link:
        p.text(MARGIN, y, "Pay online in one tap:", 9.5, bold=True)
        p.text(MARGIN, y - 14, link, 9.5)
        y -= 34
    if business.get("bank_details"):
        p.text(MARGIN, y, "Bank transfer:", 9.5, bold=True)
        p.text(MARGIN, y - 14, business["bank_details"], 9)
        y -= 34
    if copies:
        p.text(MARGIN, y, f"Invoice copies sent with this message: {', '.join(copies)}", 9)
        y -= 20
    p.text(MARGIN, y, "If you have already paid, please share the UTR / cheque number so we can match it.", 9)
    p.text(MARGIN, MARGIN, f"Figures from our accounts{f' ({source})' if source else ''}. This is a statement, not a tax invoice.",
           8, gray=True)
    return p.bytes(f"Statement for {customer.get('name', '')}")


# --- which invoice is this PDF? ------------------------------------------------------------------

def _pattern(ref: str):
    """INV-102 also matches "INV 102", "inv_102" and "INV102", but not "INV-1020"."""
    chunks = re.findall(r"[A-Za-z0-9]+", ref)
    if not chunks:
        return None
    return re.compile(r"(?<![A-Za-z0-9])" + r"[^A-Za-z0-9]{0,3}".join(map(re.escape, chunks)) + r"(?![A-Za-z0-9])", re.I)


def _found(text: str, refs: list[str]) -> list[str]:
    hits = [r for r in refs if (pat := _pattern(r)) and pat.search(text)]
    # "INV-102" and "102" both match "INV-102.pdf": the longer, more exact one wins
    best = max((len(re.sub(r"[^A-Za-z0-9]", "", r)) for r in hits), default=0)
    return [r for r in hits if len(re.sub(r"[^A-Za-z0-9]", "", r)) == best]


def text_of(data: bytes, limit: int = 5_000_000) -> str:
    """The readable text of a simple PDF (good enough to find an invoice number; not a full reader)."""
    pieces = []
    for m in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, re.S):
        raw = m.group(1)
        try:
            d = zlib.decompressobj()
            raw = d.decompress(raw, limit)
        except zlib.error:
            pass
        pieces += [s.decode("latin-1") for s in re.findall(rb"\(((?:\\.|[^\\)])*)\)", raw)]
        pieces += [bytes.fromhex(h.decode()).decode("latin-1", "replace")
                   for h in re.findall(rb"<([0-9A-Fa-f]{4,})>", raw) if len(h) % 2 == 0][:2000]
        if sum(map(len, pieces)) > limit:
            break
    return " ".join(pieces)


def invoice_of(filename: str, data: bytes, refs: list[str]) -> tuple[str | None, str]:
    """(the invoice number, how it was found) or (None, why not)."""
    stem = re.sub(r"\.pdf$", "", filename, flags=re.I)
    hits = _found(stem, refs)
    if len(hits) == 1:
        return hits[0], "file name"
    if len(hits) > 1:
        return None, f"the file name fits several invoices ({', '.join(hits[:4])})"
    hits = _found(text_of(data), refs)
    if len(hits) == 1:
        return hits[0], "text in the PDF"
    if len(hits) > 1:
        return None, f"the PDF mentions several invoices ({', '.join(hits[:4])}): rename the file to its invoice number"
    return None, "no invoice number found: rename the file to the invoice number, e.g. INV-102.pdf"
