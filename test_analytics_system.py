import os
import sys
import argparse
from datetime import datetime, timedelta, timezone

import jwt
from bson import ObjectId

import app as app_module
import database as db_module
import notifications as notif_module
from test_rich_media_posts import GREEN, RED, RESET, _MockDB


def run_tests(use_mock_db=False):
    active_db = db_module.db
    mode_label = "LIVE MONGODB"
    if use_mock_db:
        active_db = _MockDB()
        app_module.db = active_db
        db_module.db = active_db
        notif_module.db = active_db
        mode_label = "IN-MEMORY MOCK DB"

    app_module._analytics_rate_buckets.clear()
    orig_rl = app_module.ANALYTICS_RATE_LIMIT_MAX

    client = app_module.app.test_client()
    secret = app_module.app.config["SECRET_KEY"]
    test_results = []

    def record(num, name, passed, details=""):
        status = "PASS" if passed else "FAIL"
        color = GREEN if passed else RED
        print(f"[{color}{status}{RESET}] {num}. {name}: {details}")
        test_results.append((num, name, passed, details))

    u_owner = "anl_owner"
    u_viewer1 = "anl_viewer1"
    u_viewer2 = "anl_viewer2"
    u_blocked = "anl_blocked"
    u_private = "anl_private"
    all_users = [u_owner, u_viewer1, u_viewer2, u_blocked, u_private]

    def make_token(username):
        return jwt.encode(
            {"id": username, "exp": datetime.now(timezone.utc) + timedelta(hours=2)},
            secret,
            algorithm="HS256",
        )

    def auth(token):
        client.set_cookie("mytoken", token)

    def clear_auth():
        client.delete_cookie("mytoken")

    try:
        active_db.users.delete_many({"username": {"$in": all_users}})
        active_db.posts.delete_many({"username": {"$in": all_users}})
        active_db.comments.delete_many({"username": {"$in": all_users}})
        active_db.likes.delete_many({"username": {"$in": all_users}})
        active_db.bookmarks.delete_many({"username": {"$in": all_users}})
        active_db.follows.delete_many({"$or": [{"follower": {"$in": all_users}}, {"following": {"$in": all_users}}]})
        active_db.blocks.delete_many({"$or": [{"blocker": {"$in": all_users}}, {"blocked": {"$in": all_users}}]})
        active_db.post_impressions.delete_many({"post_author": {"$in": all_users}})
        active_db.profile_visits.delete_many({"profile_user_id": {"$in": all_users}})
        active_db.daily_analytics.delete_many({"user_id": {"$in": all_users}})

        active_db.users.insert_many([
            {"username": u_owner, "password": "pw", "profile_name": "Analytics Owner", "profile_pic_real": "profile_pics/profile_placeholder.png"},
            {"username": u_viewer1, "password": "pw", "profile_name": "Viewer One", "profile_pic_real": "profile_pics/profile_placeholder.png"},
            {"username": u_viewer2, "password": "pw", "profile_name": "Viewer Two", "profile_pic_real": "profile_pics/profile_placeholder.png"},
            {"username": u_blocked, "password": "pw", "profile_name": "Blocked User", "profile_pic_real": "profile_pics/profile_placeholder.png"},
            {"username": u_private, "password": "pw", "profile_name": "Private User", "profile_pic_real": "profile_pics/profile_placeholder.png", "is_private": True},
        ])

        t_owner = make_token(u_owner)
        t_v1 = make_token(u_viewer1)
        t_v2 = make_token(u_viewer2)
        t_blocked = make_token(u_blocked)
        t_private = make_token(u_private)

        now_iso = datetime.now(timezone.utc).isoformat()
        old_40d_iso = (datetime.now(timezone.utc) - timedelta(days=40)).isoformat()

        # Owner creates 2 posts: 1 recent, 1 old (40 days ago)
        auth(t_owner)
        p_recent = active_db.posts.insert_one({
            "username": u_owner,
            "profile_name": "Analytics Owner",
            "profile_pic_real": "profile_pics/profile_placeholder.png",
            "comment": "Recent post for analytics",
            "date": now_iso,
        })
        pid_recent = str(p_recent.inserted_id)

        p_old = active_db.posts.insert_one({
            "username": u_owner,
            "profile_name": "Analytics Owner",
            "profile_pic_real": "profile_pics/profile_placeholder.png",
            "comment": "Old 40d post",
            "date": old_40d_iso,
        })
        pid_old = str(p_old.inserted_id)

        print("=" * 68)
        print(f"RUNNING POST & PROFILE ANALYTICS TEST SUITE ({mode_label})")
        print("=" * 68)

        # 1. Authentication, IDOR & Bad Input Validation
        clear_auth()
        r_unauth_page = client.get("/analytics")
        r_unauth_prof = client.get("/api/analytics/profile")
        r_unauth_post = client.get(f"/api/analytics/posts/{pid_recent}")
        r_unauth_track = client.post("/api/analytics/impressions", json={"post_ids": [pid_recent]})

        auth(t_v1)
        r_idor_post = client.get(f"/api/analytics/posts/{pid_recent}")
        r_idor_page = client.get(f"/analytics/posts/{pid_recent}")
        auth(t_owner)
        r_bad_id = client.get("/api/analytics/posts/invalid_id")
        r_missing_id = client.get(f"/api/analytics/posts/{ObjectId()}")
        r_bad_range = client.get("/api/analytics/profile?range=1000d")

        record(
            "1.1",
            "Auth enforcement, IDOR owner-only checks, invalid IDs & invalid date range validation",
            r_unauth_page.status_code == 302
            and r_unauth_prof.status_code == 401
            and r_unauth_post.status_code == 401
            and r_unauth_track.status_code == 401
            and r_idor_post.status_code == 403
            and r_idor_page.status_code == 403
            and r_bad_id.status_code == 400
            and r_missing_id.status_code == 404
            and r_bad_range.status_code == 400,
            f"idor_api={r_idor_post.status_code}, idor_page={r_idor_page.status_code}, bad_range={r_bad_range.status_code}",
        )

        # 2. Engagement Rate Zero-Impressions Unavailable State
        r_zero = client.get(f"/api/analytics/posts/{pid_recent}")
        d_zero = r_zero.get_json() or {}
        record(
            "2.1",
            "Engagement rate returns unavailable state when impressions=0 (no division by zero)",
            r_zero.status_code == 200
            and (d_zero.get("lifetime") or {}).get("impressions") == 0
            and (d_zero.get("lifetime") or {}).get("engagement_rate") is None
            and (d_zero.get("lifetime") or {}).get("engagement_rate_available") is False,
            f"rate={(d_zero.get('lifetime') or {}).get('engagement_rate')}, avail={(d_zero.get('lifetime') or {}).get('engagement_rate_available')}",
        )

        # 3. Post Impression Tracking, Deduplication & Owner Exclusion
        # Owner views own post -> excluded (skipped)
        auth(t_owner)
        r_own_imp = client.post("/api/analytics/impressions", json={"post_ids": [pid_recent]})
        d_own_imp = r_own_imp.get_json() or {}

        # Viewer 1 tracks impression twice within 24h -> 1 recorded, 1 deduplicated
        auth(t_v1)
        r_v1_imp1 = client.post("/api/analytics/impressions", json={"post_ids": [pid_recent, pid_old]})
        r_v1_imp2 = client.post("/api/analytics/impressions", json={"post_ids": [pid_recent]})
        d_v1_1 = r_v1_imp1.get_json() or {}
        d_v1_2 = r_v1_imp2.get_json() or {}

        # Viewer 2 tracks impression on pid_recent -> 1 recorded (total=2 impressions, 2 unique viewers)
        auth(t_v2)
        client.post("/api/analytics/impressions", json={"post_ids": [pid_recent]})

        # Blocked user cannot record impression on owner's post
        active_db.blocks.insert_one({"blocker": u_owner, "blocked": u_blocked})
        auth(t_blocked)
        r_blk_imp = client.post("/api/analytics/impressions", json={"post_ids": [pid_recent]})
        d_blk_imp = r_blk_imp.get_json() or {}

        record(
            "3.1",
            "Post impressions deduplicate within 24h, exclude owner & blocked users, and preserve viewer privacy",
            d_own_imp.get("recorded") == 0
            and d_v1_1.get("recorded") == 2
            and d_v1_2.get("recorded") == 0
            and d_v1_2.get("deduplicated") == 1
            and d_blk_imp.get("recorded") == 0
            and active_db.post_impressions.count_documents({"post_id": pid_recent}) == 2,
            f"own={d_own_imp.get('recorded')}, v1_dup={d_v1_2.get('deduplicated')}, blk={d_blk_imp.get('recorded')}",
        )

        # 4. Interactions, Engagement Rate & Date Range Filtering
        # Add 1 like (new timestamped), 1 comment, 1 repost, 1 bookmark on pid_recent
        auth(t_v1)
        client.post("/update_like", data={"post_id_give": pid_recent, "type_give": "heart", "action_give": "like"})
        client.post("/create_comment", data={"post_id_give": pid_recent, "content_give": "Nice post!"})
        client.post(f"/api/posts/{pid_recent}/repost")
        client.post(f"/api/posts/{pid_recent}/bookmark")

        # Add an old comment (40 days ago) on pid_old + a legacy untimestamped like on pid_old
        active_db.comments.insert_one({"post_id": pid_old, "username": u_viewer2, "content": "Old comment", "created_at": old_40d_iso, "is_deleted": False})
        active_db.likes.insert_one({"post_id": pid_old, "username": u_viewer2, "type": "heart"})  # no created_at -> legacy

        auth(t_owner)
        r_post_30 = client.get(f"/api/analytics/posts/{pid_recent}?range=30d")
        d_p30 = r_post_30.get_json() or {}
        life_p = d_p30.get("lifetime") or {}
        # 2 impressions, 4 interactions (1 like + 1 comment + 1 repost + 1 bookmark) => ER = 4/2*100 = 200.0%
        expected_er = (life_p.get("engagement_rate") == 200.0 and life_p.get("engagement_rate_available") is True)

        # Verify date range filtering separates old 40d activity (excluded from 30d, included in 90d)
        r_old_30 = client.get(f"/api/analytics/posts/{pid_old}?range=30d")
        r_old_90 = client.get(f"/api/analytics/posts/{pid_old}?range=90d")
        d_old30 = r_old_30.get_json() or {}
        d_old90 = r_old_90.get_json() or {}

        # Verify viewer identities are NOT exposed in post analytics response
        raw_str = str(d_p30)
        no_viewer_leak = (u_viewer1 not in raw_str and u_viewer2 not in raw_str)

        record(
            "4.1",
            "Post engagement rate calculation, date-range separation (30d vs 90d), legacy transparency & no viewer leak",
            expected_er
            and life_p.get("total_engagement") == 4
            and (d_old30.get("period") or {}).get("comments") == 0
            and (d_old90.get("period") or {}).get("comments") == 1
            and (d_old30.get("period") or {}).get("legacy_untimestamped_reactions") == 1
            and no_viewer_leak,
            f"er={life_p.get('engagement_rate')}, old30_cmt={(d_old30.get('period') or {}).get('comments')}, old90_cmt={(d_old90.get('period') or {}).get('comments')}",
        )

        # 5. Profile Visit Tracking, Privacy, Deduplication & Snapshots
        # Owner visiting own profile -> self_visit excluded
        auth(t_owner)
        r_self_visit = client.post("/api/analytics/profile-visits", json={"username": u_owner})
        # Viewer 1 visits owner twice -> 1 recorded (201), 1 deduplicated (200)
        auth(t_v1)
        r_pv1 = client.post("/api/analytics/profile-visits", json={"username": u_owner})
        r_pv2 = client.post("/api/analytics/profile-visits", json={"username": u_owner})
        # Blocked user cannot record visit on owner's profile (403)
        auth(t_blocked)
        r_pv_blk = client.post("/api/analytics/profile-visits", json={"username": u_owner})
        # Non-follower cannot visit private account profile (403)
        auth(t_v1)
        r_pv_priv = client.post("/api/analytics/profile-visits", json={"username": u_private})

        # Viewer 1 follows owner, then owner loads profile analytics & growth -> daily snapshot created
        client.post(f"/api/users/{u_owner}/follow")

        auth(t_owner)
        r_prof = client.get("/api/analytics/profile?range=30d")
        d_prof = r_prof.get_json() or {}
        r_growth = client.get("/api/analytics/profile/growth?range=7d")
        d_growth = r_growth.get_json() or {}
        growth_series = d_growth.get("series") or []
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        today_point = next((x for x in growth_series if x["date"] == today_str), {})
        past_point = growth_series[0] if growth_series else {}

        r_top = client.get("/api/analytics/profile/top-posts?sort=engagement&limit=1&page=1")
        d_top = r_top.get_json() or {}

        record(
            "5.1",
            "Profile visit dedup/self/block/private enforcement, daily follower snapshots (no fake history) & top posts",
            (r_self_visit.get_json() or {}).get("recorded") is False
            and r_pv1.status_code == 201
            and (r_pv2.get_json() or {}).get("deduplicated") is True
            and r_pv_blk.status_code == 403
            and r_pv_priv.status_code == 403
            and (d_prof.get("overview_lifetime") or {}).get("total_profile_visits") == 1
            and (d_prof.get("overview_lifetime") or {}).get("total_followers") == 1
            and (d_prof.get("period_summary") or {}).get("new_followers") == 1
            and today_point.get("followers_snapshot") == 1
            and past_point.get("followers_snapshot") is None
            and len(d_top.get("posts") or []) == 1
            and (d_top.get("posts") or [{}])[0].get("_id") == pid_recent
            and d_top.get("has_more") is True,
            f"visits={(d_prof.get('overview_lifetime') or {}).get('total_profile_visits')}, snap_today={today_point.get('followers_snapshot')}, past_snap={past_point.get('followers_snapshot')}",
        )

        # 6. Rate Limiting Protection & Deleted Post Behavior
        app_module._analytics_rate_buckets.clear()
        app_module.ANALYTICS_RATE_LIMIT_MAX = 2
        auth(t_v2)
        rl_codes = [
            client.post("/api/analytics/impressions", json={"post_ids": [pid_recent]}).status_code
            for _ in range(3)
        ]
        app_module.ANALYTICS_RATE_LIMIT_MAX = orig_rl
        app_module._analytics_rate_buckets.clear()

        # Deleting pid_recent cleans up post_impressions and analytics API returns 404 afterwards
        auth(t_owner)
        client.post(f"/api/posts/{pid_recent}/delete")
        r_after_del = client.get(f"/api/analytics/posts/{pid_recent}")
        impr_left = active_db.post_impressions.count_documents({"post_id": pid_recent})
        record(
            "6.1",
            "Tracking rate limit (429) and deleted post analytics cleanup (404 & 0 orphaned impressions)",
            rl_codes == [200, 200, 429] and r_after_del.status_code == 404 and impr_left == 0,
            f"rl={rl_codes}, after_del={r_after_del.status_code}, left={impr_left}",
        )

        # 7. Dashboard HTML Render & Frontend Contract Verification
        r_anl_html = client.get("/analytics")
        r_pa_html = client.get(f"/analytics/posts/{pid_old}")

        base_dir = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(base_dir, "static", "myjs.js"), encoding="utf-8") as f:
            js_src = f.read()
        with open(os.path.join(base_dir, "templates", "analytics.html"), encoding="utf-8") as f:
            anl_html = f.read()
        with open(os.path.join(base_dir, "templates", "post_analytics.html"), encoding="utf-8") as f:
            pa_html = f.read()

        js_ok = all(
            tok in js_src
            for tok in [
                "IntersectionObserver",
                "init_post_impression_tracker",
                "track_profile_visit",
                "init_profile_analytics_page",
                "load_post_analytics",
                "/analytics/posts/",
            ]
        )
        tpl_ok = (
            r_anl_html.status_code == 200
            and r_pa_html.status_code == 200
            and 'id="analytics-overview-grid"' in anl_html
            and 'id="post-analytics-overview"' in pa_html
        )
        record(
            "7.1",
            "Analytics pages render 200 HTML and frontend IntersectionObserver & dashboard contracts present",
            js_ok and tpl_ok,
            f"js_ok={js_ok}, tpl_ok={tpl_ok}",
        )

    finally:
        app_module.ANALYTICS_RATE_LIMIT_MAX = orig_rl
        app_module._analytics_rate_buckets.clear()

    passed_count = sum(1 for _, _, p, _ in test_results if p)
    total_count = len(test_results)
    print("-" * 68)
    print(f"RESULT ({mode_label}): {passed_count}/{total_count} passed")
    print("=" * 68)
    return passed_count == total_count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Sweeter Post & Profile Analytics tests")
    parser.add_argument("--mock-db", action="store_true", help="Use in-memory mock DB instead of MongoDB")
    args = parser.parse_args()
    success = run_tests(use_mock_db=args.mock_db)
    sys.exit(0 if success else 1)
