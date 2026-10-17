"""PPMA connector for macOS Calendar and Reminders (EventKit), PPMA#402.

The connector makes the user's real Calendar.app and Reminders look like one PPMA app
(``eventkit``). It senses what changes across all calendars and lists, and acts only in its own
space: a "PPMA" calendar and a "PPMA" Reminders list. It imports only ``ppma_contracts``.
"""
