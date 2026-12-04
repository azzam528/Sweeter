import io
import os
import sys
import json
import shutil
import tempfile
import threading
import argparse
from datetime import datetime, timedelta, timezone

import jwt
from bson import ObjectId

import app as app_module
import database as db_module
from test_rich_media_posts import _MockDB, _MockCollection, VALID_PNG_BYTES, VALID_JPEG_BYTES

GREEN = "\033[92m"
RED = "\033[91m"
RESET = "\033[0m"

test_results = []


def record(test_num, name, passed, details=""):
    status = "PASS" if passed else "FAIL"
    color = GREEN if passed else RED
    print(f"[{color}{status}{RESET}] {test_num}. {name}: {details}")
    test_results.append({
        "test_num": test_num,
        "name": name,
        "status": status,
        "details": details,
    })


def make_token(username, secret):
    payload = {
        "id": username,
        "exp": datetime.now(timezone.utc) + timedelta(hours=2),
    }
    return jwt.encode(payload, secret, algorithm="HS256")


def run_tests(use_mock_db=False):
    temp_upload_dir = tempfile.mkdtemp(prefix="sweeter_edit_hist_")
    orig_upload_dir = app_module.app.config["POST_UPLOAD_DIR"]
    orig_db_app = app_module.db
    orig_db_mod = db_module.db

    if use_mock_db:
        mock_db = _MockDB()
        if not hasattr(mock_db, "poll_votes"):
            mock_db.poll_votes = _MockCollection()
        app_module.db = mock_db
        db_module.db = mock_db
        db = mock_db
        print("Running Edit Post & Edit History tests with IN-MEMORY MOCK DB...")
    else:
        db = orig_db_app
        print("Running Edit Post & Edit History tests against LIVE MongoDB...")

    app_module.app.config["POST_UPLOAD_DIR"] = temp_upload_dir
    app = app_module.app
    secret = app.config["SECRET_KEY"]

    u_owner = "test_edit_owner"
    u_other = "test_edit_other"
    u_renamed = "test_edit_owner_new"
    all_users = [u_owner, u_other, u_renamed]

    def cleanup():
        db.users.delete_many({"username": {"$in": all_users}})
        db.posts.delete_many({"username": {"$in": all_users}})
        db.comments.delete_many({"username": {"$in": all_users}})
        db.likes.delete_many({"username": {"$in": all_users}})
        db.stars.delete_many({"username": {"$in": all_users}})
        db.thumbs.delete_many({"username": {"$in": all_users}})
        db.bookmarks.delete_many({"username": {"$in": all_users}})
        if hasattr(db, "poll_votes"):
            db.poll_votes.delete_many({"user_id": {"$in": all_users}})
        if hasattr(db, "post_edit_history"):
            db.post_edit_history.delete_many({"editor_username": {"$in": all_users}})

    try:
        cleanup()

        now_iso = datetime.now(timezone.utc).isoformat()
        db.users.insert_many([
            {
                "username": u_owner,
                "password": "pw",
                "profile_name": "Owner Editor",
                "profile_pic": "",
                "profile_pic_real": "profile_pics/profile_placeholder.png",
                "created_at": now_iso,
            },
            {
                "username": u_other,
                "password": "pw",
                "profile_name": "Other Viewer",
                "profile_pic": "",
                "profile_pic_real": "profile_pics/profile_placeholder.png",
                "created_at": now_iso,
            },
        ])

        t_owner = make_token(u_owner, secret)
        t_other = make_token(u_other, secret)

        # Create a legacy post doc (no is_edited / edited_at / edit_count / hashtags fields)
        legacy_oid = ObjectId()
        legacy_pid = str(legacy_oid)
        db.posts.insert_one({
            "_id": legacy_oid,
            "username": u_owner,
            "profile_name": "Owner Editor",
            "profile_pic_real": "profile_pics/profile_placeholder.png",
            "comment": "Legacy post #oldtag before edit history",
            "date": now_iso,
            "post_type": "original",
        })

        # Create a rich-media post + engagement that must be preserved after editing
        client = app.test_client()
        client.set_cookie("mytoken", t_owner)
        resp_create = client.post(
            "/posting",
            data={
                "comment_give": "Initial post #alpha",
                "date_give": now_iso,
                "images": (io.BytesIO(VALID_PNG_BYTES), "img1.png"),
            },
            content_type="multipart/form-data",
        )
        created_json = resp_create.get_json() or {}
        main_pid = str(created_json.get("post_id") or "")
        main_doc = db.posts.find_one({"_id": ObjectId(main_pid)}) if ObjectId.is_valid(main_pid) else None
        initial_fname = (main_doc.get("images") or [{}])[0].get("filename") if main_doc else None

        # Seed reactions, comments, bookmarks, reposts, and a poll vote for preservation checks
        db.likes.insert_one({"post_id": main_pid, "username": u_other, "type": "heart"})
        db.stars.insert_one({"post_id": main_pid, "username": u_other, "type": "stars"})
        db.thumbs.insert_one({"post_id": main_pid, "username": u_other, "type": "thumbs"})
        db.bookmarks.insert_one({"post_id": main_pid, "username": u_other, "created_at": now_iso})
        db.comments.insert_one({
            "post_id": main_pid,
            "username": u_other,
            "profile_name": "Other Viewer",
            "comment": "Keep my comment!",
            "created_at": now_iso,
            "parent_id": None,
        })
        repost_oid = ObjectId()
        db.posts.insert_one({
            "_id": repost_oid,
            "username": u_other,
            "profile_name": "Other Viewer",
            "comment": "",
            "date": now_iso,
            "post_type": "repost",
            "original_post_id": main_pid,
        })

        # Poll post with existing vote to ensure editing poll post preserves votes & poll options
        poll_oid = ObjectId()
        poll_pid = str(poll_oid)
        db.posts.insert_one({
            "_id": poll_oid,
            "username": u_owner,
            "profile_name": "Owner Editor",
            "profile_pic_real": "profile_pics/profile_placeholder.png",
            "comment": "Poll caption #poll",
            "hashtags": ["poll"],
            "date": now_iso,
            "post_type": "poll",
            "poll": {
                "question": "Fav color?",
                "options": [{"id": "opt1", "text": "Blue"}, {"id": "opt2", "text": "Red"}],
                "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            },
        })
        db.poll_votes.insert_one({"poll_post_id": poll_pid, "user_id": u_other, "option_id": "opt1", "created_at": now_iso})

        # 1. Legacy unedited post backward compatibility
        resp_leg = client.get(f"/api/posts/{legacy_pid}")
        leg_post = (resp_leg.get_json() or {}).get("post") or {}
        record(
            1,
            "Legacy unedited post returns is_edited=False, edited_at=None, edit_count=0",
            resp_leg.status_code == 200
            and leg_post.get("is_edited") is False
            and leg_post.get("edited_at") is None
            and leg_post.get("edit_count") == 0
            and "oldtag" in (leg_post.get("hashtags") or []),
            f"status={resp_leg.status_code}, is_edited={leg_post.get('is_edited')}, edited_at={leg_post.get('edited_at')}",
        )

        # 2. Auth, ownership, validation, repost & publishing guards
        client.delete_cookie("mytoken")
        r_401 = client.post(f"/api/posts/{main_pid}/edit", data={"comment_give": "unauth"})
        client.set_cookie("mytoken", t_other)
        r_403 = client.post(f"/api/posts/{main_pid}/edit", data={"comment_give": "hijack"})
        client.set_cookie("mytoken", t_owner)
        r_400_oid = client.post("/api/posts/invalid-id/edit", data={"comment_give": "bad"})
        r_404 = client.post(f"/api/posts/{ObjectId()}/edit", data={"comment_give": "missing"})
        r_400_over = client.post(f"/api/posts/{main_pid}/edit", data={"comment_give": "X" * 5001})

        # Pure repost cannot be edited
        client.set_cookie("mytoken", t_other)
        r_repost = client.post(f"/api/posts/{repost_oid}/edit", data={"comment_give": "repost edit"})

        # Post currently publishing returns 409
        pub_oid = ObjectId()
        db.posts.insert_one({
            "_id": pub_oid,
            "username": u_owner,
            "comment": "Publishing",
            "date": now_iso,
            "post_type": "original",
            "publication_status": "publishing",
        })
        client.set_cookie("mytoken", t_owner)
        r_pub = client.post(f"/api/posts/{pub_oid}/edit", data={"comment_give": "During publish"})
        db.posts.delete_one({"_id": pub_oid})

        record(
            2,
            "Auth, ownership, ObjectId, length, repost & publishing guards enforced",
            r_401.status_code == 401
            and r_403.status_code == 403
            and r_400_oid.status_code == 400
            and r_404.status_code == 404
            and r_400_over.status_code == 400
            and r_repost.status_code == 400
            and r_pub.status_code == 409,
            f"codes=({r_401.status_code},{r_403.status_code},{r_400_oid.status_code},{r_404.status_code},{r_400_over.status_code},{r_repost.status_code},{r_pub.status_code})",
        )

        # 3. No-op edit on unedited post does NOT set is_edited or record empty revision
        r_noop = client.post(f"/api/posts/{main_pid}/edit", data={"comment_give": "Initial post #alpha"})
        noop_json = r_noop.get_json() or {}
        noop_doc = db.posts.find_one({"_id": ObjectId(main_pid)})
        noop_hist_cnt = db.post_edit_history.count_documents({"post_id": main_pid})
        record(
            3,
            "Unchanged submission returns changed=False and creates 0 history revisions",
            r_noop.status_code == 200
            and noop_json.get("changed") is False
            and noop_json.get("is_edited") is False
            and not noop_doc.get("is_edited")
            and noop_hist_cnt == 0,
            f"changed={noop_json.get('changed')}, hist_cnt={noop_hist_cnt}",
        )

        # 4. Real edit updates comment/hashtags, sets is_edited & edited_at, preserves _id & engagement
        r_ed1 = client.put(
            f"/api/posts/{main_pid}/edit",
            json={"comment": "Edited post #beta #gamma"},
        )
        ed1_json = r_ed1.get_json() or {}
        r_poll_ed = client.post(f"/api/posts/{poll_pid}/edit", data={"comment_give": "Updated poll caption #newpoll"})
        r_poll_get = client.get(f"/api/posts/{poll_pid}")
        poll_enriched = (r_poll_get.get_json() or {}).get("post") or {}

        r_main_get = client.get(f"/api/posts/{main_pid}")
        main_enriched = (r_main_get.get_json() or {}).get("post") or {}

        rev1 = db.post_edit_history.find_one({"post_id": main_pid, "version": 1})
        record(
            4,
            "Edit updates text/hashtags, sets edited_at & edit_count=1, preserves _id & engagement/poll",
            r_ed1.status_code == 200
            and ed1_json.get("changed") is True
            and ed1_json.get("is_edited") is True
            and bool(ed1_json.get("edited_at"))
            and main_enriched.get("_id") == main_pid
            and main_enriched.get("hashtags") == ["beta", "gamma"]
            and main_enriched.get("count_heart") == 1
            and main_enriched.get("count_stars") == 1
            and main_enriched.get("count_thumbs") == 1
            and main_enriched.get("count_comments") == 1
            and main_enriched.get("count_repost") == 1
            and db.bookmarks.count_documents({"post_id": main_pid}) == 1
            and r_poll_ed.status_code == 200
            and poll_enriched.get("poll", {}).get("total_votes") == 1
            and rev1 is not None
            and rev1.get("previous_content") == "Initial post #alpha"
            and rev1.get("new_content") == "Edited post #beta #gamma",
            f"ed1_status={r_ed1.status_code}, poll_votes={poll_enriched.get('poll', {}).get('total_votes')}, rev1={rev1 is not None}",
        )

        # 5. No-op after already edited still does NOT create duplicate revision
        r_noop2 = client.post(f"/api/posts/{main_pid}/edit", data={"comment_give": "Edited post #beta #gamma"})
        noop2_hist_cnt = db.post_edit_history.count_documents({"post_id": main_pid})
        record(
            5,
            "Second identical submission after edit keeps history count at 1",
            r_noop2.status_code == 200 and (r_noop2.get_json() or {}).get("changed") is False and noop2_hist_cnt == 1,
            f"hist_cnt={noop2_hist_cnt}",
        )

        # 6. Media edit removes dropped file on disk, records media summary without deleted restore URLs
        r_ed2 = client.post(
            f"/api/posts/{main_pid}/edit",
            data={
                "comment_give": "Edited post #beta #gamma",
                "keep_images": json.dumps([]),
                "images": (io.BytesIO(VALID_JPEG_BYTES), "replacement.jpg"),
            },
            content_type="multipart/form-data",
        )
        ed2_json = r_ed2.get_json() or {}
        old_file_exists = bool(initial_fname and os.path.exists(os.path.join(temp_upload_dir, initial_fname)))
        new_fname = (ed2_json.get("images") or [{}])[0].get("filename")
        new_file_exists = bool(new_fname and os.path.isfile(os.path.join(temp_upload_dir, new_fname)))
        rev2 = db.post_edit_history.find_one({"post_id": main_pid, "version": 2})
        record(
            6,
            "Media edit deletes dropped file and records safe counts without restore links",
            r_ed2.status_code == 200
            and not old_file_exists
            and new_file_exists
            and rev2 is not None
            and rev2.get("removed_image_count") == 1
            and rev2.get("added_image_count") == 1
            and "previous_images" not in rev2,
            f"old_exists={old_file_exists}, new_exists={new_file_exists}, summary={rev2.get('change_summary') if rev2 else None}",
        )

        # 7. Edit History endpoint is strictly owner-only and ordered newest-first
        client.delete_cookie("mytoken")
        rh_401 = client.get(f"/api/posts/{main_pid}/history")
        client.set_cookie("mytoken", t_other)
        rh_403 = client.get(f"/api/posts/{main_pid}/history")
        client.set_cookie("mytoken", t_owner)
        rh_200 = client.get(f"/api/posts/{main_pid}/history")
        hist_data = rh_200.get_json() or {}
        hist_list = hist_data.get("history") or []
        versions_order = [h.get("version") for h in hist_list]
        record(
            7,
            "GET /api/posts/<id>/history is owner-only (401/403) and returns newest-first",
            rh_401.status_code == 401
            and rh_403.status_code == 403
            and rh_200.status_code == 200
            and versions_order == [2, 1],
            f"codes=({rh_401.status_code},{rh_403.status_code},{rh_200.status_code}), versions={versions_order}",
        )

        # 8. Cap revisions at MAX_EDIT_HISTORY_PER_POST (20) across >20 edits
        cap_oid = ObjectId()
        cap_pid = str(cap_oid)
        db.posts.insert_one({
            "_id": cap_oid,
            "username": u_owner,
            "profile_name": "Owner Editor",
            "comment": "v0",
            "hashtags": [],
            "images": [],
            "date": now_iso,
            "post_type": "original",
        })
        for i in range(1, 26):
            r_cap = client.post(f"/api/posts/{cap_pid}/edit", data={"comment_give": f"version text {i}"})
            assert r_cap.status_code == 200

        rh_cap = client.get(f"/api/posts/{cap_pid}/history")
        cap_json = rh_cap.get_json() or {}
        cap_versions = [h.get("version") for h in (cap_json.get("history") or [])]
        db_cap_count = db.post_edit_history.count_documents({"post_id": cap_pid})
        record(
            8,
            f"Revision history capped at {app_module.MAX_EDIT_HISTORY_PER_POST} newest revisions after 25 edits",
            cap_json.get("edit_count") == 25
            and len(cap_versions) == 20
            and db_cap_count == 20
            and cap_versions[0] == 25
            and cap_versions[-1] == 6,
            f"edit_count={cap_json.get('edit_count')}, kept={len(cap_versions)}, range=({cap_versions[0]}..{cap_versions[-1]})",
        )

        # 9. Concurrent edits produce monotonic unique version numbers without corruption
        conc_oid = ObjectId()
        conc_pid = str(conc_oid)
        db.posts.insert_one({
            "_id": conc_oid,
            "username": u_owner,
            "profile_name": "Owner Editor",
            "comment": "concurrent-init",
            "hashtags": [],
            "images": [],
            "date": now_iso,
            "post_type": "original",
        })
        thread_statuses = []

        def worker(idx):
            c_local = app.test_client()
            c_local.set_cookie("mytoken", t_owner)
            resp_w = c_local.post(f"/api/posts/{conc_pid}/edit", data={"comment_give": f"concurrent-{idx}"})
            thread_statuses.append(resp_w.status_code)

        threads = [threading.Thread(target=worker, args=(idx,)) for idx in range(6)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        conc_revs = list(db.post_edit_history.find({"post_id": conc_pid}))
        conc_versions = sorted(r.get("version") for r in conc_revs)
        record(
            9,
            "Concurrent edits maintain unique sequential version numbers",
            all(s == 200 for s in thread_statuses) and conc_versions == [1, 2, 3, 4, 5, 6],
            f"statuses={thread_statuses}, versions={conc_versions}",
        )

        # 10. Deleting post removes all associated edit history + removed media files
        r_del = client.post(f"/api/posts/{main_pid}/delete")
        remaining_hist = db.post_edit_history.count_documents({"post_id": main_pid})
        deleted_post = db.posts.find_one({"_id": ObjectId(main_pid)})
        record(
            10,
            "Deleting post cleans up all post_edit_history records and post media",
            r_del.status_code == 200 and remaining_hist == 0 and deleted_post is None and not os.path.exists(os.path.join(temp_upload_dir, new_fname)),
            f"del_status={r_del.status_code}, remaining_hist={remaining_hist}",
        )

        # 11. XSS payload in edit content stays verbatim in JSON/DB and JS/template escaping hooks exist
        xss_text = '<img src=x onerror="alert(1)"> & <script>evil()</script>'
        r_xss = client.post(f"/edit_post", data={"post_id_give": legacy_pid, "comment_give": xss_text})
        rh_xss = client.get(f"/api/posts/{legacy_pid}/history")
        xss_hist = (rh_xss.get_json() or {}).get("history") or []
        with open("static/myjs.js", "r", encoding="utf-8") as f:
            js_src = f.read()
        with open("templates/post_detail.html", "r", encoding="utf-8") as f:
            pd_html = f.read()
        has_ui_hooks = (
            "open_edit_history" in js_src
            and "build_edited_badge_html" in js_src
            and "format_edited_timestamp" in js_src
            and "escapeHtml(rev.previous_content" in js_src
            and "myjs.js" in pd_html
        )
        record(
            11,
            "XSS payloads stored safely without script execution & UI escaping/hooks verified",
            r_xss.status_code == 200
            and len(xss_hist) == 1
            and xss_hist[0].get("new_content") == xss_text
            and has_ui_hooks,
            f"xss_status={r_xss.status_code}, ui_hooks={has_ui_hooks}",
        )

        # 12. Username change updates editor_username in post_edit_history
        r_rename = client.post("/api/account/change_username", json={"new_username": u_renamed})
        new_tok = (r_rename.get_json() or {}).get("token")
        revs_renamed = db.post_edit_history.count_documents({"editor_username": u_renamed})
        revs_old = db.post_edit_history.count_documents({"editor_username": u_owner})
        record(
            12,
            "Username change migrates editor_username in post_edit_history",
            r_rename.status_code == 200 and bool(new_tok) and revs_renamed > 0 and revs_old == 0,
            f"rename_status={r_rename.status_code}, renamed_revs={revs_renamed}, old_revs={revs_old}",
        )
    finally:
        cleanup()
        app_module.app.config["POST_UPLOAD_DIR"] = orig_upload_dir
        app_module.db = orig_db_app
        db_module.db = orig_db_mod
        shutil.rmtree(temp_upload_dir, ignore_errors=True)

    passed_cnt = sum(1 for r in test_results if r["status"] == "PASS")
    failed_cnt = len(test_results) - passed_cnt
    print(f"\nSummary: {passed_cnt}/{len(test_results)} passed, {failed_cnt} failed.")
    return 0 if failed_cnt == 0 else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mock-db", action="store_true", help="Run with in-memory mock DB")
    args = parser.parse_args()
    sys.exit(run_tests(use_mock_db=args.mock_db))
