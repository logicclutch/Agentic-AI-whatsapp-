"""Billing data from Excel/CSV, invoice and statement PDFs. Plain code, no AI."""

import json
import sys
from datetime import date, timedelta
from decimal import Decimal

import pytest

from backend.agents.collection_agents import reminders as R
from backend.core import billing as B
from backend.core import excel, pdf
from backend.core.store import Store

TODAY = date.today()


def d(days_ago):
    return TODAY - timedelta(days=days_ago)


def workbook(**sheets):
    return excel.write(sheets)


CUSTOMERS = [["Customer name", "Contact person", "Mobile", "Credit days", "Buyer type", "Key account", "Sales person"],
             ["Ramesh Traders", "Ramesh Gupta", "98200 12345", 30, "Distributor", "No", "Neha"],
             ["Mehta Constructions", "Rahul Mehta", "+91 98200 54321", 45, "builder", "Yes", "Rohit Jain"],
             ["Kale Plumbing", None, None, None, None, None, None]]
INVOICES = [["Invoice No", "Customer name", "Invoice date", "Amount", "Balance due", "Due date"],
            ["INV-1", "Ramesh Traders", d(60), 50000, 50000, None],
            ["INV-2", "ramesh traders ", d(10), 20000, 5000, None],
            ["INV-3", "M/s. Mehta Constructions", d(80), 250000, 250000, d(50)],
            ["INV-4", "Kale Plumbing", d(5), 9000, 0, None]]


def parsed(**sheets):
    return B.read_files([("books.xlsx", workbook(**sheets))])


# --- Excel files ---------------------------------------------------------------------------------

def test_excel_round_trip_keeps_text_numbers_and_dates():
    data = workbook(Sheet=[["Name", "Amount", "Date"], ["A & B <Ltd>", 1500.5, date(2026, 10, 21)], [None, 7, None]])
    rows = excel.read("x.xlsx", data)["Sheet"]
    assert rows == [["Name", "Amount", "Date"], ["A & B <Ltd>", 1500.5, date(2026, 10, 21)], [None, 7]]


def test_old_xls_and_broken_files_get_a_clear_message():
    with pytest.raises(excel.ExcelError, match="Save As"):
        excel.read("old.xls", b"\xd0\xcf\x11\xe0")
    with pytest.raises(excel.ExcelError, match="not a valid"):
        excel.read("x.xlsx", b"not a zip")


def test_sample_file_imports_cleanly():
    r = B.read_files([("billing-sample.xlsx", B.sample())])
    assert r["errors"] == [] and r["summary"]["customers"] == 5 and r["summary"]["invoices"] == 7
    assert r["summary"]["payments"] == 1 and r["data"]["receipts_applied"] is False  # the balance column counts it


# --- the import -------------------------------------------------------------------------------------

def test_customers_invoices_and_their_details():
    r = parsed(Customers=CUSTOMERS, Invoices=INVOICES)
    assert r["errors"] == []
    data = r["data"]
    c = {x["name"]: x for x in data["customers"].values()}
    assert c["Ramesh Traders"]["phone"] == "+919820012345" and c["Ramesh Traders"]["buyer_type"] == "dealer"
    assert c["Ramesh Traders"]["sales_owner"] == "Neha Kulkarni"            # a first name is enough
    assert c["Mehta Constructions"]["key_account"] is True and c["Mehta Constructions"]["buyer_type"] == "contractor"
    assert c["Kale Plumbing"]["contact"] == "Kale Plumbing" and c["Kale Plumbing"]["credit_days"] is None
    inv = {i["ref"]: i for i in data["invoices"]}
    assert inv["INV-2"]["paid"] == "15000.00"                              # amount - balance
    assert inv["INV-3"]["due_on"] == d(50).isoformat()
    assert inv["INV-2"]["customer"] == inv["INV-1"]["customer"]            # "ramesh traders " is the same buyer
    assert inv["INV-3"]["customer"] == next(k for k, v in data["customers"].items() if v["name"] == "Mehta Constructions")
    assert any("no mobile number" in w for w in r["warnings"])


def test_a_billing_software_report_with_a_title_totals_and_other_column_names():
    report = [["Sharma Pipes & Fittings"], ["Bills Receivable as on 23-Dec-2026"], [],
              ["Date", "Ref. No.", "Party's Name", "Pending Amount", "Due on"],
              ["21-Oct-2026", "SP/101", "Ramesh Traders", "1,20,000.00 Dr", "20-Nov-2026"],
              ["2026-11-02", "SP/102", "Patil Hardware", "₹ 45,500", None],
              [None, None, "Grand Total", "1,65,500.00 Dr", None]]
    r = B.read_files([("Bills Receivable.xlsx", workbook(Sheet1=report))])
    assert r["errors"] == [], r["errors"]
    inv = {i["ref"]: i for i in r["data"]["invoices"]}
    assert set(inv) == {"SP/101", "SP/102"}                                 # the total row is not an invoice
    assert inv["SP/101"]["amount"] == "120000.00" and inv["SP/101"]["date"] == "2026-10-21"
    assert inv["SP/101"]["due_on"] == "2026-11-20"
    assert any("not in a Customers sheet" in w for w in r["warnings"])


def test_mistakes_stop_the_import_and_name_the_row():
    bad = INVOICES + [["INV-1", "Ramesh Traders", d(3), 100, None, None],      # twice
                      ["INV-9", "Ramesh Traders", "32-13-2026", 100, None, None],
                      ["INV-10", "Ramesh Traders", d(3), "abc", None, None],
                      ["INV-11", "Ramesh Traders", d(3), 100, 500, None]]
    r = parsed(Customers=CUSTOMERS, Invoices=bad)
    assert r["data"] is None
    text = " | ".join(r["errors"])
    assert "Invoices row 6: invoice INV-1 is listed twice" in text
    assert "row 7" in text and "row 8" in text and "row 9" in text and "between 0 and the amount" in text


def test_no_invoice_sheet_is_explained():
    r = parsed(Customers=CUSTOMERS)
    assert r["data"] is None and "Invoice No" in r["errors"][0]


def test_several_csv_files_and_payments():
    customers = "Party Name,Mobile No,Credit Period\nRamesh Traders,9820012345,15 days\n"
    invoices = "Bill No,Party Name,Bill Date,Bill Amount\nB-1,Ramesh Traders,01/11/2026,10000\nB-2,Ramesh Traders,05/11/2026,4000\n"
    payments = "Receipt Date,Party Name,Amount Received,Against Bill,UTR\n10/11/2026,Ramesh Traders,6000,B-1,UTR123\n"
    r = B.read_files([("customers.csv", customers.encode()), ("invoices.csv", invoices.encode()),
                      ("payments.csv", payments.encode())])
    assert r["errors"] == [], r["errors"]
    assert r["data"]["receipts_applied"] is True                            # no balance column: payments reduce the invoices
    s = Store(TODAY, r["data"])
    left = {i["ref"]: i["amount"] for i in s.open_invoices()}
    assert left == {"B-1": Decimal("4000.00"), "B-2": Decimal("4000.00")}
    cid = next(iter(s.customers))
    assert s.credit_days(cid) == 15 and s.receipts[0]["amount"] == Decimal("6000.00")


def test_store_uses_due_dates_credit_days_and_ladders_from_the_file():
    s = Store(TODAY, parsed(Customers=CUSTOMERS, Invoices=INVOICES)["data"])
    inv = {i["ref"]: i for i in s.invoices}
    assert inv["INV-1"]["due"] == d(30) and inv["INV-3"]["due"] == d(50)     # 30 days credit / the file's due date
    assert [i["ref"] for i in s.open_invoices()] == ["INV-1", "INV-2", "INV-3"]  # INV-4 is paid
    assert s.source == "Excel: books.xlsx" and s.orders == []                 # no demo orders for real customers
    first = R.plan(s, TODAY)
    assert first["reminders"] == [] and len(first["headsups"]) == 2         # sales hear first: one day's notice
    for h in first["headsups"]:
        R.apply(s, h)
    plan = R.plan(s, TODAY + timedelta(days=1))
    stages = {r["customer"]: (r["stage"], r["hold"]) for r in plan["reminders"]}
    mehta = next(k for k, v in s.customers.items() if v["name"] == "Mehta Constructions")
    assert stages[mehta] == ("escalation", True)                             # key account: waits for the owner


# --- PDFs ----------------------------------------------------------------------------------------------

def test_statement_pdf():
    rows = [{"ref": "INV-1", "date": d(60), "due": d(30), "amount": Decimal("120000"), "days": 30}]
    data = pdf.statement({"name": "Sharma Pipes", "bank_details": "HDFC 123"}, {"name": "Ramesh Traders", "contact": "Ramesh"},
                         rows, TODAY, "http://localhost:8081/pay/plink_1", ["INV-1"])
    assert data.startswith(b"%PDF-1.4") and data.rstrip().endswith(b"%%EOF")
    text = pdf.text_of(data)
    assert "Rs. 1,20,000.00" in text and "30 days overdue" in text and "plink_1" in text


def test_long_statement_goes_on_to_more_pages():
    rows = [{"ref": f"INV-{n}", "date": d(60), "due": d(30), "amount": Decimal(100), "days": 30} for n in range(80)]
    data = pdf.statement({"name": "X"}, {"name": "Y"}, rows, TODAY)
    assert b"/Count 3" in data and "INV-79" in pdf.text_of(data)


def test_which_invoice_a_pdf_belongs_to():
    refs = ["INV-10", "INV-102", "SP/101", "102"]
    assert pdf.invoice_of("INV-102.pdf", b"%PDF", refs) == ("INV-102", "file name")
    assert pdf.invoice_of("invoice inv 10 ramesh.pdf", b"%PDF", refs) == ("INV-10", "file name")
    assert pdf.invoice_of("SP_101.PDF", b"%PDF", refs) == ("SP/101", "file name")
    inside = pdf.Page()
    inside.text(50, 700, "Tax Invoice No: SP/101")
    assert pdf.invoice_of("scan 0001.pdf", inside.bytes(), refs) == ("SP/101", "text in the PDF")
    assert pdf.invoice_of("scan 0002.pdf", b"%PDF", refs)[0] is None


# --- the page ---------------------------------------------------------------------------------------------

@pytest.fixture
def page(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["server.py"])
    import agents
    import server
    from backend.tests.test_collection_graph import FakeLLM, understood

    monkeypatch.setattr(agents, "make_llm", lambda model: FakeLLM(understood("other"), "ok"))
    monkeypatch.setattr(agents, "BILLING_FILE", tmp_path / "billing.json")
    monkeypatch.setattr(agents, "INVOICE_DIR", tmp_path / "invoices")
    monkeypatch.setattr(agents, "STATEMENT_DIR", tmp_path / "statements")
    server.save_setup({"agents": list(agents.AGENTS), "reset": True, "shadow": {a: True for a in agents.AGENTS}})
    for st in server.SETTINGS.values():
        st["paused"] = False
    yield server, agents
    monkeypatch.undo()
    server.save_setup({"agents": list(agents.AGENTS), "reset": True})  # back to the demo data for other tests


def form(*files):
    """A multipart body as the browser sends it."""
    parts = b"".join(b"--XX\r\nContent-Disposition: form-data; name=\"file\"; filename=\"" + name.encode()
                     + b"\"\r\nContent-Type: application/octet-stream\r\n\r\n" + content + b"\r\n" for name, content in files)
    return "multipart/form-data; boundary=XX", parts + b"--XX--\r\n"


def test_demo_reminders_carry_a_statement_pdf(page):
    server, agents = page
    server.move_clock({"minutes": 60 * 24 * 12})
    before = len(server.MESSAGES)
    server.job("reminders")
    held = [m for m in server.MESSAGES[before:] if m["status"] == "held"]
    assert held and all(m["file"].startswith("Statement ") and m["media_type"] == "document" for m in held)
    assert pdf.text_of(open(held[0]["path"], "rb").read()).count("Rs. ") >= 2


def test_import_then_reminders_with_invoice_pdfs(page):
    server, agents = page
    bad = server.import_billing(*form(("books.xlsx", workbook(Invoices=[["Invoice No"], ["X"]]))))
    assert bad["ok"] is False and not agents.BILLING_FILE.exists()
    r = server.import_billing(*form(("books.xlsx", workbook(Customers=CUSTOMERS, Invoices=INVOICES))))
    assert r["ok"] and r["summary"]["open_invoices"] == 3
    assert server.now().date() == TODAY                                       # real data: the clock is today
    names = {p["name"]: p for p in server.PEOPLE.values() if p["role"] == "customer"}
    assert "Ramesh Gupta (Ramesh Traders)" in names and "Kale Plumbing" in names
    assert not any(p.get("ref", "").startswith("CUST-") for p in server.PEOPLE.values())
    assert agents._stores["collection"].baseline["owed"] == "305000.00"     # go-live numbers saved once
    assert json.loads(agents.BILLING_FILE.read_text())["baseline"]["on"] == TODAY.isoformat()
    assert "receipts" not in [j["name"] for j in agents.JOBS]                 # no pretend payments with real data

    page_pdf = pdf.Page()
    page_pdf.text(50, 700, "Invoice INV-1")
    up = server.invoice_pdfs(*form(("scan.pdf", page_pdf.bytes()), ("INV-3.pdf", b"%PDF-1.4 x"),
                                   ("notes.pdf", b"%PDF-1.4 y"), ("INV-2.pdf", b"not a pdf")))
    assert len(up["saved"]) == 2 and len(up["problems"]) == 2
    status = agents.billing_status(server.now().date())
    assert {i["ref"]: i["copy"] for i in status["invoices"]} == {"INV-1": True, "INV-2": False, "INV-3": True, "INV-4": False}

    note = server.job("reminders")["note"]                                    # day 1: sales get their heads-up
    assert "notice before a firm reminder" in note
    server.move_clock({"minutes": 60 * 24})
    before = len(server.MESSAGES)
    server.job("reminders")
    ramesh = names["Ramesh Gupta (Ramesh Traders)"]["id"]
    held = next(m for m in server.MESSAGES[before:] if m["contact_id"] == ramesh and m["status"] == "held")
    assert "INV-1" in held["body"] and held["file"].startswith("Statement Ramesh Traders")
    approval = next(a for a, mid in server.APPROVALS.items() if mid == held["id"])
    server.decide(approval, {"as_contact_id": 1, "approve": True})
    copy = server.MESSAGES[-1]
    assert copy["contact_id"] == ramesh and copy["file"] == "Invoice INV-1.pdf" and copy["status"] == "sent"
    assert "after" not in server.view(held)

    server.use_demo()
    assert not agents.BILLING_FILE.exists() and list(agents.BILLING_FILE.parent.glob("billing.before-demo-*.json"))
    assert any(p.get("ref") == "CUST-01" for p in server.PEOPLE.values())


def test_a_second_import_keeps_the_go_live_baseline(page):
    server, agents = page
    server.import_billing(*form(("a.xlsx", workbook(Customers=CUSTOMERS, Invoices=INVOICES))))
    first = agents._stores["collection"].baseline
    server.import_billing(*form(("b.xlsx", workbook(Customers=CUSTOMERS, Invoices=INVOICES[:2]))))
    assert agents._stores["collection"].baseline == first and len(agents._stores["collection"].invoices) == 1
