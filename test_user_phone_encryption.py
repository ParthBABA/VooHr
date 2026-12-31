import copy
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

os.environ.setdefault("SECRET_KEY", "test-secret-key")

import pytest
from bson import ObjectId
from flask import Flask
from pymongo.errors import DuplicateKeyError

import api
import extensions
import field_encryption
import reminders
import scripts.migrate_encrypt_user_phones as phone_migration
import user_pii
import whatsapp_routes
from blind_index import blind_index


def _get_path(doc, path):
    value = doc
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _set_path(doc, path, value):
    parts = path.split(".")
    current = doc
    for part in parts[:-1]:
        current = current.setdefault(part, {})
    current[parts[-1]] = value


def _unset_path(doc, path):
    parts = path.split(".")
    current = doc
    for part in parts[:-1]:
        current = current.get(part)
        if not isinstance(current, dict):
            return
    current.pop(parts[-1], None)


class _Collection:
    def __init__(self, name):
        self.name = name
        self.docs = []
        self.indexes = {"_id_": {"key": [("_id", 1)]}}
        self.created_indexes = []

    def _matches(self, doc, query):
        for key, expected in query.items():
            value = _get_path(doc, key)
            if isinstance(expected, dict):
                if "$ne" in expected and value == expected["$ne"]:
                    return False
                if "$exists" in expected and (value is not None) != expected["$exists"]:
                    return False
                if "$type" in expected and expected["$type"] == "string" and not isinstance(value, str):
                    return False
            elif value != expected:
                return False
        return True

    def find(self, query=None):
        return [copy.deepcopy(doc) for doc in self.docs if self._matches(doc, query or {})]

    def find_one(self, query, projection=None):
        for doc in self.docs:
            if self._matches(doc, query):
                return copy.deepcopy(doc)
        return None

    def update_one(self, query, update, upsert=False):
        doc = next((item for item in self.docs if self._matches(item, query)), None)
        if doc is None and not upsert:
            return SimpleNamespace(matched_count=0)
        if doc is None:
            doc = {}
            for key, value in query.items():
                if not isinstance(value, dict):
                    _set_path(doc, key, value)
            doc.setdefault("_id", ObjectId())
            self.docs.append(doc)

        values = update.get("$set", {})
        if self.name == "users" and "phone_hash" in values:
            duplicate = any(
                item is not doc and item.get("phone_hash") == values["phone_hash"]
                for item in self.docs
            )
            if duplicate:
                raise DuplicateKeyError("duplicate phone_hash")
        for key, value in values.items():
            _set_path(doc, key, copy.deepcopy(value))
        for key in update.get("$unset", {}):
            _unset_path(doc, key)
        for key, amount in update.get("$inc", {}).items():
            _set_path(doc, key, (_get_path(doc, key) or 0) + amount)
        return SimpleNamespace(matched_count=1)

    def delete_many(self, query):
        keep = [doc for doc in self.docs if not self._matches(doc, query)]
        deleted = len(self.docs) - len(keep)
        self.docs = keep
        return SimpleNamespace(deleted_count=deleted)

    def count_documents(self, query):
        return sum(self._matches(doc, query) for doc in self.docs)

    def create_index(self, keys, **kwargs):
        self.created_indexes.append((keys, kwargs))
        name = kwargs.get("name", str(keys))
        self.indexes[name] = {"key": keys, **kwargs}
        return name

    def index_information(self):
        return copy.deepcopy(self.indexes)

    def drop_index(self, name):
        self.indexes.pop(name, None)


class _DB:
    def __init__(self):
        self.users = _Collection("users")
        self.phone_otps = _Collection("phone_otps")
        self.rate_limits = _Collection("rate_limits")
        self.organizations = _Collection("organizations")


@pytest.fixture
def test_crypto(monkeypatch):
    monkeypatch.setattr(field_encryption, "wrap_data_key", lambda dek: dek)
    monkeypatch.setattr(field_encryption, "unwrap_data_key", lambda wrapped: wrapped)
    monkeypatch.setattr(user_pii, "encrypt_fields", field_encryption.encrypt_fields)
    monkeypatch.setattr(user_pii, "decrypt_fields", field_encryption.decrypt_fields)
    monkeypatch.setattr(api, "decrypt_fields", field_encryption.decrypt_fields)
    monkeypatch.setenv("HASH_INDEX_SECRET", "test-phone-hash-secret")


def _encrypted_user(user_id=None):
    encrypted, wrapped_dek = field_encryption.encrypt_fields(
        {"name": "Test User", "email": "user@example.com"}
    )
    return {
        "_id": user_id or ObjectId(),
        "encrypted": encrypted,
        "wrapped_dek": wrapped_dek,
        "role": "user",
        "org_id": ObjectId(),
    }


def _api_client(db, monkeypatch, user_id):
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY="test-secret-key")
    app.register_blueprint(api.api_bp, url_prefix="/api")
    monkeypatch.setattr(api, "get_db", lambda: db)
    monkeypatch.setattr(api, "_check_auth", lambda: str(user_id))
    monkeypatch.setattr(api, "_client_ip", lambda: "127.0.0.1")
    monkeypatch.setattr(api, "check_rate_limit", lambda *args: (True, 0))
    monkeypatch.setattr(api, "record_rate_limit_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(api, "is_configured", lambda: True)
    return app.test_client()


def test_link_flow_encrypts_phone_and_preserves_existing_pii(monkeypatch, test_crypto, caplog):
    db = _DB()
    user = _encrypted_user()
    db.users.docs.append(copy.deepcopy(user))
    client = _api_client(db, monkeypatch, user["_id"])
    sent = {}
    monkeypatch.setattr(api, "send_otp_message", lambda phone, otp: sent.update(phone=phone, otp=otp) or True)

    response = client.post(
        "/api/settings/phone/request-otp",
        json={"phone": "+91 79835 82371"},
    )
    assert response.status_code == 200
    otp_doc = db.phone_otps.docs[0]
    assert "phone" not in otp_doc
    assert otp_doc["phone_hash"] == blind_index("917983582371")

    response = client.post(
        "/api/settings/phone/verify-otp",
        json={"phone": "917983582371", "otp": sent["otp"]},
    )
    assert response.status_code == 200
    stored = db.users.find_one({"_id": user["_id"]})
    assert "phone_number" not in stored
    assert "phone" in stored["encrypted"]
    assert stored["phone_hash"] == blind_index("917983582371")
    assert field_encryption.decrypt_fields(
        stored["encrypted"], stored["wrapped_dek"]
    ) == {
        "name": "Test User",
        "email": "user@example.com",
        "phone": "917983582371",
    }
    me_response = client.get("/api/me")
    assert me_response.status_code == 200
    assert me_response.json["phone_number"] == "917983582371"
    assert "917983582371" not in caplog.text


def test_duplicate_phone_is_rejected_by_lookup_and_unique_index(
    monkeypatch, test_crypto
):
    db = _DB()
    first = _encrypted_user()
    first["phone_hash"] = blind_index("917983582371")
    second = _encrypted_user()
    db.users.docs.extend([first, second])
    client = _api_client(db, monkeypatch, second["_id"])
    monkeypatch.setattr(api, "send_otp_message", lambda *args: True)

    response = client.post(
        "/api/settings/phone/request-otp",
        json={"phone": "917983582371"},
    )
    assert response.status_code == 409
    assert response.json["error"] == "phone_in_use"

    with pytest.raises(DuplicateKeyError):
        db.users.update_one(
            {"_id": second["_id"], "wrapped_dek": second["wrapped_dek"]},
            {"$set": {"phone_hash": first["phone_hash"]}},
        )


def test_phone_index_definitions():
    class IndexDB:
        def __init__(self):
            self.collections = {}

        def __getattr__(self, name):
            return self.collections.setdefault(name, _Collection(name))

    db = IndexDB()
    extensions._init_indexes(db)

    user_indexes = db.users.created_indexes
    phone_index = next(kwargs for keys, kwargs in user_indexes if keys == "phone_hash")
    assert phone_index["unique"] is True
    assert phone_index["partialFilterExpression"] == {
        "phone_hash": {"$exists": True, "$type": "string"}
    }
    assert not any(keys == "phone_number" for keys, _ in user_indexes)
    assert (("user_id", 1), ("phone_hash", 1)) in [
        tuple(keys) for keys, _ in db.phone_otps.created_indexes
    ]


def test_set_user_encrypted_field_retries_after_concurrent_pii_update(
    monkeypatch, test_crypto
):
    db = _DB()
    user = _encrypted_user()
    db.users.docs.append(copy.deepcopy(user))
    original_update = db.users.update_one
    calls = 0

    def concurrent_update(query, update, upsert=False):
        nonlocal calls
        calls += 1
        if calls == 1:
            latest = db.users.docs[0]
            latest["encrypted"], latest["wrapped_dek"] = field_encryption.encrypt_fields(
                {"name": "Updated Name", "email": "updated@example.com"}
            )
            return SimpleNamespace(matched_count=0)
        return original_update(query, update, upsert=upsert)

    monkeypatch.setattr(db.users, "update_one", concurrent_update)
    user_pii.set_user_encrypted_field(db, user, "phone", "917983582371")
    stored = db.users.find_one({"_id": user["_id"]})
    assert field_encryption.decrypt_fields(
        stored["encrypted"], stored["wrapped_dek"]
    ) == {
        "name": "Updated Name",
        "email": "updated@example.com",
        "phone": "917983582371",
    }


@pytest.mark.parametrize("sender", ["917983582371", "+91 79835 82371"])
def test_inbound_lookup_uses_phone_hash_for_format_variants(
    monkeypatch, test_crypto, sender, caplog
):
    db = _DB()
    user = _encrypted_user()
    user["encrypted"], user["wrapped_dek"] = field_encryption.encrypt_fields(
        {"name": "Test User", "email": "user@example.com", "phone": "917983582371"}
    )
    user["phone_hash"] = blind_index("917983582371")
    db.users.docs.append(user)
    sent = []
    marks = []
    monkeypatch.setattr(whatsapp_routes, "check_rate_limit", lambda *args: (True, 0))
    monkeypatch.setattr(whatsapp_routes, "record_rate_limit_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(whatsapp_routes, "mark_read", lambda mid: marks.append(mid) or True)
    monkeypatch.setattr(
        whatsapp_routes,
        "send_message",
        lambda phone, text: sent.append(text) or True,
    )
    monkeypatch.setenv("WHATSAPP_PHONE_LEGACY_LOOKUP", "false")

    whatsapp_routes._handle_inbound_message(
        db,
        {"from": sender, "id": "wamid.LOOKUP", "type": "text", "text": {"body": "/employee"}},
    )

    assert sent == []
    assert marks == ["wamid.LOOKUP"]
    assert "917983582371" not in caplog.text


@pytest.mark.parametrize("legacy_enabled", [True, False])
def test_inbound_legacy_lookup_flag(monkeypatch, test_crypto, legacy_enabled):
    db = _DB()
    db.users.docs.append({
        "_id": ObjectId(),
        "phone_number": "917983582371",
    })
    sent = []
    marks = []
    monkeypatch.setattr(whatsapp_routes, "check_rate_limit", lambda *args: (True, 0))
    monkeypatch.setattr(whatsapp_routes, "record_rate_limit_event", lambda *args, **kwargs: None)
    monkeypatch.setattr(whatsapp_routes, "mark_read", lambda mid: marks.append(mid) or True)
    monkeypatch.setattr(
        whatsapp_routes,
        "send_message",
        lambda phone, text: sent.append(text) or True,
    )
    monkeypatch.setenv(
        "WHATSAPP_PHONE_LEGACY_LOOKUP",
        "true" if legacy_enabled else "false",
    )

    whatsapp_routes._handle_inbound_message(
        db,
        {"from": "917983582371", "id": "wamid.LOOKUP", "type": "text", "text": {"body": "/employee"}},
    )

    if legacy_enabled:
        assert sent == []
        assert marks == ["wamid.LOOKUP"]
    else:
        assert len(sent) == 1
        assert "isn't linked" in sent[0]
        assert marks == []


def test_reminder_phone_reads_encrypted_and_legacy_fields(test_crypto):
    user = _encrypted_user()
    encrypted, wrapped_dek = field_encryption.encrypt_fields(
        {"name": "Test User", "phone": "917983582371"}
    )
    user.update(encrypted=encrypted, wrapped_dek=wrapped_dek)
    assert reminders._reminder_phone_number(user) == "917983582371"
    assert user_pii.get_user_phone({"whatsapp": {"phone_number": "+91 79835 82371"}}) == "+91 79835 82371"


def test_unlink_clears_all_phone_fields_and_preserves_other_pii(
    monkeypatch, test_crypto
):
    db = _DB()
    user = _encrypted_user()
    encrypted, wrapped_dek = field_encryption.encrypt_fields(
        {"name": "Test User", "email": "user@example.com", "phone": "917983582371"}
    )
    user.update(
        encrypted=encrypted,
        wrapped_dek=wrapped_dek,
        phone_hash=blind_index("917983582371"),
        phone_number="917983582371",
        whatsapp={"phone_number": "917983582371"},
    )
    db.users.docs.append(user)
    client = _api_client(db, monkeypatch, user["_id"])

    response = client.delete("/api/settings/phone")
    assert response.status_code == 200
    stored = db.users.find_one({"_id": user["_id"]})
    assert "phone_hash" not in stored
    assert "phone_number" not in stored
    assert "phone_number" not in stored.get("whatsapp", {})
    assert "phone" not in stored["encrypted"]
    assert field_encryption.decrypt_fields(
        stored["encrypted"], stored["wrapped_dek"]
    ) == {"name": "Test User", "email": "user@example.com"}


def test_phone_otp_expiry_attempts_and_rate_limit_are_preserved(
    monkeypatch, test_crypto
):
    db = _DB()
    user = _encrypted_user()
    db.users.docs.append(user)
    client = _api_client(db, monkeypatch, user["_id"])
    phone_hash = blind_index("917983582371")
    base = {
        "user_id": user["_id"],
        "phone_hash": phone_hash,
        "otp_hash": api._phone_otp_hash("123456"),
        "attempts": 0,
    }
    now = datetime.now(timezone.utc)

    db.phone_otps.docs.append({**base, "expires_at": now - timedelta(seconds=1)})
    response = client.post(
        "/api/settings/phone/verify-otp",
        json={"phone": "917983582371", "otp": "123456"},
    )
    assert response.json["error"] == "expired"
    db.phone_otps.docs.clear()

    db.phone_otps.docs.append({**base, "expires_at": now + timedelta(minutes=5), "attempts": 5})
    response = client.post(
        "/api/settings/phone/verify-otp",
        json={"phone": "917983582371", "otp": "123456"},
    )
    assert response.status_code == 429
    assert response.json["error"] == "too_many_attempts"
    db.phone_otps.docs.clear()

    db.phone_otps.docs.append({**base, "expires_at": now + timedelta(minutes=5)})
    response = client.post(
        "/api/settings/phone/verify-otp",
        json={"phone": "917983582371", "otp": "000000"},
    )
    assert response.status_code == 400
    assert db.phone_otps.docs[0]["attempts"] == 1

    monkeypatch.setattr(api, "check_rate_limit", lambda *args: (False, 60))
    response = client.post(
        "/api/settings/phone/request-otp",
        json={"phone": "917983582371"},
    )
    assert response.status_code == 429


def test_migration_dry_run_apply_conflicts_and_no_plaintext_output(
    capsys, test_crypto
):
    db = _DB()
    encrypted, wrapped_dek = field_encryption.encrypt_fields(
        {"name": "Test User", "email": "user@example.com"}
    )
    legacy = {
        "_id": ObjectId(),
        "phone_number": "917983582371",
        "encrypted": encrypted,
        "wrapped_dek": wrapped_dek,
    }
    conflict_a = {"_id": ObjectId(), "whatsapp": {"phone_number": "911234567890"}}
    conflict_b = {"_id": ObjectId(), "phone_number": "+91 12345 67890"}
    db.users.docs.extend([legacy, conflict_a, conflict_b])
    db.users.indexes["phone_number_1"] = {"key": [("phone_number", 1)]}
    db.phone_otps.docs.append({"phone": "917983582371", "otp_hash": "hashed"})
    before = copy.deepcopy(db.users.docs)

    dry_run = phone_migration.migrate_user_phones(db)
    output = capsys.readouterr().out
    assert dry_run["would_migrate"] == 1
    assert dry_run["conflicts"] == 1
    assert db.users.docs == before
    assert "917983582371" not in output
    assert str(conflict_a["_id"]) in output
    assert str(conflict_b["_id"]) in output

    applied = phone_migration.migrate_user_phones(db, apply=True)
    assert applied["migrated"] == 1
    migrated = db.users.find_one({"_id": legacy["_id"]})
    assert "phone_number" not in migrated
    assert migrated["phone_hash"] == blind_index("917983582371")
    assert field_encryption.decrypt_fields(
        migrated["encrypted"], migrated["wrapped_dek"]
    )["phone"] == "917983582371"
    assert db.phone_otps.docs == []
    assert "phone_number_1" not in db.users.index_information()

    second_run = phone_migration.migrate_user_phones(db, apply=True)
    assert second_run["migrated"] == 0
    assert second_run["conflicts"] == 1


def test_migration_requires_blind_index_secret(monkeypatch, capsys):
    monkeypatch.setattr(phone_migration, "load_dotenv", lambda: None)
    monkeypatch.delenv("HASH_INDEX_SECRET", raising=False)
    monkeypatch.delenv("JWT_SECRET", raising=False)

    with pytest.raises(SystemExit) as exc:
        phone_migration.main(["--dry-run"])

    assert exc.value.code == 2
    assert "HASH_INDEX_SECRET" in capsys.readouterr().err
