import io
import sys
import jwt
from datetime import datetime, timedelta, timezone
from bson import ObjectId
from pymongo.errors import DuplicateKeyError

from app import app
from database import db, calculate_poll_percentages

GREEN = "\033[92m"
RED = "\033[91m"
RESET = "\033[0m"

VALID_PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)

test_results = []


def record(num, name, passed, details=""):
    status = "PASS" if passed else "FAIL"
    color = GREEN if passed else RED
    print(f"[{color}{status}{RESET}] {num:02d}. {name}: {details}")
    test_results.append((num, name, passed, details))


def make_token(username):
    return jwt.encode(
        {"id": username, "token_version": 1, "exp": datetime.now(timezone.utc) + timedelta(hours=2)},
        app.config["SECRET_KEY"],
        algorithm="HS256",
    )


def run_tests():
    client = app.test_client()
    u_alice = "test_poll_alice"
    u_bob = "test_poll_bob"
    u_charlie = "test_poll_charlie"
    u_dave = "test_poll_dave"
    u_private = "test_poll_private"
    u_blocked = "test_poll_blocked"
    all_users = [u_alice, u_bob, u_charlie, u_dave, u_private, u_blocked]

    def cleanup():
        created_posts = [str(p["_id"]) for p in db.posts.find({"username": {"$in": all_users}}, {"_id": 1})]
        if created_posts:
            db.poll_votes.delete_many({"poll_post_id": {"$in": created_posts}})
            db.comments.delete_many({"post_id": {"$in": created_posts}})
            db.likes.delete_many({"post_id": {"$in": created_posts}})
            db.bookmarks.delete_many({"post_id": {"$in": created_posts}})
            db.post_impressions.delete_many({"post_id": {"$in": created_posts}})
            db.posts.delete_many({"original_post_id": {"$in": created_posts}})
            db.notifications.delete_many({"post_id": {"$in": created_posts}})
        db.poll_votes.delete_many({"user_id": {"$in": all_users}})
        db.posts.delete_many({"username": {"$in": all_users}})
        db.users.delete_many({"username": {"$in": all_users}})
        db.follows.delete_many({"$or": [{"follower": {"$in": all_users}}, {"following": {"$in": all_users}}]})
        db.blocks.delete_many({"$or": [{"blocker": {"$in": all_users}}, {"blocked": {"$in": all_users}}]})
        db.notifications.delete_many({"$or": [{"recipient": {"$in": all_users}}, {"actor": {"$in": all_users}}]})
        db.comment_reactions.delete_many({"username": {"$in": all_users}})
        db.daily_analytics.delete_many({"user_id": {"$in": all_users}})

    cleanup()

    try:
        db.users.insert_many([
            {"username": u_alice, "password": "pw", "profile_name": "Alice Poll", "profile_pic_real": "profile_pics/profile_placeholder.png", "token_version": 1},
            {"username": u_bob, "password": "pw", "profile_name": "Bob Voter", "profile_pic_real": "profile_pics/profile_placeholder.png", "token_version": 1},
            {"username": u_charlie, "password": "pw", "profile_name": "Charlie Voter", "profile_pic_real": "profile_pics/profile_placeholder.png", "token_version": 1},
            {"username": u_dave, "password": "pw", "profile_name": "Dave Voter", "profile_pic_real": "profile_pics/profile_placeholder.png", "token_version": 1},
            {"username": u_private, "password": "pw", "profile_name": "Private Poll Owner", "profile_pic_real": "profile_pics/profile_placeholder.png", "is_private": True, "token_version": 1},
            {"username": u_blocked, "password": "pw", "profile_name": "Blocked Voter", "profile_pic_real": "profile_pics/profile_placeholder.png", "token_version": 1},
        ])
        db.follows.insert_one({"follower": u_bob, "following": u_alice, "created_at": datetime.now(timezone.utc).isoformat()})
        db.blocks.insert_one({"blocker": u_alice, "blocked": u_blocked, "created_at": datetime.now(timezone.utc).isoformat()})

        t_alice = make_token(u_alice)
        t_bob = make_token(u_bob)
        t_charlie = make_token(u_charlie)
        t_dave = make_token(u_dave)
        t_private = make_token(u_private)
        t_blocked = make_token(u_blocked)

        n = 1

        # ---------------------------------------------------------
        # 1. Poll Creation & Validation
        # ---------------------------------------------------------
        client.delete_cookie("mytoken")
        res = client.post("/api/polls", json={"question": "Unauth?", "options": ["A", "B"]})
        record(n, "Unauthorized poll creation rejected with 401", res.status_code == 401, f"Status: {res.status_code}")
        n += 1

        client.set_cookie("mytoken", t_alice)
        res = client.post("/api/polls", json={"question": "   ", "options": ["A", "B"]})
        record(n, "Empty poll question rejected with 400", res.status_code == 400, (res.get_json() or {}).get("msg", ""))
        n += 1

        res = client.post("/api/polls", json={"question": "Q" * 501, "options": ["A", "B"]})
        record(n, "Overlength poll question (>500) rejected with 400", res.status_code == 400, (res.get_json() or {}).get("msg", ""))
        n += 1

        res = client.post("/api/polls", json={"question": "Only 1 option?", "options": ["Only One"]})
        record(n, "Fewer than 2 options rejected with 400", res.status_code == 400, (res.get_json() or {}).get("msg", ""))
        n += 1

        res = client.post("/api/polls", json={"question": "Too many options?", "options": ["1", "2", "3", "4", "5", "6", "7"]})
        record(n, "More than 6 options rejected with 400", res.status_code == 400, (res.get_json() or {}).get("msg", ""))
        n += 1

        res = client.post("/api/polls", json={"question": "Empty option?", "options": ["Valid", "   "]})
        record(n, "Empty option text rejected with 400", res.status_code == 400, (res.get_json() or {}).get("msg", ""))
        n += 1

        res = client.post("/api/polls", json={"question": "Duplicate?", "options": ["Python", "  python  "]})
        record(n, "Normalized duplicate options rejected with 400", res.status_code == 400, (res.get_json() or {}).get("msg", ""))
        n += 1

        res = client.post("/api/polls", json={"question": "Bad duration?", "options": ["A", "B"], "duration": "999d"})
        record(n, "Invalid poll duration rejected with 400", res.status_code == 400, (res.get_json() or {}).get("msg", ""))
        n += 1

        # Create primary poll with 3 options
        res = client.post("/api/polls", json={
            "question": "Bahasa favorit kamu untuk backend? #coding",
            "options": ["Python", "Go", "Rust"],
            "duration": "24h",
            "total_votes": 9999,  # Forged field must be ignored
        })
        data = res.get_json() or {}
        poll_id = data.get("post_id")
        poll_obj = (data.get("post") or {}).get("poll") or {}
        passed = (
            res.status_code == 201
            and bool(poll_id)
            and poll_obj.get("total_votes") == 0
            and len(poll_obj.get("options", [])) == 3
            and all(o.get("percentage") == 0.0 for o in poll_obj.get("options", []))
            and poll_obj.get("status") == "open"
        )
        record(n, "Authenticated user creates 3-option poll with 0 initial votes", passed, f"post_id={poll_id}")
        n += 1

        # Create poll via /posting with optional image + 6 options
        res_img = client.post("/posting", data={
            "post_type": "poll",
            "comment_give": "Poll dengan gambar opsional",
            "poll_options": '["A","B","C","D","E","F"]',
            "duration": "7d",
            "images": (io.BytesIO(VALID_PNG_BYTES), "poll.png"),
        }, content_type="multipart/form-data")
        img_data = res_img.get_json() or {}
        poll_img_id = img_data.get("post_id")
        record(
            n,
            "Create 6-option poll with optional image via /posting",
            res_img.status_code == 201 and bool(poll_img_id) and len(img_data.get("images", [])) == 1,
            f"post_id={poll_img_id}",
        )
        n += 1

        # Clean up uploaded test image file after verification at end via delete endpoint
        # ---------------------------------------------------------
        # 2. Voting, Changes, Removal & Deduplication
        # ---------------------------------------------------------
        # 2.1 Poll owner cannot vote in own poll
        client.set_cookie("mytoken", t_alice)
        res = client.post(f"/api/polls/{poll_id}/vote", json={"option_id": "opt_1"})
        record(n, "Poll owner rejected from voting on own poll (403)", res.status_code == 403, (res.get_json() or {}).get("msg", ""))
        n += 1

        # 2.2 Blocked user cannot vote or view results
        client.set_cookie("mytoken", t_blocked)
        r_blk_vote = client.post(f"/api/polls/{poll_id}/vote", json={"option_id": "opt_1"})
        r_blk_res = client.get(f"/api/polls/{poll_id}/results")
        record(n, "Blocked user denied voting and viewing results (403)", r_blk_vote.status_code == 403 and r_blk_res.status_code == 403, f"vote={r_blk_vote.status_code}, res={r_blk_res.status_code}")
        n += 1

        # 2.3 Bob votes for opt_1 (with spoofed user_id in body ignored!)
        client.set_cookie("mytoken", t_bob)
        res = client.post(f"/api/polls/{poll_id}/vote", json={"option_id": "opt_1", "user_id": u_charlie, "votes": 100})
        vdata = res.get_json() or {}
        vpoll = vdata.get("poll") or {}
        bob_vote_doc = db.poll_votes.find_one({"poll_post_id": poll_id, "user_id": u_bob})
        charlie_vote_doc = db.poll_votes.find_one({"poll_post_id": poll_id, "user_id": u_charlie})
        passed = (
            res.status_code == 200
            and vdata.get("action") == "voted"
            and vpoll.get("user_vote") == "opt_1"
            and vpoll.get("total_votes") == 1
            and bob_vote_doc is not None
            and charlie_vote_doc is None
        )
        record(n, "Bob votes first time & IDOR user_id spoofing ignored", passed, f"action={vdata.get('action')}, total={vpoll.get('total_votes')}")
        n += 1

        # 2.4 Duplicate vote request for same option does not increase total_votes
        res_dup = client.post(f"/api/polls/{poll_id}/vote", json={"option_id": "opt_1"})
        ddata = res_dup.get_json() or {}
        record(
            n,
            "Duplicate vote request for same option keeps vote count unchanged (1)",
            res_dup.status_code == 200 and ddata.get("action") == "unchanged" and (ddata.get("poll") or {}).get("total_votes") == 1,
            f"action={ddata.get('action')}, total={(ddata.get('poll') or {}).get('total_votes')}",
        )
        n += 1

        # 2.5 MongoDB unique compound index rejects direct duplicate voter insertion
        dup_raised = False
        try:
            db.poll_votes.insert_one({"poll_post_id": poll_id, "user_id": u_bob, "option_id": "opt_2"})
        except DuplicateKeyError:
            dup_raised = True
        record(n, "MongoDB unique compound index (poll_post_id, user_id) enforces 1 vote/user", dup_raised, f"DuplicateKeyError={dup_raised}")
        n += 1

        # 2.6 Bob changes vote to opt_2 -> opt_1=0, opt_2=1, total=1
        res_chg = client.post(f"/api/polls/{poll_id}/vote", json={"option_id": "opt_2"})
        cdata = res_chg.get_json() or {}
        cpoll = cdata.get("poll") or {}
        opts_map = {o["id"]: o for o in cpoll.get("options", [])}
        passed = (
            res_chg.status_code == 200
            and cdata.get("action") == "changed"
            and cpoll.get("user_vote") == "opt_2"
            and cpoll.get("total_votes") == 1
            and opts_map["opt_1"]["votes"] == 0
            and opts_map["opt_2"]["votes"] == 1
            and opts_map["opt_2"]["percentage"] == 100.0
        )
        record(n, "Bob changes vote atomically from opt_1 to opt_2", passed, f"opt_1={opts_map['opt_1']['votes']}, opt_2={opts_map['opt_2']['votes']}")
        n += 1

        # 2.7 Vote notification deduplicated after vote change
        vote_notifs = list(db.notifications.find({"recipient": u_alice, "actor": u_bob, "type": "poll_vote", "post_id": poll_id}))
        record(n, "Vote notification created once and deduplicated across vote change", len(vote_notifs) == 1, f"count={len(vote_notifs)}")
        n += 1

        # 2.8 Invalid option_id rejected 400
        res_inv = client.post(f"/api/polls/{poll_id}/vote", json={"option_id": "opt_999"})
        record(n, "Invalid option_id rejected with 400", res_inv.status_code == 400, (res_inv.get_json() or {}).get("msg", ""))
        n += 1

        # 2.9 Remove vote via DELETE /api/polls/<id>/vote
        res_del = client.delete(f"/api/polls/{poll_id}/vote")
        del_data = res_del.get_json() or {}
        del_poll = del_data.get("poll") or {}
        record(
            n,
            "User removes vote via DELETE /api/polls/<id>/vote",
            res_del.status_code == 200 and del_data.get("removed") is True and del_poll.get("total_votes") == 0 and del_poll.get("user_vote") is None,
            f"total_votes={del_poll.get('total_votes')}",
        )
        n += 1

        # 2.10 Rounding consistency across 3 equal votes (1/3 each -> sum == 100.0 <= 100)
        client.set_cookie("mytoken", t_bob)
        client.post(f"/api/polls/{poll_id}/vote", json={"option_id": "opt_1"})
        client.set_cookie("mytoken", t_charlie)
        client.post(f"/api/polls/{poll_id}/vote", json={"option_id": "opt_2"})
        client.set_cookie("mytoken", t_dave)
        client.post(f"/api/polls/{poll_id}/vote", json={"option_id": "opt_3"})

        res_results = client.get(f"/api/polls/{poll_id}/results")
        rdata = (res_results.get_json() or {}).get("poll") or {}
        pcts = [o["percentage"] for o in rdata.get("options", [])]
        pct_sum = round(sum(pcts), 1)
        voters_leaked = any("voters" in o for o in rdata.get("options", [])) or ("voters" in rdata)
        record(
            n,
            "Results aggregate 3 votes with sum<=100% and no leaked voter identities",
            res_results.status_code == 200 and rdata.get("total_votes") == 3 and pct_sum <= 100.0 and not voters_leaked and calculate_poll_percentages([1, 1, 1, 1, 1, 1]) == [16.7, 16.7, 16.7, 16.7, 16.6, 16.6],
            f"pcts={pcts}, sum={pct_sum}, voters_leaked={voters_leaked}",
        )
        n += 1

        # ---------------------------------------------------------
        # 3. Private Account, Non-Poll, Deleted Post & Expiration
        # ---------------------------------------------------------
        # 3.1 Private user creates poll -> Charlie (non-follower) gets 403
        client.set_cookie("mytoken", t_private)
        r_priv = client.post("/api/polls", json={"question": "Private Poll?", "options": ["Ya", "Tidak"]})
        priv_pid = (r_priv.get_json() or {}).get("post_id")
        client.set_cookie("mytoken", t_charlie)
        r_priv_vote = client.post(f"/api/polls/{priv_pid}/vote", json={"option_id": "opt_1"})
        r_priv_res = client.get(f"/api/polls/{priv_pid}/results")
        record(n, "Private account poll denies non-follower vote and results (403)", r_priv_vote.status_code == 403 and r_priv_res.status_code == 403, f"vote={r_priv_vote.status_code}, res={r_priv_res.status_code}")
        n += 1

        # 3.2 Voting on non-poll post rejected 400
        normal_post_id = str(db.posts.insert_one({
            "username": u_alice,
            "profile_name": "Alice Poll",
            "profile_pic_real": "profile_pics/profile_placeholder.png",
            "comment": "Regular non-poll post",
            "date": datetime.now(timezone.utc).isoformat(),
        }).inserted_id)
        client.set_cookie("mytoken", t_bob)
        r_nonpoll = client.post(f"/api/polls/{normal_post_id}/vote", json={"option_id": "opt_1"})
        record(n, "Voting on non-poll post rejected with 400", r_nonpoll.status_code == 400, (r_nonpoll.get_json() or {}).get("msg", ""))
        n += 1

        # 3.3 Reactions, Comments, Replies, Comment Reactions, Bookmarks, Reposts & Quotes on Poll Post
        r_like = client.post("/update_like", data={"post_id_give": poll_id, "type_give": "heart", "action_give": "like"})
        r_cmt = client.post("/create_comment", data={"post_id_give": poll_id, "content_give": "Komentar pada polling!"})
        cmt_id = ((r_cmt.get_json() or {}).get("comment") or {}).get("_id")
        r_reply = client.post("/create_comment", data={"post_id_give": poll_id, "content_give": "Balasan komentar poll!", "parent_comment_id_give": cmt_id or ""}) if cmt_id else None
        r_creact = client.post(f"/api/comments/{cmt_id}/reactions", json={"reaction_type": "like"}) if cmt_id else None
        r_bm = client.post(f"/api/posts/{poll_id}/bookmark")
        r_rep = client.post(f"/api/posts/{poll_id}/repost")
        r_quote = client.post(f"/api/posts/{poll_id}/quote", json={"comment": "Quote poll menarik!"})
        integ_ok = (
            r_like.status_code == 200
            and r_cmt.status_code == 201
            and (r_reply is not None and r_reply.status_code == 201)
            and (r_creact is not None and r_creact.status_code == 200)
            and r_bm.status_code in (200, 201)
            and r_rep.status_code in (200, 201)
            and r_quote.status_code == 201
        )
        record(n, "Reactions, comments, replies, comment reactions, bookmarks, reposts & quotes work on poll", integ_ok, f"statuses={[r_like.status_code, r_cmt.status_code, r_reply.status_code if r_reply else None, r_creact.status_code if r_creact else None, r_bm.status_code, r_rep.status_code, r_quote.status_code]}")
        n += 1

        # 3.4 Feed, Profile, Explore & Post Detail integration
        r_feed = client.get("/get_posts?tab=following")
        r_prof = client.get(f"/get_posts?username_give={u_alice}")
        r_exp = client.get("/get_posts?tab=explore")
        r_det = client.get(f"/api/posts/{poll_id}")
        r_det_html = client.get(f"/post/{poll_id}")
        feed_ids = [p["_id"] for p in (r_feed.get_json() or {}).get("posts", [])]
        prof_ids = [p["_id"] for p in (r_prof.get_json() or {}).get("posts", [])]
        exp_ids = [p["_id"] for p in (r_exp.get_json() or {}).get("posts", [])]
        det_post = (r_det.get_json() or {}).get("post") or {}
        record(
            n,
            "Poll renders in timeline, profile, explore & post detail (JSON + HTML)",
            poll_id in feed_ids and poll_id in prof_ids and poll_id in exp_ids and det_post.get("post_type") == "poll" and det_post.get("poll", {}).get("user_vote") == "opt_1" and r_det_html.status_code == 200,
            f"in_feed={poll_id in feed_ids}, in_prof={poll_id in prof_ids}, in_exp={poll_id in exp_ids}, html={r_det_html.status_code}",
        )
        n += 1

        # 3.5 Analytics integration (poll_analytics without counting votes as likes)
        client.set_cookie("mytoken", t_bob)
        client.post("/api/analytics/impressions", json={"post_ids": [poll_id]})
        client.set_cookie("mytoken", t_charlie)
        client.post("/api/analytics/impressions", json={"post_ids": [poll_id]})
        client.set_cookie("mytoken", t_dave)
        client.post("/api/analytics/impressions", json={"post_ids": [poll_id]})

        client.set_cookie("mytoken", t_alice)
        r_anl = client.get(f"/api/analytics/posts/{poll_id}?range=30d")
        adata = r_anl.get_json() or {}
        pa = adata.get("poll_analytics") or {}
        life = adata.get("lifetime") or {}
        series_votes = sum(pt.get("poll_votes", 0) for pt in adata.get("performance_series", []))
        passed_anl = (
            r_anl.status_code == 200
            and pa.get("total_votes") == 3
            and pa.get("period_votes") == 3
            and pa.get("participation_rate") == 100.0
            and life.get("likes") == 1  # Only Bob's heart reaction, NOT poll votes!
            and life.get("poll_votes") == 3
            and series_votes == 3
        )
        record(n, "Post analytics exposes poll_analytics, daily series & keeps reactions separate", passed_anl, f"total_votes={pa.get('total_votes')}, part={pa.get('participation_rate')}%, likes={life.get('likes')}, series_votes={series_votes}")
        n += 1

        # 3.6 Poll Expiration enforcement
        past_iso = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        db.posts.update_one({"_id": ObjectId(poll_id)}, {"$set": {"poll.ends_at": past_iso}})

        client.set_cookie("mytoken", t_bob)
        r_exp_chg = client.post(f"/api/polls/{poll_id}/vote", json={"option_id": "opt_2"})
        r_exp_del = client.delete(f"/api/polls/{poll_id}/vote")
        r_exp_res = client.get(f"/api/polls/{poll_id}/results")
        exp_poll = (r_exp_res.get_json() or {}).get("poll") or {}
        closed_notifs = list(db.notifications.find({"recipient": u_alice, "type": "poll_closed", "post_id": poll_id}))
        record(
            n,
            "Expired poll closes server-side, blocks vote/change/unvote, and notifies owner once",
            r_exp_chg.status_code == 400 and r_exp_del.status_code == 400 and exp_poll.get("is_closed") is True and len(closed_notifs) == 1,
            f"chg={r_exp_chg.status_code}, del={r_exp_del.status_code}, is_closed={exp_poll.get('is_closed')}, closed_notifs={len(closed_notifs)}",
        )
        n += 1

        # 3.7 Delete poll post cascades cleanup of poll_votes and notifications
        client.set_cookie("mytoken", t_alice)
        r_del_post = client.post(f"/api/posts/{poll_id}/delete")
        r_del_img = client.post(f"/api/posts/{poll_img_id}/delete")
        remaining_votes = db.poll_votes.count_documents({"poll_post_id": poll_id})
        r_vote_deleted = client.post(f"/api/polls/{poll_id}/vote", json={"option_id": "opt_1"})
        record(
            n,
            "Deleting poll post cascades cleanup of votes and returns 404 on subsequent vote",
            r_del_post.status_code == 200 and r_del_img.status_code == 200 and remaining_votes == 0 and r_vote_deleted.status_code == 404,
            f"remaining_votes={remaining_votes}, after_del_status={r_vote_deleted.status_code}",
        )
        n += 1

    finally:
        cleanup()

    passed_cnt = sum(1 for item in test_results if item[2])
    failed_cnt = len(test_results) - passed_cnt
    print("\n" + "=" * 54)
    print(f"POLLS & VOTING TOTAL: {len(test_results)} | PASSED: {passed_cnt} | FAILED: {failed_cnt}")
    print("=" * 54)
    return failed_cnt == 0


if __name__ == "__main__":
    ok = run_tests()
    sys.exit(0 if ok else 1)
