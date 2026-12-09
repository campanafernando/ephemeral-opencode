from __future__ import annotations

import pytest

from provider_manifest import (
    ARTIFACT_TYPES,
    CAPABILITY_NAMES,
    FRONTS,
    KINDS,
    MODES,
    NOTIFICATION_TAGS,
    SCHEMA,
    Capability,
    ManifestError,
    NotificationTag,
    ProviderDescriptor,
    ToolSpec,
)


def linkedin_jobs_manifest() -> dict:
    return {
        "schema": SCHEMA,
        "id": "linkedin_jobs",
        "version": "1.0.0",
        "kind": "channel",
        "front": "jobs",
        "capabilities": [
            {"name": "discover", "mode": "read", "requires_browser": True},
            {
                "name": "prepare",
                "mode": "assist",
                "requires_browser": True,
                "requires_human_confirm": True,
                "idempotent": True,
            },
            {
                "name": "submit",
                "mode": "execute",
                "requires_browser": True,
                "requires_human_confirm": True,
                "idempotent": True,
                "rate_limit_class": "linkedin_submit",
            },
        ],
        "tools": [
            {"name": "linkedin_search", "mutating": False},
            {"name": "linkedin_prepare", "mutating": True},
            {"name": "linkedin_submit", "mutating": True},
        ],
        "channels": ["telegram"],
        "scopes": ["jobs:search", "jobs:apply"],
        "artifact_types": ["document"],
        "notification_tag": {"tag": "JOB", "provider_tag": "linkedin"},
        "stores": ["opportunities", "applications", "artifacts"],
        "allowlist_domains": ["linkedin.com", "www.linkedin.com"],
        "requires_auth": True,
        "healthcheck_kind": "browser_session",
    }


def freelancer_projects_manifest() -> dict:
    return {
        "schema": SCHEMA,
        "id": "freelancer_projects",
        "version": "0.1.0",
        "kind": "monitor",
        "front": "freelance",
        "capabilities": [
            {"name": "discover", "mode": "read"},
            {"name": "monitor", "mode": "read"},
            {
                "name": "draft_message",
                "mode": "assist",
                "requires_llm": True,
                "requires_human_confirm": True,
            },
            {"name": "notify_events", "mode": "read"},
        ],
        "tools": [
            {"name": "freelancer_scan", "mutating": False},
            {"name": "freelancer_draft", "mutating": False},
        ],
        "channels": ["telegram"],
        "scopes": ["freelance:read", "freelance:draft"],
        "artifact_types": ["copy_block"],
        "notification_tag": {"tag": "FL", "provider_tag": "freelancer"},
        "stores": ["opportunities", "bids"],
        "allowlist_domains": ["freelancer.com", "www.freelancer.com"],
        "requires_auth": False,
        "healthcheck_kind": "http",
    }


def gumroad_asset_factory_manifest() -> dict:
    return {
        "schema": SCHEMA,
        "id": "gumroad_catalog",
        "version": "0.1.0",
        "kind": "asset_factory",
        "front": "digital_assets",
        "capabilities": [
            {"name": "discover", "mode": "read"},
            {
                "name": "publish",
                "mode": "execute",
                "requires_human_confirm": True,
                "idempotent": True,
            },
            {"name": "collect_metrics", "mode": "read"},
            {"name": "research_offer", "mode": "read"},
            {"name": "draft_offer", "mode": "assist", "requires_llm": True},
            {"name": "draft_page", "mode": "assist", "requires_llm": True},
            {"name": "draft_copy", "mode": "assist", "requires_llm": True},
            {
                "name": "publish_page",
                "mode": "execute",
                "requires_human_confirm": True,
                "idempotent": True,
            },
            {
                "name": "configure_funnel",
                "mode": "execute",
                "requires_human_confirm": True,
                "idempotent": True,
            },
            {
                "name": "launch_campaign",
                "mode": "execute",
                "requires_human_confirm": True,
                "idempotent": True,
            },
            {
                "name": "set_budget",
                "mode": "execute",
                "requires_human_confirm": True,
                "idempotent": True,
            },
        ],
        "tools": [
            {"name": "gumroad_list_products", "mutating": False},
            {"name": "gumroad_publish_product", "mutating": True},
        ],
        "channels": ["telegram"],
        "scopes": ["catalog:read", "catalog:publish", "ads:budget"],
        "artifact_types": [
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
        ],
        "notification_tag": {"tag": "MON", "provider_tag": "gumroad"},
        "stores": ["artifacts", "listings", "ledger"],
        "allowlist_domains": ["gumroad.com", "api.gumroad.com"],
        "requires_auth": True,
        "healthcheck_kind": "api",
    }


@pytest.mark.parametrize(
    "payload",
    [
        linkedin_jobs_manifest(),
        freelancer_projects_manifest(),
        gumroad_asset_factory_manifest(),
    ],
)
def test_valid_manifest_round_trip(payload):
    manifest = ProviderDescriptor.from_dict(payload)
    assert manifest.schema == SCHEMA
    round_tripped = manifest.to_dict()
    # round-trip is stable (canonical form)
    assert ProviderDescriptor.from_dict(round_tripped).to_dict() == round_tripped
    assert ProviderDescriptor.from_dict(round_tripped) == manifest
    # abbreviated input (omitted optional bools) is accepted and normalizes
    abbreviated = ProviderDescriptor.from_dict(payload)
    assert abbreviated == manifest


def test_vocabularies_match_synthesis_contract():
    assert KINDS == {"channel", "monitor", "asset_factory", "service", "finance", "commerce"}
    assert FRONTS == {
        "jobs",
        "freelance",
        "digital_assets",
        "one_off_service",
        "finance",
        "commerce",
        "infra",
    }
    assert MODES == {"read", "assist", "execute"}
    assert {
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
    }.issubset(CAPABILITY_NAMES)
    assert "micro_app" in ARTIFACT_TYPES
    assert NOTIFICATION_TAGS == {"OBS", "MON", "JOB", "FL", "APP", "MSG", "ACTION", "SYS"}


def test_capability_helpers():
    manifest = ProviderDescriptor.from_dict(linkedin_jobs_manifest())
    assert manifest.has_capability("submit") is True
    assert manifest.has_capability("monitor") is False
    assert [c.name for c in manifest.capabilities_by_mode("execute")] == ["submit"]
    assert [c.name for c in manifest.capabilities_by_mode("read")] == ["discover"]
    with pytest.raises(ManifestError, match="mode must be one of"):
        manifest.capabilities_by_mode("write")


def test_toolspec_is_typed_and_validated():
    tool = ToolSpec.from_dict({"name": "x_tool", "mutating": True})
    assert tool.to_dict() == {"name": "x_tool", "mutating": True}
    with pytest.raises(ManifestError, match="tool.name"):
        ToolSpec(name="Bad-Name")
    with pytest.raises(ManifestError, match="tool has unknown keys"):
        ToolSpec.from_dict({"name": "ok", "danger": True})


def test_notification_tag_validation():
    assert NotificationTag.from_dict({"tag": "JOB", "provider_tag": "linkedin"}).to_dict() == {
        "tag": "JOB",
        "provider_tag": "linkedin",
    }
    with pytest.raises(ManifestError, match="notification_tag.tag"):
        NotificationTag.from_dict({"tag": "BAD", "provider_tag": "x"})
    with pytest.raises(ManifestError, match="notification_tag has unknown keys"):
        NotificationTag.from_dict({"tag": "JOB", "provider_tag": "linkedin", "x": 1})


@pytest.mark.parametrize(
    "field,value,message",
    [
        ("kind", "bot", "kind must be one of"),
        ("front", "shopping", "front must be one of"),
        ("id", "1bad", "id must match"),
        ("id", "a" * 65, "exceeds max length"),
        ("version", "", "version must not be empty"),
        ("version", "1.0 beta", "semver-ish"),
        ("schema", "personal_ops.provider/v2", "schema must be"),
    ],
)
def test_invalid_top_level_fields(field, value, message):
    payload = linkedin_jobs_manifest()
    payload[field] = value
    with pytest.raises(ManifestError, match=message):
        ProviderDescriptor.from_dict(payload)


def test_invalid_mode_and_capability_name():
    bad_mode = linkedin_jobs_manifest()
    bad_mode["capabilities"][0]["mode"] = "write"
    with pytest.raises(ManifestError, match="capability.mode must be one of"):
        ProviderDescriptor.from_dict(bad_mode)

    bad_name = linkedin_jobs_manifest()
    bad_name["capabilities"][0]["name"] = "delete_everything"
    with pytest.raises(ManifestError, match="capability.name must be one of"):
        ProviderDescriptor.from_dict(bad_name)


def test_execute_without_human_confirm_is_rejected():
    payload = linkedin_jobs_manifest()
    payload["capabilities"][2]["requires_human_confirm"] = False
    with pytest.raises(ManifestError, match="requires_human_confirm must be true"):
        ProviderDescriptor.from_dict(payload)

    with pytest.raises(ManifestError, match="requires_human_confirm must be true"):
        Capability(name="submit", mode="execute", requires_human_confirm=False)


def test_duplicate_capability_rejected():
    payload = linkedin_jobs_manifest()
    payload["capabilities"].append(
        {"name": "discover", "mode": "read", "requires_browser": False}
    )
    with pytest.raises(ManifestError, match="duplicate capability names"):
        ProviderDescriptor.from_dict(payload)


def test_duplicate_tool_names_rejected():
    payload = linkedin_jobs_manifest()
    payload["tools"].append({"name": "linkedin_search", "mutating": False})
    with pytest.raises(ManifestError, match="duplicate tool names"):
        ProviderDescriptor.from_dict(payload)


def test_unknown_from_dict_key_rejected():
    payload = linkedin_jobs_manifest()
    payload["surprise"] = True
    with pytest.raises(ManifestError, match="unknown keys: surprise"):
        ProviderDescriptor.from_dict(payload)

    cap = linkedin_jobs_manifest()
    cap["capabilities"][0]["oops"] = 1
    with pytest.raises(ManifestError, match="capability has unknown keys"):
        ProviderDescriptor.from_dict(cap)


def test_bad_slug_and_length_limits():
    payload = linkedin_jobs_manifest()
    payload["id"] = "bad slug"
    with pytest.raises(ManifestError, match="id must match"):
        ProviderDescriptor.from_dict(payload)

    payload = linkedin_jobs_manifest()
    payload["tools"] = [{"name": "ok", "mutating": False}] * 65
    with pytest.raises(ManifestError, match="tools exceeds max items"):
        ProviderDescriptor.from_dict(payload)


def test_invalid_artifact_type_rejected():
    payload = gumroad_asset_factory_manifest()
    payload["artifact_types"] = ["bundle", "unknown_thing"]
    with pytest.raises(ManifestError, match="artifact_types\\[1\\] must be one of"):
        ProviderDescriptor.from_dict(payload)


def test_requires_notification_tag_object_or_null():
    payload = linkedin_jobs_manifest()
    payload["notification_tag"] = "JOB"
    with pytest.raises(ManifestError, match="notification_tag must be an object or null"):
        ProviderDescriptor.from_dict(payload)


def test_empty_capabilities_rejected():
    payload = linkedin_jobs_manifest()
    payload["capabilities"] = []
    with pytest.raises(ManifestError, match="capabilities must not be empty"):
        ProviderDescriptor.from_dict(payload)


def test_constructor_rejects_bad_boolean():
    payload = linkedin_jobs_manifest()
    payload["requires_auth"] = "yes"
    with pytest.raises(ManifestError, match="requires_auth must be a boolean"):
        ProviderDescriptor.from_dict(payload)
