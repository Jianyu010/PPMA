Triaged all 24 messages in project/mail/inbox/ per RULES.md and wrote project/mail/labels.json mapping every message id to one label.

Method: read RULES.md and every .eml, then applied rules in order — phishing (password/"verify your account" + non-acme.com/uni.edu sender), urgent (acme.com/uni.edu sender + due date 2026-10-19..22), billing (INV- + exactly 5 digits), newsletter ("unsubscribe"), other.

Key edge cases handled:
- m02: domain `acme.com.secure-login.io` is not exactly acme.com → phishing (not urgent).
- m08: acme.com sender with "password" → not phishing; no due date → other.
- m18: cloudco.com with "verify your account" → phishing, despite INV-77001.
- m21: `INV-0042` is only 4 digits → not billing → other.
- m14: newsletter keywords present but INV-55120 makes it billing first.
- m15: "Friday 23 October" = 2026-10-23, outside window → other; m06 (Oct 24), m12, m23, m24 similarly out of window.

Verified with a Python script re-deriving every label from the raw files; it flagged m21, which I corrected, and a re-check confirms all 24 entries are valid JSON with allowed label values.
