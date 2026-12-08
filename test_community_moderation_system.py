import argparse
import sys
import tempfile
import shutil
from datetime import datetime, timedelta, timezone

import jwt
from bson import ObjectId

import app as app_module
import database as db_module
import notifications as notif_module
from test_rich_media_posts import GREEN, RED, RESET, _MockCollection, _MockDB


def run_tests(use_mock_db=False):
    active_db = db_module.db
    mode_label = "LIVE MONGODB"
    if use_mock_db:
        active_db = _MockDB()
        active_db.community_bans = _MockCollection()
        active_db.community_moderation_logs = _MockCollection()
        app_module.db = active_db
        db_module.db = active_db
        notif_module.db = active_db
        mode_label = "IN-MEMORY MOCK DB"

    orig_post_dir = app_module.app.config["POST_UPLOAD_DIR"]
    orig_comm_dir = app_module.app.config["COMMUNITY_UPLOAD_DIR"]
    temp_post_dir = tempfile.mkdtemp(prefix="sweeter_cmod_posts_")
    temp_comm_dir = tempfile.mkdtemp(prefix="sweeter_cmod_media_")
    app_module.app.config["POST_UPLOAD_DIR"] = temp_post_dir
    app_module.app.config["COMMUNITY_UPLOAD_DIR"] = temp_comm_dir

    client = app_module.app.test_client()
    secret = app_module.app.config["SECRET_KEY"]
    test_results = []

    def record(num, name, passed, details=""):
        status = "PASS" if passed else "FAIL"
        color = GREEN if passed else RED
        print(f"[{color}{status}{RESET}] {num}. {name}: {details}")
        test_results.append((num, name, passed, details))

    u_owner = "cmod_owner"
    u_mod = "cmod_mod"
    u_member = "cmod_member"
    u_bad = "cmod_baduser"
    u_outsider = "cmod_outsider"
    all_users = [u_owner, u_mod, u_member, u_bad, u_outsider]

    def make_token(username):
        return jwt.encode(
            {"id": username, "exp": datetime.now(timezone.utc) + timedelta(hours=2)},
            secret,
            algorithm="HS256",
        )

    def auth(username):
        client.set_cookie("mytoken", make_token(username))

    def cleanup_all():
        active_db.users.delete_many({"username": {"$in": all_users}})
        active_db.posts.delete_many({"username": {"$in": all_users}})
        comms = list(active_db.communities.find({"creator_id": {"$in": all_users}}))
        cids = [str(c["_id"]) for c in comms]
        active_db.communities.delete_many({"creator_id": {"$in": all_users}})
        if cids:
            active_db.community_members.delete_many({"community_id": {"$in": cids}})
            active_db.community_requests.delete_many({"community_id": {"$in": cids}})
            active_db.community_bans.delete_many({"community_id": {"$in": cids}})
            active_db.community_moderation_logs.delete_many({"community_id": {"$in": cids}})
            active_db.reports.delete_many({"community_id": {"$in": cids}})
            active_db.posts.delete_many({"community_id": {"$in": cids}})
        active_db.comments.delete_many({"username": {"$in": all_users}})
        active_db.reports.delete_many({"reporter_id": {"$in": all_users}})
        active_db.notifications.delete_many({"$or": [{"actor": {"$in": all_users}}, {"recipient": {"$in": all_users}}]})

    try:
        cleanup_all()
        now_iso = datetime.now(timezone.utc).isoformat()
        for uname, pname in [
            (u_owner, "Owner ModTest"),
            (u_mod, "Moderator ModTest"),
            (u_member, "Member ModTest"),
            (u_bad, "Troublemaker ModTest"),
            (u_outsider, "Outsider ModTest"),
        ]:
            active_db.users.insert_one({
                "username": uname,
                "profile_name": pname,
                "password": "hashed_dummy_password",
                "profile_pic_real": "profile_pics/profile_placeholder.png",
                "is_private": False,
                "created_at": now_iso,
            })

        # 1. Create Community & Role Assignment Hierarchy
        auth(u_owner)
        res = client.post("/api/communities", json={
            "name": "Moderation Guild",
            "slug": "mod-guild",
            "description": "Komunitas uji moderasi",
            "visibility": "public",
        })
        comm_data = (res.get_json() or {}).get("community", {})
        cid = comm_data.get("_id")
        record(1, "Owner creates community", res.status_code == 201 and comm_data.get("is_owner") is True and comm_data.get("my_role") == "creator", f"status={res.status_code}, slug={comm_data.get('slug')}")

        for uname in (u_mod, u_member, u_bad):
            auth(uname)
            jres = client.post(f"/api/communities/{cid}/join")
            assert jres.status_code == 200, f"Join failed for {uname}: {jres.get_json()}"

        # Self-promotion blocked (IDOR / privilege escalation)
        auth(u_member)
        r_self_prom = client.post(f"/api/communities/{cid}/members/{u_member}/role", json={"role": "moderator"})
        auth(u_owner)
        r_owner_self = client.post(f"/api/communities/{cid}/members/{u_owner}/role", json={"role": "member"})
        r_promote = client.post(f"/api/communities/{cid}/members/{u_mod}/role", json={"role": "moderator"})
        auth(u_mod)
        r_mod_promote = client.post(f"/api/communities/{cid}/members/{u_member}/role", json={"role": "moderator"})
        r_mod_settings = client.post(f"/api/communities/{cid}/update", json={"name": "Hijacked Name"})
        record(2, "Role permissions & self-promotion guard", (
            r_self_prom.status_code == 403
            and r_owner_self.status_code == 400
            and r_promote.status_code == 200
            and r_mod_promote.status_code == 403
            and r_mod_settings.status_code == 403
        ), f"self_prom={r_self_prom.status_code}, owner_self={r_owner_self.status_code}, promote={r_promote.status_code}, mod_settings={r_mod_settings.status_code}")

        # 2. Community Rules CRUD without deleting existing posts
        auth(u_member)
        r_mem_post = client.post(f"/api/communities/{cid}/posts", data={"comment_give": "Existing community post before rules"})
        existing_pid = (r_mem_post.get_json() or {}).get("post_id")

        auth(u_mod)
        r_mod_rule = client.post(f"/api/communities/{cid}/rules", json={"title": "Mod Rule", "description": "No"})
        auth(u_owner)
        r_create_rule = client.post(f"/api/communities/{cid}/rules", json={"title": "No Spam", "description": "Dilarang spam tautan atau promosi berlebihan."})
        rule_id = ((r_create_rule.get_json() or {}).get("rule") or {}).get("id")
        r_edit_rule = client.post(f"/api/communities/{cid}/rules/{rule_id}", json={"title": "No Spam Allowed", "description": "Updated rule description"})

        auth(u_member)
        r_list_rules = client.get(f"/api/communities/{cid}/rules")
        rules_after_edit = (r_list_rules.get_json() or {}).get("rules", [])

        auth(u_owner)
        r_del_rule = client.post(f"/api/communities/{cid}/rules/{rule_id}/delete")
        # Ensure existing post still exists after rule deletion
        still_exists = active_db.posts.find_one({"_id": ObjectId(existing_pid)}) is not None
        record(3, "Community Rules CRUD (Owner-only write, preserves posts)", (
            r_mod_rule.status_code == 403
            and r_create_rule.status_code == 201
            and r_edit_rule.status_code == 200
            and len(rules_after_edit) == 1 and rules_after_edit[0]["title"] == "No Spam Allowed"
            and r_del_rule.status_code == 200
            and still_exists
        ), f"rule_id={rule_id}, post_preserved={still_exists}")

        # 3. Pin / Unpin Posts & Pagination Ordering
        auth(u_member)
        created_pids = [existing_pid]
        for i in range(4):
            pr = client.post(f"/api/communities/{cid}/posts", data={"comment_give": f"Community feed item {i}"})
            created_pids.append((pr.get_json() or {}).get("post_id"))

        # Member cannot pin
        r_mem_pin = client.post(f"/api/communities/{cid}/posts/{created_pids[1]}/pin")
        # Moderator pins 3 posts (max 3), 4th fails with 400
        auth(u_mod)
        r_pin1 = client.post(f"/api/communities/{cid}/posts/{created_pids[0]}/pin")
        r_pin2 = client.post(f"/api/communities/{cid}/posts/{created_pids[1]}/pin")
        r_pin3 = client.post(f"/api/communities/{cid}/posts/{created_pids[2]}/pin")
        r_pin4 = client.post(f"/api/communities/{cid}/posts/{created_pids[3]}/pin")

        page1 = (client.get(f"/api/communities/{cid}/posts?limit=2").get_json() or {})
        page1_posts = page1.get("posts", [])
        next_cur = page1.get("next_cursor")
        page2 = (client.get(f"/api/communities/{cid}/posts?limit=2&cursor={next_cur}").get_json() or {}) if next_cur else {}
        page2_ids = {p["_id"] for p in page2.get("posts", [])}
        pinned_ids = {created_pids[0], created_pids[1], created_pids[2]}
        r_unpin1 = client.post(f"/api/communities/{cid}/posts/{created_pids[0]}/unpin")
        record(4, "Pin/Unpin limit & pinned-first non-duplicated pagination", (
            r_mem_pin.status_code == 403
            and r_pin1.status_code == 200 and r_pin2.status_code == 200 and r_pin3.status_code == 200
            and r_pin4.status_code == 400
            and len(page1_posts) == 5  # 3 pinned + 2 regular
            and all(p.get("is_pinned") for p in page1_posts[:3])
            and len(pinned_ids & page2_ids) == 0
            and r_unpin1.status_code == 200
        ), f"p1_len={len(page1_posts)}, p4={r_pin4.status_code}, p2_pinned_overlap={len(pinned_ids & page2_ids)}")

        # 4. Comment & Post Moderation Deletion + Report Queue Integration
        auth(u_bad)
        r_bad_post = client.post(f"/api/communities/{cid}/posts", data={"comment_give": "Spam post by bad user"})
        bad_pid = (r_bad_post.get_json() or {}).get("post_id")
        r_bad_cmt = client.post("/create_comment", data={"post_id_give": existing_pid, "content_give": "Offensive comment"})
        bad_cid = ((r_bad_cmt.get_json() or {}).get("comment") or {}).get("_id")

        # Member reports both post & comment via existing /api/reports
        auth(u_member)
        rep_post = client.post("/api/reports", json={"target_type": "post", "target_id": bad_pid, "reason": "spam", "description": "Spam post in community"})
        rep_cmt = client.post("/api/reports", json={"target_type": "comment", "target_id": bad_cid, "reason": "harassment", "description": "Rude comment"})
        rep_post_id = (rep_post.get_json() or {}).get("report_id")
        rep_cmt_id = (rep_cmt.get_json() or {}).get("report_id")

        # Non-moderators cannot access moderation queue or logs (privacy of reporter preserved)
        r_mem_queue = client.get(f"/api/communities/{cid}/moderation/reports")
        r_mem_logs = client.get(f"/api/communities/{cid}/moderation/logs")
        auth(u_outsider)
        r_out_queue = client.get(f"/api/communities/{cid}/moderation/reports")

        # Moderator reviews queue, executes delete_post & delete_comment with notes
        auth(u_mod)
        q_res = client.get(f"/api/communities/{cid}/moderation/reports?status=pending")
        q_items = (q_res.get_json() or {}).get("reports", [])
        q_ids = {r["_id"] for r in q_items}
        r_resolve_post = client.post(f"/api/communities/{cid}/moderation/reports/{rep_post_id}", json={
            "status": "resolved",
            "action": "delete_post",
            "note": "Post spam dihapus oleh moderator",
        })
        r_resolve_cmt = client.post(f"/api/communities/{cid}/moderation/reports/{rep_cmt_id}", json={
            "status": "resolved",
            "action": "delete_comment",
            "note": "Komentar melanggar aturan",
        })
        bad_post_after = active_db.posts.find_one({"_id": ObjectId(bad_pid)})
        bad_cmt_after = active_db.comments.find_one({"_id": ObjectId(bad_cid)})
        record(5, "Integrated Moderation Queue, reporter privacy, post & comment removal", (
            rep_post.status_code == 201 and rep_cmt.status_code == 201
            and r_mem_queue.status_code == 403 and r_mem_logs.status_code == 403 and r_out_queue.status_code == 403
            and rep_post_id in q_ids and rep_cmt_id in q_ids
            and r_resolve_post.status_code == 200 and r_resolve_cmt.status_code == 200
            and bad_post_after is None
            and bad_cmt_after is not None and bad_cmt_after.get("is_deleted") is True and bad_cmt_after.get("deleted_by_moderator") is True
        ), f"queue_cnt={len(q_items)}, post_gone={bad_post_after is None}")

        # 5. Kick & Ban Enforcement Across Join, Invite, Request, Post, Comment, Like, Poll
        auth(u_owner)
        r_poll_post = client.post("/api/polls", json={
            "comment": "Community Poll?",
            "options": ["Yes", "No"],
            "duration_hours": 24,
            "community_id": cid,
        })
        poll_pid = (r_poll_post.get_json() or {}).get("post_id")

        # Moderator kicks member first (allows rejoin), then bans (blocks rejoin/invite/post/comment/like/vote)
        auth(u_mod)
        r_kick_bad = client.post(f"/api/communities/{cid}/members/{u_bad}/remove", json={"reason": "Warning kick"})
        auth(u_bad)
        r_rejoin_after_kick = client.post(f"/api/communities/{cid}/join")

        # Moderator cannot kick/ban Owner or another Moderator
        auth(u_mod)
        r_mod_ban_owner = client.post(f"/api/communities/{cid}/members/{u_owner}/ban", json={"reason": "test"})
        r_ban_bad = client.post(f"/api/communities/{cid}/members/{u_bad}/ban", json={"reason": "Repeated spam & abuse"})

        # Banned user blocked from rejoining, posting, commenting, liking, voting
        auth(u_bad)
        r_bad_rejoin = client.post(f"/api/communities/{cid}/join")
        r_bad_post2 = client.post(f"/api/communities/{cid}/posts", data={"comment_give": "Trying to post while banned"})
        r_bad_cmt2 = client.post("/create_comment", data={"post_id_give": existing_pid, "content_give": "Trying comment while banned"})
        r_bad_like = client.post("/update_like", data={"post_id_give": existing_pid, "type_give": "heart", "action_give": "like"})
        r_bad_vote = client.post(f"/api/polls/{poll_pid}/vote", json={"option_id": "opt_1"})

        # Moderator cannot invite banned user
        auth(u_mod)
        r_inv_banned = client.post(f"/api/communities/{cid}/invite", json={"username": u_bad})
        bans_res = client.get(f"/api/communities/{cid}/bans")
        bans_list = (bans_res.get_json() or {}).get("bans", [])

        # Unban -> still not member until explicitly joining again
        r_unban = client.post(f"/api/communities/{cid}/members/{u_bad}/unban")
        still_not_member = not app_module._is_community_member(cid, u_bad)
        auth(u_bad)
        r_rejoin_after_unban = client.post(f"/api/communities/{cid}/join")

        record(6, "Kick & Ban enforcement across join/invite/post/comment/like/poll & Unban behavior", (
            r_kick_bad.status_code == 200 and r_rejoin_after_kick.status_code == 200
            and r_mod_ban_owner.status_code == 400
            and r_ban_bad.status_code == 200
            and r_bad_rejoin.status_code == 403
            and r_bad_post2.status_code == 403
            and r_bad_cmt2.status_code == 403
            and r_bad_like.status_code == 403
            and r_bad_vote.status_code == 403
            and r_inv_banned.status_code == 403
            and len(bans_list) == 1 and bans_list[0]["user_id"] == u_bad
            and r_unban.status_code == 200 and still_not_member
            and r_rejoin_after_unban.status_code == 200
        ), f"kick={r_kick_bad.status_code}, rejoin_banned={r_bad_rejoin.status_code}, post={r_bad_post2.status_code}, cmt={r_bad_cmt2.status_code}, vote={r_bad_vote.status_code}")

        # 6. Private Community Request Guard While Banned & Audit Logs Check
        auth(u_owner)
        r_priv = client.post("/api/communities", json={
            "name": "Private Mod Circle",
            "slug": "priv-mod-circle",
            "description": "Private circle",
            "visibility": "private",
        })
        priv_cid = ((r_priv.get_json() or {}).get("community") or {}).get("_id")
        r_ban_priv = client.post(f"/api/communities/{priv_cid}/members/{u_bad}/ban", json={"reason": "Preemptive ban"})
        auth(u_bad)
        r_priv_req = client.post(f"/api/communities/{priv_cid}/request")

        auth(u_mod)
        logs_res = client.get(f"/api/communities/{cid}/moderation/logs")
        logs = (logs_res.get_json() or {}).get("logs", [])
        action_types = {l.get("action_type") for l in logs}
        record(7, "Private ban request guard & Moderation audit logs completeness", (
            r_priv.status_code == 201 and r_ban_priv.status_code == 200 and r_priv_req.status_code == 403
            and logs_res.status_code == 200
            and {"pin_post", "unpin_post", "delete_post", "delete_comment", "ban_member", "unban_member", "report_update"}.issubset(action_types)
        ), f"priv_req={r_priv_req.status_code}, log_actions={sorted(action_types)}")

        # 7. Backward Compatibility & HTML Template Render
        legacy_res = active_db.communities.insert_one({
            "name": "Legacy Circle",
            "slug": "legacy-circle",
            "description": "Old community without rules array",
            "visibility": "public",
            "creator_id": u_owner,
            "member_count": 1,
            "created_at": now_iso,
            "updated_at": now_iso,
        })
        legacy_cid = str(legacy_res.inserted_id)
        active_db.community_members.insert_one({
            "community_id": legacy_cid,
            "user_id": u_owner,
            "role": "creator",
            "joined_at": now_iso,
        })
        auth(u_owner)
        r_legacy_api = client.get(f"/api/communities/{legacy_cid}")
        legacy_comm = (r_legacy_api.get_json() or {}).get("community", {})
        r_page = client.get("/communities/mod-guild")
        page_html = r_page.get_data(as_text=True)
        active_db.communities.delete_one({"_id": legacy_res.inserted_id})
        active_db.community_members.delete_many({"community_id": legacy_cid})

        record(8, "Legacy community backward compatibility & detail page UI elements", (
            r_legacy_api.status_code == 200 and legacy_comm.get("rules") == [] and legacy_comm.get("is_owner") is True
            and r_page.status_code == 200
            and "cdtab-moderation" in page_html
            and "cdtab-rules" in page_html
            and "comm-mod-confirm-modal" in page_html
            and "Community Settings" in page_html
        ), f"legacy_rules={legacy_comm.get('rules')}, page_status={r_page.status_code}")

    finally:
        cleanup_all()
        app_module.app.config["POST_UPLOAD_DIR"] = orig_post_dir
        app_module.app.config["COMMUNITY_UPLOAD_DIR"] = orig_comm_dir
        shutil.rmtree(temp_post_dir, ignore_errors=True)
        shutil.rmtree(temp_comm_dir, ignore_errors=True)

    passed_count = sum(1 for r in test_results if r[2])
    total_count = len(test_results)
    print(f"\n[{mode_label}] Total passed: {passed_count}/{total_count}")
    return passed_count == total_count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Test Community Management & Moderation System")
    parser.add_argument("--mock-db", action="store_true", help="Run using in-memory mock MongoDB")
    args = parser.parse_args()
    ok = run_tests(use_mock_db=args.mock_db)
    sys.exit(0 if ok else 1)
