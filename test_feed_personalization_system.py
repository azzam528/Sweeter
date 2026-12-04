import argparse
import sys
from datetime import datetime, timedelta, timezone

import jwt
from bson import ObjectId

import app as app_module
import database as db_module
import notifications as notif_module
from test_rich_media_posts import _MockDB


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

    client = app_module.app.test_client()
    secret = app_module.app.config["SECRET_KEY"]

    test_results = []

    def record(num, name, passed, details=""):
        status = "PASS" if passed else "FAIL"
        color = GREEN if passed else RED
        print(f"[{color}{status}{RESET}] {num}. {name}: {details}")
        test_results.append((num, name, passed, details))

    u_alice = "test_fp_alice"
    u_followed = "test_fp_followed"
    u_public = "test_fp_public"
    u_blocked = "test_fp_blocked"
    u_private = "test_fp_private"
    all_users = [u_alice, u_followed, u_public, u_blocked, u_private]

    def cleanup():
        active_db.users.delete_many({"username": {"$in": all_users}})
        active_db.posts.delete_many({"username": {"$in": all_users}})
        active_db.follows.delete_many({"$or": [{"follower": {"$in": all_users}}, {"following": {"$in": all_users}}]})
        active_db.blocks.delete_many({"$or": [{"blocker": {"$in": all_users}}, {"blocked": {"$in": all_users}}]})
        if hasattr(active_db, "feed_feedback"):
            active_db.feed_feedback.delete_many({"user_id": {"$in": all_users}})

    cleanup()

    try:
        base_dt = datetime.now(timezone.utc)
        active_db.users.insert_many([
            {
                "username": u_alice,
                "password": "h",
                "profile_name": "Alice FP",
                "profile_pic_real": "profile_pics/profile_placeholder.png",
            },
            {
                "username": u_followed,
                "password": "h",
                "profile_name": "Followed Author",
                "profile_pic_real": "profile_pics/profile_placeholder.png",
            },
            {
                "username": u_public,
                "password": "h",
                "profile_name": "Public Creator",
                "profile_pic_real": "profile_pics/profile_placeholder.png",
            },
            {
                "username": u_blocked,
                "password": "h",
                "profile_name": "Blocked Creator",
                "profile_pic_real": "profile_pics/profile_placeholder.png",
            },
            {
                "username": u_private,
                "password": "h",
                "profile_name": "Private Creator",
                "profile_pic_real": "profile_pics/profile_placeholder.png",
                "is_private": True,
            },
        ])
        active_db.follows.insert_one({"follower": u_alice, "following": u_followed, "created_at": base_dt.isoformat()})
        active_db.blocks.insert_one({"blocker": u_alice, "blocked": u_blocked})

        # Seed diverse posts
        p_followed_id = str(active_db.posts.insert_one({
            "username": u_followed,
            "profile_name": "Followed Author",
            "comment": "Deep dive on Python backend #python",
            "hashtags": ["python"],
            "privacy": "public",
            "publication_status": "published",
            "date": (base_dt - timedelta(minutes=25)).isoformat(),
        }).inserted_id)

        p_topic_match_id = str(active_db.posts.insert_one({
            "username": u_public,
            "profile_name": "Public Creator",
            "comment": "Best practices for #devops pipelines",
            "hashtags": ["devops"],
            "privacy": "public",
            "publication_status": "published",
            "date": (base_dt - timedelta(minutes=20)).isoformat(),
        }).inserted_id)

        p_muted_topic_id = str(active_db.posts.insert_one({
            "username": u_public,
            "profile_name": "Public Creator",
            "comment": "Episode ending #spoiler alert!",
            "hashtags": ["spoiler"],
            "privacy": "public",
            "publication_status": "published",
            "date": (base_dt - timedelta(minutes=10)).isoformat(),
        }).inserted_id)

        p_muted_kw_id = str(active_db.posts.insert_one({
            "username": u_followed,
            "profile_name": "Followed Author",
            "comment": "Huge flash promo giveaway click now",
            "hashtags": [],
            "privacy": "public",
            "publication_status": "published",
            "date": (base_dt - timedelta(minutes=5)).isoformat(),
        }).inserted_id)

        p_general_new_id = str(active_db.posts.insert_one({
            "username": u_public,
            "profile_name": "Public Creator",
            "comment": "General design thoughts today #ui",
            "hashtags": ["ui"],
            "privacy": "public",
            "publication_status": "published",
            "date": (base_dt - timedelta(minutes=2)).isoformat(),
        }).inserted_id)

        # Blocked, private & unpublished posts (must never leak into any feed mode)
        p_blocked_id = str(active_db.posts.insert_one({
            "username": u_blocked,
            "comment": "Blocked post #devops",
            "hashtags": ["devops"],
            "privacy": "public",
            "publication_status": "published",
            "date": (base_dt - timedelta(minutes=1)).isoformat(),
        }).inserted_id)

        p_priv_id = str(active_db.posts.insert_one({
            "username": u_private,
            "comment": "Private unfollowed post #devops",
            "hashtags": ["devops"],
            "privacy": "public",
            "publication_status": "published",
            "date": (base_dt - timedelta(minutes=1)).isoformat(),
        }).inserted_id)

        p_sched_id = str(active_db.posts.insert_one({
            "username": u_followed,
            "comment": "Future scheduled post #python",
            "hashtags": ["python"],
            "privacy": "public",
            "publication_status": "scheduled",
            "scheduled_at": (base_dt + timedelta(hours=4)).isoformat(),
            "date": (base_dt + timedelta(hours=4)).isoformat(),
        }).inserted_id)

        tok_alice = make_token(u_alice, secret)
        tok_followed = make_token(u_followed, secret)

        print("=" * 68)
        print(f"RUNNING FEED PERSONALIZATION & CONTROLS SUITE ({mode_label})")
        print("=" * 68)

        # ------------------------------------------------------------------
        # 1. Auth & Preferences Validation / Normalization / Persistence
        # ------------------------------------------------------------------
        client.delete_cookie("mytoken")
        unauth_get = client.get("/api/feed/preferences")
        unauth_put = client.put("/api/feed/preferences", json={"feed_mode": "recommended"})
        unauth_fb = client.post(f"/api/feed/posts/{p_followed_id}/feedback", json={"feedback_type": "hide"})

        client.set_cookie("mytoken", tok_alice)
        bad_mode = client.put("/api/feed/preferences", json={"feed_mode": "viral_only"})
        bad_topic = client.put("/api/feed/preferences", json={"preferred_topics": ["bad topic!"]})
        bad_kw = client.put("/api/feed/preferences", json={"muted_keywords": ["x"]})
        too_many_topics = client.put("/api/feed/preferences", json={"preferred_topics": [f"tag_{i}" for i in range(35)]})

        save_prefs = client.put("/api/feed/preferences", json={
            "feed_mode": "recommended",
            "preferred_topics": ["#DevOps", "devops", "PYTHON"],
            "muted_topics": ["#Spoiler", "SPOILER"],
            "muted_keywords": ["Giveaway", "  giveaway "],
            "reduced_accounts": ["@Someone"],
        })
        saved = (save_prefs.get_json() or {}).get("preferences") or {}

        # Verify persisted mode is respected when returning with empty tab
        ret_feed = client.get("/get_posts?limit=20").get_json() or {}

        record(
            "1.1",
            "Auth, validation, normalization/dedup & persisted default feed mode enforced",
            (
                unauth_get.status_code == 401
                and unauth_put.status_code == 401
                and unauth_fb.status_code == 401
                and bad_mode.status_code == 400
                and bad_topic.status_code == 400
                and bad_kw.status_code == 400
                and too_many_topics.status_code == 400
                and save_prefs.status_code == 200
                and saved.get("feed_mode") == "recommended"
                and saved.get("preferred_topics") == ["devops", "python"]
                and saved.get("muted_topics") == ["spoiler"]
                and saved.get("muted_keywords") == ["giveaway"]
                and ret_feed.get("tab") == "recommended"
            ),
            f"mode={saved.get('feed_mode')}, pref={saved.get('preferred_topics')}, auto_tab={ret_feed.get('tab')}",
        )

        # ------------------------------------------------------------------
        # 2. Content Controls Filtering & Security Isolation Across Feed Modes
        # ------------------------------------------------------------------
        f_following = client.get("/get_posts?tab=following&limit=20").get_json() or {}
        f_latest = client.get("/get_posts?tab=latest&limit=20").get_json() or {}
        f_rec = client.get("/get_posts?tab=recommended&limit=20").get_json() or {}

        ids_following = [p.get("_id") for p in (f_following.get("posts") or [])]
        ids_latest = [p.get("_id") for p in (f_latest.get("posts") or [])]
        ids_rec = [p.get("_id") for p in (f_rec.get("posts") or [])]

        forbidden_ids = {p_muted_topic_id, p_muted_kw_id, p_blocked_id, p_priv_id, p_sched_id}
        all_returned = set(ids_following + ids_latest + ids_rec)

        # Verify Recommended ranks topic-matched / followed higher than plain p_general_new_id
        # and includes honest recommendation_reason
        rec_posts = f_rec.get("posts") or []
        top_rec_ids = [p.get("_id") for p in rec_posts[:2]]
        rec_topic_card = next((p for p in rec_posts if p.get("_id") == p_topic_match_id), {})

        # Bob's feed must NOT be affected by Alice's muted topics/keywords
        client.set_cookie("mytoken", tok_followed)
        bob_latest = client.get("/get_posts?tab=latest&limit=20").get_json() or {}
        bob_ids = [p.get("_id") for p in (bob_latest.get("posts") or [])]

        record(
            "2.1",
            "Muted topics/keywords, blocked, private & scheduled posts excluded; Recommended ranking & reasons accurate",
            (
                len(forbidden_ids & all_returned) == 0
                and p_followed_id in ids_following
                and p_topic_match_id not in ids_following
                and p_topic_match_id in ids_latest
                and p_topic_match_id in top_rec_ids
                and "devops" in (rec_topic_card.get("recommendation_reason") or "").lower()
                and p_muted_topic_id in bob_ids
            ),
            f"leaked_forbidden={len(forbidden_ids & all_returned)}, top_rec={top_rec_ids}, reason={rec_topic_card.get('recommendation_reason')}",
        )

        # ------------------------------------------------------------------
        # 3. Post-Level Feedback (Hide, Undo, Not Interested, More Like This)
        # ------------------------------------------------------------------
        client.set_cookie("mytoken", tok_alice)
        bad_fb = client.post(f"/api/feed/posts/{p_topic_match_id}/feedback", json={"feedback_type": "super_boost"})
        priv_fb = client.post(f"/api/feed/posts/{p_priv_id}/feedback", json={"feedback_type": "hide"})

        # Hide p_general_new_id -> disappears from Latest & Recommended & pagination, without altering db.posts or likes
        r_hide = client.post(f"/api/feed/posts/{p_general_new_id}/feedback", json={"feedback_type": "hide"})
        r_hide_dup = client.post(f"/api/feed/posts/{p_general_new_id}/feedback", json={"feedback_type": "hide"})
        fb_doc_cnt = active_db.feed_feedback.count_documents({"user_id": u_alice, "post_id": p_general_new_id})

        latest_after_hide = [p.get("_id") for p in (client.get("/get_posts?tab=latest&limit=20").get_json() or {}).get("posts", [])]
        rec_after_hide = [p.get("_id") for p in (client.get("/get_posts?tab=recommended&limit=20").get_json() or {}).get("posts", [])]
        hidden_list = client.get("/api/feed/hidden-posts").get_json() or {}
        likes_count = active_db.likes.count_documents({"post_id": p_general_new_id})

        # Undo hide via DELETE /api/feed/hidden-posts/<id>
        r_unhide = client.delete(f"/api/feed/hidden-posts/{p_general_new_id}")
        latest_after_unhide = [p.get("_id") for p in (client.get("/get_posts?tab=latest&limit=20").get_json() or {}).get("posts", [])]

        # Test Not Interested demotes p_topic_match_id below p_followed_id & More Like This
        r_not_int = client.post(f"/api/feed/posts/{p_topic_match_id}/feedback", json={"feedback_type": "not_interested"})
        rec_after_not_int = [p.get("_id") for p in (client.get("/get_posts?tab=recommended&limit=20").get_json() or {}).get("posts", [])]
        demoted_pos = rec_after_not_int.index(p_topic_match_id) if p_topic_match_id in rec_after_not_int else -1
        followed_pos = rec_after_not_int.index(p_followed_id) if p_followed_id in rec_after_not_int else -1

        record(
            "3.1",
            "Hide, hidden review/undo, Not Interested ranking demotion & invalid/IDOR feedback checks pass",
            (
                bad_fb.status_code == 400
                and priv_fb.status_code == 403
                and r_hide.status_code == 200
                and r_hide_dup.status_code == 200
                and fb_doc_cnt == 1
                and p_general_new_id not in latest_after_hide
                and p_general_new_id not in rec_after_hide
                and any(h.get("post_id") == p_general_new_id for h in (hidden_list.get("hidden_posts") or []))
                and likes_count == 0
                and r_unhide.status_code == 200
                and p_general_new_id in latest_after_unhide
                and r_not_int.status_code == 200
                and followed_pos != -1
                and demoted_pos > followed_pos
            ),
            f"hidden_cnt={fb_doc_cnt}, demoted_pos={demoted_pos} > followed_pos={followed_pos}",
        )

        # ------------------------------------------------------------------
        # 4. Recommended & Muted-Keyword Cursor Pagination (Zero Duplicates)
        # ------------------------------------------------------------------
        # Add 3 extra public posts so Recommended & Latest paginate across pages cleanly
        for i in range(3):
            active_db.posts.insert_one({
                "username": u_public,
                "profile_name": "Public Creator",
                "comment": f"Extra pagination item {i} #web",
                "hashtags": ["web"],
                "privacy": "public",
                "publication_status": "published",
                "date": (base_dt - timedelta(minutes=30 + i)).isoformat(),
            })

        rec_p1 = client.get("/get_posts?tab=recommended&limit=2").get_json() or {}
        rec_p2 = client.get(f"/get_posts?tab=recommended&limit=2&cursor={rec_p1.get('next_cursor')}").get_json() or {}
        rec_p1_ids = [p.get("_id") for p in (rec_p1.get("posts") or [])]
        rec_p2_ids = [p.get("_id") for p in (rec_p2.get("posts") or [])]
        bad_rec_cur = client.get("/get_posts?tab=recommended&cursor=invalid_token")

        lat_p1 = client.get("/get_posts?tab=latest&limit=2").get_json() or {}
        lat_p2 = client.get(f"/get_posts?tab=latest&limit=2&cursor={lat_p1.get('next_cursor')}").get_json() or {}
        lat_p1_ids = [p.get("_id") for p in (lat_p1.get("posts") or [])]
        lat_p2_ids = [p.get("_id") for p in (lat_p2.get("posts") or [])]

        record(
            "4.1",
            "Recommended tuple cursor & keyword-filtered Latest pagination produce zero duplicates",
            (
                len(rec_p1_ids) == 2
                and len(rec_p2_ids) > 0
                and len(set(rec_p1_ids) & set(rec_p2_ids)) == 0
                and bad_rec_cur.status_code == 400
                and len(lat_p1_ids) == 2
                and len(lat_p2_ids) > 0
                and len(set(lat_p1_ids) & set(lat_p2_ids)) == 0
                and p_muted_kw_id not in (lat_p1_ids + lat_p2_ids)
            ),
            f"rec_overlap={len(set(rec_p1_ids) & set(rec_p2_ids))}, lat_overlap={len(set(lat_p1_ids) & set(lat_p2_ids))}",
        )

        # ------------------------------------------------------------------
        # 5. Reset Preferences & Frontend HTML / JS Contracts
        # ------------------------------------------------------------------
        r_reset = client.post("/api/feed/preferences/reset", json={"clear_feedback": True})
        reset_prefs = (r_reset.get_json() or {}).get("preferences") or {}

        r_home_html = client.get("/")
        r_settings_html = client.get("/settings")
        home_str = r_home_html.get_data(as_text=True)
        settings_str = r_settings_html.get_data(as_text=True)
        with open("static/myjs.js", encoding="utf-8") as f:
            js_src = f.read()

        record(
            "5.1",
            "Reset preferences & Home/Settings HTML (200) and JS contracts verified",
            (
                r_reset.status_code == 200
                and reset_prefs.get("feed_mode") == "following"
                and reset_prefs.get("preferred_topics") == []
                and reset_prefs.get("muted_keywords") == []
                and reset_prefs.get("hidden_posts_count") == 0
                and r_home_html.status_code == 200
                and r_settings_html.status_code == 200
                and "tab-recommended" in home_str
                and "tab-latest" in home_str
                and "feed-personalize-link" in home_str
                and "tab-feed" in settings_str
                and "form-feed-preferences" in settings_str
                and "submit_feed_feedback" in js_src
                and "undo_feed_feedback" in js_src
            ),
            f"home={r_home_html.status_code}, settings={r_settings_html.status_code}, reset_mode={reset_prefs.get('feed_mode')}",
        )

    finally:
        cleanup()

    passed = sum(1 for _, _, ok, _ in test_results if ok)
    total = len(test_results)
    print("-" * 68)
    print(f"RESULT ({mode_label}): {passed}/{total} passed")
    print("=" * 68)
    return passed == total


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sweeter Feed Personalization & Controls Test Suite")
    parser.add_argument("--mock-db", action="store_true", help="Run tests against in-memory mock MongoDB")
    args = parser.parse_args()
    sys.exit(0 if run_tests(use_mock_db=args.mock_db) else 1)
