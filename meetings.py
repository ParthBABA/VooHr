import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

try:
    from bson import ObjectId
    from bson.errors import InvalidId  # type: ignore[import-not-found]
except ImportError:
    # Keep the module importable in lightweight/test environments where the
    # optional MongoDB driver is not installed.  Real deployments with
    # pymongo/bson should use the native ObjectId implementation above.
    class InvalidId(ValueError):
        pass

    class ObjectId:
        def __init__(self, oid=None):
            if oid is None:
                oid = "000000000000000000000000"
            if isinstance(oid, ObjectId):
                oid = str(oid)
            if isinstance(oid, (bytes, bytearray, memoryview)):
                if len(oid) != 12:
                    raise InvalidId("ObjectId payload must be 12 bytes")
                oid = bytes(oid).hex()
            if not isinstance(oid, str) or len(oid) != 24:
                raise InvalidId("ObjectId must be a 24-character hex string")
            try:
                int(oid, 16)
            except ValueError:
                raise InvalidId("ObjectId must be a 24-character hex string")
            self._value = oid.lower()

        def __str__(self):
            return self._value

        def __repr__(self):
            return f"ObjectId('{self._value}')"

        def __eq__(self, other):
            if isinstance(other, ObjectId):
                return self._value == other._value
            return False

        def __hash__(self):
            return hash(self._value)

        @classmethod
        def is_valid(cls, oid):
            try:
                cls(oid)
                return True
            except InvalidId:
                return False

from flask import Blueprint, jsonify, request, session

from employees import _require_auth
from employees import _employee_to_json
from employees import _NEVER_MATCH
from employees import _employee_scope_filter
from employees import _employee_accessible
from audit_log import (
    ACTION_MEETING_CREATE,
    ACTION_MEETING_UPDATE,
    ACTION_MEETING_DELETE,
    log_audit_event,
)
from conversation_memory import _effective_status, is_ai_suggestion
from extensions import get_db
from reminders import MEETING_MISSED_GRACE
from reminders import surface_items, ensure_reminder_notifications
from reminders import _meeting_owner

logger = logging.getLogger(__name__)

meetings_bp = Blueprint("meetings", __name__)

MEETING_STATUSES = {"scheduled", "completed", "cancelled", "missed"}

# Meeting-prep lifecycle: whether HR has prepared for the meeting.
PREPARATION_STATUSES = {"not_started", "in_progress", "completed"}

MAX_MEETING_TITLE_LEN = 200

# What counts as an "open promise" that can block a meeting delete: a real
# (HR-confirmed) commitment or follow-up still awaiting action.
OPEN_PROMISE_TYPES = ("COMMITMENT", "FOLLOW_UP")
OPEN_PROMISE_STATUSES = ("PENDING", "IN_PROGRESS")

# AI-suggestion text (evidence quote) is trimmed before it ever reaches the UI.
MAX_SUGGESTION_TEXT_LEN = 200

# Mongo-side filter for the same rule, reused by the delete guard below.
# ``$ne`` also matches documents written before confirmation_status existed
# (legacy rows are confirmed facts), so nothing silently stops counting.
OPEN_PROMISE_FILTER = {
    "type": {"$in": list(OPEN_PROMISE_TYPES)},
    "status": {"$in": list(OPEN_PROMISE_STATUSES)},
    "archive": {"$ne": True},
    # An unconfirmed AI suggestion is not a promise: it must never block HR
    # from deleting their own meeting record.
    "confirmation_status": {"$ne": "suggested"},
}


def _aware(dt):
    """Mongo returns naive UTC datetimes; normalize before comparing."""
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _meeting_to_json(m, emp=None) -> dict:
    return {
        "id": str(m["_id"]),
        "employee_id": str(m["employee_id"]),
        "title": m.get("title", ""),
        "scheduled_at": _aware(m["scheduled_at"]).isoformat() if m.get("scheduled_at") else None,
        "status": m.get("status", "scheduled"),
        "preparation_status": m.get("preparation_status", "not_started"),
        "session_id": str(m["session_id"]) if m.get("session_id") else None,
        "created_at": _aware(m["created_at"]).isoformat() if m.get("created_at") else None,
        "updated_at": _aware(m["updated_at"]).isoformat() if m.get("updated_at") else None,
        "employee": _employee_to_json(emp) if emp else None,
    }


def _lookup_employee(db, org_id, employee_id):
    try:
        oid = ObjectId(employee_id)
    except InvalidId:
        return None
    return db.employees.find_one({"_id": oid, "org_id": ObjectId(org_id)})


def _meeting_scope_employee_ids(db, org_id: str):
    """Resolve the employee ObjectIds a manager may see meetings for.

    Reuses ``employees._employee_scope_filter`` (the same fail-closed helper
    the employee routes use) rather than inventing a parallel implementation.

    Returns:
        None  → admin / unscoped: no employee filter, full org (unchanged).
        list  → manager's reachable employee ObjectIds (direct reports plus
                their own record, matching ``_employee_accessible``).
        []    → fail-closed: malformed/unknown scope matches nothing.
    """
    scope = _employee_scope_filter(db, org_id)
    if scope == _NEVER_MATCH:
        return []
    if not scope:
        return None  # admin
    reports_to = scope.get("reports_to")
    docs = db.employees.find(
        {
            "org_id": ObjectId(org_id),
            "$or": [{"reports_to": reports_to}, {"_id": reports_to}],
        },
        {"_id": 1},
    )
    return [d["_id"] for d in docs]


def _meeting_emp_denied(db, org_id: str, m) -> bool:
    """True if the current session may not access a single meeting's employee.

    Admin → always False (full org, unchanged).  Manager/fail-closed → False
    only when the meeting's employee resolves and is within the manager's
    team (via ``_employee_accessible``); otherwise True (fail closed).
    """
    if _employee_scope_filter(db, org_id) == {}:
        return False  # admin
    emp = db.employees.find_one({"_id": m.get("employee_id"), "org_id": ObjectId(org_id)})
    if not emp or not _employee_accessible(db, org_id, emp):
        return True
    return False


@meetings_bp.route("/meetings", methods=["POST"])
def create_meeting():
    org_id = _require_auth()
    if not org_id:
        return jsonify({"error": "not_authenticated"}), 401

    data = request.get_json(silent=True) or {}
    employee_id = data.get("employee_id")
    scheduled_at = data.get("scheduled_at")
    title = (data.get("title") or "").strip()
    session_id = data.get("session_id")

    if not employee_id:
        return jsonify({"error": "employee_id_required"}), 400
    if not scheduled_at:
        return jsonify({"error": "scheduled_at_required"}), 400
    if len(title) > MAX_MEETING_TITLE_LEN:
        return jsonify({"error": "title_too_long"}), 400

    try:
        scheduled_dt = datetime.fromisoformat(scheduled_at)
    except (ValueError, TypeError):
        return jsonify({"error": "invalid_scheduled_at"}), 400
    if scheduled_dt.tzinfo is None:
        return jsonify({"error": "invalid_scheduled_at"}), 400
    scheduled_dt = scheduled_dt.astimezone(timezone.utc)

    db = get_db()
    emp = _lookup_employee(db, org_id, employee_id)
    if not emp:
        return jsonify({"error": "employee_not_found"}), 404

    # A manager must not schedule a meeting against another team's employee.
    if not _employee_accessible(db, org_id, emp):
        return jsonify({"error": "forbidden"}), 403

    session_oid = None
    if session_id:
        try:
            session_oid = ObjectId(session_id)
        except InvalidId:
            pass
        if session_oid is not None:
            sess = db.sessions.find_one(
                {"_id": session_oid, "org_id": ObjectId(org_id), "employee_id": ObjectId(employee_id)}
            )
            if not sess:
                session_oid = None

    now = datetime.now(timezone.utc)
    doc = {
        "org_id": ObjectId(org_id),
        "employee_id": ObjectId(employee_id),
        "title": title,
        "scheduled_at": scheduled_dt,
        "status": "scheduled",
        "preparation_status": "not_started",
        "session_id": session_oid,
        "created_by": ObjectId(session.get("user_id")) if session.get("user_id") else None,
        "created_at": now,
        "updated_at": now,
    }
    result = db.meetings.insert_one(doc)
    doc["_id"] = result.inserted_id

    try:
        log_audit_event(
            db, org_id, str(session.get("user_id") or ""),
            session.get("user_name") or "", ACTION_MEETING_CREATE,
            target_type="meeting", target_id=str(doc["_id"]),
            target_label=title,
            meta={"employee_id": str(doc["employee_id"]), "scheduled_at": scheduled_dt.isoformat()},
        )
    except Exception:
        logger.exception("audit log meeting.create failed")

    return jsonify(_meeting_to_json(doc, emp)), 201


@meetings_bp.route("/meetings")
def list_meetings():
    org_id = _require_auth()
    if not org_id:
        return jsonify({"error": "not_authenticated"}), 401

    db = get_db()
    query = {"org_id": ObjectId(org_id)}

    # Manager-role scoping: a manager only sees meetings for employees who
    # report to them. Hands off to the same fail-closed helper the employee
    # routes use. Admin sessions get None (no filter → unchanged behavior).
    allowed_ids = _meeting_scope_employee_ids(db, org_id)
    if allowed_ids == []:
        # Fail-closed manager scope (malformed linked_employee_id, or no
        # reports yet): nothing to show — never fall through to org-wide.
        return jsonify({"meetings": [], "total": 0})
    if allowed_ids is not None:
        query["employee_id"] = {"$in": allowed_ids}

    emp_id = (request.args.get("employee_id") or "").strip()
    status = (request.args.get("status") or "").strip()
    if emp_id:
        try:
            emp_oid = ObjectId(emp_id)
        except InvalidId:
            return jsonify({"error": "invalid_employee_id"}), 400
        if allowed_ids is not None:
            # Targeting a specific employee must not bypass the manager's
            # scope: if that employee isn't in the team, return nothing.
            if emp_oid not in allowed_ids:
                return jsonify({"meetings": [], "total": 0})
            query["employee_id"] = emp_oid
        else:
            query["employee_id"] = emp_oid
    if status:
        query["status"] = status

    meetings = list(db.meetings.find(query).sort("scheduled_at", 1))

    emp_cache: dict = {}
    result = []
    for m in meetings:
        eid = m["employee_id"]
        if eid not in emp_cache:
            emp_cache[eid] = db.employees.find_one({"_id": eid, "org_id": ObjectId(org_id)})
        result.append(_meeting_to_json(m, emp_cache.get(eid)))

    return jsonify({
        "meetings": result,
        "total": len(result),
    })


@meetings_bp.route("/meetings/dashboard")
def meetings_dashboard():
    """One-shot aggregate feed for the Meeting Tracker board.

    Real-world, org-scoped: each active employee becomes one card carrying
    their latest upcoming scheduled meeting, latest completed session (for
    previous context), and factual conversation-memory counters + the actual
    open (PENDING/OVERDUE) commitment & follow-up items.

    Scheduled meetings whose time has passed are swept to "missed" (see the
    sweep below) and never occupy the ``next_meeting`` slot, so a stale record
    cannot hide a genuinely upcoming meeting. Each person still carries their
    most recent ``last_missed`` record so the UI can surface and clear it.

    Returned in a single call to avoid N+1; the detailed per-item history is
    still loaded on demand by the detail views via the dedicated endpoints.
    """
    org_id = _require_auth()
    if not org_id:
        return jsonify({"error": "not_authenticated"}), 401

    db = get_db()
    org_oid = ObjectId(org_id)
    now = datetime.now(timezone.utc)

    # Manager-role scoping: the whole board is limited to the manager's own
    # team. Admin gets None (no extra employee filter → unchanged behavior);
    # a fail-closed manager scope returns [] and short-circuits to an empty
    # board without querying org-wide data or firing reminder notifications.
    allowed_ids = _meeting_scope_employee_ids(db, org_id)
    if allowed_ids == []:
        return jsonify({
            "employees": [],
            "people": [],
            "counters": {"today": 0, "this_week": 0, "pending_followups": 0, "pending_commitments": 0},
            "followup_employee_ids": [],
            "overdue_employee_ids": [],
        })

    emp_filter = {"org_id": org_oid, "status": "active"}
    if allowed_ids is not None:
        emp_filter["_id"] = {"$in": allowed_ids}
    employees = list(db.employees.find(emp_filter).sort("created_at", 1))

    # NOTE: no status gate on this fetch. Every meeting record for the org
    # (any status, including legacy/unknown values) must reach the board so it
    # is always reachable via meeting_records and deletable from the UI. The
    # selectors below still filter by status for their semantics — the sweep
    # only touches "scheduled", next_meeting requires scheduled, last_missed
    # requires missed, and history only includes non-scheduled rows — but a
    # record is never dropped wholesale just because its status is not in a
    # hard-coded list.
    meeting_filter = {"org_id": org_oid}
    if allowed_ids is not None:
        meeting_filter["employee_id"] = {"$in": allowed_ids}
    meetings = list(db.meetings.find(meeting_filter).sort("scheduled_at", 1))

    # Sweep stale meetings: a still-"scheduled" meeting whose scheduled time
    # passed beyond the grace period is auto-transitioned to "missed" (a
    # distinct status — nobody confirmed it happened) so it can never block
    # that employee's genuinely next meeting. Running the sweep on every load
    # also catches pre-existing stale records already in the DB (no migration
    # script needed), and once marked "missed" a meeting no longer matches the
    # scheduled/completed fetch filter, so it is never re-evaluated again.
    missed_before = now - MEETING_MISSED_GRACE
    for mk in meetings:
        if (
            mk.get("status") == "scheduled"
            and mk.get("scheduled_at") is not None
            and _aware(mk["scheduled_at"]) < missed_before
        ):
            db.meetings.update_one(
                {"_id": mk["_id"]},
                {"$set": {"status": "missed", "updated_at": now}},
            )
            mk["status"] = "missed"

    # Meeting history: recent *non-scheduled* meetings per employee (missed /
    # completed / cancelled), newest first. Computed AFTER the sweep above so a
    # meeting that just crossed the grace boundary is already "missed" and
    # deletable on this very load instead of lagging one refresh. These records
    # no longer occupy next_meeting, so history is the only way the UI can
    # reach and delete them. Cancelled rows are fetched too (they must be
    # deletable), but they never match the next_meeting/last_missed selectors.
    HISTORY_LIMIT = 5
    _min_dt = datetime.min.replace(tzinfo=timezone.utc)
    history_by_emp: dict = {}
    for mk in meetings:
        if mk.get("status") == "scheduled":
            continue
        history_by_emp.setdefault(str(mk["employee_id"]), []).append(mk)
    for hist in history_by_emp.values():
        hist.sort(
            key=lambda x: _aware(x.get("scheduled_at")) if x.get("scheduled_at") else _min_dt,
            reverse=True,
        )
        del hist[HISTORY_LIMIT:]

    session_filter = {"org_id": org_oid}
    if allowed_ids is not None:
        session_filter["employee_id"] = {"$in": allowed_ids}
    sessions = list(db.sessions.find(session_filter).sort("created_at", -1))
    latest_completed: dict = {}
    for s in sessions:
        if s.get("status") == "completed":
            eid = str(s.get("employee_id"))
            if eid not in latest_completed:
                latest_completed[eid] = s

    # For surfacing/reminders we only need the actionable subset: PENDING /
    # IN_PROGRESS (commitments/follow-ups; OVERDUE is derived at read time),
    # and SAVED (not-yet-used openers/questions/notes).  Archive is excluded
    # below. Full histories are loaded on demand by the detail views.
    memory_filter = {"org_id": org_oid, "status": {"$in": ["PENDING", "SAVED", "IN_PROGRESS"]}}
    if allowed_ids is not None:
        memory_filter["employee_id"] = {"$in": allowed_ids}
    memory = list(db.conversation_memory.find(memory_filter))
    by_emp: dict = {}
    for m in memory:
        if m.get("archive"):
            continue
        eid = str(m.get("employee_id"))
        mt = m.get("type")
        status = m.get("status")
        due_at = m.get("due_at")
        agg = by_emp.setdefault(eid, {
            "pending_commitments": 0, "pending_followups": 0,
            "overdue_followups": 0, "openers_used": 0, "openers_saved": 0,
            "notes": 0, "questions_used": 0, "open_items": [],
            "ai_suggestions": {"new_items": [], "resolutions": []},
        })

        # An unconfirmed AI suggestion is not a fact about the employee, so it
        # is excluded from every count, from open_items and from what gets
        # surfaced. It is handed to the UI separately under ai_suggestions,
        # where a human confirms, rejects or dismisses it explicitly.
        if is_ai_suggestion(m):
            metadata = m.get("metadata") if isinstance(m.get("metadata"), dict) else {}
            evidence = str(metadata.get("evidence") or "")[:MAX_SUGGESTION_TEXT_LEN]
            agg["ai_suggestions"]["new_items"].append({
                "id": str(m["_id"]),
                "type": mt,
                "content": m.get("content", ""),
                "evidence": evidence,
                "due_at": due_at.isoformat() if due_at else None,
                "session_id": str(m.get("session_id")) if m.get("session_id") else None,
                "created_at": _aware(m.get("created_at")).isoformat()
                if _aware(m.get("created_at")) else None,
            })
            continue

        effective = status
        if (
            mt in ("COMMITMENT", "FOLLOW_UP")
            and status in ("PENDING", "IN_PROGRESS")
            and due_at is not None
            and _aware(due_at) < now
        ):
            effective = "OVERDUE"
        if mt == "COMMITMENT" and effective in ("PENDING", "IN_PROGRESS", "OVERDUE"):
            agg["pending_commitments"] += 1
        if mt == "FOLLOW_UP" and effective in ("PENDING", "IN_PROGRESS", "OVERDUE"):
            agg["pending_followups"] += 1
            if effective == "OVERDUE":
                agg["overdue_followups"] += 1
        if mt == "OPENER" and status == "USED":
            agg["openers_used"] += 1
        if mt == "OPENER" and status == "SAVED":
            agg["openers_saved"] += 1
        if mt == "NOTE":
            agg["notes"] += 1
        if mt == "QUESTION" and status == "USED":
            agg["questions_used"] += 1
        # Collect the actual open items for the Follow section + detail
        if mt in ("COMMITMENT", "FOLLOW_UP") and effective in ("PENDING", "IN_PROGRESS", "OVERDUE"):
            agg["open_items"].append({
                "id": str(m["_id"]),
                "type": mt,
                "content": m.get("content", ""),
                "due_at": due_at.isoformat() if due_at else None,
                "status": effective,
            })
        # AI verdict on this item (set by commitment_extraction, never acted on
        # automatically). Hidden once a human accepted or dismissed it.
        metadata = m.get("metadata") if isinstance(m.get("metadata"), dict) else {}
        resolution = metadata.get("ai_resolution")
        if isinstance(resolution, dict) and not resolution.get("dismissed") \
                and not resolution.get("accepted"):
            agg["ai_suggestions"]["resolutions"].append({
                "item_id": str(m["_id"]),
                "content": m.get("content", ""),
                "verdict": resolution.get("verdict") or "unclear",
                "confidence": resolution.get("confidence") or 0,
                "evidence": str(resolution.get("evidence") or "")[:MAX_SUGGESTION_TEXT_LEN],
            })
    for agg in by_emp.values():
        agg["open_items"].sort(key=lambda o: o["due_at"] or "9999-12-31T00:00:00")
        agg["ai_suggestions"]["new_items"].sort(
            key=lambda o: o["created_at"] or "9999-12-31T00:00:00"
        )

    people = []
    for e in employees:
        eid = str(e["_id"])
        agg = by_emp.get(eid, {
            "pending_commitments": 0, "pending_followups": 0,
            "overdue_followups": 0, "openers_used": 0, "openers_saved": 0,
            "notes": 0, "questions_used": 0, "open_items": [],
            "ai_suggestions": {"new_items": [], "resolutions": []},
        })
        next_meeting = next(
            (
                mk
                for mk in meetings
                if str(mk.get("employee_id")) == eid
                and mk.get("status") == "scheduled"
                and mk.get("scheduled_at") is not None
                and _aware(mk["scheduled_at"]) >= now
            ),
            None,
        )
        # Most recent missed meeting (meetings are sorted by scheduled_at
        # ascending, so the last match is the newest). Never occupies the
        # next_meeting slot, but stays reachable so the UI can delete it.
        missed_meetings = [
            mk for mk in meetings
            if str(mk.get("employee_id")) == eid
            and mk.get("status") == "missed"
            and mk.get("scheduled_at") is not None
        ]
        last_missed = missed_meetings[-1] if missed_meetings else None
        prev = latest_completed.get(eid)
        counts = {k: agg[k] for k in (
            "pending_commitments", "pending_followups", "overdue_followups",
            "openers_used", "openers_saved", "notes", "questions_used",
        )}
        person = {
            "id": eid,
            "employee": _employee_to_json(e),
            "next_meeting": _meeting_to_json(next_meeting) if next_meeting else None,
            "last_missed": _meeting_to_json(last_missed) if last_missed else None,
            "meeting_history": [_meeting_to_json(mk) for mk in history_by_emp.get(eid, [])],
            # Keep every meeting record reachable from the board.  The
            # selector fields above intentionally omit scheduled meetings in
            # the missed grace window, but those records must still be
            # visible and deletable.
            "meeting_records": [
                _meeting_to_json(mk)
                for mk in meetings
                if str(mk.get("employee_id")) == eid
            ],
            "previous_session": {
                "session_id": str(prev["_id"]) if prev else None,
                "created_at": prev["created_at"].isoformat() if prev else None,
            } if prev else None,
            "open_items": agg["open_items"],
            "counts": counts,
            # Unconfirmed AI output awaiting a human decision. Never counted as
            # open promises; the modal renders it with accept/dismiss controls.
            "ai_suggestions": agg["ai_suggestions"],
            # Populated after the loop once surfaced items are computed.
            "surfaced": [],
        }
        people.append(person)

    # A card only makes sense when there is something to surface (a pending
    # meeting or an unresolved commitment/follow-up). Skip pure-lurkers.
    def has_followup(p):
        return p["counts"]["pending_followups"] > 0

    def has_meeting(p):
        m = p["next_meeting"]
        return m is not None and m["scheduled_at"] is not None

    people = [
        p for p in people
        if p["meeting_records"] or p["next_meeting"] or p["last_missed"] or has_followup(p)
    ]
    people.sort(key=lambda p: (p["employee"]["name"] or "").lower())

    # Deterministic memory surfacing: for each employee with an upcoming
    # meeting, attach their prioritized actionable surfaced items
    # (PENDING/OVERDUE commitments & follow-ups, saved openers, etc.).
    # The full prioritized list feeds the "BEFORE YOU START" area on cards;
    # nothing here invents facts — only stored conversation_memory records.
    employees_with_upcoming = {
        p["id"]
        for p in people
        if p["next_meeting"] and p["next_meeting"].get("scheduled_at")
    }
    surfaces = surface_items(memory, employees_with_upcoming, now)
    for p in people:
        p["surfaced"] = surfaces.get(p["id"], [])

    counters = {
        "today": sum(
            1 for p in people
            if p["next_meeting"]
            and datetime.fromisoformat(p["next_meeting"]["scheduled_at"]).date() == now.date()
        ),
        "this_week": sum(
            1 for p in people
            if p["next_meeting"]
            and now.date()
            <= datetime.fromisoformat(p["next_meeting"]["scheduled_at"]).date()
            <= (now + timedelta(days=6 - now.weekday())).date()
        ),
        "pending_followups": sum(p["counts"]["pending_followups"] for p in people),
        "pending_commitments": sum(p["counts"]["pending_commitments"] for p in people),
        # No reminder entity exists — no reminders metric.
    }

    followup_employee_ids = [p["id"] for p in people if p["counts"]["pending_followups"] > 0]
    overdue_employee_ids = [p["id"] for p in people if p["counts"]["overdue_followups"] > 0]

    # Idempotent: surfaces reachable upcoming-meeting reminders into the org's
    # notification bell without ever duplicating a (meeting, memory, stage) key.
    try:
        ensure_reminder_notifications(db, org_id, now)
    except Exception:  # never break the board because notification writes fail
        logger.exception("ensure_reminder_notifications failed during dashboard")

    return jsonify({
        "employees": [_employee_to_json(e) for e in employees],
        "people": people,
        "counters": counters,
        "followup_employee_ids": followup_employee_ids,
        "overdue_employee_ids": overdue_employee_ids,
    })


@meetings_bp.route("/meetings/<meeting_id>")
def get_meeting(meeting_id: str):
    org_id = _require_auth()
    if not org_id:
        return jsonify({"error": "not_authenticated"}), 401

    db = get_db()
    try:
        m = db.meetings.find_one({"_id": ObjectId(meeting_id), "org_id": ObjectId(org_id)})
    except InvalidId:
        return jsonify({"error": "invalid_id"}), 400
    if not m:
        return jsonify({"error": "not_found"}), 404

    # IDOR guard: a manager must not view another team's meeting.
    if _meeting_emp_denied(db, org_id, m):
        return jsonify({"error": "forbidden"}), 403

    emp = db.employees.find_one({"_id": m["employee_id"], "org_id": ObjectId(org_id)})
    return jsonify(_meeting_to_json(m, emp))


@meetings_bp.route("/meetings/<meeting_id>", methods=["PATCH"])
def update_meeting(meeting_id: str):
    org_id = _require_auth()
    if not org_id:
        return jsonify({"error": "not_authenticated"}), 401

    db = get_db()
    try:
        m = db.meetings.find_one({"_id": ObjectId(meeting_id), "org_id": ObjectId(org_id)})
    except InvalidId:
        return jsonify({"error": "invalid_id"}), 400
    if not m:
        return jsonify({"error": "not_found"}), 404

    # IDOR guard: a manager must not modify another team's meeting.
    if _meeting_emp_denied(db, org_id, m):
        return jsonify({"error": "forbidden"}), 403

    data = request.get_json(silent=True) or {}
    set_fields: dict = {}

    if "title" in data:
        title = (data["title"] or "").strip()
        if len(title) > MAX_MEETING_TITLE_LEN:
            return jsonify({"error": "title_too_long"}), 400
        if title:
            set_fields["title"] = title

    if "scheduled_at" in data:
        try:
            scheduled_dt = datetime.fromisoformat(data["scheduled_at"])
        except (ValueError, TypeError):
            return jsonify({"error": "invalid_scheduled_at"}), 400
        if scheduled_dt.tzinfo is None:
            return jsonify({"error": "invalid_scheduled_at"}), 400
        scheduled_dt = scheduled_dt.astimezone(timezone.utc)
        set_fields["scheduled_at"] = scheduled_dt

    if "status" in data:
        status = (data["status"] or "").strip()
        if status not in MEETING_STATUSES:
            return jsonify({"error": "invalid_status"}), 400
        set_fields["status"] = status

    if "preparation_status" in data:
        prep = (data["preparation_status"] or "").strip()
        if prep not in PREPARATION_STATUSES:
            return jsonify({"error": "invalid_preparation_status"}), 400
        set_fields["preparation_status"] = prep

    if "session_id" in data:
        session_id = data.get("session_id")
        if session_id:
            try:
                session_oid = ObjectId(session_id)
            except InvalidId:
                return jsonify({"error": "invalid_session_id"}), 400
            sess = db.sessions.find_one(
                {"_id": session_oid, "org_id": ObjectId(org_id), "employee_id": ObjectId(m["employee_id"])}
            )
            if not sess:
                return jsonify({"error": "session_not_found"}), 404
            set_fields["session_id"] = session_oid
        else:
            set_fields["session_id"] = None

    if not set_fields:
        return jsonify({"error": "no_fields_to_update"}), 400

    set_fields["updated_at"] = datetime.now(timezone.utc)
    db.meetings.update_one({"_id": ObjectId(meeting_id)}, {"$set": set_fields})
    m = db.meetings.find_one({"_id": ObjectId(meeting_id)})
    emp = db.employees.find_one({"_id": m["employee_id"], "org_id": ObjectId(org_id)})

    try:
        log_audit_event(
            db, org_id, str(session.get("user_id") or ""),
            session.get("user_name") or "", ACTION_MEETING_UPDATE,
            target_type="meeting", target_id=str(m["_id"]),
            target_label=m.get("title", ""),
            meta={"changed_fields": sorted(set_fields.keys())},
        )
    except Exception:
        logger.exception("audit log meeting.update failed")

    # Phase 6: notify the HR owner about high-signal meeting state changes.
    try:
        _maybe_meeting_event_notification(db, org_id, m, set_fields)
    except Exception:
        logger.exception("meeting event notification failed")

    return jsonify(_meeting_to_json(m, emp))


@meetings_bp.route("/meetings/<meeting_id>", methods=["DELETE"])
def delete_meeting(meeting_id: str):
    org_id = _require_auth()
    if not org_id:
        return jsonify({"error": "not_authenticated"}), 401

    db = get_db()
    try:
        oid = ObjectId(meeting_id)
    except InvalidId:
        return jsonify({"error": "invalid_id"}), 400

    m = db.meetings.find_one({"_id": oid, "org_id": ObjectId(org_id)})
    if not m:
        return jsonify({"error": "not_found"}), 404

    # IDOR guard: a manager must not delete another team's meeting.
    if _meeting_emp_denied(db, org_id, m):
        return jsonify({"error": "forbidden"}), 403

    force = request.args.get("force", "").strip().lower() in ("1", "true", "yes")
    open_promises = db.conversation_memory.count_documents({
        "org_id": ObjectId(org_id),
        "employee_id": m.get("employee_id"),
        **OPEN_PROMISE_FILTER,
    })
    if open_promises and not force:
        return jsonify({"error": "open_promises", "open_promises": open_promises}), 409

    db.meetings.delete_one({"_id": oid, "org_id": ObjectId(org_id)})

    try:
        audit_kwargs = {}
        if open_promises > 0:
            audit_kwargs["meta"] = {"forced": True, "open_promises": open_promises}
        log_audit_event(
            db, org_id, str(session.get("user_id") or ""),
            session.get("user_name") or "", ACTION_MEETING_DELETE,
            target_type="meeting", target_id=str(oid),
            target_label=m.get("title", ""),
            **audit_kwargs,
        )
    except Exception:
        logger.exception("audit log meeting.delete failed")

    return jsonify({"ok": True})


# ── Meeting event notifications (reschedule / cancel) ──────────────────
# Fire-and-forget in-app notifications so the HR owner is informed when a
# meeting is rescheduled or cancelled.  Deduplicated per (org, meeting,
# event) so PATCH retries never double-notify.


def _maybe_meeting_event_notification(db, org_id, meeting, set_fields):
    now = datetime.now(timezone.utc)
    event = None
    headline = "A meeting was rescheduled"
    if set_fields.get("status") == "cancelled":
        event = "meeting_cancelled"
        headline = "A meeting was cancelled"
    elif set_fields.get("scheduled_at"):
        event = "meeting_rescheduled"
    else:
        return

    if db.notifications.find_one({
        "org_id": ObjectId(org_id),
        "meeting_id": meeting["_id"],
        "event_key": event,
    }):
        return

    owner = _meeting_owner(db, org_id, meeting)
    recipient = str(owner["_id"]) if owner else None
    db.notifications.insert_one({
        "org_id": ObjectId(org_id),
        "type": "meeting_event",
        "headline": headline,
        "summary": meeting.get("title", "") or "Meeting",
        "confidence": 0,
        "employee_id": meeting.get("employee_id"),
        "source_session_id": None,
        "meeting_id": meeting["_id"],
        "memory_id": None,
        "stage": event,
        "event_key": event,
        "recipient_user_id": recipient,
        "read": False,
        "dismissed": False,
        "created_at": now,
    })


# ── Meeting preparation (dedicated prep endpoint) ──────────────────────


def _prep_memory_item(it, now):
    """Compact, authorized serialization of a memory record for the prep
    response.  Only stored factual fields — never raw analysis or encrypted
    PII beyond what the employee serializer already exposes."""
    due = it.get("due_at")
    status = _effective_status(it, now)
    return {
        "id": str(it["_id"]),
        "type": it.get("type"),
        "content": it.get("content", ""),
        "status": status,
        "confirmation_status": it.get("confirmation_status") or "confirmed",
        "due_at": _aware(due).isoformat() if due else None,
        "priority": it.get("priority") or "medium",
        "owner_user_id": str(it["owner_user_id"]) if it.get("owner_user_id") else None,
        "session_id": str(it["session_id"]) if it.get("session_id") else None,
        "created_at": _aware(it["created_at"]).isoformat() if it.get("created_at") else None,
    }


@meetings_bp.route("/meetings/<meeting_id>/prep")
def meeting_prep(meeting_id: str):
    """Structured meeting-preparation summary.

    Only records belonging to the authenticated user's organization and
    accessible to that user (admin → full org, manager → their team).  The
    ``suggested_topics`` array holds AI-generated suggestions
    (confirmation_status != "confirmed") — commitments/follow-ups proposed by
    the post-analysis extractor live here and are never listed as open
    promises until HR confirms them.
    """
    org_id = _require_auth()
    if not org_id:
        return jsonify({"error": "not_authenticated"}), 401

    db = get_db()
    try:
        m = db.meetings.find_one({"_id": ObjectId(meeting_id), "org_id": ObjectId(org_id)})
    except InvalidId:
        return jsonify({"error": "invalid_id"}), 400
    if not m:
        return jsonify({"error": "not_found"}), 404

    # IDOR guard: a manager must not fetch prep for another team's meeting.
    if _meeting_emp_denied(db, org_id, m):
        return jsonify({"error": "forbidden"}), 403

    emp = db.employees.find_one({"_id": m["employee_id"], "org_id": ObjectId(org_id)})
    if not emp:
        return jsonify({"error": "employee_not_found"}), 404

    now = datetime.now(timezone.utc)
    memory = list(db.conversation_memory.find({
        "org_id": ObjectId(org_id),
        "employee_id": m["employee_id"],
        "archive": {"$ne": True},
    }).sort("created_at", 1))

    items = [_prep_memory_item(it, now) for it in memory]
    # An unconfirmed AI suggestion belongs in suggested_topics only. Listing it
    # alongside real promises would present a guess as a factual open item, so
    # the open/overdue buckets below are built from confirmed records only.
    suggested = [i for i in items if i["confirmation_status"] == "suggested"]
    confirmed_items = [i for i in items if i["confirmation_status"] != "suggested"]
    openers = [i for i in confirmed_items if i["type"] == "OPENER"]
    notes = [i for i in confirmed_items if i["type"] == "NOTE"]
    commitments = [i for i in confirmed_items if i["type"] == "COMMITMENT"]
    follow_ups = [i for i in confirmed_items if i["type"] == "FOLLOW_UP"]

    open_commitments = [
        c for c in commitments if c["status"] in ("PENDING", "IN_PROGRESS", "OVERDUE")
    ]

    prep_status = m.get("preparation_status") or "not_started"
    return jsonify({
        "employee": _employee_to_json(emp) if emp else None,
        "meeting": _meeting_to_json(m, emp),
        "preparation_status": prep_status,
        "preparation_completed": prep_status == "completed",
        "generated_at": now.isoformat(),
        "confirmed_openers": [o for o in openers if o["confirmation_status"] == "confirmed"],
        "previously_used_openers": [
            o for o in openers if o["status"] == "USED" and o["confirmation_status"] == "confirmed"
        ],
        "current_openers": [
            o for o in openers if o["status"] == "SAVED" and o["confirmation_status"] == "confirmed"
        ],
        "discussion_points": notes,
        "pending_commitments": [c for c in open_commitments if not c.get("owner_user_id")],
        "hr_commitments": [c for c in open_commitments if c.get("owner_user_id")],
        "follow_ups": follow_ups,
        "overdue_follow_ups": [f for f in follow_ups if f["status"] == "OVERDUE"],
        "suggested_topics": suggested,
        "meta": {
            "note": "suggested_topics are AI-generated suggestions that require HR confirmation before being treated as factual employee records."
        },
    })
