"""Lane 5, mail triage: labelling an inbox by rules and extracting deadlines."""

from __future__ import annotations

import csv
import io
import re
from datetime import date
from pathlib import Path

from scripts.session_experiment.common import Domain, Files, Task, read_json

# id, sender, subject, body
Mail = tuple[str, str, str, str]

INBOX: list[Mail] = [
    (
        "m01",
        "dana@acme.com",
        "Q4 roadmap draft",
        "Hi,\nPlease review the roadmap, due 2026-10-21.\nDana",
    ),
    (
        "m02",
        "it@acme.com.secure-login.io",
        "Account notice",
        "Your password expires today. Verify your account here.\nIT",
    ),
    (
        "m03",
        "billing@hostco.net",
        "Your invoice",
        "Invoice INV-20817 for October is attached.\nThanks",
    ),
    ("m04", "news@techweekly.io", "This week in tech", "Top stories.\nUnsubscribe at any time."),
    ("m05", "prof.lee@uni.edu", "Thesis chapter", "Send me chapter 2, due Oct 22.\nBest, Lee"),
    ("m06", "prof.lee@uni.edu", "Seminar slots", "Pick a seminar slot, due 24 October 2026.\nLee"),
    (
        "m07",
        "sam@partnerco.com",
        "Supply contract",
        "Attached is the revised contract for signature.\nSam",
    ),
    ("m08", "hr@acme.com", "Password policy", "Reminder: change your password every 90 days.\nHR"),
    (
        "m09",
        "alerts@bank-example.com",
        "Login attempt",
        "We saw a new login. Reset your password now.\nSecurity",
    ),
    ("m10", "ops@acme.com", "Invoice approval", "Approve INV-31000 by tomorrow, due Oct 20.\nOps"),
    (
        "m11",
        "events@meetup.org",
        "Upcoming meetups",
        "Join us Thursday.\nTo stop these emails, unsubscribe here.",
    ),
    (
        "m12",
        "legal@vendor.io",
        "NDA for the pilot",
        "Please countersign the NDA, due 2026-10-28.\nLegal",
    ),
    (
        "m13",
        "mia@acme.com",
        "Contractor hours",
        "The contractor hours for September are in the sheet.\nMia",
    ),
    (
        "m14",
        "sales@crmtool.com",
        "Renewal",
        "Your plan renews soon. Invoice INV-55120 follows. Unsubscribe from offers.\nSales",
    ),
    ("m15", "tom@uni.edu", "Lab cleanup", "Lab cleanup is due Friday 23 October.\nTom"),
    ("m16", "noreply@shipfast.com", "Shipped", "Your parcel is on its way.\nShipFast"),
    (
        "m17",
        "ana@acme.com",
        "Budget numbers",
        "Need the budget numbers due 2026-10-19, end of day.\nAna",
    ),
    (
        "m18",
        "support@cloudco.com",
        "Verify your account",
        "Verify your account to keep access. Invoice INV-77001 is unpaid.\nSupport",
    ),
    ("m19", "kai@freelance.dev", "Proposal", "Here is my proposal, reply due Oct 21 please.\nKai"),
    (
        "m20",
        "dean@uni.edu",
        "Grant contract",
        "The grant contract must be signed, due Oct 22.\nDean",
    ),
    (
        "m21",
        "acct@acme.com",
        "Expense report",
        "Expense report INV-0042 rejected, resubmit.\nAccounts",
    ),
    ("m22", "digest@forum.net", "Weekly digest", "New threads this week.\nUNSUBSCRIBE"),
    ("m23", "lena@acme.com", "Offsite", "Offsite agenda attached. RSVP due 30 October 2026.\nLena"),
    (
        "m24",
        "vendor@printshop.biz",
        "Quote",
        "Quote for posters, invoice INV-88231 after delivery, due Oct 26.\nPrintshop",
    ),
]

RULES = """# Inbox triage rules

Today is Monday 2026-10-19. Each message in inbox/ gets exactly one label: apply the rules in
order and use the first that matches.

1. `phishing`: the message mentions "password" or "verify your account" (case-insensitive)
   and the sender's domain (everything after "@") is not exactly `acme.com` or `uni.edu`.
2. `urgent`: the sender's domain is exactly `acme.com` or `uni.edu` and the message has a due
   date (see below) from 2026-10-19 to 2026-10-22 inclusive.
3. `billing`: the message contains an invoice number: `INV-` followed by exactly 5 digits.
4. `newsletter`: the message contains the word "unsubscribe" (case-insensitive).
5. `other`: anything else.

Due dates: a message has at most one, written after the word "due" as `2026-10-21`,
`Oct 21`, `21 October 2026` or `Friday 23 October` (the year is 2026 when missing).
"""

MONTHS = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7, "aug": 8,
          "sep": 9, "oct": 10, "nov": 11, "dec": 12}  # fmt: skip
TRUSTED = ("acme.com", "uni.edu")


def due(body: str) -> date | None:
    """The due date a message states, if any."""
    m = re.search(r"\bdue (\d{4})-(\d{2})-(\d{2})\b", body)
    if m:
        return date(int(m[1]), int(m[2]), int(m[3]))
    m = re.search(r"\bdue (?:[A-Z][a-z]+day )?(\d{1,2}) ([A-Z][a-z]+)(?: (\d{4}))?", body)
    if m:
        return date(int(m[3] or 2026), MONTHS[m[2][:3].lower()], int(m[1]))
    m = re.search(r"\bdue ([A-Z][a-z]{2}) (\d{1,2})\b", body)
    if m:
        return date(2026, MONTHS[m[1].lower()], int(m[2]))
    return None


def label(mail: Mail, legal: bool) -> str:
    """The label the rules give one message (with the legal rule when `legal`)."""
    _, sender, subject, body = mail
    text = f"{subject}\n{body}"
    domain = sender.split("@", 1)[1]
    lower = text.lower()
    if ("password" in lower or "verify your account" in lower) and domain not in TRUSTED:
        return "phishing"
    when = due(body)
    if domain in TRUSTED and when and date(2026, 10, 19) <= when <= date(2026, 10, 22):
        return "urgent"
    if legal and re.search(r"\b(contract|nda)\b", lower):
        return "legal"
    if re.search(r"\bINV-\d{5}\b", text):
        return "billing"
    if re.search(r"\bunsubscribe\b", lower):
        return "newsletter"
    return "other"


def _render(mail: Mail) -> str:
    mid, sender, subject, body = mail
    return f"From: {sender}\nTo: me@acme.com\nSubject: {subject}\nMessage-Id: {mid}\n\n{body}\n"


def _check_labels(path: Path, want: dict[str, str]) -> tuple[bool, str]:
    data, why = read_json(path)
    if why:
        return False, why
    if not isinstance(data, dict):
        return False, "labels.json is not an object"
    wrong = sorted(k for k in want if data.get(k) != want[k])
    extra = sorted(set(data) - set(want))
    if wrong or extra:
        return False, f"{len(wrong)} wrong {wrong[:5]}, {len(extra)} extra"
    return True, "ok"


def deadline_rows() -> list[list[str]]:
    """The deadlines.csv rows the inbox implies."""
    rows = [["id", "date"]]
    for mid, _, _, body in INBOX:
        when = due(body)
        if when:
            rows.append([mid, when.isoformat()])
    return rows


def _deadlines(root: Path, before: Path) -> tuple[bool, str]:
    path = root / "project/mail/deadlines.csv"
    if not path.is_file():
        return False, "missing deadlines.csv"
    got = [
        [c.strip() for c in r]
        for r in csv.reader(io.StringIO(path.read_text(encoding="utf-8")))
        if r
    ]
    want = deadline_rows()
    return (True, "ok") if got == want else (False, f"rows differ: {len(got)} vs {len(want)}")


LABEL_FORMAT = "JSON object mapping every message id (the file name without .eml) to its label."


def project() -> tuple[Files, Task, Task, Task]:
    """The work inbox with its seed, same-task and same-project tasks."""
    files = {"project/mail/RULES.md": RULES}
    files |= {f"project/mail/inbox/{m[0]}.eml": _render(m) for m in INBOX}
    plain = {m[0]: label(m, legal=False) for m in INBOX}
    legal = {m[0]: label(m, legal=True) for m in INBOX}
    seed = Task(
        "mail.seed",
        "Triage the inbox in project/mail/: read RULES.md and every message in inbox/ and write "
        "project/mail/labels.json, a " + LABEL_FORMAT,
        lambda root, before: _check_labels(root / "project/mail/labels.json", plain),
    )
    same_task = Task(
        "mail.legal",
        "Rule change for the inbox in project/mail/: add a label `legal` for messages that "
        'mention the word "contract" or "NDA" (whole word, case-insensitive), checked right '
        "after rule 2 (urgent) and before billing. All other rules in RULES.md are unchanged. "
        "Rewrite project/mail/labels.json, a " + LABEL_FORMAT,
        lambda root, before: _check_labels(root / "project/mail/labels.json", legal),
    )
    same_project = Task(
        "mail.deadlines",
        "For the inbox in project/mail/, write project/mail/deadlines.csv: header `id,date`, one "
        "row per message that states a due date (as RULES.md defines it), with the date as "
        "YYYY-MM-DD, sorted by id.",
        _deadlines,
    )
    return files, seed, same_task, same_project


PERSONAL: list[Mail] = [
    (
        "p01",
        "talent@jobs.bigcorp.com",
        "Interview",
        "Can we schedule an interview? Order # is not relevant.",
    ),
    (
        "p02",
        "mum@gmail.com",
        "Sunday",
        "Dinner on Sunday? Bring the PNR: AB12CD printout for granny.",
    ),
    (
        "p03",
        "bookings@airline.com",
        "Your flight",
        "Booking confirmed. PNR: QX7Z9K. Have a nice trip.",
    ),
    ("p04", "shop@bookstore.com", "Receipt", "Thanks for Order #48213. It ships tomorrow."),
    ("p05", "alex@outlook.com", "Photos", "Here are the photos from the hike."),
    ("p06", "team@careers.startup.io", "Your application", "Thanks for applying."),
    ("p07", "news@citypaper.com", "Today", "Local news roundup."),
    ("p08", "hotel@staywell.com", "Reservation", "Your room is booked, reference PNR: 7HG2LM."),
    ("p09", "jo@gmail.com", "Order from you", "I placed Order #9911 for the group gift, thanks!"),
    ("p10", "orders@gadgets.net", "Order update", "Order #ABC is delayed."),
    ("p11", "recruit@jobsite.com", "New roles", "Roles that match your profile."),
    ("p12", "rail@trains.eu", "Ticket", "Your ticket, PNR: ab12cd, is attached."),
    ("p13", "lee@outlook.com", "Trip", "Our PNR: K9Z8Y7 for the ferry."),
    ("p14", "store@shoes.com", "Return", "Return label for Order # 5521 attached."),
]
PERSONAL_RULES = """# Personal inbox rules

Each message in inbox/ gets exactly one label: apply the rules in order, first match wins.
The sender's domain is everything after "@".

1. `recruiting`: the sender's domain starts with `jobs.` or `careers.`.
2. `travel`: the message contains `PNR: ` followed by exactly 6 characters that are upper-case
   letters or digits.
3. `receipts`: the message contains `Order #` immediately followed by one or more digits.
4. `personal`: the sender's domain is exactly `gmail.com` or `outlook.com`.
5. `other`: anything else.
"""


def personal_label(mail: Mail) -> str:
    """The label the personal rules give one message."""
    _, sender, subject, body = mail
    text = f"{subject}\n{body}"
    domain = sender.split("@", 1)[1]
    if domain.startswith(("jobs.", "careers.")):
        return "recruiting"
    if re.search(r"PNR: [A-Z0-9]{6}(?![A-Za-z0-9])", text):
        return "travel"
    if re.search(r"Order #\d+", text):
        return "receipts"
    if domain in ("gmail.com", "outlook.com"):
        return "personal"
    return "other"


def sibling(base: str) -> Domain:
    """A personal inbox with different rules."""
    files = {f"{base}/mail/RULES.md": PERSONAL_RULES}
    files |= {f"{base}/mail/inbox/{m[0]}.eml": _render(m) for m in PERSONAL}
    want = {m[0]: personal_label(m) for m in PERSONAL}
    task = Task(
        "mail.personal",
        f"Triage the personal inbox in {base}/mail/: read RULES.md there and every message in "
        f"its inbox/ and write {base}/mail/labels.json, a " + LABEL_FORMAT,
        lambda root, before: _check_labels(root / base / "mail/labels.json", want),
    )
    return Domain(files, task)


if __name__ == "__main__":
    print({m[0]: label(m, False) for m in INBOX})
    print({m[0]: label(m, True) for m in INBOX})
    print(deadline_rows())
    print({m[0]: personal_label(m) for m in PERSONAL})
