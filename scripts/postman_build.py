"""Postman collection (v2.1) from an OpenAPI 3 document, deterministically (brief section 10, postman module).

Goal: the tester quickly checks whether a defect is on the backend side by replaying a request with the same
data. Folders follow the first tag (or the first path segment), requests are unique by method and path, path
parameters become `:name`, required query parameters and request bodies get examples built from the schema,
secrets are never written: auth headers use `{{token}}`, base URLs live in an environment file without secrets.
No tests in the collection (API tests live in the framework). Proxyman-traffic input arrives in build step 4.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from scripts.common import HarnessError, dumps, write_text_atomic

SCHEMA_URL = "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"
METHODS = ("get", "post", "put", "patch", "delete", "head", "options")
MAX_DEPTH = 6


def _ref(spec: dict, ref: str) -> dict:
    if not ref.startswith("#/"):
        return {}
    node = spec
    for part in ref[2:].split("/"):
        node = node.get(part.replace("~1", "/").replace("~0", "~"), {}) if isinstance(node, dict) else {}
    return node if isinstance(node, dict) else {}


def example(spec: dict, schema: dict | None, depth: int = 0):
    """A deterministic example value for a schema (example, default, enum, then by type)."""
    schema = schema or {}
    if "$ref" in schema:
        if depth >= MAX_DEPTH:
            return {}
        return example(spec, _ref(spec, schema["$ref"]), depth + 1)
    for key in ("example", "default"):
        if key in schema:
            return schema[key]
    if schema.get("enum"):
        return schema["enum"][0]
    for combo in ("oneOf", "anyOf"):
        if schema.get(combo):
            return example(spec, schema[combo][0], depth + 1)
    if schema.get("allOf"):
        merged = {}
        for part in schema["allOf"]:
            value = example(spec, part, depth + 1)
            if isinstance(value, dict):
                merged.update(value)
        return merged
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        if depth >= MAX_DEPTH:
            return {}
        return {name: example(spec, sub, depth + 1) for name, sub in sorted((schema.get("properties") or {}).items())}
    if kind == "array":
        return [example(spec, schema.get("items"), depth + 1)] if depth < MAX_DEPTH else []
    if kind == "integer":
        return 1
    if kind == "number":
        return 1.5
    if kind == "boolean":
        return True
    fmt = schema.get("format", "")
    return {"date-time": "2026-01-01T10:00:00Z", "date": "2026-01-01", "email": "qa@example.com", "uuid":
            "00000000-0000-4000-8000-000000000000", "uri": "https://example.com"}.get(fmt, "string")


def _parameters(spec: dict, op: dict, path_item: dict) -> list[dict]:
    found = {}
    for raw in (path_item.get("parameters") or []) + (op.get("parameters") or []):
        param = _ref(spec, raw["$ref"]) if "$ref" in raw else raw
        if param.get("name"):
            found[(param.get("in"), param["name"])] = param
    return list(found.values())


def _request(spec: dict, method: str, path: str, op: dict, path_item: dict, secured: bool) -> dict:
    params = _parameters(spec, op, path_item)
    raw_path = re.sub(r"\{([^}]+)\}", r":\1", path)
    query = [{"key": p["name"], "value": str(example(spec, p.get("schema")))} for p in params if p.get("in") == "query" and p.get("required")]
    variables = [{"key": p["name"], "value": str(example(spec, p.get("schema")))} for p in params if p.get("in") == "path"]
    headers = [{"key": p["name"], "value": str(example(spec, p.get("schema")))} for p in params
               if p.get("in") == "header" and p["name"].lower() not in {"authorization", "cookie"}]
    url = {"raw": "{{baseUrl}}" + raw_path + ("?" + "&".join(f"{q['key']}={q['value']}" for q in query) if query else ""),
           "host": ["{{baseUrl}}"], "path": [s for s in raw_path.strip("/").split("/") if s]}
    if query:
        url["query"] = query
    if variables:
        url["variable"] = variables
    request = {"method": method.upper(), "header": headers, "url": url}
    if secured:
        request["auth"] = {"type": "bearer", "bearer": [{"key": "token", "value": "{{token}}", "type": "string"}]}
    body = (op.get("requestBody") or {})
    body = _ref(spec, body["$ref"]) if "$ref" in body else body
    content = body.get("content") or {}
    media = "application/json" if "application/json" in content else next(iter(content), None)
    if media:
        sample = example(spec, content[media].get("schema"))
        request["header"].append({"key": "Content-Type", "value": media})
        request["body"] = {"mode": "raw", "raw": json.dumps(sample, indent=2, ensure_ascii=False) if not isinstance(sample, str) else sample,
                           "options": {"raw": {"language": "json" if "json" in media else "text"}}}
    if op.get("description") or op.get("summary"):
        request["description"] = (op.get("summary") or "") + ("\n\n" + op["description"] if op.get("description") else "")
    return {"name": op.get("summary") or op.get("operationId") or f"{method.upper()} {path}", "request": request}


def build(spec: dict, name: str | None = None, base_url: str | None = None) -> tuple[dict, dict]:
    """Return (collection, environment) for an OpenAPI 3 document. The environment's base URL comes only from the
    profile's test environment (`base_url`); servers from the spec are listed, never chosen, because the first one
    is often production (rule 8)."""
    if not str(spec.get("openapi", "")).startswith("3"):
        raise HarnessError("Only OpenAPI 3 documents are supported (Swagger 2: convert it first)")
    global_security = bool(spec.get("security"))
    folders: dict[str, list] = {}
    seen = set()
    for path in sorted(spec.get("paths") or {}):
        path_item = spec["paths"][path]
        for method in METHODS:
            op = path_item.get(method)
            if not isinstance(op, dict) or (method, path) in seen:
                continue
            seen.add((method, path))
            secured = bool(op.get("security", spec.get("security"))) if "security" in op else global_security
            folder = (op.get("tags") or [path.strip("/").split("/")[0] or "root"])[0]
            folders.setdefault(folder, []).append(_request(spec, method, path, op, path_item, secured))
    title = name or (spec.get("info") or {}).get("title") or "API"
    collection = {"info": {"name": title, "schema": SCHEMA_URL,
                           "description": f"Generated by postman_build.py from OpenAPI {spec.get('openapi')} "
                                          f"({(spec.get('info') or {}).get('version', '?')}); no secrets, no tests."},
                  "item": [{"name": folder, "item": items} for folder, items in sorted(folders.items())],
                  "variable": [{"key": "baseUrl", "value": ""}, {"key": "token", "value": ""}]}
    servers = [f"{s.get('url')} ({s.get('description', 'no description')})" for s in spec.get("servers") or [] if s.get("url")]
    collection["info"]["description"] += " Servers in the spec: " + ("; ".join(servers) or "none") + \
        ". The base URL is set per test environment in the environment file, never production."
    environment = {"name": f"{title} (no secrets)", "values": [{"key": "baseUrl", "value": base_url or "", "enabled": True},
                                                               {"key": "token", "value": "", "enabled": True, "type": "secret"}]}
    return collection, environment


RUBY = "/usr/bin/ruby"
YAML_TO_JSON = "require 'yaml'; require 'json'; require 'date'; puts JSON.generate(YAML.safe_load(File.read(ARGV[0]), aliases: true, permitted_classes: [Date, Time]))"


def load_spec(path: Path, runner=subprocess.run) -> dict:
    """JSON directly; YAML through the macOS system Ruby (safe_load), since the standard library has no YAML parser."""
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in {".yaml", ".yml"}:
        if not Path(RUBY).exists():
            raise HarnessError(f"{path.name} is YAML and {RUBY} is missing; export the spec as JSON")
        proc = runner([RUBY, "-e", YAML_TO_JSON, str(path)], capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            raise HarnessError(f"Cannot convert {path.name} from YAML: {proc.stderr.strip()[-200:]}")
        text = proc.stdout
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise HarnessError(f"Cannot read {path.name} as JSON ({exc.msg}); YAML specs need the .yaml or .yml suffix") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--openapi", required=True, type=Path, help="OpenAPI 3 document (JSON or YAML)")
    parser.add_argument("--out", required=True, type=Path, help="Folder, normally postman/")
    parser.add_argument("--name")
    parser.add_argument("--base-url", help="Base URL of the test environment (the profile's api.base_urls); never production")
    args = parser.parse_args(argv)
    try:
        if not args.openapi.is_file():
            raise HarnessError(f"{args.openapi} does not exist")
        spec = load_spec(args.openapi)
        if args.base_url:
            from scripts import profile as profile_mod
            if profile_mod.is_production(args.base_url, {}):
                raise HarnessError("The base URL looks like production; use a test environment (rule 8)")
        collection, environment = build(spec, args.name, args.base_url)
        args.out.mkdir(parents=True, exist_ok=True)
        write_text_atomic(args.out / "collection.postman_collection.json", dumps(collection), 0o644)
        write_text_atomic(args.out / "environment.postman_environment.json", dumps(environment), 0o644)
    except HarnessError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    count = sum(len(folder["item"]) for folder in collection["item"])
    print(json.dumps({"requests": count, "folders": len(collection["item"]), "out": str(args.out)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
