"""Tests for the read-only WhatsApp configuration diagnostic."""

import runpy
import sys
from pathlib import Path
from unittest import mock

import pytest
import requests

import scripts.check_whatsapp_config as check
import whatsapp


@pytest.fixture(autouse=True)
def isolate_environment(monkeypatch, tmp_path):
    monkeypatch.setattr(check, "load_dotenv", lambda: None)
    monkeypatch.setattr(check, "find_dotenv", lambda *a, **kw: str(tmp_path / ".env"))
    for name in (
        "WHATSAPP_ACCESS_TOKEN",
        "WHATSAPP_PHONE_NUMBER_ID",
        "WHATSAPP_BUSINESS_ACCOUNT_ID",
        "WHATSAPP_OTP_TEMPLATE_NAME",
        "WHATSAPP_OTP_LANG",
        "WHATSAPP_VERIFY_TOKEN",
        "WHATSAPP_APP_SECRET",
        "WEBHOOK_PUBLIC_URL",
    ):
        monkeypatch.delenv(name, raising=False)


def _response(data, status_code=200):
    response = mock.Mock()
    response.status_code = status_code
    response.json.return_value = data
    return response


def _set_required_env(monkeypatch, **extra):
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", "test-access-token")
    monkeypatch.setenv("WHATSAPP_PHONE_NUMBER_ID", "12345")
    monkeypatch.setenv("WHATSAPP_BUSINESS_ACCOUNT_ID", "67890")
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "test-verify-token")
    monkeypatch.setenv("WHATSAPP_APP_SECRET", "test-app-secret")
    monkeypatch.delenv("WEBHOOK_PUBLIC_URL", raising=False)
    for name in ("WHATSAPP_OTP_TEMPLATE_NAME", "WHATSAPP_OTP_LANG"):
        monkeypatch.delenv(name, raising=False)
    for name, value in extra.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)


_PROD_NUMBER = {
    "display_phone_number": "+44 20 1234 5678",
    "verified_name": "Example Company",
    "status": "CONNECTED",
    "name_status": "APPROVED",
    "quality_rating": "GREEN",
}
_PHONE_URL = f"{check.GRAPH_BASE}/12345"
_WABA_URL = f"{check.GRAPH_BASE}/67890"
_PUBLIC_URL = "https://my-domain.example"


def _queue(value, default):
    if value is None:
        return [default]
    if isinstance(value, list):
        return list(value)
    return [value]


def _next_response(queue):
    item = queue.pop(0) if len(queue) > 1 else queue[0]
    if isinstance(item, Exception):
        raise item
    return item


def _router(
    *,
    phone=None,
    template=None,
    waba=None,
    phone_numbers_items=None,
    subscribed=None,
    self_test=None,
):
    """Route mocked GETs by URL so legacy and inbound endpoints can coexist."""
    queues = {
        "phone": _queue(phone, _response(dict(_PROD_NUMBER))),
        "template": _queue(template, _response({"data": []})),
        "waba": _queue(waba, _response({"id": "67890", "name": "Test WABA"})),
        "subscribed": _queue(
            subscribed,
            _response({"data": [{"id": "app-1", "name": "Test App"}]}),
        ),
        "self_test": _queue(
            self_test, _response({}, status_code=200)
        ),
    }

    def fake_get(url, **kwargs):
        if url == _PHONE_URL:
            return _next_response(queues["phone"])
        if url == f"{_WABA_URL}/message_templates":
            return _next_response(queues["template"])
        if url == _WABA_URL:
            return _next_response(queues["waba"])
        if url == f"{_WABA_URL}/phone_numbers":
            items = (
                phone_numbers_items
                if phone_numbers_items is not None
                else [{
                    "id": "12345",
                    "display_phone_number": "+44 20 1234 5678",
                    "verified_name": "Example Company",
                    "status": "CONNECTED",
                }]
            )
            return _response({"data": items})
        if url == f"{_WABA_URL}/subscribed_apps":
            return _next_response(queues["subscribed"])
        if url == f"{_PUBLIC_URL}/api/whatsapp/webhook":
            return _next_response(queues["self_test"])
        raise AssertionError(f"Unexpected GET URL: {url}")

    return fake_get


def _calls_to(get, url):
    return [c for c in get.call_args_list if c.args and c.args[0] == url]


def _challenge_response(status_code=200, text="12345", content_type="text/plain"):
    resp = mock.Mock()
    resp.status_code = status_code
    resp.text = text
    resp.content = text.encode("utf-8")
    resp.headers = {"Content-Type": content_type}
    return resp


def test_test_number_is_detected_and_warns(monkeypatch, capsys):
    _set_required_env(monkeypatch)
    with mock.patch.object(
        check.requests, "get",
        side_effect=_router(phone=_response({
            "display_phone_number": "+1 555 0100",
            "verified_name": "Demo",
            "status": "CONNECTED",
            "name_status": "APPROVED",
            "quality_rating": "GREEN",
        })),
    ) as get, mock.patch.object(check.requests, "post") as post:
        assert check.main() == 0

    output = capsys.readouterr().out
    assert "VERDICT: TEST NUMBER" in output
    assert "131030" in output
    assert len(_calls_to(get, _PHONE_URL)) == 1
    post.assert_not_called()


def test_production_connected_and_approved(monkeypatch, capsys):
    _set_required_env(monkeypatch)
    with mock.patch.object(
        check.requests, "get",
        side_effect=_router(phone=_response(dict(_PROD_NUMBER))),
    ):
        assert check.main() == 0

    assert "VERDICT: PRODUCTION NUMBER" in capsys.readouterr().out


def test_missing_environment_vars_returns_two(monkeypatch, capsys):
    monkeypatch.delenv("WHATSAPP_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("WHATSAPP_PHONE_NUMBER_ID", raising=False)
    with mock.patch.object(check.requests, "get") as get:
        assert check.main() == 2

    output = capsys.readouterr().err
    assert "WHATSAPP_ACCESS_TOKEN is missing" in output
    assert "WHATSAPP_PHONE_NUMBER_ID is missing" in output
    get.assert_not_called()


def test_meta_error_190_reports_hint_and_returns_one(monkeypatch, capsys):
    _set_required_env(monkeypatch)
    response = _response(
        {"error": {"code": 190, "error_subcode": 463, "message": "Token expired"}},
        status_code=401,
    )
    with mock.patch.object(check.requests, "get", return_value=response):
        assert check.main() == 1

    output = capsys.readouterr().out
    assert "code=190" in output
    assert "subcode=463" in output
    assert "Token expired" in output
    assert "has not expired" in output


def test_missing_template_is_reported(monkeypatch, capsys):
    _set_required_env(
        monkeypatch,
        WHATSAPP_BUSINESS_ACCOUNT_ID="67890",
        WHATSAPP_OTP_TEMPLATE_NAME="login_code",
        WHATSAPP_OTP_LANG="en",
    )
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(
            phone=_response({"status": "CONNECTED", "name_status": "APPROVED"}),
            template=_response({"data": []}),
        ),
    ):
        assert check.main() == 0

    assert "OTP template: NOT FOUND" in capsys.readouterr().out


def test_template_language_mismatch_is_reported(monkeypatch, capsys):
    _set_required_env(
        monkeypatch,
        WHATSAPP_BUSINESS_ACCOUNT_ID="67890",
        WHATSAPP_OTP_TEMPLATE_NAME="login_code",
        WHATSAPP_OTP_LANG="en",
    )
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(
            phone=_response({"status": "CONNECTED", "name_status": "APPROVED"}),
            template=_response({
                "data": [{
                    "name": "login_code",
                    "status": "APPROVED",
                    "language": "es",
                    "category": "AUTHENTICATION",
                }],
            }),
        ),
    ):
        assert check.main() == 0

    output = capsys.readouterr().out
    assert "language=es (does not match en)" in output
    assert "category=AUTHENTICATION" in output


def test_access_token_never_appears_in_stdout_or_stderr(monkeypatch, capsys):
    token = "secret-token-value"
    _set_required_env(monkeypatch)
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", token)
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(phone=_response({
            "display_phone_number": "+44 20 1234 5678",
            "verified_name": token,
            "status": "CONNECTED",
            "name_status": "APPROVED",
            "quality_rating": "GREEN",
        })),
    ):
        assert check.main() == 0

    captured = capsys.readouterr()
    assert token not in captured.out
    assert token not in captured.err


@pytest.mark.parametrize(
    ("status", "name_status", "blocking_field"),
    [
        ("PENDING", "APPROVED", "status"),
        ("CONNECTED", "PENDING_REVIEW", "name_status"),
        ("DISCONNECTED", "DECLINED", "status"),
    ],
)
def test_not_ready_verdicts(monkeypatch, capsys, status, name_status, blocking_field):
    _set_required_env(monkeypatch)
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(phone=_response({
            "display_phone_number": "+44 20 1234 5678",
            "verified_name": "Example Company",
            "status": status,
            "name_status": name_status,
            "quality_rating": "GREEN",
        })),
    ):
        assert check.main() == 0

    output = capsys.readouterr().out
    assert "VERDICT: PRODUCTION NUMBER, NOT READY" in output
    assert blocking_field in output


@pytest.mark.parametrize("verified_name", ["Test Number", "test number"])
def test_test_name_detection_without_555_display(monkeypatch, capsys, verified_name):
    _set_required_env(monkeypatch)
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(phone=_response({
            "display_phone_number": "+44 20 1234 5678",
            "verified_name": verified_name,
            "status": "CONNECTED",
            "name_status": "APPROVED",
            "quality_rating": "GREEN",
        })),
    ) as get:
        assert check.main() == 0

    output = capsys.readouterr().out
    assert "VERDICT: TEST NUMBER" in output
    assert "131030" in output
    assert len(_calls_to(get, _PHONE_URL)) == 1


def test_otp_template_not_configured_when_all_missing(monkeypatch, capsys):
    _set_required_env(monkeypatch)
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(phone=_response(dict(_PROD_NUMBER))),
    ) as get, mock.patch.object(check.requests, "post") as post:
        assert check.main() == 0

    output = capsys.readouterr().out
    assert "OTP template: NOT CONFIGURED" in output
    assert "OTP falls back to plain text" in output
    assert len(_calls_to(get, _PHONE_URL)) == 1
    post.assert_not_called()


def test_otp_template_not_configured_when_only_two_vars_set(monkeypatch, capsys):
    _set_required_env(
        monkeypatch,
        WHATSAPP_BUSINESS_ACCOUNT_ID="67890",
        WHATSAPP_OTP_TEMPLATE_NAME="login_code",
    )
    monkeypatch.delenv("WHATSAPP_OTP_LANG", raising=False)
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(phone=_response(dict(_PROD_NUMBER))),
    ) as get, mock.patch.object(check.requests, "post") as post:
        assert check.main() == 0

    output = capsys.readouterr().out
    assert "OTP template: NOT CONFIGURED" in output
    assert "OTP falls back to plain text" in output
    assert len(_calls_to(get, _PHONE_URL)) == 1
    post.assert_not_called()


@pytest.mark.parametrize("template_status", ["PENDING", "REJECTED", "PAUSED"])
def test_template_not_approved(monkeypatch, capsys, template_status):
    _set_required_env(
        monkeypatch,
        WHATSAPP_BUSINESS_ACCOUNT_ID="67890",
        WHATSAPP_OTP_TEMPLATE_NAME="login_code",
        WHATSAPP_OTP_LANG="en",
    )
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(
            phone=_response({"status": "CONNECTED", "name_status": "APPROVED"}),
            template=_response({
                "data": [{
                    "name": "login_code",
                    "status": template_status,
                    "language": "en",
                    "category": "AUTHENTICATION",
                }],
            }),
        ),
    ):
        assert check.main() == 0

    output = capsys.readouterr().out
    assert f"status={template_status}" in output
    assert "must be APPROVED" in output


def test_template_category_wrong(monkeypatch, capsys):
    _set_required_env(
        monkeypatch,
        WHATSAPP_BUSINESS_ACCOUNT_ID="67890",
        WHATSAPP_OTP_TEMPLATE_NAME="login_code",
        WHATSAPP_OTP_LANG="en",
    )
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(
            phone=_response({"status": "CONNECTED", "name_status": "APPROVED"}),
            template=_response({
                "data": [{
                    "name": "login_code",
                    "status": "APPROVED",
                    "language": "en",
                    "category": "MARKETING",
                }],
            }),
        ),
    ):
        assert check.main() == 0

    output = capsys.readouterr().out
    assert "category=MARKETING" in output
    assert "should be AUTHENTICATION" in output


@pytest.mark.parametrize("exc", [requests.ConnectionError("boom"), requests.Timeout("slow")])
def test_network_failures_exit_one_without_traceback_or_token(monkeypatch, capsys, exc):
    token = "secret-token-value"
    _set_required_env(monkeypatch)
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", token)
    with mock.patch.object(check.requests, "get", side_effect=exc):
        assert check.main() == 1

    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "Meta API request failed" in combined
    assert token not in combined
    assert "Traceback" not in combined


def test_request_shape_happy_path(monkeypatch):
    _set_required_env(monkeypatch)
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(phone=_response(dict(_PROD_NUMBER))),
    ) as get, mock.patch.object(check.requests, "post") as post:
        assert check.main() == 0

    post.assert_not_called()
    phone_calls = _calls_to(get, _PHONE_URL)
    assert len(phone_calls) == 1
    args, kwargs = phone_calls[0]
    url = args[0]
    assert url == f"{whatsapp._GRAPH_ENDPOINT}/{whatsapp._API_VERSION}/12345"
    assert kwargs["headers"]["Authorization"] == "Bearer test-access-token"
    assert kwargs["timeout"] == 15
    fields = kwargs["params"]["fields"]
    for field in ("display_phone_number", "verified_name", "status", "name_status"):
        assert field in fields


def test_template_request_shape(monkeypatch):
    _set_required_env(
        monkeypatch,
        WHATSAPP_BUSINESS_ACCOUNT_ID="67890",
        WHATSAPP_OTP_TEMPLATE_NAME="login_code",
        WHATSAPP_OTP_LANG="en",
    )
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(
            phone=_response({"status": "CONNECTED", "name_status": "APPROVED"}),
            template=_response({"data": [{"name": "login_code", "status": "APPROVED", "language": "en", "category": "AUTHENTICATION"}]}),
        ),
    ) as get, mock.patch.object(check.requests, "post") as post:
        assert check.main() == 0

    post.assert_not_called()
    phone_calls = _calls_to(get, _PHONE_URL)
    template_calls = _calls_to(get, f"{_WABA_URL}/message_templates")
    assert len(phone_calls) == 1
    assert len(template_calls) == 1
    first_args, first_kwargs = phone_calls[0]
    assert first_args[0] == f"{whatsapp._GRAPH_ENDPOINT}/{whatsapp._API_VERSION}/12345"
    assert first_kwargs["headers"]["Authorization"] == "Bearer test-access-token"
    assert first_kwargs["timeout"] == 15

    second_args, second_kwargs = template_calls[0]
    assert second_args[0] == f"{whatsapp._GRAPH_ENDPOINT}/{whatsapp._API_VERSION}/67890/message_templates"
    assert second_kwargs["params"]["name"] == "login_code"
    assert second_kwargs["headers"]["Authorization"] == "Bearer test-access-token"
    assert second_kwargs["timeout"] == 15


def test_graph_constants_match_whatsapp_module():
    assert check.GRAPH_BASE == f"{whatsapp._GRAPH_ENDPOINT}/{whatsapp._API_VERSION}"


# ── Webhook and inbound readiness ────────────────────────────────────────


@pytest.mark.parametrize(
    "var", [
        "WHATSAPP_ACCESS_TOKEN",
        "WHATSAPP_BUSINESS_ACCOUNT_ID",
        "WHATSAPP_PHONE_NUMBER_ID",
    ],
)
@pytest.mark.parametrize(
    "bad_value",
    [None, "", "<SECRET_PLACEHOLDER>", "SECRET>123", "SECRET value", " SECRET_lead", "SECRET_trail "],
)
def test_placeholder_guard_exits_2_before_any_network(
    monkeypatch, capsys, var, bad_value
):
    _set_required_env(monkeypatch, **{var: bad_value})
    with mock.patch.object(check.requests, "get") as get, mock.patch.object(
        check.requests, "post"
    ) as post, mock.patch.object(check.requests, "put") as put, mock.patch.object(
        check.requests, "delete"
    ) as delete:
        assert check.main([]) == 2

    get.assert_not_called()
    post.assert_not_called()
    put.assert_not_called()
    delete.assert_not_called()
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert var in captured.out
    assert "FAIL: value looks like a placeholder or has spaces" in captured.out
    assert "INBOUND READINESS: NOT READY" in captured.out
    assert check.REMINDER_NOTE in captured.out
    if bad_value:
        assert bad_value not in combined


@pytest.mark.parametrize(
    "code,expected_hint",
    [
        (190, "token invalid or expired: create a System User token"),
        (100, "token has no access to this WABA ID"),
        (200, "token has no access to this WABA ID"),
    ],
)
def test_waba_token_errors_have_specific_hints(monkeypatch, capsys, code, expected_hint):
    _set_required_env(monkeypatch)
    waba_resp = _response(
        {"error": {"code": code, "message": "Meta access error"}}, status_code=401
    )
    with mock.patch.object(
        check.requests, "get", side_effect=_router(waba=waba_resp)
    ):
        assert check.main([]) == 1

    out = capsys.readouterr().out
    assert "Token + WABA access: FAIL" in out
    assert expected_hint in out
    assert "INBOUND READINESS: NOT READY" in out
    assert check.REMINDER_NOTE in out


def test_phone_id_not_in_waba_fails(monkeypatch, capsys):
    _set_required_env(monkeypatch)
    other = [{"id": "99999", "display_phone_number": "+1 555 9999"}]
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(phone_numbers_items=other),
    ):
        assert check.main([]) == 1

    out = capsys.readouterr().out
    assert "Phone number in WABA: FAIL" in out
    assert "wrong ID or number is under a different WABA" in out
    assert "INBOUND READINESS: NOT READY" in out


def test_phone_id_in_waba_prints_matched_display_number(monkeypatch, capsys):
    _set_required_env(monkeypatch)
    items = [{
        "id": "12345",
        "display_phone_number": "+91 90000 12345",
        "verified_name": "VooVr",
        "status": "CONNECTED",
    }]
    with mock.patch.object(
        check.requests, "get", side_effect=_router(phone_numbers_items=items)
    ):
        assert check.main([]) == 0

    out = capsys.readouterr().out
    assert "Phone number in WABA: OK" in out
    assert "+91 90000 12345" in out


def test_empty_subscribed_apps_fails(monkeypatch, capsys):
    _set_required_env(monkeypatch)
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(subscribed=_response({"data": []})),
    ):
        assert check.main([]) == 1

    out = capsys.readouterr().out
    assert "App subscribed to WABA: FAIL" in out
    assert "incoming messages will never reach the webhook; run with --subscribe" in out
    assert "INBOUND READINESS: NOT READY" in out


def test_subscribed_apps_prints_names_and_ok(monkeypatch, capsys):
    _set_required_env(monkeypatch)
    apps = [{"id": "1", "name": "Alpha App"}, {"id": "2", "name": "Beta App"}]
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(subscribed=_response({"data": apps})),
    ):
        assert check.main([]) == 0

    out = capsys.readouterr().out
    assert "App subscribed to WABA: OK" in out
    assert "Alpha App" in out and "Beta App" in out
    assert "INBOUND READINESS: READY" in out


@pytest.mark.parametrize("var", ["WHATSAPP_VERIFY_TOKEN", "WHATSAPP_APP_SECRET"])
@pytest.mark.parametrize("mode", ["unset", "empty"])
def test_missing_verify_token_or_app_secret_fails(monkeypatch, capsys, var, mode):
    value = None if mode == "unset" else ""
    _set_required_env(monkeypatch, **{var: value})
    with mock.patch.object(check.requests, "get", side_effect=_router()):
        assert check.main([]) == 1

    out = capsys.readouterr().out
    assert f"{var}: FAIL" in out
    assert "INBOUND READINESS: NOT READY" in out
    assert check.REMINDER_NOTE in out
    if var == "WHATSAPP_APP_SECRET":
        assert "webhook POSTs will be rejected" in out
    else:
        assert "Public webhook self-test: SKIPPED" in out


def test_verify_token_whitespace_warns_without_printing_value(monkeypatch, capsys):
    secret_verify = "my-verify-token-xyz"
    _set_required_env(
        monkeypatch,
        WHATSAPP_VERIFY_TOKEN=f"  {secret_verify}  ",
        WEBHOOK_PUBLIC_URL=_PUBLIC_URL,
    )
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(self_test=_challenge_response()),
    ) as get:
        assert check.main([]) == 0

    captured = capsys.readouterr()
    assert "WARN" in captured.out
    assert "INBOUND READINESS: READY" in captured.out
    assert secret_verify not in captured.out
    assert secret_verify not in captured.err
    self_calls = [
        c for c in get.call_args_list if c.args[0].startswith(_PUBLIC_URL)
    ]
    assert len(self_calls) == 1
    assert self_calls[0].kwargs["params"]["hub.verify_token"] == secret_verify


def test_public_webhook_self_test_ok_exact_challenge(monkeypatch, capsys):
    _set_required_env(monkeypatch, WEBHOOK_PUBLIC_URL=f"{_PUBLIC_URL}/")
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(self_test=_challenge_response(200, "12345", "text/plain")),
    ) as get, mock.patch.object(check.requests, "post") as post:
        assert check.main([]) == 0

    out = capsys.readouterr().out
    assert "Public webhook self-test: OK" in out
    assert "INBOUND READINESS: READY" in out
    post.assert_not_called()
    self_calls = [c for c in get.call_args_list if c.args[0].startswith(_PUBLIC_URL)]
    assert len(self_calls) == 1
    args, kwargs = self_calls[0]
    assert args[0] == f"{_PUBLIC_URL}/api/whatsapp/webhook"
    assert "test-verify-token" not in args[0]
    assert kwargs["params"] == {
        "hub.mode": "subscribe",
        "hub.verify_token": "test-verify-token",
        "hub.challenge": "12345",
    }
    assert kwargs["timeout"] == 15
    assert "Authorization" not in kwargs.get("headers", {})


def test_public_webhook_self_test_skipped_without_url(monkeypatch, capsys):
    _set_required_env(monkeypatch)
    with mock.patch.object(check.requests, "get", side_effect=_router()) as get:
        assert check.main([]) == 0

    out = capsys.readouterr().out
    assert "Public webhook self-test: SKIPPED" in out
    assert "WEBHOOK_PUBLIC_URL" in out
    assert "INBOUND READINESS: READY" in out
    assert all(not c.args[0].startswith(_PUBLIC_URL) for c in get.call_args_list)


@pytest.mark.parametrize(
    "status_code,text,content_type,expected",
    [
        (
            403, "Verification failed", "text/plain",
            "verify token mismatch, or WHATSAPP_VERIFY_TOKEN not set on the deployed server / server not restarted",
        ),
        (
            404, "Not Found", "text/plain",
            "wrong path (route is /api/whatsapp/webhook) or code not deployed",
        ),
        (502, "<html>Bad Gateway</html>", "text/html", "a proxy/WAF may be blocking Meta"),
        (200, "<!DOCTYPE html><html>CDN</html>", "text/html", "a proxy/WAF may be blocking Meta"),
        (200, "12345\n", "text/plain", "unexpected HTTP 200"),
    ],
)
def test_public_webhook_self_test_failures(
    monkeypatch, capsys, status_code, text, content_type, expected
):
    _set_required_env(monkeypatch, WEBHOOK_PUBLIC_URL=_PUBLIC_URL)
    resp = _challenge_response(status_code, text, content_type)
    with mock.patch.object(
        check.requests, "get", side_effect=_router(self_test=resp)
    ):
        assert check.main([]) == 1

    out = capsys.readouterr().out
    assert "Public webhook self-test: FAIL" in out
    assert expected in out
    assert "INBOUND READINESS: NOT READY" in out
    assert check.REMINDER_NOTE in out


@pytest.mark.parametrize(
    "exc", [
        requests.exceptions.ConnectionError("connection refused"),
        requests.exceptions.Timeout("timed out"),
        requests.exceptions.SSLError("certificate verify failed"),
    ],
)
def test_public_webhook_self_test_network_errors(monkeypatch, capsys, exc):
    _set_required_env(monkeypatch, WEBHOOK_PUBLIC_URL=_PUBLIC_URL)
    with mock.patch.object(
        check.requests, "get", side_effect=_router(self_test=exc)
    ):
        assert check.main([]) == 1

    out = capsys.readouterr().out
    assert "Public webhook self-test: FAIL" in out
    assert "server not reachable over valid HTTPS" in out
    assert "Traceback" not in out
    assert "INBOUND READINESS: NOT READY" in out


def test_default_mode_never_issues_post_put_or_delete(monkeypatch):
    _set_required_env(monkeypatch, WEBHOOK_PUBLIC_URL=_PUBLIC_URL)
    with mock.patch.object(
        check.requests, "get", side_effect=_router(self_test=_challenge_response())
    ), mock.patch.object(check.requests, "post") as post, mock.patch.object(
        check.requests, "put"
    ) as put, mock.patch.object(check.requests, "delete") as delete:
        assert check.main() == 0

    post.assert_not_called()
    put.assert_not_called()
    delete.assert_not_called()


def test_subscribe_issues_exactly_one_post_and_shows_subscribed_app(monkeypatch, capsys):
    _set_required_env(
        monkeypatch, WEBHOOK_PUBLIC_URL=_PUBLIC_URL
    )
    subscribed_seq = [
        _response({"data": []}),
        _response({"data": [{"id": "app-1", "name": "Voovr Live App"}]}),
    ]

    def fake_post(url, **kwargs):
        assert url == f"{_WABA_URL}/subscribed_apps"
        assert kwargs["headers"]["Authorization"] == "Bearer test-access-token"
        assert kwargs["timeout"] == 15
        return _response({"success": True})

    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(
            subscribed=subscribed_seq, self_test=_challenge_response()
        ),
    ) as get, mock.patch.object(
        check.requests, "post", side_effect=fake_post
    ) as post, mock.patch.object(check.requests, "put") as put, mock.patch.object(
        check.requests, "delete"
    ) as delete:
        assert check.main(["--subscribe"]) == 0

    assert post.call_count == 1
    post.assert_called_once()
    put.assert_not_called()
    delete.assert_not_called()
    assert len(_calls_to(get, f"{_WABA_URL}/subscribed_apps")) == 2
    out = capsys.readouterr().out
    assert "success=true" in out
    assert "Voovr Live App" in out
    assert "INBOUND READINESS: READY" in out


def test_subscribe_failure_prints_meta_error_and_not_ready(monkeypatch, capsys):
    _set_required_env(monkeypatch)
    post_resp = _response(
        {
            "error": {
                "code": 200,
                "message": "Permissions error for test-access-token",
            }
        },
        status_code=400,
    )
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(
            subscribed=_response({"data": [{"id": "app-1", "name": "Already App"}]})
        ),
    ), mock.patch.object(check.requests, "post", return_value=post_resp) as post:
        assert check.main(["--subscribe"]) == 1

    assert post.call_count == 1
    captured = capsys.readouterr()
    assert "success=false" in captured.out
    assert "200" in captured.out
    assert "Permissions error for" in captured.out
    assert "INBOUND READINESS: NOT READY" in captured.out
    assert "test-access-token" not in captured.out
    assert "test-access-token" not in captured.err


def test_cli_entrypoint_prints_verdict_otp_and_readiness(monkeypatch, capsys):
    _set_required_env(
        monkeypatch,
        WHATSAPP_OTP_TEMPLATE_NAME="login_code",
        WHATSAPP_OTP_LANG="en",
        WEBHOOK_PUBLIC_URL=_PUBLIC_URL,
    )
    template_resp = _response({
        "data": [{
            "name": "login_code",
            "status": "APPROVED",
            "language": "en",
            "category": "AUTHENTICATION",
        }]
    })
    script_path = str(Path(check.__file__).resolve())
    with mock.patch.object(sys, "argv", [script_path]), mock.patch.object(
        requests, "get", side_effect=_router(template=template_resp, self_test=_challenge_response())
    ), mock.patch.object(requests, "post") as post, pytest.raises(SystemExit) as exc_info:
        runpy.run_path(script_path, run_name="__main__")

    assert exc_info.value.code == 0
    post.assert_not_called()
    out = capsys.readouterr().out
    assert "VERDICT: PRODUCTION NUMBER" in out
    assert "OTP template: FOUND" in out
    assert "INBOUND READINESS: READY" in out
    assert check.REMINDER_NOTE in out


def test_no_secrets_appear_in_stdout_or_stderr(monkeypatch, capsys):
    token = "EAAG-secret-token-ABCDEF123456"
    app_secret = "appsecret-998877aabbcc"
    verify = "verifysecret-1122334455"
    secrets = (token, app_secret, verify)

    def assert_clean():
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        for secret in secrets:
            assert secret not in combined
        assert f"hub.verify_token={verify}" not in combined
        assert check.REMINDER_NOTE in combined

    # 1. Secrets echoed back inside API fields
    _set_required_env(
        monkeypatch,
        WHATSAPP_ACCESS_TOKEN=token,
        WHATSAPP_APP_SECRET=app_secret,
        WHATSAPP_VERIFY_TOKEN=verify,
    )
    phone_resp = _response({**_PROD_NUMBER, "verified_name": f"Co {token} {app_secret}"})
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(
            phone=phone_resp,
            waba=_response({"id": "67890", "name": f"WABA {verify}"}),
            phone_numbers_items=[{
                "id": "12345",
                "display_phone_number": f"{token} {app_secret} {verify}",
            }],
            subscribed=_response({"data": [{"id": "a", "name": f"App {token} {verify}"}]}),
        ),
    ):
        assert check.main([]) == 0
    assert_clean()

    # 2. Graph error messages containing secrets
    err_resp = _response(
        {"error": {"code": 190, "message": f"bad {token} {app_secret} {verify}"}},
        status_code=401,
    )
    with mock.patch.object(
        check.requests, "get", side_effect=_router(waba=err_resp, phone=err_resp)
    ):
        assert check.main([]) == 1
    assert_clean()

    # 3. Self-test exception message containing verify token in a URL
    exc = requests.ConnectionError(f"failed https://x.test?hub.verify_token={verify}")
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(self_test=exc),
    ):
        monkeypatch.setenv("WEBHOOK_PUBLIC_URL", _PUBLIC_URL)
        assert check.main([]) == 1
    assert_clean()

    # 4. Placeholder guard containing token-like value
    monkeypatch.delenv("WEBHOOK_PUBLIC_URL", raising=False)
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", f"<{token}>")
    with mock.patch.object(check.requests, "get") as get:
        assert check.main([]) == 2
        get.assert_not_called()
    assert_clean()

    # 5. --subscribe failure message containing every secret and verify URL
    monkeypatch.setenv("WHATSAPP_ACCESS_TOKEN", token)
    sub_err = _response(
        {
            "error": {
                "code": 200,
                "message": (
                    f"token={token} secret={app_secret} "
                    f"url=https://x.test?hub.verify_token={verify}"
                ),
            }
        },
        status_code=400,
    )
    with mock.patch.object(check.requests, "get", side_effect=_router()), mock.patch.object(
        check.requests, "post", return_value=sub_err
    ):
        assert check.main(["--subscribe"]) == 1
    assert_clean()


# ── WABA identity (metadata.type) checks ──────────────────────────────────


def test_metadata_type_application_fails_and_skips_dependent_checks(monkeypatch, capsys):
    _set_required_env(
        monkeypatch,
        WHATSAPP_OTP_TEMPLATE_NAME="login_code",
        WHATSAPP_OTP_LANG="en",
    )
    waba_resp = _response({
        "id": "67890",
        "name": "My Meta App",
        "metadata": {"type": "Application", "app_id": "67890"},
    })
    with mock.patch.object(
        check.requests, "get", side_effect=_router(waba=waba_resp)
    ) as get, mock.patch.object(check.requests, "post") as post:
        assert check.main([]) == 1

    captured = capsys.readouterr()
    out = captured.out
    assert (
        "Token + WABA access: FAIL - WHATSAPP_BUSINESS_ACCOUNT_ID points to a "
        "Application (My Meta App), not a WhatsApp Business Account. "
        "In Meta Dashboard > WhatsApp > API Setup copy "
        "'WhatsApp Business Account ID' (not the App ID)."
    ) in out
    assert "The same numeric ID (67890) is the Meta App's own ID." in out
    assert "Phone number in WABA: SKIPPED" in out
    assert "App subscribed to WABA: SKIPPED" in out
    assert "OTP template: SKIPPED" in out
    assert "token has no access" not in out
    assert "Meta API error" not in out
    assert "INBOUND READINESS: NOT READY" in out
    assert check.REMINDER_NOTE in out
    assert "test-access-token" not in captured.out + captured.err

    waba_calls = _calls_to(get, _WABA_URL)
    assert len(waba_calls) == 1
    assert waba_calls[0].kwargs["params"] == {"fields": "id,name", "metadata": 1}
    assert waba_calls[0].kwargs["headers"]["Authorization"] == "Bearer test-access-token"
    assert waba_calls[0].kwargs["timeout"] == 15
    assert not _calls_to(get, f"{_WABA_URL}/phone_numbers")
    assert not _calls_to(get, f"{_WABA_URL}/subscribed_apps")
    assert not _calls_to(get, f"{_WABA_URL}/message_templates")
    post.assert_not_called()


@pytest.mark.parametrize("obj_type", ["Business", "Page"])
def test_other_non_waba_metadata_types_fail_and_skip(monkeypatch, capsys, obj_type):
    _set_required_env(
        monkeypatch,
        WHATSAPP_OTP_TEMPLATE_NAME="login_code",
        WHATSAPP_OTP_LANG="en",
    )
    waba_resp = _response({
        "id": "67890",
        "name": "Other Object",
        "metadata": {"type": obj_type},
    })
    with mock.patch.object(
        check.requests, "get", side_effect=_router(waba=waba_resp)
    ) as get, mock.patch.object(check.requests, "post") as post:
        assert check.main(["--subscribe"]) == 1

    out = capsys.readouterr().out
    assert f"points to a {obj_type} (Other Object), not a WhatsApp Business Account" in out
    assert check.WRONG_WABA_TYPE_GUIDANCE in out
    assert "Meta App's own ID" not in out
    assert "Phone number in WABA: SKIPPED" in out
    assert "App subscribed to WABA: SKIPPED" in out
    assert "OTP template: SKIPPED" in out
    assert "Subscribe app (--subscribe): SKIPPED" in out
    assert "INBOUND READINESS: NOT READY" in out
    assert not _calls_to(get, f"{_WABA_URL}/phone_numbers")
    assert not _calls_to(get, f"{_WABA_URL}/subscribed_apps")
    assert not _calls_to(get, f"{_WABA_URL}/message_templates")
    post.assert_not_called()


def test_metadata_type_whatsapp_business_account_unchanged(monkeypatch, capsys):
    _set_required_env(
        monkeypatch,
        WHATSAPP_OTP_TEMPLATE_NAME="login_code",
        WHATSAPP_OTP_LANG="en",
    )
    waba_resp = _response({
        "id": "67890",
        "name": "Test WABA",
        "metadata": {"type": "WhatsAppBusinessAccount"},
    })
    template_resp = _response({
        "data": [{
            "name": "login_code",
            "status": "APPROVED",
            "language": "en",
            "category": "AUTHENTICATION",
        }],
    })
    with mock.patch.object(
        check.requests,
        "get",
        side_effect=_router(waba=waba_resp, template=template_resp),
    ) as get, mock.patch.object(check.requests, "post") as post:
        assert check.main([]) == 0

    out = capsys.readouterr().out
    assert "Token + WABA access: OK - WABA reachable (name=Test WABA)" in out
    assert "Phone number in WABA: OK" in out
    assert "App subscribed to WABA: OK" in out
    assert "OTP template: FOUND" in out
    for label in ("Phone number in WABA", "App subscribed to WABA", "OTP template"):
        assert f"{label}: SKIPPED" not in out
    assert "Token + WABA access: FAIL" not in out
    assert "INBOUND READINESS: READY" in out
    waba_calls = _calls_to(get, _WABA_URL)
    assert len(waba_calls) == 1
    assert waba_calls[0].kwargs["params"] == {"fields": "id,name", "metadata": 1}
    assert len(_calls_to(get, f"{_WABA_URL}/phone_numbers")) == 1
    assert len(_calls_to(get, f"{_WABA_URL}/subscribed_apps")) == 1
    assert len(_calls_to(get, f"{_WABA_URL}/message_templates")) == 1
    post.assert_not_called()


def test_duplicate_keys_warn_without_printing_values(monkeypatch, capsys, tmp_path):
    env_path = tmp_path / ".env"
    token = "super-secret-access-token"
    account_id = "1234567890123456"
    env_path.write_text(
        "\n".join([
            f"WHATSAPP_ACCESS_TOKEN={token}",
            f"WHATSAPP_BUSINESS_ACCOUNT_ID={account_id}",
            f"WHATSAPP_BUSINESS_ACCOUNT_ID={account_id}",
            "WHATSAPP_ACCESS_TOKEN=other-secret-value",
            "WHATSAPP_ACCESS_TOKEN=last-secret-value",
            "WEBHOOK_PUBLIC_URL=https://example.test",
            "# WHATSAPP_APP_SECRET=commented-out-secret",
        ]),
        encoding="utf-8",
    )
    monkeypatch.setattr(check, "find_dotenv", lambda *a, **kw: str(env_path))
    _set_required_env(monkeypatch)
    with mock.patch.object(check.requests, "get", side_effect=_router()):
        assert check.main([]) == 0

    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "WARN: WHATSAPP_BUSINESS_ACCOUNT_ID appears 2 times in .env; the last one wins" in combined
    assert "WARN: WHATSAPP_ACCESS_TOKEN appears 3 times in .env; the last one wins" in combined
    assert "WARN: WHATSAPP_APP_SECRET" not in combined
    for value in (token, account_id, "other-secret-value", "last-secret-value", "commented-out-secret", "https://example.test"):
        assert value not in combined


def test_waba_id_key_warns(monkeypatch, capsys, tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text("WABA_ID=3112154819116742\n", encoding="utf-8")
    monkeypatch.setattr(check, "find_dotenv", lambda *a, **kw: str(env_path))
    _set_required_env(monkeypatch)
    with mock.patch.object(check.requests, "get", side_effect=_router()):
        assert check.main([]) == 0

    out = capsys.readouterr().out
    assert (
        "WARN: WABA_ID is not used by VooVr; "
        "the variable is WHATSAPP_BUSINESS_ACCOUNT_ID"
    ) in out
    assert "3112154819116742" not in out


def test_no_secrets_in_output_for_wrong_waba_type(monkeypatch, capsys):
    token = "EAAG-secret-token-ABCDEF123456"
    app_secret = "appsecret-998877aabbcc"
    verify = "verifysecret-1122334455"
    _set_required_env(
        monkeypatch,
        WHATSAPP_ACCESS_TOKEN=token,
        WHATSAPP_APP_SECRET=app_secret,
        WHATSAPP_VERIFY_TOKEN=verify,
    )
    waba_resp = _response({
        "id": "67890",
        "name": f"App {token} {app_secret} {verify}",
        "metadata": {"type": "Application", "app_id": f"{token}{verify}"},
    })
    with mock.patch.object(
        check.requests, "get", side_effect=_router(waba=waba_resp)
    ), mock.patch.object(check.requests, "post") as post:
        assert check.main(["--subscribe"]) == 1

    captured = capsys.readouterr()
    combined = captured.out + captured.err
    for secret in (token, app_secret, verify):
        assert secret not in combined
    assert "Token + WABA access: FAIL" in combined
    assert "Subscribe app (--subscribe): SKIPPED" in combined
    post.assert_not_called()
