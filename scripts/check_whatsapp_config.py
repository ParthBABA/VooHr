"""Read-only-by-default WhatsApp Cloud API and inbound webhook diagnostics.

Checks the sender phone-number verdict and OTP template (as before) plus
webhook/inbound readiness: placeholder guard, WABA token access, phone-number
ownership, app subscription, webhook env vars, and an optional public webhook
handshake self-test. Only ``--subscribe`` performs a write (one POST to Meta's
``subscribed_apps`` endpoint); every other request is a GET.
"""

import argparse
import os
import re
import sys
from pathlib import Path

from dotenv import find_dotenv, load_dotenv
import requests


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from whatsapp import _API_VERSION, _GRAPH_ENDPOINT


GRAPH_BASE = f"{_GRAPH_ENDPOINT}/{_API_VERSION}"
PHONE_FIELDS = (
    "display_phone_number,verified_name,status,name_status,quality_rating,"
    "code_verification_status,platform_type,throughput"
)
TIMEOUT = 15
SELF_TEST_CHALLENGE = "12345"
SELF_TEST_PATH = "/api/whatsapp/webhook"
PLACEHOLDER_VARS = (
    "WHATSAPP_ACCESS_TOKEN",
    "WHATSAPP_BUSINESS_ACCOUNT_ID",
    "WHATSAPP_PHONE_NUMBER_ID",
)
PHONE_LIST_FIELDS = "id,display_phone_number,verified_name,status"
EXPECTED_WABA_TYPE = "WhatsAppBusinessAccount"
WRONG_WABA_TYPE_GUIDANCE = (
    "In Meta Dashboard > WhatsApp > API Setup copy "
    "'WhatsApp Business Account ID' (not the App ID)."
)
SKIP_REASON = "WHATSAPP_BUSINESS_ACCOUNT_ID is not a WhatsApp Business Account"
REMINDER_NOTE = (
    "Also confirm in Meta Dashboard > WhatsApp > Configuration that the "
    "callback URL is saved and the `messages` field is subscribed "
    "(this cannot be read via API here)."
)


def _redact(value, token):
    text = str(value)
    return text.replace(token, "[REDACTED]") if token else text


def _redact_secrets(value, token=None):
    """Scrub any configured token/app secret/verify token from dynamic text."""
    secrets = set()
    for candidate in (
        token,
        os.environ.get("WHATSAPP_ACCESS_TOKEN"),
        os.environ.get("WHATSAPP_APP_SECRET"),
        os.environ.get("WHATSAPP_VERIFY_TOKEN"),
    ):
        if candidate:
            secrets.add(str(candidate))
            if str(candidate).strip():
                secrets.add(str(candidate).strip())
    text = str(value)
    for secret in sorted(secrets, key=len, reverse=True):
        if secret:
            text = text.replace(secret, "[REDACTED]")
    return " ".join(text.split())


def _dotenv_key_counts(path) -> dict:
    counts = {}
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.readlines()
    except OSError:
        return counts
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export "):].lstrip()
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*=", stripped)
        if match:
            key = match.group(1)
            counts[key] = counts.get(key, 0) + 1
    return counts


def _warn_dotenv_issues() -> None:
    path = find_dotenv()
    if not path:
        return
    counts = _dotenv_key_counts(path)
    for key, count in sorted(counts.items()):
        if key.startswith("WHATSAPP_") and count > 1:
            print(f"WARN: {key} appears {count} times in .env; the last one wins")
    if "WABA_ID" in counts:
        print(
            "WARN: WABA_ID is not used by VooVr; "
            "the variable is WHATSAPP_BUSINESS_ACCOUNT_ID"
        )


def _response_data(response):
    try:
        data = response.json()
    except (ValueError, requests.RequestException):
        return {}
    return data if isinstance(data, dict) else {}


def _error_hint(code):
    if str(code) == "190":
        return "Check that WHATSAPP_ACCESS_TOKEN is valid and has not expired."
    if str(code) == "100":
        return "Check that WHATSAPP_PHONE_NUMBER_ID or the WABA ID is correct."
    return "Check the Meta app, permissions, and requested account or object ID."


def _report_http_error(response, token):
    data = _response_data(response)
    error = data.get("error") if isinstance(data.get("error"), dict) else {}
    code = error.get("code", "unknown")
    subcode = error.get("error_subcode", "none")
    message = error.get("message", "No error message returned.")
    print(
        "Meta API error: "
        f"code={_redact_secrets(code, token)} "
        f"subcode={_redact_secrets(subcode, token)} "
        f"message={_redact_secrets(message, token)}"
    )
    print(f"Hint: {_error_hint(code)}")


def _get(url, *, token, params=None):
    try:
        response = requests.get(
            url,
            headers={"Authorization": f"Bearer {token}"},
            params=params,
            timeout=TIMEOUT,
        )
    except requests.RequestException as exc:
        print(f"Meta API request failed ({type(exc).__name__}). Check network access.")
        return None

    if response.status_code >= 400:
        _report_http_error(response, token)
        return None
    return response


def _report_number(data, token):
    for field in (
        "display_phone_number",
        "verified_name",
        "status",
        "name_status",
        "quality_rating",
    ):
        value = data.get(field) or "not returned"
        print(f"{field}: {_redact_secrets(value, token)}")

    verified_name = str(data.get("verified_name") or "")
    display_number = str(data.get("display_phone_number") or "")
    if "test" in verified_name.casefold() or display_number.startswith("+1 555"):
        print("VERDICT: TEST NUMBER")
        print(
            "Warning: Test numbers can only message recipients added to the "
            "allowed list in API Setup. Other numbers will fail with error 131030."
        )
        return

    status = str(data.get("status") or "")
    name_status = str(data.get("name_status") or "")
    if status.upper() == "CONNECTED" and name_status.upper() == "APPROVED":
        print("VERDICT: PRODUCTION NUMBER")
        return

    blockers = []
    if status.upper() != "CONNECTED":
        blockers.append(
            f"status is {_redact_secrets(status or 'missing', token)} (must be CONNECTED)"
        )
    if name_status.upper() != "APPROVED":
        blockers.append(
            "name_status is "
            f"{_redact_secrets(name_status or 'missing', token)} (must be APPROVED)"
        )
    print(f"VERDICT: PRODUCTION NUMBER, NOT READY ({'; '.join(blockers)})")


def _report_template(waba_id, template_name, language, token):
    response = _get(
        f"{GRAPH_BASE}/{waba_id}/message_templates",
        token=token,
        params={
            "name": template_name,
            "fields": "name,status,language,category",
        },
    )
    if response is None:
        return False

    data = _response_data(response)
    templates = data.get("data")
    if not isinstance(templates, list):
        templates = []
    template = next(
        (
            item
            for item in templates
            if isinstance(item, dict) and item.get("name") == template_name
        ),
        None,
    )
    if template is None:
        print("OTP template: NOT FOUND")
        return True

    actual_status = _redact_secrets(template.get("status") or "not returned", token)
    actual_language = _redact_secrets(template.get("language") or "not returned", token)
    category = _redact_secrets(template.get("category") or "not returned", token)
    language = _redact_secrets(language, token)
    language_match = actual_language == language
    print(
        "OTP template: FOUND; "
        f"status={actual_status} (must be APPROVED); "
        f"language={actual_language} "
        f"({'matches' if language_match else 'does not match'} {language}); "
        f"category={category} (should be AUTHENTICATION)"
    )
    return True


def _looks_bad_value(raw: str) -> bool:
    return (
        not raw
        or "<" in raw
        or ">" in raw
        or any(ch.isspace() for ch in raw)
    )


def _graph_get(url, token, params=None):
    """Read-only GET returning ``(data, status_code, error_info)``.

    Never prints URLs, tokens, or raw response bodies. ``error_info`` is a dict
    with ``code`` (and ``network`` for transport failures) on failure.
    """
    kwargs = {
        "headers": {"Authorization": f"Bearer {token}"},
        "timeout": TIMEOUT,
    }
    if params is not None:
        kwargs["params"] = params
    try:
        response = requests.get(url, **kwargs)
    except requests.RequestException as exc:
        return None, None, {"network": type(exc).__name__}

    data = _response_data(response)
    error = data.get("error") if isinstance(data.get("error"), dict) else None
    if response.status_code >= 400 or error is not None:
        code = (error or {}).get("code", response.status_code)
        return None, response.status_code, {"code": code}
    return data, response.status_code, None


def _check_waba_identity(waba_id, token) -> dict:
    """Check that WHATSAPP_BUSINESS_ACCOUNT_ID is really a WABA, via metadata."""
    data, _status, error = _graph_get(
        f"{GRAPH_BASE}/{waba_id}",
        token,
        params={"fields": "id,name", "metadata": 1},
    )
    if error is not None or data is None:
        return {
            "ok": False,
            "fail_message": f"Token + WABA access: FAIL - {_graph_error_hint(error)}",
            "skip_reason": "WABA reachability check failed",
        }

    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    obj_type = metadata.get("type")
    safe_name = _redact_secrets(data.get("name") or "unnamed", token)
    if obj_type is None or obj_type == EXPECTED_WABA_TYPE:
        return {"ok": True, "name": safe_name}

    safe_type = _redact_secrets(obj_type, token)
    message = (
        "Token + WABA access: FAIL - WHATSAPP_BUSINESS_ACCOUNT_ID points to a "
        f"{safe_type} ({safe_name}), not a WhatsApp Business Account. "
        f"{WRONG_WABA_TYPE_GUIDANCE}"
    )
    app_id = metadata.get("app_id") or data.get("app_id")
    if obj_type == "Application" or (
        app_id is not None and str(app_id) == str(waba_id)
    ):
        safe_app_id = _redact_secrets(app_id or waba_id, token)
        message += f" The same numeric ID ({safe_app_id}) is the Meta App's own ID."
    return {"ok": False, "fail_message": message, "skip_reason": SKIP_REASON}


def _graph_error_hint(info) -> str:
    info = info or {}
    if info.get("network"):
        return f"Meta API request failed ({info['network']}); check network access"
    code = info.get("code", "unknown")
    safe_code = str(code) if str(code).isdigit() else "unknown"
    if safe_code == "190":
        return (
            "token invalid or expired: create a System User token "
            "(Meta error code=190)"
        )
    if safe_code in ("100", "200"):
        return (
            "token has no access to this WABA ID: grant the System User access "
            f"to this WhatsApp Business Account (Meta error code={safe_code})"
        )
    return (
        f"Meta API returned error code={safe_code}; check token permissions "
        "and WABA ID"
    )


def _data_list(data) -> list:
    items = (data or {}).get("data")
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _check_subscribed_apps(waba_id, token) -> bool:
    data, _status, error = _graph_get(
        f"{GRAPH_BASE}/{waba_id}/subscribed_apps", token
    )
    if error is not None or data is None:
        print(f"App subscribed to WABA: FAIL - {_graph_error_hint(error)}")
        return False
    apps = _data_list(data)
    if not apps:
        print(
            "App subscribed to WABA: FAIL - incoming messages will never reach "
            "the webhook; run with --subscribe"
        )
        return False
    names = []
    for app in apps:
        nested = app.get("app") if isinstance(app.get("app"), dict) else {}
        name = app.get("name") or nested.get("name") or app.get("id") or "unnamed"
        names.append(_redact_secrets(name, token))
    print(
        "App subscribed to WABA: OK - subscribed apps: "
        + (", ".join(n for n in names if n) or "unnamed")
    )
    return True


def _subscribe_app(waba_id, token) -> bool:
    try:
        response = requests.post(
            f"{GRAPH_BASE}/{waba_id}/subscribed_apps",
            headers={"Authorization": f"Bearer {token}"},
            timeout=TIMEOUT,
        )
    except requests.RequestException as exc:
        print(
            f"Subscribe app (--subscribe): FAIL - success=false - "
            f"Meta request failed ({type(exc).__name__})"
        )
        return False

    data = _response_data(response)
    ok = 200 <= response.status_code < 300 and data.get("success", True) is not False
    if ok:
        print("Subscribe app (--subscribe): OK - success=true")
        return True

    error = data.get("error") if isinstance(data.get("error"), dict) else {}
    raw_code = error.get("code", response.status_code)
    code = str(raw_code) if str(raw_code).isdigit() else "unknown"
    message = _redact_secrets(
        error.get("message") or "app subscription failed", token
    )
    print(
        "Subscribe app (--subscribe): FAIL - success=false - "
        f"Meta error code={code} message={message}"
    )
    return False


def _is_html_response(response, text: str) -> bool:
    headers = getattr(response, "headers", None)
    content_type = headers.get("Content-Type", "") if isinstance(headers, dict) else ""
    lowered = (text or "").lstrip().lower()
    return (
        "text/html" in str(content_type).lower()
        or lowered.startswith("<!doctype html")
        or lowered.startswith("<html")
    )


def _self_test_public_webhook(verify_value: str) -> bool | None:
    """Returns True/False for pass/fail, or None when SKIPPED."""
    public_url = (os.environ.get("WEBHOOK_PUBLIC_URL") or "").strip()
    if not public_url:
        print(
            "Public webhook self-test: SKIPPED - set WEBHOOK_PUBLIC_URL "
            "(for example https://my-domain.com) to test the live callback URL"
        )
        return None
    if not verify_value:
        print(
            "Public webhook self-test: SKIPPED - set WHATSAPP_VERIFY_TOKEN "
            "first so the handshake can be tested"
        )
        return None

    base = public_url.rstrip("/")
    url = base if base.endswith(SELF_TEST_PATH) else f"{base}{SELF_TEST_PATH}"
    params = {
        "hub.mode": "subscribe",
        "hub.verify_token": verify_value,
        "hub.challenge": SELF_TEST_CHALLENGE,
    }
    try:
        response = requests.get(url, params=params, timeout=TIMEOUT)
    except requests.RequestException as exc:
        print(
            "Public webhook self-test: FAIL - server not reachable over valid "
            f"HTTPS ({type(exc).__name__})"
        )
        return False

    status = response.status_code if isinstance(response.status_code, int) else 0
    text = getattr(response, "text", None)
    if not isinstance(text, str):
        content = getattr(response, "content", None)
        text = content.decode("utf-8", errors="replace") if isinstance(content, bytes) else ""
    is_html = _is_html_response(response, text)

    if status == 200 and text == SELF_TEST_CHALLENGE and not is_html:
        print("Public webhook self-test: OK - live webhook echoed challenge 12345")
        return True
    if status == 403:
        print(
            "Public webhook self-test: FAIL - verify token mismatch, or "
            "WHATSAPP_VERIFY_TOKEN not set on the deployed server / server not restarted"
        )
        return False
    if status == 404:
        print(
            "Public webhook self-test: FAIL - wrong path (route is "
            "/api/whatsapp/webhook) or code not deployed"
        )
        return False
    if status >= 500 or is_html:
        print(
            "Public webhook self-test: FAIL - a proxy/WAF may be blocking Meta "
            f"(HTTP {status})"
        )
        return False
    print(
        f"Public webhook self-test: FAIL - unexpected HTTP {status} or challenge "
        "body (expected 200 with body 12345)"
    )
    return False


def run_inbound_checks(token, waba_id, phone_number_id, *, subscribe=False, waba_identity=None):
    """Run inbound readiness checks 2-6; returns ``(ready, failed)``."""
    results = {}
    identity = (
        waba_identity
        if waba_identity is not None
        else _check_waba_identity(waba_id, token)
    )

    if not identity["ok"]:
        skip_reason = identity.get("skip_reason", SKIP_REASON)
        results["waba"] = False
        results["phone"] = False
        results["subscribed"] = False
        print(identity["fail_message"])
        print(f"Phone number in WABA: SKIPPED - {skip_reason}")
        print(f"App subscribed to WABA: SKIPPED - {skip_reason}")
        if subscribe:
            results["subscribe_action"] = False
            print(f"Subscribe app (--subscribe): SKIPPED - {skip_reason}")
    else:
        results["waba"] = True
        waba_name = identity.get("name") or "unnamed"
        print(f"Token + WABA access: OK - WABA reachable (name={waba_name})")

        data, _status, error = _graph_get(
            f"{GRAPH_BASE}/{waba_id}/phone_numbers",
            token,
            params={"fields": PHONE_LIST_FIELDS},
        )
        if error is not None or data is None:
            results["phone"] = False
            print(f"Phone number in WABA: FAIL - {_graph_error_hint(error)}")
        else:
            match = next(
                (
                    item for item in _data_list(data)
                    if str(item.get("id") or "") == phone_number_id
                ),
                None,
            )
            if match is None:
                results["phone"] = False
                print(
                    "Phone number in WABA: FAIL - wrong ID or number is under a "
                    "different WABA (check WHATSAPP_PHONE_NUMBER_ID for this WABA)"
                )
            else:
                results["phone"] = True
                display = _redact_secrets(
                    match.get("display_phone_number") or "not returned", token
                )
                print(
                    "Phone number in WABA: OK - display_phone_number="
                    f"{display} belongs to this WABA"
                )

        results["subscribed"] = _check_subscribed_apps(waba_id, token)
        if subscribe:
            results["subscribe_action"] = _subscribe_app(waba_id, token)
            results["subscribed"] = _check_subscribed_apps(waba_id, token)

    raw_verify = os.environ.get("WHATSAPP_VERIFY_TOKEN", "")
    verify_value = raw_verify.strip()
    results["verify_token"] = bool(verify_value)
    if not verify_value:
        print(
            "WHATSAPP_VERIFY_TOKEN: FAIL - verify token is empty "
            "(set WHATSAPP_VERIFY_TOKEN to the callback verify token saved in Meta)"
        )
    else:
        print("WHATSAPP_VERIFY_TOKEN: OK - verify token is set")

    raw_secret = os.environ.get("WHATSAPP_APP_SECRET", "")
    results["app_secret"] = bool(raw_secret.strip())
    if not results["app_secret"]:
        print(
            "WHATSAPP_APP_SECRET: FAIL - app secret is empty; webhook POSTs will "
            "be rejected (set WHATSAPP_APP_SECRET)"
        )
    else:
        print("WHATSAPP_APP_SECRET: OK - app secret is set")

    if verify_value and raw_verify != verify_value:
        print(
            "WARNING: WHATSAPP_VERIFY_TOKEN has leading or trailing whitespace "
            "(trim it to keep local and Meta settings identical)"
        )

    results["self_test"] = _self_test_public_webhook(verify_value) is not False

    ready = all(results.values())
    return ready, not ready


def _print_footer(ready: bool) -> None:
    print(REMINDER_NOTE)
    print(f"INBOUND READINESS: {'READY' if ready else 'NOT READY'}")


def _run_legacy_checks(token, phone_number_id, waba_id, *, waba_identity=None) -> bool:
    """Run the existing phone-number verdict and OTP-template checks."""
    response = _get(
        f"{GRAPH_BASE}/{phone_number_id}",
        token=token,
        params={"fields": PHONE_FIELDS},
    )
    phone_ok = response is not None
    if phone_ok:
        _report_number(_response_data(response), token)
    else:
        print("Phone number check failed; see Meta API error above.")

    if waba_identity is not None and not waba_identity["ok"]:
        print(f"OTP template: SKIPPED - {waba_identity.get('skip_reason', SKIP_REASON)}")
        return False

    template_name = os.environ.get("WHATSAPP_OTP_TEMPLATE_NAME", "").strip()
    language = os.environ.get("WHATSAPP_OTP_LANG", "").strip()
    if not (waba_id and template_name and language):
        print(
            "OTP template: NOT CONFIGURED, OTP falls back to plain text and "
            "will fail outside the 24h window"
        )
        return phone_ok

    template_ok = _report_template(waba_id, template_name, language, token)
    return phone_ok and template_ok


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="WhatsApp number, OTP template, and inbound webhook readiness checks."
    )
    parser.add_argument(
        "--subscribe",
        action="store_true",
        help="POST once to subscribe the app to the WABA, then check subscribed_apps.",
    )
    args, _unknown = parser.parse_known_args(argv)
    load_dotenv()
    _warn_dotenv_issues()

    raw_values = {name: os.environ.get(name, "") for name in PLACEHOLDER_VARS}
    bad = [name for name in PLACEHOLDER_VARS if _looks_bad_value(raw_values[name])]
    if bad:
        for name in bad:
            if not raw_values[name] and name in (
                "WHATSAPP_ACCESS_TOKEN",
                "WHATSAPP_PHONE_NUMBER_ID",
            ):
                print(f"{name} is missing.", file=sys.stderr)
            print(
                f"{name}: FAIL: value looks like a placeholder or has spaces "
                "(set a real value with no spaces or <...>)"
            )
        _print_footer(False)
        return 2

    token = raw_values["WHATSAPP_ACCESS_TOKEN"]
    waba_id = raw_values["WHATSAPP_BUSINESS_ACCOUNT_ID"]
    phone_number_id = raw_values["WHATSAPP_PHONE_NUMBER_ID"]

    waba_identity = _check_waba_identity(waba_id, token)
    legacy_ok = _run_legacy_checks(
        token, phone_number_id, waba_id, waba_identity=waba_identity
    )

    print("--- Webhook and inbound readiness ---")
    inbound_ready, inbound_failed = run_inbound_checks(
        token,
        waba_id,
        phone_number_id,
        subscribe=args.subscribe,
        waba_identity=waba_identity,
    )
    _print_footer(inbound_ready)
    if inbound_failed or not legacy_ok:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
