"""Postman API wrapper (brief section 10): collection sync with the key from the keychain, no model.

Key: `qa-harness.<project_slug>.postman` (prefix `PMAK-`). The project's collection lives in `postman/` as
Collection v2.1 without secrets; `sync` creates it in the workspace from the profile (`postman.workspace_id`)
or replaces it by its UID, then reads it back to verify. Every write is an external write (rule 60): the
superagent plans it in run.json first and runs it only after the tester accepted the change list.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from scripts import keychain
from scripts.common import HarnessError, dumps, iso, write_text_atomic, direct_opener

ROOT = Path(__file__).resolve().parent.parent
COLLECTION = "postman/collection.postman_collection.json"
ENVIRONMENT = "postman/environment.postman_environment.json"
REMOTE = "postman/remote.json"
SECRET_KEYS = re.compile(r"token|secret|password|api[-_]?key|authorization|cookie", re.I)

API = "https://api.getpostman.com"


def transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> tuple[int, dict]:
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with direct_opener().open(request, timeout=timeout) as handle:
            return handle.status, json.loads(handle.read() or b"{}")
    except urllib.error.HTTPError as exc:
        with exc:  # an HTTPError holds the response body open until closed
            try:
                return exc.code, json.loads(exc.read() or b"{}")
            except json.JSONDecodeError:
                return exc.code, {}
    except urllib.error.URLError as exc:
        raise HarnessError(f"Postman API is not reachable: {exc.reason}") from None


class PostmanClient:
    def __init__(self, key: str, send: Callable = transport, timeout: float = 30):
        self._key, self.send, self.timeout = key, send, timeout

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        headers = {"X-Api-Key": self._key, "Accept": "application/json"}
        payload = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(body).encode()
        status, data = self.send(method, API + path, headers, payload, self.timeout)
        if status >= 400:
            error = (data or {}).get("error") or {}
            raise HarnessError(f"Postman {method} {path} failed with HTTP {status}: {error.get('name', '')} {error.get('message', '')}".strip())
        return data

    def workspaces(self) -> list[dict]:
        return [{"id": w["id"], "name": w["name"], "visibility": w.get("visibility")} for w in self.call("GET", "/workspaces").get("workspaces", [])]

    def create_collection(self, workspace_id: str, collection: dict) -> dict:
        return self.call("POST", f"/collections?workspace={workspace_id}", {"collection": collection})["collection"]

    def update_collection(self, uid: str, collection: dict) -> dict:
        return self.call("PUT", f"/collections/{uid}", {"collection": collection})["collection"]

    def get_collection(self, uid: str) -> dict:
        return self.call("GET", f"/collections/{uid}")["collection"]

    def delete_collection(self, uid: str) -> dict:
        return self.call("DELETE", f"/collections/{uid}")["collection"]

    def create_environment(self, workspace_id: str, environment: dict) -> dict:
        return self.call("POST", f"/environments?workspace={workspace_id}", {"environment": environment})["environment"]

    def update_environment(self, uid: str, environment: dict) -> dict:
        return self.call("PUT", f"/environments/{uid}", {"environment": environment})["environment"]

    def get_environment(self, uid: str) -> dict:
        return self.call("GET", f"/environments/{uid}")["environment"]


def from_profile(data: dict, runner=None, send: Callable = transport) -> PostmanClient:
    kwargs = {"runner": runner} if runner else {}
    return PostmanClient(keychain.read_secret(data, "postman", **kwargs), send=send)


def request_names(collection: dict) -> list[str]:
    """Flat list of request names, for the read-back check after a sync."""
    names = []

    def walk(items):
        for item in items or []:
            if "item" in item:
                walk(item["item"])
            else:
                names.append(item.get("name", ""))
    walk(collection.get("item"))
    return sorted(names)


def sync(client: PostmanClient, workspace_id: str, collection: dict, uid: str | None = None) -> dict:
    """Create or replace the collection, then verify by a read that the requests arrived."""
    result = client.update_collection(uid, collection) if uid else client.create_collection(workspace_id, collection)
    remote = client.get_collection(result["uid"])
    expected, actual = request_names(collection), request_names(remote)
    return {"uid": result["uid"], "created": uid is None, "verified": expected == actual, "requests": len(actual),
            "missing": sorted(set(expected) - set(actual))}


def check_environment(environment: dict, data: dict) -> None:
    """No secret values and no production base URL leave the machine (rules 8 and 9)."""
    from scripts import profile as profile_mod
    for value in environment.get("values") or []:
        text = str(value.get("value") or "")
        if text and (value.get("type") == "secret" or SECRET_KEYS.search(value.get("key", ""))):
            raise HarnessError(f"Environment value {value.get('key')!r} holds a secret; secrets never go to Postman, the "
                               "tester sets them in Postman's current value")
        if text.startswith("http") and profile_mod.is_production(text, data):
            raise HarnessError(f"Environment value {value.get('key')!r} looks like production; use a test environment (rule 8)")


def sync_project(root: Path, data: dict, client: PostmanClient) -> dict:
    """Send postman/ (collection and environment without secrets) to the profile's workspace, verify both by a read
    and keep their UIDs in postman/remote.json, so the next sync replaces them instead of creating copies."""
    workspace = (data.get("postman") or {}).get("workspace_id")
    if not workspace:
        raise HarnessError("postman.workspace_id is empty in the profile; set it in /qa-init")
    root = Path(root)
    collection = json.loads((root / COLLECTION).read_text(encoding="utf-8"))
    env_path = root / ENVIRONMENT
    environment = json.loads(env_path.read_text(encoding="utf-8")) if env_path.is_file() else None
    if environment is not None:
        check_environment(environment, data)
    remote_path = root / REMOTE
    remote = json.loads(remote_path.read_text(encoding="utf-8")) if remote_path.is_file() else {}
    if remote.get("workspace_id") != workspace:
        remote = {}  # another workspace: create there, never replace a collection elsewhere
    result = {"workspace_id": workspace, "collection": sync(client, workspace, collection, remote.get("collection_uid"))}
    remote.update(workspace_id=workspace, collection_uid=result["collection"]["uid"])
    if environment is not None:
        uid = remote.get("environment_uid")
        written = client.update_environment(uid, environment) if uid else client.create_environment(workspace, environment)
        back = client.get_environment(written["uid"])
        keys = sorted(v.get("key") for v in environment.get("values") or [])
        result["environment"] = {"uid": written["uid"], "created": uid is None,
                                 "verified": sorted(v.get("key") for v in back.get("values") or []) == keys}
        remote["environment_uid"] = written["uid"]
    remote.update(synced_at=iso(), requests=result["collection"]["requests"])
    write_text_atomic(remote_path, dumps(remote), 0o644)
    return result


def main(argv: list[str] | None = None, root: Path | None = None) -> int:
    parser = argparse.ArgumentParser(description="sync: send postman/ to the profile's workspace (external write, rule 60)")
    parser.add_argument("action", choices=["sync"])
    parser.parse_args(argv)
    root = Path(root or ROOT)
    try:
        project = root / "config/project.json"
        if not project.is_file():
            raise HarnessError("config/project.json is missing; run /qa-init first")
        data = json.loads(project.read_text(encoding="utf-8"))
        result = sync_project(root, data, from_profile(data))
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["collection"]["verified"] and (result.get("environment") or {}).get("verified", True) else 1


if __name__ == "__main__":
    raise SystemExit(main())
