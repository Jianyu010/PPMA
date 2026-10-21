"""PPMA connector for Outlook Calendar and Microsoft To Do (PPMA#411).

The connector makes the user's real Outlook calendar and Microsoft To Do look like one PPMA app
(``outlook``), through Microsoft Graph. It senses what changes across all calendars and task
lists, and acts only in its own space: a "PPMA" calendar and a "PPMA" To Do list. The sign-in
token lives in the OS keyring and never reaches PPMA.
"""
