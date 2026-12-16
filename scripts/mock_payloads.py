"""mock_payloads.py: mocked response bodies of a run, derived from a real response by changing one JSON subtree (build
step 8, brief section 10 "Mocki", rule 4).

The lessons of the original mock engine, kept without its mitmproxy stack:

- one subtree: a payload is the real response with exactly one JSON value replaced or removed (`set` or `remove` at a
  JSON pointer, RFC 6901), so everything the change does not name stays as the server sent it;
- the shape stays valid: `set` replaces a value that exists, with a value of the same JSON type (string, number,
  boolean, array, object, null); a change of type or a new key is refused unless the case names why the invalid shape is
  in scope (`shape_change`), because a scenario that only proves how the app handles a contract violation is "not
  applicable" otherwise;
- allowlist for what roles read: the meta file next to the payload holds only the source (method, host, path), the
  pointer, the operation, the new value, the JSON types before and after and the base hash; the body itself goes only to
  Proxyman (Map Local) and is masked the way `save_payload` masks real bodies (redact keys, then every test account
  identifier and password by value).

Files: `payloads/mocked/<scenario>.json` (the body Proxyman serves) and `payloads/mocked/<scenario>.meta.json`.
Writers: the API executor through the `mock_payload` fixture (module `api`, `python3 qa.py api run ... --kind payload`)
and, without the API module, `python3 qa.py proxy payload` from a flow captured in Proxyman (the base never reaches a
model).
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

from scripts.common import HarnessError, iso, write_json_atomic

SCENARIO = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
OPS = ("set", "remove")
MAX_VALUE = 64 * 1024


def scenario_ok(scenario: str) -> str:
    if not SCENARIO.match(scenario or ""):
        raise HarnessError("A scenario is lowercase letters, digits and hyphens (up to 41 characters), e.g. items-empty")
    return scenario


def tokens(pointer: str) -> list[str]:
    """RFC 6901: '' is the whole document, '/a/0/b~1c' is ['a', '0', 'b/c']."""
    if pointer == "":
        return []
    if not pointer.startswith("/"):
        raise HarnessError(f"{pointer!r} is not a JSON pointer: it starts with / (e.g. /data/items)")
    return [part.replace("~1", "/").replace("~0", "~") for part in pointer[1:].split("/")]


def _step(node, token: str, pointer: str):
    if isinstance(node, dict):
        if token not in node:
            raise KeyError(pointer)
        return node[token]
    if isinstance(node, list):
        if not token.isdigit() or int(token) >= len(node):
            raise KeyError(pointer)
        return node[int(token)]
    raise KeyError(pointer)


def get(document, pointer: str):
    node = document
    for token in tokens(pointer):
        node = _step(node, token, pointer)
    return node


def has(document, pointer: str) -> bool:
    try:
        get(document, pointer)
        return True
    except KeyError:
        return False


def json_type(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


def apply(base, op: str, pointer: str, value=None, shape_change: str | None = None) -> tuple[object, dict]:
    """The base with one subtree changed, and the change as recorded in the meta file."""
    if op not in OPS:
        raise HarnessError(f"the operation is one of {', '.join(OPS)}")
    parts = tokens(pointer)
    if not parts:
        raise HarnessError("the pointer names a subtree, never the whole document (that would be a new response, not a change)")
    document = copy.deepcopy(base)
    parent_pointer = "/" + "/".join(p.replace("~", "~0").replace("/", "~1") for p in parts[:-1]) if parts[:-1] else ""
    try:
        parent = get(document, parent_pointer)
    except KeyError:
        raise HarnessError(f"{parent_pointer or '/'} is not in the response; the change names a subtree of the real response")
    key = parts[-1]
    exists = has(document, pointer)
    before = json_type(get(document, pointer)) if exists else None
    if not exists and not shape_change:
        raise HarnessError(f"{pointer} is not in the response: a new key changes the contract; name why that is in scope "
                           "with shape_change, or point at a value the response has")
    if op == "remove":
        if not exists:
            raise HarnessError(f"{pointer} is not in the response, so there is nothing to remove")
        if not shape_change:
            raise HarnessError(f"removing {pointer} changes the contract; name why that is in scope with shape_change "
                               "(e.g. an optional field the API may leave out)")
        if isinstance(parent, list):
            parent.pop(int(key))
        else:
            parent.pop(key)
        after = None
    else:
        if len(json.dumps(value)) > MAX_VALUE:
            raise HarnessError(f"the new value is larger than {MAX_VALUE // 1024} KB")
        after = json_type(value)
        if exists and before != after and not shape_change:
            raise HarnessError(f"{pointer} is {before} in the response and the new value is {after}: keep the type (e.g. [] for "
                               "an empty list, \"\" for an empty text) or name why the invalid shape is in scope with shape_change")
        if isinstance(parent, list):
            if not key.isdigit() or int(key) > len(parent):
                raise HarnessError(f"{pointer}: an array index within the list")
            if int(key) == len(parent):
                parent.append(value)
            else:
                parent[int(key)] = value
        elif isinstance(parent, dict):
            parent[key] = value
        else:
            raise HarnessError(f"{parent_pointer or '/'} is a {json_type(parent)}, not an object or array")
    change = {"op": op, "pointer": pointer, "type_before": before, "type_after": after,
              **({"value": value} if op == "set" else {}), **({"shape_change": shape_change} if shape_change else {})}
    return document, change


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def mask(body, redact_keys: list[str], accounts: list[dict]):
    """The masking of save_payload: sensitive keys redacted, then every test account identifier and password by value."""
    from scripts import account_mask
    from scripts.api_client import redact
    masked, replaced = account_mask.mask_json(redact(body, redact_keys), accounts, codes=False)
    return masked, replaced


def paths(run_dir: Path, scenario: str) -> tuple[Path, Path]:
    folder = Path(run_dir) / "payloads" / "mocked"
    return folder / f"{scenario_ok(scenario)}.json", folder / f"{scenario}.meta.json"


def write(run_dir: Path, scenario: str, body, source: dict, change: dict | None, redact_keys: list[str],
          accounts: list[dict], base=None, writer: str = "api") -> dict:
    """Write the payload and its meta file. `change` is None for a body built from the schema alone (no base)."""
    body_path, meta_path = paths(run_dir, scenario)
    masked, replaced = mask(body, redact_keys, accounts)
    body_path.parent.mkdir(parents=True, exist_ok=True)
    write_json_atomic(body_path, masked)
    meta = {"schema_version": 1, "scenario": scenario, "written_at": iso(), "writer": writer,
            "source": {k: source.get(k) for k in ("kind", "method", "host", "path", "flow_id", "status") if source.get(k) is not None},
            "change": change, "base_sha256": digest(base) if base is not None else None, "body_sha256": digest(masked),
            "masked_values": replaced, "proves": "frontend behaviour only (Mocked FE, rule 4)"}
    write_json_atomic(meta_path, meta)
    return {"payload": body_path.relative_to(Path(run_dir)).as_posix(), "meta": meta_path.relative_to(Path(run_dir)).as_posix(),
            "change": change, "masked_values": replaced}


def derive(run_dir: Path, scenario: str, base, op: str, pointer: str, value=None, shape_change: str | None = None,
           source: dict | None = None, redact_keys: list[str] | None = None, accounts: list[dict] | None = None,
           writer: str = "api") -> dict:
    body, change = apply(base, op, pointer, value, shape_change)
    return write(run_dir, scenario, body, source or {}, change, list(redact_keys or []), list(accounts or []), base, writer)


def parse_value(text: str):
    try:
        return json.loads(text)
    except ValueError as exc:
        raise HarnessError(f"the new value is JSON (e.g. [] or \"\" or 0 or {{\"a\": 1}}): {exc}") from None


def jq_path(pointer: str) -> str:
    """The jq filter of a pointer, for query_flow_body: /data/items/0/name -> .["data"]["items"][0]["name"]."""
    out = "."
    for token in tokens(pointer):
        out += f"[{token}]" if token.isdigit() else f"[{json.dumps(token)}]"
    return out if out != "." else "."
