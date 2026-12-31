import json
import logging
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("SECRET_KEY", "test-secret-key")

import employees as employees_mod
from blind_index import blind_index
from bson import ObjectId
from flask import Flask, session as flask_session
import pytest

import extensions
import whatsapp_employee_context as wec
import whatsapp_routes as wr

_ORG = ObjectId("64b000000000000000000001")
_OTHER_ORG = ObjectId("64b000000000000000000099")
_PHONE = "919999999999"
_TS = "1700000000"


class _Cursor:
    def __init__(self, docs):
        self._docs = list(docs)

    def sort(self, key, direction):
        self._docs.sort(key=lambda d: d.get(key), reverse=(direction == -1))
        return self

    def limit(self, n):
        self._docs = self._docs[:n]
        return self

    def __iter__(self):
        return iter(self._docs)


class _Collection:
    def __init__(self):
        self.docs = []
        self.indexes = []

    def _match(self, doc, q):
        for k, v in q.items():
            if isinstance(v, dict) and "$ne" in v:
                if doc.get(k) == v["$ne"]:
                    return False
            elif isinstance(v, dict) and "$gt" in v:
                if not (doc.get(k) is not None and doc.get(k) > v["$gt"]):
                    return False
            elif isinstance(v, dict) and "$in" in v:
                if doc.get(k) not in v["$in"]:
                    return False
            elif doc.get(k) != v:
                return False
        return True

    def find_one(self, q, projection=None, sort=None):
        matches = [d for d in self.docs if self._match(d, q)]
        if not matches:
            return None
        if sort:
            key, direction = sort[0]
            matches.sort(key=lambda d: d.get(key), reverse=direction < 0)
        doc = matches[0]
        if projection:
            return {k: doc[k] for k in doc if k in projection or k == "_id"}
        return dict(doc)

    def find(self, q):
        return _Cursor([d for d in self.docs if self._match(d, q)])

    def insert_one(self, doc):
        doc = dict(doc)
        doc.setdefault("_id", ObjectId())
        self.docs.append(doc)
        return mock.Mock(inserted_id=doc["_id"])

    def update_one(self, q, update, upsert=False):
        matches = [d for d in self.docs if self._match(d, q)]
        if not matches:
            if not upsert:
                return mock.Mock(matched_count=0)
            doc = dict(q)
            for op, values in (update or {}).items():
                if op == "$set":
                    doc.update(values)
            doc.setdefault("_id", ObjectId())
            self.docs.append(doc)
            return mock.Mock(matched_count=0)
        for op, values in (update or {}).items():
            if op == "$set":
                matches[0].update(values)
            elif op == "$inc":
                for key, delta in values.items():
                    matches[0][key] = matches[0].get(key, 0) + delta
        return mock.Mock(matched_count=1)

    def update_many(self, q, update):
        matches = [d for d in self.docs if self._match(d, q)]
        for doc in matches:
            for op, values in (update or {}).items():
                if op == "$set":
                    doc.update(values)
                elif op == "$unset":
                    for key in values:
                        doc.pop(key, None)
        return mock.Mock(matched_count=len(matches), modified_count=len(matches))

    def delete_many(self, q):
        before = len(self.docs)
        self.docs = [d for d in self.docs if not self._match(d, q)]
        return mock.Mock(deleted_count=before - len(self.docs))

    def count_documents(self, q):
        return sum(1 for d in self.docs if self._match(d, q))

    def create_index(self, keys, **kwargs):
        self.indexes.append((keys, kwargs))

    def clear(self):
        self.docs = []
        self.indexes = []


class _DB:
    def __init__(self):
        for name in (
            "users", "employees", "sessions", "notifications",
            "rate_limits", "whatsapp_contexts", "audit_log", "counters",
        ):
            setattr(self, name, _Collection())

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        coll = _Collection()
        setattr(self, name, coll)
        return coll

    def __getitem__(self, name):
        return getattr(self, name)


class _SyncThread:
    def __init__(self, target=None, args=(), daemon=False):
        self._target, self._args = target, args

    def start(self):
        if self._target:
            self._target(*self._args)


class _FakeSTT:
    def __init__(self, text="Voice transcript"):
        self.text = text

    def transcribe(self, audio_bytes, content_type="audio/ogg", language=None):
        return self.text


def _decrypt(encrypted, wrapped_dek):
    if not encrypted or not wrapped_dek:
        return {}
    if "_broken" in encrypted:
        raise RuntimeError("decrypt failed")
    return dict(encrypted)


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("HASH_INDEX_SECRET", "test-hash-secret")
    monkeypatch.setenv("WHATSAPP_PHONE_LEGACY_LOOKUP", "false")
    monkeypatch.delenv("WHATSAPP_EMPLOYEE_CONTEXT_MINUTES", raising=False)
    monkeypatch.setattr(employees_mod, "decrypt_fields", _decrypt)

    db = _DB()
    marks = []
    sent = []
    downloads = {
        "MEDIAVOICE": b"voice note contents",
        "MEDIATXT": b"text file contents",
        "MEDIAAUDIO": b"audio file contents",
    }
    stt = _FakeSTT()

    monkeypatch.setattr(wr, "get_db", lambda: db)
    monkeypatch.setattr(wr.threading, "Thread", _SyncThread)
    monkeypatch.setattr(wr, "verify_webhook_signature", lambda *a, **k: True)
    monkeypatch.setattr(wr, "mark_read", lambda mid: marks.append(mid) or True)
    monkeypatch.setattr(wr, "send_message", lambda phone, text: sent.append(text) or True)
    monkeypatch.setattr(wr, "download_media", lambda mid: downloads.get(mid))
    monkeypatch.setattr(wr, "get_stt_provider", lambda: stt)

    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY="test-secret-key")
    app.register_blueprint(wr.whatsapp_bp, url_prefix="/api")

    return SimpleNamespace(
        db=db, client=app.test_client(), app=app,
        marks=marks, sent=sent, downloads=downloads, stt=stt,
    )


def _seed_user(env, role="admin", linked_employee_id=None, org_id=_ORG, phone=_PHONE):
    user = {
        "_id": ObjectId(),
        "org_id": org_id,
        "role": role,
        "phone_number": phone,
        "phone_hash": blind_index(phone),
    }
    if linked_employee_id is not None:
        user["linked_employee_id"] = linked_employee_id
    env.db.users.insert_one(user)
    return user


def _seed_employee(env, name, emp_id=None, org_id=_ORG, status="active", reports_to=None, broken=False):
    encrypted = {"name": name}
    if broken:
        encrypted["_broken"] = True
    emp = {
        "_id": emp_id or ObjectId(),
        "org_id": org_id,
        "encrypted": encrypted,
        "wrapped_dek": "test-dek",
    }
    if status is not None:
        emp["status"] = status
    if reports_to is not None:
        emp["reports_to"] = reports_to
    env.db.employees.insert_one(emp)
    return emp


def _post(env, msg, phone=_PHONE):
    body = {"from": phone, "id": "wamid.TEST", "timestamp": _TS, **msg}
    return env.client.post("/api/whatsapp/webhook", json={
        "object": "whatsapp_business_account",
        "entry": [{"changes": [{"value": {"messages": [body]}}]}],
    })


def _text(env, body, timestamp=_TS):
    return _post(env, {
        "type": "text",
        "text": {"body": body},
        "timestamp": timestamp,
        "id": f"wamid.TEXT.{len(env.marks)}",
    })


def _last_session(env):
    return env.db.sessions.docs[-1]


def _last_notification(env):
    return env.db.notifications.docs[-1]


class TestParseEmployeeCommand:
    @pytest.mark.parametrize("raw, expected", [
        ("/employee Rahul Sharma", {"action": "employee", "name": "Rahul Sharma", "note": ""}),
        ("  /EMPLOYEE   rahul sharma  ", {"action": "employee", "name": "rahul sharma", "note": ""}),
        ("/employee Rahul Sharma: call tomorrow", {"action": "employee", "name": "Rahul Sharma", "note": "call tomorrow"}),
        ("/employee Rahul Sharma: a: b", {"action": "employee", "name": "Rahul Sharma", "note": "a: b"}),
        ("/employee Rahul Sharma\nSecond line here", {"action": "employee", "name": "Rahul Sharma", "note": "Second line here"}),
        ("/done", {"action": "clear"}),
        ("  /DONE now  ", {"action": "clear"}),
        ("/employee off", {"action": "clear"}),
        ("/employee NONE", {"action": "clear"}),
        ("/employee", {"action": "unresolved", "note": "", "lookup": "not_found"}),
        ("/employee : just a note", {"action": "unresolved", "note": "just a note", "lookup": "not_found"}),
        ("x" * 81, None),
        ("/employees Rahul", None),
        ("/employeeRahul", None),
        ("note: /employee Rahul", None),
        ("hello team", None),
        ("/note hello", None),
    ])
    def test_grammar(self, raw, expected):
        assert wr.parse_employee_command(raw) == expected

    def test_overlong_name_unresolved(self):
        cmd = wr.parse_employee_command(f"/employee {'a' * 81}: note")
        assert cmd == {"action": "unresolved", "note": "note", "lookup": "not_found"}


class TestNormalizeAndTTL:
    def test_normalize_name(self):
        assert wec.normalize_name("  José  O'Connor-Prasad  ") == "jose o connor prasad"
        assert wec.normalize_name("Rahul_Sharma.") == "rahul sharma"
        assert wec.normalize_name(None) == ""

    @pytest.mark.parametrize("value, expected", [
        (None, 30), ("10", 10), ("1", 5), ("999", 240), ("garbage", 30), ("0", 5),
    ])
    def test_context_ttl_minutes(self, monkeypatch, value, expected):
        if value is None:
            monkeypatch.delenv("WHATSAPP_EMPLOYEE_CONTEXT_MINUTES", raising=False)
        else:
            monkeypatch.setenv("WHATSAPP_EMPLOYEE_CONTEXT_MINUTES", value)
        assert wec.context_ttl_minutes() == expected


class TestResolveEmployee:
    def test_tier1_exact_full_name_wins(self, env):
        user = _seed_user(env)
        exact = _seed_employee(env, "Rahul Sharma")
        _seed_employee(env, "Rahul Sharma Junior")
        status, emp = wec.resolve_employee(env.db, user, "rahul-sharma")
        assert status == "resolved"
        assert emp["_id"] == exact["_id"]

    def test_missing_status_treated_as_active(self, env):
        user = _seed_user(env)
        emp = _seed_employee(env, "Legacy Person", status=None)
        assert "status" not in env.db.employees.docs[0]
        status, resolved = wec.resolve_employee(env.db, user, "Legacy Person")
        assert status == "resolved"
        assert resolved["_id"] == emp["_id"]

        wec.set_context(env.db, user, emp["_id"], "200")
        assert wec.get_active_employee(env.db, user, "200") == emp["_id"]

    def test_inactive_and_non_active_statuses_excluded(self, env):
        user = _seed_user(env)
        _seed_employee(env, "Gone Person", status="inactive")
        assert wec.resolve_employee(env.db, user, "Gone Person") == ("not_found", None)
        env.db.employees.clear()
        _seed_employee(env, "Gone Person", status="suspended")
        assert wec.resolve_employee(env.db, user, "Gone Person") == ("not_found", None)

    def test_missing_status_still_respects_org_and_scope(self, env):
        manager = ObjectId()
        user = _seed_user(env, role="manager", linked_employee_id=manager)
        in_scope = _seed_employee(env, "Legacy Report", status=None, reports_to=manager)
        _seed_employee(env, "Legacy Other", status=None, reports_to=ObjectId())
        _seed_employee(env, "Legacy Foreign", status=None, org_id=_OTHER_ORG)

        status, resolved = wec.resolve_employee(env.db, user, "Legacy Report")
        assert status == "resolved"
        assert resolved["_id"] == in_scope["_id"]
        assert wec.resolve_employee(env.db, user, "Legacy Other") == ("not_found", None)
        assert wec.resolve_employee(env.db, user, "Legacy Foreign") == ("not_found", None)

        other_org_user = _seed_user(env, role="admin", org_id=_OTHER_ORG, phone="918888888888")
        status, resolved = wec.resolve_employee(env.db, other_org_user, "Legacy Foreign")
        assert status == "resolved"
        assert resolved["org_id"] == _OTHER_ORG

    def test_tier2_prefix_tokens_and_ambiguity(self, env):
        user = _seed_user(env)
        e1 = _seed_employee(env, "Rahul Sharma")
        status, emp = wec.resolve_employee(env.db, user, "rah sha")
        assert (status, emp["_id"]) == ("resolved", e1["_id"])
        _seed_employee(env, "Rahul Shah")
        status, emp = wec.resolve_employee(env.db, user, "rah sha")
        assert (status, emp) == ("ambiguous", None)

    def test_single_token_matches_exact_or_prefix_only(self, env):
        user = _seed_user(env)
        e1 = _seed_employee(env, "Ananya Patel")
        assert wec.resolve_employee(env.db, user, "PATEL") == ("resolved", e1)
        assert wec.resolve_employee(env.db, user, "ananya") == ("resolved", e1)
        _seed_employee(env, "Rohan Patel")
        assert wec.resolve_employee(env.db, user, "Patel") == ("ambiguous", None)
        _seed_employee(env, "Rahul Sharma")
        rahul = env.db.employees.find_one({"encrypted": {"name": "Rahul Sharma"}})
        assert wec.resolve_employee(env.db, user, "rah") == ("resolved", rahul)
        assert wec.resolve_employee(env.db, user, "xyz") == ("not_found", None)

    def test_inactive_other_org_and_broken_pii_skipped(self, env):
        user = _seed_user(env)
        _seed_employee(env, "Inactive Star", status="inactive")
        _seed_employee(env, "Other Org Star", org_id=_OTHER_ORG)
        _seed_employee(env, "Broken Star", broken=True)
        assert wec.resolve_employee(env.db, user, "Star") == ("not_found", None)
        valid = _seed_employee(env, "Star Plus")
        assert wec.resolve_employee(env.db, user, "Star") == ("resolved", valid)

    def test_manager_scope_and_fail_closed(self, env):
        manager = ObjectId()
        user = _seed_user(env, role="manager", linked_employee_id=manager)
        report = _seed_employee(env, "Team Member", reports_to=manager)
        _seed_employee(env, "Other Member", reports_to=ObjectId())
        assert wec.resolve_employee(env.db, user, "Team Member") == ("resolved", report)
        assert wec.resolve_employee(env.db, user, "Other Member") == ("not_found", None)

        for bad_user in (
            {"org_id": _ORG, "role": "unknown"},
            {"org_id": _ORG, "role": "user"},
            {"org_id": _ORG, "role": "manager"},
            {"org_id": _ORG, "role": "manager", "linked_employee_id": "not-an-oid"},
            {"org_id": _OTHER_ORG, "role": "admin"},
            {"role": "admin"},
        ):
            assert wec.resolve_employee(env.db, bad_user, "Team Member") == ("not_found", None)
        assert wec.resolve_employee(env.db, user, "") == ("not_found", None)


class TestContextLifecycle:
    def test_set_refresh_and_clear(self, env):
        user = _seed_user(env)
        emp = _seed_employee(env, "Zephyr Name")
        ttl = wec.set_context(env.db, user, emp["_id"], "100")
        assert ttl == 30
        doc = env.db.whatsapp_contexts.find_one({"user_id": user["_id"]})
        assert doc["employee_id"] == emp["_id"]
        assert doc["org_id"] == _ORG
        assert doc["set_ts"] == 100
        assert "Zephyr" not in json.dumps(doc, default=str)

        wec.set_context(env.db, user, emp["_id"], "200")
        assert len(env.db.whatsapp_contexts.docs) == 1
        assert env.db.whatsapp_contexts.docs[0]["set_ts"] == 200
        assert wec.get_active_employee(env.db, user, "200") == emp["_id"]

        wec.clear_context(env.db, user)
        assert env.db.whatsapp_contexts.docs == []

    def test_expired_ordering_org_and_employee_revalidation(self, env):
        user = _seed_user(env)
        emp = _seed_employee(env, "Rahul Sharma")
        wec.set_context(env.db, user, emp["_id"], "200")
        assert wec.get_active_employee(env.db, user, "199") is None
        assert len(env.db.whatsapp_contexts.docs) == 1
        assert wec.get_active_employee(env.db, user, "200") == emp["_id"]

        env.db.whatsapp_contexts.docs[0]["expires_at"] = datetime.now(timezone.utc) - timedelta(minutes=1)
        assert wec.get_active_employee(env.db, user, "200") is None
        assert env.db.whatsapp_contexts.docs == []

        wec.set_context(env.db, user, emp["_id"], "200")
        env.db.whatsapp_contexts.docs[0]["org_id"] = _OTHER_ORG
        assert wec.get_active_employee(env.db, user, "200") is None
        assert env.db.whatsapp_contexts.docs == []

        wec.set_context(env.db, user, emp["_id"], "200")
        env.db.employees.docs[0]["status"] = "inactive"
        assert wec.get_active_employee(env.db, user, "200") is None
        assert env.db.whatsapp_contexts.docs == []

        _seed_employee(env, "Rahul Sharma")
        wec.set_context(env.db, user, emp["_id"], "200")
        env.db.whatsapp_contexts.docs[0]["employee_id"] = "bad-id"
        assert wec.get_active_employee(env.db, user, "200") is None
        assert env.db.whatsapp_contexts.docs == []

    def test_manager_scope_revocation_clears_context(self, env):
        manager = ObjectId()
        user = _seed_user(env, role="manager", linked_employee_id=manager)
        emp = _seed_employee(env, "Direct Report", reports_to=manager)
        wec.set_context(env.db, user, emp["_id"], "200")
        assert wec.get_active_employee(env.db, user, "200") == emp["_id"]

        user["linked_employee_id"] = ObjectId()
        assert wec.get_active_employee(env.db, user, "200") is None
        assert env.db.whatsapp_contexts.docs == []

    def test_indexes_registered(self, env):
        extensions._init_indexes(env.db)
        assert ("user_id", {"unique": True, "background": True}) in env.db.whatsapp_contexts.indexes
        assert ("expires_at", {"expireAfterSeconds": 0, "background": True}) in env.db.whatsapp_contexts.indexes


class TestEmployeeCommandFlow:
    def test_set_context_then_plain_text_saves_assigned_transcribed_session(self, env):
        user = _seed_user(env)
        emp = _seed_employee(env, "Rahul Sharma")
        assert _text(env, "/employee Rahul Sharma").status_code == 200
        assert env.sent == []
        assert env.db.sessions.docs == []
        assert env.marks == ["wamid.TEXT.0"]
        assert len(env.db.audit_log.docs) == 1
        assert env.db.audit_log.docs[0]["action"] == "whatsapp.employee_context_set"
        assert env.db.audit_log.docs[0]["target_id"] == str(emp["_id"])
        assert env.db.audit_log.docs[0]["meta"] == {"ttl_minutes": 30}

        assert _text(env, "Discussed leave policy").status_code == 200
        session = _last_session(env)
        assert session["employee_id"] == emp["_id"]
        assert session["status"] == "transcribed"
        assert session["analyses"] == {}
        assert session["source"] == "whatsapp_dictation"
        assert session["transcript"]["raw"] == "Discussed leave policy"
        assert session["created_by"] == user["_id"]
        notif = _last_notification(env)
        assert notif["type"] == "session_ready"
        assert notif["employee_id"] == emp["_id"]
        assert notif["needs_employee"] is False
        assert env.db.audit_log.docs[-1]["action"] == "whatsapp.session_created"
        assert env.db.audit_log.docs[-1]["meta"] == {
            "employee_id": str(emp["_id"]), "assigned": True,
        }
        assert env.sent == []

    @pytest.mark.parametrize("body", [
        "/employee Rahul Sharma: Note text",
        "/employee Rahul Sharma\nNote text",
    ])
    def test_inline_note_sets_context_and_creates_session(self, env, body):
        _seed_user(env)
        emp = _seed_employee(env, "Rahul Sharma")
        assert _text(env, body).status_code == 200
        session = _last_session(env)
        assert session["employee_id"] == emp["_id"]
        assert session["transcript"]["raw"] == "Note text"
        assert _last_notification(env)["employee_id"] == emp["_id"]
        assert env.sent == []

    def test_active_context_applies_to_voice_audio_txt_note_and_forwarded(self, env):
        _seed_user(env)
        emp = _seed_employee(env, "Rahul Sharma")
        _text(env, "/employee Rahul Sharma")
        before = len(env.db.sessions.docs)

        assert _post(env, {
            "type": "audio", "audio": {"id": "MEDIAVOICE", "mime_type": "audio/ogg"},
        }).status_code == 200
        assert _post(env, {
            "type": "document",
            "document": {"id": "MEDIATXT", "mime_type": "text/plain", "filename": "notes.txt"},
        }).status_code == 200
        assert _post(env, {
            "type": "document",
            "document": {"id": "MEDIAAUDIO", "mime_type": "audio/mpeg", "filename": "clip.mp3"},
        }).status_code == 200
        assert _text(env, "/note A typed note").status_code == 200
        assert _post(env, {
            "type": "text",
            "text": {"body": "Forwarded chat"},
            "context": {"forwarded": True},
        }).status_code == 200

        assert len(env.db.sessions.docs) == before + 5
        assert all(s["employee_id"] == emp["_id"] for s in env.db.sessions.docs[before:])
        assert env.db.sessions.docs[before + 3]["transcript"]["raw"] == "A typed note"
        assert all(n["employee_id"] == emp["_id"] for n in env.db.notifications.docs)
        assert env.sent == []

    def test_unknown_slash_command_ignored_while_context_active(self, env):
        _seed_user(env)
        _seed_employee(env, "Rahul Sharma")
        _text(env, "/employee Rahul Sharma")
        before_marks = len(env.marks)
        before_sessions = len(env.db.sessions.docs)
        assert _text(env, "/unknown something").status_code == 200
        assert len(env.marks) == before_marks
        assert len(env.db.sessions.docs) == before_sessions
        assert env.sent == []

    @pytest.mark.parametrize("cmd", ["/done", "/employee off", "/employee NONE"])
    def test_clear_commands_restore_default_behavior(self, env, cmd):
        _seed_user(env)
        _seed_employee(env, "Rahul Sharma")
        _text(env, "/employee Rahul Sharma")
        assert _text(env, cmd).status_code == 200
        assert env.db.whatsapp_contexts.docs == []
        before_marks = len(env.marks)
        assert _text(env, "plain greeting").status_code == 200
        assert len(env.marks) == before_marks
        assert len(env.db.sessions.docs) == 0
        assert env.sent and "Employee set karne" in env.sent[-1]

    def test_unresolved_name_with_note_creates_unassigned_session(self, env):
        _seed_user(env)
        _seed_employee(env, "Rahul Sharma")
        assert _text(env, "/employee Nobody Knows").status_code == 200
        assert env.db.whatsapp_contexts.docs == []
        assert env.db.sessions.docs == []

        assert _text(env, "/employee Nobody Knows: please assign").status_code == 200
        session = _last_session(env)
        assert session["employee_id"] is None
        assert session["needs_employee"] is True
        assert session["employee_lookup"] == "not_found"
        assert session["status"] == "transcribed"
        notif = _last_notification(env)
        assert notif["employee_id"] is None
        assert notif["needs_employee"] is True
        assert env.db.audit_log.docs[-1]["meta"] == {
            "employee_id": None, "assigned": False,
        }
        assert env.sent == []

    def test_ambiguous_name_with_note_creates_unassigned_session(self, env):
        _seed_user(env)
        _seed_employee(env, "Rahul Sharma")
        _seed_employee(env, "Rahul Shah")
        assert _text(env, "/employee Rahul Sha: a note").status_code == 200
        session = _last_session(env)
        assert session["employee_id"] is None
        assert session["needs_employee"] is True
        assert session["employee_lookup"] == "ambiguous"
        assert _last_notification(env)["needs_employee"] is True
        assert env.db.whatsapp_contexts.docs == []

    def test_empty_name_with_note_is_unresolved(self, env):
        _seed_user(env)
        assert _text(env, "/employee : a note").status_code == 200
        assert _last_session(env)["employee_id"] is None
        assert _last_session(env)["needs_employee"] is True
        assert _last_notification(env)["employee_id"] is None

    def test_no_context_behavior_unchanged(self, env):
        _seed_user(env)
        assert _text(env, "hi there").status_code == 200
        assert len(env.sent) == 1
        assert "Employee set karne" in env.sent[0]
        assert env.db.sessions.docs == []

        assert _text(env, "/note My own note").status_code == 200
        session = _last_session(env)
        assert session["employee_id"] is None
        assert "needs_employee" not in session
        assert _last_notification(env)["needs_employee"] is False
        assert env.db.whatsapp_contexts.docs == []

    def test_manager_cannot_set_out_of_scope_employee(self, env):
        manager = ObjectId()
        _seed_user(env, role="manager", linked_employee_id=manager)
        _seed_employee(env, "Other Employee", reports_to=ObjectId())
        assert _text(env, "/employee Other Employee").status_code == 200
        assert env.db.whatsapp_contexts.docs == []
        assert env.db.sessions.docs == []
        assert env.sent == []


class TestEmployeeResolutionNotice:
    @pytest.mark.parametrize(
        "ambiguous,note",
        [(False, ""), (False, ": save this note"), (True, ""), (True, ": save this note")],
    )
    def test_unresolved_employee_notice_is_generic_and_in_app_only(
        self, env, ambiguous, note
    ):
        _seed_user(env)
        if ambiguous:
            _seed_employee(env, "Rahul Sharma")
            _seed_employee(env, "Rahul Shah")
            typed_name = "Rahul Sha"
            expected = "More than one employee matches that name. Use the full name."
        else:
            typed_name = "Private Person"
            expected = (
                "Could not find a unique active employee for that name. "
                "Check the name and try again."
            )

        assert _text(env, f"/employee {typed_name}{note}").status_code == 200

        notices = [
            item for item in env.db.notifications.docs
            if item.get("type") == "whatsapp_notice"
        ]
        assert len(notices) == 1
        assert notices[0]["category"] == "activity"
        assert notices[0]["headline"] == "WhatsApp: employee not set"
        assert notices[0]["summary"] == expected
        assert typed_name not in json.dumps(notices[0], default=str)
        assert env.sent == []
        if note:
            assert _last_session(env)["employee_id"] is None
        else:
            assert env.db.sessions.docs == []

    def test_unresolved_notice_is_rate_limited_per_user_per_minute(self, env):
        user = _seed_user(env)

        assert _text(env, "/employee Missing One").status_code == 200
        assert _text(env, "/employee Missing Two").status_code == 200

        notices = [
            item for item in env.db.notifications.docs
            if item.get("type") == "whatsapp_notice"
        ]
        assert len(notices) == 1
        assert env.sent == []
        assert sum(
            item.get("key") == f"whatsapp_notice:{user['_id']}"
            for item in env.db.rate_limits.docs
        ) == 1


class TestNoEmployeeNamesOrTranscriptsInOutputs:
    def test_no_pii_in_logs_context_notifications_audit_or_replies(self, env, caplog):
        _seed_user(env)
        name = "Zephyrine Quicksilver-Vale"
        transcript = "SUBMARINE-BLUEPRINT-7319"
        _seed_employee(env, name)

        with caplog.at_level(logging.INFO):
            _text(env, f"/employee {name}")
            _text(env, f"/note {transcript}")

        assert name.casefold() not in caplog.text.casefold()
        assert transcript not in caplog.text
        assert name not in " ".join(env.sent)
        assert transcript not in " ".join(env.sent)
        assert name not in json.dumps(env.db.whatsapp_contexts.docs, default=str)
        assert transcript not in json.dumps(env.db.whatsapp_contexts.docs, default=str)
        assert name not in json.dumps(env.db.audit_log.docs, default=str)
        assert transcript not in json.dumps(env.db.audit_log.docs, default=str)
        notif = _last_notification(env)
        assert name not in json.dumps(notif, default=str)
        assert transcript not in json.dumps(
            {k: v for k, v in notif.items() if k != "summary"}, default=str
        )
        assert transcript in notif["summary"]


class TestEmployeeScopeFilterRegression:
    def test_employee_scope_filter_for_user(self, env):
        linked = ObjectId()
        assert employees_mod.employee_scope_filter_for_user(
            env.db, str(_ORG), {"org_id": _ORG, "role": "admin"}
        ) == {}
        assert employees_mod.employee_scope_filter_for_user(
            env.db, str(_ORG), {"org_id": str(_ORG), "role": "manager", "linked_employee_id": linked}
        ) == {"reports_to": linked}
        assert employees_mod.employee_scope_filter_for_user(
            env.db, str(_ORG), {"org_id": _ORG, "role": "manager", "linked_employee_id": str(linked)}
        ) == {"reports_to": linked}
        for bad in (
            {"org_id": _ORG, "role": "manager"},
            {"org_id": _ORG, "role": "manager", "linked_employee_id": "bad"},
            {"org_id": _ORG, "role": "unknown"},
            {"org_id": _OTHER_ORG, "role": "admin"},
            None,
        ):
            assert employees_mod.employee_scope_filter_for_user(env.db, str(_ORG), bad) == employees_mod._NEVER_MATCH

    def test_session_based_scope_filter_delegates(self, env):
        uid = ObjectId()
        linked = ObjectId()
        env.db.users.insert_one({
            "_id": uid, "org_id": _ORG, "role": "manager", "linked_employee_id": linked,
        })
        with env.app.test_request_context():
            flask_session["user_id"] = str(uid)
            assert employees_mod._employee_scope_filter(env.db, str(_ORG)) == {"reports_to": linked}
            flask_session["user_id"] = "invalid"
            assert employees_mod._employee_scope_filter(env.db, str(_ORG)) == employees_mod._NEVER_MATCH
