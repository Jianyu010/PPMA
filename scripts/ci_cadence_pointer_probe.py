"""Read-only GraphQL schema preflight for #1284's disconnected Weekly pointer CAS.

This never calls a GraphQL mutation, writes a ref, or infers write permission.
Only a trusted main workflow may run it with its read-only GITHUB_TOKEN.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path

QUERY = """query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) { id nameWithOwner }
  __schema { mutationType { fields { name } } }
  updateRefsInput: __type(name: "UpdateRefsInput") {
    kind inputFields { name }
  }
  refUpdate: __type(name: "RefUpdate") {
    kind inputFields { name }
  }
}"""
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")


def _names(value: object) -> set[str] | None:
    if not isinstance(value, list):
        return None
    names: set[str] = set()
    for item in value:
        if not isinstance(item, Mapping) or not isinstance(item.get("name"), str):
            return None
        names.add(item["name"])
    return names


def assess(response: object, *, repo: str) -> dict[str, object]:
    """Return only redacted schema facts; neither a permission nor CAS verdict."""
    result: dict[str, object] = {
        "schema_version": 1,
        "mode": "read-only GraphQL introspection; no mutation or ref write",
        "repository": repo,
        "state": "BLOCKED",
        "reason": "schema evidence unavailable",
        "update_refs_declared": False,
        "inputs_declared": False,
        "repository_readable": False,
        "write_permission": "NOT_PROBED",
        "pointer_cas": "NOT_AUTHORIZED",
        "stable_release": "NOT_AUTHORIZED",
    }
    if not isinstance(response, Mapping) or response.get("errors"):
        return result
    data = response.get("data")
    if not isinstance(data, Mapping):
        return result
    repository = data.get("repository")
    if (
        not isinstance(repository, Mapping)
        or repository.get("nameWithOwner") != repo
        or not isinstance(repository.get("id"), str)
        or not repository["id"]
    ):
        result["reason"] = "repository identity unavailable or mismatched"
        return result
    result["repository_readable"] = True
    schema = data.get("__schema")
    mutation = schema.get("mutationType") if isinstance(schema, Mapping) else None
    fields = _names(mutation.get("fields")) if isinstance(mutation, Mapping) else None
    if fields is None or "updateRefs" not in fields:
        result["reason"] = "atomic updateRefs mutation not visible in schema"
        return result
    result["update_refs_declared"] = True
    update_input = data.get("updateRefsInput")
    ref_update = data.get("refUpdate")
    input_names = (
        _names(update_input.get("inputFields"))
        if isinstance(update_input, Mapping) and update_input.get("kind") == "INPUT_OBJECT"
        else None
    )
    ref_names = (
        _names(ref_update.get("inputFields"))
        if isinstance(ref_update, Mapping) and ref_update.get("kind") == "INPUT_OBJECT"
        else None
    )
    if (
        input_names is None
        or not {"repositoryId", "refUpdates"} <= input_names
        or ref_names is None
        or not {"name", "beforeOid", "afterOid", "force"} <= ref_names
    ):
        result["reason"] = "atomic CAS input fields not visible in schema"
        return result
    result["inputs_declared"] = True
    result["state"] = "SCHEMA_OBSERVED"
    result["reason"] = "read-only schema shape observed; write permission and CAS untested"
    return result


def _query(token: str, repo: str) -> object:
    owner, name = repo.split("/", 1)
    payload = {"query": QUERY, "variables": {"owner": owner, "name": name}}
    request = urllib.request.Request(
        os.environ.get("GITHUB_GRAPHQL_URL", "https://api.github.com/graphql"),
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "ppma-weekly-pointer-readonly-probe",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        raw = response.read(1_000_001)
    if len(raw) > 1_000_000:
        raise ValueError("oversized schema response")
    return json.loads(raw)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    repo: str = args.repo
    token = os.environ.get("GITHUB_TOKEN", "")
    if _REPO.fullmatch(repo) is None or not token:
        report = assess(None, repo=repo)
    else:
        try:
            report = assess(_query(token, repo), repo=repo)
        except urllib.error.HTTPError as exc:
            exc.close()
            report = assess(None, repo=repo)
        except (OSError, ValueError, http.client.HTTPException):
            report = assess(None, repo=repo)
    os.umask(0o077)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    print(f"Weekly pointer schema probe: {report['state']} ({report['reason']})")
    return 0 if report["state"] == "SCHEMA_OBSERVED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
