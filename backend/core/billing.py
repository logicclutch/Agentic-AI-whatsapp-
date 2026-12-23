"""Billing data from an Excel or CSV file: customers, invoices and payments received.

Any billing software can export these (Tally, Busy, Zoho Books, Vyapar, Marg, plain Excel...). Column names are
matched loosely: "Bill No", "Invoice No." and "Voucher No" all mean the invoice number. One workbook can hold three
sheets (Customers, Invoices, Payments), or each can be its own file. Only invoices are required.

parse(sheets) -> {"data": the billing data or None, "errors": [...], "warnings": [...], "summary": {...}}
The data is plain JSON (numbers as strings, dates as yyyy-mm-dd) and is saved in data/billing.json.
Nothing is half-imported: with any error, nothing changes.

Invoice PDFs (copies of the real invoices) are kept in data/invoices/<invoice number>.pdf.
"""

import json
import os
import re
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from backend import fake_data as fd
from backend.core import excel

BUYER_TYPES = {  # what people write -> the ladder used (see LADDERS in fake_data.py)
    "dealer": "dealer", "distributor": "dealer", "wholesaler": "dealer", "stockist": "dealer", "trader": "dealer",
    "retailer": "retailer", "retail": "retailer", "shop": "retailer", "store": "retailer",
    "contractor": "contractor", "builder": "contractor", "project": "contractor", "institution": "contractor",
}
YES = {"yes", "y", "true", "1", "key", "key account", "vip", "✓", "✔", "x"}

FIELDS = {
    "customers": {
        "code": ["customercode", "code", "partycode", "customerid", "id", "ledgercode"],
        "name": ["customer", "customername", "name", "party", "partyname", "partysname", "company", "companyname",
                 "ledger", "ledgername", "buyer", "buyername", "firm", "firmname"],
        "contact": ["contactperson", "contact", "contactname", "person", "owner name", "ownername", "attention"],
        "phone": ["phone", "mobile", "mobileno", "phoneno", "whatsapp", "whatsappno", "whatsappnumber", "mobilenumber",
                  "phonenumber", "contactnumber", "contactno", "cell"],
        "email": ["email", "emailid", "mail", "emailaddress"],
        "credit_days": ["creditdays", "creditperiod", "credit", "paymentterms", "terms", "creditterms", "creditperioddays"],
        "buyer_type": ["buyertype", "type", "customertype", "category", "buyercategory", "customercategory", "group"],
        "key_account": ["keyaccount", "key", "vip", "importantcustomer"],
        "sales_owner": ["salesperson", "salesowner", "salesman", "salesexecutive", "accountmanager", "executive"],
    },
    "invoices": {
        "ref": ["invoiceno", "invoicenumber", "invoice", "billno", "billnumber", "refno", "reference", "voucherno",
                "vchno", "ref", "invno", "docno", "documentno"],
        "customer": ["customer", "customername", "party", "partyname", "partysname", "name", "buyer", "buyername",
                     "ledger", "ledgername", "customercode", "code", "partycode", "company"],
        "date": ["invoicedate", "date", "billdate", "voucherdate", "vchdate", "invdate", "docdate"],
        "amount": ["amount", "invoiceamount", "billamount", "total", "invoicetotal", "totalamount", "grandtotal",
                   "value", "invoicevalue", "billvalue", "netamount"],
        "balance": ["balance", "balancedue", "pending", "pendingamount", "outstanding", "outstandingamount",
                    "amountdue", "dueamount", "unpaid", "unpaidamount", "balanceamount", "closingbalance"],
        "due": ["duedate", "dueon", "paymentduedate"],
    },
    "payments": {
        "customer": ["customer", "customername", "party", "partyname", "partysname", "name", "buyer", "ledger",
                     "ledgername", "customercode", "code", "receivedfrom", "company"],
        "date": ["date", "paymentdate", "receiptdate", "receivedon", "voucherdate", "vchdate", "paidon"],
        "amount": ["amount", "amountreceived", "received", "receiptamount", "paid", "paidamount", "credit"],
        "refs": ["invoiceno", "againstinvoice", "billno", "invoice", "againstbill", "invoicenumber", "billref", "against"],
        "note": ["utr", "reference", "refno", "chequeno", "transactionid", "mode", "narration", "remarks", "utrno"],
    },
}
REQUIRED = {"customers": ["name"], "invoices": ["ref", "customer", "date"], "payments": ["customer", "date", "amount"]}
SHEET_WORDS = {"customers": ("customer", "party", "parties", "buyer", "ledger", "client"),
               "invoices": ("invoice", "bill", "outstanding", "sales", "receivable", "ageing", "aging"),
               "payments": ("payment", "receipt", "collection", "received")}
NAMES = {"customers": "Customers", "invoices": "Invoices", "payments": "Payments"}


def _key(header) -> str:
    return re.sub(r"[^a-z0-9]", "", str(header or "").lower().replace("no.", "no"))


def _norm(name) -> str:
    """For matching a customer written two ways: "M/s. Ramesh Traders " = "ramesh traders"."""
    s = re.sub(r"^\s*m\s*/\s*s\.?\s*", "", str(name or ""), flags=re.I)
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def _columns(row: list, kind: str) -> dict[str, int]:
    found = {}
    for n, cell in enumerate(row):
        k = _key(cell)
        for field, words in FIELDS[kind].items():
            if field not in found and k in words:
                found[field] = n
                break
    return found


def _header(rows: list[list], kind: str) -> tuple[int, dict] | None:
    """The header row may be below a title (reports often start with the company name)."""
    for n, row in enumerate(rows[:15]):
        cols = _columns(row, kind)
        # an invoice needs an amount: the invoice amount, or only what is still pending (a "bills receivable" report)
        if all(f in cols for f in REQUIRED[kind]) and (kind != "invoices" or "amount" in cols or "balance" in cols):
            return n, cols
    return None


def _kind_of(sheet: str, rows: list[list]) -> str | None:
    name = sheet.lower()
    for kind, words in SHEET_WORDS.items():
        if any(w in name for w in words) and _header(rows, kind):
            return kind
    # by the columns: invoices have an invoice number; payments an amount; customers a name
    for kind in ("invoices", "payments", "customers"):
        found = _header(rows, kind)
        if found and (kind != "payments" or "ref" not in _columns(rows[found[0]], "invoices")):
            if kind == "customers" and "amount" in _columns(rows[found[0]], "invoices"):
                continue
            return kind
    return None


# --- values ---------------------------------------------------------------------------------------

def _money(v) -> Decimal:
    if isinstance(v, (int, float)):
        return Decimal(str(v)).quantize(Decimal("0.01"))
    s = str(v).strip()
    negative = s.startswith("-") or s.startswith("(") or s.lower().endswith("cr")
    s = re.sub(r"(?i)rs\.?|inr|₹|dr|cr|[,\s()\-]", "", s)
    try:
        d = Decimal(s).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ValueError(f"{v!r} is not an amount") from None
    return -d if negative else d


_MONTHS = {m: n for n, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _date(v) -> date:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, (int, float)) and 20000 < v < 80000:  # an Excel date number in a cell not formatted as a date
        return excel.EXCEL_DAY0 + timedelta(days=int(v))
    s = str(v).strip()
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ T].*)?", s)
    if m:
        y, mo, d = map(int, m.groups())
        return date(y, mo, d)
    m = re.fullmatch(r"(\d{1,2})[-/. ](\d{1,2}|[A-Za-z]{3,9})[-/. ,]+(\d{2}|\d{4})(?: .*)?", s)
    if m:
        d, mo, y = m.groups()
        mo = int(mo) if mo.isdigit() else _MONTHS.get(mo[:3].lower())
        y = int(y) + (2000 if len(y) == 2 else 0)
        if mo:
            return date(y, mo, int(d))  # Indian order: day first
    m = re.fullmatch(r"([A-Za-z]{3,9})[ -](\d{1,2}),? (\d{4})", s)
    if m and _MONTHS.get(m[1][:3].lower()):
        return date(int(m[3]), _MONTHS[m[1][:3].lower()], int(m[2]))
    raise ValueError(f"{v!r} is not a date (write it like 21-10-2026)")


def _phone(v) -> str | None:
    if v is None:
        return None
    digits = re.sub(r"\D", "", str(int(v)) if isinstance(v, float) else str(v))
    if len(digits) == 10 and digits[0] in "6789":
        return "+91" + digits
    if len(digits) == 11 and digits.startswith("0"):
        return "+91" + digits[1:]
    if len(digits) == 12 and digits.startswith("91"):
        return "+" + digits
    if 8 <= len(digits) <= 15 and str(v).strip().startswith("+"):
        return "+" + digits
    raise ValueError(f"{v!r} is not a mobile number")


def _days(v) -> int | None:
    if v is None:
        return None
    m = re.search(r"\d+", str(v))
    if not m or not 0 <= int(m.group()) <= 365:
        raise ValueError(f"{v!r} is not a number of days (0 to 365)")
    return int(m.group())


def _text(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, (date, datetime)):
        v = v.strftime("%d-%m-%Y")
    s = re.sub(r"\s+", " ", str(v)).strip()
    return s or None


# --- the import --------------------------------------------------------------------------------------

class _Report:
    def __init__(self):
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def error(self, where, text):
        self.errors.append(f"{where}: {text}")

    def warn(self, where, text):
        self.warnings.append(f"{where}: {text}")


def _rows(rows, start, cols):
    for n, row in enumerate(rows[start + 1:], start + 2):
        values = {f: (row[i] if i < len(row) else None) for f, i in cols.items()}
        if all(v is None or str(v).strip() == "" for v in values.values()):
            continue
        first = _text(values.get("customer") or values.get("name") or values.get("ref")) or ""
        if re.fullmatch(r"(?i)(grand )?total|sub ?total|closing balance|opening balance", first):
            continue  # report totals are not customers or invoices
        yield n, values


def parse(sheets: dict[str, list[list]], file_name: str = "", sales_people=None) -> dict:
    sales_people = list(sales_people if sales_people is not None else [n for n, j in fd.STAFF.items() if j == "Sales"])
    report = _Report()
    found: dict[str, tuple[str, list, int, dict]] = {}
    for sheet, rows in sheets.items():
        kind = _kind_of(sheet, rows)
        if kind and kind not in found:
            start, cols = _header(rows, kind)
            found[kind] = (sheet, rows, start, cols)
    if "invoices" not in found:
        report.errors.append("No invoices found. The file needs columns like: Invoice No, Customer, Invoice Date, Amount "
                             "(download the sample Excel to see the layout).")
        return {"data": None, "errors": report.errors, "warnings": [], "summary": {}}

    customers: dict[str, dict] = {}
    by_name: dict[str, str] = {}

    def add_customer(name, where, **extra):
        cid = f"C-{len(customers) + 1:03d}"
        customers[cid] = {"name": name, "contact": extra.pop("contact", None) or name, "phone": None, "email": None,
                          "buyer_type": "dealer", "credit_days": None, "key_account": False, "sales_owner": None,
                          "code": None, **extra}
        by_name[_norm(name)] = cid
        if customers[cid]["code"]:
            by_name[_norm(customers[cid]["code"])] = cid
        return cid

    if "customers" in found:
        sheet, rows, start, cols = found["customers"]
        for n, v in _rows(rows, start, cols):
            where = f"{sheet} row {n}"
            name = _text(v.get("name"))
            if not name:
                report.error(where, "the customer name is empty")
                continue
            if _norm(name) in by_name:
                report.error(where, f"{name} is listed twice")
                continue
            try:
                phone = _phone(v.get("phone"))
            except ValueError as e:
                report.error(where, str(e))
                phone = None
            try:
                credit = _days(v.get("credit_days"))
            except ValueError as e:
                report.error(where, str(e))
                credit = None
            kind_text = (_text(v.get("buyer_type")) or "dealer").lower()
            buyer_type = BUYER_TYPES.get(kind_text) or next((t for w, t in BUYER_TYPES.items() if w in kind_text), None)
            if buyer_type is None:
                report.warn(where, f"buyer type {kind_text!r} is not dealer, retailer or contractor: the dealer reminder ladder is used")
                buyer_type = "dealer"
            owner = _text(v.get("sales_owner"))
            if owner:
                match = next((s for s in sales_people if s.lower() == owner.lower() or s.split()[0].lower() == owner.lower()), None)
                if match is None:
                    report.warn(where, f"sales person {owner!r} is not in your team ({', '.join(sales_people)}): left empty")
                owner = match
            if not phone:
                report.warn(where, f"{name} has no mobile number: reminders can be planned but not sent on WhatsApp")
            add_customer(name, where, contact=_text(v.get("contact")), phone=phone, email=_text(v.get("email")),
                         credit_days=credit, buyer_type=buyer_type, sales_owner=owner,
                         key_account=(_text(v.get("key_account")) or "").lower() in YES, code=_text(v.get("code")))

    invoices: list[dict] = []
    seen: set[str] = set()
    balance_given = "balance" in found["invoices"][3]
    sheet, rows, start, cols = found["invoices"]
    created_without_details = []
    for n, v in _rows(rows, start, cols):
        where = f"{sheet} row {n}"
        ref, who = _text(v.get("ref")), _text(v.get("customer"))
        if not ref:
            report.error(where, "the invoice number is empty")
            continue
        if ref in seen:
            report.error(where, f"invoice {ref} is listed twice")
            continue
        seen.add(ref)
        if not who:
            report.error(where, f"invoice {ref} has no customer")
            continue
        try:
            when = _date(v.get("date")) if v.get("date") is not None else None
            if when is None:
                raise ValueError(f"invoice {ref} has no date")
            raw = v.get("amount") if "amount" in cols else v.get("balance")
            amount = _money(raw) if raw is not None else None
            if amount is None or amount <= 0:
                raise ValueError(f"the amount of {ref} must be more than 0")
            balance = _money(v["balance"]) if v.get("balance") is not None else (Decimal(0) if balance_given else amount)
            if balance < 0 or balance > amount:
                raise ValueError(f"the balance of {ref} ({balance}) must be between 0 and the amount ({amount})")
            due = _date(v["due"]) if v.get("due") is not None else None
            if due and due < when:
                raise ValueError(f"the due date of {ref} is before its invoice date")
        except ValueError as e:
            report.error(where, str(e))
            continue
        if when > date.today() + timedelta(days=1):
            report.warn(where, f"invoice {ref} is dated in the future ({when:%d-%m-%Y})")
        cid = by_name.get(_norm(who))
        if cid is None:
            cid = add_customer(who, where)
            created_without_details.append(who)
        invoices.append({"ref": ref, "customer": cid, "date": when.isoformat(), "amount": str(amount),
                         "paid": str(amount - balance), "due_on": due.isoformat() if due else None})
    if created_without_details:
        names = ", ".join(created_without_details[:5]) + (f" and {len(created_without_details) - 5} more" if len(created_without_details) > 5 else "")
        report.warnings.append(f"{len(created_without_details)} customer(s) are in the invoices but not in a Customers sheet "
                               f"({names}): they have no mobile number and use {fd.DEFAULT_CREDIT_DAYS} days credit and the dealer ladder")
    if not invoices and not report.errors:
        report.errors.append(f"The sheet {sheet!r} has the right columns but no invoices.")

    receipts: list[dict] = []
    if "payments" in found:
        sheet, rows, start, cols = found["payments"]
        for n, v in _rows(rows, start, cols):
            where = f"{sheet} row {n}"
            cid = by_name.get(_norm(_text(v.get("customer"))))
            try:
                if cid is None:
                    raise ValueError(f"customer {_text(v.get('customer'))!r} is not in the customers or invoices")
                amount = _money(v.get("amount"))
                if amount <= 0:
                    raise ValueError("the amount must be more than 0")
                on = _date(v.get("date"))
            except (ValueError, TypeError) as e:
                report.error(where, str(e))
                continue
            refs = [r for r in re.split(r"[,;/ ]+", _text(v.get("refs")) or "") if r]
            receipts.append({"customer": cid, "amount": str(amount), "on": on.isoformat(), "refs": refs,
                             "note": _text(v.get("note"))})

    summary = {
        "customers": len(customers), "invoices": len(invoices),
        "open_invoices": sum(Decimal(i["amount"]) > Decimal(i["paid"]) for i in invoices),
        "owed": str(sum((Decimal(i["amount"]) - Decimal(i["paid"]) for i in invoices), Decimal(0))),
        "payments": len(receipts), "sheets": {k: v[0] for k, v in found.items()},
        "balance_column": balance_given,
    }
    if report.errors:
        return {"data": None, "errors": report.errors, "warnings": report.warnings, "summary": summary}
    data = {"file": file_name, "imported_at": datetime.now().isoformat(timespec="seconds"),
            "customers": customers, "invoices": invoices, "receipts": receipts,
            # with a balance column the invoices are already net of payments: the payments are history only
            "receipts_applied": not balance_given, "baseline": None}
    return {"data": data, "errors": [], "warnings": report.warnings, "summary": summary}


def read_files(files: list[tuple[str, bytes]], sales_people=None) -> dict:
    """One or more files (e.g. customers.csv + invoices.csv), read as one workbook."""
    sheets = {}
    for name, content in files:
        try:
            for sheet, rows in excel.read(name, content).items():
                sheets[f"{name} / {sheet}" if len(files) > 1 or name.lower().endswith(".csv") else sheet] = rows
        except excel.ExcelError as e:
            return {"data": None, "errors": [f"{name}: {e}"], "warnings": [], "summary": {}}
    return parse(sheets, ", ".join(n for n, _ in files), sales_people)


# --- for the Store -----------------------------------------------------------------------------------

def customers_of(data: dict) -> dict[str, dict]:
    return {cid: {**c, "phone": c.get("phone") or ""} for cid, c in data["customers"].items()}


def invoices_of(data: dict) -> list[dict]:
    out = []
    for i in data["invoices"]:
        row = {"ref": i["ref"], "customer": i["customer"], "amount": Decimal(i["amount"]), "date": date.fromisoformat(i["date"])}
        if Decimal(i.get("paid") or 0):
            row["paid"] = Decimal(i["paid"])
        if i.get("due_on"):
            row["due_on"] = date.fromisoformat(i["due_on"])
        out.append(row)
    return out


def receipts_of(data: dict) -> list[dict]:
    return [{"customer": r["customer"], "amount": Decimal(r["amount"]), "on": date.fromisoformat(r["on"]),
             "refs": r.get("refs") or []} for r in data["receipts"]]


# --- files ------------------------------------------------------------------------------------------------

def load(path: Path | None) -> dict | None:
    if not path or not path.exists():
        return None
    return json.loads(path.read_text("utf-8"))


def save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def safe_ref(ref: str) -> str:
    """An invoice number as a file name: INV/2026/102 -> INV_2026_102."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", ref).strip("._")[:80] or "invoice"


# --- the sample file ------------------------------------------------------------------------------------

def sample() -> bytes:
    """An Excel file with the demo customers, invoices and a payment, in the layout the import reads."""
    customers = [["Customer code", "Customer name", "Contact person", "Mobile", "Email", "Credit days",
                  "Buyer type", "Key account", "Sales person"]]
    names = {}
    for n, (cid, c) in enumerate(fd.CUSTOMERS.items(), 1):
        names[cid] = c["name"]
        customers.append([cid, c["name"], c["contact"], c["phone"].removeprefix("+91"), None,
                          c.get("credit_days") or fd.DEFAULT_CREDIT_DAYS, c.get("buyer_type", "dealer"),
                          "Yes" if c.get("key_account") else "No", c.get("sales_owner")])
    invoices = [["Invoice No", "Customer name", "Invoice date", "Amount", "Balance due", "Due date"]]
    for i in fd.INVOICES:
        invoices.append([i["ref"], names[i["customer"]], i["date"], float(i["amount"]), float(i["amount"]), None])
    payments = [["Date", "Customer name", "Amount", "Against invoice", "UTR / reference"],
                [fd.TODAY - timedelta(days=20), names["CUST-02"], 15000.0, "INV-095", "UTR 4471 (example)"]]
    notes = [["How to fill this file"],
             ["Customers: one row per buyer. Mobile is needed to send WhatsApp reminders. Empty credit days = "
              f"{fd.DEFAULT_CREDIT_DAYS} days."],
             ["Buyer type picks the reminder ladder: dealer, retailer or contractor."],
             ["Key account = Yes: firm reminders always wait for the owner's approval."],
             ["Invoices: every unpaid invoice (paid ones too, if you want the DSO number to be right)."],
             ["Balance due = what is still unpaid. Leave the Due date empty to use invoice date + credit days."],
             ["Payments: money received (for 'amount recovered' and to check promises). Optional."],
             ["Column names may differ (Bill No, Party Name, Pending Amount...): the import understands the usual ones."],
             ["Export from your billing software, copy into this layout, or upload its own export as it is."]]
    return excel.write({"Customers": customers, "Invoices": invoices, "Payments": payments, "Read me": notes},
                       {"Customers": [14, 26, 18, 14, 22, 12, 12, 12, 16], "Invoices": [14, 26, 14, 12, 14, 14],
                        "Payments": [14, 26, 12, 16, 22], "Read me": [110]})
