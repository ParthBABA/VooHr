"""Outbound email for OTP delivery via the Brevo Transactional Email API.

Configuration is read from the environment:

  BREVO_API_KEY      — Brevo v3 API key (required; starts with "xkeysib-")
  BREVO_SENDER_EMAIL — verified Brevo sender address (required)
  BREVO_SENDER_NAME  — display name used as the email sender (default "VooVr")

Emails are sent with the existing `requests` dependency to
POST https://api.brevo.com/v3/smtp/email (no extra SDK).

send_otp_email never raises — it logs and returns False so route handlers can
respond cleanly. Every failure is logged server-side with a `email_failed=`
category and the Brevo HTTP status + response body so the root cause is
identifiable in the logs. The API key is never logged.
"""

import base64
import logging
import os
import re
from datetime import datetime, timedelta, timezone

import requests

logger = logging.getLogger(__name__)

try:
    from zoneinfo import ZoneInfo
except ImportError:
    from backports.zoneinfo import ZoneInfo

BREVO_API_URL = "https://api.brevo.com/v3/smtp/email"
OTP_SUBJECT = "Your VooVr verification code"

# Bare-address check (rejects formats like "Name<email@example.com>").
_SENDER_RE = re.compile(r"^[^<>\s]+@[^<>\s]+\.[^<>\s]+$")

DEFAULT_TIMEZONE = os.environ.get("DEFAULT_TIMEZONE", "Asia/Kolkata")


def format_local(dt: datetime, tzname: str | None = None) -> str:
    """Format a UTC datetime in the given IANA timezone.
    
    Returns: "Sunday, 11 Oct · 2:08 PM IST" (localized with timezone abbrev)
    Falls back to UTC on any error.
    """
    if dt is None:
        return "time to be confirmed"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    
    tzname = tzname or DEFAULT_TIMEZONE
    try:
        tz = ZoneInfo(tzname)
    except Exception:
        tz = timezone.utc
    
    local_dt = dt.astimezone(tz)
    # Format: "Sunday, 11 Oct · 2:08 PM IST"
    # Note: %Z may be empty on some platforms, so we use the IANA name's common abbreviation
    tz_abbrev = local_dt.strftime("%Z") or tzname.split("/")[-1].upper()
    return local_dt.strftime(f"%A, %d %b · %I:%M %p {tz_abbrev}").lstrip("0").replace(" 0", " ")


def _profile_avatar_headers() -> dict:
    """Best-effort sender-avatar header for Gmail-style clients.

    There is no SMTP standard for sender avatars; this ships the VooVr icon as
    a small base64 data-URI header so clients/plug-ins that honour it can
    render it. Returns {} when the asset is unavailable so sends never fail.
    """
    try:
        path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)),
            "static",
            "voovr-icon-sm.png",
        )
        with open(path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        data_uri = f"data:image/png;base64,{b64}"
        return {"X-VooVr-Profile-Image": data_uri} if len(data_uri) < 8000 else {}
    except Exception:
        return {}


def _site_base_url() -> str:
    """Base URL for site links in email templates.

    Prefers CLIENT_URL (the app's real frontend base — set in .env / prod env),
    falls back to SITE_URL, then to the request host when we're inside a Flask
    request. Returns "" if none is available.
    """
    base = (os.environ.get("CLIENT_URL") or os.environ.get("SITE_URL") or "").strip()
    if not base:
        try:
            from flask import request

            base = request.host_url.rstrip("/")
        except Exception:
            base = ""
    return base.rstrip("/")


def _email_footer() -> str:
    base = _site_base_url()
    policy_url = f"{base}/privacy" if base else "/privacy"
    terms_url = f"{base}/terms" if base else "/terms"
    return (
        "<hr style=\"border:none;border-top:1px solid #333;margin:24px 0;\">"
        "<p style=\"font-size:0.75rem;color:#888;\">"
        "This email was sent because you have an account with VooVr. "
        f"<a href=\"{policy_url}\" style=\"color:#aaa;\">View our Privacy Policy</a> | "
        f"<a href=\"{terms_url}\" style=\"color:#aaa;\">Terms of Service</a>"
        "</p>"
        "<p style=\"font-size:0.75rem;color:#888;\">"
        "Questions? Contact us at <a href=\"mailto:voovrhr@gmail.com\" style=\"color:#aaa;\">voovrhr@gmail.com</a>"
        "</p>"
    )

def _otp_html(otp: str) -> str:
    return (
        "<p>Use the following code to verify your email:</p>"
        f"<h2 style=\"letter-spacing:4px\">{otp}</h2>"
        "<p>This code expires in 10 minutes. If you didn't request it, "
        "you can safely ignore this email.</p>"
        + _email_footer()
    )


def _brevo_error_message(resp) -> str:
    """Best-effort extract of Brevo's human-readable error detail. Brevo never
    echoes the API key in the response body, so this is safe to log."""
    try:
        data = resp.json()
        message = data.get("message")
        code = data.get("code")
        if message:
            return f"message={message} code={code}"
    except Exception:
        pass
    return (resp.text or "")[:300]


def _send_via_brevo(to_email: str, otp: str) -> bool:
    api_key = os.environ.get("BREVO_API_KEY", "")
    sender_email = os.environ.get("BREVO_SENDER_EMAIL", "")
    sender_name = os.environ.get("BREVO_SENDER_NAME", "VooVr")

    if not api_key or not sender_email:
        logger.error(
            "email_failed=missing_config recipient=%s api_key_set=%s sender_email_set=%s",
            to_email,
            bool(api_key),
            bool(sender_email),
        )
        return False

    if not _SENDER_RE.match(sender_email):
        logger.error(
            "email_failed=invalid_sender_format recipient=%s sender=%s "
            "(expected a bare address like user@example.com)",
            to_email,
            sender_email,
        )
        return False

    payload = {
        "sender": {"email": sender_email, "name": sender_name},
        "replyTo": {"email": "voovrhr@gmail.com", "name": "VooVr"},
        "to": [{"email": to_email}],
        "subject": OTP_SUBJECT,
        "htmlContent": _otp_html(otp),
        "headers": _profile_avatar_headers(),
    }

    try:
        resp = requests.post(
            BREVO_API_URL,
            headers={
                "api-key": api_key,
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=15,
        )
    except requests.Timeout:
        logger.error(
            "email_failed=timeout recipient=%s url=%s timeout=15",
            to_email,
            BREVO_API_URL,
        )
        return False
    except requests.RequestException as exc:
        logger.error(
            "email_failed=network recipient=%s url=%s error=%s",
            to_email,
            BREVO_API_URL,
            exc,
        )
        return False

    if resp.status_code == 401:
        logger.error(
            "email_failed=invalid_api_key status=401 recipient=%s body=%s",
            to_email,
            _brevo_error_message(resp),
        )
        return False
    if resp.status_code == 403:
        logger.error(
            "email_failed=unauthorized_sender status=403 recipient=%s sender=%s body=%s",
            to_email,
            sender_email,
            _brevo_error_message(resp),
        )
        return False
    if resp.status_code == 429:
        logger.warning(
            "email_failed=rate_limited status=429 recipient=%s body=%s",
            to_email,
            _brevo_error_message(resp),
        )
        return False
    if resp.status_code >= 500:
        logger.error(
            "email_failed=brevo_server_error status=%s recipient=%s body=%s",
            resp.status_code,
            to_email,
            _brevo_error_message(resp),
        )
        return False
    if not resp.ok:
        logger.error(
            "email_failed=api_error status=%s recipient=%s body=%s",
            resp.status_code,
            to_email,
            _brevo_error_message(resp),
        )
        return False

    try:
        message_id = resp.json().get("messageId")
    except Exception:
        message_id = "n/a"
    logger.info(
        "email_sent provider=brevo status=%s recipient=%s message_id=%s",
        resp.status_code,
        to_email,
        message_id,
    )
    return True


def send_otp_email(to_email: str, otp: str) -> bool:
    """Send an OTP email. Returns True on success, False on any failure."""
    try:
        return _send_via_brevo(to_email, otp)
    except Exception:
        logger.exception("email_failed=unexpected_exception recipient=%s", to_email)
        return False


def send_new_signin_alert(
    to_email: str, first_name: str, device_label: str, location_text: str, when_utc
) -> bool:
    """Send a new-sign-in security alert via Brevo. Never raises."""
    try:
        api_key = os.environ.get("BREVO_API_KEY", "")
        sender_email = os.environ.get("BREVO_SENDER_EMAIL", "")
        if not api_key or not sender_email or not _SENDER_RE.match(sender_email):
            logger.error(
                "email_failed=new_signin_missing_config recipient=%s",
                to_email,
            )
            return False

        when = when_utc
        if isinstance(when, datetime):
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            when = when.astimezone(timezone.utc).strftime("%d %b %Y, %I:%M %p UTC")
        else:
            when = str(when_utc)

        payload = {
            "sender": {
                "email": sender_email,
                "name": os.environ.get("BREVO_SENDER_NAME", "VooVr"),
            },
            "replyTo": {"email": "voovrhr@gmail.com", "name": "VooVr"},
            "to": [{"email": to_email}],
            "subject": "New sign-in to your VooVr account",
            "htmlContent": (
                f"<p>Hi {_escape_html(first_name)},</p>"
                "<p>We noticed a new sign-in to your VooVr account.</p>"
                f"<p><strong>Device:</strong> {_escape_html(device_label)}<br>"
                f"<strong>Approx. location:</strong> {_escape_html(location_text)}<br>"
                f"<strong>Time:</strong> {_escape_html(when)}</p>"
                "<p>If this was you, there's nothing to do. If it wasn't, please "
                "sign in, go to Settings &gt; Security, and use <strong>Sign out "
                "all other devices</strong>, then change your password.</p>"
                + _email_footer()
            ),
            "headers": _profile_avatar_headers(),
        }
        response = requests.post(
            BREVO_API_URL,
            headers={
                "api-key": api_key,
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=15,
        )
        if not response.ok:
            logger.error(
                "email_failed=new_signin status=%s recipient=%s body=%s",
                response.status_code,
                to_email,
                _brevo_error_message(response),
            )
            return False
        logger.info("email_sent provider=brevo kind=new_signin recipient=%s", to_email)
        return True
    except Exception:
        logger.exception("email_failed=new_signin_unexpected recipient=%s", to_email)
        return False


def _manager_invite_html(org_name: str, invite_link: str) -> str:
    return (
        "<p>You've been invited by an admin to join <strong>"
        + _escape_html(org_name)
        + "</strong> on VooVr as a <strong>Manager</strong>.</p>"
        "<p>Click the button below to accept your invitation and set up your "
        "account:</p>"
        f"<p style=\"margin:24px 0;\"><a href=\"{invite_link}\" "
        "style=\"background:#f5b301;color:#121212;text-decoration:none;"
        "padding:12px 22px;border-radius:8px;font-weight:600;display:inline-block;\">"
        "Accept Invitation</a></p>"
        "<p>This link expires in 7 days. If you didn't expect this invite, you "
        "can safely ignore this email.</p>"
        + _email_footer()
    )


def _escape_html(value: str) -> str:
    return (value or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def send_manager_invite_email(to_email: str, org_name: str, invite_link: str) -> bool:
    """Send a manager-invitation email via Brevo (reuses _send_via_brevo).

    Returns True on success, False on any failure.  A separate subject/html
    template from the OTP path — literally mirrors its structure while leaving
    the OTP code path untouched.
    """
    api_key = os.environ.get("BREVO_API_KEY", "")
    sender_email = os.environ.get("BREVO_SENDER_EMAIL", "")
    if not api_key or not sender_email:
        logger.error(
            "email_failed=missing_config recipient=%s api_key_set=%s sender_email_set=%s",
            to_email,
            bool(api_key),
            bool(sender_email),
        )
        return False
    if not _SENDER_RE.match(sender_email):
        logger.error(
            "email_failed=invalid_sender_format recipient=%s sender=%s",
            to_email,
            sender_email,
        )
        return False

    payload = {
        "sender": {
            "email": sender_email,
            "name": os.environ.get("BREVO_SENDER_NAME", "VooVr"),
        },
        "replyTo": {"email": "voovrhr@gmail.com", "name": "VooVr"},
        "to": [{"email": to_email}],
        "subject": "You've been invited to VooVr as a Manager",
        "htmlContent": _manager_invite_html(org_name, invite_link),
        "headers": _profile_avatar_headers(),
    }

    try:
        resp = requests.post(
            BREVO_API_URL,
            headers={
                "api-key": api_key,
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=15,
        )
    except requests.Timeout:
        logger.error(
            "email_failed=timeout recipient=%s url=%s", to_email, BREVO_API_URL
        )
        return False
    except requests.RequestException as exc:
        logger.error(
            "email_failed=network recipient=%s url=%s error=%s",
            to_email,
            BREVO_API_URL,
            exc,
        )
        return False

    if not resp.ok:
        logger.error(
            "email_failed=api_error status=%s recipient=%s body=%s",
            resp.status_code,
            to_email,
            _brevo_error_message(resp),
        )
        return False

    logger.info(
        "email_sent provider=brevo status=%s recipient=%s kind=manager_invite",
        resp.status_code,
        to_email,
    )
    return True


# Stage-specific subject / intro lines for meeting-reminder emails. The tone
# escalates as the meeting nears: a heads-up tomorrow, an urgent line within
# the hour, and a same-day nudge on the day itself.
_REMINDER_STAGE_SUBJECT = {
    "upcoming_24h": "VooVr · Heads-up: {employee}'s meeting is coming up",
    "soon_1h": "VooVr · Starting soon — {employee}'s meeting is within the hour",
    "day_of": "VooVr · Today's meeting with {employee}",
}

_REMINDER_STAGE_INTRO = {
    "upcoming_24h": (
        "A quick heads-up: you have a meeting with <strong>{employee}</strong> "
        "coming up."
    ),
    "soon_1h": (
        "Your meeting with <strong>{employee}</strong> is about to start."
    ),
    "day_of": (
        "Just a reminder — <strong>{employee}</strong>'s meeting with you is "
        "scheduled for today."
    ),
}


def _format_meeting_time(meeting_time, tzname: str | None = None) -> str:
    """Human-readable meeting time for email bodies in the given timezone.
    
    Falls back to UTC formatting if timezone is invalid or not provided."""
    if meeting_time is None:
        return "time to be confirmed"
    if meeting_time.tzinfo is None:
        meeting_time = meeting_time.replace(tzinfo=timezone.utc)
    
    if tzname:
        return format_local(meeting_time, tzname)
    
    # Fallback to UTC
    label = meeting_time.strftime("%A, %B %d · %I:%M %p").strip()
    if meeting_time.utcoffset() == timedelta(0):
        label += " (UTC)"
    return label


def _reminder_html(
    employee_name: str,
    meeting_time,
    items_summaries: list,
    stage: str,
    tzname: str | None = None,
) -> str:
    intro = _REMINDER_STAGE_INTRO.get(
        stage, _REMINDER_STAGE_INTRO["day_of"]
    ).format(employee=_escape_html(employee_name or "your colleague"))
    when = _format_meeting_time(meeting_time, tzname)
    base = _site_base_url()
    meeting_url = f"{base}/meeting-tracker" if base else "/meeting-tracker"

    items_html = ""
    if items_summaries:
        items_html = "<p><b>Open commitments & follow-ups:</b></p><ul>" + "".join(
            f"<li>{_escape_html(s)}</li>" for s in items_summaries
        ) + "</ul>"

    return (
        "<p>" + intro + "</p>"
        f"<p><b>Scheduled:</b> {_escape_html(when)}</p>"
        + items_html
        + f"<p style=\"margin:24px 0;\"><a href=\"{meeting_url}\" "
        "style=\"background:#f5b301;color:#121212;text-decoration:none;"
        "padding:12px 22px;border-radius:8px;font-weight:600;display:inline-block;\">"
        "Open Meeting Tracker</a></p>"
        "<p>You're receiving this because you scheduled this meeting in VooVr. "
        "You can turn these emails off anytime in Settings &rarr; Notifications.</p>"
        + _email_footer()
    )


def send_reminder_email(
    to_email: str,
    employee_name: str,
    meeting_time,
    items_summaries: list,
    stage: str,
    tzname: str | None = None,
) -> bool:
    """Send a meeting-reminder email via Brevo (mirrors the manager-invite
    pattern: same config guard, same POST, own subject/html per stage).

    Brevo is the email fallback when Gmail is not connected or fails; routine
    meeting reminders are not delivered over WhatsApp.

    items_summaries is a list of strings (may be empty). Each string is an
    already-formatted summary like "commitment pending: ship the handoff notes".

    Returns True on success, False on any failure — never raises.
    """
    api_key = os.environ.get("BREVO_API_KEY", "")
    sender_email = os.environ.get("BREVO_SENDER_EMAIL", "")
    if not api_key or not sender_email:
        logger.error(
            "email_failed=missing_config recipient_set=%s kind=meeting_reminder "
            "api_key_set=%s sender_email_set=%s",
            bool(to_email),
            bool(api_key),
            bool(sender_email),
        )
        return False
    if not _SENDER_RE.match(sender_email):
        logger.error(
            "email_failed=invalid_sender_format recipient_set=%s sender=%s",
            bool(to_email),
            sender_email,
        )
        return False

    subject = _REMINDER_STAGE_SUBJECT.get(
        stage, _REMINDER_STAGE_SUBJECT["day_of"]
    ).format(employee=employee_name or "your colleague")

    payload = {
        "sender": {
            "email": sender_email,
            "name": os.environ.get("BREVO_SENDER_NAME", "VooVr"),
        },
        "replyTo": {"email": "voovrhr@gmail.com", "name": "VooVr"},
        "to": [{"email": to_email}],
        "subject": subject,
        "htmlContent": _reminder_html(employee_name, meeting_time, items_summaries, stage, tzname),
        "headers": _profile_avatar_headers(),
    }

    try:
        resp = requests.post(
            BREVO_API_URL,
            headers={
                "api-key": api_key,
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=15,
        )
    except requests.Timeout:
        logger.error(
            "email_failed=timeout recipient_set=%s url=%s kind=meeting_reminder",
            bool(to_email),
            BREVO_API_URL,
        )
        return False
    except requests.RequestException as exc:
        logger.error(
            "email_failed=network recipient_set=%s url=%s error=%s",
            bool(to_email),
            BREVO_API_URL,
            exc,
        )
        return False

    if not resp.ok:
        logger.error(
            "email_failed=api_error status=%s recipient_set=%s kind=meeting_reminder body=%s",
            resp.status_code,
            bool(to_email),
            _brevo_error_message(resp),
        )
        return False

    logger.info(
        "email_sent provider=brevo status=%s recipient_set=%s kind=meeting_reminder stage=%s",
        resp.status_code,
        bool(to_email),
        stage,
    )
    return True

def send_support_email(reply_to: str, topic: str, subject: str, message: str, attachments: list = None) -> bool:
    """Send a contact form submission to the support inbox.
    
    attachments: list of dicts with 'name' and 'content' (base64 encoded string)
    """
    api_key = os.environ.get("BREVO_API_KEY", "")
    sender_email = os.environ.get("BREVO_SENDER_EMAIL", "")
    
    # [CONFIRM: support email] Support inbox address
    support_inbox = "support@voohr.example.com"
    
    if not api_key or not sender_email:
        logger.error(
            "email_failed=missing_config type=support_contact sender_email_set=%s",
            bool(sender_email)
        )
        return False
        
    safe_topic = _escape_html(topic)
    safe_reply_to = _escape_html(reply_to)
    safe_subject = _escape_html(subject) if subject else "(No subject)"
    
    # Very basic text to HTML: replace newlines with <br>
    safe_message = _escape_html(message).replace("\n", "<br>")
    
    html_content = (
        f"<h2>New Support Request</h2>"
        f"<p><strong>From:</strong> {safe_reply_to}</p>"
        f"<p><strong>Topic:</strong> {safe_topic}</p>"
        f"<p><strong>Subject:</strong> {safe_subject}</p>"
        f"<hr>"
        f"<p>{safe_message}</p>"
    )
    
    payload = {
        "sender": {"email": sender_email, "name": "VooHr Contact Form"},
        "replyTo": {"email": reply_to},
        "to": [{"email": support_inbox}],
        "subject": f"Support: {safe_topic} - {safe_subject}",
        "htmlContent": html_content
    }
    
    if attachments:
        payload["attachment"] = attachments
        
    try:
        resp = requests.post(
            BREVO_API_URL,
            headers={
                "api-key": api_key,
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=15,
        )
    except Exception as exc:
        logger.error("email_failed=network type=support_contact error=%s", exc)
        return False
        
    if resp.status_code >= 400:
        logger.error(
            "email_failed=brevo_error type=support_contact status=%s body=%s",
            resp.status_code,
            _brevo_error_message(resp)
        )
        return False
        
    return True
