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

    client = app_module.app.test_client()
    secret = app_module.app.config["SECRET_KEY"]
    test_results = []

    def record(num, name, passed, details=""):
        status = "PASS" if passed else "FAIL"
        color = GREEN if passed else RED
        print(f"[{color}{status}{RESET}] {num}. {name}: {details}")
        test_results.append((num, name, passed, details))

    u_author = "cr_post_author"
    u_commenter = "cr_commenter"
    u_reactor = "cr_reactor"
    u_blocked = "cr_blocked"
    u_private = "cr_private"
    all_users = [u_author, u_commenter, u_reactor, u_blocked, u_private]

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
        active_db.comment_reactions.delete_many({"username": {"$in": all_users}})
        active_db.blocks.delete_many({"$or": [{"blocker": {"$in": all_users}}, {"blocked": {"$in": all_users}}]})
        active_db.follows.delete_many({"$or": [{"follower": {"$in": all_users}}, {"following": {"$in": all_users}}]})
        active_db.notifications.delete_many({"$or": [{"recipient": {"$in": all_users}}, {"actor": {"$in": all_users}}]})

        active_db.users.insert_many([
            {"username": u_author, "password": "pw", "profile_name": "Post Author", "profile_pic_real": "profile_pics/profile_placeholder.png"},
            {"username": u_commenter, "password": "pw", "profile_name": "Commenter One", "profile_pic_real": "profile_pics/profile_placeholder.png"},
            {"username": u_reactor, "password": "pw", "profile_name": "Reactor Two", "profile_pic_real": "profile_pics/profile_placeholder.png"},
            {"username": u_blocked, "password": "pw", "profile_name": "Blocked User", "profile_pic_real": "profile_pics/profile_placeholder.png"},
            {"username": u_private, "password": "pw", "profile_name": "Private Author", "profile_pic_real": "profile_pics/profile_placeholder.png", "is_private": True},
        ])

        t_author = make_token(u_author)
        t_commenter = make_token(u_commenter)
        t_reactor = make_token(u_reactor)
        t_blocked = make_token(u_blocked)
        t_private = make_token(u_private)

        # Create public post and a private-author post
        pub_post_res = active_db.posts.insert_one({
            "username": u_author,
            "profile_name": "Post Author",
            "profile_pic_real": "profile_pics/profile_placeholder.png",
            "comment": "Postingan untuk uji reaksi komentar",
            "date": datetime.now(timezone.utc).isoformat(),
        })
        pub_post_id = str(pub_post_res.inserted_id)

        priv_post_res = active_db.posts.insert_one({
            "username": u_private,
            "profile_name": "Private Author",
            "profile_pic_real": "profile_pics/profile_placeholder.png",
            "comment": "Postingan privat",
            "date": datetime.now(timezone.utc).isoformat(),
        })
        priv_post_id = str(priv_post_res.inserted_id)

        # Comment on public post by u_commenter, and reply to it by u_author
        auth(t_commenter)
        c_res = client.post("/create_comment", data={"post_id_give": pub_post_id, "content_give": "Komentar utama!"})
        comment_id = ((c_res.get_json() or {}).get("comment") or {}).get("_id")

        auth(t_author)
        r_res = client.post("/create_comment", data={"post_id_give": pub_post_id, "content_give": "Balasan dari author!", "parent_comment_id_give": comment_id})
        reply_id = ((r_res.get_json() or {}).get("comment") or {}).get("_id")

        # Comment on private post by u_private
        priv_cmt_res = active_db.comments.insert_one({
            "post_id": priv_post_id,
            "parent_comment_id": None,
            "username": u_private,
            "profile_name": "Private Author",
            "profile_pic_real": "profile_pics/profile_placeholder.png",
            "content": "Komentar privat",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "is_deleted": False,
        })
        priv_comment_id = str(priv_cmt_res.inserted_id)

        print("=" * 68)
        print(f"RUNNING COMMENT REACTIONS TEST SUITE ({mode_label})")
        print("=" * 68)

        # 1. Authentication & Input Validation & IDOR
        clear_auth()
        r_unauth_post = client.post(f"/api/comments/{comment_id}/reactions", json={"reaction_type": "like"})
        r_unauth_del = client.delete(f"/api/comments/{comment_id}/reactions")
        r_unauth_get = client.get(f"/api/comments/{comment_id}/reactions")

        auth(t_reactor)
        r_bad_id = client.post("/api/comments/not_an_object_id/reactions", json={"reaction_type": "like"})
        r_not_found = client.post(f"/api/comments/{ObjectId()}/reactions", json={"reaction_type": "like"})
        r_bad_type = client.post(f"/api/comments/{comment_id}/reactions", json={"reaction_type": "fire"})
        r_spoof = client.post(f"/api/comments/{comment_id}/reactions", json={"reaction_type": "like", "username": u_author})
        record(
            "1.1",
            "Auth required, invalid ID/missing/invalid reaction type rejected, identity spoofing blocked (403)",
            r_unauth_post.status_code == 401
            and r_unauth_del.status_code == 401
            and r_unauth_get.status_code == 401
            and r_bad_id.status_code == 400
            and r_not_found.status_code == 404
            and r_bad_type.status_code == 400
            and r_spoof.status_code == 403,
            f"unauth={r_unauth_post.status_code}, bad_type={r_bad_type.status_code}, spoof={r_spoof.status_code}",
        )

        # 2. Add Reaction to Comment & Reply + All 6 Types + Notification Behavior
        auth(t_reactor)
        r_add_cmt = client.post(f"/api/comments/{comment_id}/reactions", json={"reaction_type": "love"})
        d_add_cmt = r_add_cmt.get_json() or {}

        r_add_rep = client.post(f"/api/comments/{reply_id}/reactions", json={"reaction_type": "haha"})
        d_add_rep = r_add_rep.get_json() or {}

        # Notification sent to u_commenter for comment reaction & u_author for reply reaction
        notif_cmt = active_db.notifications.find_one({
            "recipient": u_commenter,
            "actor": u_reactor,
            "type": "comment_reaction",
            "comment_id": comment_id,
        })
        notif_rep = active_db.notifications.find_one({
            "recipient": u_author,
            "actor": u_reactor,
            "type": "comment_reaction",
            "comment_id": reply_id,
        })
        record(
            "2.1",
            "Add reaction to comment and nested reply persists, returns metadata, and sends notification",
            r_add_cmt.status_code == 200
            and d_add_cmt.get("action") == "added"
            and d_add_cmt.get("target_type") == "comment"
            and d_add_cmt.get("my_reaction") == "love"
            and d_add_cmt.get("has_reacted") is True
            and d_add_cmt.get("reaction_count") == 1
            and r_add_rep.status_code == 200
            and d_add_rep.get("target_type") == "reply"
            and d_add_rep.get("my_reaction") == "haha"
            and bool(notif_cmt)
            and bool(notif_rep)
            and notif_cmt.get("post_id") == pub_post_id,
            f"cmt_rx={d_add_cmt.get('my_reaction')}, rep_rx={d_add_rep.get('my_reaction')}, notif_ok={bool(notif_cmt and notif_rep)}",
        )

        # 3. Change Reaction + Notification Deduplication + Single Reaction per User
        r_chg = client.post(f"/api/comments/{comment_id}/reactions", json={"reaction_type": "wow"})
        d_chg = r_chg.get_json() or {}
        rx_docs_count = active_db.comment_reactions.count_documents({"target_id": comment_id, "username": u_reactor})
        notif_unread_count = active_db.notifications.count_documents({
            "recipient": u_commenter,
            "actor": u_reactor,
            "type": "comment_reaction",
            "comment_id": comment_id,
            "is_read": False,
        })
        updated_notif = active_db.notifications.find_one({
            "recipient": u_commenter,
            "actor": u_reactor,
            "type": "comment_reaction",
            "comment_id": comment_id,
        })
        record(
            "3.1",
            "Changing reaction updates active reaction, preserves count=1 per user, and updates existing unread notification without spam",
            r_chg.status_code == 200
            and d_chg.get("action") == "updated"
            and d_chg.get("my_reaction") == "wow"
            and d_chg.get("reaction_count") == 1
            and d_chg.get("reaction_counts") == {"wow": 1}
            and rx_docs_count == 1
            and notif_unread_count == 1
            and updated_notif.get("action_type") == "wow",
            f"action={d_chg.get('action')}, counts={d_chg.get('reaction_counts')}, notif_cnt={notif_unread_count}",
        )

        # 4. Own-Comment Reaction Behavior (no self-notification!) + Multiple Users Breakdown + Users List
        auth(t_commenter)
        r_self_rx = client.post(f"/api/comments/{comment_id}/reactions", json={"reaction_type": "like"})
        self_notif = active_db.notifications.find_one({
            "recipient": u_commenter,
            "actor": u_commenter,
            "type": "comment_reaction",
            "comment_id": comment_id,
        })
        auth(t_author)
        client.post(f"/api/comments/{comment_id}/reactions", json={"reaction_type": "sad"})

        # Verify GET /api/comments/<id>/reactions and /reactions/users (all & filtered)
        r_get_rx = client.get(f"/api/comments/{comment_id}/reactions")
        d_get_rx = r_get_rx.get_json() or {}
        r_users_all = client.get(f"/api/comments/{comment_id}/reactions/users")
        d_users_all = r_users_all.get_json() or {}
        r_users_wow = client.get(f"/api/comments/{comment_id}/reactions/users?type=wow")
        d_users_wow = r_users_wow.get_json() or {}

        # Verify batch metadata integration in GET /get_comments
        auth(t_reactor)
        r_cmt_feed = client.get(f"/get_comments?post_id_give={pub_post_id}")
        cmt_items = (r_cmt_feed.get_json() or {}).get("comments") or []
        cmt_obj = next((c for c in cmt_items if c["_id"] == comment_id), {})
        rep_obj = next((c for c in cmt_items if c["_id"] == reply_id), {})

        record(
            "4.1",
            "Multiple users breakdown, user list filtering, no self-notification, and /get_comments batch enrichment",
            r_self_rx.status_code == 200
            and self_notif is None
            and d_get_rx.get("reaction_count") == 3
            and d_get_rx.get("reaction_counts") == {"wow": 1, "like": 1, "sad": 1}
            and len(d_users_all.get("users") or []) == 3
            and len(d_users_wow.get("users") or []) == 1
            and (d_users_wow.get("users") or [{}])[0].get("username") == u_reactor
            and cmt_obj.get("reaction_count") == 3
            and cmt_obj.get("my_reaction") == "wow"
            and cmt_obj.get("has_reacted") is True
            and rep_obj.get("reaction_count") == 1
            and rep_obj.get("my_reaction") == "haha",
            f"total={d_get_rx.get('reaction_count')}, wow_users={len(d_users_wow.get('users') or [])}, feed_my={cmt_obj.get('my_reaction')}",
        )

        # 5. Toggle Same Reaction to Remove + DELETE Endpoint + Notification Cleanup
        auth(t_reactor)
        r_toggle_off = client.post(f"/api/comments/{comment_id}/reactions", json={"reaction_type": "wow"})
        d_off = r_toggle_off.get_json() or {}
        notif_after_off = active_db.notifications.count_documents({
            "recipient": u_commenter,
            "actor": u_reactor,
            "type": "comment_reaction",
            "comment_id": comment_id,
            "is_read": False,
        })

        # Remove reply reaction via DELETE
        r_del_rep = client.delete(f"/api/comments/{reply_id}/reactions")
        d_del_rep = r_del_rep.get_json() or {}
        record(
            "5.1",
            "Toggling active reaction or DELETE removes reaction cleanly and cleans unread notification",
            r_toggle_off.status_code == 200
            and d_off.get("action") == "removed"
            and d_off.get("my_reaction") is None
            and d_off.get("has_reacted") is False
            and d_off.get("reaction_count") == 2
            and notif_after_off == 0
            and r_del_rep.status_code == 200
            and d_del_rep.get("reaction_count") == 0,
            f"off_cnt={d_off.get('reaction_count')}, unread_notif={notif_after_off}, del_rep={d_del_rep.get('reaction_count')}",
        )

        # 6. Block & Private Account Restrictions
        # Block: u_commenter blocks u_blocked -> u_blocked cannot react to u_commenter's comment
        active_db.blocks.insert_one({"blocker": u_commenter, "blocked": u_blocked})
        auth(t_blocked)
        r_blk_react = client.post(f"/api/comments/{comment_id}/reactions", json={"reaction_type": "angry"})
        # Private post/comment: u_reactor does NOT follow u_private -> blocked (403); once follows -> allowed (200)
        auth(t_reactor)
        r_priv_forbid = client.post(f"/api/comments/{priv_comment_id}/reactions", json={"reaction_type": "like"})
        active_db.follows.insert_one({"follower": u_reactor, "following": u_private})
        r_priv_ok = client.post(f"/api/comments/{priv_comment_id}/reactions", json={"reaction_type": "sad"})
        record(
            "6.1",
            "Block and private account restrictions enforced on comment reactions",
            r_blk_react.status_code == 403 and r_priv_forbid.status_code == 403 and r_priv_ok.status_code == 200,
            f"blk={r_blk_react.status_code}, priv_forbid={r_priv_forbid.status_code}, priv_ok={r_priv_ok.status_code}",
        )

        # 7. Deleted Comment Cleanup & Deleted Post Cascading Cleanup
        # Soft-delete comment_id -> cleans up its reactions and rejects new reactions (400)
        auth(t_commenter)
        r_soft_del = client.post("/delete_comment", data={"comment_id_give": comment_id})
        rx_left_after_del = active_db.comment_reactions.count_documents({"target_id": comment_id})
        auth(t_reactor)
        r_react_deleted = client.post(f"/api/comments/{comment_id}/reactions", json={"reaction_type": "like"})

        # Delete private post permanently -> cascades cleanup to priv_comment_id reactions
        auth(t_private)
        r_del_priv_post = client.post(f"/api/posts/{priv_post_id}/delete")
        priv_rx_left = active_db.comment_reactions.count_documents({"post_id": priv_post_id})
        record(
            "7.1",
            "Deleting comment or post cleans up associated comment_reactions and rejects reactions on deleted targets",
            r_soft_del.status_code == 200
            and rx_left_after_del == 0
            and r_react_deleted.status_code == 400
            and r_del_priv_post.status_code == 200
            and priv_rx_left == 0,
            f"cmt_rx_left={rx_left_after_del}, on_deleted={r_react_deleted.status_code}, post_rx_left={priv_rx_left}",
        )

        # 8. Frontend Picker, Modal & CSS Contract Verification
        base_dir = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(base_dir, "static", "myjs.js"), encoding="utf-8") as f:
            js_src = f.read()
        with open(os.path.join(base_dir, "static", "mystyle.css"), encoding="utf-8") as f:
            css_src = f.read()

        js_ok = all(
            tok in js_src
            for tok in [
                "COMMENT_REACTIONS",
                "react_to_comment",
                "toggle_comment_reaction_picker",
                "open_comment_reactions_modal",
                "_render_comment_reaction_control",
            ]
        )
        css_ok = all(
            tok in css_src
            for tok in [
                ".comment-reaction-picker",
                ".comment-reaction-option",
                ".comment-reaction-summary",
            ]
        )
        record(
            "8.1",
            "Frontend reaction picker, breakdown modal, and responsive CSS contracts verified",
            js_ok and css_ok,
            f"js_ok={js_ok}, css_ok={css_ok}",
        )

    finally:
        pass

    passed_count = sum(1 for _, _, p, _ in test_results if p)
    total_count = len(test_results)
    print("-" * 68)
    print(f"RESULT ({mode_label}): {passed_count}/{total_count} passed")
    print("=" * 68)
    return passed_count == total_count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Sweeter Comment Reactions tests")
    parser.add_argument("--mock-db", action="store_true", help="Use in-memory mock DB instead of MongoDB")
    args = parser.parse_args()
    success = run_tests(use_mock_db=args.mock_db)
    sys.exit(0 if success else 1)
