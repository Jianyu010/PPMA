"""PPMA conformance suite: black-box tests of the north contract against any backend URL.

Runs over HTTP only and never imports ``ppma`` — any backend that passes may serve the apps
(real PPMA, a Route-A agent backend, an Orbit facade).

Run: ``PPMA_BASE_URL=http://localhost:8000 pytest --pyargs ppma_conformance.suite``
"""
