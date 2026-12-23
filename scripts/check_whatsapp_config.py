"""Read-only diagnostics for the configured WhatsApp Cloud API number."""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv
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


def _redact(value, token):
    text = str(value)
    return text.replace(token, "[REDACTED]") if token else text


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
        f"code={_redact(code, token)} "
        f"subcode={_redact(subcode, token)} "
        f"message={_redact(message, token)}"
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
        print(f"{field}: {_redact(value, token)}")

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
            f"status is {_redact(status or 'missing', token)} (must be CONNECTED)"
        )
    if name_status.upper() != "APPROVED":
        blockers.append(
            "name_status is "
            f"{_redact(name_status or 'missing', token)} (must be APPROVED)"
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

    actual_status = _redact(template.get("status") or "not returned", token)
    actual_language = _redact(template.get("language") or "not returned", token)
    category = _redact(template.get("category") or "not returned", token)
    language = _redact(language, token)
    language_match = actual_language == language
    print(
        "OTP template: FOUND; "
        f"status={actual_status} (must be APPROVED); "
        f"language={actual_language} "
        f"({'matches' if language_match else 'does not match'} {language}); "
        f"category={category} (should be AUTHENTICATION)"
    )
    return True


def main():
    load_dotenv()
    token = os.environ.get("WHATSAPP_ACCESS_TOKEN", "").strip()
    phone_number_id = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "").strip()
    missing = [
        name
        for name, value in (
            ("WHATSAPP_ACCESS_TOKEN", token),
            ("WHATSAPP_PHONE_NUMBER_ID", phone_number_id),
        )
        if not value
    ]
    if missing:
        for name in missing:
            print(f"{name} is missing.", file=sys.stderr)
        return 2

    response = _get(
        f"{GRAPH_BASE}/{phone_number_id}",
        token=token,
        params={"fields": PHONE_FIELDS},
    )
    if response is None:
        return 1

    number_data = _response_data(response)
    _report_number(number_data, token)

    waba_id = os.environ.get("WHATSAPP_BUSINESS_ACCOUNT_ID", "").strip()
    template_name = os.environ.get("WHATSAPP_OTP_TEMPLATE_NAME", "").strip()
    language = os.environ.get("WHATSAPP_OTP_LANG", "").strip()
    if not (waba_id and template_name and language):
        print(
            "OTP template: NOT CONFIGURED, OTP falls back to plain text and "
            "will fail outside the 24h window"
        )
        return 0

    return 0 if _report_template(waba_id, template_name, language, token) else 1


if __name__ == "__main__":
    raise SystemExit(main())
