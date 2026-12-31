"""WhatsApp Cloud API inbound webhook + dictation intake channel.

Meta sends an HTTP POST to ``/api/whatsapp/webhook`` whenever someone messages
the app's WhatsApp number. VooVr turns that message into a dictation session
for the linked user's organization:

  * audio  -> downloaded and transcribed via the configured STT provider
              (``recording_device 'whatsapp'``)
  * document (plain text) -> file downloaded, decoded, and used directly as
              the transcript (``recording_device 'whatsapp_document'``,
              ``recording_type 'text'``)
  * document (audio) -> file downloaded and transcribed like voice notes
              (``recording_device 'whatsapp_document'``)
  * document (other) -> politely declined (only .txt and audio attachments
              are supported); no session is created
  * text   -> accepted ONLY if the message is forwarded/frequently_forwarded
              OR starts with a recognised prefix (``/note``, ``/dictate``,
              ``note:``, ``dictate:``). The prefix is stripped and the rest
              becomes the transcript (``recording_device 'whatsapp_text'``).
              Plain greetings, "ok", "hi", Meta's default hello, etc. are
              ignored — no session/notification/activity is created. A short
              help reply is sent instead (rate‑limited to once per 6 h per
              phone).

Flow (mirrors jobs.py's background translation/TTS jobs):

  1. verify the ``X-Hub-Signature-256`` header on the raw request body
  2. rate‑limit per sender phone number (per hour, DB‑backed)
  3. look up the sender in ``db.users`` by the phone blind index
  4. if the message is accepted, mark it read (blue ticks) immediately — no
     acknowledgement message is sent
  5. do the heavy work (download + STT + session insert) on a daemon thread so
     the webhook answers Meta's POST quickly
  6. on completion, create a "session_ready" in‑app notification (same shape
     as translation_ready / audio_ready); this is the only success signal

The GET endpoint handles Meta's subscription‑verification handshake, comparing
``hub.verify_token`` against ``WHATSAPP_VERIFY_TOKEN``.
"""

import hmac
import logging
import os
import re
import threading
from datetime import datetime, timezone

from bson import ObjectId
from flask import Blueprint, Response, jsonify, request

from audit_log import (
    ACTION_WHATSAPP_EMPLOYEE_CONTEXT_SET,
    ACTION_WHATSAPP_SESSION_CREATED,
    log_audit_event,
)
from extensions import check_rate_limit, get_db, record_rate_limit_event
from providers import get_stt_provider
from sessions import MAX_RAW_TEXT_BYTES, _insert_session_doc
from blind_index import blind_index
from whatsapp import (
    download_media,
    mark_read,
    normalize_phone,
    send_message,
    verify_webhook_signature,
)
from whatsapp_employee_context import (
    clear_context,
    get_active_employee,
    resolve_employee,
    set_context,
)

whatsapp_bp = Blueprint("whatsapp", __name__)
logger = logging.getLogger(__name__)

# ── Rate-limit constants for the inbound webhook ───────────────────────
# Per-phone sliding window so a single borrowed/linked number cannot flood the
# STT provider or session store.
_WHATSAPP_INBOUND_MAX = 50      # messages per phone per window
_WHATSAPP_INBOUND_WINDOW = 3600 # 1 hour

# Help‑reply rate‑limit (once per 6 h per phone)
_WHATSAPP_HELP_MAX = 1
_WHATSAPP_HELP_WINDOW = 21600   # 6 hours

_HELP_TEXT = (
    "Hi! Employee set karne ke liye '/employee <name>' bhejiye "
    "(ya '/employee <name>: <note>'), aur khatam karne ke liye '/done'. "
    "Voice note, message ya .txt forward kijiye, ya '/note <text>' likh ke bhejiye — "
    "Isse VooVr me save hoga."
)

_NOTICE_RATE_MAX = 1
_NOTICE_RATE_WINDOW = 60
_NOTICE_SUMMARIES = {
    "not_found": "Could not find a unique active employee for that name. Check the name and try again.",
    "ambiguous": "More than one employee matches that name. Use the full name.",
}

_VERIFY_TOKEN_ENV = "WHATSAPP_VERIFY_TOKEN"

_EMPLOYEE_CMD_RE = re.compile(r"^/employee(?=\s|$)", re.IGNORECASE)
_DONE_CMD_RE = re.compile(r"^/done(?=\s|$)", re.IGNORECASE)
_EMPLOYEE_NAME_MAX = 80
_TEXT_PREFIXES = ("/note", "/dictate", "note:", "dictate:")


def parse_employee_command(raw: str) -> dict | None:
    """Parse ``/employee`` and ``/done`` commands (case-insensitive word).

    Returns ``None`` for other messages, else a dict with ``action`` in
    ``{"clear", "employee", "unresolved"}`` and (for employee/unresolved) a
    ``note`` string. The name is everything before the first ``:`` or line
    break; an empty or >80-character name is treated as unresolved.
    """
    text = (raw or "").strip()
    if not text:
        return None
    if _DONE_CMD_RE.match(text):
        return {"action": "clear"}
    if not _EMPLOYEE_CMD_RE.match(text):
        return None

    rest = text[len("/employee"):].lstrip(" \t")
    sep_index = len(rest)
    for ch in (":", "\n", "\r"):
        idx = rest.find(ch)
        if idx != -1 and idx < sep_index:
            sep_index = idx
    sep = rest[sep_index] if sep_index < len(rest) else ""
    name = rest[:sep_index].strip()
    if sep == ":":
        note = rest[sep_index + 1:].strip()
    else:
        note = rest[sep_index:].strip()

    if not sep and name.casefold() in ("off", "none"):
        return {"action": "clear"}
    if not name or len(name) > _EMPLOYEE_NAME_MAX:
        return {"action": "unresolved", "note": note, "lookup": "not_found"}
    return {"action": "employee", "name": name, "note": note}


def _handle_employee_command(db, user, cmd, msg_ts):
    """Apply a context command synchronously; return ``(text, employee_id, extra)``
    when there is a note to save, else ``None``. Never logs names."""
    if cmd["action"] == "clear":
        clear_context(db, user)
        return None

    if cmd["action"] == "unresolved":
        lookup = cmd.get("lookup", "not_found")
        logger.info("whatsapp_context=unresolved resolved=False status=%s", lookup)
        _notify_employee_unresolved(db, user, lookup)
        note = cmd.get("note") or ""
        if not note:
            return None
        return note, None, {"needs_employee": True, "employee_lookup": lookup}

    status, emp = resolve_employee(db, user, cmd["name"])
    if status != "resolved":
        logger.info("whatsapp_context=unresolved resolved=False status=%s", status)
        _notify_employee_unresolved(db, user, status)
        note = cmd.get("note") or ""
        if not note:
            return None
        return note, None, {"needs_employee": True, "employee_lookup": status}

    ttl = set_context(db, user, emp["_id"], msg_ts)
    log_audit_event(
        db,
        user.get("org_id"),
        user.get("_id"),
        None,
        ACTION_WHATSAPP_EMPLOYEE_CONTEXT_SET,
        "employee",
        emp["_id"],
        None,
        {"ttl_minutes": ttl},
    )
    note = cmd.get("note") or ""
    if not note:
        return None
    return note, emp["_id"], None


def _notify_employee_unresolved(db, user, status: str) -> None:
    """Create one rate-limited in-app notice when ``/employee`` cannot resolve.

    The typed name is never stored or logged; no WhatsApp reply is sent.
    """
    org_id = user["org_id"]
    uid = user["_id"]
    if not isinstance(uid, ObjectId):
        uid = ObjectId(uid)
    key = f"whatsapp_notice:{uid}"
    allowed, _ = check_rate_limit(db, key, _NOTICE_RATE_MAX, _NOTICE_RATE_WINDOW)
    if not allowed:
        return
    db.notifications.insert_one({
        "org_id": org_id,
        "type": "whatsapp_notice",
        "category": "activity",
        "headline": "WhatsApp: employee not set",
        "summary": _NOTICE_SUMMARIES[status],
        "confidence": 0,
        "employee_id": None,
        "recipient_user_id": uid,
        "source_session_id": None,
        "meeting_id": None,
        "detail_key": None,
        "read": False,
        "created_at": _now(),
    })
    record_rate_limit_event(db, key, ttl_seconds=_NOTICE_RATE_WINDOW)


# ── Document-attachment handling ────────────────────────────────────────────
# WhatsApp sends a file attachment as a ``document``-type message. Only plain
# text and audio files get processed; anything else gets a polite decline.
_DOCUMENT_DECODE_ENCODINGS = ("utf-8", "latin-1")


def _is_text_document(mime_type: str, filename: str) -> bool:
    """True for a plain-text file attachment: a ``text/plain`` mime type or a
    ``.txt`` filename (the filename check catches senders whose client reports
    a generic mime type)."""
    mime = (mime_type or "").strip().lower()
    name = (filename or "").strip().lower()
    return mime == "text/plain" or name.endswith(".txt")


def _is_audio_document(mime_type: str) -> bool:
    """True for an audio file sent as a document rather than a WhatsApp voice
    note (audio/mpeg, audio/wav, audio/mp4, audio/ogg, ...)."""
    return (mime_type or "").strip().lower().startswith("audio/")


def _decode_document_bytes(data: bytes) -> str | None:
    """Decode a downloaded document's bytes, falling back from UTF-8 to
    latin-1 so an unexpected encoding never crashes the intake thread."""
    for encoding in _DOCUMENT_DECODE_ENCODINGS:
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return None


def _now() -> datetime:
    return datetime.now(timezone.utc)


@whatsapp_bp.route("/whatsapp/webhook", methods=["GET"])
def webhook_verify():
    """Meta's subscription handshake. Returns the challenge as plain text on
    a matching verify token; otherwise a 403."""
    mode = request.args.get("hub.mode", "")
    token = request.args.get("hub.verify_token", "")
    challenge = request.args.get("hub.challenge", "") or ""
    expected = os.environ.get(_VERIFY_TOKEN_ENV, "").strip()
    if mode == "subscribe" and expected and hmac.compare_digest(token, expected):
        return Response(challenge, status=200, mimetype="text/plain")
    logger.warning(
        "whatsapp_webhook=verify_failed mode=%s token_provided=%s expected_set=%s",
        mode or "missing",
        bool(token),
        bool(expected),
    )
    return Response("Verification failed", status=403, mimetype="text/plain")


@whatsapp_bp.route("/whatsapp/webhook", methods=["POST"])
def webhook_receive():
    """Receive inbound message events from Meta."""
    # Parse JSON first so Werkzeug caches the body; request.get_data() then
    # returns the exact raw bytes needed for the X-Hub-Signature-256 check.
    data = request.get_json(silent=True) or {}
    payload_bytes = request.get_data()
    signature = request.headers.get("X-Hub-Signature-256", "")
    if not verify_webhook_signature(payload_bytes, signature):
        return jsonify({"error": "invalid_signature"}), 403

    if data.get("object") != "whatsapp_business_account":
        return jsonify({"error": "unsupported_object"}), 400

    try:
        db = get_db()
    except Exception:
        logger.exception("whatsapp_webhook=db_unavailable")
        return jsonify({"error": "db_unavailable"}), 503

    for entry in data.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            for msg in value.get("messages") or []:
                _handle_inbound_message(db, msg)

    return jsonify({"status": "ok"}), 200


def _handle_inbound_message(db, msg) -> None:
    """Route a single inbound message: rate-limit, resolve the user,
    decide whether to accept, mark read on acceptance, then dispatch work."""
    sender = msg.get("from") or ""
    phone = normalize_phone(sender)
    if not phone:
        logger.debug("whatsapp_inbound=skipped reason=no_sender")
        return

    phone_hash = blind_index(phone)
    key = f"whatsapp_inbound:{phone_hash}"
    allowed, retry_after = check_rate_limit(db, key, _WHATSAPP_INBOUND_MAX, _WHATSAPP_INBOUND_WINDOW)
    if not allowed:
        send_message(
            phone,
            "You've reached VooVr's message limit — please try again in a little while.",
        )
        logger.warning("whatsapp_inbound=rate_limited phone_set=True retry_after=%s", retry_after)
        return

    user = db.users.find_one({"phone_hash": phone_hash})
    if not user and os.environ.get("WHATSAPP_PHONE_LEGACY_LOOKUP", "true").strip().lower() not in {
        "0", "false", "no", "off",
    }:
        user = db.users.find_one({"phone_number": phone})
    if not user:
        send_message(
            phone,
            "Hi! This number isn't linked to a VooVr account yet. "
            "Open VooVr → Settings → Notifications, verify this WhatsApp "
            "number, and send your dictation again.",
        )
        return

    mtype = msg.get("type")
    accepted = False
    thread_target = None
    thread_args = None
    msg_ts = int(msg.get("timestamp") or 0)
    active_employee_id = get_active_employee(db, user, msg_ts)

    if mtype == "audio":
        media_id = ((msg.get("audio") or {}).get("id") or "").strip()
        mime_type = ((msg.get("audio") or {}).get("mime_type") or "audio/ogg").strip()
        if media_id:
            accepted = True
            stt = get_stt_provider()
            thread_target = _process_voice_note
            thread_args = (db, user, phone, media_id, mime_type, stt, active_employee_id)
    elif mtype == "document":
        document = msg.get("document") or {}
        media_id = (document.get("id") or "").strip()
        mime_type = (document.get("mime_type") or "").strip()
        filename = (document.get("filename") or "").strip()
        if media_id:
            if _is_text_document(mime_type, filename):
                accepted = True
                thread_target = _process_document_text
                thread_args = (db, user, phone, media_id, active_employee_id)
            elif _is_audio_document(mime_type):
                accepted = True
                stt = get_stt_provider()
                thread_target = _process_document_audio
                thread_args = (db, user, phone, media_id, mime_type, stt, active_employee_id)
            else:
                # unsupported document type – polite decline, no session
                send_message(
                    phone,
                    "Sorry, I can only process .txt text files and audio file "
                    "attachments right now. PDFs, images, and other document "
                    "types aren't supported yet.",
                )
    elif mtype == "text":
        raw = ((msg.get("text") or {}).get("body") or "").strip()
        if raw:
            cmd = parse_employee_command(raw)
            if cmd is not None:
                result = _handle_employee_command(db, user, cmd, msg_ts)
                if result is None:
                    accepted = True
                else:
                    note, employee_id, extra = result
                    accepted = True
                    thread_target = _process_text
                    thread_args = (db, user, phone, note, employee_id, extra)
            else:
                ctx = msg.get("context") or {}
                forwarded = bool(ctx.get("forwarded") or ctx.get("frequently_forwarded"))
                lowered = raw.lower()
                prefixed = any(lowered.startswith(p) for p in _TEXT_PREFIXES)
                if active_employee_id and lowered.startswith("/") and not prefixed:
                    return
                if forwarded or prefixed or active_employee_id:
                    accepted = True
                    # strip prefix if present
                    text_to_save = raw
                    if prefixed:
                        for p in _TEXT_PREFIXES:
                            if lowered.startswith(p):
                                text_to_save = raw[len(p):].lstrip()
                                break
                    thread_target = _process_text
                    thread_args = (db, user, phone, text_to_save, active_employee_id)
                else:
                    # ignored plain text – send help reply rate‑limited
                    help_key = f"whatsapp_help:{phone_hash}"
                    h_allowed, _ = check_rate_limit(db, help_key, _WHATSAPP_HELP_MAX, _WHATSAPP_HELP_WINDOW)
                    if h_allowed:
                        send_message(phone, _HELP_TEXT)
                        record_rate_limit_event(db, help_key, ttl_seconds=_WHATSAPP_HELP_WINDOW)
                    # do NOT count towards inbound rate limit
                    return
    else:
        # unknown type – ignore silently
        return

    if accepted:
        mark_read(msg.get("id") or "")
        record_rate_limit_event(db, key, ttl_seconds=_WHATSAPP_INBOUND_WINDOW)
        if thread_target:
            threading.Thread(
                target=thread_target,
                args=thread_args,
                daemon=True,
            ).start()


def _process_voice_note(db, user, phone, media_id, mime_type, stt, employee_id=None, extra=None) -> None:
    """Background: download the voice note, transcribe it, and persist it as a
    dictation session."""
    try:
        audio = download_media(media_id)
        if not audio:
            send_message(phone, "Sorry, I couldn't fetch that voice note. Please try again.")
            return
        raw_text = (stt.transcribe(audio, content_type=mime_type) or "").strip()
        if not raw_text:
            send_message(phone, "I couldn't hear any speech in that voice note. Please try again.")
            return
        session = _insert_session_doc(
            db,
            user.get("org_id"),
            employee_id,
            raw_text=raw_text,
            edited_text=raw_text,
            source="whatsapp_dictation",
            duration_seconds=0,
            recording_device="whatsapp",
            recording_type=mime_type or "audio",
            language="en",
            extra=extra,
            created_by=user.get("_id"),
        )
        _finish_intake(db, user, session)
    except Exception:
        logger.exception("whatsapp_intake=audio_failed phone_set=True")
        send_message(phone, "Something went wrong while transcribing that note. Please try again.")


def _process_text(db, user, phone, text, employee_id=None, extra=None) -> None:
    """Background: persist an inbound text message directly as a dictation
    session transcript (no STT needed)."""
    try:
        if len(text.encode("utf-8")) > MAX_RAW_TEXT_BYTES:
            send_message(phone, "That message was too long to save as a dictation. Please send a shorter one.")
            return
        session = _insert_session_doc(
            db,
            user.get("org_id"),
            employee_id,
            raw_text=text,
            edited_text=text,
            source="whatsapp_dictation",
            duration_seconds=0,
            recording_device="whatsapp_text",
            recording_type="text",
            language="en",
            extra=extra,
            created_by=user.get("_id"),
        )
        _finish_intake(db, user, session)
    except Exception:
        logger.exception("whatsapp_intake=text_failed phone_set=True")
        send_message(phone, "Something went wrong while saving that message. Please try again.")


def _process_document_text(db, user, phone, media_id, employee_id=None, extra=None) -> None:
    """Background: download a plain-text file attachment, decode it, and
    persist the text directly as a dictation session (no STT needed)."""
    try:
        data = download_media(media_id)
        if not data:
            send_message(phone, "Sorry, I couldn't fetch that document. Please try again.")
            return
        text = (_decode_document_bytes(data) or "").strip()
        if not text:
            send_message(phone, "Sorry, that document didn't contain any readable text. Please try again.")
            return
        if len(text.encode("utf-8")) > MAX_RAW_TEXT_BYTES:
            send_message(phone, "That document was too long to save as a dictation. Please send a shorter one.")
            return
        session = _insert_session_doc(
            db,
            user.get("org_id"),
            employee_id,
            raw_text=text,
            edited_text=text,
            source="whatsapp_dictation",
            duration_seconds=0,
            recording_device="whatsapp_document",
            recording_type="text",
            language="en",
            extra=extra,
            created_by=user.get("_id"),
        )
        _finish_intake(db, user, session)
    except Exception:
        logger.exception("whatsapp_intake=document_text_failed phone_set=True")
        send_message(phone, "Something went wrong while saving that document. Please try again.")


def _process_document_audio(db, user, phone, media_id, mime_type, stt, employee_id=None, extra=None) -> None:
    """Background: download an audio file sent as a document attachment and
    transcribe it through the same STT path as voice notes."""
    try:
        data = download_media(media_id)
        if not data:
            send_message(phone, "Sorry, I couldn't fetch that audio file. Please try again.")
            return
        raw_text = (stt.transcribe(data, content_type=mime_type) or "").strip()
        if not raw_text:
            send_message(phone, "I couldn't hear any speech in that audio file. Please try again.")
            return
        session = _insert_session_doc(
            db,
            user.get("org_id"),
            employee_id,
            raw_text=raw_text,
            edited_text=raw_text,
            source="whatsapp_dictation",
            duration_seconds=0,
            recording_device="whatsapp_document",
            recording_type=mime_type or "audio",
            language="en",
            extra=extra,
            created_by=user.get("_id"),
        )
        _finish_intake(db, user, session)
    except Exception:
        logger.exception("whatsapp_intake=document_audio_failed phone_set=True")
        send_message(phone, "Something went wrong while transcribing that audio file. Please try again.")


def _finish_intake(db, user, session) -> None:
    """Create the session_ready in-app notification (the only success signal)
    and record a PII-free audit entry."""
    employee_id = session.get("employee_id")
    log_audit_event(
        db,
        user.get("org_id"),
        user.get("_id"),
        None,
        ACTION_WHATSAPP_SESSION_CREATED,
        "session",
        session.get("_id"),
        None,
        {"employee_id": str(employee_id) if employee_id else None, "assigned": bool(employee_id)},
    )
    logger.info(
        "whatsapp_session=created session_set=True employee_set=%s needs_employee=%s",
        bool(employee_id),
        bool(session.get("needs_employee")),
    )
    _notify_session_ready(db, user, session)


def _notify_session_ready(db, user, session) -> None:
    """Insert a "session_ready" notification with the same shape as the
    translation_ready / audio_ready notifications (jobs.py) so it renders as
    an Activity on /notifications. Best effort: a write failure is logged and
    swallowed so it never breaks intake after the session is saved."""
    try:
        org_id = user.get("org_id")
        session_id = session["_id"]
        existing = db.notifications.find_one(
            {
                "org_id": org_id,
                "type": "session_ready",
                "source_session_id": session_id,
            }
        )
        if existing:
            return
        raw = (session.get("transcript") or {}).get("raw") or ""
        preview = " ".join(raw.strip().split())
        if len(preview) > 100:
            preview = preview[:100].rstrip() + "…"
        db.notifications.insert_one(
            {
                "org_id": org_id,
                "type": "session_ready",
                "headline": "WhatsApp dictation ready",
                "summary": f"Your WhatsApp dictation is ready: {preview or 'new session'}.",
                "confidence": 0,
                "employee_id": session.get("employee_id"),
                "needs_employee": bool(session.get("needs_employee")),
                "source_session_id": session_id,
                "meeting_id": None,
                "detail_key": f"whatsapp:{session_id}",
                "read": False,
                "created_at": _now(),
            }
        )
    except Exception:
        logger.exception("whatsapp_intake=notification_failed session_set=True")