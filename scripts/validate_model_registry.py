"""Offline validator for Heart TokenHub model registry configuration.

Usage from the Heart repository root:

    .venv\\Scripts\\python.exe scripts/validate_model_registry.py
    .venv\\Scripts\\python.exe scripts/validate_model_registry.py --json

Exit status is 0 when no FAIL finding exists and 1 otherwise. WARN findings
are reported separately and do not fail the command. The script performs no
network or database access, reads no secrets, and never writes files.

The validator scans configs/models/registry*.json with the loader's
non-recursive glob, so template files below configs/models/templates are
never loaded. Each registry file is validated with the domain Pydantic
models before the governance rules are applied.

Rule overview:
A-01 model_name format; A-02 provider required; A-03 model_name global
uniqueness; A-04 route_key global uniqueness; A-05 route_key equals
provider:model_name and has a valid format.
B-01 whitelist_model_ids matches whitelist=true model names; B-02 whitelist
group required; B-03 tokenhub_whitelist required; B-04 receipt required
fields; B-05 receipt ApiEndpoint matches binding capability.apiEndpoint.
C-01 capability definitions present; C-02 exactly one enabled default
capability; C-03 binding codes; C-04 exactly one enabled default binding per
enabled capability; C-05 protocol required and known; C-06 WARN for
vision-video using openai-compatible-text pending N14-CM-02.
D-01 harness_product exists in configs/harness/harness.tokenhub.json.
E-01 parameter names; E-02 parameter types; E-03 required is bool;
E-04 defaultValue belongs to choices; E-05 minimum/maximum bounds;
E-06 defaultValue type and range; E-07 binding parameter references.
F-01 price currency; F-02 rate_limit numeric fields; F-03 TokenPricing
consistency; F-04 RPM/QPM consistency; F-05 WARN when RPM/QPM is missing.
G-01 evidenceStatus known value; G-02 VERIFIED requires real evidence;
G-03 evidenceRecordIds resolves to a docs/models Markdown heading.
H-01 sourceUrls are public http(s) URLs without placeholders; H-02 WARN for
whitelist models with empty capability sourceUrls.
STRUCT-01 Pydantic structural validation or unreadable registry file.

Boolean choices encoded as the strings "true"/"false" and native boolean
defaults are treated as membership-compatible because
app.infrastructure.providers.parameter_validation coerces them at runtime;
such representation differences are emitted as WARN. Mapping source names
that are neither declared parameters nor built-in aliases are reported as
WARN because the runtime adds mapping sources and targets to the allowed
supplied-key set for unknown-parameter validation; they are still not
declared user parameters or verified upstream fields. Fixed parameter keys
are upstream constants injected by the adapter and therefore need not be
declared user parameters.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath
from typing import Any, Sequence
from urllib.parse import urlsplit

from pydantic import ValidationError

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.domain.models.model_registry import ModelCapabilityDefinition, ModelEntry, ModelRegistry
from app.infrastructure.providers.model_registry import REGISTRY_GLOB
from app.infrastructure.providers.parameter_validation import _BUILTIN_PARAMETER_ALIASES

HARNESS_RELATIVE = Path("configs") / "harness" / "harness.tokenhub.json"
MODEL_NAME_RE = re.compile(r"^(?:[A-Za-z0-9][A-Za-z0-9._-]*/)?[A-Za-z0-9][A-Za-z0-9._-]*$")
ROUTE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,199}$")
KNOWN_PROTOCOLS = frozenset(
    {
        "openai-compatible-text",
        "openai-compatible-embedding",
        "tokenhub-3d",
        "tokenhub-audio",
        "tokenhub-image",
        "tokenhub-video",
    }
)
PARAMETER_TYPES = frozenset({"string", "number", "integer", "boolean", "array", "object"})
EVIDENCE_STATUSES = frozenset({"DECLARED", "VERIFIED", "LEGACY_MIGRATED"})
NUMERIC_TYPES = frozenset({"integer", "number"})
PLACEHOLDER_RE = re.compile(r"(\{\{|\}\}|<|>|placeholder|todo|tbd|your[_-])", re.IGNORECASE)
EVIDENCE_RECORD_PATH_RE = re.compile(r"^docs/models/[A-Za-z0-9][A-Za-z0-9._/-]*\.md$")
EVIDENCE_RECORD_ANCHOR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
RESERVED_HOSTS = frozenset({"example.com", "example.org", "example.net", "localhost"})
RESERVED_HOST_SUFFIXES = (".example", ".test", ".invalid", ".localhost", ".example.com")


@dataclass(frozen=True)
class Finding:
    rule: str
    severity: str
    file: str
    model: str | None = None
    capability: str | None = None
    parameter: str | None = None
    binding: str | None = None
    message: str = ""

    def as_dict(self) -> dict[str, str | None]:
        return asdict(self)


@dataclass
class ValidationReport:
    root: str
    registry_files: list[str]
    models_checked: int
    findings: list[Finding]

    @property
    def errors(self) -> list[Finding]:
        return [item for item in self.findings if item.severity == "FAIL"]

    @property
    def warnings(self) -> list[Finding]:
        return [item for item in self.findings if item.severity == "WARN"]

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "root": self.root,
            "registry_files": self.registry_files,
            "models_checked": self.models_checked,
            "errors": len(self.errors),
            "warnings": len(self.warnings),
            "findings": [item.as_dict() for item in self.findings],
        }


class _Findings:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.items: list[Finding] = []

    def fail(self, rule: str, file: str, message: str, **where: str | None) -> None:
        self._add(rule, "FAIL", file, message, where)

    def warn(self, rule: str, file: str, message: str, **where: str | None) -> None:
        self._add(rule, "WARN", file, message, where)

    def _add(
        self,
        rule: str,
        severity: str,
        file: str,
        message: str,
        where: dict[str, str | None],
    ) -> None:
        self.items.append(
            Finding(
                rule=rule,
                severity=severity,
                file=file,
                model=where.get("model"),
                capability=where.get("capability"),
                parameter=where.get("parameter"),
                binding=where.get("binding"),
                message=message,
            )
        )


def _extra(obj: Any, name: str, default: Any = None) -> Any:
    extra = getattr(obj, "__pydantic_extra__", None)
    if isinstance(extra, dict) and name in extra:
        return extra[name]
    return getattr(obj, name, default)


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_non_negative_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        text = str(value)
    elif isinstance(value, str):
        text = value.strip()
    else:
        return None
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _camel(name: str) -> str:
    parts = name.split("_")
    return parts[0] + "".join(part[:1].upper() + part[1:] for part in parts[1:])


def _url_problem(value: Any) -> str | None:
    if not isinstance(value, str):
        return "must be a string"
    if not value:
        return "must not be empty"
    if value != value.strip():
        return "must not have surrounding whitespace"
    if any(character.isspace() for character in value):
        return "must not contain whitespace"
    if PLACEHOLDER_RE.search(value):
        return "placeholder values are not allowed"
    try:
        parsed = urlsplit(value)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        parsed.port
    except ValueError as exc:
        return f"invalid URL: {exc}"
    if parsed.scheme.lower() not in {"http", "https"}:
        return "must use http or https"
    if not parsed.netloc or not hostname:
        return "must include a host"
    if parsed.username or parsed.password:
        return "must not include credentials"
    if hostname in RESERVED_HOSTS or hostname.endswith(RESERVED_HOST_SUFFIXES):
        return "reserved placeholder host is not allowed"
    return None


def _evidence_record_problem(root: Path, reference: Any) -> str | None:
    if not isinstance(reference, str) or not reference.strip():
        return "must be a non-empty string"
    if reference != reference.strip() or "#" not in reference:
        return "must use docs/models/<file>.md#<heading-id> format"
    path_part, anchor = reference.split("#", 1)
    if "//" in path_part or any(part in {"", ".", ".."} for part in PurePosixPath(path_part).parts):
        return "contains an invalid document path"
    if not EVIDENCE_RECORD_PATH_RE.fullmatch(path_part):
        return "must reference a Markdown file under docs/models/"
    if not EVIDENCE_RECORD_ANCHOR_RE.fullmatch(anchor):
        return "has an invalid heading identifier"
    candidate = root / Path(path_part)
    try:
        resolved = candidate.resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError):
        return "resolves outside the repository root"
    if not resolved.is_file():
        return f"confirmation document does not exist: {path_part}"
    try:
        content = resolved.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return f"cannot read confirmation document: {exc}"
    heading = re.compile(
        r"^#{1,6}\s+.*(?<![A-Za-z0-9_-])" + re.escape(anchor) + r"(?![A-Za-z0-9_-])",
        re.MULTILINE,
    )
    if not heading.search(content):
        return f"heading identifier {anchor} not found in {path_part}"
    return None


def _strict_choice_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if _is_number(left) and _is_number(right):
        return Decimal(str(left)) == Decimal(str(right))
    return type(left) is type(right) and left == right


def _strict_choice_member(value: Any, choices: list[Any]) -> bool:
    return any(_strict_choice_equal(value, choice) for choice in choices)


def _choice_member(value: Any, choices: list[Any]) -> bool:
    if _strict_choice_member(value, choices):
        return True
    if isinstance(value, bool):
        token = "true" if value else "false"
        return any(isinstance(choice, str) and choice.strip().casefold() == token for choice in choices)
    if _is_number(value):
        decimal_value = Decimal(str(value))
        for choice in choices:
            if isinstance(choice, str):
                parsed = _decimal(choice)
                if parsed is not None and parsed == decimal_value:
                    return True
    return False


def _default_matches_type(value: Any, type_name: str) -> bool:
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return _is_number(value)
    if type_name == "array":
        return isinstance(value, list)
    if type_name == "object":
        return isinstance(value, dict)
    return True


def _pydantic_rule(message: str) -> str:
    lowered = message.casefold()
    if "default capability" in lowered:
        return "C-02"
    if "default binding" in lowered:
        if "protocol" in lowered:
            return "C-05"
        return "C-04"
    if "binding codes" in lowered:
        return "C-03"
    if "capability definition codes" in lowered:
        return "C-01"
    if "protocol" in lowered:
        return "C-05"
    return "STRUCT-01"


def _raw_model_name(raw: dict[str, Any], location: tuple[Any, ...]) -> str | None:
    models = raw.get("models")
    if len(location) >= 2 and location[0] == "models" and isinstance(location[1], int):
        index = location[1]
        if isinstance(models, list) and 0 <= index < len(models) and isinstance(models[index], dict):
            name = models[index].get("model_name")
            if isinstance(name, str) and name.strip():
                return name.strip()
    return None


def _load_registry_file(
    path: Path, relative: str, findings: _Findings
) -> tuple[dict[str, Any], ModelRegistry] | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        findings.fail("STRUCT-01", relative, f"cannot parse registry JSON: {exc}")
        return None
    if not isinstance(raw, dict):
        findings.fail("STRUCT-01", relative, "registry root must be a JSON object")
        return None
    try:
        registry = ModelRegistry.model_validate(raw)
    except ValidationError as exc:
        for error in exc.errors():
            location = tuple(error.get("loc") or ())
            message = str(error.get("msg") or "invalid value")
            where = ".".join(str(part) for part in location) or "<root>"
            findings.fail(
                _pydantic_rule(message),
                relative,
                f"Pydantic validation failed at {where}: {message}",
                model=_raw_model_name(raw, location),
            )
        return None
    if not registry.models:
        findings.fail("STRUCT-01", relative, "registry must declare at least one model")
        return None
    return raw, registry


def _load_harness_products(root: Path, findings: _Findings) -> set[str] | None:
    path = root / HARNESS_RELATIVE
    relative = HARNESS_RELATIVE.as_posix()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        findings.fail("D-01", relative, f"cannot load harness product definitions: {exc}")
        return None
    profiles = data.get("profiles") if isinstance(data, dict) else None
    if not isinstance(profiles, list):
        findings.fail("D-01", relative, "harness file must contain a profiles list")
        return None
    products = {
        str(profile.get("product") or "").strip()
        for profile in profiles
        if isinstance(profile, dict) and str(profile.get("product") or "").strip()
    }
    if not products:
        findings.fail("D-01", relative, "harness file defines no products")
        return None
    return products


def _validate_whitelist_consistency(
    raw: dict[str, Any], registry: ModelRegistry, relative: str, findings: _Findings
) -> None:
    whitelisted = [entry for entry in registry.models if _extra(entry, "whitelist", False) is True]
    has_declaration = (
        "whitelist_model_ids" in raw or "whitelist" in raw or bool(whitelisted)
    )
    if not has_declaration:
        return
    declared_top = raw.get("whitelist")
    if "whitelist" in raw and not isinstance(declared_top, bool):
        findings.fail("B-01", relative, "top-level whitelist must be a boolean")
    model_names = [entry.model_name for entry in whitelisted]
    raw_ids = raw.get("whitelist_model_ids")
    if raw_ids is None:
        findings.fail("B-01", relative, "whitelist_model_ids is required when whitelist models are declared")
        ids: list[str] = []
    elif not isinstance(raw_ids, list) or any(not isinstance(item, str) or not item.strip() for item in raw_ids):
        findings.fail("B-01", relative, "whitelist_model_ids must be a list of non-empty strings")
        ids = [item.strip() for item in raw_ids if isinstance(item, str) and item.strip()] if isinstance(raw_ids, list) else []
    else:
        ids = [item.strip() for item in raw_ids]
    if len(ids) != len(set(ids)):
        findings.fail("B-01", relative, "whitelist_model_ids contains duplicate entries")
    if set(ids) != set(model_names):
        missing = sorted(set(model_names) - set(ids))
        extra = sorted(set(ids) - set(model_names))
        if missing:
            findings.fail(
                "B-01",
                relative,
                f"models with whitelist=true missing from whitelist_model_ids: {', '.join(missing)}",
            )
        if extra:
            findings.fail(
                "B-01",
                relative,
                f"whitelist_model_ids names without a whitelist=true model: {', '.join(extra)}",
            )
    if (ids or whitelisted) and declared_top is not True:
        findings.fail("B-01", relative, "top-level whitelist must be true when whitelist models exist")
    if ids and declared_top is False:
        findings.fail("B-01", relative, "top-level whitelist is false but whitelist_model_ids is not empty")


def _validate_global_identity(
    entry: ModelEntry,
    raw_entry: dict[str, Any],
    relative: str,
    findings: _Findings,
    seen_names: dict[str, tuple[str, str]],
    seen_routes: dict[str, tuple[str, str]],
) -> None:
    model = entry.model_name
    provider = _text(entry.provider)
    model_name = _text(entry.model_name)
    if not provider:
        findings.fail("A-02", relative, "provider is required", model=model)
    if not model_name:
        findings.fail("A-01", relative, "model_name is required", model=model)
    elif len(model_name) > 200 or not MODEL_NAME_RE.fullmatch(model_name):
        findings.fail("A-01", relative, "model_name has an invalid format", model=model)
    expected_route = f"{provider}:{model_name}"
    raw_route = raw_entry.get("route_key")
    route_key = _text(raw_route)
    if not route_key:
        findings.fail("A-05", relative, "route_key is required and must equal provider:model_name", model=model)
    elif route_key != expected_route:
        findings.fail(
            "A-05",
            relative,
            f"route_key {route_key!r} must equal provider:model_name {expected_route!r}",
            model=model,
        )
    elif not ROUTE_KEY_RE.fullmatch(route_key):
        findings.fail("A-05", relative, "route_key has an invalid format", model=model)
    if model_name:
        folded_name = model_name.casefold()
        previous = seen_names.get(folded_name)
        if previous is not None:
            findings.fail(
                "A-03",
                relative,
                f"model_name duplicates {previous[0]} model {previous[1]}",
                model=model,
            )
        else:
            seen_names[folded_name] = (relative, model)
    if route_key:
        folded_route = route_key.casefold()
        previous = seen_routes.get(folded_route)
        if previous is not None:
            findings.fail(
                "A-04",
                relative,
                f"route_key duplicates {previous[0]} model {previous[1]}",
                model=model,
            )
        else:
            seen_routes[folded_route] = (relative, model)


def _validate_whitelist_model(
    entry: ModelEntry, relative: str, findings: _Findings
) -> None:
    model = entry.model_name
    group = _extra(entry, "tokenhub_whitelist_group")
    if not _text(group):
        findings.fail("B-02", relative, "whitelist model requires tokenhub_whitelist_group", model=model)
    receipt = _extra(entry, "tokenhub_whitelist")
    if not isinstance(receipt, dict) or not receipt:
        findings.fail("B-03", relative, "whitelist model requires tokenhub_whitelist receipt", model=model)
        return
    for field in ("EndpointId", "ModelId", "ApiEndpoint"):
        if not _text(receipt.get(field)):
            findings.fail("B-04", relative, f"tokenhub_whitelist.{field} must be non-empty", model=model)
    api_endpoint = _text(receipt.get("ApiEndpoint"))
    if api_endpoint:
        problem = _url_problem(api_endpoint)
        if problem is not None:
            findings.fail("B-04", relative, f"tokenhub_whitelist.ApiEndpoint {problem}", model=model)
        endpoints: list[tuple[str, str, str]] = []
        for capability in entry.capability_definitions:
            for binding in capability.bindings:
                if not binding.enabled:
                    continue
                endpoint = binding.capability.get("apiEndpoint") if isinstance(binding.capability, dict) else None
                if isinstance(endpoint, str) and endpoint.strip():
                    endpoints.append((capability.code, binding.code, endpoint.strip()))
        if not endpoints:
            findings.fail(
                "B-05",
                relative,
                "whitelist model requires an enabled binding capability.apiEndpoint",
                model=model,
            )
        for capability_code, binding_code, endpoint in endpoints:
            if endpoint.rstrip("/") != api_endpoint.rstrip("/"):
                findings.fail(
                    "B-05",
                    relative,
                    f"binding capability.apiEndpoint {endpoint!r} does not match receipt ApiEndpoint {api_endpoint!r}",
                    model=model,
                    capability=capability_code,
                    binding=binding_code,
                )


def _validate_pricing(
    entry: ModelEntry, receipt: dict[str, Any], relative: str, findings: _Findings
) -> None:
    model = entry.model_name
    price = entry.price if isinstance(entry.price, dict) else {}
    pricing = receipt.get("TokenPricing")
    if pricing is None:
        findings.warn("F-03", relative, "TokenHub receipt has no TokenPricing; price cannot be reconciled", model=model)
        return
    if not isinstance(pricing, dict):
        findings.fail("F-03", relative, "tokenhub_whitelist.TokenPricing must be an object", model=model)
        return
    for receipt_key, price_key in (("InputPrice", "input"), ("OutputPrice", "output")):
        if receipt_key not in pricing or pricing.get(receipt_key) is None:
            if price_key in price and price.get(price_key) is not None:
                findings.warn(
                    "F-03",
                    relative,
                    f"price.{price_key} has no matching TokenPricing.{receipt_key} receipt value",
                    model=model,
                )
            continue
        receipt_value = _decimal(pricing.get(receipt_key))
        if receipt_value is None:
            findings.fail(
                "F-03",
                relative,
                f"tokenhub_whitelist.TokenPricing.{receipt_key} must be numeric",
                model=model,
            )
            continue
        if price_key in price and price.get(price_key) is not None:
            price_value = _decimal(price.get(price_key))
            if price_value is None:
                findings.fail("F-03", relative, f"price.{price_key} must be numeric", model=model)
            elif price_value != receipt_value:
                findings.fail(
                    "F-03",
                    relative,
                    f"price.{price_key}={price.get(price_key)!r} contradicts TokenPricing.{receipt_key}={pricing.get(receipt_key)!r}",
                    model=model,
                )
    charging = price.get("charging")
    if isinstance(charging, list):
        for group in charging:
            items = group.get("items") if isinstance(group, dict) else None
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                condition = _text(item.get("condition")).casefold()
                receipt_key = "InputPrice" if condition == "input" else "OutputPrice" if condition == "output" else None
                if receipt_key is None or receipt_key not in pricing or pricing.get(receipt_key) is None:
                    continue
                receipt_value = _decimal(pricing.get(receipt_key))
                item_value = _decimal(item.get("price"))
                if receipt_value is not None and item_value is not None and item_value != receipt_value:
                    findings.fail(
                        "F-03",
                        relative,
                        f"price.charging {condition} price {item.get('price')!r} contradicts TokenPricing.{receipt_key}={pricing.get(receipt_key)!r}",
                        model=model,
                    )


def _validate_rate_limits(
    entry: ModelEntry, receipt: dict[str, Any], relative: str, findings: _Findings
) -> None:
    model = entry.model_name
    rate_limit = entry.rate_limit if isinstance(entry.rate_limit, dict) else {}
    for receipt_key, aliases in (
        ("RPM", ("requests_per_minute", "rpm")),
        ("QPM", ("queries_per_minute", "qpm")),
    ):
        raw_value = receipt.get(receipt_key)
        if receipt_key not in receipt or raw_value is None:
            findings.warn(
                "F-05",
                relative,
                f"TokenHub receipt has no {receipt_key}; rate limit is unverified",
                model=model,
            )
            for alias in aliases:
                if alias in rate_limit:
                    findings.warn(
                        "F-04",
                        relative,
                        f"rate_limit.{alias} has no TokenHub receipt {receipt_key} to corroborate",
                        model=model,
                    )
            continue
        receipt_value: int | None = None
        if isinstance(raw_value, int) and not isinstance(raw_value, bool):
            receipt_value = raw_value
        elif isinstance(raw_value, str) and raw_value.strip().isdigit():
            receipt_value = int(raw_value.strip())
        if receipt_value is None or receipt_value < 0:
            findings.fail(
                "F-04",
                relative,
                f"TokenHub receipt {receipt_key} must be a non-negative integer",
                model=model,
            )
            continue
        found = False
        for alias in aliases:
            if alias not in rate_limit:
                continue
            found = True
            value = rate_limit.get(alias)
            if not isinstance(value, int) or isinstance(value, bool) or value != receipt_value:
                findings.fail(
                    "F-04",
                    relative,
                    f"rate_limit.{alias}={value!r} contradicts TokenHub receipt {receipt_key}={receipt_value}",
                    model=model,
                )
        if not found:
            findings.warn(
                "F-04",
                relative,
                f"TokenHub receipt has {receipt_key}={receipt_value} but rate_limit lacks {'/'.join(aliases)}",
                model=model,
            )


def _validate_parameters(
    capability: ModelCapabilityDefinition,
    model: str,
    relative: str,
    findings: _Findings,
) -> set[str]:
    declared: set[str] = set()
    seen: set[str] = set()
    for index, parameter in enumerate(capability.parameters):
        if not isinstance(parameter, dict):
            findings.fail(
                "E-01",
                relative,
                f"parameter #{index} must be an object",
                model=model,
                capability=capability.code,
                parameter=f"#{index}",
            )
            continue
        raw_name = parameter.get("name")
        name = _text(raw_name)
        label = name or f"#{index}"
        if not name:
            findings.fail(
                "E-01",
                relative,
                "parameter name must be a non-empty string",
                model=model,
                capability=capability.code,
                parameter=label,
            )
        elif name.casefold() in seen:
            findings.fail(
                "E-01",
                relative,
                f"duplicate parameter name {name!r}",
                model=model,
                capability=capability.code,
                parameter=label,
            )
        else:
            seen.add(name.casefold())
            declared.add(name)
        type_name = _text(parameter.get("type"))
        if type_name not in PARAMETER_TYPES:
            findings.fail(
                "E-02",
                relative,
                f"parameter type {parameter.get('type')!r} is not one of {sorted(PARAMETER_TYPES)}",
                model=model,
                capability=capability.code,
                parameter=label,
            )
        if not isinstance(parameter.get("required"), bool):
            findings.fail(
                "E-03",
                relative,
                "parameter required must be a bool",
                model=model,
                capability=capability.code,
                parameter=label,
            )
        has_default = "defaultValue" in parameter
        default_value = parameter.get("defaultValue")
        if "choices" in parameter:
            choices = parameter.get("choices")
            if not isinstance(choices, list) or not choices:
                findings.fail(
                    "E-04",
                    relative,
                    "parameter choices must be a non-empty list",
                    model=model,
                    capability=capability.code,
                    parameter=label,
                )
            elif has_default:
                if not _choice_member(default_value, choices):
                    findings.fail(
                        "E-04",
                        relative,
                        f"defaultValue {default_value!r} is not in choices {choices!r}",
                        model=model,
                        capability=capability.code,
                        parameter=label,
                    )
                elif not _strict_choice_member(default_value, choices):
                    findings.warn(
                        "E-04",
                        relative,
                        f"defaultValue {default_value!r} matches choices {choices!r} only through runtime scalar coercion",
                        model=model,
                        capability=capability.code,
                        parameter=label,
                    )
        minimum = parameter.get("minimum")
        maximum = parameter.get("maximum")
        has_minimum = "minimum" in parameter
        has_maximum = "maximum" in parameter
        if has_minimum or has_maximum:
            if type_name not in NUMERIC_TYPES:
                findings.fail(
                    "E-05",
                    relative,
                    "minimum/maximum are allowed only for integer or number parameters",
                    model=model,
                    capability=capability.code,
                    parameter=label,
                )
            if has_minimum and not _is_number(minimum):
                findings.fail(
                    "E-05",
                    relative,
                    "minimum must be numeric",
                    model=model,
                    capability=capability.code,
                    parameter=label,
                )
            if has_maximum and not _is_number(maximum):
                findings.fail(
                    "E-05",
                    relative,
                    "maximum must be numeric",
                    model=model,
                    capability=capability.code,
                    parameter=label,
                )
            if _is_number(minimum) and _is_number(maximum) and minimum > maximum:
                findings.fail(
                    "E-05",
                    relative,
                    f"minimum {minimum!r} must not exceed maximum {maximum!r}",
                    model=model,
                    capability=capability.code,
                    parameter=label,
                )
        if has_default and type_name in PARAMETER_TYPES:
            if not _default_matches_type(default_value, type_name):
                findings.fail(
                    "E-06",
                    relative,
                    f"defaultValue {default_value!r} does not match parameter type {type_name!r}",
                    model=model,
                    capability=capability.code,
                    parameter=label,
                )
            elif _is_number(default_value):
                if _is_number(minimum) and default_value < minimum:
                    findings.fail(
                        "E-06",
                        relative,
                        f"defaultValue {default_value!r} is below minimum {minimum!r}",
                        model=model,
                        capability=capability.code,
                        parameter=label,
                    )
                if _is_number(maximum) and default_value > maximum:
                    findings.fail(
                        "E-06",
                        relative,
                        f"defaultValue {default_value!r} exceeds maximum {maximum!r}",
                        model=model,
                        capability=capability.code,
                        parameter=label,
                    )
    return declared


def _validate_binding_references(
    capability: ModelCapabilityDefinition,
    declared: set[str],
    model: str,
    relative: str,
    findings: _Findings,
) -> None:
    allowed = set(declared)
    for name in declared:
        allowed.add(_camel(name))
        allowed.add(name.split(".", 1)[0].split("[", 1)[0])
    for binding in capability.bindings:
        for key in binding.fixed_parameters:
            if not isinstance(key, str) or not key.strip():
                findings.fail(
                    "E-07",
                    relative,
                    "fixedParameters keys must be non-empty strings",
                    model=model,
                    capability=capability.code,
                    binding=binding.code,
                )
        for source, target in binding.parameter_mapping.items():
            source_name = _text(source)
            if not source_name or (
                source_name not in allowed and source_name not in _BUILTIN_PARAMETER_ALIASES
            ):
                findings.fail(
                    "E-07",
                    relative,
                    f"parameterMapping source {source!r} is not a declared parameter or built-in alias",
                    model=model,
                    capability=capability.code,
                    parameter=source if isinstance(source, str) else None,
                    binding=binding.code,
                )
            if isinstance(target, str):
                valid_target = bool(target.strip())
            elif isinstance(target, dict):
                valid_target = bool(_text(target.get("target")) or _text(target.get("name")))
            else:
                valid_target = False
            if not valid_target:
                findings.fail(
                    "E-07",
                    relative,
                    f"parameterMapping target for {source!r} is missing or empty",
                    model=model,
                    capability=capability.code,
                    parameter=source if isinstance(source, str) else None,
                    binding=binding.code,
                )
        for index, mapping in enumerate(binding.mappings):
            source = _text(mapping.source)
            target = _text(mapping.target)
            if not source or not target:
                findings.fail(
                    "E-07",
                    relative,
                    f"mappings[{index}] requires non-empty source and target",
                    model=model,
                    capability=capability.code,
                    parameter=source or None,
                    binding=binding.code,
                )
                continue
            if source not in allowed and source not in _BUILTIN_PARAMETER_ALIASES:
                findings.warn(
                    "E-07",
                    relative,
                    f"mappings[{index}] source {source!r} is not declared in parameters; runtime adds mapping sources to the allowed supplied-key set, but this mapping remains undeclared",
                    model=model,
                    capability=capability.code,
                    parameter=source,
                    binding=binding.code,
                )


def _validate_capability(
    capability: ModelCapabilityDefinition,
    entry: ModelEntry,
    is_whitelisted: bool,
    relative: str,
    findings: _Findings,
    root: Path,
) -> None:
    model = entry.model_name
    capability_code = capability.code or None
    for binding in capability.bindings:
        protocol = _text(binding.protocol)
        if not protocol:
            findings.fail(
                "C-05",
                relative,
                "binding protocol must be non-empty",
                model=model,
                capability=capability_code,
                binding=binding.code,
            )
        elif protocol not in KNOWN_PROTOCOLS:
            findings.fail(
                "C-05",
                relative,
                f"binding protocol {protocol!r} is not in the known protocol set",
                model=model,
                capability=capability_code,
                binding=binding.code,
            )
        kind = _text(binding.capability.get("kind")) if isinstance(binding.capability, dict) else ""
        if is_whitelisted and kind == "vision-video" and protocol == "openai-compatible-text":
            findings.warn(
                "C-06",
                relative,
                "vision-video whitelist model uses openai-compatible-text; official vision-video protocol documentation is pending N14-CM-02",
                model=model,
                capability=capability_code,
                binding=binding.code,
            )
    declared = _validate_parameters(capability, model, relative, findings)
    _validate_binding_references(capability, declared, model, relative, findings)
    status = _text(capability.evidence_status)
    if status not in EVIDENCE_STATUSES:
        findings.fail(
            "G-01",
            relative,
            f"evidenceStatus {capability.evidence_status!r} is not one of {sorted(EVIDENCE_STATUSES)}",
            model=model,
            capability=capability_code,
        )
    for index, url in enumerate(capability.source_urls):
        problem = _url_problem(url)
        if problem is not None:
            findings.fail(
                "H-01",
                relative,
                f"sourceUrls[{index}] {problem}",
                model=model,
                capability=capability_code,
            )
    record_ids = _extra(capability, "evidenceRecordIds", None)
    record_list: list[Any] = []
    if record_ids is not None:
        if not isinstance(record_ids, list) or any(not isinstance(item, str) or not item.strip() for item in record_ids):
            findings.fail(
                "G-03",
                relative,
                "evidenceRecordIds must be a list of non-empty strings",
                model=model,
                capability=capability_code,
            )
            if isinstance(record_ids, list):
                record_list = [item for item in record_ids if isinstance(item, str) and item.strip()]
        else:
            record_list = list(record_ids)
    valid_records = 0
    for record in record_list:
        problem = _evidence_record_problem(root, record)
        if problem is not None:
            findings.fail(
                "G-03",
                relative,
                f"evidenceRecordIds entry {record!r} {problem}",
                model=model,
                capability=capability_code,
            )
        else:
            valid_records += 1
    valid_urls = sum(1 for url in capability.source_urls if _url_problem(url) is None)
    if status == "VERIFIED" and valid_urls == 0 and valid_records == 0:
        findings.fail(
            "G-02",
            relative,
            "evidenceStatus VERIFIED requires at least one valid public sourceUrl or a resolving evidenceRecordIds entry",
            model=model,
            capability=capability_code,
        )
    if is_whitelisted and not capability.source_urls:
        findings.warn(
            "H-02",
            relative,
            "whitelist model capability has empty sourceUrls; add CM-03 evidence before upgrading evidenceStatus",
            model=model,
            capability=capability_code,
        )


def _validate_entry(
    entry: ModelEntry,
    raw_entry: dict[str, Any],
    relative: str,
    findings: _Findings,
    root: Path,
    harness_products: set[str] | None,
) -> None:
    model = entry.model_name
    is_whitelisted = _extra(entry, "whitelist", False) is True
    harness_product = _text(entry.harness_product)
    if not harness_product:
        findings.fail("D-01", relative, "harness_product is required", model=model)
    elif harness_products is not None and harness_product not in harness_products:
        findings.fail(
            "D-01",
            relative,
            f"harness_product {harness_product!r} is not defined in {HARNESS_RELATIVE.as_posix()}",
            model=model,
        )
    if not entry.capability_definitions:
        findings.fail("C-01", relative, "at least one capability definition is required", model=model)
    price = entry.price if isinstance(entry.price, dict) else {}
    if not price:
        findings.fail("F-01", relative, "price must be a non-empty object", model=model)
    elif not _text(price.get("currency")):
        findings.fail("F-01", relative, "price.currency is required", model=model)
    rate_limit = entry.rate_limit if isinstance(entry.rate_limit, dict) else {}
    if not rate_limit:
        findings.fail("F-02", relative, "rate_limit must be a non-empty object", model=model)
    else:
        for key, value in rate_limit.items():
            if key == "source":
                continue
            if not _is_non_negative_int(value):
                findings.fail(
                    "F-02",
                    relative,
                    f"rate_limit.{key} must be a non-negative integer",
                    model=model,
                )
    model_sources = _extra(entry, "sourceUrls", None)
    if model_sources is not None:
        if not isinstance(model_sources, list):
            findings.fail("H-01", relative, "model-level sourceUrls must be a list", model=model)
        else:
            for index, url in enumerate(model_sources):
                problem = _url_problem(url)
                if problem is not None:
                    findings.fail(
                        "H-01",
                        relative,
                        f"model-level sourceUrls[{index}] {problem}",
                        model=model,
                    )
    if is_whitelisted:
        _validate_whitelist_model(entry, relative, findings)
        receipt = _extra(entry, "tokenhub_whitelist")
        if isinstance(receipt, dict):
            _validate_pricing(entry, receipt, relative, findings)
            _validate_rate_limits(entry, receipt, relative, findings)
    for capability in entry.capability_definitions:
        _validate_capability(capability, entry, is_whitelisted, relative, findings, root)


def validate_registry(root: Path | str = PROJECT_ROOT) -> ValidationReport:
    resolved_root = Path(root).resolve()
    findings = _Findings(resolved_root)
    models_dir = resolved_root / "configs" / "models"
    files = sorted(path for path in models_dir.glob(REGISTRY_GLOB) if path.is_file()) if models_dir.is_dir() else []
    registry_files = [path.relative_to(resolved_root).as_posix() for path in files]
    if not files:
        findings.fail("STRUCT-01", "configs/models", f"no registry files match {REGISTRY_GLOB}")
    harness_products = _load_harness_products(resolved_root, findings)
    seen_names: dict[str, tuple[str, str]] = {}
    seen_routes: dict[str, tuple[str, str]] = {}
    models_checked = 0
    for path in files:
        relative = path.relative_to(resolved_root).as_posix()
        loaded = _load_registry_file(path, relative, findings)
        if loaded is None:
            continue
        raw, registry = loaded
        models_checked += len(registry.models)
        _validate_whitelist_consistency(raw, registry, relative, findings)
        raw_models = raw.get("models") if isinstance(raw.get("models"), list) else []
        for index, entry in enumerate(registry.models):
            raw_entry = raw_models[index] if index < len(raw_models) and isinstance(raw_models[index], dict) else {}
            _validate_global_identity(entry, raw_entry, relative, findings, seen_names, seen_routes)
            _validate_entry(entry, raw_entry, relative, findings, resolved_root, harness_products)
    return ValidationReport(
        root=str(resolved_root),
        registry_files=registry_files,
        models_checked=models_checked,
        findings=findings.items,
    )


def format_finding(finding: Finding) -> str:
    parts = [f"[{finding.severity}] {finding.rule}", f"file={finding.file}"]
    for label, value in (
        ("model", finding.model),
        ("capability", finding.capability),
        ("parameter", finding.parameter),
        ("binding", finding.binding),
    ):
        if value:
            parts.append(f"{label}={value}")
    return " | ".join(parts) + f" | {finding.message}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Offline Heart model registry validator")
    parser.add_argument("--json", action="store_true", help="Emit the full report as JSON")
    return parser


def main(argv: Sequence[str] | None = None, root: Path | str | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = validate_registry(root if root is not None else PROJECT_ROOT)
    if args.json:
        print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2))
    else:
        for finding in report.findings:
            print(format_finding(finding))
        print(
            f"Summary: errors={len(report.errors)} warnings={len(report.warnings)} "
            f"files={len(report.registry_files)} models={report.models_checked}"
        )
        print("RESULT: PASS" if report.ok else "RESULT: FAIL")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
