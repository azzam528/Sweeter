import argparse
import os
import re
import signal
import socket
import sys
import time
from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bson import ObjectId
from pymongo import ReturnDocument

import database as db_module
import notifications as notif_module


VALID_PUBLICATION_STATUSES = (
    "draft",
    "scheduled",
    "publishing",
    "published",
    "failed",
    "cancelled",
)

PUBLISHED_POST_FILTER = {
    "$or": [
        {"publication_status": "published"},
        {"publication_status": {"$exists": False}},
    ]
}

DEFAULT_STALE_CLAIM_SECONDS = int(os.getenv("SCHEDULED_WORKER_STALE_SECONDS", "300"))
DEFAULT_MAX_PUBLISH_ATTEMPTS = int(os.getenv("SCHEDULED_WORKER_MAX_ATTEMPTS", "3"))

# Built-in fallback offsets (hours) when OS/Python environment lacks tzdata package (common on Windows)
_FALLBACK_TZ_OFFSETS_MINUTES = {
    "UTC": 0,
    "GMT": 0,
    "Etc/UTC": 0,
    "Asia/Jakarta": 420,
    "Asia/Bangkok": 420,
    "Asia/Ho_Chi_Minh": 420,
    "Asia/Makassar": 480,
    "Asia/Singapore": 480,
    "Asia/Kuala_Lumpur": 480,
    "Asia/Manila": 480,
    "Asia/Hong_Kong": 480,
    "Asia/Shanghai": 480,
    "Asia/Jayapura": 540,
    "Asia/Tokyo": 540,
    "Asia/Seoul": 540,
    "Asia/Kolkata": 330,
    "Asia/Dubai": 240,
    "Europe/London": 0,
    "Europe/Paris": 60,
    "Europe/Berlin": 60,
    "America/New_York": -300,
    "America/Chicago": -360,
    "America/Denver": -420,
    "America/Los_Angeles": -480,
    "Australia/Sydney": 600,
    "Pacific/Auckland": 720,
}

_OFFSET_STR_RE = re.compile(r"^(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?$", re.IGNORECASE)
_MENTION_RE = re.compile(r"(?:^|(?<=[^\w.@/]))@([a-zA-Z0-9_]{3,30})\b")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(dt_val: datetime = None) -> str:
    """Normalizes a datetime to fixed-width UTC ISO-8601 string for reliable sorting/range queries."""
    dt_obj = dt_val or utc_now()
    if dt_obj.tzinfo is None:
        dt_obj = dt_obj.replace(tzinfo=timezone.utc)
    else:
        dt_obj = dt_obj.astimezone(timezone.utc)
    return dt_obj.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def parse_iso_dt_utc(raw_str: str) -> datetime | None:
    """Parses an ISO-8601 timestamp string into a UTC-aware datetime (or None if invalid)."""
    if not raw_str or not isinstance(raw_str, str):
        return None
    clean = raw_str.strip()
    if not clean:
        return None
    try:
        if clean.endswith("Z"):
            clean = clean[:-1] + "+00:00"
        dt = datetime.fromisoformat(clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
        return dt
    except ValueError:
        return None


def resolve_timezone(tz_name: str = None, tz_offset_minutes=None) -> tuple[tzinfo, str]:
    """
    Resolves user timezone safely without crashing on environments missing tzdata:
    - Tries ZoneInfo(tz_name) first.
    - Falls back to built-in timezone table or +/-HH:MM offset strings.
    - Respects explicit numeric tz_offset_minutes (-720..840) when supplied.
    """
    clean_name = str(tz_name or "").strip()
    if clean_name:
        if clean_name.upper() in ("UTC", "Z", "GMT", "ETC/UTC"):
            return timezone.utc, "UTC"

        m = _OFFSET_STR_RE.match(clean_name)
        if m:
            sign = 1 if m.group(1) == "+" else -1
            hrs = int(m.group(2))
            mins = int(m.group(3) or "0")
            total_mins = sign * (hrs * 60 + mins)
            if -720 <= total_mins <= 840:
                return timezone(timedelta(minutes=total_mins)), f"UTC{m.group(1)}{hrs:02d}:{mins:02d}"

        try:
            zi = ZoneInfo(clean_name)
            return zi, clean_name
        except (ZoneInfoNotFoundError, Exception):
            if clean_name in _FALLBACK_TZ_OFFSETS_MINUTES:
                mins = _FALLBACK_TZ_OFFSETS_MINUTES[clean_name]
                return timezone(timedelta(minutes=mins)), clean_name

    if tz_offset_minutes not in (None, ""):
        try:
            mins = int(tz_offset_minutes)
            if -720 <= mins <= 840:
                sign = "+" if mins >= 0 else "-"
                abs_m = abs(mins)
                label = clean_name or f"UTC{sign}{abs_m // 60:02d}:{abs_m % 60:02d}"
                return timezone(timedelta(minutes=mins)), label
        except (TypeError, ValueError):
            pass

    return timezone.utc, "UTC"


def parse_scheduled_at_utc(
    raw_value: str,
    tz_name: str = None,
    tz_offset_minutes=None,
    now_dt: datetime = None,
    require_future: bool = True,
    max_days_ahead: int = 365,
) -> tuple[datetime, str]:
    """
    Validates user-provided scheduled timestamp:
    - Accepts timezone-aware ISO strings or local 'YYYY-MM-DDTHH:MM' converted via tz_name/tz_offset_minutes.
    - Enforces strictly future timestamps (when require_future=True) and sane upper horizon.
    Returns (utc_datetime, normalized_utc_iso_string) or raises ValueError.
    """
    if not raw_value or not isinstance(raw_value, str):
        raise ValueError("Waktu jadwal publikasi wajib diisi.")

    clean = raw_value.strip()
    if clean.endswith("Z"):
        clean = clean[:-1] + "+00:00"

    try:
        dt = datetime.fromisoformat(clean)
    except ValueError:
        raise ValueError("Format tanggal/waktu jadwal tidak valid (gunakan ISO-8601).")

    if dt.tzinfo is None:
        tz_obj, _ = resolve_timezone(tz_name=tz_name, tz_offset_minutes=tz_offset_minutes)
        dt = dt.replace(tzinfo=tz_obj)

    dt_utc = dt.astimezone(timezone.utc)
    ref_now = now_dt or utc_now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)

    if require_future and dt_utc <= ref_now:
        raise ValueError("Waktu jadwal publikasi harus berada di masa depan.")

    if max_days_ahead and dt_utc > ref_now + timedelta(days=max_days_ahead):
        raise ValueError(f"Jadwal publikasi maksimal {max_days_ahead} hari ke depan.")

    return dt_utc, utc_iso(dt_utc)


def format_in_timezone(utc_iso_str: str, tz_name: str = None, tz_offset_minutes=None) -> dict:
    """Converts a UTC ISO timestamp string into target timezone date/time fields."""
    tz_obj, tz_label = resolve_timezone(tz_name=tz_name, tz_offset_minutes=tz_offset_minutes)
    dt_utc = parse_iso_dt_utc(utc_iso_str)
    if not dt_utc:
        return {
            "local_date": "",
            "local_time": "",
            "local_datetime": "",
            "local_iso": "",
            "timezone": tz_label,
        }
    local_dt = dt_utc.astimezone(tz_obj)
    return {
        "local_date": local_dt.strftime("%Y-%m-%d"),
        "local_time": local_dt.strftime("%H:%M"),
        "local_datetime": local_dt.strftime("%Y-%m-%d %H:%M"),
        "local_iso": local_dt.isoformat(),
        "timezone": tz_label,
    }


def get_local_range_utc_bounds(
    start_date_str: str,
    end_date_str: str,
    tz_name: str = None,
    tz_offset_minutes=None,
) -> tuple[str, str, str]:
    """
    Converts inclusive local calendar dates YYYY-MM-DD..YYYY-MM-DD into UTC ISO boundaries.
    Returns (start_utc_iso, end_utc_iso, tz_label).
    """
    tz_obj, tz_label = resolve_timezone(tz_name=tz_name, tz_offset_minutes=tz_offset_minutes)
    try:
        s_date = datetime.strptime(start_date_str.strip(), "%Y-%m-%d")
        e_date = datetime.strptime(end_date_str.strip(), "%Y-%m-%d")
    except (AttributeError, ValueError):
        raise ValueError("Format tanggal kalender tidak valid (gunakan YYYY-MM-DD).")

    if e_date < s_date:
        raise ValueError("Tanggal akhir kalender tidak boleh lebih awal dari tanggal mulai.")
    if (e_date - s_date).days > 93:
        raise ValueError("Rentang tanggal kalender maksimal 93 hari per permintaan.")

    local_start = datetime(s_date.year, s_date.month, s_date.day, 0, 0, 0, 0, tzinfo=tz_obj)
    local_end = datetime(e_date.year, e_date.month, e_date.day, 23, 59, 59, 999999, tzinfo=tz_obj)
    return utc_iso(local_start.astimezone(timezone.utc)), utc_iso(local_end.astimezone(timezone.utc)), tz_label


def is_post_published(post_doc: dict) -> bool:
    """Returns True if the post document is published (or legacy post without publication_status)."""
    if not post_doc or not isinstance(post_doc, dict):
        return False
    status = post_doc.get("publication_status")
    return status is None or status == "published"


def extract_mentions(text: str) -> list:
    """Extracts unique lowercase @mentions outside URLs from post text."""
    if not text or not isinstance(text, str):
        return []
    cleaned = re.sub(r"https?://[^\s]+", " ", text)
    seen = set()
    mentions = []
    for raw in _MENTION_RE.findall(cleaned):
        low = raw.lower()
        if low not in seen:
            seen.add(low)
            mentions.append(low)
    return mentions


def _has_block_between(target_db, user_a: str, user_b: str) -> bool:
    if not user_a or not user_b or not hasattr(target_db, "blocks"):
        return False
    return bool(target_db.blocks.find_one({
        "$or": [
            {"blocker": user_a, "blocked": user_b},
            {"blocker": user_b, "blocked": user_a},
        ]
    }))


def _is_muted_by(target_db, muter: str, muted: str) -> bool:
    if not muter or not muted or not hasattr(target_db, "mutes"):
        return False
    return bool(target_db.mutes.find_one({"muter": muter, "muted": muted}))


def can_viewer_access_published_post(post_doc: dict, viewer: str = None, target_db=None) -> bool:
    """Standalone visibility check usable both inside Flask app and standalone worker."""
    active_db = target_db if target_db is not None else db_module.db
    if not is_post_published(post_doc):
        return False

    author = post_doc.get("username")
    if not author:
        return False
    if viewer and viewer == author:
        return True

    if viewer and _has_block_between(active_db, viewer, author):
        return False

    author_doc = active_db.users.find_one(
        {"username": author},
        {"is_deactivated": 1, "is_suspended": 1, "is_restricted": 1, "is_private": 1},
    )
    if not author_doc:
        return False
    if author_doc.get("is_deactivated") is True or author_doc.get("is_suspended") is True:
        return False

    post_privacy = post_doc.get("privacy", "public")
    if post_privacy == "private":
        return False

    is_follower = bool(
        viewer and hasattr(active_db, "follows")
        and active_db.follows.find_one({"follower": viewer, "following": author})
    )
    if post_privacy == "followers" and not is_follower:
        return False
    if author_doc.get("is_private") is True and not is_follower:
        return False

    if post_doc.get("community_visibility") == "private":
        cid = post_doc.get("community_id")
        if not cid or not viewer or not hasattr(active_db, "community_members"):
            return False
        if not active_db.community_members.find_one({"community_id": str(cid), "user_id": viewer}):
            return False

    return True


def dispatch_post_publication_notifications(
    post_doc: dict,
    target_db=None,
    is_scheduled_origin: bool = True,
) -> dict:
    """
    Dispatches idempotent publication notifications safely after a post becomes published:
    - Author 'scheduled_published' notification (when published from schedule/publish-now)
    - Mention notifications ('mention') to accessible, non-blocked, non-muted recipients
    Uses atomic 'notifications_dispatched' flag + notification-level deduplication to prevent duplicates.
    """
    active_db = target_db if target_db is not None else db_module.db
    if not is_post_published(post_doc):
        return {"dispatched": False, "mentions_notified": 0, "author_notified": False}

    raw_oid = post_doc.get("_id")
    oid = ObjectId(raw_oid) if isinstance(raw_oid, str) and ObjectId.is_valid(raw_oid) else raw_oid
    pid = str(raw_oid)
    author = post_doc.get("username")

    # Atomically claim notification dispatch right on this published post
    claim = active_db.posts.update_one(
        {
            "_id": oid,
            "publication_status": "published",
            "notifications_dispatched": {"$ne": True},
        },
        {"$set": {"notifications_dispatched": True}},
    )
    if getattr(claim, "modified_count", 0) == 0:
        return {"dispatched": False, "mentions_notified": 0, "author_notified": False, "reason": "already_dispatched"}

    prev_notif_db = notif_module.db
    prev_db_mod_db = db_module.db
    notif_module.db = active_db
    db_module.db = active_db
    try:
        author_notified = False
        mentions_notified = 0

        if is_scheduled_origin and author:
            nid = notif_module.create_notification(
                recipient=author,
                actor="system",
                notif_type="scheduled_published",
                post_id=pid,
                message="Postingan terjadwal Anda telah dipublikasikan.",
            )
            author_notified = bool(nid)

        mentions = extract_mentions(post_doc.get("comment", ""))
        if mentions and author:
            candidate_users = {
                u.get("username"): u
                for u in active_db.users.find(
                    {"username": {"$in": mentions}},
                    {"username": 1, "is_deactivated": 1, "is_suspended": 1},
                )
            }
            for target_u in mentions:
                if target_u == author:
                    continue
                u_doc = candidate_users.get(target_u)
                if not u_doc:
                    continue
                if u_doc.get("is_deactivated") is True or u_doc.get("is_suspended") is True:
                    continue
                if _is_muted_by(active_db, target_u, author):
                    continue
                if not can_viewer_access_published_post(post_doc, viewer=target_u, target_db=active_db):
                    continue

                res_id = notif_module.create_notification(
                    recipient=target_u,
                    actor=author,
                    notif_type="mention",
                    post_id=pid,
                    message="menyebut Anda dalam sebuah postingan.",
                )
                if res_id:
                    mentions_notified += 1

        return {
            "dispatched": True,
            "author_notified": author_notified,
            "mentions_notified": mentions_notified,
        }
    finally:
        notif_module.db = prev_notif_db
        db_module.db = prev_db_mod_db


def _mark_claimed_post_failed(target_db, oid, error_msg: str, now_dt: datetime = None) -> dict:
    now_str = utc_iso(now_dt)
    target_db.posts.update_one(
        {"_id": oid, "publication_status": "publishing"},
        {
            "$set": {
                "publication_status": "failed",
                "last_error": str(error_msg)[:500],
                "failed_at": now_str,
                "updated_at": now_str,
                "publishing_started_at": None,
                "publishing_worker_id": None,
            }
        },
    )
    return {"status": "failed", "post_id": str(oid), "error": error_msg}


def _recompute_poll_window_for_publish(poll_raw: dict, pub_dt: datetime) -> dict:
    """Recomputes poll start and end window relative to actual publication timestamp."""
    poll_copy = dict(poll_raw or {})
    duration_minutes = int(poll_copy.get("duration_minutes") or 1440)
    poll_copy["created_at"] = utc_iso(pub_dt)
    poll_copy["ends_at"] = utc_iso(pub_dt + timedelta(minutes=duration_minutes))
    poll_copy["status"] = "open"
    poll_copy["closed_at"] = None
    return poll_copy


def publish_claimed_post(claimed_doc: dict, target_db=None, now_dt: datetime = None) -> dict:
    """
    Validates and transitions a claimed post ('publishing' -> 'published' or 'failed').
    Preserves the existing document identity and sets date = published_at = actual publication UTC time.
    """
    active_db = target_db if target_db is not None else db_module.db
    oid = claimed_doc["_id"]
    pid = str(oid)
    ref_now = now_dt or utc_now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    pub_iso = utc_iso(ref_now)

    # 1. Verify scheduled timestamp integrity (when scheduled via queue)
    sched_raw = claimed_doc.get("scheduled_at")
    if sched_raw and not parse_iso_dt_utc(str(sched_raw)):
        return _mark_claimed_post_failed(active_db, oid, "Timestamp scheduled_at tidak valid.", ref_now)

    # 2. Validate content or images exist
    comment_text = (claimed_doc.get("comment") or "").strip()
    images = claimed_doc.get("images") if isinstance(claimed_doc.get("images"), list) else []
    if not comment_text and len(images) == 0 and claimed_doc.get("post_type") != "poll":
        return _mark_claimed_post_failed(active_db, oid, "Konten postingan kosong.", ref_now)
    if len(comment_text) > 5000:
        return _mark_claimed_post_failed(active_db, oid, "Konten melebihi 5000 karakter.", ref_now)

    # 3. Validate author still exists and is allowed to publish (not deactivated/suspended/restricted)
    author = claimed_doc.get("username")
    author_doc = active_db.users.find_one(
        {"username": author},
        {"username": 1, "profile_name": 1, "profile_pic_real": 1, "is_deactivated": 1, "is_suspended": 1, "is_restricted": 1},
    )
    if not author_doc:
        return _mark_claimed_post_failed(active_db, oid, "Akun penulis tidak ditemukan.", ref_now)
    if author_doc.get("is_deactivated") is True:
        return _mark_claimed_post_failed(active_db, oid, "Akun penulis sedang dinonaktifkan.", ref_now)
    if author_doc.get("is_suspended") is True:
        return _mark_claimed_post_failed(active_db, oid, "Akun penulis sedang disuspend.", ref_now)
    if author_doc.get("is_restricted") is True:
        return _mark_claimed_post_failed(active_db, oid, "Akun penulis sedang dibatasi.", ref_now)

    # 4. Validate community membership if targeting a community
    cid = claimed_doc.get("community_id")
    if cid:
        if not hasattr(active_db, "communities") or not ObjectId.is_valid(str(cid)):
            return _mark_claimed_post_failed(active_db, oid, "Komunitas tujuan tidak valid.", ref_now)
        comm_doc = active_db.communities.find_one({"_id": ObjectId(str(cid))})
        if not comm_doc:
            return _mark_claimed_post_failed(active_db, oid, "Komunitas tujuan sudah dihapus.", ref_now)
        if not active_db.community_members.find_one({"community_id": str(cid), "user_id": author}):
            return _mark_claimed_post_failed(active_db, oid, "Penulis bukan lagi anggota komunitas tujuan.", ref_now)

    tags = db_module.extract_hashtags(comment_text)
    update_fields = {
        "publication_status": "published",
        "published_at": pub_iso,
        "date": pub_iso,
        "updated_at": pub_iso,
        "hashtags": tags,
        "profile_name": author_doc.get("profile_name", claimed_doc.get("profile_name", "")),
        "profile_pic_real": author_doc.get("profile_pic_real", claimed_doc.get("profile_pic_real", "")),
        "publishing_started_at": None,
        "publishing_worker_id": None,
        "last_error": None,
        "failed_at": None,
    }
    if claimed_doc.get("post_type") == "poll" and isinstance(claimed_doc.get("poll"), dict):
        update_fields["poll"] = _recompute_poll_window_for_publish(claimed_doc["poll"], ref_now)

    res = active_db.posts.update_one(
        {"_id": oid, "publication_status": "publishing"},
        {"$set": update_fields},
    )
    if getattr(res, "modified_count", 0) == 0:
        return {"status": "skipped", "post_id": pid, "reason": "post_modified_or_deleted"}

    published_doc = active_db.posts.find_one({"_id": oid}) or {**claimed_doc, **update_fields}
    notif_info = dispatch_post_publication_notifications(published_doc, target_db=active_db, is_scheduled_origin=True)
    return {
        "status": "published",
        "post_id": pid,
        "published_at": pub_iso,
        "notifications": notif_info,
    }


def recover_stale_publishing_claims(
    target_db=None,
    now_dt: datetime = None,
    stale_lease_seconds: int = DEFAULT_STALE_CLAIM_SECONDS,
    max_attempts: int = DEFAULT_MAX_PUBLISH_ATTEMPTS,
) -> dict:
    """
    Recovers posts stuck in 'publishing' after a worker crash, and retries notification dispatch
    if a crash happened between publishing and sending notifications.
    """
    active_db = target_db if target_db is not None else db_module.db
    ref_now = now_dt or utc_now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    now_str = utc_iso(ref_now)
    stale_cutoff = utc_iso(ref_now - timedelta(seconds=max(1, int(stale_lease_seconds))))

    requeued = 0
    failed_max = 0

    stale_docs = list(active_db.posts.find({
        "publication_status": "publishing",
        "publishing_started_at": {"$lte": stale_cutoff},
    }))
    for doc in stale_docs:
        attempts = int(doc.get("publish_attempts") or 1)
        if attempts >= max_attempts:
            r = active_db.posts.update_one(
                {"_id": doc["_id"], "publication_status": "publishing", "publishing_started_at": {"$lte": stale_cutoff}},
                {
                    "$set": {
                        "publication_status": "failed",
                        "last_error": "Maksimal percobaan publikasi terlampaui setelah worker berhenti.",
                        "failed_at": now_str,
                        "updated_at": now_str,
                        "publishing_started_at": None,
                        "publishing_worker_id": None,
                    }
                },
            )
            if getattr(r, "modified_count", 0) == 1:
                failed_max += 1
        else:
            r = active_db.posts.update_one(
                {"_id": doc["_id"], "publication_status": "publishing", "publishing_started_at": {"$lte": stale_cutoff}},
                {
                    "$set": {
                        "publication_status": "scheduled",
                        "updated_at": now_str,
                        "publishing_started_at": None,
                        "publishing_worker_id": None,
                    }
                },
            )
            if getattr(r, "modified_count", 0) == 1:
                requeued += 1

    # Recover posts published prior to notification dispatch
    recovered_notifications = 0
    pending_notif_posts = list(active_db.posts.find({
        "publication_status": "published",
        "notifications_dispatched": False,
    }))
    for pdoc in pending_notif_posts:
        nres = dispatch_post_publication_notifications(pdoc, target_db=active_db, is_scheduled_origin=True)
        if nres.get("dispatched"):
            recovered_notifications += 1

    return {
        "requeued": requeued,
        "failed_max_attempts": failed_max,
        "recovered_notifications": recovered_notifications,
    }


def publish_scheduled_post_immediately(
    post_id: str,
    owner_username: str,
    target_db=None,
    now_dt: datetime = None,
    worker_id: str = None,
) -> dict:
    """
    Atomically claims and publishes an author's scheduled/failed/cancelled post right away.
    Shares the exact same state machine and idempotency guarantees as the scheduled worker.
    """
    active_db = target_db if target_db is not None else db_module.db
    if not ObjectId.is_valid(post_id):
        return {"status": "invalid_id", "error": "Invalid post ID format"}

    ref_now = now_dt or utc_now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    now_str = utc_iso(ref_now)
    claim_worker = worker_id or f"manual:{socket.gethostname()}:{os.getpid()}"

    claimed = active_db.posts.find_one_and_update(
        {
            "_id": ObjectId(post_id),
            "username": owner_username,
            "publication_status": {"$in": ["scheduled", "failed", "cancelled"]},
        },
        {
            "$set": {
                "publication_status": "publishing",
                "publishing_started_at": now_str,
                "publishing_worker_id": claim_worker,
                "updated_at": now_str,
            },
            "$inc": {"publish_attempts": 1},
        },
        return_document=ReturnDocument.AFTER,
    )
    if not claimed:
        existing = active_db.posts.find_one({"_id": ObjectId(post_id)})
        if not existing:
            return {"status": "not_found", "error": "Postingan tidak ditemukan."}
        if existing.get("username") != owner_username:
            return {"status": "forbidden", "error": "Anda tidak memiliki izin untuk memublikasikan postingan ini."}
        cur_status = existing.get("publication_status", "published")
        return {"status": "conflict", "error": f"Postingan berstatus '{cur_status}' tidak dapat dipublikasikan ulang."}

    return publish_claimed_post(claimed, target_db=active_db, now_dt=ref_now)


def run_worker_once(
    target_db=None,
    now_dt: datetime = None,
    worker_id: str = None,
    batch_size: int = 50,
    stale_lease_seconds: int = DEFAULT_STALE_CLAIM_SECONDS,
    max_attempts: int = DEFAULT_MAX_PUBLISH_ATTEMPTS,
) -> dict:
    """
    Executes one safe idempotent worker pass:
    1. Recover stale 'publishing' claims & undelivered post notifications.
    2. Atomically claim and publish up to batch_size due 'scheduled' posts.
    Safe against parallel workers and repeated invocations.
    """
    active_db = target_db if target_db is not None else db_module.db
    ref_now = now_dt or utc_now()
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    now_str = utc_iso(ref_now)
    claim_worker = worker_id or f"worker:{socket.gethostname()}:{os.getpid()}"

    recovery = recover_stale_publishing_claims(
        target_db=active_db,
        now_dt=ref_now,
        stale_lease_seconds=stale_lease_seconds,
        max_attempts=max_attempts,
    )

    claimed_count = 0
    published_ids = []
    failed_ids = []
    skipped_ids = []

    for _ in range(max(1, int(batch_size))):
        claimed = active_db.posts.find_one_and_update(
            {
                "publication_status": "scheduled",
                "scheduled_at": {"$lte": now_str},
            },
            {
                "$set": {
                    "publication_status": "publishing",
                    "publishing_started_at": now_str,
                    "publishing_worker_id": claim_worker,
                    "updated_at": now_str,
                },
                "$inc": {"publish_attempts": 1},
            },
            sort=[("scheduled_at", 1), ("_id", 1)],
            return_document=ReturnDocument.AFTER,
        )
        if not claimed:
            break

        claimed_count += 1
        outcome = publish_claimed_post(claimed, target_db=active_db, now_dt=ref_now)
        if outcome.get("status") == "published":
            published_ids.append(outcome["post_id"])
        elif outcome.get("status") == "failed":
            failed_ids.append(outcome["post_id"])
        else:
            skipped_ids.append(outcome.get("post_id"))

    return {
        "checked_at": now_str,
        "worker_id": claim_worker,
        "recovery": recovery,
        "claimed": claimed_count,
        "published_count": len(published_ids),
        "failed_count": len(failed_ids),
        "skipped_count": len(skipped_ids),
        "published_ids": published_ids,
        "failed_ids": failed_ids,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Sweeter Scheduled Posts Publication Worker (standalone process / cron CLI)"
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single publication cycle and exit (recommended for cron jobs).",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help="Run continuously as a dedicated worker process outside Flask/Gunicorn.",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=15,
        help="Polling interval in seconds when running with --loop (default: 15).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=50,
        help="Maximum posts claimed per worker pass (default: 50).",
    )
    parser.add_argument(
        "--stale-seconds",
        type=int,
        default=DEFAULT_STALE_CLAIM_SECONDS,
        help="Seconds before an unfinished 'publishing' claim is treated as stale.",
    )
    args = parser.parse_args()

    # Ensure indexes exist when starting the worker independently
    db_module.init_indexes()

    running = True

    def _stop_handler(_signum, _frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, _stop_handler)
    signal.signal(signal.SIGTERM, _stop_handler)

    if args.loop and not args.once:
        interval = max(5, int(args.interval))
        print(f"[scheduled_worker] Starting continuous loop (interval={interval}s, batch={args.batch_size})")
        while running:
            try:
                summary = run_worker_once(
                    batch_size=args.batch_size,
                    stale_lease_seconds=args.stale_seconds,
                )
                if summary["claimed"] or summary["recovery"]["requeued"] or summary["recovery"]["recovered_notifications"]:
                    print(
                        f"[scheduled_worker] {summary['checked_at']} claimed={summary['claimed']} "
                        f"published={summary['published_count']} failed={summary['failed_count']} "
                        f"recovery={summary['recovery']}"
                    )
            except Exception as exc:
                print(f"[scheduled_worker] Error in worker loop: {exc}", file=sys.stderr)
            for _ in range(interval):
                if not running:
                    break
                time.sleep(1)
        print("[scheduled_worker] Stopped gracefully.")
    else:
        summary = run_worker_once(
            batch_size=args.batch_size,
            stale_lease_seconds=args.stale_seconds,
        )
        print(
            f"[scheduled_worker] {summary['checked_at']} claimed={summary['claimed']} "
            f"published={summary['published_count']} failed={summary['failed_count']} "
            f"recovery={summary['recovery']}"
        )


if __name__ == "__main__":
    main()
