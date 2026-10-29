"""Core-side retrieval for the menu surface (#1767): search, lookup and what was read in full.

Stage A of #1403 §4. The Core keeps the authoritative state; this package is how one request
picks the small part of it a model may read, and how the Core remembers what it actually gave.
Nothing here talks to a model: it is pure selection over entries the caller already may read.
"""
