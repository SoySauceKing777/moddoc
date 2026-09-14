"""Deterministic rendering for grounded retrieval answers.

Claude decides which returned facts answer the question and how to group them.
It does not decide provenance labels, source roles, bundle completeness, or the
final Markdown representation. Those are derived from the typed retrieval
records registered here.

The module deliberately knows ontology *predicates* and source-role vocabulary,
but no model names. A renamed or newly researched model follows the same path.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
from typing import AbstractSet, Any, Mapping, Optional, Sequence


ANSWER_OUTPUT_FORMAT: dict[str, Any] = {
    "type": "json_schema",
    "schema": {
        "type": "object",
        "properties": {
            "sections": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "fact_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                        },
                    },
                    "required": ["title", "fact_ids"],
                    "additionalProperties": False,
                },
            },
            "status": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": ["none", "no_context", "out_of_scope", "web"],
                    },
                    "text": {"type": "string"},
                    "source_urls": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "required": ["kind", "text", "source_urls"],
                "additionalProperties": False,
            },
        },
        "required": ["sections", "status"],
        "additionalProperties": False,
    },
}


_AUTHORITY_TAGS = {
    "[FIBO fact]",
    "[Quant-model metadata]",
    "[Source-backed claim]",
    "[OWL-RL entailment]",
    "[Local teaching policy]",
}
_SOURCE_RELATION_PREDICATES = {"hasSource", "sourceEvidence"}
_SOURCE_DETAIL_PREDICATES = {
    "bibliographicCitation", "claimText", "title", "sourceURL",
    "retrievalDate", "sourceRole", "sourceType", "creator", "issued",
}
_SOURCE_SECTION_WORDS = {"source", "sources", "citation", "citations",
                         "evidence", "publication", "publications"}
_ROLE_HEADINGS = {
    "original": "Original Sources",
    "foundational": "Foundational Sources",
    "extension": "Later Extensions",
    "validation": "Validation Evidence",
    "implementation": "Implementation Sources",
    "secondary": "Secondary Sources",
    "unclassified": "Linked Evidence (role not determined)",
}
_ROLE_ORDER = tuple(_ROLE_HEADINGS)


@dataclass
class GroundingLedger:
    facts: dict[str, Any] = field(default_factory=dict)
    fact_order: list[str] = field(default_factory=list)
    bundles: dict[str, list[str]] = field(default_factory=dict)
    # Sets that may not be answered in part: a model's assumptions, inputs,
    # outputs, equations, limitations and calibration parameters, plus each
    # member's own detail. Populated from ContextFact.completion_groups.
    completion_groups: dict[str, list[str]] = field(default_factory=dict)
    conflicts: list[Any] = field(default_factory=list)

    def reset(self) -> None:
        self.facts.clear()
        self.fact_order.clear()
        self.bundles.clear()
        self.completion_groups.clear()
        self.conflicts.clear()

    def add_packet(self, packet: Any) -> None:
        """Register only facts actually emitted into a packet.

        ``format_packet`` assigns ``answer_tag`` while packing. Facts rejected
        by the character ceiling retain ``None`` and therefore cannot become
        answerable merely because they still exist in ``ContextPacket.facts``.
        """
        emitted = [
            fact for fact in getattr(packet, "facts", ())
            if getattr(fact, "answer_tag", None) in _AUTHORITY_TAGS
        ]
        emitted.sort(key=lambda fact: (
            getattr(fact, "emission_order", None) is None,
            getattr(fact, "emission_order", 0) or 0,
            str(getattr(fact, "fact_id", "")),
        ))
        for fact in emitted:
            fact_id = str(fact.fact_id)
            if fact_id not in self.facts:
                self.fact_order.append(fact_id)
            self.facts[fact_id] = fact
            if getattr(fact, "atomic_bundle", False) and getattr(fact, "bundle_id", None):
                members = self.bundles.setdefault(str(fact.bundle_id), [])
                if fact_id not in members:
                    members.append(fact_id)
            for group in getattr(fact, "completion_groups", ()) or ():
                members = self.completion_groups.setdefault(str(group), [])
                if fact_id not in members:
                    members.append(fact_id)
        known = set(self.facts)
        for conflict in getattr(packet, "conflicts", ()):
            if (conflict.left_fact_id in known and conflict.right_fact_id in known
                    and conflict not in self.conflicts):
                self.conflicts.append(conflict)

    def completion_group_homes(
        self, section_requests: Sequence[Sequence[str]]
    ) -> list[set[str]]:
        """Decide which section each completion set is answered in.

        A set belongs to the section that explicitly asked for the most of its
        members; ties go to the earlier section. Without this, one incidental
        member dragged its whole set into the wrong heading: a live run put a
        single dividend-yield INPUT in its Assumptions section, which pulled
        all six inputs and their definitions under "Assumptions" and left the
        Inputs section empty enough to be dropped altogether.

        A fact a section explicitly requested still renders in that section.
        Only the EXPANSION is confined to the set's home.
        """
        counts: dict[str, dict[int, int]] = {}
        for index, requested in enumerate(section_requests):
            wanted = {str(item) for item in requested}
            for group, members in self.completion_groups.items():
                overlap = len(wanted.intersection(members))
                if overlap:
                    counts.setdefault(group, {})[index] = overlap
        homes: list[set[str]] = [set() for _ in section_requests]
        for group, per_section in counts.items():
            best = max(per_section.items(), key=lambda item: (item[1], -item[0]))[0]
            homes[best].add(group)
        return homes

    def expanded_ids(self, requested: Sequence[str],
                     groups: Optional[AbstractSet[str]] = None) -> list[str]:
        """Expand a selection to every group it touches, to a fixed point.

        Atomic bundles keep an equation with its form. Completion groups keep
        a set whole: selecting one of a model's assumptions answers with all
        of the assumptions that reached the packet, because five of six reads
        as the entire list and is therefore a false statement about the model.

        Iterated rather than single-pass because the relations overlap - one
        assumption belongs to its sibling set AND to its own detail group, and
        pulling in a sibling pulls in that sibling's definition in turn.
        """
        selected = {str(item) for item in requested}
        completion = (
            self.completion_groups.values() if groups is None
            else [members for group, members in self.completion_groups.items()
                  if group in groups]
        )
        expandable = list(self.bundles.values()) + list(completion)
        while True:
            before = len(selected)
            for members in expandable:
                if selected.intersection(members):
                    selected.update(members)
            if len(selected) == before:
                break
        return [fact_id for fact_id in self.fact_order if fact_id in selected]

    def evidence_facts(self, evidence_uri: str) -> list[Any]:
        return [
            fact for fact in self.facts.values()
            if getattr(fact, "subject_uri", "") == evidence_uri
            and getattr(fact, "entity_kind", None) == "evidence"
        ]

    def evidence_complete(self, evidence_uri: str) -> bool:
        predicates = {
            getattr(fact, "predicate_label", "")
            for fact in self.evidence_facts(evidence_uri)
        }
        return {"bibliographicCitation", "claimText"} <= predicates


ANSWER_LEDGER = GroundingLedger()


@dataclass(frozen=True)
class RenderResult:
    text: str
    errors: tuple[str, ...] = ()
    used_fact_ids: tuple[str, ...] = ()


def _clean_title(value: Any) -> str:
    title = " ".join(str(value or "").split())
    for tag in _AUTHORITY_TAGS:
        title = title.replace(tag, "")
    title = re.sub(r"https?://\S+", "", title).strip(" #:-")
    return title[:120]


def _normal_statement(fact: Any) -> str:
    statement = str(getattr(fact, "statement", "")).strip()
    statement = re.sub(r"\s+", " ", statement)
    scopes = tuple(getattr(fact, "scope_labels", ()) or ())
    if scopes:
        statement = statement.rstrip(".") + f" (scope: {', '.join(scopes)})."
    reason = str(getattr(fact, "reason", "") or "").strip()
    if reason:
        statement += " " + reason
    return statement


def _source_record(ledger: GroundingLedger, evidence_uri: str) -> tuple[str, str]:
    facts = ledger.evidence_facts(evidence_uri)
    values: dict[str, str] = {}
    role = "unclassified"
    for fact in facts:
        predicate = str(getattr(fact, "predicate_label", ""))
        value = str(getattr(fact, "literal_value", "") or "").strip()
        if predicate == "sourceRole":
            role = str(getattr(fact, "source_role", None) or "unclassified")
        elif predicate == "sourceURL":
            values[predicate] = str(getattr(fact, "value_url", "") or value)
        elif predicate in _SOURCE_DETAIL_PREDICATES and value:
            values[predicate] = value

    citation = values.get("bibliographicCitation") or values.get("title") or "Evidence record"
    claim = values.get("claimText")
    url = values.get("sourceURL")
    text = citation.rstrip(".") + "."
    if claim:
        text += " Supported claim: " + claim
    if url and re.match(r"^https?://[^\s]+$", url):
        text += f" [Source]({url})"
    return role if role in _ROLE_HEADINGS else "unclassified", text


def _render_status(status: Mapping[str, Any]) -> str:
    kind = str(status.get("kind") or "none")
    if kind == "none":
        return ""
    if kind == "no_context":
        return "No canonical context matched this query."
    if kind == "out_of_scope":
        return "This retrieval agent provides model and product context; numerical pricing is out of scope."
    text = str(status.get("text") or "").strip()
    if kind == "web":
        urls = [
            str(url) for url in status.get("source_urls", []) or []
            if re.match(r"^https?://[^\s]+$", str(url))
        ]
        if urls:
            text += "\n\n" + " ".join(f"[Source {i}]({url})" for i, url in enumerate(urls, 1))
    return text


def render_structured_answer(payload: Any,
                             ledger: GroundingLedger = ANSWER_LEDGER) -> RenderResult:
    """Validate fact selections and deterministically render final Markdown."""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError:
            pass
    if not isinstance(payload, Mapping):
        return RenderResult("No grounded answer was produced.", ("payload_not_object",))

    errors: list[str] = []
    used: list[str] = []
    seen: set[str] = set()
    markdown_sections: list[tuple[str, list[str]]] = []
    evidence_uris: set[str] = set()

    raw_sections = payload.get("sections", [])
    if not isinstance(raw_sections, list):
        raw_sections = []
        errors.append("sections_not_array")

    # Parse every section before rendering any: which section owns a
    # completion set is decided across the whole selection, not one at a time.
    parsed: list[tuple[str, list[str]]] = []
    for section in raw_sections:
        if not isinstance(section, Mapping):
            errors.append("section_not_object")
            continue
        title = _clean_title(section.get("title")) or "Retrieved Facts"
        requested = section.get("fact_ids", [])
        if not isinstance(requested, list):
            errors.append(f"fact_ids_not_array:{title}")
            continue
        parsed.append((title, [str(item) for item in requested]))

    homes = ledger.completion_group_homes([ids for _title, ids in parsed])

    for (title, requested), owned_groups in zip(parsed, homes):
        ids = ledger.expanded_ids(requested, groups=owned_groups)
        unknown = [str(item) for item in requested if str(item) not in ledger.facts]
        errors.extend(f"unknown_fact_id:{item}" for item in unknown)

        lines: list[str] = []
        statement_keys: set[tuple[str, str]] = set()
        for fact_id in ids:
            if fact_id in seen:
                continue
            seen.add(fact_id)
            fact = ledger.facts[fact_id]
            predicate = str(getattr(fact, "predicate_label", ""))

            if getattr(fact, "entity_kind", None) == "evidence":
                evidence_uris.add(str(getattr(fact, "subject_uri", "")))
                used.append(fact_id)
                continue
            if predicate in _SOURCE_RELATION_PREDICATES:
                evidence_uri = str(getattr(fact, "evidence_uri", "") or "")
                if evidence_uri and ledger.evidence_complete(evidence_uri):
                    evidence_uris.add(evidence_uri)
                    used.append(fact_id)
                else:
                    errors.append(f"incomplete_evidence:{evidence_uri or fact_id}")
                continue

            tag = str(getattr(fact, "answer_tag", ""))
            statement = _normal_statement(fact)
            key = (tag, statement.casefold())
            if not statement or key in statement_keys:
                continue
            statement_keys.add(key)
            lines.append(f"- {tag} {statement}")
            used.append(fact_id)

        # A section intended for sources is rendered from complete evidence
        # records below, where source-role headings cannot be fabricated.
        title_words = set(re.findall(r"[a-z]+", title.lower()))
        if lines and not title_words.intersection(_SOURCE_SECTION_WORDS):
            markdown_sections.append((title, lines))
        elif lines:
            markdown_sections.append(("Retrieved Facts", lines))

    selected = set(seen)
    scope_lines: list[str] = []
    for conflict in ledger.conflicts:
        if not {conflict.left_fact_id, conflict.right_fact_id} <= selected:
            continue
        left = ledger.facts[conflict.left_fact_id]
        right = ledger.facts[conflict.right_fact_id]
        if conflict.resolution == "scoped":
            left_scope = ", ".join(conflict.left_scopes)
            right_scope = ", ".join(conflict.right_scopes)
            left_text = _normal_statement(left).rstrip(".")
            right_text = _normal_statement(right).rstrip(".")
            tag = (left.answer_tag if left.answer_tag == right.answer_tag
                   else "[Quant-model metadata]")
            scope_lines.append(
                f"- {tag} Scope distinction: {left_text}; under {left_scope}. "
                f"{right_text}; under {right_scope}."
            )
        else:
            scope_lines.append(
                f"- {left.answer_tag} Unresolved tension: {_normal_statement(left)} "
                f"{right.answer_tag} {_normal_statement(right)}"
            )
    if scope_lines:
        markdown_sections.append(("Scope Distinctions", scope_lines))

    source_groups: dict[str, list[str]] = {role: [] for role in _ROLE_ORDER}
    for uri in sorted(evidence_uris):
        if not uri or not ledger.evidence_complete(uri):
            errors.append(f"incomplete_evidence:{uri or '<empty>'}")
            continue
        role, text = _source_record(ledger, uri)
        source_groups[role].append(f"- [Source-backed claim] {text}")

    for role in _ROLE_ORDER:
        if source_groups[role]:
            markdown_sections.append((_ROLE_HEADINGS[role], source_groups[role]))

    parts: list[str] = []
    for title, lines in markdown_sections:
        if not lines:
            continue
        parts.append(f"## {title}\n\n" + "\n".join(lines))

    status = payload.get("status", {})
    status_text = _render_status(status if isinstance(status, Mapping) else {})
    if status_text:
        parts.append(status_text)

    if not parts:
        parts.append("No grounded answer was produced from the retrieved facts.")
        errors.append("empty_grounded_answer")
    return RenderResult(
        text="\n\n".join(parts).strip(),
        errors=tuple(dict.fromkeys(errors)),
        used_fact_ids=tuple(dict.fromkeys(used)),
    )
