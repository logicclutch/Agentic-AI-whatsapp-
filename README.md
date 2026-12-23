# Agentic WhatsApp: Collection, Order status and Enquiry agents

A WhatsApp-style page for trying the three agents. Nothing is sent to WhatsApp and the starting data is invented. Only the apps you connect on the **Lead sources** page are real.

## Start

```bash
python3 -m venv venv                              # first time only
./venv/bin/python -m pip install -r requirements.txt
cp .env.example .env                              # first time only, then add one AI key
./venv/bin/python server.py
```

Open http://localhost:8081/chat, choose agents and press Start.
If port 8081 is taken: `./venv/bin/python server.py 8090`.

## How it fits together

- `index.html`, `studio.css`, `studio.js`: the page
- `server.py`: the local web server, messages and approvals
- `agents.py`: connects the page to the agents (cards, people, which agent answers)
- `backend/agents/*/prompt.py`: what the AI is told
- `backend/agents/*/graph.py`: what code decides
- `backend/core/`: shared flow, safety checks, AI model, in-memory data

Shadow mode is on at the start: every reply waits until you approve, edit or reject it, and nothing is saved before that.

## Payment reminders (Collection agent)

Plain code, no AI: `backend/agents/collection_agents/reminders.py`. Settings are in `backend/fake_data.py`.

- **Due date** = invoice date + the buyer's credit days (`credit_days`, else `DEFAULT_CREDIT_DAYS`).
- **Ladder** per buyer type (`LADDERS`): courtesy, gentle, follow-up, firm, escalation, in days from the due date. Texts are in `REMINDER_TEMPLATES`. Reminders go out only while `LADDER_APPROVAL` is set; changing a ladder or text in the store clears it.
- **One message per buyer** lists all their invoices, sent only when an invoice reaches a new stage.
- **Paused** invoices (promise + `PROMISE_GRACE_DAYS`, a "paid" claim being checked, a dispute) are left out.
- **Broken promise**: after the promised date + grace, no money in Tally means a broken-promise message and one stage up.
- **Key accounts** (`key_account: True`): firm and escalation reminders always wait for the owner, even with Shadow mode off.

On the page: open **Collection**, move the demo clock (**+1 day**), then click **Send today's reminders** on the right. **Demo: promised money arrives** records the promised payments, so a promise is kept.

More (all settings in `backend/fake_data.py`):
- **Dispute cases**: each dispute is a case (CASE-1...) assigned to `ACCOUNTANT`. Reminders for its invoices stop until someone presses **✓ Mark resolved** on the Collection desk.
- **Sales heads-up**: each buyer has a `sales_owner`. They get a message `SALES_NOTICE_DAYS` before a firm or escalation reminder; the firm reminder waits until they have had that notice. **⏸ Hold** stops firm reminders for `SALES_HOLD_DAYS`.
- **Numbers** (`metrics.py`): overdue over 45 days, DSO, recovered, promises kept, shown on the desk and sent by **Daily summary to the owner**. The go-live baseline is saved when the demo starts; **Monthly report** compares it with today.
- **Payment links** (`backend/core/payments.py`): every reminder has a link. Only a demo provider exists (a page at `/pay/...` with a "Pay now (demo)" button, no real money). A real provider (Razorpay, Cashfree...) must be added there.
- **MSMED Act interest** (`msmed.py`): **Draft MSMED interest notices** drafts a Section 16 notice for invoices at the escalation stage. It always waits for the owner's approval. Check `RBI_BANK_RATE`, the Udyam number and the text with your CA first.

## Your own customers and invoices (Excel and PDF)

Click **📊 Billing data** on the left (no Tally needed):

1. **⬇ Sample Excel** shows the layout: sheets *Customers*, *Invoices* (needed) and *Payments*. Your billing software's own export works too: "Bill No", "Party's Name", "Pending Amount", a title row and a total row are understood. CSV files work, also several at once.
2. **⬆ Import** checks every row first. With any mistake nothing changes, and the page lists the rows to fix. After an import the chats start fresh (leads stay), the clock is today's date, and the go-live baseline is saved (a later import keeps it).
3. **Invoice PDFs**: upload the real invoice PDFs, each named by its invoice number (e.g. `INV-102.pdf`; the number inside the PDF also works for simple PDFs). Every reminder carries a **statement PDF** (its invoices, total, payment link, bank details); the uploaded invoice PDFs follow it once it is sent.
4. **Back to demo data** returns to the invented data. The imported file is kept as `data/billing.before-demo-....json`.

Code: `backend/core/excel.py` (reads/writes .xlsx and CSV), `backend/core/billing.py` (the import), `backend/core/pdf.py` (statement PDF, which invoice a PDF belongs to). Saved in `data/billing.json`, `data/invoices/`, `data/statements/`. Promises, disputes and reminders sent are still kept in memory only: a restart or a new import starts them again.

## Let a colleague test it (same office Wi-Fi)

```
./venv/bin/python server.py --share
```
It prints a link (like `http://192.168.1.28:8081/chat`) and a password. Your colleague opens the link on the same Wi-Fi and types the password once (it lasts 12 hours). This computer never needs the password. Without `--share` the page stays closed to other computers.
The password is kept in `data/share.json`; delete it for a new one. Your computer must stay on with the server running. Office network only: it is plain http with one shared password, not for the internet.

## Leads (Enquiry agent)

Plain code around the AI, in `backend/agents/enquiry_agents/`. Settings are in `backend/fake_data.py`.

- **Lead sources page** (left menu): save an IndiaMART Pull API key or a Telegram bot token, choose the sales person for new leads, and see all leads by app. The keys are in `data/connections.json` (not in git, never shown again on the page). Code: `backend/core/connections.py`.
  - IndiaMART is asked every 5 minutes (their limit) while the server runs; after a stop it catches up to 7 days. Replies are not sent to these buyers: WhatsApp is simulated.
  - Telegram is a real chat: a reply is sent when it is approved, or at once if Shadow mode is off. Messages are read by your AI provider.
  - The form is at `/form`, only on this computer.
- **Capture** (`capture.py`): IndiaMART, Telegram, website form, email and missed calls all go through `capture()`. The page has a demo button for each. To send one yourself: `curl -X POST localhost:8081/chat/api/leads/website -H 'content-type: application/json' -d '{"name":"Test","phone":"9811111111","product":"PVC pipes"}'` (sources: `indiamart`, `telegram`, `website`, `email`, `missed_call`). The same phone or email is merged into one lead. A Telegram lead has no phone number, so it is not merged with other sources.
- **Questions**: product, quantity, city, date, then buyer type, at most two at a time. A message the AI is not sure about goes to a person and the lead gets one short holding reply a day.
- **Documents** (`documents.py`): the matching spec sheet plus the catalogue. They are demo pages until you put real links in `DOCUMENT_URLS`.
- **Score and calls** (`sales.py`): `LEAD_SCORING`, `QUALIFIED_NEEDS`, `CALL_DAYS`, `CALL_HOURS`. Calls are booked in this app only, not in a real calendar.
- **Follow-ups** (`followups.py`): `FOLLOW_UP_DAYS`, `COLD_AFTER_DAYS`, `FOLLOW_UP_TEMPLATES`. They stop on a reply, STOP, an order or a decline. Run them with **Send today's follow-ups**.
- **Funnel and export** (`funnel.py`, `backend/core/leads.py`): on the Enquiry desk, with CSV downloads (Google Sheets: File > Import).
- **Saved leads**: `data/leads.json` keeps leads and conversations after a restart. **Reset demo data** starts again and keeps the old file as `data/leads.before-reset-<time>.json`.

### Answering a customer the agent handed over

When an agent is not sure, it hands the chat to a person: the **Owner** gets a "needs a person" message, and the
agent's desk lists it under **Handed to a person**. Press **↩ Reply**, write (the agent's draft is filled in when there
is one) and **➤ Send to customer**: it goes out at once in your words, and the desk shows "answered by Owner".
**✓ Done, no reply** closes it without a message (e.g. you phoned them).

### Demo catalogue, scoring, follow-ups, morning run

- **Catalogue PDFs**: `PRODUCT_SHEETS` in `backend/fake_data.py` becomes a full catalogue and one spec sheet per product (sizes, standards, packing, never prices), made by `documents.py`. When a buyer asks, the right PDFs go with the reply as files, on the page and in Telegram. Open them at `/docs/catalogue`, `/docs/cpvc-pipes`... To send your own files instead, put their links in `DOCUMENT_URLS`.
- **Scoring** (`LEAD_SCORING`): also `large_order` points from a quantity in `large_quantity` (500 pcs, 1000 kg, 1 ton...) and `urgent` points when needed within `urgent_days`.
- **Follow-up history**: each follow-up's date is kept, shown on the Enquiry desk and in the Leads CSV ("Follow-up dates").
- **Morning run**: every day at `AUTO_RUN_AT` (9:30 on the demo clock) the `AUTO_JOBS` run by themselves: Collection reminders and lead follow-ups. They still wait for approval while Shadow mode is on, and the Owner gets a "Morning run" message. Move the clock **+1 day** to see it within a minute. `AUTO_JOBS = []` turns it off.

## Test

```bash
./venv/bin/python -m pytest backend/tests -q            # code, no AI calls
./venv/bin/python -m backend.evals.run --agent order    # prompts, with the real AI
```

## Good to know

- If the NVIDIA model fails, a backup model (`NVIDIA_BACKUP_MODEL`) answers instead. It is slower.
- The demo clock starts on 9 Dec 2026, to match the invented invoices and orders.
- Restarting the server clears chats and saved data, except leads and their conversations. Attached files stay in `uploads/`.
- Voice notes are sent to NVIDIA's Whisper and answered like typed words. This needs `NVIDIA_API_KEY` and ffmpeg (`brew install ffmpeg`).
- Photos and PDFs are not read: they go to the owner.
- There is no login. It answers only on your own computer, so don't put it on the internet as it is.
