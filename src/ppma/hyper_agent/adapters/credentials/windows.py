"""Access Windows Credential Manager from WSL using an explicitly configured native Python.

The helper uses the native Windows keyring backend only. Secrets travel over stdin/stdout
pipes, never argv, environment, files or error messages. No plaintext fallback is provided.
"""

import json
import subprocess

_HELPER = """
import json, sys
from keyring.backends.Windows import WinVaultKeyring
request = json.load(sys.stdin)
store = WinVaultKeyring()
operation, service, slot = request['operation'], request['service'], request['slot']
if operation == 'get':
    result = store.get_password(service, slot)
elif operation == 'set':
    store.set_password(service, slot, request['secret'])
    result = None
elif operation == 'delete':
    store.delete_password(service, slot)
    result = None
else:
    raise ValueError('unsupported operation')
print(json.dumps(result))
"""


class WindowsKeychain:
    """A keyring-shaped transport to the Windows user's native credential vault."""

    def __init__(self, python: str) -> None:
        self._python = python

    def _call(
        self, operation: str, service: str, slot: str, secret: str | None = None
    ) -> str | None:
        try:
            ran = subprocess.run(
                [self._python, "-I", "-c", _HELPER],
                input=json.dumps(
                    {"operation": operation, "service": service, "slot": slot, "secret": secret}
                ),
                text=True,
                capture_output=True,
                check=False,
                timeout=15,
            )
            if ran.returncode:
                raise RuntimeError("Windows credential vault refused the operation")
            result = json.loads(ran.stdout)
            if result is not None and not isinstance(result, str):
                raise ValueError("invalid credential response")
            return result
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError("Windows credential vault is unavailable") from exc

    def get_password(self, service: str, slot: str) -> str | None:
        """Read a credential without exposing it through logs."""
        return self._call("get", service, slot)

    def set_password(self, service: str, slot: str, secret: str) -> None:
        """Store a credential in Windows Credential Manager."""
        self._call("set", service, slot, secret)

    def delete_password(self, service: str, slot: str) -> None:
        """Remove one credential from Windows Credential Manager."""
        self._call("delete", service, slot)
