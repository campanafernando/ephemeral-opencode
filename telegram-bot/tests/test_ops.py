from __future__ import annotations

import httpx

from ops import OpsClient, format_timestamp, human_size, parse_status_targets


def make_ops(handler, **overrides):
    params = dict(
        status_urls="a=http://a.test/health,b=http://b.test/health",
        backup_url="http://backup.test:8080",
        client=httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0),
        status_timeout=1.0,
        backup_timeout=1.0,
    )
    params.update(overrides)
    return OpsClient(**params)


def test_parse_status_targets():
    targets, errors = parse_status_targets(
        "opencode=http://opencode.test/health, backup=http://backup.test/health"
    )
    assert [(item.name, item.url) for item in targets] == [
        ("opencode", "http://opencode.test/health"),
        ("backup", "http://backup.test/health"),
    ]
    assert errors == []


def test_parse_status_targets_rejects_bad_entries():
    targets, errors = parse_status_targets("bad=ftp://x/health,http://ok.test/health")
    assert [item.name for item in targets] == ["alvo-2"]
    assert errors == ["entrada 1"]


def test_parse_status_targets_dedupes_names_and_caps():
    raw = ",".join(f"same=http://host{i}.test/health" for i in range(10))
    targets, errors = parse_status_targets(raw)
    assert len(targets) == 8
    assert len({item.name for item in targets}) == 8
    assert errors == []


def test_status_report_ok_degraded_and_failure():
    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "a.test":
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(503, json={"ok": False, "detail": "secret body"})

    ops = make_ops(handler)
    report = ops.check_status()
    assert report.total == 2
    assert report.ok_count == 1
    text = report.text()
    assert "1/2 ok" in text
    assert "a: ok" in text
    assert "b: HTTP 503" in text
    assert "secret body" not in text


def test_status_report_degraded_body():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": False})

    ops = make_ops(handler, status_urls="a=http://a.test/health")
    report = ops.check_status()
    assert report.ok_count == 0
    assert "degradado" in report.text()


def test_status_timeout_does_not_leak_url():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("http://a.test/health?secret=1", request=request)

    ops = make_ops(handler, status_urls="a=http://a.test/health")
    text = ops.check_status().text()
    assert "timeout" in text
    assert "secret=1" not in text


def test_status_config_errors_are_reported():
    ops = make_ops(lambda request: httpx.Response(200), status_urls="bad=ftp://x")
    report = ops.check_status()
    assert report.total == 0
    assert report.config_errors
    assert "configuração inválida" in report.text()


def test_backup_success_formatting():
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://backup.test:8080/health"
        return httpx.Response(
            200,
            json={
                "ok": True,
                "snapshots": 2,
                "latest": {
                    "id": 7,
                    "created_at": "2026-12-02T20:00:00Z",
                    "size": 1048576,
                },
                "workspace": {
                    "snapshots": 3,
                    "latest": {
                        "id": 9,
                        "created_at": "2026-12-02T19:55:00Z",
                        "size": 2500,
                    },
                },
            },
        )

    ops = make_ops(handler, status_urls="a=http://a.test/health")
    report = ops.check_backup()
    assert report.ok is True
    text = report.text()
    assert "Snapshots: 2" in text
    assert "#7" in text
    assert "1.0 MB" in text
    assert "Workspace: 3" in text
    assert "#9" in text
    assert "2.4 KB" in text


def test_backup_missing_latest_and_workspace():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True, "snapshots": 0, "latest": None})

    ops = make_ops(handler, status_urls="a=http://a.test/health")
    text = ops.check_backup().text()
    assert "nenhum snapshot" in text
    assert "Workspace: dados indisponíveis" in text


def test_backup_http_error_and_timeout():
    ops = make_ops(
        lambda request: httpx.Response(503, json={"error": "down"}),
        status_urls="a=http://a.test/health",
    )
    assert "HTTP 503" in ops.check_backup().text()

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("x", request=request)

    ops2 = make_ops(timeout, status_urls="a=http://a.test/health")
    assert "timeout" in ops2.check_backup().text()


def test_backup_invalid_json_and_ok_false():
    ops = make_ops(
        lambda request: httpx.Response(200, content=b"not-json"),
        status_urls="a=http://a.test/health",
    )
    assert "resposta inválida" in ops.check_backup().text()
    ops2 = make_ops(
        lambda request: httpx.Response(200, json={"ok": False}),
        status_urls="a=http://a.test/health",
    )
    assert "ok=false" in ops2.check_backup().text()


def test_human_size_and_timestamp():
    assert human_size(0) == "0 B"
    assert human_size(1024) == "1.0 KB"
    assert human_size("bad") == "?"
    assert format_timestamp("2026-12-02T20:00:00Z") == "02/12 20:00 UTC"
    assert format_timestamp("not-a-date") == "?"
