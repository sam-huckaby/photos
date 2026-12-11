#!/usr/bin/env python3
"""Generate the checked-in route contract from Axum registrations plus protocol schemas."""
import json
from pathlib import Path
import re

root = Path(__file__).resolve().parents[1]
source = (root / "server/src/api.rs").read_text()
string = {"type": "string"}
resource = {"type": "object", "required": ["name", "role", "mime", "size", "sha256"], "properties": {
    "name": string, "role": {"enum": ["still", "motion", "video", "sidecar"]}, "mime": string,
    "size": {"type": "integer", "minimum": 1}, "sha256": {"type": "string", "pattern": "^[a-fA-F0-9]{64}$"}
}}
device = {"device_id": string, "local_id": string, "fingerprint": string}
version = {"type": "object", "required": ["resources"], "properties": {
    "resources": {"type": "array", "minItems": 1, "maxItems": 8, "items": {"$ref": "#/components/schemas/ResourceInput"}}, **device
}}
schemas = {
    "LibraryDeletion": {"type": "object", "required": ["mode"], "properties": {
        "mode": {"enum": ["transfer", "delete"]},
        "destination_id": string, "new_library_name": {"type": "string", "minLength": 1, "maxLength": 200}
    }, "description": "Owner account only. Transfer requires exactly one existing owned active destination or new_library_name; delete accepts neither."},
    "VisualControl": {"type": "object", "required": ["action"], "properties": {
        "action": {"enum": ["enable", "disable", "pause", "resume", "index", "retry"]}
    }},
    "VisualSearch": {"type": "object", "required": ["query", "filter"], "properties": {
        "query": {"type": "string", "minLength": 1, "description": "At most 1000 UTF-8 bytes. Encoded locally; never treated as filename q."},
        "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 100},
        "filter": {"type": "object", "required": ["library_id"], "properties": {
            **{name: string for name in ["library_id", "album_id", "media_type", "tag_id", "from", "to"]},
            **{name: {"type": "boolean", "default": False} for name in ["favorite", "archived", "include_archived", "unassigned"]},
            "min_rating": {"type": "integer", "minimum": 0, "maximum": 5}
        }, "description": "Same authorized collection filters as assets. Trash, filename q, and cursor are unsupported. Photos only; ranking ignores chronological sort."}
    }},
    "ResourceInput": resource, "VersionInput": version,
    "AssetInput": {"type": "object", "required": ["library_id", "name", "media_type", "resources"], "properties": {
        **version["properties"], "library_id": string, "name": string,
        "media_type": {"enum": ["photo", "video", "live"]}, "captured_at": {"type": ["string", "null"]}
    }},
    "UploadSession": {"type": "object", "required": ["id", "version", "uploads"], "properties": {
        "id": string, "version": {"type": "integer"}, "uploads": {"type": "array", "items": {
            "type": "object", "required": ["id", "name", "size", "offset"],
            "properties": {"id": string, "resource_id": string, "name": string,
                "size": {"type": "integer"}, "offset": {"type": "integer"}, "status": string}
        }}
    }},
    "Credentials": {"type": "object", "required": ["email", "password"], "properties": {
        "email": string, "password": {"type": "string", "maxLength": 256}, "name": string, "bootstrap_token": string, "device_name": string
    }},
    "TokenInput": {"type": "object", "required": ["name", "library_id"], "properties": {
        "name": string, "library_id": string, "album_id": {"type": ["string", "null"]}, "originals": {"type": "boolean"}
    }},
    "Reconcile": {"type": "object", "required": ["library_id", "device_id", "items"], "properties": {
        "library_id": string, "device_id": string, "items": {"type": "array", "maxItems": 500,
            "items": {"type": "object", "required": ["local_id", "fingerprint"], "properties": {"local_id": string, "fingerprint": string}}}
    }},
    "LibraryName": {"type": "object", "required": ["name"], "properties": {"name": {"type": "string", "minLength": 1, "maxLength": 200}}},
    "LibraryMember": {"type": "object", "required": ["email"], "properties": {"email": {"type": "string", "format": "email"}}},
    "SourceInput": {"type": "object", "required": ["path"], "properties": {"path": {"type": "string", "description": "Absolute canonical server directory under PHOTOS_INGEST_ROOTS. No symlinked, overlapping, or application-state directories."}}},
    "IngestJob": {"type": "object", "properties": {
        **{name: string for name in ["id", "source_id", "library_id", "library_name", "path"]},
        "phase": {"enum": ["scan", "index"]}, "state": {"enum": ["queued", "running", "review", "paused", "failed", "done", "cancelled"]},
        **{name: {"type": "integer"} for name in ["files", "bytes", "indexed", "skipped", "failed", "updated_at"]},
        "error": {"type": ["string", "null"]}
    }},
    "Error": {"type": "object", "required": ["error"], "properties": {"error": string}}
}
request_schemas = {
    "crate::libraries::start": "LibraryDeletion",
    "auth::bootstrap": "Credentials", "auth::login": "Credentials", "create_asset": "AssetInput",
    "new_version": "VersionInput", "create_token": "TokenInput", "reconcile": "Reconcile",
    "create_library": "LibraryName", "crate::sources::rename_library": "LibraryName",
    "crate::visual::control": "VisualControl", "crate::visual::search": "VisualSearch",
    "crate::sources::add_member": "LibraryMember", "crate::sources::add_source": "SourceInput"
}
paths = {}
routes = []
for match in re.finditer(r'\.route\(', source):
    start = match.end()
    depth, quoted, escaped = 1, False, False
    for end in range(start, len(source)):
        char = source[end]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                break
    registration = source[start:end]
    parsed = re.match(r'\s*"(/api/v1[^"]+)"\s*,\s*(.*)', registration, re.S)
    if parsed:
        routes.append(parsed.groups())
for path, chain in routes:
    # Stop at the end of this registration even when an unformatted router is parsed.
    chain = chain.split('.route(')[0]
    methods = re.findall(r'\b(get|post|patch|delete)\(([\w:]+)\)', chain)
    if not methods:
        continue
    route = {}
    for method, handler in methods:
        operation = {"operationId": handler.replace("::", "_"), "security": [{"bearer": []}],
            "responses": {"200": {"description": "Success; see docs/api.md for response shape"},
                "400": {"description": "Invalid request"}, "401": {"description": "Missing or expired token"},
                "403": {"description": "Access denied"}, "404": {"description": "Not found or inaccessible"}}}
        if handler in ["health", "crate::ops::ready", "auth::bootstrap", "auth::login", "ticket_media"]:
            operation["security"] = []
        if handler.startswith("crate::libraries::"):
            operation["responses"]["409"] = {"description": "Pending uploads/file operations, nonactive library, or incompatible transfer destination"}
        if handler=="crate::ops::ready":
            operation["description"]="Minimal unauthenticated readiness: database and managed-original mount. No paths/counts."
            operation["responses"]["503"]={"description":"Database or managed-original storage unavailable"}
        if handler=="crate::ops::status":
            operation["description"]="Administrator account or dedicated ops-only monitor token. Storage/cache gates, source availability, failed/stale jobs, pending upload bytes and last full snapshot receipt. Does not certify independent/off-site backup."
        if handler=="auth::login":
            operation["responses"]["429"]={"description":"Persistent global/account login cooldown or verification concurrency budget"}
        if handler.startswith("crate::visual::"):
            operation["responses"]["409"] = {"description": "Feature not configured or library not enabled"}
            operation["responses"]["503"] = {"description": "Worker busy/unavailable or inference budget exceeded"}
            operation["description"] = {
                "crate::visual::status": "Account-only library indexing progress; respects membership. Includes available/enabled/paused/can_manage, eligible/indexed/pending/failed/waiting_previews counts, recent failures, low-space gate and worker budgets.",
                "crate::visual::control": "Library-owner account only. Explicit enable queues existing photo previews; future previews enqueue durably. Pause preserves queries; disable gates queries/indexing but retains derived data. index queues missing work and retry retries failed work.",
                "crate::visual::search": "Local CLIP text embedding and exact permission-filtered pgvector cosine ranking. Returns items with similarity plus next_cursor=null, limit and model_key. Bounded top matches, not object detections/probabilities; no pagination or filtered bulk selection."
            }[handler]
        params = [{"name": name, "in": "path", "required": True, "schema": string} for name in re.findall(r"\{(\w+)\}", path)]
        if handler == "crate::sources::control":
            for parameter in params:
                if parameter["name"] == "action":
                    parameter["schema"] = {"type": "string", "enum": ["start", "pause", "resume", "cancel"]}
        if handler == "crate::sources::ingests":
            params += [{"name": "library_id", "in": "query", "schema": string}]
            operation["responses"]["200"]["content"] = {"application/json": {"schema": {"type": "array", "items": {"$ref": "#/components/schemas/IngestJob"}}}}
        if handler in ["assets", "random_assets"]:
            params += [{"name": name, "in": "query", "schema": string} for name in
                ["library_id", "album_id", "cursor", "limit", "media_type", "q", "favorite", "trash", "exclude"]]
            params += [{"name": "include_archived", "in": "query", "schema": {"type": "boolean", "default": False},
                "description": "Include archived and unarchived assets. Defaults to false, including album-scoped requests. archived=true still selects archived assets only."},
                {"name": "archived", "in": "query", "schema": {"type": "boolean", "default": False},
                "description": "Select archived assets only; takes precedence over include_archived."}]
        if handler in ["assets", "random_assets", "crate::collection::buckets"]:
            params += [{"name": "date_basis", "in": "query", "schema": {"type": "string", "enum": ["capture", "deleted"], "default": "capture"},
                "description": "Date used for timeline ordering, date buckets, and from/to filters. deleted requires trash=true and uses UTC deletion dates. Carry the same value across pages and filtered selections."}]
        if handler == "crate::collection::buckets":
            params += [{"name": name, "in": "query", "schema": string} for name in ["library_id", "album_id", "from", "to"]]
            params += [{"name": name, "in": "query", "schema": {"type": "boolean", "default": False}} for name in ["trash", "include_archived", "archived"]]
        if handler == "crate::geo::viewport_assets":
            params += [{"name": "library_id", "in": "query", "required": True, "schema": string}]
            params += [{"name": name, "in": "query", "required": True, "schema": {"type": "number"}}
                for name in ["west", "east", "south", "north"]]
            params += [{"name": name, "in": "query", "schema": string} for name in ["album_id", "cursor"]]
            params += [{"name": "limit", "in": "query", "schema": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50}}]
        if handler == "upload_chunk":
            params += [{"name": "Upload-Offset", "in": "header", "required": True, "schema": {"type": "integer", "minimum": 0}}]
            operation["requestBody"] = {"required": True, "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}
        if params:
            operation["parameters"] = params
        if handler in request_schemas:
            operation["requestBody"] = {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/" + request_schemas[handler]}}}}
        if handler in ["create_asset", "new_version"]:
            operation["responses"]["200"]["content"] = {"application/json": {"schema": {"$ref": "#/components/schemas/UploadSession"}}}
        if method == "delete" or handler in ["logout", "restore", "update_asset", "retry_job", "album_add"]:
            operation["responses"]["204"] = {"description": "Success, no body"}
        route[method] = operation
    paths[path] = route
expected = set(re.findall(r'\.route\(\s*"(/api/v1[^"]+)"', source))
if set(paths) != expected:
    raise RuntimeError(f"Route parser mismatch: missing {expected-set(paths)}; inspect generator")
contract = {"openapi": "3.1.0", "info": {"title": "Photos private family API", "version": "0.1.0",
    "description": "See docs/api.md for lifecycle, retry, media, and authorization semantics."},
    "paths": paths, "components": {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}, "schemas": schemas}}
output = root / "docs/openapi.json"
output.write_text(json.dumps(contract, indent=2) + "\n")
print(f"Wrote {len(paths)} API paths to {output.relative_to(root)}")
