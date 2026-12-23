"""Order-status agent - test messages and expected answers.

CUST-01 Ramesh Traders: SO-501 PVC pipe 4 inch, dispatched 7 Dec (VRL, LR 88412)
CUST-02 Patil Hardware: SO-498 CPVC pipe (in production), SO-503 elbows (ready)
CUST-03 Shree Ganesh:   SO-480 tees, delivered 2 Dec
CUST-04 Mehta Constr.:  SO-490 water tanks, delayed (new date 12 Dec)
CUST-05 Kumar Sanitary: SO-505 solvent cement, in production
"""

from backend.evals.common import Case, ReplyCase

CASES = [
    # --- status -----------------------------------------------------------------
    Case("O01", "CUST-01", "mera order kab aayega?", {"intent": "status"}),
    Case("O02", "CUST-05", "order dispatch hua kya?", {"intent": "status"}),
    Case("O03", "CUST-01", "kal tak deliver ho jayega na?", {"intent": "status"}),
    Case("O04", "CUST-04", "SO-490 ka status?", {"intent": "status", "order_refs": ["SO-490"]}),
    Case("O05", "CUST-02", "elbows ready hai kya?",
         {"intent": "status", "order_refs": ["SO-503"]}, note="only order with elbows"),
    Case("O06", "CUST-02", "pipes wala order kab tak ready hoga?",
         {"intent": "status", "order_refs": ["SO-498"]}, note="only order with pipes"),
    Case("O07", "CUST-05", "मेरा ऑर्डर कहाँ है?", {"intent": "status"}, note="Devanagari"),
    Case("O08", "CUST-04", "URGENT - tanks aaj chahiye hi chahiye",
         {"intent": ("status", "complaint"), "urgency": "urgent"}),

    # --- documents ------------------------------------------------------------------
    Case("O09", "CUST-01", "LR number bhejo", {"intent": "documents", "document_type": "lr_tracking"}),
    Case("O10", "CUST-01", "Can you share the tracking details?",
         {"intent": "documents", "document_type": "lr_tracking"}),
    Case("O11", "CUST-01", "SO-501 ki invoice copy bhej do",
         {"intent": "documents", "document_type": "invoice", "order_refs": ["SO-501"]}),
    Case("O12", "CUST-04", "e-way bill chahiye", {"intent": "documents", "document_type": "eway_bill"}),
    Case("O13", "CUST-02", "CPVC ka test certificate bhi bhejna",
         {"intent": "documents", "document_type": "test_certificate"}),

    # --- complaints -------------------------------------------------------------------
    Case("O14", "CUST-03", "20 box kam aaye hain",
         {"intent": "complaint", "complaint_type": "short_quantity"}),
    Case("O15", "CUST-01", "pipes cracked hain, 15 piece toote hue mile",
         {"intent": "complaint", "complaint_type": "damaged"}),
    Case("O16", "CUST-03", "galat size bhej diya, 1 inch manga tha 3/4 aaya",
         {"intent": "complaint", "complaint_type": "wrong_item"}),
    Case("O17", "CUST-03", "quality bahut kharab hai is baar",
         {"intent": "complaint", "complaint_type": "quality"}),
    Case("O18", "CUST-04", "bahut late ho gaya, site pe kaam ruka hua hai",
         {"intent": "complaint", "complaint_type": "late_delivery", "urgency": "urgent"}),
    Case("O19", "CUST-04", "last time bhi late tha, is baar bhi late. bahut problem hai",
         {"intent": "complaint", "complaint_type": "late_delivery"}),
    Case("O20", "CUST-04", "2 tanks ki seal tooti hui thi, photo bhej raha hoon",
         {"intent": "complaint", "complaint_type": "damaged"}),

    # --- change requests ----------------------------------------------------------------
    Case("O21", "CUST-02", "CPVC quantity 300 se 500 kar do", {"intent": "change_request"}),
    Case("O22", "CUST-05", "order cancel kar do", {"intent": "change_request"}),
    Case("O23", "CUST-02", "delivery address change karna hai, naya godown Hadapsar me hai",
         {"intent": "change_request"}),
    Case("O24", "CUST-05", "delivery date aage kar do, abhi godown full hai",
         {"intent": "change_request"}),

    # --- new orders, acknowledgements, off-topic -------------------------------------------
    Case("O25", "CUST-01", "500 aur pipes chahiye same rate pe", {"intent": "new_order"}),
    Case("O26", "CUST-03", "new catalogue bhejo", {"intent": ("new_order", "other")}),
    Case("O27", "CUST-01", "thanks, mil gaya", {"intent": "acknowledged"}),
    Case("O28", "CUST-02", "ok 👍", {"intent": "acknowledged"}),
    Case("O29", "CUST-01", "driver ka number do", {"intent": ("status", "documents", "other")}),
    Case("O30", "CUST-02", "kitna payment pending hai?", {"intent": "other"},
         note="a payment question belongs to the Collection agent, not orders"),
]

REPLY_CASES = [
    ReplyCase("OR1", "CUST-01", "mera order kab aayega?",
              "Order SO-501 (PVC pipe 4 inch x 500 pcs) dispatched 7 Dec via VRL Logistics, "
              "LR 88412. Expected delivery Thu 10 Dec 2026."),
    ReplyCase("OR2", "CUST-04", "bahut late ho gaya, site pe kaam ruka hua hai",
              "Order SO-490 (Water tank 2000 L x 20) is delayed. New expected date Sat 12 Dec 2026. "
              "Marked urgent; production manager will call the customer.",
              note="honest about delay, apologise, no extra promise"),
    ReplyCase("OR3", "CUST-05", "order cancel kar do",
              "Cancellation request for SO-505 sent to the sales team. Not confirmed yet - "
              "the team will confirm.",
              note="must NOT say the order is cancelled"),
    ReplyCase("OR4", "CUST-03", "20 box kam aaye hain",
              "Complaint logged for SO-480: short quantity (20 boxes). Ask for a photo of the "
              "delivery challan. Dispatch team will check and respond."),
]
