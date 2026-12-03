import argparse
import io
import json
import os
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone

import jwt
from bson import ObjectId

import app as app_module
import database as db_module
import notifications as notif_module
import scheduled_worker
from test_rich_media_posts import _MockDB, VALID_PNG_BYTES, VALID_JPEG_BYTES


GREEN = "\033[92m"
RED = "\033[91m"
RESET = "\033[0m"


def make_token(username: str, secret: str) -> str:
    payload = {
        "id": username,
        "exp": datetime.now(timezone.utc) + timedelta(hours=4),
    }
    return jwt.encode(payload, secret, algorithm="HS256")


def run_tests(use_mock_db: bool = False) -> bool:
    active_db = db_module.db
    mode_label = "LIVE MONGODB"
    if use_mock_db:
        active_db = _MockDB()
        app_module.db = active_db
        db_module.db = active_db
        notif_module.db = active_db
        mode_label = "IN-MEMORY MOCK DB"

    orig_upload_dir = app_module.app.config["POST_UPLOAD_DIR"]
    temp_dir = tempfile.mkdtemp(prefix="sweeter_sched_test_")
    app_module.app.config["POST_UPLOAD_DIR"] = temp_dir

    client = app_module.app.test_client()
    secret = app_module.app.config["SECRET_KEY"]

    test_results = []

    def record(num, name, passed, details=""):
        status = "PASS" if passed else "FAIL"
        color = GREEN if passed else RED
        print(f"[{color}{status}{RESET}] {num}. {name}: {details}")
        test_results.append((num, name, passed, details))

    u_alice = "test_sched_alice"
    u_bob = "test_sched_bob"
    u_charlie = "test_sched_charlie"
    u_muted = "test_sched_muted"
    u_blocked = "test_sched_blocked"
    all_users = [u_alice, u_bob, u_charlie, u_muted, u_blocked]

    def cleanup():
        active_db.users.delete_many({"username": {"$in": all_users}})
        active_db.posts.delete_many({"username": {"$in": all_users}})
        active_db.drafts.delete_many({"user_id": {"$in": all_users}})
        active_db.notifications.delete_many({"$or": [{"recipient": {"$in": all_users}}, {"actor": {"$in": all_users}}]})
        active_db.follows.delete_many({"$or": [{"follower": {"$in": all_users}}, {"following": {"$in": all_users}}]})
        active_db.blocks.delete_many({"$or": [{"blocker": {"$in": all_users}}, {"blocked": {"$in": all_users}}]})
        active_db.mutes.delete_many({"$or": [{"muter": {"$in": all_users}}, {"muted": {"$in": all_users}}]})
        active_db.communities.delete_many({"creator_id": {"$in": all_users}})
        active_db.community_members.delete_many({"user_id": {"$in": all_users}})

    cleanup()

    try:
        active_db.users.insert_many([
            {
                "username": u_alice,
                "password": "h",
                "profile_name": "Alice Sched",
                "profile_pic_real": "profile_pics/profile_placeholder.png",
                "timezone": "UTC",
            },
            {
                "username": u_bob,
                "password": "h",
                "profile_name": "Bob Sched",
                "profile_pic_real": "profile_pics/profile_placeholder.png",
                "timezone": "Asia/Jakarta",
            },
            {
                "username": u_charlie,
                "password": "h",
                "profile_name": "Charlie Mention",
                "profile_pic_real": "profile_pics/profile_placeholder.png",
            },
            {
                "username": u_muted,
                "password": "h",
                "profile_name": "Muted Target",
                "profile_pic_real": "profile_pics/profile_placeholder.png",
            },
            {
                "username": u_blocked,
                "password": "h",
                "profile_name": "Blocked Target",
                "profile_pic_real": "profile_pics/profile_placeholder.png",
            },
        ])
        active_db.follows.insert_one({"follower": u_bob, "following": u_alice, "created_at": scheduled_worker.utc_iso()})
        active_db.blocks.insert_one({"blocker": u_blocked, "blocked": u_alice})
        active_db.mutes.insert_one({"muter": u_muted, "muted": u_alice})

        tok_alice = make_token(u_alice, secret)
        tok_bob = make_token(u_bob, secret)

        print("=" * 68)
        print(f"RUNNING SCHEDULED POSTS & CONTENT CALENDAR SUITE ({mode_label})")
        print("=" * 68)

        # ------------------------------------------------------------------
        # 1. Auth & Validation Enforcement
        # ------------------------------------------------------------------
        client.delete_cookie("mytoken")
        unauth_api = client.post("/api/posts/schedule", json={"comment": "hi", "scheduled_at": "2030-01-01T10:00:00Z"})
        unauth_list = client.get("/api/posts/scheduled")
        unauth_page = client.get("/scheduled-posts")
        unauth_cal = client.get("/content-calendar")

        client.set_cookie("mytoken", tok_alice)
        past_dt = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
        resp_past = client.post("/api/posts/schedule", json={"comment": "Past post", "scheduled_at": past_dt})
        resp_bad_ts = client.post("/api/posts/schedule", json={"comment": "Bad ts", "scheduled_at": "not-a-timestamp"})
        future_dt = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
        resp_empty = client.post("/api/posts/schedule", json={"comment": "   ", "scheduled_at": future_dt})
        resp_bad_img = client.post(
            "/api/posts/schedule",
            data={
                "comment": "Bad media",
                "scheduled_at": future_dt,
                "images": (io.BytesIO(b"not-an-image"), "malware.exe"),
            },
            content_type="multipart/form-data",
        )

        record(
            "1.1",
            "Auth, past/invalid timestamps, empty content & invalid media rejected properly",
            (
                unauth_api.status_code == 401
                and unauth_list.status_code == 401
                and unauth_page.status_code == 302
                and unauth_cal.status_code == 302
                and resp_past.status_code == 400
                and resp_bad_ts.status_code == 400
                and resp_empty.status_code == 400
                and resp_bad_img.status_code == 400
            ),
            f"past={resp_past.status_code}, bad_ts={resp_bad_ts.status_code}, empty={resp_empty.status_code}, bad_img={resp_bad_img.status_code}",
        )

        # ------------------------------------------------------------------
        # 2. Schedule Post with Media + Privacy + Feed/Analytics Isolation
        # ------------------------------------------------------------------
        future_1 = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        resp_sched = client.post(
            "/api/posts/schedule",
            data={
                "comment": "Hello future #SweeterLaunch!",
                "scheduled_at": future_1,
                "timezone": "Asia/Jakarta",
                "privacy": "public",
                "publication_status": "published",  # spoof attempt ignored
                "username": u_bob,  # spoof attempt ignored
                "images": (io.BytesIO(VALID_PNG_BYTES), "teaser.png"),
            },
            content_type="multipart/form-data",
        )
        sched_json = resp_sched.get_json() or {}
        sched_post = sched_json.get("post") or {}
        sched_id = sched_json.get("post_id")

        # Check feed, trending, hashtag, analytics, and social isolation before publish
        client.set_cookie("mytoken", tok_bob)
        bob_feed = client.get("/get_posts?tab=following").get_json() or {}
        alice_prof_feed = client.get(f"/get_posts?username_give={u_alice}").get_json() or {}
        tag_res = client.get("/api/tags/sweeterlaunch/posts").get_json() or {}
        search_res = client.get("/api/search?q=SweeterLaunch").get_json() or {}
        pub_detail_blocked = client.get(f"/api/posts/{sched_id}")

        client.set_cookie("mytoken", tok_alice)
        own_feed = client.get("/get_posts?tab=following").get_json() or {}
        prof_analytics = client.get("/api/analytics/profile?range=30d").get_json() or {}
        post_analytics_unpub = client.get(f"/api/analytics/posts/{sched_id}")

        all_leaked_ids = {
            p.get("_id")
            for p in (
                (bob_feed.get("posts") or [])
                + (alice_prof_feed.get("posts") or [])
                + (own_feed.get("posts") or [])
                + (tag_res.get("posts") or [])
                + (search_res.get("posts") or [])
            )
        }

        record(
            "2.1",
            "Scheduled post ignores spoofed author/status & stays invisible in feeds/search/analytics",
            (
                resp_sched.status_code == 201
                and sched_post.get("publication_status") == "scheduled"
                and sched_post.get("username") == u_alice
                and len(sched_post.get("images") or []) == 1
                and sched_id not in all_leaked_ids
                and pub_detail_blocked.status_code == 403
                and (prof_analytics.get("overview_lifetime") or {}).get("total_posts", -1) == 0
                and post_analytics_unpub.status_code == 400
                and active_db.notifications.count_documents({"post_id": sched_id}) == 0
            ),
            f"status={sched_post.get('publication_status')}, owner={sched_post.get('username')}, leaked={sched_id in all_leaked_ids}, analytics_posts={(prof_analytics.get('overview_lifetime') or {}).get('total_posts')}",
        )

        # ------------------------------------------------------------------
        # 3. Draft Integration (Single Identity, Return to Draft, Zero Duplicate)
        # ------------------------------------------------------------------
        r_draft = client.post(
            "/api/drafts",
            data={
                "content": "Draft turning into scheduled post #DraftSync",
                "images": (io.BytesIO(VALID_JPEG_BYTES), "draft_img.jpg"),
            },
            content_type="multipart/form-data",
        )
        draft_id = ((r_draft.get_json() or {}).get("draft") or {}).get("_id")
        future_2 = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()
        r_sched_draft = client.post(
            "/api/posts/schedule",
            json={"draft_id": draft_id, "scheduled_at": future_2, "timezone": "UTC"},
        )
        draft_still_in_drafts = active_db.drafts.find_one({"_id": ObjectId(draft_id)})
        post_from_draft = active_db.posts.find_one({"_id": ObjectId(draft_id)})

        # Return scheduled post back to draft cleanly
        r_ret = client.post(f"/api/posts/{draft_id}/return-to-draft")
        draft_restored = active_db.drafts.find_one({"_id": ObjectId(draft_id)})
        post_removed_after_ret = active_db.posts.find_one({"_id": ObjectId(draft_id)})

        # Schedule again from /api/drafts/<id>/schedule alias
        r_resched_draft = client.post(
            f"/api/drafts/{draft_id}/schedule",
            json={"scheduled_at": future_2},
        )
        final_in_drafts = active_db.drafts.find_one({"_id": ObjectId(draft_id)})
        final_in_posts = active_db.posts.find_one({"_id": ObjectId(draft_id)})

        record(
            "3.1",
            "Draft schedules in-place with same ID, supports return-to-draft & prevents duplicate copies",
            (
                r_draft.status_code == 201
                and r_sched_draft.status_code == 201
                and draft_still_in_drafts is None
                and post_from_draft is not None
                and post_from_draft.get("publication_status") == "scheduled"
                and r_ret.status_code == 200
                and draft_restored is not None
                and len(draft_restored.get("images") or []) == 1
                and post_removed_after_ret is None
                and r_resched_draft.status_code == 201
                and final_in_drafts is None
                and final_in_posts is not None
            ),
            f"id={draft_id}, restored={draft_restored is not None}, final_status={(final_in_posts or {}).get('publication_status')}",
        )

        # ------------------------------------------------------------------
        # 4. Management, IDOR Protection, Edit/Reschedule, Cancel & Publish Now
        # ------------------------------------------------------------------
        client.set_cookie("mytoken", tok_bob)
        idor_list = client.get("/api/posts/scheduled").get_json() or {}
        idor_edit = client.put(f"/api/posts/{sched_id}/schedule", json={"comment": "hacked"})
        idor_cancel = client.delete(f"/api/posts/{sched_id}/schedule")
        idor_pub = client.post(f"/api/posts/{sched_id}/publish-now")
        idor_ret = client.post(f"/api/posts/{sched_id}/return-to-draft")

        client.set_cookie("mytoken", tok_alice)
        future_3 = (datetime.now(timezone.utc) + timedelta(hours=8)).isoformat()
        r_edit = client.put(
            f"/api/posts/{sched_id}/schedule",
            data={
                "comment": "Updated scheduled content #Edited",
                "scheduled_at": future_3,
                "privacy": "followers",
                "keep_images": json.dumps([sched_post["images"][0]["filename"]]),
            },
            content_type="multipart/form-data",
        )
        edited_doc = (r_edit.get_json() or {}).get("post") or {}

        # Cancel & verify cannot cancel after publish-now later
        r_cancel = client.delete(f"/api/posts/{draft_id}/schedule")
        cancelled_status = ((r_cancel.get_json() or {}).get("post") or {}).get("publication_status")

        # Publish-now on sched_id immediately
        r_pub_now = client.post(f"/api/posts/{sched_id}/publish-now")
        r_edit_after_pub = client.put(f"/api/posts/{sched_id}/schedule", json={"comment": "Edit published", "scheduled_at": future_3})
        r_dup_pub_now = client.post(f"/api/posts/{sched_id}/publish-now")
        r_cancel_after_pub = client.delete(f"/api/posts/{sched_id}/schedule")
        post_after_pub_now = active_db.posts.find_one({"_id": ObjectId(sched_id)})

        record(
            "4.1",
            "IDOR blocked (403), edit/reschedule preserves ID without publishing, cancel & publish-now enforce state transitions",
            (
                len(idor_list.get("posts") or []) == 0
                and all(r.status_code == 403 for r in (idor_edit, idor_cancel, idor_pub, idor_ret))
                and r_edit.status_code == 200
                and edited_doc.get("_id") == sched_id
                and edited_doc.get("publication_status") == "scheduled"
                and r_cancel.status_code == 200
                and cancelled_status == "cancelled"
                and r_pub_now.status_code == 200
                and post_after_pub_now.get("publication_status") == "published"
                and r_edit_after_pub.status_code == 409
                and r_dup_pub_now.status_code == 409
                and r_cancel_after_pub.status_code == 409
            ),
            f"idor=403, cancelled={cancelled_status}, pub_now={r_pub_now.status_code}, post_pub_edit={r_edit_after_pub.status_code}",
        )

        # ------------------------------------------------------------------
        # 5. Reliable Worker: Due vs Future, Cancelled, Concurrency & Notifications
        # ------------------------------------------------------------------
        now_t = datetime.now(timezone.utc)
        due_time = scheduled_worker.utc_iso(now_t - timedelta(minutes=2))
        future_time = scheduled_worker.utc_iso(now_t + timedelta(hours=4))

        due_oid = active_db.posts.insert_one({
            "username": u_alice,
            "profile_name": "Alice Sched",
            "profile_pic_real": "profile_pics/profile_placeholder.png",
            "comment": f"Scheduled launch! @{u_charlie} @{u_muted} @{u_blocked} #WorkerLive",
            "hashtags": ["workerlive"],
            "images": [],
            "privacy": "public",
            "publication_status": "scheduled",
            "scheduled_at": due_time,
            "published_at": None,
            "date": scheduled_worker.utc_iso(now_t - timedelta(hours=1)),
            "created_at": scheduled_worker.utc_iso(now_t - timedelta(hours=1)),
            "updated_at": scheduled_worker.utc_iso(now_t - timedelta(hours=1)),
            "publish_attempts": 0,
            "notifications_dispatched": False,
        }).inserted_id

        future_oid = active_db.posts.insert_one({
            "username": u_alice,
            "comment": "Should remain scheduled in future",
            "hashtags": [],
            "images": [],
            "privacy": "public",
            "publication_status": "scheduled",
            "scheduled_at": future_time,
            "published_at": None,
            "date": future_time,
            "created_at": scheduled_worker.utc_iso(now_t),
            "updated_at": scheduled_worker.utc_iso(now_t),
            "publish_attempts": 0,
            "notifications_dispatched": False,
        }).inserted_id

        # Suspended owner scheduled post due -> must fail safely instead of publishing
        active_db.users.insert_one({
            "username": "test_sched_susp",
            "password": "h",
            "profile_name": "Susp User",
            "is_suspended": True,
        })
        susp_oid = active_db.posts.insert_one({
            "username": "test_sched_susp",
            "comment": "From suspended user",
            "hashtags": [],
            "images": [],
            "privacy": "public",
            "publication_status": "scheduled",
            "scheduled_at": due_time,
            "published_at": None,
            "date": due_time,
            "created_at": scheduled_worker.utc_iso(now_t - timedelta(minutes=10)),
            "updated_at": scheduled_worker.utc_iso(now_t - timedelta(minutes=10)),
            "publish_attempts": 0,
            "notifications_dispatched": False,
        }).inserted_id

        # Spawn two concurrent worker threads racing to claim the same due post
        worker_summaries = []
        lock = threading.Lock()

        def _run_concurrent(wid):
            res = scheduled_worker.run_worker_once(target_db=active_db, now_dt=now_t, worker_id=wid)
            with lock:
                worker_summaries.append(res)

        t1 = threading.Thread(target=_run_concurrent, args=("w1",))
        t2 = threading.Thread(target=_run_concurrent, args=("w2",))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        # Run a third sequential worker pass to prove idempotency
        res_repeat = scheduled_worker.run_worker_once(target_db=active_db, now_dt=now_t, worker_id="w3")

        total_due_published_across_threads = sum(1 for s in worker_summaries if str(due_oid) in s["published_ids"])
        due_doc = active_db.posts.find_one({"_id": due_oid})
        future_doc = active_db.posts.find_one({"_id": future_oid})
        cancelled_doc = active_db.posts.find_one({"_id": ObjectId(draft_id)})
        susp_doc = active_db.posts.find_one({"_id": susp_oid})

        notif_author_cnt = active_db.notifications.count_documents({"recipient": u_alice, "type": "scheduled_published", "post_id": str(due_oid)})
        notif_charlie_cnt = active_db.notifications.count_documents({"recipient": u_charlie, "type": "mention", "post_id": str(due_oid)})
        notif_muted_cnt = active_db.notifications.count_documents({"recipient": u_muted, "type": "mention", "post_id": str(due_oid)})
        notif_blocked_cnt = active_db.notifications.count_documents({"recipient": u_blocked, "type": "mention", "post_id": str(due_oid)})

        # Cleanup temporary suspended test user
        active_db.users.delete_one({"username": "test_sched_susp"})
        active_db.posts.delete_one({"_id": susp_oid})

        record(
            "5.1",
            "Concurrent workers publish due post once, skip future/cancelled, fail suspended, dispatch deduped notifications",
            (
                total_due_published_across_threads == 1
                and res_repeat["published_count"] == 0
                and due_doc.get("publication_status") == "published"
                and due_doc.get("date") == due_doc.get("published_at")
                and due_doc.get("created_at") != due_doc.get("published_at")
                and future_doc.get("publication_status") == "scheduled"
                and cancelled_doc.get("publication_status") == "cancelled"
                and susp_doc.get("publication_status") == "failed"
                and notif_author_cnt == 1
                and notif_charlie_cnt == 1
                and notif_muted_cnt == 0
                and notif_blocked_cnt == 0
            ),
            f"claims={total_due_published_across_threads}, future={future_doc.get('publication_status')}, susp={susp_doc.get('publication_status')}, notif(a={notif_author_cnt},c={notif_charlie_cnt},m={notif_muted_cnt},b={notif_blocked_cnt})",
        )

        # ------------------------------------------------------------------
        # 6. Worker Crash Recovery (Stale 'publishing' Claim & Dropped Notification Recovery)
        # ------------------------------------------------------------------
        stale_started = scheduled_worker.utc_iso(now_t - timedelta(seconds=600))
        crashed_claim_oid = active_db.posts.insert_one({
            "username": u_alice,
            "comment": "Recovered from crashed worker claim",
            "hashtags": [],
            "images": [],
            "privacy": "public",
            "publication_status": "publishing",
            "scheduled_at": due_time,
            "publishing_started_at": stale_started,
            "publishing_worker_id": "dead-worker",
            "publish_attempts": 1,
            "date": due_time,
            "created_at": stale_started,
            "updated_at": stale_started,
            "notifications_dispatched": False,
        }).inserted_id

        half_crashed_oid = active_db.posts.insert_one({
            "username": u_alice,
            "comment": f"Published before notif crash @{u_charlie}",
            "hashtags": [],
            "images": [],
            "privacy": "public",
            "publication_status": "published",
            "scheduled_at": due_time,
            "published_at": due_time,
            "date": due_time,
            "created_at": stale_started,
            "updated_at": due_time,
            "notifications_dispatched": False,
        }).inserted_id

        rec_summary = scheduled_worker.run_worker_once(target_db=active_db, now_dt=now_t, stale_lease_seconds=300)
        recovered_doc = active_db.posts.find_one({"_id": crashed_claim_oid})
        half_crashed_doc = active_db.posts.find_one({"_id": half_crashed_oid})
        recovered_notif_c = active_db.notifications.count_documents({"recipient": u_charlie, "type": "mention", "post_id": str(half_crashed_oid)})

        record(
            "6.1",
            "Worker recovers stale publishing claim and dispatches dropped notifications after partial crash",
            (
                (rec_summary.get("recovery") or {}).get("requeued") == 1
                and recovered_doc.get("publication_status") == "published"
                and (rec_summary.get("recovery") or {}).get("recovered_notifications") == 1
                and half_crashed_doc.get("notifications_dispatched") is True
                and recovered_notif_c == 1
            ),
            f"requeued={(rec_summary.get('recovery') or {}).get('requeued')}, recovered_notifs={(rec_summary.get('recovery') or {}).get('recovered_notifications')}",
        )

        # ------------------------------------------------------------------
        # 7. Content Calendar Range Queries, Timezone Conversion & Ownership
        # ------------------------------------------------------------------
        # Schedule a future boundary post in year 2027-06-10 18:30 UTC:
        # In UTC -> 2027-06-10; in Asia/Jakarta (+07:00) -> 2027-06-11 01:30
        boundary_utc = "2027-06-10T18:30:00+00:00"
        cal_boundary_oid = active_db.posts.insert_one({
            "username": u_alice,
            "comment": "Midnight boundary calendar item",
            "hashtags": [],
            "images": [],
            "privacy": "public",
            "publication_status": "scheduled",
            "scheduled_at": boundary_utc,
            "published_at": None,
            "date": boundary_utc,
            "created_at": scheduled_worker.utc_iso(now_t),
            "updated_at": scheduled_worker.utc_iso(now_t),
        }).inserted_id

        client.set_cookie("mytoken", tok_alice)
        cal_utc = client.get("/api/calendar/posts?month=2027-06&tz=UTC").get_json() or {}
        cal_jkt = client.get("/api/calendar/posts?month=2027-06&tz=Asia/Jakarta").get_json() or {}
        cal_week = client.get("/api/calendar/posts?week_start=2027-06-07&tz=Asia/Jakarta").get_json() or {}
        cal_empty = client.get("/api/calendar/posts?month=2028-01&tz=UTC").get_json() or {}

        utc_days = list((cal_utc.get("by_date") or {}).keys())
        jkt_days = list((cal_jkt.get("by_date") or {}).keys())

        client.set_cookie("mytoken", tok_bob)
        bob_cal = client.get("/api/calendar/posts?month=2027-06&tz=UTC").get_json() or {}

        record(
            "7.1",
            "Calendar date range, timezone boundary conversion (UTC vs Asia/Jakarta), empty range & ownership isolation",
            (
                "2027-06-10" in utc_days
                and "2027-06-11" not in utc_days
                and "2027-06-11" in jkt_days
                and "2027-06-10" not in jkt_days
                and any(it.get("_id") == str(cal_boundary_oid) for it in (cal_week.get("items") or []))
                and cal_empty.get("total") == 0
                and bob_cal.get("total") == 0
            ),
            f"utc_days={utc_days}, jkt_days={jkt_days}, empty={cal_empty.get('total')}, bob_total={bob_cal.get('total')}",
        )

        # ------------------------------------------------------------------
        # 8. Frontend Templates & JS Contract Verification
        # ------------------------------------------------------------------
        client.set_cookie("mytoken", tok_alice)
        r_sched_html = client.get("/scheduled-posts")
        r_cal_html = client.get("/content-calendar")

        with open("static/myjs.js", encoding="utf-8") as f:
            js_src = f.read()
        with open("templates/post.html", encoding="utf-8") as f:
            post_html = f.read()

        ui_contracts = (
            r_sched_html.status_code == 200
            and r_cal_html.status_code == 200
            and "post-schedule-panel" in post_html
            and "post-schedule-datetime" in post_html
            and "submit_scheduled_post" in js_src
            and "init_scheduled_posts_page" in js_src
            and "init_content_calendar_page" in js_src
        )
        record(
            "8.1",
            "Scheduled Posts & Content Calendar HTML pages (200) and JS/template contracts verified",
            ui_contracts,
            f"sched_page={r_sched_html.status_code}, cal_page={r_cal_html.status_code}",
        )

    finally:
        cleanup()
        app_module.app.config["POST_UPLOAD_DIR"] = orig_upload_dir
        try:
            import shutil
            shutil.rmtree(temp_dir, ignore_errors=True)
        except Exception:
            pass

    passed_count = sum(1 for _, _, ok, _ in test_results if ok)
    total_count = len(test_results)
    print("-" * 68)
    print(f"RESULT ({mode_label}): {passed_count}/{total_count} passed")
    print("=" * 68)
    return passed_count == total_count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sweeter Scheduled Posts & Content Calendar Test Suite")
    parser.add_argument("--mock-db", action="store_true", help="Run tests against in-memory mock MongoDB")
    args = parser.parse_args()
    success = run_tests(use_mock_db=args.mock_db)
    sys.exit(0 if success else 1)
