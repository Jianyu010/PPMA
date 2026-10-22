"""The real store: macOS Calendar and Reminders through EventKit (PyObjC), macOS only.

macOS asks the user once for full access to calendars and to reminders; the process that runs
the connector holds that permission. The connector creates a "PPMA" calendar and a "PPMA"
Reminders list in the default account and writes only there; ``--check`` opens the store with
``create=False`` and creates nothing. A recurring event's occurrences
share an EventKit identifier, so an occurrence's id here is ``<identifier>@<start>``.
"""

import threading
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

import EventKit  # type: ignore[import-untyped, import-not-found, unused-ignore]
from Foundation import (  # type: ignore[import-untyped, import-not-found, unused-ignore]
    NSCalendar,
    NSDate,
)

from ppma_eventkit.store import (
    PPMA_NAME,
    CalendarInfo,
    Event,
    ListInfo,
    NotFound,
    NotPpmaItem,
    Reminder,
    check_report,
    ppma_only,
)

EVENTS, REMINDERS = 0, 1
"""``EKEntityTypeEvent`` and ``EKEntityTypeReminder``."""
FULL_ACCESS = 3
"""``EKAuthorizationStatusFullAccess`` (``Authorized`` before macOS 14)."""
THIS_EVENT = 0
"""``EKSpanThisEvent``."""
WAIT = 30.0
"""Seconds to wait for EventKit's asynchronous answers."""
ACCESS_WAIT = 600.0
"""Seconds to wait for the user to answer macOS's access prompt."""


class AccessDenied(Exception):
    """The user has not given this process full access to calendars or reminders."""


def _date(value: datetime) -> Any:
    return NSDate.dateWithTimeIntervalSince1970_(value.timestamp())


def _time(value: Any) -> datetime | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value.timeIntervalSince1970(), UTC)


def _wait(start: Any, timeout: float = WAIT) -> Any:
    """Call an EventKit method that answers through a completion block, and wait for it."""
    done = threading.Event()
    answer: list[Any] = []

    def complete(*values: Any) -> None:
        answer.extend(values)
        done.set()

    start(complete)
    if not done.wait(timeout):
        raise TimeoutError("EventKit did not answer in time")
    return answer


def _check(result: Any) -> None:
    """PyObjC returns ``(ok, error)`` for EventKit's ``error:`` out-parameter."""
    ok, error = result if isinstance(result, tuple) else (result, None)
    if not ok:
        raise RuntimeError(str(error.localizedDescription()) if error else "EventKit refused")


def _same(calendar: Any, own: Any) -> bool:
    """Whether ``calendar`` is PPMA's own (``own`` is ``None`` when the store did not create it)."""
    return own is not None and calendar.calendarIdentifier() == own.calendarIdentifier()


class EventKitStore:
    """Calendar and Reminders through one ``EKEventStore``; calls are serialized by the caller."""

    def __init__(self, *, create: bool = True) -> None:
        """Ask for access; find PPMA's calendar and list, creating them only if ``create``.

        The connector (``create``) needs both kinds of access and raises ``AccessDenied``
        without one. ``--check`` (not ``create``) goes on with what it was given, so its report
        can say which access is missing.
        """
        self.ek = EventKit.EKEventStore.alloc().init()
        self.allowed: frozenset[str] = frozenset()
        self.granted = {kind: self._access(kind, required=create) for kind in (EVENTS, REMINDERS)}
        if create:
            self.calendar = self._own(EVENTS)
            self.list = self._own(REMINDERS)
        else:
            self.calendar = self._find(EVENTS) if self.granted[EVENTS] else None
            self.list = self._find(REMINDERS) if self.granted[REMINDERS] else None

    def _access(self, kind: int, *, required: bool = True) -> bool:
        """Whether this process has full access to ``kind``, asking once; raise if ``required``."""
        if EventKit.EKEventStore.authorizationStatusForEntityType_(kind) == FULL_ACCESS:
            return True
        if kind == EVENTS and hasattr(self.ek, "requestFullAccessToEventsWithCompletion_"):
            granted = _wait(self.ek.requestFullAccessToEventsWithCompletion_, ACCESS_WAIT)[0]
        elif kind == REMINDERS and hasattr(self.ek, "requestFullAccessToRemindersWithCompletion_"):
            granted = _wait(self.ek.requestFullAccessToRemindersWithCompletion_, ACCESS_WAIT)[0]
        else:
            granted = _wait(lambda done: self.ek.requestAccessToEntityType_completion_(kind, done))[
                0
            ]
        if not granted and required:
            what = "calendars" if kind == EVENTS else "reminders"
            raise AccessDenied(
                f"Give this app full access to {what} in System Settings → Privacy & Security."
            )
        return bool(granted)

    def _find(self, kind: int) -> Any:
        """The writable calendar (or list) named ``PPMA``, or ``None``."""
        for calendar in self.ek.calendarsForEntityType_(kind) or []:
            if calendar.title() == PPMA_NAME and calendar.allowsContentModifications():
                return calendar
        return None

    def _own(self, kind: int) -> Any:
        """Find or create the calendar (or list) named ``PPMA``."""
        found = self._find(kind)
        if found is not None:
            return found
        default = (
            self.ek.defaultCalendarForNewEvents()
            if kind == EVENTS
            else self.ek.defaultCalendarForNewReminders()
        )
        if default is None:
            raise RuntimeError("No account to create the PPMA calendar in; add one in Calendar.")
        calendar = EventKit.EKCalendar.calendarForEntityType_eventStore_(kind, self.ek)
        calendar.setTitle_(PPMA_NAME)
        calendar.setSource_(default.source())
        _check(self.ek.saveCalendar_commit_error_(calendar, True, None))
        return calendar

    def _event(self, raw: Any) -> Event:
        start = _time(raw.startDate())
        end = _time(raw.endDate())
        if start is None or end is None:
            raise RuntimeError("EventKit returned an event without a start or end")
        item_id = str(raw.eventIdentifier())
        if raw.hasRecurrenceRules():
            item_id = f"{item_id}@{start.isoformat()}"
        location = raw.location()
        calendar_id = str(raw.calendar().calendarIdentifier())
        ppma = _same(raw.calendar(), self.calendar)
        return Event(
            id=item_id,
            title=str(raw.title() or ""),
            start=start,
            end=end,
            all_day=bool(raw.isAllDay()),
            calendar=str(raw.calendar().title()),
            location=str(location) if location else None,
            ppma=ppma,
            created_at=_time(raw.creationDate()),
            calendar_id=calendar_id,
            writable=ppma
            or (calendar_id in self.allowed and bool(raw.calendar().allowsContentModifications())),
        )

    def _reminder(self, raw: Any) -> Reminder:
        components = raw.dueDateComponents()
        due = (
            _time(NSCalendar.currentCalendar().dateFromComponents_(components))
            if components is not None
            else None
        )
        return Reminder(
            id=str(raw.calendarItemIdentifier()),
            title=str(raw.title() or ""),
            list=str(raw.calendar().title()),
            list_id=str(raw.calendar().calendarIdentifier()),
            due=due,
            completed=bool(raw.isCompleted()),
            completed_at=_time(raw.completionDate()),
            ppma=_same(raw.calendar(), self.list),
            created_at=_time(raw.creationDate()),
        )

    def calendars(self) -> list[CalendarInfo]:
        """The calendars PPMA could be allowed to change: writable, not PPMA's own."""
        return [
            CalendarInfo(
                str(c.calendarIdentifier()),
                str(c.title()),
                str(c.source().title()) if c.source() is not None else "",
            )
            for c in self.ek.calendarsForEntityType_(EVENTS) or []
            if c.allowsContentModifications() and not _same(c, self.calendar)
        ]

    def set_allowed(self, calendar_ids: Iterable[str]) -> None:
        """Calendars the owner switched on in PPMA (learned from PPMA, never from a file)."""
        self.allowed = frozenset(calendar_ids)

    def _raw_event(self, item_id: str) -> Any:
        return self.ek.eventWithIdentifier_(item_id.partition("@")[0])

    def _raw_reminder(self, item_id: str) -> Any:
        raw = self.ek.calendarItemWithIdentifier_(item_id)
        return raw if raw is not None and isinstance(raw, EventKit.EKReminder) else None

    def check(self, start: datetime, end: datetime) -> dict[str, object]:
        """Counts only, for ``ppma-eventkit --check``: what this process can see. Writes nothing."""
        status = EventKit.EKEventStore.authorizationStatusForEntityType_
        events, reminders = self.granted[EVENTS], self.granted[REMINDERS]
        lists = [
            ListInfo(str(c.calendarIdentifier()), str(c.title()))
            for c in self.ek.calendarsForEntityType_(REMINDERS) or []
        ]
        return check_report(
            access={"calendars": int(status(EVENTS)), "reminders": int(status(REMINDERS))},
            calendars=len(list(self.ek.calendarsForEntityType_(EVENTS) or [])) if events else None,
            events=len(self.events(start, end)) if events else None,
            lists=lists if reminders else None,
            reminders=self.reminders(start) if reminders else None,
            ppma_calendar=(self.calendar is not None) if events else None,
            ppma_list=(self.list is not None) if reminders else None,
        )

    def events(self, start: datetime, end: datetime) -> list[Event]:
        predicate = self.ek.predicateForEventsWithStartDate_endDate_calendars_(
            _date(start), _date(end), None
        )
        return [self._event(raw) for raw in self.ek.eventsMatchingPredicate_(predicate) or []]

    def event(self, item_id: str) -> Event | None:
        raw = self._raw_event(item_id)
        return None if raw is None else self._event(raw)

    def reminders(self, completed_since: datetime) -> list[Reminder]:
        found: dict[str, Reminder] = {}
        for predicate in (
            self.ek.predicateForIncompleteRemindersWithDueDateStarting_ending_calendars_(
                None, None, None
            ),
            self.ek.predicateForCompletedRemindersWithCompletionDateStarting_ending_calendars_(
                _date(completed_since), None, None
            ),
        ):
            answer = _wait(
                lambda done, p=predicate: self.ek.fetchRemindersMatchingPredicate_completion_(
                    p, done
                )
            )
            for raw in answer[0] or []:
                item = self._reminder(raw)
                found[item.id] = item
        return list(found.values())

    def reminder(self, item_id: str) -> Reminder | None:
        raw = self._raw_reminder(item_id)
        return None if raw is None else self._reminder(raw)

    def add_event(
        self,
        title: str,
        start: datetime,
        end: datetime,
        location: str | None,
        calendar_id: str | None = None,
    ) -> Event:
        target = self.calendar
        if calendar_id is not None and not (
            self.calendar is not None and calendar_id == self.calendar.calendarIdentifier()
        ):
            if calendar_id not in self.allowed:
                raise NotPpmaItem("That calendar is not one the owner allowed PPMA to change.")
            target = self.ek.calendarWithIdentifier_(calendar_id)
            if target is None or not target.allowsContentModifications():
                raise NotFound("That calendar no longer exists or cannot be changed.")
        raw = EventKit.EKEvent.eventWithEventStore_(self.ek)
        raw.setTitle_(title)
        raw.setStartDate_(_date(start))
        raw.setEndDate_(_date(end))
        raw.setCalendar_(target)
        if location:
            raw.setLocation_(location)
        _check(self.ek.saveEvent_span_commit_error_(raw, THIS_EVENT, True, None))
        return self._event(raw)

    def move_event(self, item_id: str, start: datetime, end: datetime) -> Event:
        ppma_only(self.event(item_id))
        raw = self._raw_event(item_id)
        raw.setStartDate_(_date(start))
        raw.setEndDate_(_date(end))
        _check(self.ek.saveEvent_span_commit_error_(raw, THIS_EVENT, True, None))
        return self._event(raw)

    def remove_event(self, item_id: str) -> None:
        ppma_only(self.event(item_id))
        _check(
            self.ek.removeEvent_span_commit_error_(self._raw_event(item_id), THIS_EVENT, True, None)
        )

    def add_reminder(self, title: str, due: datetime | None) -> Reminder:
        raw = EventKit.EKReminder.reminderWithEventStore_(self.ek)
        raw.setTitle_(title)
        raw.setCalendar_(self.list)
        if due is not None:
            calendar = NSCalendar.currentCalendar()
            units = 0x4 | 0x8 | 0x10 | 0x20 | 0x40  # year, month, day, hour, minute
            raw.setDueDateComponents_(calendar.components_fromDate_(units, _date(due)))
            raw.addAlarm_(EventKit.EKAlarm.alarmWithAbsoluteDate_(_date(due)))
        _check(self.ek.saveReminder_commit_error_(raw, True, None))
        return self._reminder(raw)

    def complete_reminder(self, item_id: str) -> Reminder:
        ppma_only(self.reminder(item_id))
        raw = self._raw_reminder(item_id)
        if raw is None:
            raise NotFound("The item no longer exists.")
        raw.setCompleted_(True)
        _check(self.ek.saveReminder_commit_error_(raw, True, None))
        return self._reminder(raw)

    def remove_reminder(self, item_id: str) -> None:
        ppma_only(self.reminder(item_id))
        _check(self.ek.removeReminder_commit_error_(self._raw_reminder(item_id), True, None))
