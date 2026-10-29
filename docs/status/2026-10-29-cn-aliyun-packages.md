- 2026-10-29 — **CN CI uses Aliyun for locked Python packages (#1985)**: the check and GUI
  lanes validate the original lock before mapping PyPI artifact URLs to the mirror, preserving
  versions and hashes for uv's locked installation.
