"""Tests for the unified redaction superset module."""

from __future__ import annotations

import os
import unittest

from redaction import (
    CHAT_ID_PLACEHOLDER,
    EMAIL_PLACEHOLDER,
    PHONE_PLACEHOLDER,
    REDACTED_PLACEHOLDER,
    redact,
    redact_payload,
    safe_error,
    sanitize_remote_url,
)


class RedactionTests(unittest.TestCase):
    def test_telegram_bot_token_and_raw_token_redacted(self) -> None:
        url = "https://api.telegram.org/bot12345:ABCDEF_secret-token/getUpdates"
        raw = "token 12345:ABCDEF_secret-token-value"
        self.assertNotIn("ABCDEF_secret-token", redact(url))
        self.assertNotIn("ABCDEF_secret-token-value", redact(raw))
        self.assertIn(REDACTED_PLACEHOLDER, redact(url))
        self.assertIn(REDACTED_PLACEHOLDER, redact(raw))

    def test_bearer_and_api_key_headers_redacted(self) -> None:
        text = "Authorization: Bearer abc.def.ghi X-Api-Key: supersecret"
        out = redact(text)
        self.assertNotIn("abc.def.ghi", out)
        self.assertNotIn("supersecret", out)
        self.assertIn(REDACTED_PLACEHOLDER, out)
        # Bare bearer values are redacted at any length (legacy core behavior).
        self.assertNotIn("short99", redact("bearer short99"))

    def test_aws_akia_redacted(self) -> None:
        out = redact("key=AKIA1234567890ABCDEF")
        self.assertNotIn("AKIA1234567890ABCDEF", out)
        self.assertIn(REDACTED_PLACEHOLDER, out)

    def test_pem_private_key_redacted(self) -> None:
        pem = (
            "-----BEGIN PRIVATE KEY-----\n"
            "abc123\n"
            "-----END PRIVATE KEY-----"
        )
        out = redact(pem)
        self.assertNotIn("abc123", out)
        self.assertIn(REDACTED_PLACEHOLDER, out)

    def test_github_token_redacted(self) -> None:
        token = "ghp_abcdefghijklmnopqrstuvwxyz123456"
        out = redact(f"token={token}")
        self.assertNotIn(token, out)
        self.assertIn(REDACTED_PLACEHOLDER, out)

    def test_email_redacted(self) -> None:
        out = redact("contact me at user.name+tag@example.com now")
        self.assertNotIn("user.name+tag@example.com", out)
        self.assertIn(EMAIL_PLACEHOLDER, out)

    def test_phone_redacted_with_context_and_e164(self) -> None:
        context = "telefone: (11) 98765-4321"
        intl = "call +14155552671"
        out_context = redact(context)
        out_intl = redact(intl)
        self.assertNotIn("98765-4321", out_context)
        self.assertIn(PHONE_PLACEHOLDER, out_context)
        self.assertNotIn("+14155552671", out_intl)
        self.assertIn(PHONE_PLACEHOLDER, out_intl)

    def test_chat_id_redacted_with_context(self) -> None:
        text = 'chat_id=123456789 "chat": {"id": -987654321}'
        out = redact(text)
        self.assertNotIn("123456789", out)
        self.assertNotIn("-987654321", out)
        self.assertIn(CHAT_ID_PLACEHOLDER, out)

    def test_group_jid_preserved_unless_env_secret(self) -> None:
        jid = "operator@example.com"
        out = redact(f"group={jid}")
        self.assertIn(jid, out)

    def test_sanitize_remote_url_strips_userinfo_query_fragment(self) -> None:
        url = "https://user:tok@example.com/repo.git?token=abc#frag"
        out = sanitize_remote_url(url)
        self.assertEqual(out, "https://example.com/repo.git")
        scp = sanitize_remote_url("operator@example.com:org/repo.git")
        self.assertEqual(scp, "ssh://github.com/org/repo.git")

    def test_env_secret_by_value_scrubbed_runtime_only(self) -> None:
        name = "PERSONAL_OPS_TOKEN"
        old = os.environ.get(name)
        secret = "super-secret-runtime-value-123456"
        os.environ[name] = secret
        try:
            out = redact(f"leaked={secret}")
            self.assertNotIn(secret, out)
            self.assertIn(REDACTED_PLACEHOLDER, out)
        finally:
            if old is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = old

    def test_redact_payload_nested_and_sensitive_keys(self) -> None:
        payload = {
            "authorization": "Bearer topsecret",
            "nested": [{"note": "email operator@example.com", "chat_id": 123456789}],
            "ok": "hello",
        }
        out = redact_payload(payload)
        self.assertEqual(out["authorization"], REDACTED_PLACEHOLDER)
        self.assertIn(EMAIL_PLACEHOLDER, out["nested"][0]["note"])
        self.assertEqual(out["ok"], "hello")

    def test_benign_text_unchanged_where_intended(self) -> None:
        text = "backup ok at 2026-05-06 10:00:00Z"
        self.assertEqual(redact(text), text)
        # URL query/fragment are intentionally stripped by sanitize_remote_url.
        url = "https://example.com/path?q=1#frag"
        self.assertEqual(sanitize_remote_url(url), "https://example.com/path")

    def test_idempotent(self) -> None:
        samples = [
            "Authorization: Bearer abc",
            "user@example.com +55 11 99999-0000",
            "chat_id=123456789",
            "ghp_abcdefghijklmnopqrstuvwxyz123456",
        ]
        for sample in samples:
            once = redact(sample)
            twice = redact(once)
            self.assertEqual(once, twice)

    def test_safe_error_is_bounded_and_redacted(self) -> None:
        err = "bad token=verysecret " + ("x" * 1000)
        out = safe_error(err, limit=120)
        self.assertLessEqual(len(out), 120)
        self.assertNotIn("verysecret", out)


if __name__ == "__main__":
    unittest.main()
