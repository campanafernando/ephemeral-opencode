"""Tests for the durable operator profile (PII allowed, never logged)."""

from __future__ import annotations

from profile import PROFILE_FIELDS, ProfileStore, normalize_key


def test_profile_roundtrip_aliases_and_persistence(tmp_path):
    path = tmp_path / "bot.db"
    store = ProfileStore(path)
    store.set_many(
        {
            "Full name": "Test Candidate",
            "e-mail": "test" + "@" + "example.test",
            "celular": "+10000000000",
            "CPF": "000.000.000-00",
            "CEP": "00000-000",
            "pretensao salarial": "USD 4k-7k",
        }
    )

    values = store.get_all()
    assert values["full_name"] == "Test Candidate"
    assert values["email"] == "test" + "@" + "example.test"
    assert values["phone"] == "+10000000000"
    assert values["cpf"] == "000.000.000-00"
    assert values["postal_code"] == "00000-000"
    assert values["salary_expectation"] == "USD 4k-7k"

    status = store.status()
    assert sorted(field for field in PROFILE_FIELDS if status[field]) == sorted(
        [
            "full_name",
            "email",
            "phone",
            "cpf",
            "postal_code",
            "salary_expectation",
        ]
    )
    masked = store.masked()
    assert masked["email"].endswith("@example.test")
    assert "***" in masked["phone"]
    assert "Test Candidate" not in repr(store)
    assert (path.stat().st_mode & 0o777) == 0o600
    store.close()

    reopened = ProfileStore(path)
    assert reopened.get("full_name") == "Test Candidate"
    assert reopened.get("email") == "test" + "@" + "example.test"
    reopened.close()


def test_profile_delete_clear_and_key_normalization(tmp_path):
    store = ProfileStore(tmp_path / "bot.db")
    store.set("LinkedIn URL", "https://www.linkedin.com/in/test")
    assert store.get("linkedin") == "https://www.linkedin.com/in/test"
    assert normalize_key("LinkedIn URL") == "linkedin"

    assert store.delete("linkedin") == 1
    assert store.get("linkedin") == ""
    store.set("full name", "Test Candidate")
    store.clear()
    assert store.get_all() == {}
    store.close()


def test_profile_does_not_log_values(tmp_path, caplog):
    store = ProfileStore(tmp_path / "bot.db")
    secret = "test" + "@" + "example.test"
    store.set("email", secret)
    assert secret not in repr(store)
    assert secret not in str(store)
    assert secret not in caplog.text
    store.close()
