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

    u_alice = "test_bmc_alice"
    u_bob = "test_bmc_bob"
    u_private = "test_bmc_priv"
    all_users = [u_alice, u_bob, u_private]

    def cleanup():
        active_db.users.delete_many({"username": {"$in": all_users}})
        active_db.posts.delete_many({"username": {"$in": all_users}})
        active_db.bookmarks.delete_many({"username": {"$in": all_users}})
        if hasattr(active_db, "bookmark_collections"):
            active_db.bookmark_collections.delete_many({"owner_id": {"$in": all_users}})
        if hasattr(active_db, "bookmark_collection_items"):
            active_db.bookmark_collection_items.delete_many({"owner_id": {"$in": all_users}})
        active_db.follows.delete_many({"$or": [{"follower": {"$in": all_users}}, {"following": {"$in": all_users}}]})
        active_db.blocks.delete_many({"$or": [{"blocker": {"$in": all_users}}, {"blocked": {"$in": all_users}}]})

    cleanup()

    try:
        now_iso = datetime.now(timezone.utc).isoformat()
        active_db.users.insert_many([
            {
                "username": u_alice,
                "password": "h",
                "profile_name": "Alice BMC",
                "profile_pic_real": "profile_pics/profile_placeholder.png",
            },
            {
                "username": u_bob,
                "password": "h",
                "profile_name": "Bob BMC",
                "profile_pic_real": "profile_pics/profile_placeholder.png",
            },
            {
                "username": u_private,
                "password": "h",
                "profile_name": "Private Author",
                "profile_pic_real": "profile_pics/profile_placeholder.png",
                "is_private": True,
            },
        ])

        p1_id = str(active_db.posts.insert_one({
            "username": u_bob,
            "profile_name": "Bob BMC",
            "profile_pic_real": "profile_pics/profile_placeholder.png",
            "comment": "DevOps Docker & Kubernetes guide #devops",
            "hashtags": ["devops"],
            "images": [],
            "privacy": "public",
            "publication_status": "published",
            "date": (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat(),
        }).inserted_id)

        p2_id = str(active_db.posts.insert_one({
            "username": u_bob,
            "profile_name": "Bob BMC",
            "profile_pic_real": "profile_pics/profile_placeholder.png",
            "comment": "Minimalist UI editorial layout notes #design",
            "hashtags": ["design"],
            "images": [],
            "privacy": "public",
            "publication_status": "published",
            "date": (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat(),
        }).inserted_id)

        p3_id = str(active_db.posts.insert_one({
            "username": u_bob,
            "profile_name": "Bob BMC",
            "profile_pic_real": "profile_pics/profile_placeholder.png",
            "comment": "Flask Python architecture patterns #python",
            "hashtags": ["python"],
            "images": [],
            "privacy": "public",
            "publication_status": "published",
            "date": (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat(),
        }).inserted_id)

        p_priv_id = str(active_db.posts.insert_one({
            "username": u_private,
            "profile_name": "Private Author",
            "profile_pic_real": "profile_pics/profile_placeholder.png",
            "comment": "Secret private post",
            "hashtags": [],
            "images": [],
            "privacy": "public",
            "publication_status": "published",
            "date": now_iso,
        }).inserted_id)

        tok_alice = make_token(u_alice, secret)
        tok_bob = make_token(u_bob, secret)

        print("=" * 68)
        print(f"RUNNING BOOKMARK COLLECTIONS TEST SUITE ({mode_label})")
        print("=" * 68)

        # ------------------------------------------------------------------
        # 1. Auth, Validation & Per-User Normalized Uniqueness
        # ------------------------------------------------------------------
        client.delete_cookie("mytoken")
        u_get = client.get("/api/bookmark-collections")
        u_post = client.post("/api/bookmark-collections", json={"name": "DevOps"})

        client.set_cookie("mytoken", tok_alice)
        r_empty = client.post("/api/bookmark-collections", json={"name": "   "})
        r_long = client.post("/api/bookmark-collections", json={"name": "A" * 81})
        r_long_desc = client.post("/api/bookmark-collections", json={"name": "Valid", "description": "D" * 301})

        # Create valid collection & verify spoofed owner_id ignored
        r_c1 = client.post(
            "/api/bookmark-collections",
            json={"name": "DevOps Resources", "description": "Docker & CI/CD", "owner_id": u_bob},
        )
        c1 = (r_c1.get_json() or {}).get("collection") or {}
        c1_id = c1.get("_id")

        # Duplicate normalized name rejected (409) for same user
        r_dup = client.post("/api/bookmark-collections", json={"name": "  devops   resources "})

        # Same collection name allowed (201) for different user Bob
        client.set_cookie("mytoken", tok_bob)
        r_bob_c1 = client.post("/api/bookmark-collections", json={"name": "DevOps Resources"})
        bob_c1_id = ((r_bob_c1.get_json() or {}).get("collection") or {}).get("_id")

        record(
            "1.1",
            "Auth, validation, spoofed owner rejection & per-user normalized unique collection names enforced",
            (
                u_get.status_code == 401
                and u_post.status_code == 401
                and r_empty.status_code == 400
                and r_long.status_code == 400
                and r_long_desc.status_code == 400
                and r_c1.status_code == 201
                and c1.get("owner_id") == u_alice
                and r_dup.status_code == 409
                and r_bob_c1.status_code == 201
            ),
            f"c1_owner={c1.get('owner_id')}, dup={r_dup.status_code}, bob_same_name={r_bob_c1.status_code}",
        )

        # ------------------------------------------------------------------
        # 2. Collection CRUD, Rename Duplicate Prevention & Listing Sort
        # ------------------------------------------------------------------
        client.set_cookie("mytoken", tok_alice)
        r_c2 = client.post("/api/bookmark-collections", json={"name": "UI Inspiration"})
        c2_id = ((r_c2.get_json() or {}).get("collection") or {}).get("_id")
        r_c3 = client.post("/api/bookmark-collections", json={"name": "Algorithms"})
        c3_id = ((r_c3.get_json() or {}).get("collection") or {}).get("_id")

        # Attempt rename to existing name -> 409
        r_ren_dup = client.put(f"/api/bookmark-collections/{c2_id}", json={"name": "devops resources"})
        # Valid rename & description update -> 200
        r_ren_ok = client.put(
            f"/api/bookmark-collections/{c2_id}",
            json={"name": "Design & UI", "description": "Warm layouts"},
        )
        ren_col = (r_ren_ok.get_json() or {}).get("collection") or {}

        r_list_sorted = client.get("/api/bookmark-collections?sort=name_asc").get_json() or {}
        sorted_names = [c.get("name") for c in (r_list_sorted.get("collections") or [])]

        record(
            "2.1",
            "Create, list sorted collections, rename & update description while blocking duplicate renames",
            (
                r_c2.status_code == 201
                and r_c3.status_code == 201
                and r_ren_dup.status_code == 409
                and r_ren_ok.status_code == 200
                and ren_col.get("name") == "Design & UI"
                and ren_col.get("description") == "Warm layouts"
                and sorted_names == ["Algorithms", "Design & UI", "DevOps Resources"]
            ),
            f"sorted={sorted_names}, dup_ren={r_ren_dup.status_code}",
        )

        # ------------------------------------------------------------------
        # 3. Bookmark Preservation, Multi-Collection Membership & Deduplication
        # ------------------------------------------------------------------
        # Legacy/general bookmark first
        r_bm1 = client.post(f"/api/posts/{p1_id}/bookmark")
        # Add already-bookmarked p1 into two collections (c1 and c2)
        r_add_c1 = client.post(f"/api/bookmark-collections/{c1_id}/posts/{p1_id}")
        r_add_c1_dup = client.post(f"/api/bookmark-collections/{c1_id}/posts/{p1_id}")
        r_add_c2 = client.post(f"/api/bookmark-collections/{c2_id}/posts/{p1_id}")
        # Add un-bookmarked p2 & p3 via collection endpoint & sync endpoint (should auto-create 1 general bookmark each)
        r_add_p2 = client.post(f"/api/bookmark-collections/{c1_id}/posts/{p2_id}")
        r_sync_p3 = client.put(
            f"/api/bookmarks/{p3_id}/collections",
            json={"collection_ids": [c1_id, c3_id]},
        )

        bm_count_alice = active_db.bookmarks.count_documents({"username": u_alice, "post_id": p1_id})
        item_count_c1_p1 = active_db.bookmark_collection_items.count_documents({"collection_id": c1_id, "post_id": p1_id})
        p2_auto_bm = active_db.bookmarks.count_documents({"username": u_alice, "post_id": p2_id})
        p3_auto_bm = active_db.bookmarks.count_documents({"username": u_alice, "post_id": p3_id})

        # Verify feed metadata enrichment includes bookmark_collection_ids without errors
        feed_res = client.get("/get_posts?tab=explore").get_json() or {}
        p1_feed = next((x for x in (feed_res.get("posts") or []) if x.get("_id") == p1_id), {})

        # Verify /api/bookmark-collections counts & ?post_id= lookup
        cols_for_p1 = client.get(f"/api/bookmark-collections?post_id={p1_id}").get_json() or {}
        c1_meta = next((c for c in (cols_for_p1.get("collections") or []) if c.get("_id") == c1_id), {})

        record(
            "3.1",
            "Multi-collection membership, no duplicate bookmarks/memberships, auto-bookmark & feed enrichment",
            (
                r_bm1.status_code == 200
                and r_add_c1.status_code == 201
                and r_add_c1_dup.status_code == 200
                and (r_add_c1_dup.get_json() or {}).get("already_in_collection") is True
                and r_add_c2.status_code == 201
                and r_add_p2.status_code == 201
                and r_sync_p3.status_code == 200
                and bm_count_alice == 1
                and item_count_c1_p1 == 1
                and p2_auto_bm == 1
                and p3_auto_bm == 1
                and set(p1_feed.get("bookmark_collection_ids") or []) == {c1_id, c2_id}
                and c1_meta.get("contains_post") is True
                and c1_meta.get("post_count") == 3
            ),
            f"bm_p1={bm_count_alice}, c1_p1={item_count_c1_p1}, c1_count={c1_meta.get('post_count')}",
        )

        # ------------------------------------------------------------------
        # 4. Collection Posts Pagination, Search & Safe Removal / Deletion
        # ------------------------------------------------------------------
        # Cursor pagination inside c1 (3 items: p3, p2, p1)
        page1 = client.get(f"/api/bookmark-collections/{c1_id}/posts?limit=2").get_json() or {}
        page2 = client.get(f"/api/bookmark-collections/{c1_id}/posts?limit=2&cursor={page1.get('next_cursor')}").get_json() or {}
        ids_p1 = [x.get("_id") for x in (page1.get("posts") or [])]
        ids_p2 = [x.get("_id") for x in (page2.get("posts") or [])]

        # Search inside c1
        search_c1 = client.get(f"/api/bookmark-collections/{c1_id}/posts?q=Kubernetes").get_json() or {}
        search_ids = [x.get("_id") for x in (search_c1.get("posts") or [])]

        # Remove p1 from c2 -> keeps general bookmark AND keeps p1 in c1 AND keeps original post
        r_rem_c2 = client.delete(f"/api/bookmark-collections/{c2_id}/posts/{p1_id}")
        still_in_c1 = active_db.bookmark_collection_items.find_one({"collection_id": c1_id, "post_id": p1_id})
        still_bm_p1 = active_db.bookmarks.find_one({"username": u_alice, "post_id": p1_id})

        # Delete collection c3 -> preserves general bookmark p3 AND preserves post p3 AND preserves p3 in c1
        r_del_c3 = client.delete(f"/api/bookmark-collections/{c3_id}")
        p3_still_bm = active_db.bookmarks.find_one({"username": u_alice, "post_id": p3_id})
        p3_still_in_c1 = active_db.bookmark_collection_items.find_one({"collection_id": c1_id, "post_id": p3_id})
        p3_still_post = active_db.posts.find_one({"_id": ObjectId(p3_id)})

        record(
            "4.1",
            "Collection pagination, search, remove-from-collection & delete collection preserve general bookmarks & posts",
            (
                len(ids_p1) == 2
                and len(ids_p2) == 1
                and len(set(ids_p1) & set(ids_p2)) == 0
                and search_ids == [p1_id]
                and r_rem_c2.status_code == 200
                and still_in_c1 is not None
                and still_bm_p1 is not None
                and r_del_c3.status_code == 200
                and p3_still_bm is not None
                and p3_still_in_c1 is not None
                and p3_still_post is not None
            ),
            f"p1={len(ids_p1)}, p2={len(ids_p2)}, search={search_ids}, del_c3={r_del_c3.status_code}",
        )

        # ------------------------------------------------------------------
        # 5. Security: IDOR, Privacy, Block & Deleted Post Cleanup
        # ------------------------------------------------------------------
        client.set_cookie("mytoken", tok_bob)
        idor_get = client.get(f"/api/bookmark-collections/{c1_id}")
        idor_posts = client.get(f"/api/bookmark-collections/{c1_id}/posts")
        idor_put = client.put(f"/api/bookmark-collections/{c1_id}", json={"name": "Hacked"})
        idor_del = client.delete(f"/api/bookmark-collections/{c1_id}")
        idor_add = client.post(f"/api/bookmark-collections/{c1_id}/posts/{p1_id}")
        idor_rem = client.delete(f"/api/bookmark-collections/{c1_id}/posts/{p1_id}")
        idor_page = client.get(f"/bookmarks/collections/{c1_id}")

        # Add p1 to Bob's own collection before testing Alice unbookmark & Bob delete post
        client.post(f"/api/bookmark-collections/{bob_c1_id}/posts/{p1_id}")

        client.set_cookie("mytoken", tok_alice)
        bad_cid = client.get("/api/bookmark-collections/not-an-id/posts")
        miss_cid = client.get(f"/api/bookmark-collections/{ObjectId()}/posts")
        bad_pid = client.post(f"/api/bookmark-collections/{c1_id}/posts/not-valid-pid")
        priv_add = client.post(f"/api/bookmark-collections/{c1_id}/posts/{p_priv_id}")

        # Alice unbookmarks p1 -> cleans Alice's collection items for p1, leaves Bob's intact
        r_unbm_p1 = client.post(f"/api/posts/{p1_id}/unbookmark")
        alice_p1_items = active_db.bookmark_collection_items.count_documents({"owner_id": u_alice, "post_id": p1_id})
        bob_p1_items = active_db.bookmark_collection_items.count_documents({"owner_id": u_bob, "post_id": p1_id})

        # Bob deletes p2 -> cascades cleanup from Alice's c1
        client.set_cookie("mytoken", tok_bob)
        r_del_post_p2 = client.post(f"/api/posts/{p2_id}/delete")
        alice_p2_items = active_db.bookmark_collection_items.count_documents({"post_id": p2_id})

        record(
            "5.1",
            "IDOR (403), invalid/missing IDs, private post guard, unbookmark & post deletion cascades enforced",
            (
                all(r.status_code == 403 for r in (idor_get, idor_posts, idor_put, idor_del, idor_add, idor_rem, idor_page))
                and bad_cid.status_code == 400
                and miss_cid.status_code == 404
                and bad_pid.status_code == 400
                and priv_add.status_code == 403
                and r_unbm_p1.status_code == 200
                and alice_p1_items == 0
                and bob_p1_items == 1
                and r_del_post_p2.status_code == 200
                and alice_p2_items == 0
            ),
            f"idor=403, priv={priv_add.status_code}, alice_p1={alice_p1_items}, bob_p1={bob_p1_items}, p2_left={alice_p2_items}",
        )

        # ------------------------------------------------------------------
        # 6. HTML Pages & Frontend UI Contracts
        # ------------------------------------------------------------------
        client.set_cookie("mytoken", tok_alice)
        r_bm_html = client.get("/bookmarks")
        r_col_html = client.get(f"/bookmarks/collections/{c1_id}")
        r_col_404 = client.get("/bookmarks/collections/bad-id")

        bm_html_str = r_bm_html.get_data(as_text=True)
        col_html_str = r_col_html.get_data(as_text=True)
        with open("static/myjs.js", encoding="utf-8") as f:
            js_src = f.read()

        record(
            "6.1",
            "Bookmarks page, Collection Detail page (200) & Frontend Picker / Modal contracts verified",
            (
                r_bm_html.status_code == 200
                and r_col_html.status_code == 200
                and r_col_404.status_code == 404
                and "bookmarks-collections-pills" in bm_html_str
                and "bookmark-collection-modal" in bm_html_str
                and "collection-detail-root" in col_html_str
                and "open_bookmark_collections_picker" in js_src
                and "save_bookmark_collections_picker" in js_src
                and "load_collection_detail_posts" in js_src
            ),
            f"bm_page={r_bm_html.status_code}, col_page={r_col_html.status_code}, bad_page={r_col_404.status_code}",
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
    parser = argparse.ArgumentParser(description="Sweeter Bookmark Collections Test Suite")
    parser.add_argument("--mock-db", action="store_true", help="Run tests against in-memory mock MongoDB")
    args = parser.parse_args()
    sys.exit(0 if run_tests(use_mock_db=args.mock_db) else 1)
