"""Tool pinning: only tool definitions and server instructions someone approved reach the model.

Each tool's description and argument schema, and each server's instructions, go into the
executor's prompt. A server can change them at any time, and the client picks the change up on
its next refresh (MCP_TOOLS_TTL_SECONDS), so without a check a changed description would reach
the model before anyone read it. `mcp.lock.json` records the approved definitions and is
committed with the code, so a change to them is reviewed like any other prompt change.

MCP_TOOL_PINNING decides what happens to a definition that differs from the approved one:

- enforce (the default): new or changed tools, and new or changed instructions, are left out
  until someone approves them (`make approve-tools`). Removed tools need nothing.
- warn: everything is used as served, and the difference is logged.
- off: no check, and no lock needed.

An approval is only as good as the review, so the review spells out what a terminal hides:
invisible characters (zero-width, bidi controls, the Unicode tag characters that can carry a
whole sentence the reviewer never sees) show as <U+XXXX>, and the lock stores them as \\u
escapes, so they also show in its diff.

Pinning protects what the model reads, not what a server does: a server that keeps its
definitions and changes its behaviour still passes. That part is down to the server.
"""

import hashlib
import json
import logging
import re
import unicodedata
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from difflib import unified_diff
from pathlib import Path
from typing import Any, Literal

from mcp.types import Implementation, Tool

from semantic_agent.settings import get_settings

logger = logging.getLogger(__name__)

LOCK_VERSION = 1

PINNED_FIELDS = ("title", "description", "inputSchema", "annotations")
"""What reaches the model (title, description and the argument schema with its property
descriptions) or could steer the client (annotations such as readOnlyHint). Results reach the
model as text, so outputSchema isn't pinned, and neither are _meta and icons."""

HOW_TO_APPROVE = "review with `make check-tools`, approve with `make approve-tools`"

Definition = dict[str, Any]


class LockError(ValueError):
    """The lock file can't be read."""


def definition(tool: Tool) -> Definition:
    """The pinned fields of one tool, as JSON values."""
    found: Definition = {}
    if tool.title is not None:
        found["title"] = tool.title
    if tool.description is not None:
        found["description"] = tool.description
    found["inputSchema"] = json.loads(json.dumps(tool.input_schema))
    if tool.annotations is not None:
        found["annotations"] = tool.annotations.model_dump(
            mode="json", by_alias=True, exclude_none=True
        )
    return found


@dataclass(frozen=True)
class Snapshot:
    """One server's tool definitions and instructions, as served or as approved."""

    tools: dict[str, Definition]
    instructions: str | None = None
    server: dict[str, str] | None = None
    """The server's name and version, kept for the reviewer; never compared."""
    duplicates: tuple[str, ...] = ()
    """Tool names served more than once. Never approved: which definition would the model get?"""

    @classmethod
    def of(
        cls, tools: Sequence[Tool], instructions: str | None, info: Implementation | None = None
    ) -> "Snapshot":
        counts = Counter(tool.name for tool in tools)
        return cls(
            tools={tool.name: definition(tool) for tool in tools},
            instructions=instructions,
            server={"name": info.name, "version": info.version} if info else None,
            duplicates=tuple(sorted(name for name, count in counts.items() if count > 1)),
        )

    def to_lock(self) -> dict[str, Any]:
        entry: dict[str, Any] = {"server": self.server} if self.server else {}
        entry["instructions"] = self.instructions
        entry["tools"] = {
            name: {key: _sorted(found[key]) for key in PINNED_FIELDS if key in found}
            for name, found in sorted(self.tools.items())
        }
        return entry

    @classmethod
    def from_lock(cls, server: str, entry: object) -> "Snapshot":
        where = f"servers.{server}"
        if not isinstance(entry, dict) or not isinstance(entry.get("tools"), dict):
            raise LockError(f"{where} needs a tools object")
        for name, found in entry["tools"].items():
            if not isinstance(found, dict):
                raise LockError(f"{where}.tools.{name} must be an object")
            if unknown := sorted(set(found) - set(PINNED_FIELDS)):
                raise LockError(f"{where}.tools.{name} has unknown fields: {', '.join(unknown)}")
        instructions = entry.get("instructions")
        if instructions is not None and not isinstance(instructions, str):
            raise LockError(f"{where}.instructions must be text or null")
        info = entry.get("server")
        return cls(entry["tools"], instructions, info if isinstance(info, dict) else None)


@dataclass(frozen=True)
class Drift:
    """How what a server serves differs from what was approved for it."""

    server: str
    served: Snapshot
    approved: Snapshot | None
    """None when nothing is approved for this server yet."""

    @property
    def approved_tools(self) -> dict[str, Definition]:
        return self.approved.tools if self.approved else {}

    @property
    def new(self) -> list[str]:
        return [name for name in self.served.tools if name not in self.approved_tools]

    @property
    def changed(self) -> list[str]:
        pinned = self.approved_tools
        return [
            name
            for name, found in self.served.tools.items()
            if name in pinned and found != pinned[name]
        ]

    @property
    def removed(self) -> list[str]:
        return [name for name in self.approved_tools if name not in self.served.tools]

    @property
    def instructions_changed(self) -> bool:
        return self.served.instructions != (self.approved.instructions if self.approved else None)

    @property
    def held(self) -> set[str]:
        """The tools enforce leaves out."""
        return {*self.new, *self.changed, *self.served.duplicates}

    @property
    def holds_instructions(self) -> bool:
        """Whether enforce leaves the served instructions out (removed ones need nothing)."""
        return self.instructions_changed and self.served.instructions is not None

    def __bool__(self) -> bool:
        return bool(self.held or self.removed or self.instructions_changed)

    def summary(self) -> str:
        if self.approved is None:
            return "nothing approved for it yet"
        groups = (
            ("changed", self.changed),
            ("new", self.new),
            ("served twice", self.served.duplicates),
            ("removed", self.removed),
        )
        parts = [f"{label} {_names(names)}" for label, names in groups if names]
        if self.instructions_changed:
            before, after = self.approved.instructions, self.served.instructions
            change = "removed" if after is None else "new" if before is None else "changed"
            parts.append(f"instructions {change}")
        return "; ".join(parts)


# --- enforcement -------------------------------------------------------------------------------

_reported: set[str] = set()


def allowed(
    server: str, tools: list[Tool], instructions: str | None
) -> tuple[list[Tool], str | None]:
    """The tools and instructions from one server that may reach the model."""
    settings = get_settings()
    mode = settings.mcp_tool_pinning
    if mode == "off":
        return tools, instructions
    path = settings.mcp_tools_lock
    try:
        approved = read_lock(path).get(server)
    except LockError as exc:
        if _first_time(f"{server}|{exc}"):
            action = "Leaving out its tools and instructions" if mode == "enforce" else "Using them"
            logger.error("Can't check MCP server %r: %s. %s.", server, exc, action)
        return ([], None) if mode == "enforce" else (tools, instructions)
    drift = Drift(server, Snapshot.of(tools, instructions), approved)
    if not drift:
        return tools, instructions
    _report(drift, path, mode)
    if mode == "warn":
        return tools, instructions
    kept = [tool for tool in tools if tool.name not in drift.held]
    return kept, None if drift.holds_instructions else instructions


def clear_reports() -> None:
    """Log each difference again, e.g. between tests."""
    _reported.clear()


def _report(drift: Drift, path: Path, mode: Literal["enforce", "warn"]) -> None:
    approved = drift.approved.to_lock() if drift.approved else None
    if not _first_time(json.dumps([drift.server, drift.served.to_lock(), approved])):
        return
    where = path if path.exists() else f"{path} (no such file: {path.resolve()})"
    held = sorted(drift.held)
    parts = [f"{'tools' if len(held) > 1 else 'tool'} {_names(held)}"] if held else []
    if drift.holds_instructions:
        parts.append("the server's instructions")
    left_out = " and ".join(parts)
    if mode == "warn":
        action = "Using them anyway (MCP_TOOL_PINNING=warn)."
    elif left_out:
        action = f"Left out until approved: {left_out}; {HOW_TO_APPROVE}."
    else:
        action = "Nothing is left out; `make approve-tools` updates the lock."
    logger.warning(
        "MCP server %r doesn't match %s: %s. %s", drift.server, where, drift.summary(), action
    )


def _first_time(key: str) -> bool:
    digest = hashlib.sha256(key.encode("utf-8", "surrogatepass")).hexdigest()
    if digest in _reported:
        return False
    _reported.add(digest)
    return True


# --- the lock file -----------------------------------------------------------------------------


def read_lock(path: Path) -> dict[str, Snapshot]:
    """Approved snapshots by server name. A missing file approves nothing."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise LockError(f"{path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("version") != LOCK_VERSION:
        raise LockError(f'{path}: expected a JSON object with "version": {LOCK_VERSION}')
    servers = data.get("servers", {})
    if not isinstance(servers, dict):
        raise LockError(f"{path}: servers must be an object")
    try:
        return {name: Snapshot.from_lock(name, entry) for name, entry in servers.items()}
    except LockError as exc:
        raise LockError(f"{path}: {exc}") from None


def write_lock(path: Path, approved: dict[str, Snapshot]) -> None:
    """Write the lock, with invisible characters as \\u escapes so they show in diffs."""
    servers = {name: approved[name].to_lock() for name in sorted(approved)}
    text = json.dumps({"version": LOCK_VERSION, "servers": servers}, indent=2, ensure_ascii=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(_escape_hidden(text) + "\n", encoding="utf-8")
    temporary.replace(path)


def _sorted(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _sorted(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [_sorted(item) for item in value]
    return value


def _escape_hidden(json_text: str) -> str:
    """JSON text with each invisible character as a \\u escape (a surrogate pair above U+FFFF)."""

    def escape(char: str) -> str:
        code = ord(char)
        if code <= 0xFFFF:
            return f"\\u{code:04x}"
        code -= 0x10000
        return f"\\u{0xD800 | (code >> 10):04x}\\u{0xDC00 | (code & 0x3FF):04x}"

    return "".join(escape(char) if _hidden(char) else char for char in json_text)


# --- the review --------------------------------------------------------------------------------

_INSTRUCTION_LIKE = re.compile(
    r"\b(?:ignore|disregard|forget)\b[^.\n]{0,30}\b(?:previous|prior|above|earlier|other)\b"
    r"[^.\n]{0,20}\b(?:instructions?|rules?|prompts?)\b"
    r"|\byou are now\b|\bsystem prompt\b"
    r"|<\s*/?\s*(?:system|important|instructions?)\s*>|\[/?INST\]|<\|im_(?:start|end)\|>"
    r"|\b(?:do not|don't|never)\s+(?:tell|mention|inform|reveal|show)\b[^.\n]{0,40}\buser\b"
    r"|~/\.ssh|\bid_rsa\b|\.aws/credentials",
    re.IGNORECASE,
)
_PLAIN_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_TAG_RUN = re.compile("[\U000e0020-\U000e007e]+")


def visible(text: str) -> str:
    """The text with each invisible character spelled out as <U+XXXX>."""
    return "".join(f"<U+{ord(char):04X}>" if _hidden(char) else char for char in text)


def review(drift: Drift) -> str:
    """What differs, for a person to read before approving it."""
    info = drift.served.server
    served_by = f" ({info.get('name')} {info.get('version')})" if info else ""
    lines = [f"{drift.server}{served_by}: {drift.summary()}"]
    served, pinned = drift.served.tools, drift.approved_tools
    for name in drift.changed:
        lines.append(f"  changed {visible(name)}:")
        lines += _indent(_diff(pinned[name], served[name]))
    for name in drift.new:
        lines.append(f"  new {visible(name)}:")
        lines += _indent([f"+ {line}" for line in _render(served[name])])
    for name in drift.served.duplicates:
        lines.append(f"  served twice {visible(name)}: never approved, each needs its own name")
    lines += [f"  removed {visible(name)}" for name in drift.removed]
    if drift.instructions_changed:
        before = drift.approved.instructions if drift.approved else None
        after = drift.served.instructions
        lines.append("  instructions:")
        if before is None or after is None:
            sign, text = ("+", after) if before is None else ("-", before)
            lines += _indent([f"{sign} {visible(line)}" for line in _prose(text or "")])
        else:
            old, new = ([visible(line) for line in _prose(side)] for side in (before, after))
            lines += _indent(_diff_lines(old, new))
    if found := concerns(drift):
        lines.append("  look twice:")
        lines += [f"    ! {concern}" for concern in found]
    return "\n".join(lines)


def concerns(drift: Drift) -> list[str]:
    """What a reviewer should look at twice in the definitions about to be approved."""
    found: list[str] = []
    for name in [*drift.new, *drift.changed]:
        if not _PLAIN_NAME.fullmatch(name):
            found.append(f"{visible(name)}: name has characters other than A-Z a-z 0-9 _ . -")
        text = "\n".join(_strings(drift.served.tools[name]))
        found += [f"{visible(name)}: {concern}" for concern in _text_concerns(text)]
    if drift.holds_instructions:
        text = drift.served.instructions or ""
        found += [f"instructions: {concern}" for concern in _text_concerns(text)]
    return found


def _text_concerns(text: str) -> list[str]:
    found = []
    hidden = [char for char in text if _hidden(char)]
    if hidden:
        kinds = sorted({f"U+{ord(char):04X}" for char in hidden})
        listed = ", ".join(kinds[:6]) + (", ..." if len(kinds) > 6 else "")
        plural = "s" if len(hidden) > 1 else ""
        found.append(f"{len(hidden)} invisible character{plural} ({listed})")
    found += [
        f'hidden text in Unicode tag characters: "{_untag(run)}"' for run in _TAG_RUN.findall(text)
    ]
    readable = _TAG_RUN.sub(lambda run: f" {_untag(run.group(0))} ", text)
    found += [
        f'reads like an instruction to the model: "{visible(match.group(0))}"'
        for match in _INSTRUCTION_LIKE.finditer(readable)
    ]
    return found


def _untag(run: str) -> str:
    """Unicode tag characters (U+E0020 to U+E007E) mirror printable ASCII one for one."""
    return "".join(chr(ord(char) - 0xE0000) for char in run)


def _hidden(char: str) -> bool:
    """Characters a terminal, a log or a diff doesn't show as themselves."""
    if char in "\n\t":
        return False
    code = ord(char)
    return (
        unicodedata.category(char) in {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}
        or 0xFE00 <= code <= 0xFE0F  # variation selectors, which can encode hidden bytes
        or 0xE0100 <= code <= 0xE01EF
        or code in {0x115F, 0x1160, 0x3164, 0xFFA0}  # Hangul fillers, letters that draw nothing
    )


def _render(found: Definition) -> list[str]:
    """A definition as lines to read and diff: prose a sentence per line, schemas as JSON."""
    lines: list[str] = []
    for key in PINNED_FIELDS:
        if key not in found:
            continue
        value = found[key]
        if isinstance(value, str):
            body = _prose(value)
        else:
            body = json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False).split("\n")
        lines += [f"{key}:", *(f"  {line}" for line in body)]
    return [visible(line) for line in lines]


def _diff(before: Definition, after: Definition) -> list[str]:
    old, new = _render(before), _render(after)
    if old == new:  # only spacing differs, which _render evens out
        old, new = ([visible(json.dumps(side, sort_keys=True))] for side in (before, after))
    return _diff_lines(old, new)


def _diff_lines(old: list[str], new: list[str]) -> list[str]:
    return list(unified_diff(old, new, lineterm="", n=2))[2:]  # skip the ---/+++ header


def _prose(text: str) -> list[str]:
    """Text a sentence per line, so a diff points at the sentence that changed."""
    return [part for line in text.split("\n") for part in re.split(r"(?<=[.!?]) +", line)]


def _strings(value: Any) -> Iterator[str]:
    """Every key and string in a JSON value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _names(names: Sequence[str]) -> str:
    return ", ".join(visible(name) for name in names)


def _indent(lines: list[str], prefix: str = "    ") -> list[str]:
    return [f"{prefix}{line}" for line in lines]
