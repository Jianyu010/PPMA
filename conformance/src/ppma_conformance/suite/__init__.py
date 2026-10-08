"""The black-box conformance tests, grouped by contract section.

Run with ``PPMA_BASE_URL=... pytest --pyargs ppma_conformance.suite``. Tests skip when
``PPMA_BASE_URL`` is unset; behavioural checks that need the backend to emit something skip with
a reason when nothing arrives within ``PPMA_CONFORMANCE_TIMEOUT``.
"""
