"""Migrate legacy plaintext WhatsApp phone numbers to encrypted user PII."""

import argparse
import os
from collections import defaultdict
from datetime import timezone

from dotenv import load_dotenv
from pymongo import MongoClient

from blind_index import blind_index
from user_pii import set_user_encrypted_field
from whatsapp import normalize_phone

_LEGACY_FIELDS = ("phone_number", "whatsapp.phone_number")


def _legacy_values(user):
    values = []
    if user.get("phone_number"):
        values.append(user["phone_number"])
    whatsapp = user.get("whatsapp") or {}
    if whatsapp.get("phone_number"):
        values.append(whatsapp["phone_number"])
    return values


def _drop_legacy_phone_index(users):
    for name, info in users.index_information().items():
        if info.get("key") == [("phone_number", 1)]:
            users.drop_index(name)
            return


def migrate_user_phones(db, apply=False):
    users = list(db.users.find({}))
    existing_ids_by_hash = defaultdict(set)
    candidates_by_hash = defaultdict(list)
    skipped = 0
    conflicts = 0

    for user in users:
        phone_hash = user.get("phone_hash")
        if isinstance(phone_hash, str) and phone_hash:
            existing_ids_by_hash[phone_hash].add(user["_id"])

        values = _legacy_values(user)
        if not values:
            continue
        if isinstance(phone_hash, str) and phone_hash:
            skipped += 1
            continue

        normalized = {normalize_phone(value) for value in values}
        normalized.discard("")
        if not normalized:
            skipped += 1
            continue
        if len(normalized) != 1:
            conflicts += 1
            skipped += 1
            print(f"phone conflict user_ids={user['_id']}")
            continue

        phone = normalized.pop()
        phone_hash = blind_index(phone)
        candidates_by_hash[phone_hash].append((user, phone))

    candidates = []
    for phone_hash, group in candidates_by_hash.items():
        ids = existing_ids_by_hash[phone_hash].union(
            user["_id"] for user, _ in group
        )
        if len(ids) > 1:
            conflicts += 1
            skipped += len(group)
            print("phone conflict user_ids=" + ",".join(sorted(map(str, ids))))
            continue
        candidates.extend((user, phone, phone_hash) for user, phone in group)

    migrated = 0
    if apply:
        for user, phone, phone_hash in candidates:
            set_user_encrypted_field(
                db,
                user,
                "phone",
                phone,
                set_fields={"phone_hash": phone_hash},
                unset_fields=_LEGACY_FIELDS,
            )
            migrated += 1

        db.phone_otps.delete_many({"phone": {"$exists": True}})
        _drop_legacy_phone_index(db.users)

    print(
        f"migrated={migrated} skipped={skipped} conflicts={conflicts}"
        + (f" would_migrate={len(candidates)}" if not apply else "")
    )
    return {
        "migrated": migrated,
        "skipped": skipped,
        "conflicts": conflicts,
        "would_migrate": len(candidates) if not apply else 0,
    }


def main(argv=None):
    load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Report changes without writing (default).")
    mode.add_argument("--apply", action="store_true", help="Encrypt legacy phone numbers and remove plaintext.")
    args = parser.parse_args(argv)

    if not os.environ.get("HASH_INDEX_SECRET") and not os.environ.get("JWT_SECRET"):
        parser.error("HASH_INDEX_SECRET (or JWT_SECRET fallback) must be set.")

    mongo_uri = (os.environ.get("MONGODB_URI") or "").strip()
    if not mongo_uri:
        parser.error("MONGODB_URI must be set.")

    client = MongoClient(mongo_uri, tz_aware=True, tzinfo=timezone.utc)
    try:
        db = client[os.environ.get("MONGODB_DB", "voohr")]
        migrate_user_phones(db, apply=args.apply)
    finally:
        client.close()


if __name__ == "__main__":
    main()
