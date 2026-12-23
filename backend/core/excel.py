"""Reads Excel (.xlsx) and CSV files, and writes simple .xlsx files. Standard library only.

read(name, data) -> {sheet name: [row, ...]}, a row being a list of cell values:
str, int/float, date, or None for an empty cell. Dates are real dates when the cell is formatted as a
date in Excel. Old .xls files are not read: save them as .xlsx (Excel: File > Save As).
"""

import csv
import io
import re
import zipfile
from datetime import date, datetime, timedelta
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

MAX_UNPACKED = 60 * 1024 * 1024  # an .xlsx is a zip: refuse one that unpacks to more than this
MAX_ROWS = 50_000
EXCEL_DAY0 = date(1899, 12, 30)   # Excel day 1 is 1 Jan 1900 (with Excel's leap-year bug, day 0 lands here)
_DATE_FORMATS = set(range(14, 23)) | {45, 46, 47}  # Excel's own date and time formats


class ExcelError(ValueError):
    pass


def read(name: str, data: bytes) -> dict[str, list[list]]:
    low = name.lower()
    if low.endswith(".csv"):
        return {"Sheet1": _read_csv(data)}
    if low.endswith((".xlsx", ".xlsm")):
        return _read_xlsx(data)
    if low.endswith(".xls"):
        raise ExcelError("This is an old .xls file. Open it in Excel and use File > Save As > Excel Workbook (.xlsx).")
    raise ExcelError("Upload an Excel file (.xlsx) or a CSV file.")


# --- CSV ----------------------------------------------------------------------------------------

def _read_csv(data: bytes) -> list[list]:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rows = []
    for row in csv.reader(io.StringIO(text), dialect):
        rows.append([c.strip() or None for c in row])
        if len(rows) > MAX_ROWS:
            raise ExcelError(f"The file has more than {MAX_ROWS} rows.")
    return rows


# --- XLSX ---------------------------------------------------------------------------------------

def _xml(z: zipfile.ZipFile, path: str):
    raw = z.read(path)
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:  # a normal Excel file never has these
        raise ExcelError("This file does not look like a normal Excel file.")
    return ET.fromstring(raw)


def _text(node) -> str:
    """All the text of a shared string or inline string (rich text has several pieces)."""
    return "".join(t.text or "" for t in node.iter() if t.tag.endswith("}t"))


def _col(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group():
        n = n * 26 + ord(ch) - 64
    return n - 1


def _date_styles(z: zipfile.ZipFile) -> set[int]:
    """Which cell styles show a date."""
    if "xl/styles.xml" not in z.namelist():
        return set()
    root = _xml(z, "xl/styles.xml")
    custom = set()
    for f in root.iter():
        if f.tag.endswith("}numFmt"):
            code = re.sub(r'"[^"]*"|\[[^\]]*\]', "", f.get("formatCode", "")).lower()
            if re.search(r"[dy]", code) or re.search(r"m{3,}", code):
                custom.add(int(f.get("numFmtId")))
    xfs = next((x for x in root if x.tag.endswith("}cellXfs")), None)
    if xfs is None:
        return set()
    return {n for n, xf in enumerate(xfs) if int(xf.get("numFmtId", 0)) in _DATE_FORMATS | custom}


def _read_xlsx(data: bytes) -> dict[str, list[list]]:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ExcelError("This file is not a valid Excel (.xlsx) file.") from None
    with z:
        if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
            raise ExcelError("This Excel file is too large.")
        names = z.namelist()
        if "xl/workbook.xml" not in names:
            raise ExcelError("This file is not a valid Excel (.xlsx) file.")
        shared = [_text(si) for si in _xml(z, "xl/sharedStrings.xml")] if "xl/sharedStrings.xml" in names else []
        dates = _date_styles(z)
        rels = {r.get("Id"): r.get("Target") for r in _xml(z, "xl/_rels/workbook.xml.rels")}
        sheets = {}
        for s in _xml(z, "xl/workbook.xml").iter():
            if not s.tag.endswith("}sheet"):
                continue
            rid = next((v for k, v in s.attrib.items() if k.endswith("}id")), None)
            target = rels.get(rid, "")
            path = target.lstrip("/") if target.startswith("/") else "xl/" + target
            if path in names:
                sheets[s.get("name")] = _read_sheet(_xml(z, path), shared, dates)
        return sheets


def _read_sheet(root, shared: list[str], dates: set[int]) -> list[list]:
    rows: list[list] = []
    for r in root.iter():
        if not r.tag.endswith("}row"):
            continue
        number = int(r.get("r") or len(rows) + 1)
        if number > MAX_ROWS:
            raise ExcelError(f"A sheet has more than {MAX_ROWS} rows.")
        while len(rows) < number - 1:  # empty rows are left out of the file
            rows.append([])
        row: list = []
        for c in r:
            if not c.tag.endswith("}c"):
                continue
            index = _col(c.get("r")) if c.get("r") else len(row)
            while len(row) < index:
                row.append(None)
            row.append(_cell(c, shared, dates))
        rows.append(row)
    return rows


def _cell(c, shared: list[str], dates: set[int]):
    kind = c.get("t", "n")
    v = next((x for x in c if x.tag.endswith("}v")), None)
    value = v.text if v is not None else None
    if kind == "inlineStr":
        node = next((x for x in c if x.tag.endswith("}is")), None)
        return (_text(node).strip() or None) if node is not None else None
    if value is None:
        return None
    if kind == "s":
        return shared[int(value)].strip() or None
    if kind in ("str", "e"):
        return value.strip() or None
    if kind == "b":
        return value == "1"
    number = float(value)
    if int(c.get("s", 0)) in dates:
        return (datetime.combine(EXCEL_DAY0, datetime.min.time()) + timedelta(days=number)).date()
    return int(number) if number.is_integer() else number


# --- writing ------------------------------------------------------------------------------------

def _colname(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def write(sheets: dict[str, list[list]], widths: dict[str, list[int]] | None = None) -> bytes:
    """A simple .xlsx: the first row of each sheet is bold. Dates are real Excel dates (dd-mm-yyyy)."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        names = list(sheets)
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="xml" ContentType="application/xml"/>'
                   '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                   '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
                   + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                             for i in range(1, len(names) + 1)) + "</Types>")
        z.writestr("_rels/.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                   "</Relationships>")
        z.writestr("xl/workbook.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                   'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
                   + "".join(f'<sheet name="{escape(n)}" sheetId="{i}" r:id="rId{i}"/>' for i, n in enumerate(names, 1))
                   + "</sheets></workbook>")
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                             f'Target="worksheets/sheet{i}.xml"/>' for i in range(1, len(names) + 1))
                   + f'<Relationship Id="rId{len(names) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
                   "</Relationships>")
        z.writestr("xl/styles.xml",
                   '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                   '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                   '<numFmts count="1"><numFmt numFmtId="164" formatCode="dd\\-mm\\-yyyy"/></numFmts>'
                   '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
                   '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
                   '<borders count="1"><border/></borders>'
                   '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
                   '<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
                   '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
                   '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
                   "</styleSheet>")
        for i, name in enumerate(names, 1):
            cols = "".join(f'<col min="{c}" max="{c}" width="{w}" customWidth="1"/>'
                           for c, w in enumerate((widths or {}).get(name, []), 1))
            body = []
            for r, row in enumerate(sheets[name], 1):
                cells = []
                for c, v in enumerate(row):
                    ref = f"{_colname(c)}{r}"
                    bold = ' s="2"' if r == 1 else ""
                    if v is None or v == "":
                        continue
                    if isinstance(v, bool):
                        cells.append(f'<c r="{ref}" t="b"{bold}><v>{int(v)}</v></c>')
                    elif isinstance(v, date):
                        cells.append(f'<c r="{ref}" s="1"><v>{(v - EXCEL_DAY0).days}</v></c>')
                    elif isinstance(v, (int, float)):
                        cells.append(f'<c r="{ref}"{bold}><v>{v}</v></c>')
                    else:
                        cells.append(f'<c r="{ref}" t="inlineStr"{bold}><is><t xml:space="preserve">{escape(str(v))}</t></is></c>')
                body.append(f'<row r="{r}">{"".join(cells)}</row>')
            z.writestr(f"xl/worksheets/sheet{i}.xml",
                       '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                       '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                       + (f"<cols>{cols}</cols>" if cols else "") + f'<sheetData>{"".join(body)}</sheetData></worksheet>')
    return out.getvalue()
