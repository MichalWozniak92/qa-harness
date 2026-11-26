"""Postman API wrapper (brief section 10): collection sync with the key from the keychain, no model.

Key: `qa-harness.<project_slug>.postman` (prefix `PMAK-`). The project's collection lives in `postman/` as
Collection v2.1 without secrets; `sync` creates it in the workspace from the profile (`postman.workspace_id`)
or replaces it by its UID, then reads it back to verify. Every write is an external write (rule 60): the
superagent plans it in run.json first and runs it only after the tester accepted the change list.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Callable

from scripts import keychain
from scripts.common import HarnessError

API = "https://api.getpostman.com"


def transport(method: str, url: str, headers: dict, body: bytes | None, timeout: float) -> tuple[int, dict]:
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as handle:
            return handle.status, json.loads(handle.read() or b"{}")
    except urllib.error.HTTPError as exc:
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
