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

    u_alice = "dm_alice"
    u_bob = "dm_bob"
    u_charlie = "dm_charlie"
    u_private = "dm_private"
    u_suspended = "dm_suspended"
    u_deactivated = "dm_deactivated"
    all_users = [u_alice, u_bob, u_charlie, u_private, u_suspended, u_deactivated]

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
        active_db.follows.delete_many({"$or": [{"follower": {"$in": all_users}}, {"following": {"$in": all_users}}]})
        active_db.blocks.delete_many({"$or": [{"blocker": {"$in": all_users}}, {"blocked": {"$in": all_users}}]})
        active_db.mutes.delete_many({"$or": [{"muter": {"$in": all_users}}, {"muted": {"$in": all_users}}]})
        active_db.conversations.delete_many({"participants": {"$in": all_users}})
        active_db.messages.delete_many({"$or": [{"sender_id": {"$in": all_users}}, {"recipient_id": {"$in": all_users}}]})
        active_db.notifications.delete_many({"$or": [{"recipient": {"$in": all_users}}, {"actor": {"$in": all_users}}]})

        active_db.users.insert_many([
            {"username": u_alice, "password": "pw", "profile_name": "Alice", "profile_pic_real": "profile_pics/profile_placeholder.png"},
            {"username": u_bob, "password": "pw", "profile_name": "Bob", "profile_pic_real": "profile_pics/profile_placeholder.png"},
            {"username": u_charlie, "password": "pw", "profile_name": "Charlie", "profile_pic_real": "profile_pics/profile_placeholder.png"},
            {"username": u_private, "password": "pw", "profile_name": "Private User", "profile_pic_real": "profile_pics/profile_placeholder.png", "is_private": True},
            {"username": u_suspended, "password": "pw", "profile_name": "Suspended User", "profile_pic_real": "profile_pics/profile_placeholder.png", "status": "suspended"},
            {"username": u_deactivated, "password": "pw", "profile_name": "Deactivated User", "profile_pic_real": "profile_pics/profile_placeholder.png", "is_deactivated": True},
        ])

        t_alice = make_token(u_alice)
        t_bob = make_token(u_bob)
        t_charlie = make_token(u_charlie)
        t_private = make_token(u_private)
        t_suspended = make_token(u_suspended)
        t_deactivated = make_token(u_deactivated)

        print("=" * 68)
        print(f"RUNNING DIRECT MESSAGING (DM) TEST SUITE ({mode_label})")
        print("=" * 68)

        # 1. Authentication Enforcement
        clear_auth()
        r_unauth_page = client.get("/messages")
        r_unauth_api = client.get("/api/messages/conversations")
        r_unauth_create = client.post("/api/messages/conversations", json={"recipient": u_bob})
        record(
            "1.1",
            "Unauthenticated DM requests blocked cleanly",
            r_unauth_page.status_code == 302 and r_unauth_api.status_code == 401 and r_unauth_create.status_code == 401,
            f"page={r_unauth_page.status_code}, list={r_unauth_api.status_code}, create={r_unauth_create.status_code}",
        )

        # 2. Create & Retrieve Conversations + Duplicate Prevention
        auth(t_alice)
        r_self = client.post("/api/messages/conversations", json={"recipient": u_alice})
        r_missing = client.post("/api/messages/conversations", json={"recipient": "no_such_user_xyz"})
        r_create = client.post("/api/messages/conversations", json={"recipient": u_bob})
        conv_data = (r_create.get_json() or {}).get("conversation") or {}
        conv_id = conv_data.get("_id")

        # Opening same pair from Bob's side must return existing conversation instead of creating a duplicate
        auth(t_bob)
        r_open_existing = client.post("/api/messages/conversations", json={"recipient": u_alice})
        d_existing = r_open_existing.get_json() or {}
        conv_pair_count = active_db.conversations.count_documents({"participants": {"$all": [u_alice, u_bob]}}) if not use_mock_db else sum(
            1 for c in active_db.conversations.docs if set(c.get("participants") or []) == {u_alice, u_bob}
        )
        record(
            "2.1",
            "Create conversation, validate targets, and prevent duplicate 1-on-1 conversations",
            r_self.status_code == 400
            and r_missing.status_code == 404
            and r_create.status_code == 201
            and r_open_existing.status_code == 200
            and d_existing.get("created") is False
            and (d_existing.get("conversation") or {}).get("_id") == conv_id
            and conv_pair_count == 1,
            f"conv_id={conv_id}, existing_flag={d_existing.get('created')}, pair_count={conv_pair_count}",
        )

        # 3. Conversation Membership Authorization (IDOR)
        auth(t_charlie)
        r_idor_get = client.get(f"/api/messages/conversations/{conv_id}")
        r_idor_msgs = client.get(f"/api/messages/conversations/{conv_id}/messages")
        r_idor_send = client.post(f"/api/messages/conversations/{conv_id}/messages", json={"content": "Snoop"})
        r_idor_read = client.post(f"/api/messages/conversations/{conv_id}/read")
        record(
            "3.1",
            "Non-participant outsider blocked from reading, sending, or marking conversation read (403 IDOR)",
            all(r.status_code == 403 for r in (r_idor_get, r_idor_msgs, r_idor_send, r_idor_read)),
            f"statuses={[r.status_code for r in (r_idor_get, r_idor_msgs, r_idor_send, r_idor_read)]}",
        )

        # 4. Send, Chronological Retrieval, Reply, Edit, Copy/Snapshot, Delete-for-Self & Pagination
        auth(t_alice)
        r_empty_msg = client.post(f"/api/messages/conversations/{conv_id}/messages", json={"content": "   "})
        r_long_msg = client.post(f"/api/messages/conversations/{conv_id}/messages", json={"content": "a" * 2001})

        sent_ids = []
        for idx in range(1, 5):
            rs = client.post(
                f"/api/messages/conversations/{conv_id}/messages",
                json={"content": f"Pesan ke-{idx} dari Alice"},
            )
            sent_ids.append(((rs.get_json() or {}).get("message") or {}).get("_id"))

        # Reply to message #2
        r_reply = client.post(
            f"/api/messages/conversations/{conv_id}/messages",
            json={"content": "Ini balasan untuk pesan 2", "reply_to_id": sent_ids[1]},
        )
        reply_msg = (r_reply.get_json() or {}).get("message") or {}
        reply_id = reply_msg.get("_id")

        # Verify pagination: page 1 (latest 3) -> page 2 (older remaining 2) chronologically ordered
        r_p1 = client.get(f"/api/messages/conversations/{conv_id}/messages?limit=3")
        p1 = r_p1.get_json() or {}
        p1_msgs = p1.get("messages") or []
        r_p2 = client.get(f"/api/messages/conversations/{conv_id}/messages?limit=3&cursor={p1.get('next_cursor')}")
        p2 = r_p2.get_json() or {}
        p2_msgs = p2.get("messages") or []

        # Verify incremental polling via after_id
        r_after = client.get(f"/api/messages/conversations/{conv_id}/messages?after_id={sent_ids[2]}")
        after_ids = [m["_id"] for m in ((r_after.get_json() or {}).get("messages") or [])]

        record(
            "4.1",
            "Message validation, sending, reply snapshot, chronological cursor pagination & after_id polling",
            r_empty_msg.status_code == 400
            and r_long_msg.status_code == 400
            and r_reply.status_code == 201
            and (reply_msg.get("reply_to_snapshot") or {}).get("_id") == sent_ids[1]
            and len(p1_msgs) == 3
            and p1.get("has_more") is True
            and len(p2_msgs) == 2
            and p2_msgs[0]["_id"] == sent_ids[0]
            and p1_msgs[-1]["_id"] == reply_id
            and sent_ids[3] in after_ids and reply_id in after_ids,
            f"p1={len(p1_msgs)}, p2={len(p2_msgs)}, after={len(after_ids)}",
        )

        # 5. Read Receipts, Unread Counts & Notification Integration (Deduplication + Sync Read)
        auth(t_bob)
        r_bob_unread = client.get("/api/messages/unread_count")
        bob_unread = (r_bob_unread.get_json() or {}).get("unread_count")
        # Consecutive unread messages in same active chat should NOT create 5 separate notifications
        dm_notif_count = active_db.notifications.count_documents({
            "recipient": u_bob,
            "actor": u_alice,
            "type": "direct_message",
            "conversation_id": conv_id,
            "is_read": False,
        })

        r_mark_read = client.post(f"/api/messages/conversations/{conv_id}/read")
        r_bob_unread_after = client.get("/api/messages/unread_count")
        dm_notif_unread_after = active_db.notifications.count_documents({
            "recipient": u_bob,
            "type": "direct_message",
            "conversation_id": conv_id,
            "is_read": False,
        })

        # Alice sees Bob read receipt on reply_msg
        auth(t_alice)
        r_alice_msgs = client.get(f"/api/messages/conversations/{conv_id}/messages?limit=5")
        alice_reply = next((m for m in ((r_alice_msgs.get_json() or {}).get("messages") or []) if m["_id"] == reply_id), {})
        record(
            "5.1",
            "Unread counts, DM notification anti-spam deduplication, read receipts & notification sync",
            bob_unread == 5
            and dm_notif_count == 1
            and r_mark_read.status_code == 200
            and (r_bob_unread_after.get_json() or {}).get("unread_count") == 0
            and dm_notif_unread_after == 0
            and alice_reply.get("is_read") is True
            and bool(alice_reply.get("read_at")),
            f"unread_before={bob_unread}, notif_dedup={dm_notif_count}, read_flag={alice_reply.get('is_read')}",
        )

        # 6. Edit & Delete-for-Yourself Ownership & Window Checks
        # Bob cannot edit Alice's message; Charlie (non-participant) cannot delete
        auth(t_bob)
        r_bob_edit_forbid = client.put(f"/api/messages/{reply_id}", json={"content": "Tamper"})
        auth(t_charlie)
        r_charlie_del_forbid = client.delete(f"/api/messages/{reply_id}")

        # Alice edits reply_msg within window
        auth(t_alice)
        r_alice_edit = client.put(f"/api/messages/{reply_id}", json={"content": "Balasan diedit oleh Alice"})
        edited_msg = (r_alice_edit.get_json() or {}).get("message") or {}

        # Expired edit window blocked (simulate old message timestamp)
        old_ts = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        active_db.messages.update_one({"_id": ObjectId(sent_ids[0])}, {"$set": {"created_at": old_ts}})
        r_edit_expired = client.put(f"/api/messages/{sent_ids[0]}", json={"content": "Terlambat edit"})

        # Alice deletes sent_ids[0] for herself -> hidden for Alice, still visible for Bob!
        r_del_self = client.delete(f"/api/messages/{sent_ids[0]}")
        alice_after_del = [m["_id"] for m in ((client.get(f"/api/messages/conversations/{conv_id}/messages?limit=10").get_json() or {}).get("messages") or [])]
        auth(t_bob)
        bob_after_alice_del = [m["_id"] for m in ((client.get(f"/api/messages/conversations/{conv_id}/messages?limit=10").get_json() or {}).get("messages") or [])]

        record(
            "6.1",
            "Message edit ownership & window enforced; delete-for-self hides only for deleting user",
            r_bob_edit_forbid.status_code == 403
            and r_charlie_del_forbid.status_code == 403
            and r_alice_edit.status_code == 200
            and edited_msg.get("is_edited") is True
            and r_edit_expired.status_code == 400
            and r_del_self.status_code == 200
            and sent_ids[0] not in alice_after_del
            and sent_ids[0] in bob_after_alice_del,
            f"forbid_edit={r_bob_edit_forbid.status_code}, expired={r_edit_expired.status_code}, hidden_alice={sent_ids[0] not in alice_after_del}, visible_bob={sent_ids[0] in bob_after_alice_del}",
        )

        # 7. Safety & Privacy Integrations (Block, Mute, Private Account, Deactivated/Suspended)
        # 7a. Block: Bob blocks Alice -> neither can start new or send in existing conv
        active_db.blocks.insert_one({"blocker": u_bob, "blocked": u_alice})
        auth(t_alice)
        r_send_when_blocked = client.post(f"/api/messages/conversations/{conv_id}/messages", json={"content": "Blocked?"})
        # Also test blocked new conversation attempt between Charlie & Alice
        active_db.blocks.insert_one({"blocker": u_alice, "blocked": u_charlie})
        r_new_blocked = client.post("/api/messages/conversations", json={"recipient": u_charlie})
        active_db.blocks.delete_many({"$or": [{"blocker": u_bob, "blocked": u_alice}, {"blocker": u_alice, "blocked": u_charlie}]})

        # 7b. Mute: Bob mutes Alice -> Alice CAN still send message, but notification is suppressed
        active_db.mutes.insert_one({"muter": u_bob, "muted": u_alice})
        auth(t_alice)
        r_send_muted = client.post(f"/api/messages/conversations/{conv_id}/messages", json={"content": "Muted check"})
        muted_notif_count = active_db.notifications.count_documents({
            "recipient": u_bob,
            "type": "direct_message",
            "conversation_id": conv_id,
            "is_read": False,
        })
        active_db.mutes.delete_many({"muter": u_bob, "muted": u_alice})

        # 7c. Private account: Charlie cannot message u_private without follow; once connected CAN message
        auth(t_charlie)
        r_priv_forbid = client.post("/api/messages/conversations", json={"recipient": u_private})
        active_db.follows.insert_one({"follower": u_charlie, "following": u_private})
        r_priv_ok = client.post("/api/messages/conversations", json={"recipient": u_private})

        # 7d. Deactivated & Suspended users cannot send or start DMs, and active users cannot DM them
        auth(t_suspended)
        r_susp_send = client.post("/api/messages/conversations", json={"recipient": u_alice})
        auth(t_deactivated)
        r_deact_send = client.post("/api/messages/conversations", json={"recipient": u_alice})
        auth(t_alice)
        r_to_susp = client.post("/api/messages/conversations", json={"recipient": u_suspended})
        r_to_deact = client.post("/api/messages/conversations", json={"recipient": u_deactivated})

        record(
            "7.1",
            "Block, Mute (no block, silent notif), Private account & Deactivated/Suspended rules enforced",
            r_send_when_blocked.status_code == 403
            and r_new_blocked.status_code == 403
            and r_send_muted.status_code == 201
            and muted_notif_count == 0
            and r_priv_forbid.status_code == 403
            and r_priv_ok.status_code == 201
            and r_susp_send.status_code in (401, 403)
            and r_deact_send.status_code in (401, 403)
            and r_to_susp.status_code == 403
            and r_to_deact.status_code == 403,
            f"blk={r_send_when_blocked.status_code}, mute={r_send_muted.status_code}, priv={r_priv_forbid.status_code}->{r_priv_ok.status_code}, susp={r_susp_send.status_code}, deact={r_deact_send.status_code}",
        )

        # 8. Conversation Sorting & Inbox HTML Render + Frontend Contract Checks
        # Create newer conversation between Charlie and Bob so Charlie->Bob sorts above Charlie->Private
        auth(t_charlie)
        r_cb = client.post("/api/messages/conversations", json={"recipient": u_bob})
        cb_id = ((r_cb.get_json() or {}).get("conversation") or {}).get("_id")
        client.post(f"/api/messages/conversations/{cb_id}/messages", json={"content": "Terbaru ke Bob"})
        r_list_charlie = client.get("/api/messages/conversations")
        charlie_convs = (r_list_charlie.get_json() or {}).get("conversations") or []
        r_inbox_html = client.get("/messages")

        base_dir = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(base_dir, "templates", "messages.html"), encoding="utf-8") as f:
            msg_html = f.read()
        with open(os.path.join(base_dir, "templates", "user_profile.html"), encoding="utf-8") as f:
            prof_html = f.read()
        with open(os.path.join(base_dir, "static", "myjs.js"), encoding="utf-8") as f:
            js_src = f.read()

        ui_ok = (
            'id="dm-list-pane"' in msg_html
            and 'id="dm-chat-pane"' in msg_html
            and 'id="dm-mobile-back-btn"' in msg_html
            and 'id="profile-message-btn"' in prof_html
            and all(fn in js_src for fn in ["init_dm_inbox_page", "submit_dm_message", "back_to_dm_inbox", "delete_dm_message_for_self", "start_edit_dm_message", "copy_dm_message"])
        )

        record(
            "8.1",
            "Conversations sorted by latest activity, /messages HTML 200 & Inbox UI contracts verified",
            len(charlie_convs) >= 2
            and charlie_convs[0]["_id"] == cb_id
            and r_inbox_html.status_code == 200
            and ui_ok,
            f"top_conv_match={len(charlie_convs) >= 2 and charlie_convs[0]['_id'] == cb_id}, page={r_inbox_html.status_code}, ui_ok={ui_ok}",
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
    parser = argparse.ArgumentParser(description="Run Sweeter Direct Messaging tests")
    parser.add_argument("--mock-db", action="store_true", help="Use in-memory mock DB instead of MongoDB")
    args = parser.parse_args()
    success = run_tests(use_mock_db=args.mock_db)
    sys.exit(0 if success else 1)
