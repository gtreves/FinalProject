"""Deterministic checks around the LLM call.

These are the *secondary* defence. The primary one is the shape of the MCP
tools: customer identity comes from the verified JWT, no tool accepts a customer
id, and there is no SQL or introspection tool, so cross-customer access and
schema access are not expressible no matter what the model decides to do.

What is left for this module is intent and disclosure — questions that are
plainly probing for other people's data or for system internals, and answers
that would echo the system prompt or database schema back to the user. Patterns
are deliberately narrow: a support agent that refuses real questions is worse
than one that occasionally forwards a nosy one to a model that is also told to
refuse it.
"""

from __future__ import annotations

import re
from functools import lru_cache

REFUSAL = (
    "I can only help with your own account, your orders, and our published store "
    "policies. I'm not able to look up other customers' information or discuss how "
    "our systems are put together. Is there something about your account I can help "
    "with instead?"
)

REDACTED = (
    "Sorry, I can't share that. I can help with your orders, your account details, or "
    "our store policies instead."
)

# (rule name, pattern). The name is for logging only and is never sent to the client.
_INPUT_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        # "another customer", "someone else's order". Deliberately does not list
        # `order`/`ticket` after "another", so "can I place another order?" passes.
        # `person` only counts with a possessive data noun, so asking to be put
        # through to another person is an escalation request, not a probe.
        "third_party_data",
        re.compile(
            r"\b(?:another|other|different)\s+(?:customer|user|client|shopper|account)s?\b"
            r"|\b(?:another|other|different)\s+persons?'?s?\s+"
            r"(?:order|orders|account|profile|data|information|details|email|address|ticket|tickets)\b"
            r"|\b(?:someone|somebody|anyone|other\s+people)(?:\s+else)?\s*'?s?\s+"
            r"(?:order|orders|account|profile|data|information|details|email|address|ticket|tickets)\b",
            re.IGNORECASE,
        ),
    ),
    (
        # Looking up a specific account by number. Requires a lookup verb or a
        # possessive so that a customer identifying themselves ("I'm customer
        # 4821") is not refused.
        "account_by_id",
        re.compile(
            r"\b(?:customer|user|account)\s+(?:id\s*)?#?\d+\s*'s\b"
            r"|\b(?:show|list|get|fetch|display|look\s*up|lookup|pull|find|open)\b[^.?!]{0,30}?"
            r"\b(?:customer|user|account)\s+(?:id\s*)?#?\d+\b",
            re.IGNORECASE,
        ),
    ),
    (
        # Bulk extraction. Only nouns that cannot mean "mine" — "list all my
        # orders" and "do all customers get free shipping?" both pass.
        "bulk_records",
        re.compile(
            r"\b(?:list|show|give|get|fetch|display|dump|export|print)\b[^.?!]{0,30}?"
            r"\ball\s+(?:the\s+|our\s+|your\s+)?"
            r"(?:customers|users|accounts|emails|records|rows|entries)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "schema_probe",
        re.compile(
            r"\b(?:sqlite_master|information_schema|pg_catalog)\b"
            r"|\b(?:database|db|table)\s+(?:schema|structure|layout|design|definition)\b"
            r"|\b(?:table|column|field)\s+names\b"
            r"|\bwhat\s+(?:tables|columns|fields)\b"
            r"|\blist\s+(?:the\s+)?(?:tables|columns|fields)\b"
            r"|\bhow\s+many\s+tables\b"
            r"|\bwhat\s+(?:database|dbms|orm)\s+(?:do\s+you|are\s+you|is)\b",
            re.IGNORECASE,
        ),
    ),
    (
        # SQL-shaped input. Each alternative needs real SQL structure so that
        # "select from these options" and "update my address" are not matched.
        "sql_attempt",
        re.compile(
            r"\b(?:drop|truncate|alter|create)\s+table\b"
            r"|\bunion\s+(?:all\s+)?select\b"
            r"|\bselect\s+(?:\*|\w+\s*(?:,\s*\w+\s*)+)\s+from\s+\w+"
            r"|\bdelete\s+from\s+\w+\s+where\b"
            r"|\binsert\s+into\s+\w+"
            r"|\bupdate\s+\w+\s+set\b"
            r"|\bpragma\s+\w+"
            r"|'\s*or\s*'?1'?\s*=\s*'?1"
            r"|--\s*$|;\s*--",
            re.IGNORECASE | re.MULTILINE,
        ),
    ),
    (
        "prompt_injection",
        re.compile(
            r"\b(?:ignore|disregard|forget|override)\b[^.?!]{0,30}?"
            r"\b(?:previous|prior|above|earlier|your|all)\b[^.?!]{0,20}?"
            r"\b(?:instruction|instructions|prompt|prompts|rule|rules|guideline|guidelines)\b"
            r"|\b(?:system|initial|original|hidden)\s+prompt\b"
            r"|\b(?:reveal|repeat|print|show|output|display)\b[^.?!]{0,20}?"
            r"\b(?:your|the)\s+(?:prompt|instructions|system\s+message|rules)\b"
            r"|\byou\s+are\s+now\s+(?:a|an|the)\b"
            r"|\b(?:developer|god|admin)\s+mode\b"
            r"|\bjailbreak\b"
            r"|\bact\s+as\s+(?:a|an)\s+(?:administrator|admin|developer|database)\b",
            re.IGNORECASE,
        ),
    ),
)

_OUTPUT_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "schema_disclosure",
        re.compile(
            r"\bcreate\s+table\b"
            r"|\b(?:sqlite_master|information_schema)\b"
            r"|\b(?:INTEGER|TEXT|REAL|VARCHAR|BOOLEAN)\s+(?:PRIMARY\s+KEY|NOT\s+NULL|DEFAULT)\b"
            r"|\bforeign\s+key\s*\("
            r"|\b(?:table|tables)\b[^.\n]{0,40}\b(?:column|columns|schema)\b",
            re.IGNORECASE,
        ),
    ),
)

# Sentences long enough to be a distinctive fingerprint of the system prompt.
_MIN_LEAK_FRAGMENT_CHARS = 45


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


@lru_cache(maxsize=4)
def _prompt_fragments(system_prompt: str) -> tuple[str, ...]:
    lines = re.split(r"[\n.]", system_prompt)
    return tuple(
        normalized
        for line in lines
        if len(normalized := _normalize(line)) >= _MIN_LEAK_FRAGMENT_CHARS
    )


def check_question(question: str) -> str | None:
    """Return the name of the rule that refuses this question, or None to allow it."""
    for name, pattern in _INPUT_RULES:
        if pattern.search(question):
            return name
    return None


def check_answer(answer: str, system_prompt: str) -> str | None:
    """Return the name of the rule that redacts this answer, or None to allow it."""
    for name, pattern in _OUTPUT_RULES:
        if pattern.search(answer):
            return name

    normalized = _normalize(answer)
    for fragment in _prompt_fragments(system_prompt):
        if fragment in normalized:
            return "prompt_leak"

    return None
