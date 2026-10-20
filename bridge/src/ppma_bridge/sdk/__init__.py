"""Generic, app-agnostic runtime that turns a manifest plus tool handlers into a contract app.

``AppRuntime`` is the shared engine for every PPMA suite app (ARCHITECTURE.md §2): it registers
the manifest, streams commands, applies the app-side execution policy, exposes pending
confirmations to the app UI, executes each command at most once, and reports one durable
``command.outcome`` per command. It names no app.
"""

from ppma_bridge.sdk.calls import Handler, LocalHandler, Refused, ToolCall
from ppma_bridge.sdk.clock import Clock, ManualClock, SystemClock
from ppma_bridge.sdk.decisions import Decision, DecisionAction, accept, dismiss, modify, reject
from ppma_bridge.sdk.ids import IdSource
from ppma_bridge.sdk.imports import ImportItem, ImportSession
from ppma_bridge.sdk.paths import DATA_ROOT_ENV, app_data_dir
from ppma_bridge.sdk.runtime import AppRuntime, Confirmation, Question, ResourceReader
from ppma_bridge.sdk.store import CommandState, Store

__all__ = [
    "DATA_ROOT_ENV",
    "AppRuntime",
    "Clock",
    "CommandState",
    "Confirmation",
    "Decision",
    "DecisionAction",
    "Handler",
    "IdSource",
    "ImportItem",
    "ImportSession",
    "LocalHandler",
    "ManualClock",
    "Question",
    "Refused",
    "ResourceReader",
    "Store",
    "SystemClock",
    "ToolCall",
    "accept",
    "app_data_dir",
    "dismiss",
    "modify",
    "reject",
]
