"""Flow policy: what may leave PPMA, and to which app or engine (ADR-0033).

Sensing is open, egress is cleared. ``labels`` resolves event sources to sensitivity labels and
an entry to the sources that shaped it; ``state`` reads and writes the owner's clearances, labels
and the pending flows; ``check`` decides whether a command's flow may reach its target.
"""
