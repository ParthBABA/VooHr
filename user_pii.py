"""Helpers for encrypted user profile fields."""

from field_encryption import decrypt_fields, encrypt_fields


def set_user_encrypted_field(
    db,
    user_doc: dict,
    field: str,
    value: str | None,
    *,
    set_fields: dict | None = None,
    unset_fields: tuple[str, ...] = (),
) -> None:
    """Update one encrypted user field without dropping concurrent PII changes."""
    user_id = user_doc["_id"]
    current = user_doc

    for attempt in range(2):
        wrapped_dek = current.get("wrapped_dek")
        pii = decrypt_fields(current.get("encrypted"), wrapped_dek or "")
        if value is None or value == "":
            pii.pop(field, None)
        else:
            pii[field] = value

        encrypted, new_wrapped_dek = encrypt_fields(pii)
        values = {"encrypted": encrypted, "wrapped_dek": new_wrapped_dek}
        values.update(set_fields or {})
        update = {"$set": values}
        if unset_fields:
            update["$unset"] = {name: "" for name in unset_fields}

        result = db.users.update_one(
            {"_id": user_id, "wrapped_dek": wrapped_dek},
            update,
        )
        if result.matched_count:
            return

        if attempt == 0:
            current = db.users.find_one({"_id": user_id})
            if not current:
                raise RuntimeError("Cannot update encrypted fields for a missing user.")

    raise RuntimeError("User encrypted fields changed during both update attempts.")


def get_user_phone(user_doc: dict | None, decrypted_fields: dict | None = None) -> str | None:
    """Return a user's decrypted phone, falling back to legacy fields during migration."""
    if not user_doc:
        return None

    pii = decrypted_fields
    if pii is None:
        pii = decrypt_fields(
            user_doc.get("encrypted"),
            user_doc.get("wrapped_dek", ""),
        )

    number = (pii.get("phone") or "").strip()
    if not number:
        number = (user_doc.get("phone_number") or "").strip()
    if not number:
        whatsapp = user_doc.get("whatsapp") or {}
        number = (whatsapp.get("phone_number") or "").strip()
    if not number:
        return None
    return number
