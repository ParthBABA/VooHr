"""Sticky employee context for the WhatsApp dictation intake channel.

An HR user can say ``/employee Rahul Sharma`` once in WhatsApp and subsequent
voice notes, texts and documents are attached to that employee until the
context expires, is cleared, or no longer passes the user's org/role scope.
Employee names are resolved from field-encrypted records inside the webhook
thread and are never written to contexts, logs, notifications or audit meta.
"""

import logging
import os
import re
import unicodedata
from datetime import datetime, timedelta, timezone

from bson import ObjectId
from bson.errors import InvalidId

from employees import (
    SEARCH_SCAN_LIMIT,
    _NEVER_MATCH,
    _employee_to_json,
    employee_scope_filter_for_user,
)

logger = logging.getLogger(__name__)

DEFAULT_CONTEXT_MINUTES = 30
MIN_CONTEXT_MINUTES = 5
MAX_CONTEXT_MINUTES = 240
CONTEXT_COLLECTION = "whatsapp_contexts"
# Legacy employees may have no status field; app treats missing as active.
_ACTIVE_STATUS = {"$in": ["active", None]}

_PUNCT_RE = re.compile(r"[^\w\s]+", re.UNICODE)


def normalize_name(s) -> str:
    """Fold accents, case and punctuation so typed names match employee names."""
    text = unicodedata.normalize("NFKD", str(s or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.casefold()
    text = _PUNCT_RE.sub(" ", text).replace("_", " ")
    return " ".join(text.split())


def context_ttl_minutes() -> int:
    raw = os.environ.get("WHATSAPP_EMPLOYEE_CONTEXT_MINUTES", str(DEFAULT_CONTEXT_MINUTES))
    try:
        minutes = int(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_CONTEXT_MINUTES
    return max(MIN_CONTEXT_MINUTES, min(MAX_CONTEXT_MINUTES, minutes))


def _org_key(org_id):
    if isinstance(org_id, ObjectId):
        return org_id
    try:
        return ObjectId(str(org_id))
    except (InvalidId, TypeError):
        return org_id


def _oid(value):
    if isinstance(value, ObjectId):
        return value
    try:
        return ObjectId(str(value))
    except (InvalidId, TypeError):
        return None


def _as_utc(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    return None


def _tier_result(matches):
    if len(matches) == 1:
        return "resolved", matches[0][1]
    return "ambiguous", None


def resolve_employee(db, user, name_query) -> tuple[str, dict | None]:
    """Resolve a typed employee name within the user's org and role scope.

    Returns ``("resolved", emp_doc)``, ``("ambiguous", None)`` or
    ``("not_found", None)``. Never guesses between multiple matches.
    """
    query = normalize_name(name_query)
    if not query:
        return "not_found", None
    org_key = user.get("org_id")
    if org_key is None:
        return "not_found", None
    scope = employee_scope_filter_for_user(db, str(org_key), user)
    if scope == _NEVER_MATCH:
        return "not_found", None

    mongo_query = {"org_id": _org_key(org_key), "status": _ACTIVE_STATUS, **scope}
    candidates = []
    for emp in db.employees.find(mongo_query).limit(SEARCH_SCAN_LIMIT):
        try:
            name = normalize_name(_employee_to_json(emp).get("name") or "")
        except Exception:
            continue
        if name:
            candidates.append((name, emp))

    tier1 = [(name, emp) for name, emp in candidates if name == query]
    if tier1:
        return _tier_result(tier1)

    q_tokens = query.split()
    tier2 = []
    for name, emp in candidates:
        name_tokens = name.split()
        used = set()
        for qt in q_tokens:
            hit = next(
                (i for i, nt in enumerate(name_tokens)
                 if i not in used and nt.startswith(qt)),
                None,
            )
            if hit is None:
                break
            used.add(hit)
        else:
            tier2.append((name, emp))
    if tier2:
        return _tier_result(tier2)

    if len(q_tokens) == 1:
        qt = q_tokens[0]
        tier3 = [
            (name, emp) for name, emp in candidates
            if (name.split()[0] == qt or name.split()[-1] == qt)
        ]
        if tier3:
            return _tier_result(tier3)

    return "not_found", None


def _context_collection(db):
    coll = getattr(db, CONTEXT_COLLECTION, None)
    if coll is not None:
        return coll
    try:
        return db[CONTEXT_COLLECTION]
    except (TypeError, KeyError, AttributeError):
        return None


def set_context(db, user, employee_id, msg_ts) -> int:
    """Create or refresh the user's sticky employee context; returns TTL minutes."""
    ttl = context_ttl_minutes()
    coll = _context_collection(db)
    if coll is None:
        return ttl
    now = datetime.now(timezone.utc)
    coll.update_one(
        {"user_id": user["_id"]},
        {"$set": {
            "user_id": user["_id"],
            "org_id": user.get("org_id"),
            "employee_id": _oid(employee_id) or employee_id,
            "set_ts": int(msg_ts or 0),
            "created_at": now,
            "expires_at": now + timedelta(minutes=ttl),
        }},
        upsert=True,
    )
    logger.info("whatsapp_context=set employee_set=True ttl=%s", ttl)
    return ttl


def clear_context(db, user) -> None:
    """Delete the user's sticky employee context, if any."""
    coll = _context_collection(db)
    if coll is not None:
        coll.delete_many({"user_id": user["_id"]})
    logger.info("whatsapp_context=cleared employee_set=False")


def get_active_employee(db, user, msg_ts):
    """Return the active employee's ObjectId, or None if no valid context.

    Re-validates expiry, message ordering, org and the user's current employee
    scope at use time. Invalid/expired contexts are deleted; an out-of-order
    older message simply ignores the context without deleting it.
    """
    coll = _context_collection(db)
    if coll is None:
        return None
    doc = coll.find_one({"user_id": user["_id"]})
    if not doc:
        return None

    org_key = user.get("org_id")
    if str(doc.get("org_id")) != str(org_key):
        clear_context(db, user)
        return None

    expires_at = _as_utc(doc.get("expires_at"))
    if expires_at is None or expires_at <= datetime.now(timezone.utc):
        clear_context(db, user)
        return None

    set_ts = int(doc.get("set_ts") or 0)
    if msg_ts is not None and int(msg_ts) < set_ts:
        return None

    emp_id = _oid(doc.get("employee_id"))
    if not emp_id:
        clear_context(db, user)
        return None
    scope = employee_scope_filter_for_user(db, str(org_key), user)
    if scope == _NEVER_MATCH:
        clear_context(db, user)
        return None
    emp = db.employees.find_one(
        {"_id": emp_id, "org_id": _org_key(org_key), "status": _ACTIVE_STATUS, **scope}
    )
    if not emp:
        clear_context(db, user)
        return None
    return emp_id
