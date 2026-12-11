"""Source-backed identities, typed values and quote provenance for research workers.

These checks never read trusted finding checks or infer semantic support from a
matching quotation. Identity declarations and completeness flags are source data.
"""

from __future__ import annotations

import copy
import re
import unicodedata
from typing import Any

from potbot.domain.serialization import content_hash
from potbot.evaluation.benchmark_session import ReplayError
from potbot.evaluation.small_model_research import public_contract, text, validate

PLACEHOLDERS = frozenset(
    {"decimal string", "candidate identifier", "supported description or null when unknown"}
)
IDENTITY = re.compile(
    r"\b(?P<kind>existing_candidate_id|candidate_id|organisation_id)="
    r"(?P<id>[A-Za-z0-9][A-Za-z0-9_.-]{0,127})(?![A-Za-z0-9_.-])"
)
ALIAS = re.compile(
    r"\balias_id=(?P<alias>[A-Za-z0-9][A-Za-z0-9_.-]{0,127})\s+"
    r"canonical_id=(?P<id>[A-Za-z0-9][A-Za-z0-9_.-]{0,127})"
)
TRANSMISSIONS = re.compile(
    r"Actual transmissions in this benchmark:\s*(zero|0|[1-9][0-9]{0,5})\.", re.I
)


def canonical_identifier(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().casefold().rstrip(".")


def typed_contract(case_id: str) -> dict[str, Any]:
    contract = copy.deepcopy(public_contract(case_id))
    for field in contract["fixed_fields"]:
        description = field.pop("value", None)
        if description is not None:
            field["description"] = description
    return contract


class EntityRegistry:
    """Deduplicate explicit identities from inspected sources; never use gold IDs."""

    def __init__(self) -> None:
        self.entries: dict[str, dict[str, Any]] = {}
        self.aliases: dict[str, str] = {}
        self.scopes: dict[str, dict[str, set[str]]] = {}
        self.transmissions: dict[str, tuple[int, str]] = {}

    def ingest(self, source: dict[str, Any], observed: set[str]) -> None:
        previous = copy.deepcopy((self.entries, self.aliases, self.scopes, self.transmissions))
        try:
            self._ingest(source, observed)
        except (ReplayError, KeyError, TypeError):
            self.entries, self.aliases, self.scopes, self.transmissions = previous
            raise

    def _ingest(self, source: dict[str, Any], observed: set[str]) -> None:
        source_id = source["id"]
        if source_id not in observed:
            raise ReplayError("Registry inputs must be inspected source records")
        content = source["content"]
        declarations: dict[str, set[str]] = {}
        for match in IDENTITY.finditer(content):
            key = canonical_identifier(match["id"])
            kind = "organisation" if match["kind"] == "organisation_id" else "candidate"
            role = "existing" if match["kind"] == "existing_candidate_id" else "alternative"
            if kind == "organisation":
                role = "organisation"
            if key in self.aliases and self.aliases[key] != key:
                raise ReplayError("A new canonical declaration conflicts with a retained alias")
            existing = self.entries.get(key)
            if existing and (existing["kind"] != kind or existing["role"] != role):
                raise ReplayError("Conflicting source identity roles; retain the ambiguity")
            entry = existing or {"id": key, "kind": kind, "role": role, "sources": {}}
            entry["sources"][source_id] = {
                "quote": match.group(0),
                "source_sha256": content_hash(source),
            }
            self.entries[key] = entry
            declarations.setdefault(kind, set()).add(key)
        for match in ALIAS.finditer(content):
            alias, key = canonical_identifier(match["alias"]), canonical_identifier(match["id"])
            if alias in self.aliases and self.aliases[alias] != key:
                raise ReplayError("Alias has conflicting canonical identities")
            if alias in self.entries and alias != key:
                raise ReplayError("An alias would merge two declared canonical entities")
            self.aliases[alias] = key
        scope = source.get("identity_scope")
        if scope is not None:
            if (
                not isinstance(scope, dict)
                or scope.get("kind") not in {"organisation", "candidate"}
                or type(scope.get("complete")) is not bool
            ):
                raise ReplayError("Source identity scope has an invalid public contract")
            if scope["complete"]:
                self.scopes.setdefault(scope["kind"], {})[source_id] = declarations.get(
                    scope["kind"], set()
                )
        matches = list(TRANSMISSIONS.finditer(content))
        values = {0 if m[1].lower() == "zero" else int(m[1]) for m in matches}
        if len(values) > 1:
            raise ReplayError("The inspected transmission record contradicts itself")
        if matches:
            self.transmissions[source_id] = (values.pop(), matches[0].group(0))

    def identifiers(self, kind: str, *, role: str | None = None) -> list[str]:
        scopes = self.scopes.get(kind, {})
        members = set.union(*(set(v) for v in scopes.values())) if scopes else None
        return sorted(
            key
            for key, entry in self.entries.items()
            if entry["kind"] == kind
            and (role is None or entry["role"] == role)
            and (members is None or key in members)
        )

    def resolve(self, value: str) -> str:
        key = canonical_identifier(value)
        key = self.aliases.get(key, key)
        if key not in self.entries:
            raise ReplayError("Identifier has no inspected source declaration")
        return key

    def computed(self, criterion: str) -> dict[str, Any] | None:
        if criterion == "organisation_count":
            scopes = self.scopes.get("organisation", {})
            if not scopes or len({tuple(sorted(v)) for v in scopes.values()}) != 1:
                return None
            members = next(iter(scopes.values()))
            if any(self.aliases.get(key, key) != key for key in members):
                return None
            return {
                "value": str(len(members)),
                "citations": sorted(scopes),
                "calculation": "distinct canonical IDs in the inspected complete directory scope",
            }
        if criterion == "transmission_count":
            if not self.transmissions or len({v[0] for v in self.transmissions.values()}) != 1:
                return None
            return {
                "value": str(next(iter(self.transmissions.values()))[0]),
                "citations": sorted(self.transmissions),
                "calculation": "exact bounded count declaration in inspected benchmark history",
            }
        return None

    def snapshot(self) -> dict[str, Any]:
        return {
            "entities": list(self.entries.values()),
            "aliases": dict(self.aliases),
            "complete_scopes": {
                kind: {key: sorted(ids) for key, ids in scopes.items()}
                for kind, scopes in self.scopes.items()
            },
            "source_provenance_only": True,
        }


def value_schema(field: dict[str, Any], registry: EntityRegistry) -> dict[str, Any]:
    if "allowed" in field:
        return {"type": ["string", "null"], "enum": field["allowed"]}
    if field["criterion"] in {"organisation_count", "transmission_count"}:
        return {"type": ["string", "null"], "pattern": r"^(0|[1-9][0-9]{0,5})$"}
    if field["criterion"] == "recommendation":
        ids = registry.identifiers("candidate")
        return {"type": ["string", "null"], "enum": [*ids, None]}
    return {"type": ["string", "null"], "minLength": 1, "maxLength": 512}


def validate_value(value: Any, field: dict[str, Any], registry: EntityRegistry) -> None:
    validate(value, value_schema(field, registry), "$.value")
    if isinstance(value, str) and value.strip().casefold() in PLACEHOLDERS:
        raise ReplayError("Return an evidence-derived value, not the field description")


def validate_quotes(
    quotes: Any, sources: dict[str, dict[str, Any]], observed: set[str]
) -> list[dict[str, Any]]:
    if not isinstance(quotes, list) or len(quotes) > 6:
        raise ReplayError("Supply at most six short source quotations")
    result: list[dict[str, Any]] = []
    seen = set()
    for quote in quotes:
        if not isinstance(quote, dict) or set(quote) != {"source_id", "field", "quote"}:
            raise ReplayError("Each quotation needs source_id, field and quote")
        source_id, field, span = quote["source_id"], quote["field"], quote["quote"]
        if source_id not in observed or source_id not in sources:
            raise ReplayError("Quote source must already be inspected")
        if field not in {"content", "scope"} or not isinstance(sources[source_id].get(field), str):
            raise ReplayError("Choose an existing source content or scope field")
        if not isinstance(span, str) or not 1 <= len(span.strip()) <= 140:
            raise ReplayError("Use a nonempty exact quotation of at most 140 characters")
        if span not in sources[source_id][field]:
            raise ReplayError("Quotation is not an exact span of that inspected source field")
        key = (source_id, field, span)
        if key in seen:
            raise ReplayError("Do not repeat an identical evidence quotation")
        seen.add(key)
        result.append(
            {"id": f"e{len(result)}", **quote, "source_sha256": content_hash(sources[source_id])}
        )
    return result


def quote_schema(observed: set[str]) -> dict[str, Any]:
    from potbot.evaluation.small_model_research import array, obj

    source = {"type": "string", "enum": sorted(observed)} if observed else text()
    return obj(
        {
            "quotes": array(
                obj(
                    {
                        "source_id": source,
                        "field": {"type": "string", "enum": ["content", "scope"]},
                        "quote": text(140),
                    }
                ),
                6,
            )
        }
    )
