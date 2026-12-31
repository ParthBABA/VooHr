"""WhatsApp unassigned-session visibility and employee assignment routes."""

import os
from datetime import datetime, timedelta, timezone

os.environ.setdefault("SECRET_KEY", "test-secret-key")

from bson import ObjectId
from flask import Flask
import pytest

from _mongo_facade import ORG_ID, _fake_sessions_db
import sessions as sessions_mod

_ORG = ObjectId(ORG_ID)
_OTHER_ORG = ObjectId("b" * 24)


def _api(monkeypatch, db, role="admin", user_id=None, linked_employee_id=None):
    user_id = user_id or ObjectId()
    user = {
        "_id": user_id,
        "org_id": _ORG,
        "role": role,
    }
    if linked_employee_id is not None:
        user["linked_employee_id"] = linked_employee_id
    db.users.insert_one(user)

    monkeypatch.setattr(sessions_mod, "get_db", lambda: db)
    monkeypatch.setattr(sessions_mod, "_require_auth", lambda: str(_ORG))

    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY="test-secret-key")
    app.register_blueprint(sessions_mod.sessions_bp, url_prefix="/api")
    client = app.test_client()
    with client.session_transaction() as flask_session:
        flask_session["user_id"] = str(user_id)
    return client, user


def _new_session(
    db,
    created_by,
    *,
    org_id=_ORG,
    employee_id=None,
    source="whatsapp_dictation",
    text="Unassigned WhatsApp note",
    created_at=None,
):
    doc = sessions_mod._insert_session_doc(
        db,
        org_id,
        employee_id,
        raw_text=text,
        source=source,
        recording_device="whatsapp_text",
        recording_type="text",
        extra={"needs_employee": True, "employee_lookup": "not_found"},
        created_by=created_by,
    )
    if created_at:
        db.sessions.update_one(
            {"_id": doc["_id"]},
            {"$set": {"created_at": created_at}},
        )
    return db.sessions.find_one({"_id": doc["_id"]})


def _employee(db, *, org_id=_ORG, status="active", reports_to=None):
    doc = {"_id": ObjectId(), "org_id": org_id}
    if status is not None:
        doc["status"] = status
    if reports_to is not None:
        doc["reports_to"] = reports_to
    db.employees.insert_one(doc)
    return doc


def test_unassigned_list_filters_scope_limits_and_previews(
    monkeypatch, _fake_sessions_db
):
    db = _fake_sessions_db
    client, admin = _api(monkeypatch, db)
    start = datetime.now(timezone.utc)
    added = [
        _new_session(
            db,
            ObjectId(),
            text="x" * 230,
            created_at=start + timedelta(minutes=i),
        )
        for i in range(103)
    ]
    _new_session(db, admin["_id"], employee_id=ObjectId())
    _new_session(db, admin["_id"], source="voice_dictation")
    _new_session(db, admin["_id"], org_id=_OTHER_ORG)

    response = client.get("/api/sessions/unassigned")

    assert response.status_code == 200
    body = response.get_json()
    assert body["total"] == 103
    assert len(body["sessions"]) == 100
    assert body["sessions"][0]["id"] == str(added[-1]["_id"])
    assert body["sessions"][-1]["id"] == str(added[3]["_id"])
    assert body["sessions"][0]["source"] == "whatsapp_dictation"
    assert len(body["sessions"][0]["preview"]) == 200
    assert "transcript" in body["sessions"][0]


def test_manager_unassigned_list_only_includes_sessions_they_created(
    monkeypatch, _fake_sessions_db
):
    db = _fake_sessions_db
    manager_employee_id = ObjectId()
    client, manager = _api(
        monkeypatch,
        db,
        role="manager",
        linked_employee_id=manager_employee_id,
    )
    own = _new_session(db, manager["_id"])
    _new_session(db, ObjectId())

    response = client.get("/api/sessions/unassigned")

    assert response.status_code == 200
    assert [item["id"] for item in response.get_json()["sessions"]] == [str(own["_id"])]


def test_assign_updates_session_notification_and_audit(
    monkeypatch, _fake_sessions_db
):
    db = _fake_sessions_db
    client, admin = _api(monkeypatch, db)
    item = _new_session(db, admin["_id"])
    employee = _employee(db, status=None)
    notification = {
        "_id": ObjectId(),
        "org_id": _ORG,
        "type": "session_ready",
        "source_session_id": item["_id"],
        "employee_id": None,
        "needs_employee": True,
    }
    db.notifications.insert_one(notification)

    response = client.post(
        f"/api/sessions/{item['_id']}/assign",
        json={"employee_id": str(employee["_id"])},
    )

    assert response.status_code == 200
    assert response.get_json()["employee_id"] == str(employee["_id"])
    stored = db.sessions.find_one({"_id": item["_id"]})
    assert stored["employee_id"] == employee["_id"]
    assert "needs_employee" not in stored
    assert "employee_lookup" not in stored
    updated_notification = db.notifications.find_one({"_id": notification["_id"]})
    assert updated_notification["employee_id"] == employee["_id"]
    assert "needs_employee" not in updated_notification
    audit = db.audit_log.find_one({"target_id": str(item["_id"])})
    assert audit["action"] == "whatsapp.session_assigned"
    assert audit["meta"] == {"employee_id": str(employee["_id"])}


def test_assign_rejects_non_object_json(monkeypatch, _fake_sessions_db):
    client, _ = _api(monkeypatch, _fake_sessions_db)

    response = client.post(
        f"/api/sessions/{ObjectId()}/assign",
        json="not an object",
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "employee_id_required"


@pytest.mark.parametrize(
    "case,role,expected_status",
    [
        ("employee_other_org", "admin", 404),
        ("employee_out_of_scope", "manager", 404),
        ("employee_inactive", "admin", 404),
        ("session_other_org", "admin", 404),
        ("session_out_of_scope", "manager", 404),
        ("already_assigned", "admin", 409),
    ],
)
def test_assign_rejects_out_of_scope_inactive_and_assigned(
    monkeypatch, _fake_sessions_db, case, role, expected_status
):
    db = _fake_sessions_db
    manager_employee_id = ObjectId()
    client, actor = _api(
        monkeypatch,
        db,
        role=role,
        linked_employee_id=manager_employee_id if role == "manager" else None,
    )
    session_org = _OTHER_ORG if case == "session_other_org" else _ORG
    creator = ObjectId() if case == "session_out_of_scope" else actor["_id"]
    assigned_employee = ObjectId() if case == "already_assigned" else None
    item = _new_session(
        db,
        creator,
        org_id=session_org,
        employee_id=assigned_employee,
    )
    employee_org = _OTHER_ORG if case == "employee_other_org" else _ORG
    employee_status = "inactive" if case == "employee_inactive" else "active"
    reports_to = (
        ObjectId() if case == "employee_out_of_scope" else manager_employee_id
    )
    employee = _employee(
        db,
        org_id=employee_org,
        status=employee_status,
        reports_to=reports_to,
    )

    response = client.post(
        f"/api/sessions/{item['_id']}/assign",
        json={"employee_id": str(employee["_id"])},
    )

    assert response.status_code == expected_status
