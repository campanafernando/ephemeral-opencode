import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from notifications.envelope import (
    ALLOWED_SEVERITIES,
    ALLOWED_TAGS,
    MAX_LINE_LENGTH,
    MAX_LINES,
    MAX_TITLE_LENGTH,
    SCHEMA,
    NotificationEnvelope,
)


def _base(**overrides):
    payload = {
        "event_id": "evt-1",
        "ts": "2026-12-06T12:00:00Z",
        "front": "jobs",
        "provider_id": "linkedin",
        "tag": "JOB",
        "severity": "info",
        "title": "New match",
        "lines": ("Backend Python - Acme - remote",),
        "provider_tag": "linkedin",
        "correlation_id": "run-1",
    }
    payload.update(overrides)
    return payload


class NotificationEnvelopeTests(unittest.TestCase):
    def test_constructs_valid_envelope_for_each_tag_and_severity(self):
        for tag in sorted(ALLOWED_TAGS):
            for severity in sorted(ALLOWED_SEVERITIES):
                env = NotificationEnvelope(**_base(tag=tag, severity=severity, event_id=f"e-{tag}-{severity}"))
                self.assertEqual(env.schema, SCHEMA)
                self.assertEqual(env.tag, tag)
                self.assertEqual(env.severity, severity)
                self.assertEqual(env.render_subject(), f"[{tag}] New match")

    def test_invalid_tag_rejected(self):
        with self.assertRaisesRegex(ValueError, "tag must be one of"):
            NotificationEnvelope(**_base(tag="BAD"))

    def test_invalid_severity_rejected(self):
        with self.assertRaisesRegex(ValueError, "severity must be one of"):
            NotificationEnvelope(**_base(severity="fatal"))

    def test_empty_title_rejected(self):
        with self.assertRaisesRegex(ValueError, "title must not be empty"):
            NotificationEnvelope(**_base(title="   "))

    def test_oversized_title_rejected(self):
        with self.assertRaisesRegex(ValueError, "title exceeds max length"):
            NotificationEnvelope(**_base(title="x" * (MAX_TITLE_LENGTH + 1)))

    def test_oversized_line_rejected(self):
        with self.assertRaisesRegex(ValueError, r"lines\[0\] exceeds max length"):
            NotificationEnvelope(**_base(lines=("x" * (MAX_LINE_LENGTH + 1),)))

    def test_too_many_lines_rejected(self):
        with self.assertRaisesRegex(ValueError, "lines exceeds max length"):
            NotificationEnvelope(**_base(lines=tuple("line" for _ in range(MAX_LINES + 1))))

    def test_unknown_from_dict_key_rejected(self):
        payload = _base()
        payload["unexpected"] = "boom"
        with self.assertRaisesRegex(ValueError, "unknown envelope fields"):
            NotificationEnvelope.from_dict(payload)

    def test_missing_required_from_dict_key_rejected(self):
        payload = _base()
        del payload["event_id"]
        with self.assertRaisesRegex(ValueError, "missing envelope fields"):
            NotificationEnvelope.from_dict(payload)

    def test_dedupe_key_derived_deterministically(self):
        first = NotificationEnvelope(**_base(dedupe_key=None))
        second = NotificationEnvelope(**_base(dedupe_key=None))
        self.assertEqual(first.dedupe_key, second.dedupe_key)
        self.assertEqual(first.dedupe_key, "jobs:linkedin:JOB:evt-1")

    def test_dedupe_key_distinct_per_event_when_omitted(self):
        first = NotificationEnvelope(**_base(event_id="evt-1", dedupe_key=None))
        second = NotificationEnvelope(**_base(event_id="evt-2", dedupe_key=None))
        self.assertNotEqual(first.dedupe_key, second.dedupe_key)

    def test_explicit_dedupe_key_preserved(self):
        env = NotificationEnvelope(**_base(dedupe_key="custom-key"))
        self.assertEqual(env.dedupe_key, "custom-key")

    def test_to_dict_from_dict_round_trip(self):
        env = NotificationEnvelope(**_base(action_required=True, budget_bucket="jobs:daily", cooldown_key="jobs:cooldown"))
        restored = NotificationEnvelope.from_dict(env.to_dict())
        self.assertEqual(restored, env)
        self.assertEqual(restored.to_dict()["schema"], SCHEMA)
        self.assertIsInstance(restored.to_dict()["lines"], list)

    def test_frozen_immutability(self):
        env = NotificationEnvelope(**_base())
        with self.assertRaises(Exception):
            env.title = "changed"  # type: ignore[misc]

    def test_action_required_must_be_bool(self):
        with self.assertRaisesRegex(ValueError, "action_required must be a boolean"):
            NotificationEnvelope(**_base(action_required="yes"))  # type: ignore[arg-type]

    def test_secret_like_bearer_rejected(self):
        with self.assertRaisesRegex(ValueError, "forbidden secret-like content"):
            NotificationEnvelope(**_base(title="Bearer abc.def.ghi"))

    def test_lines_must_be_string_sequence(self):
        with self.assertRaisesRegex(ValueError, "lines must be a sequence of strings"):
            NotificationEnvelope(**_base(lines="not-a-list"))  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
