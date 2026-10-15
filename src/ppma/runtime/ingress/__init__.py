"""Runtime ingress — where every app message enters.

``doorbell`` (validate, dedupe, ingress rules, record), ``router`` (System-1 triage to a
lane) and ``sequencer`` (the demo's durable inbound stage with a canonical record order).
"""
