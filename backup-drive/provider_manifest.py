"""Pure, stdlib-only schema for personal-ops provider manifests.

This module is intentionally inert: no I/O, no network, no environment reads,
no imports from other project modules. It defines the versioned descriptor
shape that future provider fronts plug into (jobs, freelance, digital assets,
one-off services, finance, commerce, infra).

Validation is fail-closed: malformed or unknown data raises ``ValueError``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

__all__ = [
    "SCHEMA",
    "KINDS",
    "FRONTS",
    "MODES",
    "CAPABILITY_NAMES",
    "ARTIFACT_TYPES",
    "NOTIFICATION_TAGS",
    "ID_RE",
    "MAX_ID_LEN",
    "MAX_COLLECTION_ITEMS",
    "MAX_STRING_LEN",
    "ManifestError",
    "ToolSpec",
    "NotificationTag",
    "Capability",
    "ProviderDescriptor",
]

SCHEMA = "personal_ops.provider/v1"

KINDS = frozenset(
    {"channel", "monitor", "asset_factory", "service", "finance", "commerce"}
)
FRONTS = frozenset(
    {"jobs", "freelance", "digital_assets", "one_off_service", "finance", "commerce", "infra"}
)
MODES = frozenset({"read", "assist", "execute"})
CAPABILITY_NAMES = frozenset(
    {
        "discover",
        "detail",
        "prepare",
        "submit",
        "execute",
        "monitor",
        "notify_events",
        "draft_message",
        "publish",
        "publish_page",
        "configure_funnel",
        "launch_campaign",
        "set_budget",
        "research_offer",
        "draft_offer",
        "draft_page",
        "draft_copy",
        "collect_metrics",
    }
)
ARTIFACT_TYPES = frozenset(
    {
        "bundle",
        "template",
        "script",
        "prompt_pack",
        "micro_app",
        "landing_page",
        "copy_block",
        "funnel_spec",
        "campaign_spec",
        "document",
        "other",
    }
)
NOTIFICATION_TAGS = frozenset({"OBS", "MON", "JOB", "FL", "APP", "MSG", "ACTION", "SYS"})

ID_RE = re.compile(r"^[a-z][a-z0-9_-]*$")
MAX_ID_LEN = 64
MAX_COLLECTION_ITEMS = 64
MAX_STRING_LEN = 128
_MAX_SEMVERISH_LEN = 64
_SEMVERISH_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]*$")


class ManifestError(ValueError):
    """Raised when a provider manifest is invalid."""


def _expect_mapping(value: Any, *, ctx: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ManifestError(f"{ctx} must be an object")
    return value


def _reject_unknown(data: Mapping[str, Any], allowed: Sequence[str], *, ctx: str) -> None:
    unknown = set(data.keys()) - set(allowed)
    if unknown:
        names = ", ".join(sorted(str(k) for k in unknown))
        raise ManifestError(f"{ctx} has unknown keys: {names}")


def _text(
    value: Any,
    *,
    ctx: str,
    required: bool = True,
    max_len: int = MAX_STRING_LEN,
) -> str:
    if value is None:
        if required:
            raise ManifestError(f"{ctx} is required")
        return ""
    if not isinstance(value, str):
        raise ManifestError(f"{ctx} must be a string")
    text = value.strip()
    if required and not text:
        raise ManifestError(f"{ctx} must not be empty")
    if len(text) > max_len:
        raise ManifestError(f"{ctx} exceeds max length {max_len}")
    return text


def _bool(value: Any, *, ctx: str) -> bool:
    if not isinstance(value, bool):
        raise ManifestError(f"{ctx} must be a boolean")
    return value


def _slug(value: Any, *, ctx: str) -> str:
    text = _text(value, ctx=ctx, max_len=MAX_ID_LEN)
    if not ID_RE.fullmatch(text):
        raise ManifestError(
            f"{ctx} must match ^[a-z][a-z0-9_-]*$ and be <= {MAX_ID_LEN} chars"
        )
    return text


def _semverish(value: Any, *, ctx: str) -> str:
    text = _text(value, ctx=ctx, max_len=_MAX_SEMVERISH_LEN)
    if not _SEMVERISH_RE.fullmatch(text):
        raise ManifestError(f"{ctx} must be a non-empty semver-ish string")
    return text


def _enum(value: Any, *, ctx: str, allowed: frozenset[str]) -> str:
    text = _text(value, ctx=ctx)
    if text not in allowed:
        opts = ", ".join(sorted(allowed))
        raise ManifestError(f"{ctx} must be one of: {opts}")
    return text


def _tuple_of_str(
    value: Any,
    *,
    ctx: str,
    allow_empty: bool = True,
    item_max_len: int = MAX_STRING_LEN,
    unique: bool = False,
    allowed_values: Optional[frozenset[str]] = None,
) -> tuple[str, ...]:
    if value is None:
        value = ()
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ManifestError(f"{ctx} must be a list")
    if len(value) > MAX_COLLECTION_ITEMS:
        raise ManifestError(f"{ctx} exceeds max items {MAX_COLLECTION_ITEMS}")
    items: list[str] = []
    seen: set[str] = set()
    for index, raw in enumerate(value):
        item = _text(raw, ctx=f"{ctx}[{index}]", max_len=item_max_len)
        if allowed_values is not None and item not in allowed_values:
            opts = ", ".join(sorted(allowed_values))
            raise ManifestError(f"{ctx}[{index}] must be one of: {opts}")
        if unique:
            if item in seen:
                raise ManifestError(f"{ctx} contains duplicate value {item!r}")
            seen.add(item)
        items.append(item)
    if not allow_empty and not items:
        raise ManifestError(f"{ctx} must not be empty")
    return tuple(items)


def _tuple_of_models(
    value: Any,
    *,
    ctx: str,
    model: type,
    allow_empty: bool = True,
) -> tuple[Any, ...]:
    if value is None:
        value = ()
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ManifestError(f"{ctx} must be a list")
    if len(value) > MAX_COLLECTION_ITEMS:
        raise ManifestError(f"{ctx} exceeds max items {MAX_COLLECTION_ITEMS}")
    items = []
    for index, raw in enumerate(value):
        if isinstance(raw, model):
            items.append(raw)
            continue
        if not isinstance(raw, Mapping):
            raise ManifestError(f"{ctx}[{index}] must be an object")
        items.append(model.from_dict(raw))  # type: ignore[attr-defined]
    if not allow_empty and not items:
        raise ManifestError(f"{ctx} must not be empty")
    return tuple(items)


@dataclass(frozen=True)
class ToolSpec:
    """A tool exposed by a provider, used as the single source for agent schemas."""

    name: str
    mutating: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", _slug(self.name, ctx="tool.name"))
        object.__setattr__(self, "mutating", _bool(self.mutating, ctx="tool.mutating"))

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "mutating": self.mutating}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ToolSpec":
        mapping = _expect_mapping(data, ctx="tool")
        _reject_unknown(mapping, ("name", "mutating"), ctx="tool")
        return cls(
            name=mapping["name"],
            mutating=mapping.get("mutating", False),
        )


@dataclass(frozen=True)
class NotificationTag:
    """Notification routing tag for a provider."""

    tag: str
    provider_tag: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "tag", _enum(self.tag, ctx="notification_tag.tag", allowed=NOTIFICATION_TAGS))
        object.__setattr__(
            self,
            "provider_tag",
            _slug(self.provider_tag, ctx="notification_tag.provider_tag"),
        )

    def to_dict(self) -> dict[str, str]:
        return {"tag": self.tag, "provider_tag": self.provider_tag}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "NotificationTag":
        mapping = _expect_mapping(data, ctx="notification_tag")
        _reject_unknown(mapping, ("tag", "provider_tag"), ctx="notification_tag")
        return cls(tag=mapping["tag"], provider_tag=mapping["provider_tag"])


@dataclass(frozen=True)
class Capability:
    """A declared provider capability.

    Safety rule (fail-closed): an ``execute`` mode capability must declare
    ``requires_human_confirm=True``.
    """

    name: str
    mode: str
    requires_browser: bool = False
    requires_llm: bool = False
    requires_human_confirm: bool = False
    idempotent: bool = False
    rate_limit_class: Optional[str] = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "name", _enum(self.name, ctx="capability.name", allowed=CAPABILITY_NAMES)
        )
        object.__setattr__(self, "mode", _enum(self.mode, ctx="capability.mode", allowed=MODES))
        object.__setattr__(
            self,
            "requires_browser",
            _bool(self.requires_browser, ctx="capability.requires_browser"),
        )
        object.__setattr__(
            self, "requires_llm", _bool(self.requires_llm, ctx="capability.requires_llm")
        )
        object.__setattr__(
            self,
            "requires_human_confirm",
            _bool(self.requires_human_confirm, ctx="capability.requires_human_confirm"),
        )
        object.__setattr__(
            self, "idempotent", _bool(self.idempotent, ctx="capability.idempotent")
        )
        if self.rate_limit_class is None:
            normalized_rl: Optional[str] = None
        else:
            normalized_rl = _slug(self.rate_limit_class, ctx="capability.rate_limit_class")
        object.__setattr__(self, "rate_limit_class", normalized_rl)
        if self.mode == "execute" and not self.requires_human_confirm:
            raise ManifestError(
                "execute-mode capability requires_human_confirm must be true"
            )

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "name": self.name,
            "mode": self.mode,
            "requires_browser": self.requires_browser,
            "requires_llm": self.requires_llm,
            "requires_human_confirm": self.requires_human_confirm,
            "idempotent": self.idempotent,
        }
        if self.rate_limit_class is not None:
            data["rate_limit_class"] = self.rate_limit_class
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Capability":
        mapping = _expect_mapping(data, ctx="capability")
        _reject_unknown(
            mapping,
            (
                "name",
                "mode",
                "requires_browser",
                "requires_llm",
                "requires_human_confirm",
                "idempotent",
                "rate_limit_class",
            ),
            ctx="capability",
        )
        return cls(
            name=mapping["name"],
            mode=mapping["mode"],
            requires_browser=mapping.get("requires_browser", False),
            requires_llm=mapping.get("requires_llm", False),
            requires_human_confirm=mapping.get("requires_human_confirm", False),
            idempotent=mapping.get("idempotent", False),
            rate_limit_class=mapping.get("rate_limit_class"),
        )


@dataclass(frozen=True)
class ProviderDescriptor:
    """Versioned, secret-free manifest describing a provider front."""

    id: str
    version: str
    kind: str
    front: str
    capabilities: tuple[Capability, ...]
    tools: tuple[ToolSpec, ...] = ()
    channels: tuple[str, ...] = ()
    scopes: tuple[str, ...] = ()
    artifact_types: tuple[str, ...] = ()
    notification_tag: Optional[NotificationTag] = None
    stores: tuple[str, ...] = ()
    allowlist_domains: tuple[str, ...] = ()
    requires_auth: bool = True
    healthcheck_kind: Optional[str] = None
    schema: str = SCHEMA

    def __post_init__(self) -> None:
        object.__setattr__(self, "schema", _text(self.schema, ctx="schema"))
        if self.schema != SCHEMA:
            raise ManifestError(f"schema must be {SCHEMA!r}")
        object.__setattr__(self, "id", _slug(self.id, ctx="id"))
        object.__setattr__(self, "version", _semverish(self.version, ctx="version"))
        object.__setattr__(self, "kind", _enum(self.kind, ctx="kind", allowed=KINDS))
        object.__setattr__(self, "front", _enum(self.front, ctx="front", allowed=FRONTS))

        caps = _tuple_of_models(
            self.capabilities, ctx="capabilities", model=Capability, allow_empty=False
        )
        names = [c.name for c in caps]
        if len(names) != len(set(names)):
            raise ManifestError("capabilities contains duplicate capability names")
        object.__setattr__(self, "capabilities", caps)

        tools = _tuple_of_models(self.tools, ctx="tools", model=ToolSpec, allow_empty=True)
        tool_names = [t.name for t in tools]
        if len(tool_names) != len(set(tool_names)):
            raise ManifestError("tools contains duplicate tool names")
        object.__setattr__(self, "tools", tools)

        object.__setattr__(
            self,
            "channels",
            _tuple_of_str(self.channels, ctx="channels", unique=True),
        )
        object.__setattr__(
            self,
            "scopes",
            _tuple_of_str(self.scopes, ctx="scopes", unique=True),
        )
        object.__setattr__(
            self,
            "artifact_types",
            _tuple_of_str(
                self.artifact_types,
                ctx="artifact_types",
                unique=True,
                allowed_values=ARTIFACT_TYPES,
            ),
        )
        if self.notification_tag is None:
            tag = None
        elif isinstance(self.notification_tag, NotificationTag):
            tag = self.notification_tag
        elif isinstance(self.notification_tag, Mapping):
            tag = NotificationTag.from_dict(self.notification_tag)
        else:
            raise ManifestError("notification_tag must be an object or null")
        object.__setattr__(self, "notification_tag", tag)
        object.__setattr__(
            self,
            "stores",
            _tuple_of_str(self.stores, ctx="stores", unique=True),
        )
        object.__setattr__(
            self,
            "allowlist_domains",
            _tuple_of_str(self.allowlist_domains, ctx="allowlist_domains", unique=True),
        )
        object.__setattr__(self, "requires_auth", _bool(self.requires_auth, ctx="requires_auth"))
        if self.healthcheck_kind is None:
            hc: Optional[str] = None
        else:
            hc = _slug(self.healthcheck_kind, ctx="healthcheck_kind")
        object.__setattr__(self, "healthcheck_kind", hc)

    def has_capability(self, name: str) -> bool:
        return any(cap.name == name for cap in self.capabilities)

    def capabilities_by_mode(self, mode: str) -> tuple[Capability, ...]:
        mode_name = _enum(mode, ctx="mode", allowed=MODES)
        return tuple(cap for cap in self.capabilities if cap.mode == mode_name)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "id": self.id,
            "version": self.version,
            "kind": self.kind,
            "front": self.front,
            "capabilities": [cap.to_dict() for cap in self.capabilities],
            "tools": [tool.to_dict() for tool in self.tools],
            "channels": list(self.channels),
            "scopes": list(self.scopes),
            "artifact_types": list(self.artifact_types),
            "notification_tag": (
                self.notification_tag.to_dict() if self.notification_tag is not None else None
            ),
            "stores": list(self.stores),
            "allowlist_domains": list(self.allowlist_domains),
            "requires_auth": self.requires_auth,
            "healthcheck_kind": self.healthcheck_kind,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ProviderDescriptor":
        mapping = _expect_mapping(data, ctx="provider")
        _reject_unknown(
            mapping,
            (
                "schema",
                "id",
                "version",
                "kind",
                "front",
                "capabilities",
                "tools",
                "channels",
                "scopes",
                "artifact_types",
                "notification_tag",
                "stores",
                "allowlist_domains",
                "requires_auth",
                "healthcheck_kind",
            ),
            ctx="provider",
        )
        notification_tag = mapping.get("notification_tag")
        parsed_tag: Optional[NotificationTag]
        if notification_tag is None:
            parsed_tag = None
        elif isinstance(notification_tag, Mapping):
            parsed_tag = NotificationTag.from_dict(notification_tag)
        else:
            raise ManifestError("notification_tag must be an object or null")
        return cls(
            schema=mapping.get("schema", SCHEMA),
            id=mapping["id"],
            version=mapping["version"],
            kind=mapping["kind"],
            front=mapping["front"],
            capabilities=_tuple_of_models(
                mapping.get("capabilities"),
                ctx="capabilities",
                model=Capability,
                allow_empty=False,
            ),
            tools=_tuple_of_models(mapping.get("tools"), ctx="tools", model=ToolSpec),
            channels=_tuple_of_str(mapping.get("channels"), ctx="channels", unique=True),
            scopes=_tuple_of_str(mapping.get("scopes"), ctx="scopes", unique=True),
            artifact_types=_tuple_of_str(
                mapping.get("artifact_types"),
                ctx="artifact_types",
                unique=True,
                allowed_values=ARTIFACT_TYPES,
            ),
            notification_tag=parsed_tag,
            stores=_tuple_of_str(mapping.get("stores"), ctx="stores", unique=True),
            allowlist_domains=_tuple_of_str(
                mapping.get("allowlist_domains"), ctx="allowlist_domains", unique=True
            ),
            requires_auth=mapping.get("requires_auth", True),
            healthcheck_kind=mapping.get("healthcheck_kind"),
        )
