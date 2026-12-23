"""Tests for the read-only WhatsApp configuration diagnostic."""

from unittest import mock

import pytest
import requests

import scripts.check_whatsapp_config as check
import whatsapp


@pytest.fixture(autouse=True)
def isolate_environment(monkeypatch):
    monkeypatch.setattr(check, "load_dotenv", lambda: None)
    for name in (
        "WHATSAPP_ACCESS_TOKEN",
        "WHATSAPP_PHONE_NUMBER_ID",
        "WHATSAPP_BUSINESS_ACCOUNT_ID",
        "WHATSAPP_OTP_TEMPLATE_NAME",
        "WHATSAPP_OTP_LANG",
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
    for name in (
        "WHATSAPP_BUSINESS_ACCOUNT_ID",
        "WHATSAPP_OTP_TEMPLATE_NAME",
        "WHATSAPP_OTP_LANG",
    ):
        monkeypatch.delenv(name, raising=False)
    for name, value in extra.items():
        monkeypatch.setenv(name, value)


def test_test_number_is_detected_and_warns(monkeypatch, capsys):
    _set_required_env(monkeypatch)
    with mock.patch.object(
        check.requests, "get",
        return_value=_response({
            "display_phone_number": "+1 555 0100",
            "verified_name": "Demo",
            "status": "CONNECTED",
            "name_status": "APPROVED",
            "quality_rating": "GREEN",
        }),
    ) as get:
        assert check.main() == 0

    output = capsys.readouterr().out
    assert "VERDICT: TEST NUMBER" in output
    assert "131030" in output
    assert get.call_count == 1


def test_production_connected_and_approved(monkeypatch, capsys):
    _set_required_env(monkeypatch)
    with mock.patch.object(
        check.requests, "get",
        return_value=_response({
            "display_phone_number": "+44 20 1234 5678",
            "verified_name": "Example Company",
            "status": "CONNECTED",
            "name_status": "APPROVED",
            "quality_rating": "GREEN",
        }),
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
        side_effect=[
            _response({"status": "CONNECTED", "name_status": "APPROVED"}),
            _response({"data": []}),
        ],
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
        side_effect=[
            _response({"status": "CONNECTED", "name_status": "APPROVED"}),
            _response({
                "data": [{
                    "name": "login_code",
                    "status": "APPROVED",
                    "language": "es",
                    "category": "AUTHENTICATION",
                }],
            }),
        ],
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
        return_value=_response({
            "display_phone_number": "+44 20 1234 5678",
            "verified_name": token,
            "status": "CONNECTED",
            "name_status": "APPROVED",
            "quality_rating": "GREEN",
        }),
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
        return_value=_response({
            "display_phone_number": "+44 20 1234 5678",
            "verified_name": "Example Company",
            "status": status,
            "name_status": name_status,
            "quality_rating": "GREEN",
        }),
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
        return_value=_response({
            "display_phone_number": "+44 20 1234 5678",
            "verified_name": verified_name,
            "status": "CONNECTED",
            "name_status": "APPROVED",
            "quality_rating": "GREEN",
        }),
    ) as get:
        assert check.main() == 0

    output = capsys.readouterr().out
    assert "VERDICT: TEST NUMBER" in output
    assert "131030" in output
    assert get.call_count == 1


def test_otp_template_not_configured_when_all_missing(monkeypatch, capsys):
    _set_required_env(monkeypatch)
    with mock.patch.object(
        check.requests,
        "get",
        return_value=_response({
            "display_phone_number": "+44 20 1234 5678",
            "verified_name": "Example Company",
            "status": "CONNECTED",
            "name_status": "APPROVED",
            "quality_rating": "GREEN",
        }),
    ) as get:
        assert check.main() == 0

    output = capsys.readouterr().out
    assert "OTP template: NOT CONFIGURED" in output
    assert "OTP falls back to plain text" in output
    assert get.call_count == 1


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
        return_value=_response({
            "display_phone_number": "+44 20 1234 5678",
            "verified_name": "Example Company",
            "status": "CONNECTED",
            "name_status": "APPROVED",
            "quality_rating": "GREEN",
        }),
    ) as get:
        assert check.main() == 0

    output = capsys.readouterr().out
    assert "OTP template: NOT CONFIGURED" in output
    assert "OTP falls back to plain text" in output
    assert get.call_count == 1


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
        side_effect=[
            _response({"status": "CONNECTED", "name_status": "APPROVED"}),
            _response({
                "data": [{
                    "name": "login_code",
                    "status": template_status,
                    "language": "en",
                    "category": "AUTHENTICATION",
                }],
            }),
        ],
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
        side_effect=[
            _response({"status": "CONNECTED", "name_status": "APPROVED"}),
            _response({
                "data": [{
                    "name": "login_code",
                    "status": "APPROVED",
                    "language": "en",
                    "category": "MARKETING",
                }],
            }),
        ],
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
        return_value=_response({
            "display_phone_number": "+44 20 1234 5678",
            "verified_name": "Example Company",
            "status": "CONNECTED",
            "name_status": "APPROVED",
            "quality_rating": "GREEN",
        }),
    ) as get, mock.patch.object(check.requests, "post") as post:
        assert check.main() == 0

    post.assert_not_called()
    assert get.call_count == 1
    args, kwargs = get.call_args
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
        side_effect=[
            _response({"status": "CONNECTED", "name_status": "APPROVED"}),
            _response({"data": [{"name": "login_code", "status": "APPROVED", "language": "en", "category": "AUTHENTICATION"}]}),
        ],
    ) as get, mock.patch.object(check.requests, "post") as post:
        assert check.main() == 0

    post.assert_not_called()
    assert get.call_count == 2
    first_args, first_kwargs = get.call_args_list[0]
    assert first_args[0] == f"{whatsapp._GRAPH_ENDPOINT}/{whatsapp._API_VERSION}/12345"
    assert first_kwargs["headers"]["Authorization"] == "Bearer test-access-token"
    assert first_kwargs["timeout"] == 15

    second_args, second_kwargs = get.call_args_list[1]
    assert second_args[0] == f"{whatsapp._GRAPH_ENDPOINT}/{whatsapp._API_VERSION}/67890/message_templates"
    assert second_kwargs["params"]["name"] == "login_code"
    assert second_kwargs["headers"]["Authorization"] == "Bearer test-access-token"
    assert second_kwargs["timeout"] == 15


def test_graph_constants_match_whatsapp_module():
    assert check.GRAPH_BASE == f"{whatsapp._GRAPH_ENDPOINT}/{whatsapp._API_VERSION}"
