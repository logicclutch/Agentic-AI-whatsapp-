"""Fake business data for testing the agents.

Stands in for Tally / the ERP / the database until those exist. Everything here
is invented. "Today" is fixed so test answers never change
(e.g. "Friday" always means Fri 11 Dec 2026).
"""

from datetime import date, timedelta
from decimal import Decimal

TODAY = date(2026, 12, 9)  # a Wednesday

BUSINESS = {
    "name": "Sharma Pipes & Fittings",
    "city": "Pune",
    "bank_details": "Sharma Pipes & Fittings, HDFC Bank, A/c 50200012345678, IFSC HDFC0001234",
    "catalogue_link": "https://example.com/sharma-pipes-catalogue.pdf",
}

CATALOGUE = [
    "PVC pipes - 1/2 inch to 6 inch, 6 m length (ISI)",
    "CPVC pipes - 1/2 inch to 2 inch, hot and cold water",
    "uPVC fittings - elbow, tee, coupler, reducer, end cap",
    "Water tanks - 500 L, 1000 L, 2000 L, 5000 L (3-layer)",
    "Solvent cement - 100 ml, 250 ml, 500 ml",
]

# --- Our own team (named people) --------------------------------------------

STAFF = {"Priya Deshmukh": "Accountant", "Neha Kulkarni": "Sales", "Rohit Jain": "Sales"}
ACCOUNTANT = "Priya Deshmukh"  # disputes are assigned to her

# --- Customers (existing buyers) -------------------------------------------

CUSTOMERS = {
    # buyer_type picks the reminder ladder. credit_days overrides DEFAULT_CREDIT_DAYS.
    # key_account: firm reminders always wait for the owner's approval.
    "CUST-01": {"name": "Ramesh Traders", "contact": "Ramesh Gupta", "phone": "+919800000001",
                "buyer_type": "dealer", "sales_owner": "Neha Kulkarni"},
    "CUST-02": {"name": "Patil Hardware", "contact": "Sunil Patil", "phone": "+919800000002",
                "buyer_type": "retailer", "credit_days": 15, "sales_owner": "Rohit Jain"},
    "CUST-03": {"name": "Shree Ganesh Plumbing", "contact": "Ganesh Kale", "phone": "+919800000003",
                "buyer_type": "retailer", "sales_owner": "Neha Kulkarni"},
    "CUST-04": {"name": "Mehta Constructions", "contact": "Rahul Mehta", "phone": "+919800000004",
                "buyer_type": "contractor", "credit_days": 45, "key_account": True, "sales_owner": "Rohit Jain"},
    "CUST-05": {"name": "Kumar Sanitary", "contact": "Vijay Kumar", "phone": "+919800000005",
                "buyer_type": "dealer", "credit_days": 60, "sales_owner": "Rohit Jain"},
}

# --- Invoices (from Tally) ---------------------------------------------------

DEFAULT_CREDIT_DAYS = 30  # for buyers without their own credit_days

# "date" is the invoice date. The due date is worked out: date + the buyer's credit days.
INVOICES = [
    {"ref": "INV-102", "customer": "CUST-01", "amount": Decimal("30000"), "date": date(2026, 10, 21)},
    {"ref": "INV-108", "customer": "CUST-01", "amount": Decimal("20000"), "date": date(2026, 10, 29)},
    {"ref": "INV-095", "customer": "CUST-02", "amount": Decimal("120000"), "date": date(2026, 10, 26)},
    {"ref": "INV-111", "customer": "CUST-02", "amount": Decimal("45500"), "date": date(2026, 11, 16)},
    {"ref": "INV-099", "customer": "CUST-03", "amount": Decimal("18750"), "date": date(2026, 10, 16)},
    {"ref": "INV-104", "customer": "CUST-04", "amount": Decimal("250000"), "date": date(2026, 10, 11)},
    {"ref": "INV-090", "customer": "CUST-05", "amount": Decimal("62000"), "date": date(2026, 8, 31)},
]


def credit_days(customer: dict) -> int:
    return customer.get("credit_days") or DEFAULT_CREDIT_DAYS


for _i in INVOICES:
    _i["due"] = _i["date"] + timedelta(days=credit_days(CUSTOMERS[_i["customer"]]))

# --- Reminder ladder (Collection agent) ----------------------------------------
# Days after the due date when each stage starts (minus = before the due date).
# Each buyer type has its own ladder. The days must go up from stage to stage.

LADDERS = {
    "dealer":     {"courtesy": -3, "gentle": 1, "follow_up": 10, "firm": 20, "escalation": 35},
    "retailer":   {"courtesy": -2, "gentle": 1, "follow_up": 7, "firm": 14, "escalation": 28},
    "contractor": {"courtesy": -3, "gentle": 3, "follow_up": 10, "firm": 15, "escalation": 30},
}

# Fixed texts (WhatsApp needs pre-approved templates for reminders, so no AI writes these).
# {contact} {business} {lines} {total} and, for broken_promise, {promise}.
REMINDER_TEMPLATES = {
    "courtesy": "Dear {contact} ji, a friendly reminder from {business}. These invoices fall due soon:\n"
                "{lines}\nTotal: {total}. Thank you for your business.",
    "gentle": "Dear {contact} ji, these invoices from {business} are now due:\n{lines}\n"
              "Total: {total}. Kindly arrange the payment. If you have already paid, please share the UTR.",
    "follow_up": "Dear {contact} ji, following up on these unpaid invoices from {business}:\n{lines}\n"
                 "Total: {total}. Please let us know the date you will pay.",
    "firm": "Dear {contact} ji, these invoices from {business} are well past due:\n{lines}\n"
            "Total: {total}. Please clear the payment within 3 days, or call us today.",
    "escalation": "Dear {contact} ji, final reminder from {business}. These invoices are seriously overdue:\n"
                  "{lines}\nTotal: {total}. Our owner will call you. Please pay at the earliest.",
    "broken_promise": "Dear {contact} ji, you had promised to pay {promise}. We have not received it yet.\n"
                      "{lines}\nTotal: {total}. Please pay today or tell us the new date. - {business}",
}

# Reminders go out only after the owner has approved the ladder and texts.
LADDER_APPROVAL = {"by": "Owner", "on": date(2026, 12, 1)}

PROMISE_GRACE_DAYS = 1  # after a promised date, wait this long for the money before calling it broken

SALES_NOTICE_DAYS = 1   # the sales owner hears this many days before a firm or escalation reminder
SALES_HOLD_DAYS = 7     # a hold asked for by sales stops firm reminders for this many days

# --- Collections numbers (dashboard) --------------------------------------------
GO_LIVE = TODAY         # the baseline is saved on this day
DSO_DAYS = 90           # DSO = money owed / credit sales in the last 90 days x 90

# --- Payment links -----------------------------------------------------------------
# "demo": a pretend provider served by server.py at /pay/<id>. No real money moves.
PAYMENT_PROVIDER = "demo"

# --- MSMED Act interest (Section 16) -------------------------------------------------
# Applies only if WE are a micro or small enterprise with Udyam registration.
# Interest = 3 x the RBI bank rate, compounded monthly, from the day after the due date.
# The due date for the Act is at most 45 days after the invoice (or acceptance) date.
# CHECK BOTH VALUES WITH YOUR CA before any notice goes out.
MSME_REGISTERED = True
UDYAM_NUMBER = "UDYAM-MH-00-0000000 (demo)"
RBI_BANK_RATE = "5.50"   # percent a year; check the current rate on rbi.org.in
MSMED_MAX_DAYS = 45

# --- Orders (from the ERP / production sheet) --------------------------------

ORDERS = [
    {"ref": "SO-501", "customer": "CUST-01", "items": "PVC pipe 4 inch x 500 pcs",
     "status": "dispatched", "promised": date(2026, 12, 10),
     "dispatch": "Dispatched 7 Dec via VRL Logistics, LR 88412"},
    {"ref": "SO-498", "customer": "CUST-02", "items": "CPVC pipe 1 inch x 300 pcs",
     "status": "in production", "promised": date(2026, 12, 15), "dispatch": None},
    {"ref": "SO-503", "customer": "CUST-02", "items": "uPVC elbow 2 inch x 2000 pcs",
     "status": "ready for dispatch", "promised": date(2026, 12, 11), "dispatch": None},
    {"ref": "SO-480", "customer": "CUST-03", "items": "uPVC tee 1 inch x 100 boxes",
     "status": "delivered", "promised": date(2026, 12, 2), "dispatch": "Delivered 2 Dec"},
    {"ref": "SO-490", "customer": "CUST-04", "items": "Water tank 2000 L x 20",
     "status": "delayed", "promised": date(2026, 12, 5), "dispatch": "New expected date 12 Dec"},
    {"ref": "SO-505", "customer": "CUST-05", "items": "Solvent cement 250 ml x 200",
     "status": "in production", "promised": date(2026, 12, 14), "dispatch": None},
]

# --- Leads (potential buyers) ------------------------------------------------

LEADS = {
    "LEAD-01": {
        "contact": "Amit", "source": "IndiaMART", "phone": "+919800000011",
        "details": {"contact_name": "Amit", "products": "PVC pipes"},
        "known": "Name: Amit. Enquired on IndiaMART about PVC pipes. Nothing else known.",
        "last_message": "Hi Amit ji, thank you for your IndiaMART enquiry about PVC pipes. "
                        "Could you share the size, quantity and delivery city?",
    },
    "LEAD-02": {
        "contact": None, "source": "Website chat", "phone": "+919800000012", "details": {},
        "known": "Nothing known yet.",
        "last_message": "Welcome to Sharma Pipes & Fittings! How can we help you?",
    },
    "LEAD-03": {
        "contact": "Prakash Joshi", "source": "WhatsApp", "phone": "+919800000013",
        "details": {"contact_name": "Prakash Joshi", "company_name": "Joshi Builders",
                    "buyer_type": "contractor", "products": "Water tanks"},
        "known": "Name: Prakash Joshi. Company: Joshi Builders (contractor). Interested in water tanks.",
        "last_message": "Thank you Prakash ji. How many tanks do you need, and for which site?",
    },
}

# --- Enquiry settings (change these to your own rules) ---------------------------

# Real documents: paste a link for a product to send that file. Empty = a demo page made from CATALOGUE.
# Ids: "catalogue" (everything), or the product name in small letters with dashes.
DOCUMENT_URLS = {"catalogue": "", "pvc-pipes": "", "cpvc-pipes": "", "upvc-fittings": "", "water-tanks": "",
                 "solvent-cement": ""}

# The demo product library: made into PDF spec sheets and a full catalogue (backend/agents/enquiry_agents/documents.py).
# Invented for testing. No prices, ever: prices come only from the sales team.
PRODUCT_SHEETS = {
    "pvc-pipes": {
        "title": "PVC Pipes", "subtitle": "Rigid PVC pressure pipes for water supply and irrigation",
        "standard": "IS 4985 (ISI marked)",
        "columns": ["Size (inch)", "Outside dia (mm)", "Pressure classes", "Length"],
        "rows": [["1/2", "21.3", "Class 3, 4, 6", "6 m"], ["3/4", "26.7", "Class 3, 4, 6", "6 m"],
                 ["1", "33.4", "Class 3, 4, 6", "6 m"], ["1 1/4", "42.2", "Class 2, 3, 4, 6", "6 m"],
                 ["1 1/2", "48.3", "Class 2, 3, 4, 6", "6 m"], ["2", "60.3", "Class 2, 3, 4, 6", "6 m"],
                 ["3", "88.9", "Class 2, 3, 4", "6 m"], ["4", "114.3", "Class 2, 3, 4", "6 m"],
                 ["6", "168.3", "Class 2, 3", "6 m"]],
        "features": ["Lead-free, non-toxic, safe for drinking water", "UV-stabilised grey pipe for outdoor use",
                     "Light weight: easy to carry and lay", "Solvent-cement joints, no threading needed"],
        "uses": "Municipal and building water supply, agriculture and drip irrigation, borewell lines.",
        "packing": "Bundles of 10 pipes (1/2 to 2 inch), 5 pipes (3 to 4 inch), loose (6 inch).",
    },
    "cpvc-pipes": {
        "title": "CPVC Pipes", "subtitle": "Hot and cold water plumbing pipes",
        "standard": "IS 15778 / ASTM D2846, SDR 11",
        "columns": ["Size (inch)", "Outside dia (mm)", "Wall (mm)", "Length"],
        "rows": [["1/2", "15.9", "1.73", "3 m / 5 m"], ["3/4", "22.2", "2.03", "3 m / 5 m"], ["1", "28.6", "2.59", "3 m / 5 m"],
                 ["1 1/4", "34.9", "3.18", "3 m / 5 m"], ["1 1/2", "41.3", "3.76", "3 m / 5 m"], ["2", "54.0", "4.90", "3 m / 5 m"]],
        "features": ["Carries hot water up to 93 °C", "Does not corrode or scale", "Cream colour, smooth inside: full flow for years",
                     "Joined with CPVC solvent cement"],
        "uses": "Hot and cold water lines in homes, hotels, hospitals; solar and geyser connections.",
        "packing": "Bundles of 10 (1/2 to 1 inch) and 5 (1 1/4 to 2 inch).",
    },
    "upvc-fittings": {
        "title": "uPVC Fittings", "subtitle": "Moulded fittings for PVC and uPVC pipes",
        "standard": "IS 7834",
        "columns": ["Fitting", "Sizes (inch)", "Pieces per carton"],
        "rows": [["Elbow 90°", "1/2 to 4", "50 to 500"], ["Elbow 45°", "1/2 to 4", "50 to 500"], ["Equal tee", "1/2 to 4", "40 to 400"],
                 ["Coupler / socket", "1/2 to 6", "50 to 600"], ["Reducer", "3/4 x 1/2 to 4 x 3", "50 to 500"],
                 ["End cap", "1/2 to 4", "100 to 800"], ["Union", "1/2 to 2", "25 to 200"], ["Ball valve", "1/2 to 2", "20 to 100"]],
        "features": ["Exact fit with ISI pipes", "Thick walls for pressure lines", "Smooth inside: no blockage"],
        "uses": "Plumbing, irrigation and pump connections.",
        "packing": "Cartons by size (see table). Mixed cartons for dealers on request.",
    },
    "water-tanks": {
        "title": "Water Tanks", "subtitle": "3-layer plastic water storage tanks",
        "standard": "IS 12701, food-grade inner layer",
        "columns": ["Capacity", "Height (mm)", "Diameter (mm)", "Layers"],
        "rows": [["500 L", "880", "960", "3"], ["1000 L", "1090", "1200", "3"], ["2000 L", "1450", "1490", "3"],
                 ["5000 L", "1900", "2020", "3"]],
        "features": ["White food-grade inner layer: water stays clean", "Black middle layer stops algae", "UV-protected outer layer",
                     "Comes with lid, inlet, outlet and overflow points"],
        "uses": "Homes, housing societies, schools, construction sites.",
        "packing": "One tank per unit. Delivery in our vehicle within Pune; transport extra outside.",
    },
    "solvent-cement": {
        "title": "Solvent Cement", "subtitle": "Joining cement for PVC, uPVC and CPVC",
        "standard": "IS 14182",
        "columns": ["Pack", "Joints (about)", "Per carton"],
        "rows": [["100 ml tin", "40 joints of 1 inch", "48"], ["250 ml tin", "100 joints of 1 inch", "24"],
                 ["500 ml tin", "200 joints of 1 inch", "12"]],
        "features": ["Sets in 2 minutes, full strength in 24 hours", "Separate grades for PVC and CPVC", "Brush in the cap"],
        "uses": "All solvent-cement joints of pipes and fittings.",
        "packing": "Cartons as in the table.",
    },
}

# A lead is qualified when all of these are known.
QUALIFIED_NEEDS = ("products", "quantity", "city", "required_by")

LEAD_SCORING = {
    "details": {"products": 10, "quantity": 15, "city": 10, "required_by": 10, "company_name": 10},
    "buyer_type": {"contractor": 15, "trader": 15, "manufacturer": 15, "end_user": 5, "other": 0},
    "asked_price": 10, "asked_call": 10,
    "needed_soon": 10, "soon_days": 30,      # extra points when needed within this many days
    "urgent": 10, "urgent_days": 7,          # and more when needed within this many days
    # a large order: this many or more of a unit gets "large_order" points ("500 pcs", "2 ton", "1,000 m"...)
    "large_order": 20,
    "large_quantity": {"pcs": 500, "kg": 1000, "ton": 1, "m": 1000, "l": 5000, "carton": 50, "bundle": 50, "tank": 10},
    "hot": 70, "warm": 40,                   # score from which a lead is hot / warm
}

CALL_DAYS = (0, 1, 2, 3, 4, 5)               # Monday = 0: calls Monday to Saturday
CALL_HOURS = (10, 18)                        # calls start from 10 am, and are over by 6 pm
CALL_MINUTES = 30
CALL_NOTICE_HOURS = 2                        # never offer a call sooner than this

FOLLOW_UP_DAYS = (1, 3, 7)                   # days without a reply
COLD_AFTER_DAYS = 14
RESPONSE_TARGET_MINUTES = 15

FOLLOW_UP_TEMPLATES = {  # one text per entry in FOLLOW_UP_DAYS; the last one is reused if there are more days
    "talking": [
        "{hi}, just checking on your enquiry about {products}. {question} Reply STOP to opt out.",
        "{hi}, are you still looking for {products}? {question} Reply STOP to opt out.",
        "{hi}, this is our last reminder about {products}. Reply any time and we will be glad to help. Reply STOP to opt out.",
    ],
    "quoted": [
        "{hi}, did you get a chance to look at our quotation for {products}? Tell us if you want any change. Reply STOP to opt out.",
        "{hi}, do you have any question about our quotation for {products}? Our sales team can call you. Reply STOP to opt out.",
        "{hi}, this is our last reminder about our quotation for {products}. Reply any time to go ahead. Reply STOP to opt out.",
    ],
}

# Every day at this time (on the demo clock) these jobs run by themselves. Messages to buyers still wait for
# approval while Shadow mode is on. Empty list: only the buttons on the desk.
AUTO_RUN_AT = (9, 30)
AUTO_JOBS = ["reminders", "followups"]

# Leads that "arrive" when you press a demo button. The IndiaMART ones use its Lead Manager field names.
DEMO_LEADS = {
    "indiamart": [
        {"UNIQUE_QUERY_ID": "DEMO-1", "SENDER_NAME": "Suresh Patel", "SENDER_MOBILE": "+91-9800000021",
         "SENDER_COMPANY": "Patel Plumbing", "SENDER_CITY": "Ahmedabad", "QUERY_PRODUCT_NAME": "CPVC Pipes",
         "QUERY_MESSAGE": "I am interested in CPVC pipes. Please send details."},
        {"UNIQUE_QUERY_ID": "DEMO-2", "SENDER_NAME": "Farhan Shaikh", "SENDER_MOBILE": "+91-9800000022",
         "SENDER_CITY": "Nashik", "QUERY_PRODUCT_NAME": "Water Tanks", "QUERY_MESSAGE": "Need 2000 L tanks for a housing society."},
    ],
    "telegram": [
        {"chat": "demo-1", "name": "Imran Khan", "message": "Need 200 pcs uPVC fittings, please send details."},
        {"chat": "demo-2", "name": "Kavita More", "message": "Do you have garden hose pipes?"},
    ],
    "website": [
        {"name": "Suresh Patel", "phone": "098000 00021", "email": "suresh@example.com", "product": "CPVC pipes",
         "quantity": "300 pcs", "message": "Please send a quotation."},   # the same person as DEMO-1: merged
        {"name": "Anita Rao", "phone": "9800000023", "email": "anita@example.com", "city": "Pune",
         "product": "uPVC fittings", "message": "Looking for elbows and tees."},
    ],
    "email": [
        {"from": "Meera Iyer <meera@example.com>", "subject": "Water tank enquiry",
         "body": "Hello, we need 10 tanks of 1000 L. My number is +91 98000 00024. Regards, Meera"},
        {"from": "purchase@example.com", "subject": "Solvent cement", "body": "Please share details of solvent cement."},
    ],
    "missed_call": [{"caller": "+919800000025"}, {"caller": "+919800000001"}],  # the second is an existing customer
}


# --- Helpers -------------------------------------------------------------------

def invoices_of(customer_id: str) -> list[dict]:
    return [i for i in INVOICES if i["customer"] == customer_id]


def orders_of(customer_id: str) -> list[dict]:
    return [o for o in ORDERS if o["customer"] == customer_id]


def reminder_text(customer_id: str) -> str:
    """The template reminder we 'sent' - used as the last message in collection tests."""
    from backend.core.formatting import inr

    c = CUSTOMERS[customer_id]
    total = sum(i["amount"] for i in invoices_of(customer_id))
    refs = ", ".join(i["ref"] for i in invoices_of(customer_id))
    return (f"Dear {c['contact']} ji, invoices {refs} totalling {inr(total)} are overdue. "
            f"Kindly arrange the payment. - {BUSINESS['name']}")
