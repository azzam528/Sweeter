import os
import re
import uuid
import json
import math
import base64
import time
import threading
import hashlib
import jwt
import warnings
from collections import defaultdict, deque

from datetime import datetime, timedelta, timezone
from bson import ObjectId
from bson.errors import InvalidId
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from flask import (
    Flask,
    render_template,
    jsonify,
    request,
    redirect,
    url_for,
    send_from_directory,
    abort,
)

from werkzeug.utils import secure_filename
from dotenv import load_dotenv

from database import (
    db,
    check_connection,
    is_reposted,
    count_reposts,
    is_following,
    count_followers,
    count_following,
    extract_hashtags,
    get_trending_hashtags,
    get_suggested_users,
    is_blocked,
    has_block_relation,
    get_blocked_usernames,
    get_blocking_usernames,
    get_all_blocked_relation_usernames,
    is_muted,
    get_muted_usernames,
    is_private_account,
    is_account_deactivated,
    has_pending_follow_request,
    get_pending_follow_requests_count,
    can_view_user_content,
    calculate_poll_percentages,
    batch_aggregate_poll_votes,
)
from notifications import (
    create_notification,
    get_unread_count,
    get_user_notifications,
    mark_notification_as_read,
    mark_all_notifications_as_read,
    cleanup_notifications_for_post,
    mark_dm_notifications_read,
    cleanup_comment_reaction_notification,
    cleanup_notifications_for_comment,
    cleanup_poll_vote_notification,
)
from scheduled_worker import (
    PUBLISHED_POST_FILTER,
    VALID_PUBLICATION_STATUSES,
    is_post_published,
    utc_iso as _sw_utc_iso,
    parse_iso_dt_utc as _sw_parse_iso_dt,
    parse_scheduled_at_utc as _sw_parse_scheduled_at_utc,
    resolve_timezone as _sw_resolve_timezone,
    format_in_timezone as _sw_format_in_timezone,
    get_local_range_utc_bounds as _sw_get_local_range_utc_bounds,
    dispatch_post_publication_notifications as _sw_dispatch_notifications,
    publish_scheduled_post_immediately as _sw_publish_now,
    run_worker_once as _sw_run_worker_once,
)

load_dotenv()

app = Flask(__name__)

app.config["TEMPLATES_AUTO_RELOAD"] = True
app.config["UPLOAD_FOLDER"] = "./static/profile_pics"

# Konfigurasi Upload Media Postingan & Komunitas (dapat dikonfigurasi via env var untuk deployment/Docker)
DEFAULT_POST_UPLOAD_DIR = os.path.join(app.root_path, "uploads", "posts")
app.config["POST_UPLOAD_DIR"] = os.path.abspath(
    os.getenv("POST_UPLOAD_DIR") or DEFAULT_POST_UPLOAD_DIR
)
DEFAULT_COMMUNITY_UPLOAD_DIR = os.path.join(app.root_path, "uploads", "communities")
app.config["COMMUNITY_UPLOAD_DIR"] = os.path.abspath(
    os.getenv("COMMUNITY_UPLOAD_DIR") or DEFAULT_COMMUNITY_UPLOAD_DIR
)
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25 MB total request limit (4 x 5MB + overhead)

ALLOWED_POST_IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}
ALLOWED_POST_IMAGE_MIMES = {"image/jpeg", "image/png", "image/webp"}
MAX_POST_IMAGE_SIZE = 5 * 1024 * 1024  # 5 MB per gambar
MAX_POST_IMAGES_COUNT = 4
SAFE_POST_IMAGE_FILENAME_RE = re.compile(r"^[a-f0-9]{32}_[0-9]+\.(?:jpg|jpeg|png|webp)$")

# ==========================================
# CONFIGURATION & SECRET_KEY VALIDATION
# ==========================================

APP_ENV = os.getenv("APP_ENV", "development").lower()
IS_PRODUCTION = (APP_ENV == "production")

SECRET_KEY = os.getenv("SECRET_KEY")

if not SECRET_KEY:
    raise RuntimeError(
        "CRITICAL: SECRET_KEY belum diatur di file .env. Aplikasi tidak dapat dijalankan tanpa SECRET_KEY."
    )

SECRET_KEY_BYTES = SECRET_KEY.encode("utf-8")
if len(SECRET_KEY_BYTES) < 32:
    warning_msg = (
        f"[SECURITY WARNING] Panjang SECRET_KEY ({len(SECRET_KEY_BYTES)} byte) kurang dari 32 byte "
        "yang direkomendasikan RFC 7518 Section 3.2 untuk HMAC-SHA256 (HS256). "
        "Untuk keamanan maksimal di production, silakan rotasi SECRET_KEY ke minimal 32 byte (256-bit). "
        "Panduan rotasi tersedia di docs/security-configuration.md."
    )
    if IS_PRODUCTION:
        raise RuntimeError(
            "CRITICAL: Pada environment production (APP_ENV=production), SECRET_KEY wajib memiliki panjang minimal 32 byte (256-bit)."
        )
    else:
        warnings.warn(warning_msg, UserWarning, stacklevel=2)

app.config["SECRET_KEY"] = SECRET_KEY


def get_current_user_from_token():
    """
    Mengambil dan memvalidasi token JWT dari cookie 'mytoken'.
    Mengembalikan payload dict jika valid, atau None jika tidak valid/kadaluarsa/hilang/suspended/deactivated/token_version mismatch.
    """
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return None
    try:
        payload = jwt.decode(
            token_receive,
            SECRET_KEY,
            algorithms=['HS256']
        )
        username = payload.get('id')
        if username:
            user_doc = db.users.find_one(
                {'username': username},
                {'is_suspended': 1, 'is_deactivated': 1, 'token_version': 1}
            )
            if not user_doc:
                return None
            if user_doc.get('is_suspended') is True:
                return None
            if user_doc.get('is_deactivated') is True:
                return None
            token_ver = payload.get('token_version')
            if token_ver is not None and token_ver < user_doc.get('token_version', 1):
                return None
        return payload
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError, Exception):
        return None


ADMIN_USERS_ENV = os.getenv("ADMIN_USERS", "admin").lower()
ADMIN_USERNAMES = {u.strip() for u in ADMIN_USERS_ENV.split(",") if u.strip()}


def is_admin_user(username: str) -> bool:
    """
    Memeriksa otorisasi platform administrator secara aman pada sisi server:
    1. Konfigurasi env var ADMIN_USERS (misal: 'admin,azzam')
    2. Flag database: is_admin: True atau role: 'admin' pada koleksi db.users
    Tidak pernah mempercayai parameter input atau klaim sepihak dari frontend.
    """
    if not username or not isinstance(username, str):
        return False
    username_clean = username.strip()
    if username_clean.lower() in ADMIN_USERNAMES:
        return True
    user_doc = db.users.find_one(
        {"username": username_clean},
        {"is_admin": 1, "role": 1, "is_suspended": 1}
    )
    if not user_doc or user_doc.get("is_suspended") is True:
        return False
    return bool(user_doc.get("is_admin") is True or user_doc.get("role") == "admin")


# Lanjutkan dengan seluruh route lama kamu di bawah ini.
# Jangan menghapus route yang sudah ada.


@app.route('/', methods=['GET'])
def home():
    token_receive = request.cookies.get('mytoken')
    try:
        payload = jwt.decode(
            token_receive,
            SECRET_KEY,
            algorithms=['HS256']
        )
        user_info = db.users.find_one({'username' : payload.get('id')})
        raw_mode = (user_info.get('feed_mode') or 'following').strip().lower() if user_info else 'following'
        initial_feed_mode = raw_mode if raw_mode in ('following', 'recommended', 'latest') else 'following'
        return render_template('post.html', user_info=user_info, initial_feed_mode=initial_feed_mode)
    except jwt.ExpiredSignatureError:
        msg ='your token has expired'
        return redirect(url_for('login', msg=msg))
    except (jwt.exceptions.DecodeError, jwt.exceptions.InvalidTokenError, jwt.exceptions.PyJWTError):
        msg ='There was a problem logging you in'
        return redirect(url_for('login', msg=msg))

@app.route('/old', methods=['GET'])
def old_home():
    """Route cadangan (backup) ke template index.html lama selama proses migrasi."""
    token_receive = request.cookies.get('mytoken')
    try:
        payload = jwt.decode(
            token_receive,
            SECRET_KEY,
            algorithms=['HS256']
        )
        user_info = db.users.find_one({'username' : payload.get('id')})
        return render_template('index.html', user_info=user_info)
    except jwt.ExpiredSignatureError:
        msg ='your token has expired'
        return redirect(url_for('login', msg=msg))
    except (jwt.exceptions.DecodeError, jwt.exceptions.InvalidTokenError, jwt.exceptions.PyJWTError):
        msg ='There was a problem logging you in'
        return redirect(url_for('login', msg=msg))
    
@app.route('/login',methods=['GET'])
def login():
    msg = request.args.get('msg')
    return render_template('login.html', msg=msg)

@app.route('/user/<username>', methods=['GET'])
def user(username):
    token_receive = request.cookies.get('mytoken')
    try:
        payload = jwt.decode(
            token_receive,
            SECRET_KEY,
            algorithms=['HS256']
        )
        current_username = payload.get('id')
        current_user = db.users.find_one(
            {'username': current_username},
            {'_id': False}
        )
        user_info = db.users.find_one(
            {'username': username},
            {'_id': False}
        )
        if not user_info:
            return render_template('404.html', username=username, current_user=current_user), 404

        status = (username == current_username)
        is_blocked_by_me = is_blocked(current_username, username) if not status else False
        is_blocking_me = is_blocked(username, current_username) if not status else False
        is_muted_by_me = is_muted(current_username, username) if not status else False
        is_admin = is_admin_user(current_username)
        is_deactivated = bool(user_info.get('is_deactivated'))

        # Jika akun target dinonaktifkan dan bukan pemilik sendiri atau admin, isolasi akses
        if is_deactivated and not status and not is_admin:
            return render_template('404.html', username=username, current_user=current_user), 404

        is_following = bool(db.follows.find_one({'follower': current_username, 'following': username}))
        has_requested = bool(db.follow_requests.find_one({'requester': current_username, 'target': username, 'status': 'pending'})) if not status else False
        is_private = bool(user_info.get('is_private'))
        is_private_locked = bool(is_private and not status and not is_following)

        show_follow_counts = bool(user_info.get('show_follow_counts', True))
        show_bio = bool(user_info.get('show_bio', True))

        post_count = 0 if (is_blocked_by_me or is_blocking_me or is_deactivated) else db.posts.count_documents({
            '$and': [{'username': username}, PUBLISHED_POST_FILTER]
        })
        follower_count = db.follows.count_documents({'following': username})
        following_count = db.follows.count_documents({'follower': username})
        return render_template(
            'user_profile.html',
            user_info=user_info,
            current_user=current_user,
            status=status,
            post_count=post_count,
            is_following=is_following,
            has_requested=has_requested,
            is_private=is_private,
            is_private_locked=is_private_locked,
            show_follow_counts=show_follow_counts,
            show_bio=show_bio,
            follower_count=follower_count,
            following_count=following_count,
            is_blocked_by_me=is_blocked_by_me,
            is_blocking_me=is_blocking_me,
            is_muted_by_me=is_muted_by_me,
            is_admin=is_admin
        )
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return redirect(url_for('home'))

@app.route('/user_old/<username>', methods=['GET'])
def old_user(username):
    """Route cadangan (backup) ke template user.html lama selama proses migrasi."""
    token_receive = request.cookies.get('mytoken')
    try:
        payload = jwt.decode(
            token_receive,
            SECRET_KEY,
            algorithms=['HS256']
        )
        user_info = db.users.find_one(
            {'username': username},
            {'_id': False}
        )
        if not user_info:
            return render_template('404.html', username=username), 404

        status = (username == payload.get('id'))
        is_following = bool(db.follows.find_one({'follower': payload.get('id'), 'following': username}))
        follower_count = db.follows.count_documents({'following': username})
        following_count = db.follows.count_documents({'follower': username})
        return render_template(
            'user.html',
            user_info=user_info,
            status=status,
            is_following=is_following,
            follower_count=follower_count,
            following_count=following_count
        )
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return redirect(url_for('home'))
    
@app.route("/sign_in", methods=["POST"])
def sign_in():
    # Sign in
    username_receive = request.form["username_give"]
    password_receive = request.form["password_give"]
    pw_hash = hashlib.sha256(password_receive.encode("utf-8")).hexdigest()
    result = db.users.find_one(
        {
            "username": username_receive,
            "password": pw_hash,
        }
    )
    if result:
        if result.get("is_suspended") is True:
            return jsonify(
                {
                    "result": "fail",
                    "msg": "Akun Anda telah ditangguhkan (suspended) oleh administrator karena pelanggaran aturan komunitas.",
                }
            ), 403

        # Jika akun sebelumnya dinonaktifkan sementara (deactivated), aktifkan kembali secara otomatis
        was_reactivated = False
        if result.get("is_deactivated") is True:
            db.users.update_one(
                {"username": username_receive},
                {"$set": {"is_deactivated": False, "deactivated_at": None}}
            )
            was_reactivated = True

        token_ver = result.get('token_version', 1)
        payload = {
            "id": username_receive,
            "token_version": token_ver,
            # token berlaku 24 jam (menggunakan datetime timezone UTC standar)
            "exp": datetime.now(timezone.utc) + timedelta(seconds=60 * 60 * 24),
        }
        token = jwt.encode(payload, SECRET_KEY, algorithm="HS256")

        response = jsonify(
            {
                "result": "success",
                "token": token,
                "was_reactivated": was_reactivated,
                "msg": "Welcome back! Your account has been reactivated." if was_reactivated else "Sign in successful"
            }
        )
        # Menetapkan cookie di response dengan SameSite=Lax dan secure sesuai environment
        response.set_cookie(
            "mytoken",
            token,
            max_age=60 * 60 * 24,
            path="/",
            samesite="Lax",
            secure=IS_PRODUCTION
        )
        return response
    # Let's also handle the case where the id and
    # password combination cannot be found
    else:
        return jsonify(
            {
                "result": "fail",
                "msg": "We could not find a user with that id/password combination",
            }
        )

@app.route("/sign_out", methods=["POST", "GET"])
def sign_out():
    """Endpoint logout server-side untuk menghapus cookie 'mytoken'."""
    response = redirect(url_for("login"))
    response.delete_cookie("mytoken", path="/")
    return response

@app.route("/sign_up/save", methods=["POST"])
def sign_up():
    username_receive = request.form['username_give']
    password_receive = request.form['password_give']
    password_hash = hashlib.sha256(password_receive.encode('utf-8')).hexdigest()
    now_iso = datetime.now(timezone.utc).isoformat()
    doc = {
        "username": username_receive,                               # id
        "password": password_hash,                                  # password
        "profile_name": username_receive,                           # user's name is set to their id by default
        "profile_pic": "",                                          # profile image file name
        "profile_pic_real": "profile_pics/profile_placeholder.png", # a default profile image
        "profile_info": "",                                         # a profile description
        "email": "",
        "is_private": False,
        "show_follow_counts": True,
        "show_bio": True,
        "default_post_privacy": "public",
        "is_deactivated": False,
        "token_version": 1,
        "created_at": now_iso
    }
    db.users.insert_one(doc)
    return jsonify({'result': 'success'})

@app.route('/sign_up/check_dup', methods=['POST'])
def check_dup():
    username_receive = request.form.get('username_give')
    user = db.users.find_one({'username': username_receive})
    print(user)
    exist = bool(user)
    return jsonify({'result':'success', 'exists' : exist})



@app.route('/update_profile', methods=['POST'])
def update_profile():
    token_receive = request.cookies.get('mytoken')
    try:
        # Dekode token dan ambil payload
        payload = jwt.decode(
            token_receive,
            SECRET_KEY,
            algorithms=['HS256']
        )
        username = payload.get('id')
        
        # Ambil data dari form
        name_receive = request.form.get('name_give')
        about_receive = request.form.get('about_give')
        
        # Data yang akan diupdate
        new_doc = {
            'profile_name': name_receive,
            'profile_info': about_receive,
        }
        
        # Periksa apakah ada file yang diupload
        if 'file_give' in request.files:
            file = request.files['file_give']
            if file.filename != '':
                # Membuat nama file yang lebih unik dengan timestamp
                extension = file.filename.split('.')[-1]
                filename = f"{username}_{datetime.now().strftime('%Y%m%d%H%M%S')}.{extension}"
                file_path = f'/profile_pics/{filename}'
                
                # Pastikan folder untuk menyimpan file ada
                if not os.path.exists('./static/profile_pics'):
                    os.makedirs('./static/profile_pics')
                
                # Simpan file
                file.save('../static/' + file_path)
                
                # Update data gambar
                new_doc['profile_pic'] = filename
                new_doc['profile_pic_real'] = file_path
        
        # Update data di database
        db.users.update_one(
            {'username': username},
            {'$set': new_doc}
        )

        # Mengirimkan respon sukses
        return jsonify({
            'result': 'success',
            'msg': 'Your profile has been updated'
        })
    
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        # Jika token tidak valid atau sudah kadaluarsa, redirect ke home
        return redirect(url_for('home'))

@app.errorhandler(413)
def handle_request_entity_too_large(e):
    """Menangani payload upload yang melebihi batas MAX_CONTENT_LENGTH."""
    return jsonify({
        'result': 'fail',
        'msg': 'Total ukuran file yang diunggah melebihi batas maksimal server (25 MB).'
    }), 413


def _detect_image_format(data: bytes):
    """
    Memeriksa magic bytes konten file gambar secara murni (tanpa dependensi eksternal).
    Mengembalikan tuple (allowed_extensions_set, canonical_mime) atau None jika tidak valid.
    """
    if not data:
        return None
    # JPEG: FF D8 FF
    if len(data) >= 3 and data[:3] == b"\xff\xd8\xff":
        return ({"jpg", "jpeg"}, "image/jpeg")
    # PNG: 89 50 4E 47 0D 0A 1A 0A
    if len(data) >= 8 and data[:8] == b"\x89PNG\r\n\x1a\n":
        return ({"png"}, "image/png")
    # WebP: RIFF....WEBP
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ({"webp"}, "image/webp")
    return None


def validate_post_image_file(file_storage):
    """
    Memvalidasi satu file gambar yang diunggah untuk postingan:
    - Nama file tidak kosong dan bebas dari komponen path traversal.
    - Ekstensi termasuk JPG, JPEG, PNG, atau WebP.
    - MIME type (jika dikirim) valid dan sesuai.
    - Ukuran > 0 byte dan <= 5 MB.
    - Konten magic bytes benar-benar gambar yang valid dan cocok dengan ekstensinya.
    Mengembalikan (data_bytes, ext, canonical_mime, size_bytes) atau melempar ValueError.
    """
    if not file_storage:
        raise ValueError("File gambar tidak ditemukan.")

    raw_filename = file_storage.filename or ""
    if not raw_filename.strip():
        raise ValueError("Nama file gambar tidak boleh kosong.")

    # Tolak upaya path traversal atau separator path mentah
    if ".." in raw_filename or "/" in raw_filename or "\\" in raw_filename or "\x00" in raw_filename:
        raise ValueError("Nama file tidak valid (karakter path tidak diizinkan).")

    cleaned_name = secure_filename(raw_filename)
    if not cleaned_name or "." not in cleaned_name:
        raise ValueError("Nama file atau ekstensi tidak valid.")

    ext = cleaned_name.rsplit(".", 1)[1].lower()
    if ext not in ALLOWED_POST_IMAGE_EXTENSIONS:
        raise ValueError("Format gambar tidak didukung. Gunakan JPG, JPEG, PNG, atau WebP.")

    declared_mime = (file_storage.mimetype or "").lower().strip()
    if declared_mime and declared_mime != "application/octet-stream":
        if declared_mime not in ALLOWED_POST_IMAGE_MIMES:
            raise ValueError("Tipe MIME gambar tidak didukung.")

    stream = file_storage.stream
    stream.seek(0)
    data = stream.read(MAX_POST_IMAGE_SIZE + 1)
    if not data or len(data) == 0:
        raise ValueError("File gambar kosong tidak diizinkan.")
    if len(data) > MAX_POST_IMAGE_SIZE:
        raise ValueError("Ukuran gambar melebihi batas maksimal 5 MB per gambar.")

    detected = _detect_image_format(data)
    if not detected:
        raise ValueError("Konten file bukan gambar JPG, PNG, atau WebP yang valid.")

    valid_exts, canonical_mime = detected
    if ext not in valid_exts:
        raise ValueError("Konten file tidak cocok dengan ekstensi gambar yang dipilih.")

    if declared_mime and declared_mime != "application/octet-stream" and declared_mime != canonical_mime:
        raise ValueError("Tipe MIME tidak sesuai dengan konten gambar.")

    return data, ext, canonical_mime, len(data)


def _save_validated_image_to_dir(data: bytes, ext: str, mime_type: str, target_dir: str, url_prefix: str) -> dict:
    """Helper terpusat untuk menyimpan byte gambar tervalidasi ke direktori target secara aman."""
    upload_dir = os.path.abspath(target_dir)
    os.makedirs(upload_dir, exist_ok=True)

    ts_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    filename = f"{uuid.uuid4().hex}_{ts_ms}.{ext}"
    if not SAFE_POST_IMAGE_FILENAME_RE.match(filename):
        raise ValueError("Gagal membuat nama file yang aman.")

    target_path = os.path.abspath(os.path.join(upload_dir, filename))
    if os.path.commonpath([upload_dir, target_path]) != upload_dir:
        raise ValueError("Path penyimpanan tidak valid.")

    with open(target_path, "wb") as f:
        f.write(data)

    return {
        "filename": filename,
        "url": f"{url_prefix}/{filename}",
        "mime_type": mime_type,
        "size": len(data),
    }


def save_post_image_file(data: bytes, ext: str, mime_type: str) -> dict:
    """Menyimpan byte gambar tervalidasi ke POST_UPLOAD_DIR dengan nama unik yang aman."""
    return _save_validated_image_to_dir(data, ext, mime_type, app.config["POST_UPLOAD_DIR"], "/uploads/posts")


def save_community_image_file(data: bytes, ext: str, mime_type: str) -> dict:
    """Menyimpan gambar profil atau sampul komunitas tervalidasi ke COMMUNITY_UPLOAD_DIR."""
    return _save_validated_image_to_dir(data, ext, mime_type, app.config["COMMUNITY_UPLOAD_DIR"], "/uploads/communities")


def _safe_remove_image_file(filename: str, target_dir: str) -> bool:
    """Menghapus file gambar secara aman dari target_dir setelah memastikan tidak ada path traversal."""
    if not filename or not isinstance(filename, str) or not SAFE_POST_IMAGE_FILENAME_RE.match(filename):
        return False
    upload_dir = os.path.abspath(target_dir)
    target_path = os.path.abspath(os.path.join(upload_dir, filename))
    if os.path.commonpath([upload_dir, target_path]) != upload_dir:
        return False
    try:
        if os.path.isfile(target_path):
            os.remove(target_path)
            return True
    except OSError:
        return False
    return False


def safe_delete_post_image(filename: str, check_db_refs: bool = True) -> bool:
    """
    Menghapus file gambar post dari disk secara aman setelah memvalidasi nama file
    dan memastikan tidak ada dokumen postingan/draft lain yang masih mereferensikannya.
    """
    if not filename or not isinstance(filename, str) or not SAFE_POST_IMAGE_FILENAME_RE.match(filename):
        return False

    if check_db_refs:
        try:
            if db.posts.count_documents({"images.filename": filename}) > 0:
                return False
            if hasattr(db, "drafts") and db.drafts.count_documents({"images.filename": filename}) > 0:
                return False
        except Exception:
            return False

    return _safe_remove_image_file(filename, app.config["POST_UPLOAD_DIR"])


def safe_delete_community_image(filename: str, check_db_refs: bool = True) -> bool:
    """Menghapus gambar profil/sampul komunitas dari disk jika tidak lagi direferensikan."""
    if not filename or not isinstance(filename, str) or not SAFE_POST_IMAGE_FILENAME_RE.match(filename):
        return False

    if check_db_refs:
        try:
            if hasattr(db, "communities") and db.communities.count_documents({
                "$or": [
                    {"profile_image.filename": filename},
                    {"cover_image.filename": filename},
                ]
            }) > 0:
                return False
        except Exception:
            return False

    return _safe_remove_image_file(filename, app.config["COMMUNITY_UPLOAD_DIR"])


def _serve_safe_upload_dir(filename: str, target_dir: str):
    """Menyajikan file upload gambar secara aman dengan validasi regex dan pencegahan path traversal."""
    if not filename or not SAFE_POST_IMAGE_FILENAME_RE.match(filename):
        abort(404)

    upload_dir = os.path.abspath(target_dir)
    target_path = os.path.abspath(os.path.join(upload_dir, filename))
    if os.path.commonpath([upload_dir, target_path]) != upload_dir:
        abort(404)
    if not os.path.isfile(target_path):
        abort(404)

    response = send_from_directory(upload_dir, filename)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response


@app.route('/uploads/posts/<path:filename>', methods=['GET'])
def serve_post_image(filename):
    """Menyajikan gambar postingan secara aman tanpa membuka akses ke direktori lain."""
    return _serve_safe_upload_dir(filename, app.config["POST_UPLOAD_DIR"])


@app.route('/uploads/communities/<path:filename>', methods=['GET'])
def serve_community_image(filename):
    """Menyajikan gambar profil dan sampul komunitas secara aman."""
    return _serve_safe_upload_dir(filename, app.config["COMMUNITY_UPLOAD_DIR"])


MAX_PINNED_COMMUNITY_POSTS = 3
MAX_COMMUNITY_RULES = 20
COMMUNITY_RULE_TITLE_MAX = 100
COMMUNITY_RULE_DESC_MAX = 500
COMMUNITY_MOD_ROLES = ("creator", "owner", "moderator")


def _get_community_membership(community_id: str, username: str):
    """Mengambil dokumen keanggotaan user pada suatu komunitas jika ada."""
    if not community_id or not username or not hasattr(db, "community_members"):
        return None
    return db.community_members.find_one({"community_id": str(community_id), "user_id": username})


def _is_community_member(community_id: str, username: str) -> bool:
    """Memeriksa apakah user terdaftar sebagai anggota komunitas."""
    return bool(_get_community_membership(community_id, username))


def _is_community_owner(comm_doc: dict, username: str) -> bool:
    """Memeriksa apakah user adalah pemilik (creator/owner) komunitas."""
    if not comm_doc or not username:
        return False
    if comm_doc.get("creator_id") == username:
        return True
    m = _get_community_membership(str(comm_doc.get("_id", "")), username)
    return bool(m and m.get("role") in ("creator", "owner"))


def _can_moderate_community(community_id: str, username: str, comm_doc: dict = None) -> bool:
    """Memeriksa apakah user memiliki peran owner atau moderator pada komunitas."""
    if not community_id or not username:
        return False
    if comm_doc and comm_doc.get("creator_id") == username:
        return True
    m = _get_community_membership(community_id, username)
    return bool(m and m.get("role") in COMMUNITY_MOD_ROLES)


def _is_community_banned(community_id: str, username: str) -> bool:
    """Memeriksa apakah user sedang di-ban dari komunitas."""
    if not community_id or not username or not hasattr(db, "community_bans"):
        return False
    return bool(db.community_bans.find_one({"community_id": str(community_id), "user_id": username}))


def _check_community_posting_access(comm_doc: dict, username: str):
    """Memvalidasi keanggotaan & status ban user sebelum memposting ke komunitas."""
    cid = str(comm_doc["_id"])
    if _is_community_banned(cid, username):
        return jsonify({
            "result": "fail",
            "code": "COMMUNITY_BANNED",
            "msg": "Anda telah diblokir (banned) dari komunitas ini dan tidak dapat memposting."
        }), 403
    if not _is_community_member(cid, username):
        return jsonify({
            "result": "fail",
            "msg": "Anda harus bergabung dengan komunitas ini untuk membuat postingan di dalamnya."
        }), 403
    return None


def _log_community_moderation(
    community_id: str,
    actor_username: str,
    action_type: str,
    target_type: str = None,
    target_id: str = None,
    target_user: str = None,
    reason: str = "",
    details: dict = None,
):
    """Mencatat setiap tindakan moderasi komunitas ke log audit."""
    if not community_id or not actor_username or not hasattr(db, "community_moderation_logs"):
        return None
    now_iso = datetime.now(timezone.utc).isoformat()
    doc = {
        "community_id": str(community_id),
        "actor_username": actor_username,
        "action_type": action_type,
        "target_type": target_type,
        "target_id": str(target_id) if target_id else None,
        "target_user": target_user,
        "reason": (reason or "").strip()[:300],
        "details": details if isinstance(details, dict) else {},
        "created_at": now_iso,
    }
    res = db.community_moderation_logs.insert_one(doc)
    doc["_id"] = str(res.inserted_id)
    return doc


def _delete_post_with_cascade(post_doc: dict):
    """Menghapus postingan beserta seluruh reaksi, komentar, polling, repost, dan notifikasi terkait."""
    target_pid = str(post_doc["_id"])
    db.posts.delete_one({"_id": ObjectId(target_pid)})
    db.bookmarks.delete_many({"post_id": target_pid})
    if hasattr(db, "bookmark_collection_items"):
        db.bookmark_collection_items.delete_many({"post_id": target_pid})
    if hasattr(db, "feed_feedback"):
        db.feed_feedback.delete_many({"post_id": target_pid})
    db.likes.delete_many({"post_id": target_pid})
    db.stars.delete_many({"post_id": target_pid})
    db.thumbs.delete_many({"post_id": target_pid})
    db.comments.delete_many({"post_id": target_pid})
    if hasattr(db, "comment_reactions"):
        db.comment_reactions.delete_many({"post_id": target_pid})
    if hasattr(db, "post_impressions"):
        db.post_impressions.delete_many({"post_id": target_pid})
    if hasattr(db, "poll_votes"):
        db.poll_votes.delete_many({"poll_post_id": target_pid})
    _cleanup_post_edit_history(target_pid)
    db.posts.delete_many({"original_post_id": target_pid, "post_type": "repost"})
    cleanup_notifications_for_post(target_pid)

    if post_doc.get("post_type") != "repost":
        for img in (post_doc.get("images") or []):
            if isinstance(img, dict) and img.get("filename"):
                safe_delete_post_image(img["filename"], check_db_refs=True)


def _get_user_joined_community_ids(username: str) -> list:
    """Mengembalikan daftar community_id yang diikuti user."""
    if not username or not hasattr(db, "community_members"):
        return []
    return list(db.community_members.distinct("community_id", {"user_id": username}))


def _user_can_access_post(post_doc: dict, current_username: str = None) -> bool:
    """
    Memastikan postingan dapat diakses oleh current_username:
    0. Postingan harus berstatus dipublikasikan (scheduled/failed/cancelled/draft tidak terbuka di endpoint publik).
    1. Pemilik postingan (author) selalu berhak mengakses postingannya sendiri (kecuali diban dari komunitas target saat berinteraksi).
    2. Postingan dari akun yang memiliki relasi block (diblokir atau memblokir) tidak dapat diakses.
    3. Postingan dari akun yang dinonaktifkan (deactivated) tidak dapat diakses.
    4. Post privacy:
       - 'private': hanya pemilik postingan yang boleh mengakses.
       - 'followers': hanya author dan follower yang disetujui (is_following).
       - 'public': dapat diakses publik (asalkan akun author bukan akun privat).
    5. Account privacy: jika akun author adalah akun privat, hanya author dan follower yang disetujui.
    6. Community privacy & ban:
       - Pengguna yang diban dari komunitas tidak dapat mengakses/berinteraksi pada konten komunitas tersebut.
       - Jika post berada dalam komunitas private, hanya anggota komunitas yang dapat mengakses.
    """
    if not post_doc or not is_post_published(post_doc):
        return False

    cid = post_doc.get("community_id")
    if cid and current_username and _is_community_banned(str(cid), current_username):
        return False

    post_author = post_doc.get("username")
    # Pemilik postingan selalu berhak mengakses kontennya sendiri
    if current_username and post_author == current_username:
        return True

    # Isolasi relasi block dua arah
    if current_username and post_author:
        if has_block_relation(current_username, post_author):
            return False

    # Isolasi akun author yang dinonaktifkan
    if is_account_deactivated(post_author):
        return False

    # Pemeriksaan Privasi Postingan
    post_privacy = post_doc.get("privacy", "public")
    if post_privacy == "private":
        return False
    elif post_privacy == "followers":
        if not current_username or not is_following(current_username, post_author):
            return False

    # Pemeriksaan Privasi Akun Pembuat Postingan
    if is_private_account(post_author):
        if not current_username or not is_following(current_username, post_author):
            return False

    # Pemeriksaan Privasi Komunitas
    if post_doc.get("community_visibility") == "private":
        if not cid or not current_username:
            return False
        return _is_community_member(str(cid), current_username)

    return True


def _private_post_visibility_filter(current_username: str = None) -> dict:
    """Filter MongoDB untuk menyaring postingan komunitas private agar hanya terlihat oleh anggotanya."""
    joined_ids = _get_user_joined_community_ids(current_username) if current_username else []
    if joined_ids:
        return {
            "$or": [
                {"community_visibility": {"$ne": "private"}},
                {"community_id": {"$in": joined_ids}},
            ]
        }
    return {"community_visibility": {"$ne": "private"}}


POLL_MIN_OPTIONS = 2
POLL_MAX_OPTIONS = 6
POLL_MAX_QUESTION_LEN = 500
POLL_MAX_OPTION_LEN = 100
POLL_MIN_DURATION_MINUTES = 5
POLL_MAX_DURATION_MINUTES = 7 * 24 * 60  # 7 hari (10.080 menit)
POLL_PRESET_MINUTES = {
    '1h': 60,
    '6h': 360,
    '12h': 720,
    '24h': 1440,
    '1d': 1440,
    '3d': 4320,
    '7d': 10080,
}


def _parse_poll_duration_minutes(duration_raw=None, duration_hours_raw=None, duration_minutes_raw=None) -> int:
    """Memvalidasi dan mengonversi durasi polling menjadi satuan menit (5 menit s/d 7 hari)."""
    if duration_minutes_raw is not None and str(duration_minutes_raw).strip() != '':
        if isinstance(duration_minutes_raw, bool):
            raise ValueError('Durasi polling tidak valid.')
        try:
            minutes = int(str(duration_minutes_raw).strip())
        except (TypeError, ValueError):
            raise ValueError('Durasi menit polling harus berupa angka bulat.')
        if minutes < POLL_MIN_DURATION_MINUTES or minutes > POLL_MAX_DURATION_MINUTES:
            raise ValueError('Durasi polling harus antara 5 menit hingga 7 hari.')
        return minutes

    if duration_hours_raw is not None and str(duration_hours_raw).strip() != '':
        if isinstance(duration_hours_raw, bool):
            raise ValueError('Durasi polling tidak valid.')
        try:
            hours = float(str(duration_hours_raw).strip())
        except (TypeError, ValueError):
            raise ValueError('Durasi jam polling harus berupa angka valid.')
        minutes = int(round(hours * 60))
        if hours <= 0 or minutes < POLL_MIN_DURATION_MINUTES or minutes > POLL_MAX_DURATION_MINUTES:
            raise ValueError('Durasi polling harus antara 5 menit hingga 7 hari.')
        return minutes

    if duration_raw is not None and str(duration_raw).strip() != '':
        key = str(duration_raw).strip().lower()
        if key in POLL_PRESET_MINUTES:
            return POLL_PRESET_MINUTES[key]
        if key.isdigit():
            minutes = int(key)
            if POLL_MIN_DURATION_MINUTES <= minutes <= POLL_MAX_DURATION_MINUTES:
                return minutes
        raise ValueError('Durasi polling tidak valid. Gunakan 1h, 6h, 12h, 24h, 3d, 7d, atau menit antara 5-10080.')

    return 1440  # Default 24 jam


def _validate_and_build_poll_data(question_raw, options_raw, duration_minutes: int, now_dt=None) -> dict:
    """Memvalidasi pertanyaan, opsi pilihan (2-6 opsi unik non-kosong), dan timestamp penutupan polling."""
    if not isinstance(question_raw, str) or not question_raw.strip():
        raise ValueError('Pertanyaan polling wajib diisi.')
    question_clean = question_raw.strip()
    if len(question_clean) > POLL_MAX_QUESTION_LEN:
        raise ValueError(f'Panjang pertanyaan polling maksimal {POLL_MAX_QUESTION_LEN} karakter.')

    if isinstance(options_raw, str):
        import json as _json
        try:
            options_raw = _json.loads(options_raw)
        except Exception:
            raise ValueError('Format opsi pilihan polling tidak valid.')

    if not isinstance(options_raw, list):
        raise ValueError('Daftar opsi pilihan polling harus berupa array.')

    if len(options_raw) < POLL_MIN_OPTIONS:
        raise ValueError(f'Polling membutuhkan minimal {POLL_MIN_OPTIONS} opsi pilihan.')
    if len(options_raw) > POLL_MAX_OPTIONS:
        raise ValueError(f'Polling maksimal memiliki {POLL_MAX_OPTIONS} opsi pilihan.')

    clean_options = []
    seen_normalized = set()
    for idx, item in enumerate(options_raw):
        text = item.get('text') if isinstance(item, dict) else item
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f'Opsi polling ke-{idx + 1} tidak boleh kosong.')
        text_clean = text.strip()
        if len(text_clean) > POLL_MAX_OPTION_LEN:
            raise ValueError(f'Panjang setiap opsi polling maksimal {POLL_MAX_OPTION_LEN} karakter.')
        normalized = re.sub(r'\s+', ' ', text_clean).lower()
        if normalized in seen_normalized:
            raise ValueError('Opsi pilihan polling tidak boleh duplikat.')
        seen_normalized.add(normalized)
        clean_options.append({
            'id': f'opt_{idx + 1}',
            'text': text_clean,
        })

    base_now = now_dt or datetime.now(timezone.utc)
    if base_now.tzinfo is None:
        base_now = base_now.replace(tzinfo=timezone.utc)
    ends_dt = base_now + timedelta(minutes=int(duration_minutes))

    return {
        'question': question_clean,
        'options': clean_options,
        'duration_minutes': int(duration_minutes),
        'created_at': base_now.isoformat(),
        'ends_at': ends_dt.isoformat(),
        'status': 'open',
    }


def _compute_poll_runtime_state(poll_raw: dict, now_dt=None) -> tuple:
    """Menentukan status aktual polling (open/closed) dan sisa detik secara server-side dari ends_at UTC."""
    now_utc = now_dt or datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    ends_dt = _parse_iso_dt((poll_raw or {}).get('ends_at', ''))
    if not ends_dt:
        return 'closed', True, 0
    if ends_dt.tzinfo is None:
        ends_dt = ends_dt.replace(tzinfo=timezone.utc)
    diff = (ends_dt - now_utc).total_seconds()
    if diff <= 0:
        return 'closed', True, 0
    return 'open', False, int(diff)


def _sync_closed_poll_status_and_notify(post_doc: dict, total_votes: int):
    """
    Memperbarui status polling menjadi 'closed' secara atomik di MongoDB dan mengirimkan
    notifikasi ringkasan penutupan satu kali (aman untuk multi-worker Gunicorn).
    """
    pid_obj = post_doc.get('_id')
    if isinstance(pid_obj, str) and ObjectId.is_valid(pid_obj):
        pid_obj = ObjectId(pid_obj)
    if not pid_obj:
        return
    pid_str = str(pid_obj)
    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        res = db.posts.update_one(
            {'_id': pid_obj, 'post_type': 'poll', 'poll.status': {'$ne': 'closed'}},
            {'$set': {'poll.status': 'closed', 'poll.closed_at': now_iso}}
        )
        if getattr(res, 'modified_count', 0) == 1:
            author = post_doc.get('username')
            if author:
                create_notification(
                    recipient=author,
                    actor='system',
                    notif_type='poll_closed',
                    post_id=pid_str,
                    message=f"Polling Anda telah berakhir dengan total {total_votes} suara."
                )
    except Exception:
        pass


def _build_enriched_poll_payload(
    post_doc: dict,
    vote_counts_map: dict,
    my_vote_option_id: str = None,
    current_username: str = None,
    now_dt=None,
    sync_closure: bool = False
) -> dict:
    """Membangun representasi payload polling lengkap dengan persentase akurat dan status server-side."""
    poll_raw = post_doc.get('poll') if isinstance(post_doc.get('poll'), dict) else {}
    raw_options = poll_raw.get('options') if isinstance(poll_raw.get('options'), list) else []

    status_str, is_closed, remaining_seconds = _compute_poll_runtime_state(poll_raw, now_dt=now_dt)

    counts = []
    valid_options = []
    for opt in raw_options:
        if not isinstance(opt, dict) or not opt.get('id'):
            continue
        oid = str(opt['id'])
        cnt = int((vote_counts_map or {}).get(oid, 0))
        counts.append(cnt)
        valid_options.append({'id': oid, 'text': opt.get('text', '')})

    total_votes = sum(counts)
    percentages = calculate_poll_percentages(counts)

    if sync_closure and is_closed and poll_raw.get('status') != 'closed':
        _sync_closed_poll_status_and_notify(post_doc, total_votes)

    enriched_options = []
    for opt, cnt, pct in zip(valid_options, counts, percentages):
        enriched_options.append({
            'id': opt['id'],
            'text': opt['text'],
            'votes': cnt,
            'percentage': pct,
        })

    is_owner = bool(current_username and post_doc.get('username') == current_username)
    can_vote = bool(current_username and not is_closed and not is_owner)

    return {
        'question': poll_raw.get('question') or post_doc.get('comment', ''),
        'options': enriched_options,
        'total_votes': total_votes,
        'duration_minutes': poll_raw.get('duration_minutes'),
        'created_at': poll_raw.get('created_at') or post_doc.get('date', ''),
        'ends_at': poll_raw.get('ends_at', ''),
        'status': status_str,
        'is_closed': is_closed,
        'remaining_seconds': remaining_seconds,
        'user_vote': my_vote_option_id,
        'has_voted': bool(my_vote_option_id),
        'is_owner': is_owner,
        'can_vote': can_vote,
    }


def _create_published_post(
    user_info: dict,
    comment_text: str,
    date_str: str = None,
    images_list: list = None,
    community: dict = None,
    privacy: str = 'public',
    post_type: str = None,
    poll_data: dict = None,
) -> dict:
    """
    Helper terpusat untuk memvalidasi dan membuat dokumen postingan publik/komunitas/polling di db.posts.
    Digunakan bersama oleh POST /posting, POST /api/polls, POST /api/communities/<id>/posts, dan POST /api/drafts/<draft_id>/publish.
    """
    comment_clean = (comment_text or '').strip() if isinstance(comment_text, str) else ''
    images_clean = list(images_list) if isinstance(images_list, list) else []

    if post_type == 'poll':
        if not isinstance(poll_data, dict):
            raise ValueError('Data polling tidak valid.')
        if not comment_clean:
            comment_clean = poll_data.get('question', '').strip()

    if not comment_clean and len(images_clean) == 0:
        raise ValueError('Isi postingan atau minimal satu gambar wajib diisi.')

    if len(comment_clean) > 5000:
        raise ValueError('Panjang postingan melebihi batas maksimal 5000 karakter.')

    if len(images_clean) > MAX_POST_IMAGES_COUNT:
        raise ValueError(f'Maksimal {MAX_POST_IMAGES_COUNT} gambar dalam satu postingan.')

    privacy_clean = privacy if privacy in ('public', 'followers', 'private') else 'public'
    final_date = date_str or _sw_utc_iso()
    tags = extract_hashtags(comment_clean)
    doc = {
        'username': user_info.get('username'),
        'profile_name': user_info.get('profile_name'),
        'profile_pic_real': user_info.get('profile_pic_real'),
        'comment': comment_clean,
        'date': final_date,
        'created_at': final_date,
        'updated_at': final_date,
        'published_at': final_date,
        'publication_status': 'published',
        'hashtags': tags,
        'images': images_clean,
        'privacy': privacy_clean,
    }
    if post_type == 'poll' and poll_data:
        doc['post_type'] = 'poll'
        doc['poll'] = poll_data
    if community:
        doc['community_id'] = str(community['_id'])
        doc['community_name'] = community.get('name', '')
        doc['community_slug'] = community.get('slug', '')
        doc['community_visibility'] = community.get('visibility', 'public')

    res = db.posts.insert_one(doc)
    doc['_id'] = res.inserted_id
    _sw_dispatch_notifications(doc, target_db=db, is_scheduled_origin=False)
    doc['_id'] = str(res.inserted_id)
    return doc


def _extract_poll_inputs_from_request(json_body=None, fallback_comment: str = ''):
    """
    Mengekstrak dan memvalidasi parameter polling dari JSON body atau multipart/form-data.
    Mengembalikan dict poll tervalidasi.
    """
    if json_body is not None:
        if 'question' in json_body or 'poll_question' in json_body:
            question_raw = json_body.get('question') if 'question' in json_body else json_body.get('poll_question')
        else:
            question_raw = fallback_comment

        options_raw = (
            json_body.get('options')
            if 'options' in json_body
            else json_body.get('poll_options')
        )
        duration_raw = json_body.get('duration') or json_body.get('poll_duration')
        duration_hours_raw = json_body.get('duration_hours') or json_body.get('poll_duration_hours')
        duration_minutes_raw = json_body.get('duration_minutes') or json_body.get('poll_duration_minutes')
    else:
        if 'question' in request.form or 'poll_question' in request.form:
            question_raw = request.form.get('question') if 'question' in request.form else request.form.get('poll_question')
        else:
            question_raw = fallback_comment

        options_raw = None
        for key in ('options', 'poll_options', 'options[]', 'poll_options[]'):
            vals = request.form.getlist(key)
            if vals:
                if len(vals) == 1 and vals[0].strip().startswith('['):
                    options_raw = vals[0].strip()
                else:
                    options_raw = vals
                break
        duration_raw = request.form.get('duration') or request.form.get('poll_duration')
        duration_hours_raw = request.form.get('duration_hours') or request.form.get('poll_duration_hours')
        duration_minutes_raw = request.form.get('duration_minutes') or request.form.get('poll_duration_minutes')

    duration_minutes = _parse_poll_duration_minutes(
        duration_raw=duration_raw,
        duration_hours_raw=duration_hours_raw,
        duration_minutes_raw=duration_minutes_raw,
    )
    return _validate_and_build_poll_data(question_raw, options_raw, duration_minutes)


def _create_poll_post_from_request(user_info: dict, override_community: dict = None):
    """Helper terpusat untuk memvalidasi dan menyimpan postingan polling dari JSON atau form-data."""
    json_body = request.get_json(silent=True) if request.is_json else None

    if json_body is not None:
        comment_receive = (json_body.get('comment') or json_body.get('comment_give') or '').strip()
        date_receive = json_body.get('date_give') or datetime.now(timezone.utc).isoformat()
        privacy_receive = (json_body.get('privacy') or json_body.get('privacy_give') or user_info.get('default_post_privacy') or 'public').strip().lower()
        community_id_raw = (json_body.get('community_id') or '').strip()
        community_slug_raw = (json_body.get('community_slug') or '').strip().lower()
    else:
        comment_receive = (request.form.get('comment_give') or request.form.get('comment') or '').strip()
        date_receive = request.form.get('date_give') or datetime.now(timezone.utc).isoformat()
        privacy_receive = (request.form.get('privacy_give') or request.form.get('privacy') or user_info.get('default_post_privacy') or 'public').strip().lower()
        community_id_raw = (request.form.get('community_id') or '').strip()
        community_slug_raw = (request.form.get('community_slug') or '').strip().lower()

    target_community = override_community
    if not target_community and (community_id_raw or community_slug_raw):
        if not hasattr(db, 'communities'):
            return jsonify({'result': 'fail', 'msg': 'Community module unavailable'}), 500
        if community_id_raw:
            if not ObjectId.is_valid(community_id_raw):
                return jsonify({'result': 'fail', 'msg': 'Invalid community ID format'}), 400
            target_community = db.communities.find_one({'_id': ObjectId(community_id_raw)})
        else:
            target_community = db.communities.find_one({'slug': community_slug_raw})
        if not target_community:
            return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404
        access_err = _check_community_posting_access(target_community, user_info.get('username'))
        if access_err:
            return access_err

    try:
        poll_data = _extract_poll_inputs_from_request(json_body=json_body, fallback_comment=comment_receive)
    except ValueError as err:
        return jsonify({'result': 'fail', 'msg': str(err)}), 400

    raw_files = []
    for key in ('images', 'images[]', 'file_give'):
        raw_files.extend(request.files.getlist(key))

    if len(raw_files) > MAX_POST_IMAGES_COUNT:
        return jsonify({
            'result': 'fail',
            'msg': f'Maksimal {MAX_POST_IMAGES_COUNT} gambar dalam satu postingan.'
        }), 400

    if len(comment_receive) > 5000:
        return jsonify({
            'result': 'fail',
            'msg': 'Panjang postingan melebihi batas maksimal 5000 karakter.'
        }), 400

    validated_payloads = []
    for file_item in raw_files:
        try:
            validated_payloads.append(validate_post_image_file(file_item))
        except ValueError as err:
            return jsonify({'result': 'fail', 'msg': str(err)}), 400

    saved_images = []
    try:
        for data_bytes, ext, mime_type, _size in validated_payloads:
            saved_images.append(save_post_image_file(data_bytes, ext, mime_type))

        created_doc = _create_published_post(
            user_info=user_info,
            comment_text=comment_receive or poll_data['question'],
            date_str=date_receive,
            images_list=saved_images,
            community=target_community,
            privacy=privacy_receive,
            post_type='poll',
            poll_data=poll_data,
        )
        enriched_list = enrich_posts_metadata([db.posts.find_one({'_id': ObjectId(created_doc['_id'])})], user_info.get('username'))
        return jsonify({
            'result': 'success',
            'msg': 'Polling berhasil dibuat',
            'post_id': created_doc['_id'],
            'post': enriched_list[0] if enriched_list else created_doc,
            'images': saved_images,
            'community_id': created_doc.get('community_id'),
        }), 201
    except ValueError as verr:
        for img in saved_images:
            safe_delete_post_image(img.get('filename'), check_db_refs=False)
        return jsonify({'result': 'fail', 'msg': str(verr)}), 400
    except Exception as exc:
        for img in saved_images:
            safe_delete_post_image(img.get('filename'), check_db_refs=False)
        return jsonify({'result': 'fail', 'msg': f'Gagal menyimpan polling: {exc}'}), 500


@app.route('/api/polls', methods=['POST'])
def create_poll_api():
    """Endpoint pembuatan postingan polling baru oleh pengguna terautentikasi."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    user_info = db.users.find_one({'username': payload.get('id')})
    if not user_info:
        return jsonify({'result': 'fail', 'msg': 'User profile not found'}), 404

    return _create_poll_post_from_request(user_info)


@app.route('/api/polls/<post_id>/vote', methods=['POST'])
def vote_poll_api(post_id):
    """
    Endpoint pemberian atau perubahan suara pada polling terbuka:
    - Memvalidasi autentikasi, akses postingan, kepemilikan, status aktif polling, dan ID opsi.
    - Menolak pemilik polling memilih pada polling miliknya sendiri.
    - Menggunakan operasi upsert atomik pada db.poll_votes (unique index poll_post_id + user_id).
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not post_id or not ObjectId.is_valid(post_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    post_doc = db.posts.find_one({'_id': ObjectId(post_id)})
    if not post_doc:
        return jsonify({'result': 'fail', 'msg': 'Post not found'}), 404

    if post_doc.get('post_type') != 'poll' or not isinstance(post_doc.get('poll'), dict):
        return jsonify({'result': 'fail', 'msg': 'Postingan ini bukan sebuah polling.'}), 400

    if not _user_can_access_post(post_doc, current_username):
        return jsonify({'result': 'fail', 'msg': 'Anda tidak memiliki akses ke polling ini.'}), 403

    if post_doc.get('username') == current_username:
        return jsonify({'result': 'fail', 'msg': 'Pemilik polling tidak dapat memberikan suara pada polling miliknya sendiri.'}), 403

    now_dt = datetime.now(timezone.utc)
    _, is_closed, _ = _compute_poll_runtime_state(post_doc.get('poll'), now_dt=now_dt)
    if is_closed:
        counts_map = batch_aggregate_poll_votes([post_id]).get(post_id, {})
        enriched_poll = _build_enriched_poll_payload(
            post_doc, counts_map, my_vote_option_id=None, current_username=current_username, now_dt=now_dt, sync_closure=True
        )
        return jsonify({
            'result': 'fail',
            'msg': 'Polling ini sudah berakhir dan ditutup.',
            'poll': enriched_poll,
        }), 400

    json_body = request.get_json(silent=True) if request.is_json else None
    option_id = (
        (json_body.get('option_id') or '') if json_body is not None else (request.form.get('option_id') or '')
    )
    if not isinstance(option_id, str) or not option_id.strip():
        return jsonify({'result': 'fail', 'msg': 'option_id wajib diisi.'}), 400
    option_id = option_id.strip()

    valid_option_ids = {
        str(opt.get('id'))
        for opt in (post_doc['poll'].get('options') or [])
        if isinstance(opt, dict) and opt.get('id')
    }
    if option_id not in valid_option_ids:
        return jsonify({'result': 'fail', 'msg': 'Opsi pilihan polling tidak valid.'}), 400

    existing_vote = db.poll_votes.find_one({'poll_post_id': post_id, 'user_id': current_username})
    now_iso = now_dt.isoformat()

    if existing_vote and existing_vote.get('option_id') == option_id:
        action = 'unchanged'
    elif existing_vote:
        db.poll_votes.update_one(
            {'poll_post_id': post_id, 'user_id': current_username},
            {'$set': {'option_id': option_id, 'updated_at': now_iso}}
        )
        action = 'changed'
    else:
        try:
            db.poll_votes.update_one(
                {'poll_post_id': post_id, 'user_id': current_username},
                {
                    '$set': {'option_id': option_id, 'updated_at': now_iso},
                    '$setOnInsert': {
                        'poll_post_id': post_id,
                        'user_id': current_username,
                        'created_at': now_iso,
                    }
                },
                upsert=True,
            )
            action = 'voted'
        except DuplicateKeyError:
            db.poll_votes.update_one(
                {'poll_post_id': post_id, 'user_id': current_username},
                {'$set': {'option_id': option_id, 'updated_at': now_iso}}
            )
            action = 'changed'

    if action == 'voted':
        create_notification(
            recipient=post_doc.get('username'),
            actor=current_username,
            notif_type='poll_vote',
            post_id=post_id,
        )

    counts_map = batch_aggregate_poll_votes([post_id]).get(post_id, {})
    enriched_poll = _build_enriched_poll_payload(
        post_doc, counts_map, my_vote_option_id=option_id, current_username=current_username, now_dt=now_dt
    )

    msg = 'Suara Anda berhasil dicatat.'
    if action == 'changed':
        msg = 'Pilihan suara Anda berhasil diubah.'
    elif action == 'unchanged':
        msg = 'Anda sudah memilih opsi ini.'

    return jsonify({
        'result': 'success',
        'msg': msg,
        'action': action,
        'post_id': post_id,
        'poll': enriched_poll,
    }), 200


@app.route('/api/polls/<post_id>/vote', methods=['DELETE'])
@app.route('/api/polls/<post_id>/unvote', methods=['POST'])
def remove_poll_vote_api(post_id):
    """Membatalkan suara pengguna yang sedang login pada polling yang masih terbuka."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not post_id or not ObjectId.is_valid(post_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    post_doc = db.posts.find_one({'_id': ObjectId(post_id)})
    if not post_doc:
        return jsonify({'result': 'fail', 'msg': 'Post not found'}), 404

    if post_doc.get('post_type') != 'poll' or not isinstance(post_doc.get('poll'), dict):
        return jsonify({'result': 'fail', 'msg': 'Postingan ini bukan sebuah polling.'}), 400

    if not _user_can_access_post(post_doc, current_username):
        return jsonify({'result': 'fail', 'msg': 'Anda tidak memiliki akses ke polling ini.'}), 403

    now_dt = datetime.now(timezone.utc)
    _, is_closed, _ = _compute_poll_runtime_state(post_doc.get('poll'), now_dt=now_dt)
    if is_closed:
        return jsonify({'result': 'fail', 'msg': 'Tidak dapat mencabut suara karena polling sudah berakhir.'}), 400

    del_res = db.poll_votes.delete_one({'poll_post_id': post_id, 'user_id': current_username})
    removed = getattr(del_res, 'deleted_count', 0) > 0
    if removed:
        cleanup_poll_vote_notification(post_doc.get('username'), current_username, post_id)

    counts_map = batch_aggregate_poll_votes([post_id]).get(post_id, {})
    enriched_poll = _build_enriched_poll_payload(
        post_doc, counts_map, my_vote_option_id=None, current_username=current_username, now_dt=now_dt
    )

    return jsonify({
        'result': 'success',
        'msg': 'Suara Anda berhasil dibatalkan.' if removed else 'Anda belum memberikan suara pada polling ini.',
        'removed': removed,
        'post_id': post_id,
        'poll': enriched_poll,
    }), 200


@app.route('/api/polls/<post_id>/results', methods=['GET'])
def get_poll_results_api(post_id):
    """Mengambil hasil agregasi polling terkini tanpa membocorkan identitas pemilih."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not post_id or not ObjectId.is_valid(post_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    post_doc = db.posts.find_one({'_id': ObjectId(post_id)})
    if not post_doc:
        return jsonify({'result': 'fail', 'msg': 'Post not found'}), 404

    if post_doc.get('post_type') != 'poll' or not isinstance(post_doc.get('poll'), dict):
        return jsonify({'result': 'fail', 'msg': 'Postingan ini bukan sebuah polling.'}), 400

    if not _user_can_access_post(post_doc, current_username):
        return jsonify({'result': 'fail', 'msg': 'Anda tidak memiliki akses ke hasil polling ini.'}), 403

    my_vote_doc = db.poll_votes.find_one({'poll_post_id': post_id, 'user_id': current_username}) if hasattr(db, 'poll_votes') else None
    my_opt = my_vote_doc.get('option_id') if my_vote_doc else None
    counts_map = batch_aggregate_poll_votes([post_id]).get(post_id, {})
    enriched_poll = _build_enriched_poll_payload(
        post_doc, counts_map, my_vote_option_id=my_opt, current_username=current_username, sync_closure=True
    )

    return jsonify({
        'result': 'success',
        'post_id': post_id,
        'poll': enriched_poll,
    }), 200


@app.route('/posting', methods=['POST'])
def posting():
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401
    try:
        payload = jwt.decode(
            token_receive,
            SECRET_KEY,
            algorithms=['HS256']
        )
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401

    user_info = db.users.find_one({'username': payload.get('id')})
    if not user_info:
        return jsonify({'result': 'fail', 'msg': 'User profile not found'}), 404

    # Jika postingan dikirim dalam mode polling, teruskan ke handler terpusat
    is_poll_req = (
        (request.form.get('post_type') or '').strip().lower() == 'poll'
        or any(k in request.form for k in ('poll_options', 'poll_options[]', 'options', 'options[]'))
    )
    if is_poll_req:
        return _create_poll_post_from_request(user_info)

    comment_receive = (request.form.get('comment_give') or request.form.get('comment') or '').strip()
    date_receive = request.form.get('date_give') or datetime.now(timezone.utc).isoformat()
    privacy_receive = (request.form.get('privacy_give') or request.form.get('privacy') or user_info.get('default_post_privacy') or 'public').strip().lower()

    # Cek target komunitas opsional (jika user memposting ke dalam Circle/Community)
    community_id_raw = (request.form.get('community_id') or '').strip()
    community_slug_raw = (request.form.get('community_slug') or '').strip().lower()
    target_community = None
    if community_id_raw or community_slug_raw:
        if not hasattr(db, 'communities'):
            return jsonify({'result': 'fail', 'msg': 'Community module unavailable'}), 500
        if community_id_raw:
            if not ObjectId.is_valid(community_id_raw):
                return jsonify({'result': 'fail', 'msg': 'Invalid community ID format'}), 400
            target_community = db.communities.find_one({'_id': ObjectId(community_id_raw)})
        else:
            target_community = db.communities.find_one({'slug': community_slug_raw})
        if not target_community:
            return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404
        access_err = _check_community_posting_access(target_community, user_info.get('username'))
        if access_err:
            return access_err

    raw_files = []
    for key in ('images', 'images[]', 'file_give'):
        raw_files.extend(request.files.getlist(key))

    if len(raw_files) > MAX_POST_IMAGES_COUNT:
        return jsonify({
            'result': 'fail',
            'msg': f'Maksimal {MAX_POST_IMAGES_COUNT} gambar dalam satu postingan.'
        }), 400

    if not comment_receive and len(raw_files) == 0:
        return jsonify({
            'result': 'fail',
            'msg': 'Isi postingan atau minimal satu gambar wajib diisi.'
        }), 400

    if len(comment_receive) > 5000:
        return jsonify({
            'result': 'fail',
            'msg': 'Panjang postingan melebihi batas maksimal 5000 karakter.'
        }), 400

    # Validasi seluruh gambar terlebih dahulu sebelum menulis file ke disk (atomik)
    validated_payloads = []
    for file_item in raw_files:
        try:
            validated_payloads.append(validate_post_image_file(file_item))
        except ValueError as err:
            return jsonify({'result': 'fail', 'msg': str(err)}), 400

    saved_images = []
    try:
        for data_bytes, ext, mime_type, _size in validated_payloads:
            saved_images.append(save_post_image_file(data_bytes, ext, mime_type))

        created_doc = _create_published_post(
            user_info=user_info,
            comment_text=comment_receive,
            date_str=date_receive,
            images_list=saved_images,
            community=target_community,
            privacy=privacy_receive,
        )
        return jsonify({
            'result': 'success',
            'msg': 'Posting successfull',
            'post_id': created_doc['_id'],
            'images': saved_images,
            'community_id': created_doc.get('community_id'),
        })
    except ValueError as verr:
        for img in saved_images:
            safe_delete_post_image(img.get('filename'), check_db_refs=False)
        return jsonify({'result': 'fail', 'msg': str(verr)}), 400
    except Exception as exc:
        # Rollback file yang sudah ditulis jika terjadi kegagalan simpan/database
        for img in saved_images:
            safe_delete_post_image(img.get('filename'), check_db_refs=False)
        return jsonify({
            'result': 'fail',
            'msg': f'Gagal menyimpan postingan: {exc}'
        }), 500    
    
    
def enrich_posts_metadata(posts, current_username, is_profile_view_for=None):
    """
    Memperkaya daftar dokumen post dengan:
    1. Batch comments count
    2. Batch reactions count (heart, stars, thumbs)
    3. Status reaksi pengguna saat ini (heart_by_me, stars_by_me, thumbs_by_me)
    4. Status bookmark pengguna saat ini (is_bookmarked)
    5. Status repost pengguna saat ini (repost_by_me)
    6. Batch repost count (count_repost)
    7. Hak akses kepemilikan postingan (is_mine)
    8. Indikator editan postingan (is_edited)
    9. Resolusi postingan asli untuk repost dan quote posts (original_post)
    """
    post_ids = [str(post['_id']) for post in posts]

    # Kumpulkan juga ID postingan asli dari postingan quote / repost
    orig_post_ids = [
        str(post['original_post_id'])
        for post in posts
        if post.get('original_post_id') and ObjectId.is_valid(post.get('original_post_id'))
    ]
    all_query_ids = list(set(post_ids + orig_post_ids))

    comment_counts = {}
    heart_counts = {}
    stars_counts = {}
    thumbs_counts = {}
    repost_counts = {}
    my_hearts = set()
    my_stars = set()
    my_thumbs = set()
    my_bookmarks = set()
    my_collection_map = {}
    my_feedback_map = {}
    my_reposts = set()
    orig_posts_map = {}
    poll_votes_map = {}
    my_poll_votes = {}

    if all_query_ids:
        # 1. Ambil dokumen postingan asli untuk repost dan quote
        if orig_post_ids:
            orig_obj_ids = [ObjectId(pid) for pid in set(orig_post_ids)]
            for op in db.posts.find({'_id': {'$in': orig_obj_ids}}):
                orig_posts_map[str(op['_id'])] = op

        # 1b. Batch agregasi suara polling (baik post utama maupun post asli pada repost/quote)
        poll_ids_to_fetch = list({
            str(p['_id']) for p in (list(posts) + list(orig_posts_map.values()))
            if p.get('post_type') == 'poll'
        })
        if poll_ids_to_fetch and hasattr(db, 'poll_votes'):
            poll_votes_map = batch_aggregate_poll_votes(poll_ids_to_fetch)
            if current_username:
                for pv in db.poll_votes.find({'poll_post_id': {'$in': poll_ids_to_fetch}, 'user_id': current_username}):
                    my_poll_votes[str(pv.get('poll_post_id', ''))] = pv.get('option_id')

        # 2. Batch count komentar
        pipeline_comments = [
            {'$match': {'post_id': {'$in': all_query_ids}}},
            {'$group': {'_id': '$post_id', 'count': {'$sum': 1}}}
        ]
        for item in db.comments.aggregate(pipeline_comments):
            comment_counts[item['_id']] = item['count']

        # 3. Batch count reactions
        for item in db.likes.aggregate([
            {'$match': {'post_id': {'$in': all_query_ids}, 'type': 'heart'}},
            {'$group': {'_id': '$post_id', 'count': {'$sum': 1}}}
        ]):
            heart_counts[item['_id']] = item['count']

        for item in db.stars.aggregate([
            {'$match': {'post_id': {'$in': all_query_ids}, 'type': 'stars'}},
            {'$group': {'_id': '$post_id', 'count': {'$sum': 1}}}
        ]):
            stars_counts[item['_id']] = item['count']

        for item in db.thumbs.aggregate([
            {'$match': {'post_id': {'$in': all_query_ids}, 'type': 'thumbs'}},
            {'$group': {'_id': '$post_id', 'count': {'$sum': 1}}}
        ]):
            thumbs_counts[item['_id']] = item['count']

        # 4. Batch count reposts
        for item in db.posts.aggregate([
            {'$match': {'original_post_id': {'$in': all_query_ids}, 'post_type': 'repost'}},
            {'$group': {'_id': '$original_post_id', 'count': {'$sum': 1}}}
        ]):
            repost_counts[item['_id']] = item['count']

        # 5. Status pengguna saat ini
        if current_username:
            my_hearts = set(db.likes.distinct('post_id', {
                'post_id': {'$in': all_query_ids},
                'type': 'heart',
                'username': current_username
            }))
            my_stars = set(db.stars.distinct('post_id', {
                'post_id': {'$in': all_query_ids},
                'type': 'stars',
                'username': current_username
            }))
            my_thumbs = set(db.thumbs.distinct('post_id', {
                'post_id': {'$in': all_query_ids},
                'type': 'thumbs',
                'username': current_username
            }))
            my_bookmarks = set(db.bookmarks.distinct('post_id', {
                'post_id': {'$in': all_query_ids},
                'username': current_username
            }))
            if hasattr(db, 'bookmark_collection_items'):
                for item in db.bookmark_collection_items.find({
                    'post_id': {'$in': all_query_ids},
                    'owner_id': current_username,
                }):
                    pid_k = item.get('post_id')
                    cid_v = item.get('collection_id')
                    if pid_k and cid_v:
                        my_collection_map.setdefault(pid_k, []).append(cid_v)
            if hasattr(db, 'feed_feedback'):
                for fb in db.feed_feedback.find({
                    'post_id': {'$in': all_query_ids},
                    'user_id': current_username,
                }):
                    pid_k = fb.get('post_id')
                    ftype = fb.get('feedback_type')
                    if pid_k and ftype:
                        my_feedback_map[pid_k] = ftype
            my_reposts = set(db.posts.distinct('original_post_id', {
                'original_post_id': {'$in': all_query_ids},
                'post_type': 'repost',
                'username': current_username
            }))

    # Enrich original posts map first so nested objects have full counts
    for opid, op in orig_posts_map.items():
        op['_id'] = opid
        op['count_heart'] = heart_counts.get(opid, 0)
        op['heart_by_me'] = opid in my_hearts
        op['count_stars'] = stars_counts.get(opid, 0)
        op['stars_by_me'] = opid in my_stars
        op['count_thumbs'] = thumbs_counts.get(opid, 0)
        op['thumbs_by_me'] = opid in my_thumbs
        op['count_comments'] = comment_counts.get(opid, 0)
        op['count_repost'] = repost_counts.get(opid, 0)
        op['repost_by_me'] = opid in my_reposts
        op['is_bookmarked'] = opid in my_bookmarks
        op['bookmark_collection_ids'] = my_collection_map.get(opid, [])
        op['is_mine'] = (op.get('username') == current_username)
        op['is_edited'] = bool(op.get('is_edited', False))
        op['edited_at'] = (op.get('edited_at') or op.get('updated_at')) if op['is_edited'] else None
        op['edit_count'] = int(op.get('edit_count') or 0) if op['is_edited'] else 0
        op['images'] = op.get('images') if isinstance(op.get('images'), list) else []
        if op.get('post_type') == 'poll' and isinstance(op.get('poll'), dict):
            op['poll'] = _build_enriched_poll_payload(
                op,
                poll_votes_map.get(opid, {}),
                my_vote_option_id=my_poll_votes.get(opid),
                current_username=current_username,
                sync_closure=True,
            )

    mod_comm_ids = set()
    if current_username and posts:
        comm_ids_in_batch = list({str(p.get('community_id')) for p in posts if p.get('community_id')})
        if comm_ids_in_batch and hasattr(db, 'community_members'):
            for cm in db.community_members.find({'community_id': {'$in': comm_ids_in_batch}, 'user_id': current_username}):
                if cm.get('role') in COMMUNITY_MOD_ROLES:
                    mod_comm_ids.add(str(cm.get('community_id')))
        if comm_ids_in_batch and hasattr(db, 'communities'):
            valid_cids = [ObjectId(c) for c in comm_ids_in_batch if ObjectId.is_valid(c)]
            if valid_cids:
                for cdoc in db.communities.find({'_id': {'$in': valid_cids}, 'creator_id': current_username}, {'_id': 1}):
                    mod_comm_ids.add(str(cdoc['_id']))

    for post in posts:
        pid = str(post['_id'])
        post['_id'] = pid
        post['post_type'] = post.get('post_type', 'original')
        post['count_heart'] = heart_counts.get(pid, 0)
        post['heart_by_me'] = pid in my_hearts
        post['count_stars'] = stars_counts.get(pid, 0)
        post['stars_by_me'] = pid in my_stars
        post['count_thumbs'] = thumbs_counts.get(pid, 0)
        post['thumbs_by_me'] = pid in my_thumbs
        post['count_comments'] = comment_counts.get(pid, 0)
        post['count_repost'] = repost_counts.get(pid, 0)
        post['repost_by_me'] = pid in my_reposts
        post['is_bookmarked'] = pid in my_bookmarks
        post['bookmark_collection_ids'] = my_collection_map.get(pid, [])
        post['feed_feedback'] = my_feedback_map.get(pid)
        post['is_mine'] = (post.get('username') == current_username)
        post['is_edited'] = bool(post.get('is_edited', False))
        post['edited_at'] = (post.get('edited_at') or post.get('updated_at')) if post['is_edited'] else None
        post['edit_count'] = int(post.get('edit_count') or 0) if post['is_edited'] else 0
        post['is_pinned'] = bool(post.get('is_pinned', False))
        post['pinned_at'] = post.get('pinned_at') if post['is_pinned'] else None
        post['pinned_by'] = post.get('pinned_by') if post['is_pinned'] else None
        post_cid = str(post.get('community_id')) if post.get('community_id') else None
        post['can_moderate_community'] = bool(post_cid and post_cid in mod_comm_ids)
        post['images'] = post.get('images') if isinstance(post.get('images'), list) else []
        post['hashtags'] = post.get('hashtags') if ('hashtags' in post and post.get('hashtags') is not None) else extract_hashtags(post.get('comment', ''))
        if post.get('post_type') == 'poll' and isinstance(post.get('poll'), dict):
            post['poll'] = _build_enriched_poll_payload(
                post,
                poll_votes_map.get(pid, {}),
                my_vote_option_id=my_poll_votes.get(pid),
                current_username=current_username,
                sync_closure=True,
            )

        if post.get('original_post_id'):
            orig_id = str(post['original_post_id'])
            if orig_id in orig_posts_map:
                post['original_post'] = dict(orig_posts_map[orig_id])
            else:
                post['original_post'] = {'_id': orig_id, 'is_deleted': True}
        else:
            post['original_post'] = None

    # Filter konsistensi visibilitas untuk akun yang diblokir & di-mute
    if current_username:
        blocked_related = get_all_blocked_relation_usernames(current_username)
        muted_users = set(get_muted_usernames(current_username))
        cleaned_posts = []
        for post in posts:
            p_author = post.get('username')
            # Jika author postingan ini diblokir / memblokir, lewati
            if p_author in blocked_related:
                continue

            # Jika author di-mute, hanya sembunyikan jika BUKAN sedang melihat profil spesifik author tersebut
            if p_author in muted_users and p_author != is_profile_view_for:
                continue

            # Pemeriksaan hak akses postingan (Post Privacy, Account Privacy, Status Deaktif, Komunitas)
            if not _user_can_access_post(post, current_username):
                continue

            # Jika merupakan repost, periksa author postingan asli
            if post.get('post_type') == 'repost':
                orig_p = post.get('original_post')
                if orig_p:
                    orig_author = orig_p.get('username')
                    if orig_author in blocked_related or (orig_author in muted_users and orig_author != is_profile_view_for):
                        continue
            # Jika merupakan quote, samarkan konten asli jika author asli diblokir
            elif post.get('post_type') == 'quote':
                orig_p = post.get('original_post')
                if orig_p and orig_p.get('username') in blocked_related:
                    post['original_post'] = {'_id': orig_p.get('_id'), 'is_deleted': True}

            cleaned_posts.append(post)
        posts = cleaned_posts

    return posts


VALID_FEED_MODES = ('following', 'recommended', 'latest')
VALID_FEED_FEEDBACK_TYPES = ('hide', 'not_interested', 'more_like_this')
MAX_FEED_TOPICS_COUNT = 30
MAX_FEED_KEYWORDS_COUNT = 30
MAX_REDUCED_ACCOUNTS_COUNT = 50


def _get_user_feed_preferences(username: str) -> dict:
    """Mengambil preferensi feed tervalidasi milik pengguna (tidak pernah diekspos secara publik)."""
    user_doc = db.users.find_one(
        {'username': username},
        {'feed_mode': 1, 'preferred_topics': 1, 'muted_topics': 1, 'muted_keywords': 1, 'reduced_accounts': 1, 'feed_preferences_updated_at': 1},
    ) or {}
    raw_mode = (user_doc.get('feed_mode') or '').strip().lower()
    explicit_mode = raw_mode if raw_mode in VALID_FEED_MODES else None
    return {
        'feed_mode': explicit_mode or 'following',
        'explicit_mode': explicit_mode,
        'preferred_topics': list(user_doc.get('preferred_topics') or []),
        'muted_topics': list(user_doc.get('muted_topics') or []),
        'muted_keywords': list(user_doc.get('muted_keywords') or []),
        'reduced_accounts': list(user_doc.get('reduced_accounts') or []),
        'updated_at': user_doc.get('feed_preferences_updated_at') or '',
    }


def _get_user_feed_feedback_signals(username: str) -> dict:
    """Mengumpulkan sinyal feedback pengguna dari db.feed_feedback dalam satu query efisien."""
    signals = {
        'hide_ids': set(),
        'not_interested_ids': set(),
        'more_like_this_ids': set(),
        'more_tags': defaultdict(int),
        'more_authors': defaultdict(int),
        'less_tags': defaultdict(int),
        'less_authors': defaultdict(int),
    }
    if not username or not hasattr(db, 'feed_feedback'):
        return signals

    for fb in db.feed_feedback.find({'user_id': username}).sort([('updated_at', -1), ('_id', -1)]).limit(500):
        pid = fb.get('post_id')
        ftype = fb.get('feedback_type')
        author = (fb.get('post_author') or '').strip().lower()
        tags = fb.get('post_hashtags') if isinstance(fb.get('post_hashtags'), list) else []
        if not pid or ftype not in VALID_FEED_FEEDBACK_TYPES:
            continue
        if ftype == 'hide':
            signals['hide_ids'].add(pid)
        elif ftype == 'not_interested':
            signals['not_interested_ids'].add(pid)
            if author:
                signals['less_authors'][author] += 1
            for t in tags:
                tl = str(t or '').strip().lower().lstrip('#')
                if tl:
                    signals['less_tags'][tl] += 1
        elif ftype == 'more_like_this':
            signals['more_like_this_ids'].add(pid)
            if author:
                signals['more_authors'][author] += 1
            for t in tags:
                tl = str(t or '').strip().lower().lstrip('#')
                if tl:
                    signals['more_tags'][tl] += 1
    return signals


def _post_matches_muted_keywords(post_doc: dict, muted_keywords: list) -> bool:
    if not muted_keywords or not post_doc:
        return False
    text = (post_doc.get('comment') or '').lower()
    if any(kw in text for kw in muted_keywords if kw):
        return True
    orig = post_doc.get('original_post')
    if isinstance(orig, dict):
        otext = (orig.get('comment') or '').lower()
        if any(kw in otext for kw in muted_keywords if kw):
            return True
    return False


def _batch_feed_ranking_engagement(post_ids: list) -> dict:
    """Batch query jumlah reaksi, komentar, dan repost untuk ranking Recommended tanpa N+1 query."""
    stats = {pid: {'reactions': 0, 'comments': 0, 'reposts': 0} for pid in post_ids}
    if not post_ids:
        return stats

    for coll in (db.likes, db.stars, db.thumbs):
        for r in coll.find({'post_id': {'$in': post_ids}}, {'post_id': 1}):
            pid = r.get('post_id')
            if pid in stats:
                stats[pid]['reactions'] += 1

    for c in db.comments.find({'post_id': {'$in': post_ids}}, {'post_id': 1}):
        pid = c.get('post_id')
        if pid in stats:
            stats[pid]['comments'] += 1

    for sp in db.posts.find({'original_post_id': {'$in': post_ids}, 'post_type': 'repost'}, {'original_post_id': 1}):
        pid = sp.get('original_post_id')
        if pid in stats:
            stats[pid]['reposts'] += 1

    return stats


def _encode_rec_cursor(score: float, date_str: str, pid: str) -> str:
    raw = json.dumps({'s': round(float(score), 6), 'd': str(date_str), 'id': str(pid)}, separators=(',', ':'))
    token = base64.urlsafe_b64encode(raw.encode('utf-8')).decode('ascii')
    return f"rec_{token}"


def _decode_rec_cursor(cursor_str: str):
    if not cursor_str or not cursor_str.startswith('rec_'):
        return None
    try:
        raw = base64.urlsafe_b64decode(cursor_str[4:].encode('ascii')).decode('utf-8')
        data = json.loads(raw)
        if not isinstance(data, dict) or 's' not in data or 'd' not in data or 'id' not in data:
            return None
        return float(data['s']), str(data['d']), str(data['id'])
    except Exception:
        return None


def _score_recommended_post(post_doc: dict, prefs: dict, signals: dict, following_set: set, eng_stats: dict, now_dt: datetime):
    """
    Menghitung skor deterministik & penjelasan transparan untuk mode Recommended:
    - Sinyal follow (+3.0)
    - Sinyal topik pilihan (+4.0 per tag, maks +8.0)
    - Sinyal feedback positif 'more_like_this' (+2.5 tag / +1.5 author)
    - Penalti feedback 'not_interested' (-12.0 tepat di post ini, -3.0 tag, -2.5 author) & reduced_accounts (-5.0)
    - Engagement seimbang logaritmik log1p(...) * 1.2 (maks +5.0 agar konten populer tidak memonopoli)
    - Peluruhan waktu (recency decay +6.0 / (1 + jam/12))
    Tidak pernah menggunakan DM maupun atribut pribadi sensitif.
    """
    pid = str(post_doc['_id'])
    author = (post_doc.get('username') or '').strip()
    author_low = author.lower()
    tags = post_doc.get('hashtags') if isinstance(post_doc.get('hashtags'), list) else extract_hashtags(post_doc.get('comment', ''))
    tag_set = {str(t or '').strip().lower().lstrip('#') for t in tags if t}

    preferred_set = set(prefs.get('preferred_topics') or [])
    reduced_set = set(prefs.get('reduced_accounts') or [])

    score = 0.0
    contributions = []

    # 1. Sinyal akun yang diikuti
    is_followed = author in following_set
    if is_followed:
        score += 3.0
        contributions.append((3.0, f"Karena Anda mengikuti @{author}"))

    # 2. Sinyal topik pilihan user
    matched_pref_tags = sorted(tag_set & preferred_set)
    if matched_pref_tags:
        topic_pts = min(8.0, 4.0 * len(matched_pref_tags))
        score += topic_pts
        contributions.append((topic_pts, f"Berdasarkan topik pilihan Anda: #{matched_pref_tags[0]}"))

    # 3. Sinyal feedback positif ('more_like_this')
    pos_pts = 0.0
    pos_tag_match = None
    for t in sorted(tag_set):
        if signals['more_tags'].get(t, 0) > 0:
            pos_pts += 2.5
            pos_tag_match = pos_tag_match or t
    if signals['more_authors'].get(author_low, 0) > 0:
        pos_pts += 1.5
    if pid in signals['more_like_this_ids']:
        pos_pts += 2.0
    if pos_pts > 0:
        pos_pts = min(6.0, pos_pts)
        score += pos_pts
        reason = f"Serupa dengan topik yang Anda sukai (#{pos_tag_match})" if pos_tag_match else "Serupa dengan postingan yang Anda pilih"
        contributions.append((pos_pts, reason))

    # 4. Sinyal feedback negatif ('not_interested' & reduced_accounts)
    if pid in signals['not_interested_ids']:
        score -= 12.0
    neg_tag_cnt = sum(1 for t in tag_set if signals['less_tags'].get(t, 0) > 0)
    if neg_tag_cnt:
        score -= min(6.0, 3.0 * neg_tag_cnt)
    if signals['less_authors'].get(author_low, 0) > 0:
        score -= 2.5
    if author_low in reduced_set:
        score -= 5.0

    # 5. Engagement seimbang (logarithmic cap supaya satu post viral tidak mendominasi terus-menerus)
    estats = eng_stats.get(pid) or {'reactions': 0, 'comments': 0, 'reposts': 0}
    weighted_eng = estats['reactions'] * 1.0 + estats['comments'] * 1.5 + estats['reposts'] * 1.5
    eng_pts = min(5.0, math.log1p(weighted_eng) * 1.2)
    score += eng_pts
    if eng_pts >= 1.5:
        if is_followed:
            contributions.append((eng_pts + 0.1, "Populer di antara akun yang Anda ikuti"))
        else:
            contributions.append((eng_pts, "Populer dan aktif didiskusikan"))

    # 6. Recency decay
    post_dt = _parse_iso_dt(post_doc.get('date', ''))
    hours_age = 12.0
    if post_dt:
        if post_dt.tzinfo is None:
            post_dt = post_dt.replace(tzinfo=timezone.utc)
        hours_age = max(0.0, (now_dt - post_dt).total_seconds() / 3600.0)
    recency_pts = 6.0 / (1.0 + (hours_age / 12.0))
    if hours_age > 72.0:
        recency_pts -= min(4.0, (hours_age - 72.0) / 72.0)
    score += recency_pts

    contributions.sort(key=lambda x: x[0], reverse=True)
    explanation = contributions[0][1] if contributions else "Postingan terbaru di Sweeter"
    return round(score, 6), explanation


@app.route('/get_posts', methods=['GET'])
def get_posts():
    """
    Endpoint pengambilan feed postingan dengan dukungan:
    1. Mode feed: following | recommended | latest (explore alias) & persistensi feed_mode user
    2. Profile feed (username_give=<username>)
    3. Penyaringan sisi server: blokir, mute akun, hidden posts, muted topics, muted keywords, privat, scheduled
    4. Keyset Cursor Pagination tanpa duplikasi antar halaman
    """
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    try:
        payload = jwt.decode(
            token_receive,
            SECRET_KEY,
            algorithms=['HS256']
        )
        current_username = payload.get('id')
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401

    # 1. Parsing & validasi parameter
    username_receive = (request.args.get('username_give') or request.args.get('username') or '').strip()
    raw_tab = (request.args.get('tab') or request.args.get('mode') or '').lower().strip()
    cursor = request.args.get('cursor', '').strip()
    limit_raw = request.args.get('limit', '20').strip()

    try:
        limit = int(limit_raw)
        if limit <= 0 or limit > 50:
            limit = 20
    except ValueError:
        return jsonify({'result': 'fail', 'msg': 'Invalid limit parameter'}), 400

    # 2. Penentuan filter keamanan, privasi, preferensi konten & feedback user
    visibility_filter = _private_post_visibility_filter(current_username)
    blocked_related = get_all_blocked_relation_usernames(current_username)
    muted_users = set(get_muted_usernames(current_username))
    excluded_authors = blocked_related | muted_users

    prefs = _get_user_feed_preferences(current_username)
    if raw_tab:
        tab = raw_tab
    elif not username_receive and prefs.get('explicit_mode'):
        tab = prefs['explicit_mode']
    else:
        tab = ''

    signals = _get_user_feed_feedback_signals(current_username) if not username_receive else None
    hidden_ids = list(signals['hide_ids']) if signals else []
    hidden_oids = [ObjectId(x) for x in hidden_ids if ObjectId.is_valid(x)]
    muted_topics = prefs.get('muted_topics') or []
    muted_keywords = prefs.get('muted_keywords') or []

    def _apply_content_controls_to_query(q_dict: dict) -> dict:
        clauses = [q_dict]
        if hidden_oids:
            clauses.append({'_id': {'$nin': hidden_oids}})
            clauses.append({'original_post_id': {'$nin': hidden_ids}})
        if muted_topics:
            clauses.append({'hashtags': {'$nin': muted_topics}})
        return {'$and': clauses} if len(clauses) > 1 else q_dict

    if username_receive:
        # Mode Profil: jika terdapat relasi block, isolasi postingan (jangan tampilkan)
        if has_block_relation(current_username, username_receive):
            return jsonify({
                'result': 'success',
                'msg': 'Postingan tidak tersedia karena pembatasan blokir',
                'posts': [],
                'next_cursor': None,
                'has_more': False,
                'tab': 'profile'
            }), 200

        if is_account_deactivated(username_receive):
            return jsonify({
                'result': 'success',
                'msg': 'Akun ini sedang dinonaktifkan',
                'posts': [],
                'next_cursor': None,
                'has_more': False,
                'tab': 'profile'
            }), 200

        if is_private_account(username_receive) and (current_username != username_receive) and not is_following(current_username, username_receive):
            return jsonify({
                'result': 'success',
                'msg': 'Akun ini bersifat privat. Ikuti akun ini untuk melihat postingannya.',
                'posts': [],
                'is_private_locked': True,
                'next_cursor': None,
                'has_more': False,
                'tab': 'profile'
            }), 200

        if current_username != username_receive:
            query = {
                '$and': [
                    {'username': username_receive},
                    {'$or': [
                        {'privacy': {'$in': ['public', 'followers']}},
                        {'privacy': {'$exists': False}}
                    ]},
                    visibility_filter
                ]
            }
        else:
            query = {'$and': [{'username': username_receive}, visibility_filter]}

    elif tab in ('recommended', 'for_you'):
        # Mode Recommended: kandidat gabungan dari following + publik yang boleh diakses
        following_users = db.follows.distinct('following', {'follower': current_username})
        following_set = set(following_users)
        deactivated_users = set(db.users.distinct('username', {'is_deactivated': True}))
        suspended_users = set(db.users.distinct('username', {'is_suspended': True}))
        private_users = set(db.users.distinct('username', {'is_private': True}))

        # Kumpulan author privat yang tetap boleh dilihat karena sudah di-follow
        allowed_authors_full = [u for u in ([current_username] + following_users) if u not in (excluded_authors | deactivated_users | suspended_users)]
        public_excluded = excluded_authors | deactivated_users | suspended_users | private_users

        access_or = []
        if allowed_authors_full:
            access_or.append({
                '$and': [
                    {'username': {'$in': allowed_authors_full}},
                    {'$or': [
                        {'username': current_username},
                        {'privacy': {'$in': ['public', 'followers']}},
                        {'privacy': {'$exists': False}},
                    ]},
                ]
            })
        pub_branch = {'$or': [{'privacy': 'public'}, {'privacy': {'$exists': False}}]}
        if public_excluded:
            access_or.append({'$and': [{'username': {'$nin': list(public_excluded)}}, pub_branch]})
        else:
            access_or.append(pub_branch)

        base_rec_q = {'$and': [{'$or': access_or}, visibility_filter, PUBLISHED_POST_FILTER]}
        base_rec_q = _apply_content_controls_to_query(base_rec_q)

        # Validasi cursor recommended lebih dulu agar cursor korup ditolak 400
        rec_cursor_tuple = None
        if cursor:
            rec_cursor_tuple = _decode_rec_cursor(cursor)
            if rec_cursor_tuple is None:
                return jsonify({'result': 'fail', 'msg': 'Invalid cursor parameter'}), 400

        candidates = list(db.posts.find(base_rec_q).sort([('date', -1), ('_id', -1)]).limit(150))
        if muted_keywords:
            candidates = [p for p in candidates if not _post_matches_muted_keywords(p, muted_keywords)]

        now_dt = datetime.now(timezone.utc)
        cand_ids = [str(p['_id']) for p in candidates]
        eng_stats = _batch_feed_ranking_engagement(cand_ids)

        scored = []
        reasons_map = {}
        scores_map = {}
        for p in candidates:
            pid = str(p['_id'])
            sc, reason = _score_recommended_post(p, prefs, signals, following_set, eng_stats, now_dt)
            p_date = str(p.get('date') or '')
            key_tuple = (sc, p_date, pid)
            if rec_cursor_tuple is not None and key_tuple >= rec_cursor_tuple:
                continue
            scored.append((key_tuple, p))
            reasons_map[pid] = reason
            scores_map[pid] = sc

        scored.sort(key=lambda pair: pair[0], reverse=True)
        page_pairs = scored[:limit]
        page_docs = [pair[1] for pair in page_pairs]
        enriched = enrich_posts_metadata(page_docs, current_username)
        for ep in enriched:
            pid = str(ep.get('_id', ''))
            ep['recommendation_reason'] = reasons_map.get(pid, 'Postingan pilihan untuk Anda')
            ep['recommendation_score'] = scores_map.get(pid)

        has_more = len(scored) > limit
        next_cursor = None
        if has_more and page_pairs:
            last_tuple = page_pairs[-1][0]
            next_cursor = _encode_rec_cursor(last_tuple[0], last_tuple[1], last_tuple[2])

        return jsonify({
            'result': 'success',
            'msg': 'Successfully fetched recommended posts',
            'posts': enriched,
            'next_cursor': next_cursor,
            'has_more': has_more,
            'is_private_locked': False,
            'tab': 'recommended'
        }), 200

    elif tab in ('following', 'timeline'):
        deactivated_users = set(db.users.distinct('username', {'is_deactivated': True}))
        following_users = db.follows.distinct('following', {'follower': current_username})
        allowed_authors = [u for u in ([current_username] + following_users) if u not in (excluded_authors | deactivated_users)]
        timeline_privacy_filter = {
            '$or': [
                {'username': current_username},
                {'privacy': {'$in': ['public', 'followers']}},
                {'privacy': {'$exists': False}}
            ]
        }
        query = {'$and': [{'username': {'$in': allowed_authors}}, timeline_privacy_filter, visibility_filter]}
        query = _apply_content_controls_to_query(query)
    else:
        # Mode Latest / Explore / Default
        private_users = set(db.users.distinct('username', {'is_private': True}))
        deactivated_users = set(db.users.distinct('username', {'is_deactivated': True}))
        explore_excluded = excluded_authors | private_users | deactivated_users
        public_privacy_filter = {'$or': [{'privacy': 'public'}, {'privacy': {'$exists': False}}]}
        if explore_excluded:
            query = {'$and': [{'username': {'$nin': list(explore_excluded)}}, public_privacy_filter, visibility_filter]}
        else:
            query = {'$and': [public_privacy_filter, visibility_filter]}
        query = _apply_content_controls_to_query(query)

    # Pastikan postingan terjadwal / gagal / dibatalkan tidak pernah bocor ke feed sebelum dipublikasikan
    query = {'$and': [query, PUBLISHED_POST_FILTER]}

    # 3. Penanganan Cursor Pagination (Keyset Pagination)
    if cursor:
        if ObjectId.is_valid(cursor):
            anchor_post = db.posts.find_one({'_id': ObjectId(cursor)})
            if not anchor_post:
                return jsonify({'result': 'fail', 'msg': 'Cursor not found'}), 404
            cursor_date = anchor_post.get('date', '')
            cursor_id = anchor_post['_id']
            pagination_filter = {
                '$or': [
                    {'date': {'$lt': cursor_date}},
                    {'date': cursor_date, '_id': {'$lt': cursor_id}}
                ]
            }
            query = {'$and': [query, pagination_filter]} if query else pagination_filter
        elif cursor.count('-') >= 2 or cursor.count('.') >= 2:
            pagination_filter = {'date': {'$lt': cursor}}
            query = {'$and': [query, pagination_filter]} if query else pagination_filter
        else:
            return jsonify({'result': 'fail', 'msg': 'Invalid cursor parameter'}), 400

    # 4. Eksekusi query kronologis dengan filter keyword aman tanpa merusak pagination
    if not username_receive and muted_keywords:
        fetch_cap = min(max(limit * 3, 25), 100)
        scanned = list(db.posts.find(query).sort([('date', -1), ('_id', -1)]).limit(fetch_cap))
        collected = []
        last_scanned_id = None
        for doc in scanned:
            if len(collected) >= limit + 1:
                break
            last_scanned_id = doc['_id']
            if _post_matches_muted_keywords(doc, muted_keywords):
                continue
            collected.append(doc)
        has_more = len(collected) > limit or (len(scanned) == fetch_cap)
        posts = collected[:limit]
        next_cursor = str(posts[-1]['_id']) if (has_more and posts) else (str(last_scanned_id) if (len(scanned) == fetch_cap and last_scanned_id) else None)
    else:
        posts = list(db.posts.find(query).sort([('date', -1), ('_id', -1)]).limit(limit))
        has_more = (len(posts) == limit)
        next_cursor = str(posts[-1]['_id']) if has_more else None

    # 5. Memperkaya metadata postingan tanpa N+1 query loop
    posts = enrich_posts_metadata(posts, current_username, is_profile_view_for=username_receive)

    resolved_tab_label = 'profile' if username_receive else (tab or 'explore')
    return jsonify({
        'result': 'success',
        'msg': 'Successfully fetched posts',
        'posts': posts,
        'next_cursor': next_cursor,
        'has_more': has_more,
        'is_private_locked': False,
        'tab': resolved_tab_label
    }), 200    
    
    
@app.route('/update_like' , methods=['POST'])
def update_like():
    token_receive = request.cookies.get('mytoken')
    try:
        payload = jwt.decode(
            token_receive,
            SECRET_KEY,
            algorithms=['HS256']
        )
        user_info = db.users.find_one({'username' : payload.get('id')})
        post_id_receive = request.form.get('post_id_give')
        type_receive = request.form.get('type_give')
        action_receive = request.form.get('action_give')
        if post_id_receive and ObjectId.is_valid(post_id_receive):
            target_post_check = db.posts.find_one({'_id': ObjectId(post_id_receive)})
            if target_post_check and not _user_can_access_post(target_post_check, user_info.get('username') if user_info else None):
                return jsonify({'result': 'fail', 'msg': 'Anda tidak memiliki akses ke postingan komunitas privat ini.'}), 403
        doc = {
            'post_id' : post_id_receive,
            'username' : user_info.get('username'),
            'type' : type_receive,
        }
        now_rx = datetime.now(timezone.utc).isoformat()
        if action_receive == 'like':
            db.likes.insert_one({**doc, 'created_at': now_rx})
        else:
            db.likes.delete_one(doc) 
            
        if action_receive == 'stars':
            db.stars.insert_one({**doc, 'created_at': now_rx})
        else:
            db.stars.delete_one(doc) 
            
        if action_receive == 'thumbs':
            db.thumbs.insert_one({**doc, 'created_at': now_rx})
        else:
            db.thumbs.delete_one(doc) 

        # Notifikasi reaksi (like/stars/thumbs)
        if action_receive in ['like', 'stars', 'thumbs']:
            if post_id_receive and ObjectId.is_valid(post_id_receive):
                target_post = db.posts.find_one({'_id': ObjectId(post_id_receive)})
                if target_post and target_post.get('username') != user_info.get('username'):
                    create_notification(
                        recipient=target_post.get('username'),
                        actor=user_info.get('username'),
                        notif_type='reaction',
                        post_id=post_id_receive,
                        action_type=type_receive
                    ) 
        
        count = db.likes.count_documents({
            'post_id' : post_id_receive,
            'type' : type_receive
        }) 
        count_stars = db.stars.count_documents({ 
            'post_id' : post_id_receive,
            'type' : type_receive
        }) 
        count_thumbs = db.thumbs.count_documents({ 
            'post_id' : post_id_receive,
            'type' : type_receive
        }) 
        
        return jsonify({
            'result' : 'success',
            'msg' :'updated!',
            'count' : count,
            'count_stars' : count_stars,
            'count_thumbs' : count_thumbs
        })
           
               
        
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return redirect(url_for('home'))    


# ==========================================
# COMMENT & REPLY SYSTEM API ENDPOINTS
# ==========================================

@app.route('/create_comment', methods=['POST'])
def create_comment():
    """
    Membuat komentar utama atau balasan (reply/nested reply) pada postingan.
    Mengautentikasi pengguna melalui JWT pada cookie 'mytoken'.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({
            'result': 'fail',
            'msg': 'Authentication token is missing, expired, or invalid'
        }), 401

    username = payload.get('id')
    user_info = db.users.find_one({'username': username})
    if not user_info:
        return jsonify({
            'result': 'fail',
            'msg': 'User profile not found'
        }), 404

    post_id_receive = request.form.get('post_id_give', '').strip()
    content_receive = request.form.get('content_give', '').strip()
    parent_id_receive = request.form.get('parent_comment_id_give')
    if parent_id_receive is not None:
        parent_id_receive = parent_id_receive.strip()
        if parent_id_receive == '' or parent_id_receive.lower() == 'null':
            parent_id_receive = None

    # 1. Validasi format dan keberadaan post_id
    if not post_id_receive or not ObjectId.is_valid(post_id_receive):
        return jsonify({
            'result': 'fail',
            'msg': 'Invalid post ID format'
        }), 400

    target_post = db.posts.find_one({'_id': ObjectId(post_id_receive)})
    if not target_post:
        return jsonify({
            'result': 'fail',
            'msg': 'Target post not found'
        }), 404

    if not _user_can_access_post(target_post, username):
        return jsonify({
            'result': 'fail',
            'msg': 'Anda tidak memiliki akses ke postingan ini.'
        }), 403

    if has_block_relation(username, target_post.get('username')):
        return jsonify({
            'result': 'fail',
            'msg': 'Cannot comment on this post due to block restrictions'
        }), 403

    # 2. Validasi konten komentar
    if not content_receive:
        return jsonify({
            'result': 'fail',
            'msg': 'Comment content cannot be empty'
        }), 400

    if len(content_receive) > 2000:
        return jsonify({
            'result': 'fail',
            'msg': 'Comment content exceeds maximum length of 2000 characters'
        }), 400

    # 3. Validasi parent_comment_id jika merupakan reply
    parent_comment_id = None
    if parent_id_receive:
        if not ObjectId.is_valid(parent_id_receive):
            return jsonify({
                'result': 'fail',
                'msg': 'Invalid parent comment ID format'
            }), 400

        parent_comment = db.comments.find_one({'_id': ObjectId(parent_id_receive)})
        if not parent_comment:
            return jsonify({
                'result': 'fail',
                'msg': 'Parent comment not found'
            }), 404

        # Pastikan komentar induk berasal dari postingan yang sama
        if str(parent_comment.get('post_id')) != str(post_id_receive):
            return jsonify({
                'result': 'fail',
                'msg': 'Parent comment does not belong to the specified post'
            }), 400

        if has_block_relation(username, parent_comment.get('username')):
            return jsonify({
                'result': 'fail',
                'msg': 'Cannot reply to this comment due to block restrictions'
            }), 403

        parent_comment_id = str(parent_comment['_id'])

    # 4. Buat dokumen komentar baru
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    doc = {
        'post_id': str(post_id_receive),
        'parent_comment_id': parent_comment_id,
        'username': username,
        'profile_name': user_info.get('profile_name', username),
        'profile_pic_real': user_info.get('profile_pic_real', 'profile_pics/profile_placeholder.png'),
        'content': content_receive,
        'created_at': now_iso,
        'updated_at': None,
        'is_deleted': False
    }

    result = db.comments.insert_one(doc)
    doc['_id'] = str(result.inserted_id)
    doc['is_mine'] = True

    # Notifikasi untuk komentar dan balasan
    new_comment_id = doc['_id']
    post_author = target_post.get('username')

    if parent_comment_id:
        parent_author = parent_comment.get('username')
        if parent_author and parent_author != username:
            create_notification(
                recipient=parent_author,
                actor=username,
                notif_type='reply',
                post_id=str(post_id_receive),
                comment_id=new_comment_id
            )
        if post_author and post_author != username and post_author != parent_author:
            create_notification(
                recipient=post_author,
                actor=username,
                notif_type='comment',
                post_id=str(post_id_receive),
                comment_id=new_comment_id
            )
    else:
        if post_author and post_author != username:
            create_notification(
                recipient=post_author,
                actor=username,
                notif_type='comment',
                post_id=str(post_id_receive),
                comment_id=new_comment_id
            )

    doc['reaction_count'] = 0
    doc['reaction_counts'] = {}
    doc['my_reaction'] = None
    doc['has_reacted'] = False

    return jsonify({
        'result': 'success',
        'msg': 'Comment created successfully',
        'comment': doc
    }), 201


@app.route('/get_comments', methods=['GET'])
def get_comments():
    """
    Mengambil seluruh komentar dari suatu postingan, diurutkan kronologis.
    Memeriksa token JWT untuk menentukan flag 'is_mine' serta metadata reaksi batch.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({
            'result': 'fail',
            'msg': 'Authentication token is missing, expired, or invalid'
        }), 401

    current_user = payload.get('id')
    post_id_receive = request.args.get('post_id_give', '').strip()

    # 1. Validasi format dan keberadaan post_id
    if not post_id_receive or not ObjectId.is_valid(post_id_receive):
        return jsonify({
            'result': 'fail',
            'msg': 'Invalid post ID format'
        }), 400

    target_post = db.posts.find_one({'_id': ObjectId(post_id_receive)})
    if not target_post:
        return jsonify({
            'result': 'fail',
            'msg': 'Target post not found'
        }), 404

    if not _user_can_access_post(target_post, current_user):
        return jsonify({
            'result': 'fail',
            'msg': 'Anda tidak memiliki akses ke postingan komunitas privat ini.'
        }), 403

    # 2. Ambil komentar terurut ascending berdasarkan waktu pembuatan (sembunyikan dari pengguna yang diblokir)
    blocked_related = get_all_blocked_relation_usernames(current_user) if current_user else set()
    raw_comments = [
        c for c in db.comments.find({'post_id': str(post_id_receive)}).sort('created_at', 1)
        if c.get('username') not in blocked_related
    ]

    # Batch aggregation reaksi komentar & reply (mencegah N+1 query)
    active_cids = [str(c['_id']) for c in raw_comments if not c.get('is_deleted', False)]
    reactions_map = _batch_comment_reactions_metadata(active_cids, current_user, blocked_users=blocked_related)

    comm_id = str(target_post.get('community_id')) if target_post.get('community_id') else None
    can_moderate_comm = bool(comm_id and current_user and _can_moderate_community(comm_id, current_user))

    comments_list = []
    for c in raw_comments:
        cid = str(c['_id'])
        is_deleted = bool(c.get('is_deleted', False))
        deleted_by_mod = bool(c.get('deleted_by_moderator', False))
        is_mine = (c.get('username') == current_user)
        # Sembunyikan konten asli jika komentar telah dihapus (soft delete)
        if is_deleted:
            content_display = "[Komentar ini dihapus oleh moderator komunitas]" if deleted_by_mod else "[Komentar ini telah dihapus oleh pengguna]"
        else:
            content_display = c.get('content', '')

        rx_meta = (
            {'reaction_count': 0, 'reaction_counts': {}, 'my_reaction': None, 'has_reacted': False}
            if is_deleted
            else reactions_map.get(cid, {'reaction_count': 0, 'reaction_counts': {}, 'my_reaction': None, 'has_reacted': False})
        )

        comments_list.append({
            '_id': cid,
            'post_id': str(c.get('post_id')),
            'parent_comment_id': str(c.get('parent_comment_id')) if c.get('parent_comment_id') else None,
            'username': c.get('username'),
            'profile_name': c.get('profile_name'),
            'profile_pic_real': c.get('profile_pic_real'),
            'content': content_display,
            'created_at': c.get('created_at'),
            'updated_at': c.get('updated_at'),
            'is_deleted': is_deleted,
            'deleted_by_moderator': deleted_by_mod,
            'moderation_reason': c.get('moderation_reason') if (is_deleted and deleted_by_mod) else None,
            'is_mine': is_mine,
            'can_moderate': can_moderate_comm,
            'reaction_count': rx_meta['reaction_count'],
            'reaction_counts': rx_meta['reaction_counts'],
            'my_reaction': rx_meta['my_reaction'],
            'has_reacted': rx_meta['has_reacted'],
        })

    return jsonify({
        'result': 'success',
        'msg': 'Comments fetched successfully',
        'comments': comments_list,
        'can_moderate_community': can_moderate_comm,
        'community_id': comm_id,
    }), 200


@app.route('/delete_comment', methods=['POST'])
def delete_comment():
    """
    Menghapus komentar milik pengguna aktif menggunakan soft delete (is_deleted: True).
    Mempertahankan integritas relasi nested reply serta membersihkan reaksi terkait.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({
            'result': 'fail',
            'msg': 'Authentication token is missing, expired, or invalid'
        }), 401

    current_user = payload.get('id')
    comment_id_receive = request.form.get('comment_id_give', '').strip()

    # 1. Validasi comment_id
    if not comment_id_receive or not ObjectId.is_valid(comment_id_receive):
        return jsonify({
            'result': 'fail',
            'msg': 'Invalid comment ID format'
        }), 400

    comment = db.comments.find_one({'_id': ObjectId(comment_id_receive)})
    if not comment:
        return jsonify({
            'result': 'fail',
            'msg': 'Comment not found'
        }), 404

    # 2. Otorisasi kepemilikan komentar
    if comment.get('username') != current_user:
        return jsonify({
            'result': 'fail',
            'msg': 'You do not have permission to delete this comment'
        }), 403

    # 3. Cek apakah sudah pernah dihapus
    if comment.get('is_deleted', False):
        return jsonify({
            'result': 'fail',
            'msg': 'Comment is already deleted'
        }), 400

    # 4. Soft delete & bersihkan reaksi komentar + notifikasi reaksinya
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    db.comments.update_one(
        {'_id': ObjectId(comment_id_receive)},
        {
            '$set': {
                'is_deleted': True,
                'content': '[Komentar ini telah dihapus oleh pengguna]',
                'updated_at': now_iso
            }
        }
    )
    if hasattr(db, 'comment_reactions'):
        db.comment_reactions.delete_many({'target_id': str(comment_id_receive)})
    cleanup_notifications_for_comment(comment_id_receive)

    return jsonify({
        'result': 'success',
        'msg': 'Comment deleted successfully'
    }), 200


@app.route('/about',methods=['GET'])
def about():
    return render_template('about.html')
    
@app.route('/secret',methods=['GET'])
def secret():
    token_receive = request.cookies.get('mytoken')
    try:
        payload = jwt.decode(
            token_receive,
            SECRET_KEY,
            algorithms=['HS256']
        )
        user_info = db.users.find_one({'username': payload.get('id')})
        return render_template('secret.html' , user_info=user_info)
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return redirect(url_for('home'))  


# ==========================================
# FOLLOW & UNFOLLOW SUBSYSTEM (SWEETER V2)
# ==========================================

def _extract_target_username(param_username=None):
    """Mengekstrak target username dari route parameter, JSON body, atau form-data."""
    if param_username and isinstance(param_username, str) and param_username.strip():
        return param_username.strip()

    if request.is_json:
        json_data = request.get_json(silent=True) or {}
        val = json_data.get('target_username') or json_data.get('target_username_give')
        if val and isinstance(val, str) and val.strip():
            return val.strip()

    form_val = request.form.get('target_username_give') or request.form.get('target_username')
    if form_val and isinstance(form_val, str) and form_val.strip():
        return form_val.strip()

    arg_val = request.args.get('target_username') or request.args.get('target_username_give')
    if arg_val and isinstance(arg_val, str) and arg_val.strip():
        return arg_val.strip()

    return None


@app.route('/api/follow', methods=['POST'])
@app.route('/api/users/<target_username>/follow', methods=['POST'])
def follow_user(target_username=None):
    """
    Endpoint untuk mengikuti (follow) pengguna lain.
    Menerima target_username via URL parameter, JSON, atau form-data.
    """
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401

    target = _extract_target_username(target_username)
    if not target:
        return jsonify({'result': 'fail', 'msg': 'Target username is required'}), 400

    # Aturan 1: Tidak dapat mengikuti diri sendiri
    if current_username == target:
        return jsonify({'result': 'fail', 'msg': 'You cannot follow yourself'}), 400

    # Aturan 2: Target user harus terdaftar di db.users
    target_user = db.users.find_one({'username': target})
    if not target_user:
        return jsonify({'result': 'fail', 'msg': 'User not found'}), 404

    # Aturan 3: Cegah follow jika terdapat relasi block
    if has_block_relation(current_username, target):
        return jsonify({
            'result': 'fail',
            'msg': 'Cannot follow this user due to block restrictions'
        }), 403

    # Aturan 4: Jika target adalah akun privat, alihkan ke sistem Follow Request
    if target_user.get('is_private') is True:
        already_following = db.follows.find_one({'follower': current_username, 'following': target})
        if already_following:
            follower_count = db.follows.count_documents({'following': target})
            following_count = db.follows.count_documents({'follower': current_username})
            return jsonify({
                'result': 'fail',
                'msg': 'You are already following this user',
                'is_following': True,
                'is_requested': False,
                'follower_count': follower_count,
                'following_count': following_count
            }), 409

        existing_req = db.follow_requests.find_one({
            'requester': current_username,
            'target': target,
            'status': 'pending'
        })
        if existing_req:
            follower_count = db.follows.count_documents({'following': target})
            following_count = db.follows.count_documents({'follower': current_username})
            return jsonify({
                'result': 'fail',
                'msg': 'Permintaan mengikuti sudah dikirim dan sedang menunggu persetujuan.',
                'is_following': False,
                'is_requested': True,
                'follower_count': follower_count,
                'following_count': following_count
            }), 409

        now_iso = datetime.now(timezone.utc).isoformat()
        db.follow_requests.update_one(
            {'requester': current_username, 'target': target},
            {
                '$set': {
                    'status': 'pending',
                    'updated_at': now_iso
                },
                '$setOnInsert': {
                    'created_at': now_iso
                }
            },
            upsert=True
        )

        create_notification(
            recipient=target,
            actor=current_username,
            notif_type='follow_request'
        )

        follower_count = db.follows.count_documents({'following': target})
        following_count = db.follows.count_documents({'follower': current_username})
        return jsonify({
            'result': 'success',
            'msg': f'Permintaan mengikuti telah dikirim ke @{target}',
            'is_following': False,
            'is_requested': True,
            'follower_count': follower_count,
            'following_count': following_count
        }), 200

    # Aturan 5: Cegah duplicate follow (race-safe & idempotent)
    existing = db.follows.find_one({'follower': current_username, 'following': target})
    if existing:
        follower_count = db.follows.count_documents({'following': target})
        following_count = db.follows.count_documents({'follower': current_username})
        return jsonify({
            'result': 'fail',
            'msg': 'You are already following this user',
            'is_following': True,
            'is_requested': False,
            'follower_count': follower_count,
            'following_count': following_count
        }), 409

    now = datetime.now(timezone.utc).isoformat()
    try:
        db.follows.insert_one({
            'follower': current_username,
            'following': target,
            'created_at': now
        })
    except DuplicateKeyError:
        follower_count = db.follows.count_documents({'following': target})
        following_count = db.follows.count_documents({'follower': current_username})
        return jsonify({
            'result': 'fail',
            'msg': 'You are already following this user',
            'is_following': True,
            'is_requested': False,
            'follower_count': follower_count,
            'following_count': following_count
        }), 409

    follower_count = db.follows.count_documents({'following': target})
    following_count = db.follows.count_documents({'follower': current_username})

    # Notifikasi follow
    create_notification(
        recipient=target,
        actor=current_username,
        notif_type='follow'
    )

    return jsonify({
        'result': 'success',
        'msg': f'Successfully followed {target}',
        'is_following': True,
        'is_requested': False,
        'follower_count': follower_count,
        'following_count': following_count
    }), 200


@app.route('/api/unfollow', methods=['POST'])
@app.route('/api/users/<target_username>/unfollow', methods=['POST'])
def unfollow_user(target_username=None):
    """
    Endpoint untuk berhenti mengikuti (unfollow) pengguna lain.
    Idempotent & aman meskipun relasi follow belum pernah ada.
    """
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401

    target = _extract_target_username(target_username)
    if not target:
        return jsonify({'result': 'fail', 'msg': 'Target username is required'}), 400

    if current_username == target:
        return jsonify({'result': 'fail', 'msg': 'You cannot unfollow yourself'}), 400

    # Hapus relasi follow secara aman dan batalkan permintaan follow jika ada
    db.follows.delete_one({'follower': current_username, 'following': target})
    db.follow_requests.delete_many({'requester': current_username, 'target': target})

    follower_count = db.follows.count_documents({'following': target})
    following_count = db.follows.count_documents({'follower': current_username})

    return jsonify({
        'result': 'success',
        'msg': f'Successfully unfollowed {target}',
        'is_following': False,
        'follower_count': follower_count,
        'following_count': following_count
    }), 200


@app.route('/api/follow_status', methods=['GET'])
def follow_status():
    """
    Memeriksa status follow antara pengguna saat ini dan target username.
    """
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401

    target = _extract_target_username()
    if not target:
        return jsonify({'result': 'fail', 'msg': 'Target username is required'}), 400

    target_user = db.users.find_one({'username': target})
    if not target_user:
        return jsonify({'result': 'fail', 'msg': 'User not found'}), 404

    is_following = bool(db.follows.find_one({'follower': current_username, 'following': target}))
    has_requested = has_pending_follow_request(current_username, target)
    is_private_val = is_private_account(target)
    follower_count = db.follows.count_documents({'following': target})
    following_count = db.follows.count_documents({'follower': target})

    return jsonify({
        'result': 'success',
        'target_username': target,
        'is_following': is_following,
        'is_requested': has_requested,
        'is_private': is_private_val,
        'follower_count': follower_count,
        'following_count': following_count
    }), 200


@app.route('/api/users/<username>/followers', methods=['GET'])
def get_user_followers_api(username):
    """
    API JSON untuk mengambil daftar akun yang mengikuti pengguna tertentu.
    """
    target_user = db.users.find_one({'username': username})
    if not target_user:
        return jsonify({'result': 'fail', 'msg': 'User not found'}), 404

    # Identifikasi current_user jika ada cookie mytoken
    token_receive = request.cookies.get('mytoken')
    current_username = None
    if token_receive:
        try:
            payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
            current_username = payload.get('id')
        except Exception:
            current_username = None

    if current_username and has_block_relation(current_username, username):
        return jsonify({'result': 'fail', 'msg': 'Cannot access followers list due to block restrictions'}), 403

    if target_user.get('is_private') and current_username != username:
        is_following_target = bool(current_username and is_following(current_username, username))
        if not is_following_target and not is_admin_user(current_username):
            return jsonify({'result': 'fail', 'msg': 'This account is private. Follow to view followers.'}), 403

    blocked_related = get_all_blocked_relation_usernames(current_username) if current_username else set()
    follow_docs = list(db.follows.find({'following': username}).sort('created_at', -1))
    follower_usernames = [d['follower'] for d in follow_docs if d['follower'] not in blocked_related]

    user_docs = {
        u['username']: u
        for u in db.users.find({'username': {'$in': follower_usernames}}, {'password': 0})
    }

    # Kumpulkan akun yang diikuti oleh current_user untuk penanda status is_following
    my_followings = set()
    if current_username:
        my_follow_docs = db.follows.find({
            'follower': current_username,
            'following': {'$in': follower_usernames}
        })
        my_followings = {f['following'] for f in my_follow_docs}

    followers_list = []
    for uname in follower_usernames:
        u = user_docs.get(uname)
        if u:
            followers_list.append({
                'username': u.get('username'),
                'profile_name': u.get('profile_name', u.get('username')),
                'profile_pic_real': u.get('profile_pic_real', 'profile_pics/profile_placeholder.png'),
                'profile_info': u.get('profile_info', ''),
                'is_following': uname in my_followings,
                'is_self': (uname == current_username)
            })

    return jsonify({
        'result': 'success',
        'username': username,
        'total': len(followers_list),
        'users': followers_list
    }), 200


@app.route('/api/users/<username>/following', methods=['GET'])
def get_user_following_api(username):
    """
    API JSON untuk mengambil daftar akun yang diikuti oleh pengguna tertentu.
    """
    target_user = db.users.find_one({'username': username})
    if not target_user:
        return jsonify({'result': 'fail', 'msg': 'User not found'}), 404

    token_receive = request.cookies.get('mytoken')
    current_username = None
    if token_receive:
        try:
            payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
            current_username = payload.get('id')
        except Exception:
            current_username = None

    if current_username and has_block_relation(current_username, username):
        return jsonify({'result': 'fail', 'msg': 'Cannot access following list due to block restrictions'}), 403

    if target_user.get('is_private') and current_username != username:
        is_following_target = bool(current_username and is_following(current_username, username))
        if not is_following_target and not is_admin_user(current_username):
            return jsonify({'result': 'fail', 'msg': 'This account is private. Follow to view following.'}), 403

    blocked_related = get_all_blocked_relation_usernames(current_username) if current_username else set()
    follow_docs = list(db.follows.find({'follower': username}).sort('created_at', -1))
    following_usernames = [d['following'] for d in follow_docs if d['following'] not in blocked_related]

    user_docs = {
        u['username']: u
        for u in db.users.find({'username': {'$in': following_usernames}}, {'password': 0})
    }

    my_followings = set()
    if current_username:
        my_follow_docs = db.follows.find({
            'follower': current_username,
            'following': {'$in': following_usernames}
        })
        my_followings = {f['following'] for f in my_follow_docs}

    following_list = []
    for uname in following_usernames:
        u = user_docs.get(uname)
        if u:
            following_list.append({
                'username': u.get('username'),
                'profile_name': u.get('profile_name', u.get('username')),
                'profile_pic_real': u.get('profile_pic_real', 'profile_pics/profile_placeholder.png'),
                'profile_info': u.get('profile_info', ''),
                'is_following': uname in my_followings,
                'is_self': (uname == current_username)
            })

    return jsonify({
        'result': 'success',
        'username': username,
        'total': len(following_list),
        'users': following_list
    }), 200


@app.route('/user/<username>/followers', methods=['GET'])
def user_followers_page(username):
    """Halaman daftar pengikut (followers) seorang pengguna."""
    token_receive = request.cookies.get('mytoken')
    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
        current_user = db.users.find_one({'username': current_username}, {'_id': False})
        user_info = db.users.find_one({'username': username}, {'_id': False})
        if not user_info:
            return render_template('404.html', username=username, current_user=current_user), 404

        if has_block_relation(current_username, username):
            return redirect(url_for('user', username=username))

        follower_count = db.follows.count_documents({'following': username})
        following_count = db.follows.count_documents({'follower': username})
        is_following = bool(db.follows.find_one({'follower': current_username, 'following': username}))

        return render_template(
            'user_follows.html',
            user_info=user_info,
            current_user=current_user,
            status=(username == current_username),
            active_tab='followers',
            follower_count=follower_count,
            following_count=following_count,
            is_following=is_following
        )
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return redirect(url_for('home'))


@app.route('/user/<username>/following', methods=['GET'])
def user_following_page(username):
    """Halaman daftar akun yang diikuti (following) oleh seorang pengguna."""
    token_receive = request.cookies.get('mytoken')
    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
        current_user = db.users.find_one({'username': current_username}, {'_id': False})
        user_info = db.users.find_one({'username': username}, {'_id': False})
        if not user_info:
            return render_template('404.html', username=username, current_user=current_user), 404

        if has_block_relation(current_username, username):
            return redirect(url_for('user', username=username))

        follower_count = db.follows.count_documents({'following': username})
        following_count = db.follows.count_documents({'follower': username})
        is_following = bool(db.follows.find_one({'follower': current_username, 'following': username}))

        return render_template(
            'user_follows.html',
            user_info=user_info,
            current_user=current_user,
            status=(username == current_username),
            active_tab='following',
            follower_count=follower_count,
            following_count=following_count,
            is_following=is_following
        )
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return redirect(url_for('home'))  


# ==========================================
# FOLLOW REQUESTS SUBSYSTEM
# ==========================================

@app.route('/api/follow_requests', methods=['GET'])
def get_incoming_follow_requests():
    """
    Mengambil daftar permintaan follow masuk untuk akun pengguna saat ini (yang berstatus 'pending').
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    req_docs = list(db.follow_requests.find({'target': current_username, 'status': 'pending'}).sort('created_at', -1))
    requester_names = [r['requester'] for r in req_docs]

    user_docs = {
        u['username']: u
        for u in db.users.find({'username': {'$in': requester_names}}, {'password': 0})
    }

    requests_list = []
    for r in req_docs:
        uname = r['requester']
        u = user_docs.get(uname)
        requests_list.append({
            'id': str(r['_id']),
            'requester': uname,
            'profile_name': u.get('profile_name', uname) if u else uname,
            'profile_pic_real': u.get('profile_pic_real', 'profile_pics/profile_placeholder.png') if u else 'profile_pics/profile_placeholder.png',
            'profile_info': u.get('profile_info', '') if u else '',
            'created_at': r.get('created_at', '')
        })

    return jsonify({
        'result': 'success',
        'total': len(requests_list),
        'requests': requests_list,
        'follow_requests': requests_list
    }), 200


@app.route('/api/follow_requests/<requester_username>/accept', methods=['POST'])
def accept_follow_request(requester_username):
    """
    Menyetujui permintaan follow dari requester_username.
    Membuat relasi di db.follows dan mengirimkan notifikasi.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    req = db.follow_requests.find_one({
        'requester': requester_username,
        'target': current_username,
        'status': 'pending'
    })
    if not req:
        return jsonify({'result': 'fail', 'msg': 'Permintaan follow tidak ditemukan atau sudah diproses'}), 404

    db.follow_requests.delete_one({'_id': req['_id']})

    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        db.follows.insert_one({
            'follower': requester_username,
            'following': current_username,
            'created_at': now_iso
        })
    except DuplicateKeyError:
        pass

    create_notification(
        recipient=requester_username,
        actor=current_username,
        notif_type='follow_request_accepted'
    )

    follower_count = db.follows.count_documents({'following': current_username})
    return jsonify({
        'result': 'success',
        'msg': f'Permintaan mengikuti dari @{requester_username} telah disetujui',
        'follower_count': follower_count
    }), 200


@app.route('/api/follow_requests/<requester_username>/reject', methods=['POST'])
def reject_follow_request(requester_username):
    """
    Menolak permintaan follow dari requester_username.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    req = db.follow_requests.find_one({
        'requester': requester_username,
        'target': current_username,
        'status': 'pending'
    })
    if not req:
        return jsonify({'result': 'fail', 'msg': 'Permintaan follow tidak ditemukan atau sudah diproses'}), 404

    db.follow_requests.delete_one({'_id': req['_id']})

    return jsonify({
        'result': 'success',
        'msg': f'Permintaan mengikuti dari @{requester_username} telah ditolak'
    }), 200


@app.route('/api/follow_requests/<target_username>/cancel', methods=['POST'])
@app.route('/api/follow_requests/cancel', methods=['POST'])
def cancel_follow_request(target_username=None):
    """
    Membatalkan permintaan follow yang telah dikirim oleh pengguna saat ini kepada target.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    target = _extract_target_username(target_username)
    if not target:
        return jsonify({'result': 'fail', 'msg': 'Target username is required'}), 400

    db.follow_requests.delete_many({
        'requester': current_username,
        'target': target,
        'status': 'pending'
    })

    db.notifications.delete_many({
        'recipient': target,
        'actor': current_username,
        'type': 'follow_request'
    })

    follower_count = db.follows.count_documents({'following': target})
    following_count = db.follows.count_documents({'follower': current_username})

    return jsonify({
        'result': 'success',
        'msg': f'Permintaan mengikuti ke @{target} telah dibatalkan',
        'is_requested': False,
        'is_following': False,
        'follower_count': follower_count,
        'following_count': following_count
    }), 200


@app.route('/api/followers/<follower_username>/remove', methods=['POST'])
def remove_follower(follower_username):
    """
    Menghapus follower dari akun pengguna saat ini (mencabut akses terhadap konten privat).
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not follower_username:
        return jsonify({'result': 'fail', 'msg': 'Follower username is required'}), 400

    db.follows.delete_one({'follower': follower_username, 'following': current_username})
    follower_count = db.follows.count_documents({'following': current_username})

    return jsonify({
        'result': 'success',
        'msg': f'@{follower_username} telah dihapus dari daftar pengikut Anda',
        'follower_count': follower_count
    }), 200


# ==========================================
# ACCOUNT & PRIVACY SETTINGS SUBSYSTEM
# ==========================================

EMAIL_REGEX = re.compile(r'^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$')
USERNAME_REGEX = re.compile(r'^[a-zA-Z0-9_]{3,30}$')
RESERVED_USERNAMES = {'admin', 'settings', 'login', 'logout', 'sign_in', 'sign_out', 'sign_up', 'api', 'about', 'explore', 'notifications', 'community', 'communities', 'blocked', 'muted'}


@app.route('/settings', methods=['GET'])
def settings_page():
    """Halaman Pengaturan Akun, Privasi, Keamanan, dan Manajemen Akun."""
    payload = get_current_user_from_token()
    if not payload:
        return redirect(url_for('login'))

    current_username = payload.get('id')
    user_info = db.users.find_one({'username': current_username}, {'password': 0})
    if not user_info:
        return redirect(url_for('login'))

    unread_count = get_unread_count(current_username)
    is_admin = is_admin_user(current_username)
    pending_requests_count = get_pending_follow_requests_count(current_username)

    return render_template(
        'settings.html',
        user_info=user_info,
        unread_count=unread_count,
        is_admin=is_admin,
        pending_requests_count=pending_requests_count
    )


@app.route('/api/account/settings', methods=['GET'])
def get_account_settings_api():
    """Mengambil data pengaturan akun dan privasi saat ini bagi pengguna yang login."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    user_doc = db.users.find_one({'username': current_username}, {'password': 0})
    if not user_doc:
        return jsonify({'result': 'fail', 'msg': 'User not found'}), 404

    return jsonify({
        'result': 'success',
        'settings': {
            'username': user_doc.get('username'),
            'profile_name': user_doc.get('profile_name', user_doc.get('username')),
            'profile_info': user_doc.get('profile_info', ''),
            'profile_pic_real': user_doc.get('profile_pic_real', 'profile_pics/profile_placeholder.png'),
            'email': user_doc.get('email', ''),
            'is_private': bool(user_doc.get('is_private', False)),
            'show_follow_counts': bool(user_doc.get('show_follow_counts', True)),
            'show_bio': bool(user_doc.get('show_bio', True)),
            'default_post_privacy': user_doc.get('default_post_privacy', 'public'),
            'created_at': user_doc.get('created_at', ''),
            'pending_requests_count': get_pending_follow_requests_count(current_username)
        }
    }), 200


@app.route('/api/account/profile', methods=['POST'])
def update_account_profile():
    """
    Memperbarui profil akun:
    - Display Name (profile_name)
    - Bio (profile_info)
    - Email (validasi format dan keunikan)
    - Profile Picture
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    data = request.get_json(silent=True) or request.form or {}

    display_name = data.get('profile_name') or data.get('display_name') or data.get('name_give')
    bio = data.get('profile_info') or data.get('bio') or data.get('about_give')
    email = data.get('email')

    update_fields = {}

    if display_name is not None:
        name_clean = str(display_name).strip()
        if len(name_clean) > 50:
            return jsonify({'result': 'fail', 'msg': 'Display name cannot exceed 50 characters'}), 400
        if not name_clean:
            return jsonify({'result': 'fail', 'msg': 'Display name cannot be empty'}), 400
        update_fields['profile_name'] = name_clean

    if bio is not None:
        bio_clean = str(bio).strip()
        if len(bio_clean) > 500:
            return jsonify({'result': 'fail', 'msg': 'Bio cannot exceed 500 characters'}), 400
        update_fields['profile_info'] = bio_clean

    if email is not None:
        email_clean = str(email).strip().lower()
        if email_clean:
            if not EMAIL_REGEX.match(email_clean):
                return jsonify({'result': 'fail', 'msg': 'Format email tidak valid'}), 400
            duplicate = db.users.find_one({'email': email_clean, 'username': {'$ne': current_username}})
            if duplicate:
                return jsonify({'result': 'fail', 'msg': 'Email sudah digunakan oleh akun lain'}), 409
        update_fields['email'] = email_clean

    if 'file_give' in request.files or 'profile_image' in request.files:
        file = request.files.get('file_give') or request.files.get('profile_image')
        if file and file.filename != '':
            raw_bytes = file.read()
            detected = _detect_image_format(raw_bytes)
            if not detected:
                return jsonify({'result': 'fail', 'msg': 'Format gambar tidak didukung (gunakan JPG, PNG, GIF, atau WebP)'}), 400
            ext = file.filename.split('.')[-1].lower()
            filename = f"{current_username}_{datetime.now().strftime('%Y%m%d%H%M%S')}.{ext}"
            file_path = f"/profile_pics/{filename}"
            target_dir = os.path.join(app.root_path, 'static', 'profile_pics')
            os.makedirs(target_dir, exist_ok=True)
            with open(os.path.join(target_dir, filename), 'wb') as f:
                f.write(raw_bytes)
            update_fields['profile_pic'] = filename
            update_fields['profile_pic_real'] = file_path

    if update_fields:
        db.users.update_one({'username': current_username}, {'$set': update_fields})

    updated_user = db.users.find_one({'username': current_username}, {'password': 0})
    return jsonify({
        'result': 'success',
        'msg': 'Profil akun berhasil diperbarui',
        'user': {
            'username': updated_user.get('username'),
            'profile_name': updated_user.get('profile_name'),
            'profile_info': updated_user.get('profile_info'),
            'profile_pic_real': updated_user.get('profile_pic_real'),
            'email': updated_user.get('email', '')
        }
    }), 200


@app.route('/api/account/change_username', methods=['POST'])
def change_username():
    """
    Mengubah username pengguna dengan validasi format dan keunikan menyeluruh,
    serta melakukan cascading update ke seluruh koleksi terkait dan menerbitkan token JWT baru.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    data = request.get_json(silent=True) or request.form or {}
    new_username = (data.get('new_username') or '').strip().lower()

    if not new_username:
        return jsonify({'result': 'fail', 'msg': 'New username is required'}), 400

    if new_username == current_username:
        return jsonify({'result': 'fail', 'msg': 'Username baru sama dengan username saat ini'}), 400

    if not USERNAME_REGEX.match(new_username):
        return jsonify({'result': 'fail', 'msg': 'Username harus terdiri dari 3-30 karakter alfanumerik atau garis bawah (_)'}), 400

    if new_username in RESERVED_USERNAMES:
        return jsonify({'result': 'fail', 'msg': 'Username ini dicadangkan untuk sistem'}), 400

    if db.users.find_one({'username': new_username}):
        return jsonify({'result': 'fail', 'msg': 'Username sudah digunakan'}), 409

    db.users.update_one({'username': current_username}, {'$set': {'username': new_username}})
    db.posts.update_many({'username': current_username}, {'$set': {'username': new_username}})
    db.comments.update_many({'username': current_username}, {'$set': {'username': new_username}})
    db.follows.update_many({'follower': current_username}, {'$set': {'follower': new_username}})
    db.follows.update_many({'following': current_username}, {'$set': {'following': new_username}})
    db.follow_requests.update_many({'requester': current_username}, {'$set': {'requester': new_username}})
    db.follow_requests.update_many({'target': current_username}, {'$set': {'target': new_username}})
    db.bookmarks.update_many({'username': current_username}, {'$set': {'username': new_username}})
    if hasattr(db, 'bookmark_collections'):
        db.bookmark_collections.update_many({'owner_id': current_username}, {'$set': {'owner_id': new_username}})
    if hasattr(db, 'bookmark_collection_items'):
        db.bookmark_collection_items.update_many({'owner_id': current_username}, {'$set': {'owner_id': new_username}})
    if hasattr(db, 'feed_feedback'):
        db.feed_feedback.update_many({'user_id': current_username}, {'$set': {'user_id': new_username}})
        db.feed_feedback.update_many({'post_author': current_username}, {'$set': {'post_author': new_username}})
    db.blocks.update_many({'blocker': current_username}, {'$set': {'blocker': new_username}})
    db.blocks.update_many({'blocked': current_username}, {'$set': {'blocked': new_username}})
    db.mutes.update_many({'muter': current_username}, {'$set': {'muter': new_username}})
    db.mutes.update_many({'muted': current_username}, {'$set': {'muted': new_username}})
    db.notifications.update_many({'recipient': current_username}, {'$set': {'recipient': new_username}})
    db.notifications.update_many({'actor': current_username}, {'$set': {'actor': new_username}})
    db.reports.update_many({'reporter_id': current_username}, {'$set': {'reporter_id': new_username}})
    db.reports.update_many({'target_author': current_username}, {'$set': {'target_author': new_username}})
    db.reports.update_many({'target_type': 'user', 'target_id': current_username}, {'$set': {'target_id': new_username}})
    if hasattr(db, 'community_members'):
        db.community_members.update_many({'user_id': current_username}, {'$set': {'user_id': new_username}})
    if hasattr(db, 'communities'):
        db.communities.update_many({'creator_id': current_username}, {'$set': {'creator_id': new_username}})
    if hasattr(db, 'community_bans'):
        db.community_bans.update_many({'user_id': current_username}, {'$set': {'user_id': new_username}})
        db.community_bans.update_many({'banned_by': current_username}, {'$set': {'banned_by': new_username}})
    if hasattr(db, 'community_moderation_logs'):
        db.community_moderation_logs.update_many({'actor_username': current_username}, {'$set': {'actor_username': new_username}})
        db.community_moderation_logs.update_many({'target_user': current_username}, {'$set': {'target_user': new_username}})
    if hasattr(db, 'poll_votes'):
        db.poll_votes.update_many({'user_id': current_username}, {'$set': {'user_id': new_username}})
    if hasattr(db, 'post_edit_history'):
        db.post_edit_history.update_many({'editor_username': current_username}, {'$set': {'editor_username': new_username}})

    user_doc = db.users.find_one({'username': new_username})
    new_payload = {
        'id': new_username,
        'token_version': user_doc.get('token_version', 1),
        'exp': datetime.now(timezone.utc) + timedelta(seconds=60 * 60 * 24)
    }
    new_token = jwt.encode(new_payload, SECRET_KEY, algorithm='HS256')

    response = jsonify({
        'result': 'success',
        'msg': f'Username berhasil diubah menjadi @{new_username}',
        'new_username': new_username,
        'token': new_token
    })
    response.set_cookie('mytoken', new_token, max_age=60 * 60 * 24, path='/', samesite='Lax', secure=IS_PRODUCTION)
    return response, 200


@app.route('/api/account/change_password', methods=['POST'])
def change_password():
    """
    Mengubah password pengguna dengan memverifikasi password lama terlebih dahulu.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    user_doc = db.users.find_one({'username': current_username})
    if not user_doc:
        return jsonify({'result': 'fail', 'msg': 'User not found'}), 404

    data = request.get_json(silent=True) or request.form or {}
    old_password = data.get('old_password') or data.get('current_password') or ''
    new_password = data.get('new_password') or ''
    confirm_password = data.get('confirm_password')

    if not old_password or not new_password:
        return jsonify({'result': 'fail', 'msg': 'Password lama dan password baru wajib diisi'}), 400

    old_pw_hash = hashlib.sha256(old_password.encode('utf-8')).hexdigest()
    if old_pw_hash != user_doc.get('password'):
        return jsonify({'result': 'fail', 'msg': 'Password saat ini tidak sesuai'}), 400

    if len(new_password) < 6:
        return jsonify({'result': 'fail', 'msg': 'Password baru minimal harus 6 karakter'}), 400

    if confirm_password is not None and confirm_password != new_password:
        return jsonify({'result': 'fail', 'msg': 'Konfirmasi password baru tidak cocok'}), 400

    new_pw_hash = hashlib.sha256(new_password.encode('utf-8')).hexdigest()
    new_token_ver = user_doc.get('token_version', 1) + 1

    db.users.update_one(
        {'username': current_username},
        {
            '$set': {
                'password': new_pw_hash,
                'token_version': new_token_ver,
                'password_updated_at': datetime.now(timezone.utc).isoformat()
            }
        }
    )

    new_payload = {
        'id': current_username,
        'token_version': new_token_ver,
        'exp': datetime.now(timezone.utc) + timedelta(seconds=60 * 60 * 24)
    }
    new_token = jwt.encode(new_payload, SECRET_KEY, algorithm='HS256')

    response = jsonify({
        'result': 'success',
        'msg': 'Password berhasil diperbarui',
        'token': new_token
    })
    response.set_cookie('mytoken', new_token, max_age=60 * 60 * 24, path='/', samesite='Lax', secure=IS_PRODUCTION)
    return response, 200


@app.route('/api/account/privacy', methods=['POST'])
def update_privacy_settings():
    """
    Mengubah pengaturan privasi akun:
    - is_private (True/False)
    - show_follow_counts (True/False)
    - show_bio (True/False)
    - default_post_privacy ('public', 'followers', 'private')
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    data = request.get_json(silent=True) or request.form or {}

    update_fields = {}

    if 'is_private' in data:
        val = data.get('is_private')
        if isinstance(val, str):
            val = val.lower() in ('true', '1', 'yes')
        update_fields['is_private'] = bool(val)

    if 'show_follow_counts' in data:
        val = data.get('show_follow_counts')
        if isinstance(val, str):
            val = val.lower() in ('true', '1', 'yes')
        update_fields['show_follow_counts'] = bool(val)

    if 'show_bio' in data:
        val = data.get('show_bio')
        if isinstance(val, str):
            val = val.lower() in ('true', '1', 'yes')
        update_fields['show_bio'] = bool(val)

    if 'default_post_privacy' in data:
        val = str(data.get('default_post_privacy')).strip().lower()
        if val in ('public', 'followers', 'private'):
            update_fields['default_post_privacy'] = val

    if update_fields:
        db.users.update_one({'username': current_username}, {'$set': update_fields})

    updated_user = db.users.find_one({'username': current_username}, {'password': 0})
    return jsonify({
        'result': 'success',
        'msg': 'Pengaturan privasi berhasil diperbarui',
        'privacy': {
            'is_private': bool(updated_user.get('is_private', False)),
            'show_follow_counts': bool(updated_user.get('show_follow_counts', True)),
            'show_bio': bool(updated_user.get('show_bio', True)),
            'default_post_privacy': updated_user.get('default_post_privacy', 'public')
        }
    }), 200


@app.route('/api/account/deactivate', methods=['POST'])
def deactivate_account():
    """
    Menonaktifkan akun secara sementara. Memerlukan konfirmasi password.
    Menghapus cookie sesi aktif.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    user_doc = db.users.find_one({'username': current_username})
    if not user_doc:
        return jsonify({'result': 'fail', 'msg': 'User not found'}), 404

    data = request.get_json(silent=True) or request.form or {}
    password = data.get('password') or ''
    if not password:
        return jsonify({'result': 'fail', 'msg': 'Password konfirmasi wajib diisi'}), 400

    pw_hash = hashlib.sha256(password.encode('utf-8')).hexdigest()
    if pw_hash != user_doc.get('password'):
        return jsonify({'result': 'fail', 'msg': 'Password tidak sesuai'}), 400

    now_iso = datetime.now(timezone.utc).isoformat()
    new_token_ver = user_doc.get('token_version', 1) + 1
    db.users.update_one(
        {'username': current_username},
        {
            '$set': {
                'is_deactivated': True,
                'deactivated_at': now_iso,
                'token_version': new_token_ver
            }
        }
    )

    response = jsonify({
        'result': 'success',
        'msg': 'Akun Anda berhasil dinonaktifkan sementara. Anda dapat mengaktifkannya kembali kapan saja dengan masuk kembali.'
    })
    response.delete_cookie('mytoken', path='/')
    return response, 200


@app.route('/api/account/reactivate', methods=['POST'])
def reactivate_account():
    """
    Mengaktifkan kembali akun yang sedang dinonaktifkan.
    """
    data = request.get_json(silent=True) or request.form or {}
    username = (data.get('username') or data.get('username_give') or '').strip()
    password = data.get('password') or data.get('password_give') or ''

    if not username or not password:
        return jsonify({'result': 'fail', 'msg': 'Username dan password wajib diisi'}), 400

    pw_hash = hashlib.sha256(password.encode('utf-8')).hexdigest()
    user_doc = db.users.find_one({'username': username, 'password': pw_hash})
    if not user_doc:
        return jsonify({'result': 'fail', 'msg': 'Username atau password tidak sesuai'}), 401

    if user_doc.get('is_suspended') is True:
        return jsonify({'result': 'fail', 'msg': 'Akun Anda sedang ditangguhkan oleh administrator'}), 403

    db.users.update_one(
        {'username': username},
        {
            '$set': {
                'is_deactivated': False,
                'deactivated_at': None
            }
        }
    )

    token_ver = user_doc.get('token_version', 1)
    payload = {
        'id': username,
        'token_version': token_ver,
        'exp': datetime.now(timezone.utc) + timedelta(seconds=60 * 60 * 24)
    }
    token = jwt.encode(payload, SECRET_KEY, algorithm='HS256')

    response = jsonify({
        'result': 'success',
        'msg': 'Akun Anda berhasil diaktifkan kembali. Selamat datang kembali di Sweeter!',
        'token': token
    })
    response.set_cookie('mytoken', token, max_age=60 * 60 * 24, path='/', samesite='Lax', secure=IS_PRODUCTION)
    return response, 200


@app.route('/api/account/delete', methods=['POST'])
def delete_account():
    """
    Menghapus akun secara permanen beserta seluruh relasi data terkait
    (posts, comments, replies, reactions, bookmarks, follows, follow requests, blocks, mutes, notifications).
    Memerlukan konfirmasi password.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    user_doc = db.users.find_one({'username': current_username})
    if not user_doc:
        return jsonify({'result': 'fail', 'msg': 'User not found'}), 404

    data = request.get_json(silent=True) or request.form or {}
    password = data.get('password') or ''
    if not password:
        return jsonify({'result': 'fail', 'msg': 'Password konfirmasi wajib diisi untuk menghapus akun'}), 400

    pw_hash = hashlib.sha256(password.encode('utf-8')).hexdigest()
    if pw_hash != user_doc.get('password'):
        return jsonify({'result': 'fail', 'msg': 'Password tidak sesuai'}), 400

    # 1. Hapus gambar-gambar fisik postingan milik user
    user_posts = list(db.posts.find({'username': current_username}))
    for p in user_posts:
        if p.get('post_type') != 'repost':
            for img in (p.get('images') or []):
                if isinstance(img, dict) and img.get('filename'):
                    safe_delete_post_image(img['filename'], check_db_refs=False)

    post_ids = [str(p['_id']) for p in user_posts]

    # 2. Hapus seluruh data postingan & reposts terkait
    db.posts.delete_many({'username': current_username})
    if post_ids:
        db.posts.delete_many({'original_post_id': {'$in': post_ids}})
        db.comments.delete_many({'post_id': {'$in': post_ids}})
        if hasattr(db, 'comment_reactions'):
            db.comment_reactions.delete_many({'post_id': {'$in': post_ids}})
        db.bookmarks.delete_many({'post_id': {'$in': post_ids}})
        if hasattr(db, 'bookmark_collection_items'):
            db.bookmark_collection_items.delete_many({'post_id': {'$in': post_ids}})
        db.likes.delete_many({'post_id': {'$in': post_ids}})
        db.stars.delete_many({'post_id': {'$in': post_ids}})
        db.thumbs.delete_many({'post_id': {'$in': post_ids}})
        if hasattr(db, 'poll_votes'):
            db.poll_votes.delete_many({'poll_post_id': {'$in': post_ids}})
        _cleanup_post_edit_history(post_ids)
        for pid in post_ids:
            cleanup_notifications_for_post(pid)

    # 3. Hapus interaksi yang dilakukan oleh user
    db.comments.delete_many({'username': current_username})
    if hasattr(db, 'comment_reactions'):
        db.comment_reactions.delete_many({'username': current_username})
    db.bookmarks.delete_many({'username': current_username})
    if hasattr(db, 'bookmark_collections'):
        db.bookmark_collections.delete_many({'owner_id': current_username})
    if hasattr(db, 'bookmark_collection_items'):
        db.bookmark_collection_items.delete_many({'owner_id': current_username})
    if hasattr(db, 'feed_feedback'):
        db.feed_feedback.delete_many({'user_id': current_username})
        if post_ids:
            db.feed_feedback.delete_many({'post_id': {'$in': post_ids}})
    db.likes.delete_many({'username': current_username})
    db.stars.delete_many({'username': current_username})
    db.thumbs.delete_many({'username': current_username})
    if hasattr(db, 'poll_votes'):
        db.poll_votes.delete_many({'user_id': current_username})
    if hasattr(db, 'post_edit_history'):
        db.post_edit_history.delete_many({'editor_username': current_username})

    # 4. Hapus relasi follow & follow requests
    db.follows.delete_many({'$or': [{'follower': current_username}, {'following': current_username}]})
    db.follow_requests.delete_many({'$or': [{'requester': current_username}, {'target': current_username}]})

    # 5. Hapus relasi block & mute
    db.blocks.delete_many({'$or': [{'blocker': current_username}, {'blocked': current_username}]})
    db.mutes.delete_many({'$or': [{'muter': current_username}, {'muted': current_username}]})

    # 6. Hapus notifikasi
    db.notifications.delete_many({'$or': [{'recipient': current_username}, {'actor': current_username}]})

    # 7. Hapus keanggotaan & ban komunitas jika ada
    if hasattr(db, 'community_members'):
        db.community_members.delete_many({'user_id': current_username})
    if hasattr(db, 'community_bans'):
        db.community_bans.delete_many({'user_id': current_username})

    # 8. Hapus dokumen akun user
    db.users.delete_one({'username': current_username})

    response = jsonify({
        'result': 'success',
        'msg': 'Akun Anda dan seluruh data terkait telah berhasil dihapus secara permanen.'
    })
    response.delete_cookie('mytoken', path='/')
    return response, 200


@app.route('/api/account/logout_all_sessions', methods=['POST'])
def logout_all_sessions():
    """
    Mengakhiri seluruh sesi aktif di semua perangkat dengan menginkrementasikan token_version.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    user_doc = db.users.find_one({'username': current_username})
    if not user_doc:
        return jsonify({'result': 'fail', 'msg': 'User not found'}), 404

    new_version = user_doc.get('token_version', 1) + 1
    db.users.update_one({'username': current_username}, {'$set': {'token_version': new_version}})

    response = jsonify({
        'result': 'success',
        'msg': 'Berhasil keluar dari seluruh sesi di semua perangkat.'
    })
    response.delete_cookie('mytoken', path='/')
    return response, 200


# ==========================================
# BLOCK, MUTE, REPORT & MODERATION SUBSYSTEM
# ==========================================

VALID_REPORT_REASONS = {
    'spam': 'Spam',
    'harassment': 'Harassment or Bullying',
    'hate_speech': 'Hate Speech',
    'inappropriate_content': 'Inappropriate Content',
    'impersonation': 'Impersonation',
    'misinformation': 'Misinformation',
    'other': 'Other'
}


@app.route('/api/block', methods=['POST'])
@app.route('/api/users/<target_username>/block', methods=['POST'])
def block_user(target_username=None):
    """
    Endpoint untuk memblokir pengguna lain.
    Ketika User A memblokir User B:
    - User B tidak dapat mengikuti User A.
    - User A dan User B otomatis saling berhenti mengikuti jika sebelumnya memiliki relasi follow.
    - Konten, interaksi, profil, komentar, dan notifikasi saling terisolasi.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    target = _extract_target_username(target_username)
    if not target:
        return jsonify({'result': 'fail', 'msg': 'Target username is required'}), 400

    if current_username == target:
        return jsonify({'result': 'fail', 'msg': 'You cannot block yourself'}), 400

    target_user = db.users.find_one({'username': target})
    if not target_user:
        return jsonify({'result': 'fail', 'msg': 'User not found'}), 404

    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        db.blocks.insert_one({
            'blocker': current_username,
            'blocked': target,
            'created_at': now_iso
        })
    except DuplicateKeyError:
        pass  # Idempotent

    # Otomatis saling berhenti mengikuti (mutual unfollow)
    db.follows.delete_many({
        '$or': [
            {'follower': current_username, 'following': target},
            {'follower': target, 'following': current_username}
        ]
    })

    return jsonify({
        'result': 'success',
        'msg': f'Successfully blocked @{target}',
        'target_username': target,
        'is_blocked': True
    }), 200


@app.route('/api/unblock', methods=['POST'])
@app.route('/api/users/<target_username>/unblock', methods=['POST'])
def unblock_user(target_username=None):
    """
    Endpoint untuk membuka blokir (unblock) pengguna lain.
    Unblock tidak otomatis mengembalikan relasi follow sebelumnya.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    target = _extract_target_username(target_username)
    if not target:
        return jsonify({'result': 'fail', 'msg': 'Target username is required'}), 400

    if current_username == target:
        return jsonify({'result': 'fail', 'msg': 'You cannot unblock yourself'}), 400

    db.blocks.delete_one({'blocker': current_username, 'blocked': target})

    return jsonify({
        'result': 'success',
        'msg': f'Successfully unblocked @{target}',
        'target_username': target,
        'is_blocked': False
    }), 200


@app.route('/api/blocked_users', methods=['GET'])
def get_blocked_users_api():
    """Mengambil daftar akun yang diblokir oleh pengguna aktif."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    block_docs = list(db.blocks.find({'blocker': current_username}).sort('created_at', -1))
    blocked_usernames = [b['blocked'] for b in block_docs]

    user_docs = {
        u['username']: u
        for u in db.users.find({'username': {'$in': blocked_usernames}}, {'password': 0})
    }

    blocked_list = []
    for b in block_docs:
        uname = b['blocked']
        u = user_docs.get(uname)
        blocked_list.append({
            'username': uname,
            'profile_name': u.get('profile_name', uname) if u else uname,
            'profile_pic_real': u.get('profile_pic_real', 'profile_pics/profile_placeholder.png') if u else 'profile_pics/profile_placeholder.png',
            'profile_info': u.get('profile_info', '') if u else '',
            'blocked_at': b.get('created_at', '')
        })

    return jsonify({
        'result': 'success',
        'total': len(blocked_list),
        'blocked_users': blocked_list
    }), 200


@app.route('/blocked', methods=['GET'])
def blocked_users_page():
    """Halaman pengaturan manajemen akun yang diblokir."""
    payload = get_current_user_from_token()
    if not payload:
        return redirect(url_for('login'))

    current_username = payload.get('id')
    user_info = db.users.find_one({'username': current_username})
    if not user_info:
        return redirect(url_for('login'))

    unread_count = get_unread_count(current_username)
    is_admin = is_admin_user(current_username)
    return render_template(
        'blocked_users.html',
        user_info=user_info,
        unread_count=unread_count,
        is_admin=is_admin
    )


@app.route('/api/mute', methods=['POST'])
@app.route('/api/users/<target_username>/mute', methods=['POST'])
def mute_user(target_username=None):
    """
    Endpoint untuk me-mute pengguna lain.
    Mute menyembunyikan postingan, repost, quote, notifikasi dari timeline tanpa mengubah relasi follow.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    target = _extract_target_username(target_username)
    if not target:
        return jsonify({'result': 'fail', 'msg': 'Target username is required'}), 400

    if current_username == target:
        return jsonify({'result': 'fail', 'msg': 'You cannot mute yourself'}), 400

    target_user = db.users.find_one({'username': target})
    if not target_user:
        return jsonify({'result': 'fail', 'msg': 'User not found'}), 404

    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        db.mutes.insert_one({
            'muter': current_username,
            'muted': target,
            'created_at': now_iso
        })
    except DuplicateKeyError:
        pass  # Idempotent

    return jsonify({
        'result': 'success',
        'msg': f'Successfully muted @{target}',
        'target_username': target,
        'is_muted': True
    }), 200


@app.route('/api/unmute', methods=['POST'])
@app.route('/api/users/<target_username>/unmute', methods=['POST'])
def unmute_user(target_username=None):
    """
    Endpoint untuk membuka mute (unmute) pengguna lain.
    Unmute mengembalikan visibilitas konten pengguna tanpa mengubah relasi follow atau status block.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    target = _extract_target_username(target_username)
    if not target:
        return jsonify({'result': 'fail', 'msg': 'Target username is required'}), 400

    if current_username == target:
        return jsonify({'result': 'fail', 'msg': 'You cannot unmute yourself'}), 400

    db.mutes.delete_one({'muter': current_username, 'muted': target})

    return jsonify({
        'result': 'success',
        'msg': f'Successfully unmuted @{target}',
        'target_username': target,
        'is_muted': False
    }), 200


@app.route('/api/muted_users', methods=['GET'])
def get_muted_users_api():
    """Mengambil daftar akun yang di-mute oleh pengguna aktif."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    mute_docs = list(db.mutes.find({'muter': current_username}).sort('created_at', -1))
    muted_usernames = [m['muted'] for m in mute_docs]

    user_docs = {
        u['username']: u
        for u in db.users.find({'username': {'$in': muted_usernames}}, {'password': 0})
    }

    muted_list = []
    for m in mute_docs:
        uname = m['muted']
        u = user_docs.get(uname)
        muted_list.append({
            'username': uname,
            'profile_name': u.get('profile_name', uname) if u else uname,
            'profile_pic_real': u.get('profile_pic_real', 'profile_pics/profile_placeholder.png') if u else 'profile_pics/profile_placeholder.png',
            'profile_info': u.get('profile_info', '') if u else '',
            'muted_at': m.get('created_at', '')
        })

    return jsonify({
        'result': 'success',
        'total': len(muted_list),
        'muted_users': muted_list
    }), 200


@app.route('/muted', methods=['GET'])
def muted_users_page():
    """Halaman pengaturan manajemen akun yang di-mute."""
    payload = get_current_user_from_token()
    if not payload:
        return redirect(url_for('login'))

    current_username = payload.get('id')
    user_info = db.users.find_one({'username': current_username})
    if not user_info:
        return redirect(url_for('login'))

    unread_count = get_unread_count(current_username)
    is_admin = is_admin_user(current_username)
    return render_template(
        'muted_users.html',
        user_info=user_info,
        unread_count=unread_count,
        is_admin=is_admin
    )


@app.route('/api/users/<target_username>/relationship', methods=['GET'])
def user_relationship_status(target_username=None):
    """
    Memeriksa status interaksi sosial antara pengguna saat ini dan target:
    - is_following
    - is_followed_by
    - is_blocked_by_me
    - is_blocking_me
    - is_muted_by_me
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    target = _extract_target_username(target_username)
    if not target:
        return jsonify({'result': 'fail', 'msg': 'Target username is required'}), 400

    target_user = db.users.find_one({'username': target})
    if not target_user:
        return jsonify({'result': 'fail', 'msg': 'User not found'}), 404

    is_following_val = is_following(current_username, target)
    is_followed_by_val = is_following(target, current_username)
    is_blocked_by_me_val = is_blocked(current_username, target)
    is_blocking_me_val = is_blocked(target, current_username)
    is_muted_by_me_val = is_muted(current_username, target)

    return jsonify({
        'result': 'success',
        'current_username': current_username,
        'target_username': target,
        'is_following': is_following_val,
        'is_followed_by': is_followed_by_val,
        'is_blocked_by_me': is_blocked_by_me_val,
        'is_blocking_me': is_blocking_me_val,
        'is_muted_by_me': is_muted_by_me_val
    }), 200


@app.route('/api/reports', methods=['POST'])
def submit_report():
    """
    Endpoint pelaporan konten atau profil yang melanggar aturan komunitas:
    - Target: user, post, comment, reply
    - Alasan: spam, harassment, hate_speech, inappropriate_content, impersonation, misinformation, other
    - Validasi keberadaan target, batas panjang deskripsi, proteksi duplikasi, dan keamanan XSS.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')

    # Ekstraksi input dari JSON atau Form-data
    target_type = None
    target_id = None
    reason = None
    description = ""

    if request.is_json:
        data = request.get_json(silent=True) or {}
        target_type = data.get('target_type')
        target_id = data.get('target_id')
        reason = data.get('reason')
        description = data.get('description', '')
    else:
        target_type = request.form.get('target_type')
        target_id = request.form.get('target_id')
        reason = request.form.get('reason')
        description = request.form.get('description', '')

    target_type = str(target_type).strip().lower() if target_type else ''
    target_id = str(target_id).strip() if target_id else ''
    reason = str(reason).strip().lower() if reason else ''
    description = str(description).strip() if description else ''

    # Validasi kelengkapan parameter
    if not target_type or target_type not in ('user', 'post', 'comment', 'reply'):
        return jsonify({'result': 'fail', 'msg': 'Invalid target_type. Must be user, post, comment, or reply'}), 400

    if not target_id:
        return jsonify({'result': 'fail', 'msg': 'target_id is required'}), 400

    if reason not in VALID_REPORT_REASONS:
        return jsonify({
            'result': 'fail',
            'msg': f'Invalid report reason. Must be one of: {", ".join(VALID_REPORT_REASONS.keys())}'
        }), 400

    if len(description) > 1000:
        return jsonify({'result': 'fail', 'msg': 'Description exceeds maximum length of 1000 characters'}), 400

    # Validasi keberadaan target & cegah pelaporan terhadap konten diri sendiri
    target_author = None
    snapshot = {}

    community_id = None
    if target_type == 'user':
        if target_id == current_username:
            return jsonify({'result': 'fail', 'msg': 'You cannot report yourself'}), 400
        target_user = db.users.find_one({'username': target_id})
        if not target_user:
            return jsonify({'result': 'fail', 'msg': 'Target user not found'}), 404
        target_author = target_id
        snapshot = {
            'username': target_id,
            'profile_name': target_user.get('profile_name', target_id),
            'profile_info': target_user.get('profile_info', '')
        }
    elif target_type == 'post':
        if not ObjectId.is_valid(target_id):
            return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400
        target_post = db.posts.find_one({'_id': ObjectId(target_id)})
        if not target_post:
            return jsonify({'result': 'fail', 'msg': 'Target post not found'}), 404
        if target_post.get('username') == current_username:
            return jsonify({'result': 'fail', 'msg': 'You cannot report your own post'}), 400
        target_author = target_post.get('username')
        community_id = str(target_post.get('community_id')) if target_post.get('community_id') else None
        snapshot = {
            'author': target_author,
            'comment': target_post.get('comment', ''),
            'post_type': target_post.get('post_type', 'original'),
            'date': target_post.get('date', ''),
            'image_count': len(target_post.get('images') or [])
        }
    elif target_type in ('comment', 'reply'):
        if not ObjectId.is_valid(target_id):
            return jsonify({'result': 'fail', 'msg': 'Invalid comment ID format'}), 400
        target_comment = db.comments.find_one({'_id': ObjectId(target_id)})
        if not target_comment:
            return jsonify({'result': 'fail', 'msg': 'Target comment not found'}), 404
        if target_comment.get('username') == current_username:
            return jsonify({'result': 'fail', 'msg': 'You cannot report your own comment'}), 400
        target_author = target_comment.get('username')
        parent_post_id = str(target_comment.get('post_id') or '')
        if parent_post_id and ObjectId.is_valid(parent_post_id):
            parent_post = db.posts.find_one({'_id': ObjectId(parent_post_id)}, {'community_id': 1})
            if parent_post and parent_post.get('community_id'):
                community_id = str(parent_post.get('community_id'))
        snapshot = {
            'author': target_author,
            'post_id': parent_post_id,
            'parent_comment_id': str(target_comment.get('parent_comment_id')) if target_comment.get('parent_comment_id') else None,
            'content': target_comment.get('content', ''),
            'created_at': target_comment.get('created_at', '')
        }

    # Pencegahan laporan duplikat yang sedang aktif
    existing_report = db.reports.find_one({
        'reporter_id': current_username,
        'target_type': target_type,
        'target_id': target_id,
        'status': {'$in': ['pending', 'under_review']}
    })
    if existing_report:
        return jsonify({
            'result': 'fail',
            'msg': 'You have already submitted a report for this target that is currently under review.'
        }), 409

    now_iso = datetime.now(timezone.utc).isoformat()
    report_doc = {
        'reporter_id': current_username,
        'target_type': target_type,
        'target_id': target_id,
        'target_author': target_author,
        'community_id': community_id,
        'target_snapshot': snapshot,
        'reason': reason,
        'reason_label': VALID_REPORT_REASONS[reason],
        'description': description,
        'status': 'pending',  # pending, under_review, resolved, rejected
        'community_status': 'pending',
        'created_at': now_iso,
        'updated_at': now_iso,
        'assigned_admin': None,
        'moderation_notes': [],
        'resolved_by': None,
        'resolved_at': None
    }

    insert_res = db.reports.insert_one(report_doc)
    return jsonify({
        'result': 'success',
        'msg': 'Report submitted successfully. Thank you for helping keep Sweeter safe.',
        'report_id': str(insert_res.inserted_id)
    }), 201


# ==========================================
# ADMIN MODERATION DASHBOARD & ACTIONS
# ==========================================

@app.route('/admin/reports', methods=['GET'])
def admin_reports_page():
    """Halaman Dashboard Moderasi Khusus Administrator."""
    payload = get_current_user_from_token()
    if not payload:
        return redirect(url_for('login'))

    current_username = payload.get('id')
    if not is_admin_user(current_username):
        return render_template('404.html', username=current_username), 403

    user_info = db.users.find_one({'username': current_username})
    unread_count = get_unread_count(current_username)
    return render_template(
        'admin_reports.html',
        user_info=user_info,
        unread_count=unread_count,
        is_admin=True
    )


@app.route('/api/admin/reports', methods=['GET'])
def get_admin_reports_api():
    """
    API JSON untuk mengambil daftar laporan dan metrik moderasi bagi Administrator.
    Memeriksa otorisasi administrator secara ketat pada sisi server.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not is_admin_user(current_username):
        return jsonify({'result': 'fail', 'msg': 'Administrator privileges required'}), 403

    status_filter = request.args.get('status', 'all').strip().lower()
    reason_filter = request.args.get('reason', '').strip().lower()
    target_type_filter = request.args.get('target_type', '').strip().lower()
    limit_raw = request.args.get('limit', '50').strip()
    page_raw = request.args.get('page', '1').strip()

    try:
        limit = max(1, min(int(limit_raw), 100))
    except ValueError:
        limit = 50

    try:
        page = max(1, int(page_raw))
    except ValueError:
        page = 1

    skip = (page - 1) * limit

    query = {}
    if status_filter and status_filter != 'all':
        query['status'] = status_filter
    if reason_filter:
        query['reason'] = reason_filter
    if target_type_filter:
        query['target_type'] = target_type_filter

    total_count = db.reports.count_documents(query)
    reports_cursor = db.reports.find(query).sort('created_at', -1).skip(skip).limit(limit)

    reports_list = []
    for r in reports_cursor:
        r_id = str(r['_id'])
        r['_id'] = r_id
        reports_list.append(r)

    # Statistik global untuk dashboard admin
    stats = {
        'total': db.reports.count_documents({}),
        'pending': db.reports.count_documents({'status': 'pending'}),
        'under_review': db.reports.count_documents({'status': 'under_review'}),
        'resolved': db.reports.count_documents({'status': 'resolved'}),
        'rejected': db.reports.count_documents({'status': 'rejected'}),
    }

    return jsonify({
        'result': 'success',
        'reports': reports_list,
        'stats': stats,
        'metrics': stats,
        'total': total_count,
        'page': page,
        'limit': limit
    }), 200


@app.route('/api/admin/reports/<report_id>/status', methods=['POST'])
def update_report_status(report_id):
    """
    Mengubah status laporan (pending, under_review, resolved, rejected)
    serta menambahkan catatan moderasi secara aman.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not is_admin_user(current_username):
        return jsonify({'result': 'fail', 'msg': 'Administrator privileges required'}), 403

    if not report_id or not ObjectId.is_valid(report_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid report ID format'}), 400

    report = db.reports.find_one({'_id': ObjectId(report_id)})
    if not report:
        return jsonify({'result': 'fail', 'msg': 'Report not found'}), 404

    data = request.get_json(silent=True) or request.form or {}
    new_status = (data.get('status') or '').strip().lower()
    notes = (data.get('notes') or '').strip()

    if new_status not in ('pending', 'under_review', 'resolved', 'rejected'):
        return jsonify({'result': 'fail', 'msg': 'Invalid status. Must be pending, under_review, resolved, or rejected'}), 400

    now_iso = datetime.now(timezone.utc).isoformat()
    update_doc = {
        'status': new_status,
        'updated_at': now_iso
    }
    if new_status in ('resolved', 'rejected'):
        update_doc['resolved_by'] = current_username
        update_doc['resolved_at'] = now_iso

    note_entry = None
    if notes:
        note_entry = {
            'admin': current_username,
            'note': notes,
            'timestamp': now_iso,
            'status_at_note': new_status
        }
        db.reports.update_one(
            {'_id': ObjectId(report_id)},
            {
                '$set': update_doc,
                '$push': {'moderation_notes': note_entry}
            }
        )
    else:
        db.reports.update_one({'_id': ObjectId(report_id)}, {'$set': update_doc})

    # Simpan jejak audit log
    client_ip = request.headers.get('X-Forwarded-For', request.remote_addr or '')
    db.moderation_logs.insert_one({
        'admin_id': current_username,
        'report_id': report_id,
        'target_type': report.get('target_type'),
        'target_id': report.get('target_id'),
        'action': f'change_status_to_{new_status}',
        'reason': notes or f'Status updated to {new_status}',
        'timestamp': now_iso,
        'ip_address': client_ip
    })

    return jsonify({
        'result': 'success',
        'msg': f'Report status updated to {new_status}',
        'report_id': report_id,
        'status': new_status
    }), 200


@app.route('/api/admin/reports/<report_id>/action', methods=['POST'])
def take_moderation_action(report_id):
    """
    Eksekusi tindakan moderasi langsung oleh Administrator:
    - dismiss: tolak laporan (rejected)
    - resolve: selesaikan laporan (resolved)
    - remove_post: hapus postingan target dengan cascading cleanup menyeluruh
    - remove_comment: soft-delete komentar/reply target
    - suspend_user: tangguhkan akun pengguna yang dilaporkan
    - unsuspend_user: pulihkan akun yang ditangguhkan
    Mencatat jejak audit log lengkap untuk setiap aksi.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not is_admin_user(current_username):
        return jsonify({'result': 'fail', 'msg': 'Administrator privileges required'}), 403

    if not report_id or not ObjectId.is_valid(report_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid report ID format'}), 400

    report = db.reports.find_one({'_id': ObjectId(report_id)})
    if not report:
        return jsonify({'result': 'fail', 'msg': 'Report not found'}), 404

    data = request.get_json(silent=True) or request.form or {}
    action = (data.get('action') or '').strip().lower()
    if action == 'dismiss_report':
        action = 'dismiss'
    reason = (data.get('reason') or data.get('notes') or '').strip()

    if not action or action not in ('dismiss', 'resolve', 'remove_post', 'remove_comment', 'suspend_user', 'unsuspend_user'):
        return jsonify({
            'result': 'fail',
            'msg': 'Invalid action. Must be dismiss, resolve, remove_post, remove_comment, suspend_user, or unsuspend_user'
        }), 400

    now_iso = datetime.now(timezone.utc).isoformat()
    client_ip = request.headers.get('X-Forwarded-For', request.remote_addr or '')
    target_type = report.get('target_type')
    target_id = report.get('target_id')

    # 1. Action: dismiss (Tolak laporan)
    if action == 'dismiss':
        db.reports.update_one(
            {'_id': ObjectId(report_id)},
            {
                '$set': {
                    'status': 'rejected',
                    'updated_at': now_iso,
                    'resolved_by': current_username,
                    'resolved_at': now_iso
                },
                '$push': {
                    'moderation_notes': {
                        'admin': current_username,
                        'note': reason or 'Report dismissed by administrator',
                        'timestamp': now_iso,
                        'action': 'dismiss'
                    }
                }
            }
        )

    # 2. Action: resolve (Selesaikan laporan tanpa menghapus)
    elif action == 'resolve':
        db.reports.update_one(
            {'_id': ObjectId(report_id)},
            {
                '$set': {
                    'status': 'resolved',
                    'updated_at': now_iso,
                    'resolved_by': current_username,
                    'resolved_at': now_iso
                },
                '$push': {
                    'moderation_notes': {
                        'admin': current_username,
                        'note': reason or 'Report resolved by administrator',
                        'timestamp': now_iso,
                        'action': 'resolve'
                    }
                }
            }
        )

    # 3. Action: remove_post (Hapus postingan dengan cascading cleanup)
    elif action == 'remove_post':
        if target_type != 'post' or not ObjectId.is_valid(target_id):
            return jsonify({'result': 'fail', 'msg': 'Target is not a valid post'}), 400

        target_post = db.posts.find_one({'_id': ObjectId(target_id)})
        if target_post:
            # Hapus dokumen postingan
            db.posts.delete_one({'_id': ObjectId(target_id)})
            # Bersihkan referensi terkait (bookmarks, collection items, reactions, comments, reposts, notifications, images)
            db.bookmarks.delete_many({'post_id': target_id})
            if hasattr(db, 'bookmark_collection_items'):
                db.bookmark_collection_items.delete_many({'post_id': target_id})
            if hasattr(db, 'feed_feedback'):
                db.feed_feedback.delete_many({'post_id': target_id})
            db.likes.delete_many({'post_id': target_id})
            db.stars.delete_many({'post_id': target_id})
            db.thumbs.delete_many({'post_id': target_id})
            db.comments.delete_many({'post_id': target_id})
            if hasattr(db, 'poll_votes'):
                db.poll_votes.delete_many({'poll_post_id': target_id})
            _cleanup_post_edit_history(target_id)
            db.posts.delete_many({'original_post_id': target_id, 'post_type': 'repost'})
            cleanup_notifications_for_post(target_id)

            if target_post.get('post_type') != 'repost':
                for img in (target_post.get('images') or []):
                    if isinstance(img, dict) and img.get('filename'):
                        safe_delete_post_image(img['filename'], check_db_refs=True)

        db.reports.update_one(
            {'_id': ObjectId(report_id)},
            {
                '$set': {
                    'status': 'resolved',
                    'updated_at': now_iso,
                    'resolved_by': current_username,
                    'resolved_at': now_iso
                },
                '$push': {
                    'moderation_notes': {
                        'admin': current_username,
                        'note': reason or 'Target post was removed by administrator',
                        'timestamp': now_iso,
                        'action': 'remove_post'
                    }
                }
            }
        )

    # 4. Action: remove_comment (Soft-delete komentar/reply)
    elif action == 'remove_comment':
        if target_type not in ('comment', 'reply') or not ObjectId.is_valid(target_id):
            return jsonify({'result': 'fail', 'msg': 'Target is not a valid comment'}), 400

        db.comments.update_one(
            {'_id': ObjectId(target_id)},
            {
                '$set': {
                    'is_deleted': True,
                    'content': '[Komentar ini telah dihapus oleh tim moderasi]',
                    'updated_at': now_iso
                }
            }
        )

        db.reports.update_one(
            {'_id': ObjectId(report_id)},
            {
                '$set': {
                    'status': 'resolved',
                    'updated_at': now_iso,
                    'resolved_by': current_username,
                    'resolved_at': now_iso
                },
                '$push': {
                    'moderation_notes': {
                        'admin': current_username,
                        'note': reason or 'Target comment was removed by administrator',
                        'timestamp': now_iso,
                        'action': 'remove_comment'
                    }
                }
            }
        )

    # 5. Action: suspend_user (Tangguhkan akun pengguna)
    elif action == 'suspend_user':
        target_uname = report.get('target_author') or (target_id if target_type == 'user' else None)
        if not target_uname:
            return jsonify({'result': 'fail', 'msg': 'Cannot identify target user to suspend'}), 400

        db.users.update_one(
            {'username': target_uname},
            {
                '$set': {
                    'is_suspended': True,
                    'suspended_at': now_iso,
                    'suspended_by': current_username,
                    'suspension_reason': reason or 'Suspended due to community violation'
                }
            }
        )

        db.reports.update_one(
            {'_id': ObjectId(report_id)},
            {
                '$set': {
                    'status': 'resolved',
                    'updated_at': now_iso,
                    'resolved_by': current_username,
                    'resolved_at': now_iso
                },
                '$push': {
                    'moderation_notes': {
                        'admin': current_username,
                        'note': reason or f'User @{target_uname} was suspended by administrator',
                        'timestamp': now_iso,
                        'action': 'suspend_user'
                    }
                }
            }
        )

    # 6. Action: unsuspend_user (Pulihkan penangguhan akun)
    elif action == 'unsuspend_user':
        target_uname = report.get('target_author') or (target_id if target_type == 'user' else None)
        if not target_uname:
            return jsonify({'result': 'fail', 'msg': 'Cannot identify target user to unsuspend'}), 400

        db.users.update_one(
            {'username': target_uname},
            {
                '$set': {
                    'is_suspended': False,
                    'unsuspended_at': now_iso,
                    'unsuspended_by': current_username
                }
            }
        )

        db.reports.update_one(
            {'_id': ObjectId(report_id)},
            {
                '$set': {
                    'updated_at': now_iso
                },
                '$push': {
                    'moderation_notes': {
                        'admin': current_username,
                        'note': reason or f'User @{target_uname} suspension was lifted by administrator',
                        'timestamp': now_iso,
                        'action': 'unsuspend_user'
                    }
                }
            }
        )

    # Catat audit log untuk setiap tindakan
    db.moderation_logs.insert_one({
        'admin': current_username,
        'admin_id': current_username,
        'report_id': report_id,
        'target_type': target_type,
        'target_id': target_id,
        'action': action,
        'reason': reason or f'Executed moderation action: {action}',
        'timestamp': now_iso,
        'ip_address': client_ip
    })

    return jsonify({
        'result': 'success',
        'msg': f'Action {action} executed successfully',
        'report_id': report_id,
        'action': action
    }), 200


@app.route('/api/admin/audit_logs', methods=['GET'])
def get_admin_audit_logs():
    """Mengambil riwayat audit log tindakan moderasi admin."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not is_admin_user(current_username):
        return jsonify({'result': 'fail', 'msg': 'Administrator privileges required'}), 403

    limit_raw = request.args.get('limit', '50').strip()
    try:
        limit = max(1, min(int(limit_raw), 100))
    except ValueError:
        limit = 50

    logs_cursor = db.moderation_logs.find().sort('timestamp', -1).limit(limit)
    logs_list = []
    for l in logs_cursor:
        l['_id'] = str(l['_id'])
        logs_list.append(l)

    return jsonify({
        'result': 'success',
        'logs': logs_list,
        'audit_logs': logs_list,
        'total': len(logs_list)
    }), 200


# ==========================================
# BOOKMARKS & POST MANAGEMENT (SWEETER V2)
# ==========================================

def _extract_post_id(param_post_id=None):
    """Mengekstrak post_id dari URL parameter, form-data, atau JSON body."""
    if param_post_id and isinstance(param_post_id, str) and param_post_id.strip():
        return param_post_id.strip()

    if request.is_json:
        json_data = request.get_json(silent=True) or {}
        val = json_data.get('post_id') or json_data.get('post_id_give')
        if val and isinstance(val, str) and val.strip():
            return val.strip()

    form_val = request.form.get('post_id_give') or request.form.get('post_id')
    if form_val and isinstance(form_val, str) and form_val.strip():
        return form_val.strip()

    arg_val = request.args.get('post_id') or request.args.get('post_id_give')
    if arg_val and isinstance(arg_val, str) and arg_val.strip():
        return arg_val.strip()

    return None


@app.route('/api/bookmark', methods=['POST'])
@app.route('/api/posts/<post_id>/bookmark', methods=['POST'])
def bookmark_post(post_id=None):
    """
    Endpoint untuk menyimpan (bookmark) suatu postingan.
    Mencegah duplikasi bookmark secara race-safe melalui compound unique index.
    """
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401

    target_pid = _extract_post_id(post_id)
    if not target_pid:
        return jsonify({'result': 'fail', 'msg': 'Post ID is required'}), 400

    if not ObjectId.is_valid(target_pid):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    # Pastikan postingan ada di db.posts dan user berhak mengaksesnya
    post_doc = db.posts.find_one({'_id': ObjectId(target_pid)})
    if not post_doc:
        return jsonify({'result': 'fail', 'msg': 'Post not found'}), 404
    if not _user_can_access_post(post_doc, current_username):
        return jsonify({'result': 'fail', 'msg': 'Anda tidak memiliki akses ke postingan komunitas privat ini.'}), 403

    # Cegah duplikasi bookmark
    existing = db.bookmarks.find_one({'username': current_username, 'post_id': target_pid})
    if existing:
        return jsonify({
            'result': 'fail',
            'msg': 'Post already bookmarked',
            'is_bookmarked': True,
            'post_id': target_pid
        }), 409

    now = datetime.now(timezone.utc).isoformat()
    try:
        db.bookmarks.insert_one({
            'username': current_username,
            'post_id': target_pid,
            'created_at': now
        })
    except DuplicateKeyError:
        return jsonify({
            'result': 'fail',
            'msg': 'Post already bookmarked',
            'is_bookmarked': True,
            'post_id': target_pid
        }), 409

    return jsonify({
        'result': 'success',
        'msg': 'Post bookmarked successfully',
        'is_bookmarked': True,
        'post_id': target_pid
    }), 200


@app.route('/api/unbookmark', methods=['POST'])
@app.route('/api/posts/<post_id>/unbookmark', methods=['POST'])
def unbookmark_post(post_id=None):
    """
    Endpoint untuk menghapus bookmark postingan.
    Idempotent dan aman meskipun bookmark belum pernah disimpan.
    """
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401

    target_pid = _extract_post_id(post_id)
    if not target_pid:
        return jsonify({'result': 'fail', 'msg': 'Post ID is required'}), 400

    if not ObjectId.is_valid(target_pid):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    db.bookmarks.delete_many({'username': current_username, 'post_id': target_pid})
    if hasattr(db, 'bookmark_collection_items'):
        db.bookmark_collection_items.delete_many({'owner_id': current_username, 'post_id': target_pid})

    return jsonify({
        'result': 'success',
        'msg': 'Bookmark removed successfully',
        'is_bookmarked': False,
        'post_id': target_pid
    }), 200


@app.route('/api/bookmarks', methods=['GET'])
def get_bookmarks_api():
    """
    Mengambil daftar postingan yang di-bookmark oleh pengguna saat ini (Private).
    Mendukung keyset cursor pagination dan menangani postingan yang telah dihapus.
    """
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401

    cursor = request.args.get('cursor', '').strip()
    limit_raw = request.args.get('limit', '20').strip()

    try:
        limit = int(limit_raw)
        if limit <= 0 or limit > 50:
            limit = 20
    except ValueError:
        return jsonify({'result': 'fail', 'msg': 'Invalid limit parameter'}), 400

    b_query = {'username': current_username}
    if cursor:
        if ObjectId.is_valid(cursor):
            anchor = db.bookmarks.find_one({'_id': ObjectId(cursor)})
            if anchor:
                c_date = anchor.get('created_at', '')
                c_id = anchor['_id']
                b_query['$or'] = [
                    {'created_at': {'$lt': c_date}},
                    {'created_at': c_date, '_id': {'$lt': c_id}}
                ]
            else:
                return jsonify({'result': 'fail', 'msg': 'Cursor not found'}), 404
        elif cursor.count('-') >= 2 or cursor.count('.') >= 2:
            b_query['created_at'] = {'$lt': cursor}
        else:
            return jsonify({'result': 'fail', 'msg': 'Invalid cursor parameter'}), 400

    bookmark_docs = list(db.bookmarks.find(b_query).sort([('created_at', -1), ('_id', -1)]).limit(limit))
    q_filter = (request.args.get('q') or '').strip().lower()

    # Ambil postingan terkait dari db.posts
    post_ids = [b['post_id'] for b in bookmark_docs if ObjectId.is_valid(b.get('post_id', ''))]
    post_obj_ids = [ObjectId(pid) for pid in post_ids]
    posts_map = {str(p['_id']): p for p in db.posts.find({'_id': {'$in': post_obj_ids}})}

    valid_posts = []
    stale_bookmark_ids = []
    stale_post_ids = []
    for b in bookmark_docs:
        pid = b['post_id']
        if pid in posts_map:
            pdoc = posts_map[pid]
            if not _user_can_access_post(pdoc, current_username):
                continue
            if q_filter:
                haystack = f"{pdoc.get('comment', '')} {pdoc.get('username', '')} {pdoc.get('profile_name', '')}".lower()
                tags_str = ' '.join(pdoc.get('hashtags') or []).lower()
                if q_filter not in haystack and q_filter not in tags_str:
                    continue
            valid_posts.append(pdoc)
        else:
            # Postingan telah dihapus: tandai stale bookmark untuk dibersihkan
            stale_bookmark_ids.append(b['_id'])
            stale_post_ids.append(pid)

    # Pembersihan bookmark yang usang (postingan sudah tidak ada)
    if stale_bookmark_ids:
        db.bookmarks.delete_many({'_id': {'$in': stale_bookmark_ids}})
        if stale_post_ids and hasattr(db, 'bookmark_collection_items'):
            db.bookmark_collection_items.delete_many({'owner_id': current_username, 'post_id': {'$in': stale_post_ids}})

    # Perkaya postingan dengan metadata komentar, reaksi, kepemilikan, dan bookmark
    valid_posts = enrich_posts_metadata(valid_posts, current_username)

    has_more = (len(bookmark_docs) == limit)
    next_cursor = str(bookmark_docs[-1]['_id']) if has_more else None

    return jsonify({
        'result': 'success',
        'msg': 'Successfully fetched bookmarked posts',
        'posts': valid_posts,
        'next_cursor': next_cursor,
        'has_more': has_more
    }), 200


@app.route('/bookmarks', methods=['GET'])
def bookmarks_page():
    """Halaman web daftar postingan tersimpan (Bookmarks)."""
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return redirect(url_for('login'))

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
        user_info = db.users.find_one({'username': current_username}, {'_id': False})
        if not user_info:
            return redirect(url_for('login'))

        bookmark_count = db.bookmarks.count_documents({'username': current_username})
        return render_template(
            'bookmarks.html',
            user_info=user_info,
            current_user=user_info,
            bookmark_count=bookmark_count
        )
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return redirect(url_for('login'))


# ==========================================
# NOTIFICATION SYSTEM (SWEETER V2)
# ==========================================

@app.route('/api/notifications', methods=['GET'])
def get_notifications_api():
    """
    Mengambil daftar notifikasi milik pengguna saat ini dengan pagination keyset cursor.
    Diperkaya dengan profil actor dan snippet target.
    """
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401

    cursor = request.args.get('cursor', '').strip()
    limit = request.args.get('limit', '20').strip()

    data = get_user_notifications(current_username, cursor=cursor, limit=limit)
    return jsonify({
        'result': 'success',
        'notifications': data['notifications'],
        'next_cursor': data['next_cursor'],
        'has_more': data['has_more'],
        'unread_count': data['unread_count']
    }), 200


@app.route('/api/notifications/unread_count', methods=['GET'])
def get_notifications_unread_count_api():
    """Mengambil jumlah notifikasi belum dibaca untuk pengguna aktif."""
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401

    count = get_unread_count(current_username)
    return jsonify({
        'result': 'success',
        'unread_count': count
    }), 200


@app.route('/api/notifications/<notification_id>/read', methods=['POST'])
def mark_notification_read_api(notification_id):
    """
    Menandai satu notifikasi sebagai telah dibaca.
    Memeriksa otentikasi, validitas ID, dan otorisasi kepemilikan (403 jika bukan pemilik).
    """
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401

    res = mark_notification_as_read(notification_id, current_username)
    if res['code'] != 200:
        return jsonify({'result': 'fail', 'msg': res['msg']}), res['code']

    return jsonify({
        'result': 'success',
        'msg': res['msg'],
        'unread_count': res['unread_count']
    }), 200


@app.route('/api/notifications/read_all', methods=['POST'])
def mark_all_notifications_read_api():
    """Menandai seluruh notifikasi milik pengguna aktif sebagai telah dibaca."""
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401

    res = mark_all_notifications_as_read(current_username)
    return jsonify({
        'result': 'success',
        'msg': res['msg'],
        'modified_count': res['modified_count'],
        'unread_count': 0
    }), 200


@app.route('/notifications', methods=['GET'])
def notifications_page():
    """Halaman web Notification Center."""
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return redirect(url_for('login'))

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
        user_info = db.users.find_one({'username': current_username}, {'_id': False})
        if not user_info:
            return redirect(url_for('login'))

        unread_count = get_unread_count(current_username)
        return render_template(
            'notifications.html',
            user_info=user_info,
            current_user=user_info,
            unread_count=unread_count
        )
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return redirect(url_for('login'))


MAX_EDIT_HISTORY_PER_POST = 20


def _build_edit_change_summary(
    old_content,
    new_content,
    old_img_count,
    new_img_count,
    removed_count,
    added_count,
):
    """Membangun ringkasan perubahan yang ringkas dan aman untuk catatan revisi."""
    parts = []
    if (old_content or '') != (new_content or ''):
        if not old_content and new_content:
            parts.append('Menambahkan teks')
        elif old_content and not new_content:
            parts.append('Menghapus teks')
        else:
            parts.append('Mengubah teks')
    if added_count > 0:
        parts.append(f'Menambah {added_count} gambar')
    if removed_count > 0:
        parts.append(f'Menghapus {removed_count} gambar')
    if not parts and old_img_count != new_img_count:
        parts.append('Mengubah media')
    return ' · '.join(parts) if parts else 'Memperbarui postingan'


def _cleanup_post_edit_history(post_ids):
    """Menghapus riwayat edit untuk satu atau lebih post_id dengan aman."""
    if not hasattr(db, 'post_edit_history') or not post_ids:
        return
    if isinstance(post_ids, str):
        db.post_edit_history.delete_many({'post_id': post_ids})
    else:
        pid_list = [str(pid) for pid in post_ids if pid]
        if pid_list:
            db.post_edit_history.delete_many({'post_id': {'$in': pid_list}})


def _record_post_edit_revision(
    target_pid,
    editor_username,
    version,
    old_content,
    new_content,
    old_tags,
    new_tags,
    old_img_count,
    new_img_count,
    removed_count,
    added_count,
    edited_at_iso,
):
    """Menyimpan snapshot revisi sebelumnya dan menjaga batas MAX_EDIT_HISTORY_PER_POST."""
    if not hasattr(db, 'post_edit_history'):
        return
    summary = _build_edit_change_summary(
        old_content,
        new_content,
        old_img_count,
        new_img_count,
        removed_count,
        added_count,
    )
    revision_doc = {
        'post_id': target_pid,
        'editor_username': editor_username,
        'version': int(version),
        'previous_content': old_content,
        'new_content': new_content,
        'previous_hashtags': list(old_tags or []),
        'new_hashtags': list(new_tags or []),
        'previous_image_count': int(old_img_count),
        'new_image_count': int(new_img_count),
        'removed_image_count': int(removed_count),
        'added_image_count': int(added_count),
        'change_summary': summary,
        'edited_at': edited_at_iso,
    }
    db.post_edit_history.insert_one(revision_doc)

    # Pangkas revisi paling lama agar jumlah riwayat per post tetap dibatasi MAX_EDIT_HISTORY_PER_POST
    revisions = list(
        db.post_edit_history.find(
            {'post_id': target_pid},
            {'_id': 1, 'version': 1, 'edited_at': 1},
        )
    )
    if len(revisions) > MAX_EDIT_HISTORY_PER_POST:
        revisions.sort(
            key=lambda r: (int(r.get('version') or 0), str(r.get('edited_at') or '')),
            reverse=True,
        )
        stale_ids = [r['_id'] for r in revisions[MAX_EDIT_HISTORY_PER_POST:] if r.get('_id') is not None]
        if stale_ids:
            db.post_edit_history.delete_many({'_id': {'$in': stale_ids}})


@app.route('/api/posts/<post_id>/edit', methods=['POST', 'PUT'])
@app.route('/edit_post', methods=['POST', 'PUT'])
def edit_post(post_id=None):
    """
    Endpoint pengeditan isi postingan milik pengguna sendiri.
    Memeriksa hak kepemilikan (403 jika bukan pemilik), validasi konten,
    mendeteksi no-op tanpa revisi kosong, dan menyimpan riwayat edit terbatas.
    """
    payload = get_current_user_from_token()
    if not payload:
        token_receive = request.cookies.get('mytoken')
        if not token_receive:
            return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401
    current_username = payload.get('id')

    target_pid = _extract_post_id(post_id)
    if not target_pid:
        return jsonify({'result': 'fail', 'msg': 'Post ID is required'}), 400

    if not ObjectId.is_valid(target_pid):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    post_doc = db.posts.find_one({'_id': ObjectId(target_pid)})
    if not post_doc:
        return jsonify({'result': 'fail', 'msg': 'Post not found'}), 404

    # Otorisasi kepemilikan postingan
    if post_doc.get('username') != current_username:
        return jsonify({'result': 'fail', 'msg': 'You do not have permission to edit this post'}), 403

    if post_doc.get('post_type') == 'repost':
        return jsonify({'result': 'fail', 'msg': 'Repost tidak dapat diedit.'}), 400

    if post_doc.get('publication_status') == 'publishing':
        return jsonify({'result': 'fail', 'msg': 'Postingan sedang dalam proses publikasi, coba sesaat lagi.'}), 409

    # Validasi konten & gambar baru
    new_content = None
    json_body = None
    if request.is_json:
        json_body = request.get_json(silent=True) or {}
        new_content = json_body.get('comment')
        if new_content is None:
            new_content = json_body.get('comment_give')
    if new_content is None:
        new_content = request.form.get('comment_give')
        if new_content is None:
            new_content = request.form.get('comment')

    if new_content is None:
        new_content = ''
    if not isinstance(new_content, str):
        return jsonify({'result': 'fail', 'msg': 'Invalid post content'}), 400
    new_content = new_content.strip()

    if len(new_content) > 5000:
        return jsonify({'result': 'fail', 'msg': 'Post content exceeds maximum length'}), 400

    existing_images = post_doc.get('images') if isinstance(post_doc.get('images'), list) else []

    # Cek apakah request menyertakan pengelolaan gambar (keep_images atau file baru)
    new_files = []
    for key in ('images', 'images[]', 'file_give'):
        new_files.extend([f for f in request.files.getlist(key) if f and getattr(f, 'filename', '')])

    has_keep_param = (
        (json_body is not None and 'keep_images' in json_body)
        or ('keep_images' in request.form)
    )

    if has_keep_param or new_files:
        if json_body is not None and 'keep_images' in json_body:
            raw_keep = json_body.get('keep_images') or []
            keep_filenames = set(raw_keep if isinstance(raw_keep, list) else [])
        elif 'keep_images' in request.form:
            keep_list = request.form.getlist('keep_images')
            if len(keep_list) == 1 and keep_list[0].strip().startswith('['):
                import json as _json
                try:
                    parsed_keep = _json.loads(keep_list[0])
                    keep_filenames = set(parsed_keep if isinstance(parsed_keep, list) else [])
                except Exception:
                    return jsonify({'result': 'fail', 'msg': 'Invalid keep_images format'}), 400
            else:
                keep_filenames = set(x.strip() for x in keep_list if x.strip())
        else:
            keep_filenames = {img.get('filename') for img in existing_images if img.get('filename')}

        kept_images = [img for img in existing_images if img.get('filename') in keep_filenames]
        removed_filenames = [
            img.get('filename') for img in existing_images
            if img.get('filename') and img.get('filename') not in keep_filenames
        ]
    else:
        kept_images = list(existing_images)
        removed_filenames = []

    if len(kept_images) + len(new_files) > MAX_POST_IMAGES_COUNT:
        return jsonify({
            'result': 'fail',
            'msg': f'Maksimal {MAX_POST_IMAGES_COUNT} gambar dalam satu postingan.'
        }), 400

    if not new_content and (len(kept_images) + len(new_files)) == 0:
        return jsonify({'result': 'fail', 'msg': 'Post content cannot be empty'}), 400

    validated_new = []
    for file_item in new_files:
        try:
            validated_new.append(validate_post_image_file(file_item))
        except ValueError as err:
            return jsonify({'result': 'fail', 'msg': str(err)}), 400

    # Deteksi apakah ada perubahan nyata sebelum menyimpan media/revisi
    old_content = (post_doc.get('comment') or '').strip()
    old_image_filenames = [img.get('filename') for img in existing_images if isinstance(img, dict) and img.get('filename')]
    kept_image_filenames = [img.get('filename') for img in kept_images if isinstance(img, dict) and img.get('filename')]
    content_changed = (new_content != old_content)
    media_changed = (len(validated_new) > 0) or (kept_image_filenames != old_image_filenames)

    if not content_changed and not media_changed:
        was_edited = bool(post_doc.get('is_edited', False))
        existing_edited_at = (post_doc.get('edited_at') or post_doc.get('updated_at')) if was_edited else None
        existing_tags = post_doc.get('hashtags') if isinstance(post_doc.get('hashtags'), list) else extract_hashtags(old_content)
        return jsonify({
            'result': 'success',
            'msg': 'Tidak ada perubahan pada postingan',
            'changed': False,
            'post_id': target_pid,
            'comment': old_content,
            'hashtags': existing_tags,
            'images': existing_images,
            'is_edited': was_edited,
            'edited_at': existing_edited_at,
            'updated_at': post_doc.get('updated_at'),
            'edit_count': int(post_doc.get('edit_count') or 0) if was_edited else 0,
        }), 200

    saved_new_images = []
    try:
        for data_bytes, ext, mime_type, _size in validated_new:
            saved_new_images.append(save_post_image_file(data_bytes, ext, mime_type))

        final_images = kept_images + saved_new_images
        tags = extract_hashtags(new_content)
        old_tags = post_doc.get('hashtags') if isinstance(post_doc.get('hashtags'), list) else extract_hashtags(old_content)
        now = datetime.now(timezone.utc).isoformat()

        updated_post = db.posts.find_one_and_update(
            {'_id': ObjectId(target_pid), 'username': current_username},
            {
                '$set': {
                    'comment': new_content,
                    'hashtags': tags,
                    'images': final_images,
                    'is_edited': True,
                    'edited_at': now,
                    'updated_at': now,
                },
                '$inc': {'edit_count': 1},
            },
            return_document=ReturnDocument.AFTER,
        )
        if not updated_post:
            raise RuntimeError('Post not found during update')

        new_version = int(updated_post.get('edit_count') or 1)
        _record_post_edit_revision(
            target_pid=target_pid,
            editor_username=current_username,
            version=new_version,
            old_content=old_content,
            new_content=new_content,
            old_tags=old_tags,
            new_tags=tags,
            old_img_count=len(existing_images),
            new_img_count=len(final_images),
            removed_count=len(removed_filenames),
            added_count=len(saved_new_images),
            edited_at_iso=now,
        )
    except Exception as exc:
        # Rollback gambar baru jika update DB gagal, dan biarkan gambar lama tetap aman
        for img in saved_new_images:
            safe_delete_post_image(img.get('filename'), check_db_refs=False)
        return jsonify({'result': 'fail', 'msg': f'Failed to update post: {exc}'}), 500

    # Hapus gambar lama yang sudah tidak dipakai hanya setelah update berhasil disimpan
    for old_fname in removed_filenames:
        safe_delete_post_image(old_fname, check_db_refs=True)

    return jsonify({
        'result': 'success',
        'msg': 'Post updated successfully',
        'changed': True,
        'post_id': target_pid,
        'comment': new_content,
        'hashtags': tags,
        'images': final_images,
        'is_edited': True,
        'edited_at': now,
        'updated_at': now,
        'edit_count': new_version,
    }), 200


@app.route('/api/posts/<post_id>/history', methods=['GET'])
@app.route('/api/posts/<post_id>/edit-history', methods=['GET'])
def get_post_edit_history_api(post_id):
    """Mengambil riwayat edit postingan — strictly owner-only."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not post_id or not ObjectId.is_valid(post_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    post_doc = db.posts.find_one({'_id': ObjectId(post_id)})
    if not post_doc:
        return jsonify({'result': 'fail', 'msg': 'Post not found'}), 404

    if post_doc.get('username') != current_username:
        return jsonify({'result': 'fail', 'msg': 'Hanya pemilik postingan yang dapat melihat riwayat edit.'}), 403

    revisions = []
    if hasattr(db, 'post_edit_history'):
        revisions = list(db.post_edit_history.find({'post_id': post_id}))
        revisions.sort(
            key=lambda r: (int(r.get('version') or 0), str(r.get('edited_at') or '')),
            reverse=True,
        )
        revisions = revisions[:MAX_EDIT_HISTORY_PER_POST]

    history_payload = []
    for rev in revisions:
        history_payload.append({
            '_id': str(rev.get('_id', '')),
            'post_id': rev.get('post_id', post_id),
            'editor_username': rev.get('editor_username', post_doc.get('username')),
            'version': int(rev.get('version') or 1),
            'previous_content': rev.get('previous_content', ''),
            'new_content': rev.get('new_content', ''),
            'previous_hashtags': rev.get('previous_hashtags') if isinstance(rev.get('previous_hashtags'), list) else [],
            'new_hashtags': rev.get('new_hashtags') if isinstance(rev.get('new_hashtags'), list) else [],
            'previous_image_count': int(rev.get('previous_image_count') or 0),
            'new_image_count': int(rev.get('new_image_count') or 0),
            'removed_image_count': int(rev.get('removed_image_count') or 0),
            'added_image_count': int(rev.get('added_image_count') or 0),
            'change_summary': rev.get('change_summary', 'Memperbarui postingan'),
            'edited_at': rev.get('edited_at'),
        })

    is_edited = bool(post_doc.get('is_edited', False))
    edited_at = (post_doc.get('edited_at') or post_doc.get('updated_at')) if is_edited else None

    return jsonify({
        'result': 'success',
        'post_id': post_id,
        'is_edited': is_edited,
        'edited_at': edited_at,
        'edit_count': int(post_doc.get('edit_count') or len(history_payload)) if is_edited else 0,
        'max_history': MAX_EDIT_HISTORY_PER_POST,
        'current_content': post_doc.get('comment', ''),
        'history': history_payload,
    }), 200


@app.route('/api/posts/<post_id>/delete', methods=['POST'])
@app.route('/delete_post', methods=['POST'])
def delete_post_endpoint(post_id=None):
    """
    Endpoint penghapusan postingan milik pengguna sendiri.
    Menghapus dokumen post dan membersihkan data referensi terkait (bookmarks, reactions, comments, images).
    """
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401

    target_pid = _extract_post_id(post_id)
    if not target_pid:
        return jsonify({'result': 'fail', 'msg': 'Post ID is required'}), 400

    if not ObjectId.is_valid(target_pid):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    post_doc = db.posts.find_one({'_id': ObjectId(target_pid)})
    if not post_doc:
        return jsonify({'result': 'fail', 'msg': 'Post not found'}), 404

    # Otorisasi kepemilikan postingan
    if post_doc.get('username') != current_username:
        return jsonify({'result': 'fail', 'msg': 'You do not have permission to delete this post'}), 403

    if post_doc.get('publication_status') == 'publishing':
        return jsonify({'result': 'fail', 'msg': 'Postingan sedang dalam proses publikasi, coba sesaat lagi.'}), 409

    # Hapus dokumen post dan seluruh dependensinya
    _delete_post_with_cascade(post_doc)

    return jsonify({
        'result': 'success',
        'msg': 'Post deleted successfully',
        'post_id': target_pid
    }), 200


@app.route('/api/posts/<post_id>', methods=['GET'])
def get_single_post_api(post_id):
    """Mengambil detail satu postingan beserta metadata lengkap (JSON)."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    if not post_id or not ObjectId.is_valid(post_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    post_doc = db.posts.find_one({'_id': ObjectId(post_id)})
    if not post_doc:
        return jsonify({'result': 'fail', 'msg': 'Post not found'}), 404

    if not _user_can_access_post(post_doc, payload.get('id')):
        return jsonify({'result': 'fail', 'msg': 'Postingan ini berasal dari komunitas privat.'}), 403

    enriched = enrich_posts_metadata([post_doc], payload.get('id'))
    return jsonify({
        'result': 'success',
        'post': enriched[0]
    }), 200


@app.route('/post/<post_id>', methods=['GET'])
def post_detail_page(post_id):
    """Halaman detail satu postingan (mendukung rich media, komentar, dan lightbox)."""
    payload = get_current_user_from_token()
    if not payload:
        return redirect(url_for('login'))

    current_username = payload.get('id')
    user_info = db.users.find_one({'username': current_username}, {'_id': False})
    if not user_info:
        return redirect(url_for('login'))

    if not post_id or not ObjectId.is_valid(post_id):
        return render_template('404.html', username=post_id, current_user=user_info), 404

    post_doc = db.posts.find_one({'_id': ObjectId(post_id)})
    if not post_doc or not _user_can_access_post(post_doc, current_username):
        return render_template('404.html', username=post_id, current_user=user_info), 404

    return render_template(
        'post_detail.html',
        user_info=user_info,
        current_user=user_info,
        post_id=post_id,
    )


@app.route('/api/posts/<post_id>/repost', methods=['POST'])
@app.route('/api/repost', methods=['POST'])
def repost_post(post_id=None):
    """
    Endpoint untuk melakukan repost postingan pengguna lain.
    Mencegah self-repost (400) dan duplicate repost (409).
    Mengirimkan notifikasi ke pembuat postingan asli.
    """
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401

    target_pid = _extract_post_id(post_id)
    if not target_pid:
        return jsonify({'result': 'fail', 'msg': 'Post ID is required'}), 400

    if not ObjectId.is_valid(target_pid):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    post_doc = db.posts.find_one({'_id': ObjectId(target_pid)})
    if not post_doc:
        return jsonify({'result': 'fail', 'msg': 'Post not found'}), 404

    # Jika target adalah repost, arahkan ke postingan asli
    actual_pid = target_pid
    actual_post = post_doc
    if post_doc.get('post_type') == 'repost' and post_doc.get('original_post_id'):
        actual_pid = post_doc.get('original_post_id')
        actual_post = db.posts.find_one({'_id': ObjectId(actual_pid)})
        if not actual_post:
            return jsonify({'result': 'fail', 'msg': 'Original post not found'}), 404

    # Cegah repost postingan milik sendiri atau dari komunitas privat non-anggota
    if not _user_can_access_post(actual_post, current_username):
        return jsonify({'result': 'fail', 'msg': 'Anda tidak dapat mengakses postingan komunitas privat ini.'}), 403
    if actual_post.get('username') == current_username:
        return jsonify({'result': 'fail', 'msg': 'Cannot repost your own post'}), 400

    # Cegah duplicate repost
    existing = db.posts.find_one({
        'username': current_username,
        'original_post_id': actual_pid,
        'post_type': 'repost'
    })
    if existing:
        return jsonify({
            'result': 'fail',
            'msg': 'Post already reposted',
            'is_reposted': True,
            'count_repost': count_reposts(actual_pid),
            'post_id': actual_pid
        }), 409

    user_info = db.users.find_one({'username': current_username}) or {}
    now = datetime.now(timezone.utc).isoformat()
    repost_doc = {
        'username': current_username,
        'profile_name': user_info.get('profile_name', current_username),
        'profile_pic_real': user_info.get('profile_pic_real', 'profile_pics/profile_placeholder.png'),
        'date': now,
        'post_type': 'repost',
        'original_post_id': actual_pid,
        'comment': ''
    }

    try:
        db.posts.insert_one(repost_doc)
    except DuplicateKeyError:
        return jsonify({
            'result': 'fail',
            'msg': 'Post already reposted',
            'is_reposted': True,
            'count_repost': count_reposts(actual_pid),
            'post_id': actual_pid
        }), 409

    # Kirim notifikasi ke pemilik postingan asli
    create_notification(
        recipient=actual_post.get('username'),
        actor=current_username,
        notif_type='repost',
        post_id=actual_pid
    )

    return jsonify({
        'result': 'success',
        'msg': 'Post reposted successfully',
        'is_reposted': True,
        'count_repost': count_reposts(actual_pid),
        'post_id': actual_pid
    }), 200


@app.route('/api/posts/<post_id>/unrepost', methods=['POST'])
@app.route('/api/unrepost', methods=['POST'])
def unrepost_post(post_id=None):
    """
    Endpoint untuk membatalkan repost suatu postingan.
    Bersifat idempotent dan aman jika repost tidak ditemukan.
    """
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401

    target_pid = _extract_post_id(post_id)
    if not target_pid:
        return jsonify({'result': 'fail', 'msg': 'Post ID is required'}), 400

    if not ObjectId.is_valid(target_pid):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    post_doc = db.posts.find_one({'_id': ObjectId(target_pid)})
    actual_pid = target_pid
    if post_doc and post_doc.get('post_type') == 'repost' and post_doc.get('original_post_id'):
        actual_pid = post_doc.get('original_post_id')

    # Hapus dokumen repost oleh pengguna ini
    db.posts.delete_many({
        'username': current_username,
        'original_post_id': actual_pid,
        'post_type': 'repost'
    })

    return jsonify({
        'result': 'success',
        'msg': 'Repost removed successfully',
        'is_reposted': False,
        'count_repost': count_reposts(actual_pid),
        'post_id': actual_pid
    }), 200


@app.route('/api/posts/<post_id>/quote', methods=['POST'])
@app.route('/api/quote', methods=['POST'])
def quote_post(post_id=None):
    """
    Endpoint untuk membuat quote post (membagikan postingan dengan komentar sendiri).
    Validasi batas panjang komentar (1-5000 karakter).
    Mengirimkan notifikasi quote ke pembuat postingan asli.
    """
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401

    target_pid = _extract_post_id(post_id)
    if not target_pid:
        return jsonify({'result': 'fail', 'msg': 'Post ID is required'}), 400

    if not ObjectId.is_valid(target_pid):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    post_doc = db.posts.find_one({'_id': ObjectId(target_pid)})
    if not post_doc:
        return jsonify({'result': 'fail', 'msg': 'Post not found'}), 404

    actual_pid = target_pid
    actual_post = post_doc
    if post_doc.get('post_type') == 'repost' and post_doc.get('original_post_id'):
        actual_pid = post_doc.get('original_post_id')
        actual_post = db.posts.find_one({'_id': ObjectId(actual_pid)})
        if not actual_post:
            return jsonify({'result': 'fail', 'msg': 'Original post not found'}), 404

    if not _user_can_access_post(actual_post, current_username):
        return jsonify({'result': 'fail', 'msg': 'Anda tidak dapat mengutip postingan dari komunitas privat.'}), 403

    # Ambil komentar kutipan dari JSON atau form-data
    content = None
    if request.is_json:
        content = (request.get_json(silent=True) or {}).get('comment')
    if not content:
        content = request.form.get('comment_give') or request.form.get('comment')

    if not content or not isinstance(content, str) or not content.strip():
        return jsonify({'result': 'fail', 'msg': 'Quote comment cannot be empty'}), 400

    content = content.strip()
    if len(content) > 5000:
        return jsonify({'result': 'fail', 'msg': 'Quote comment exceeds maximum length'}), 400

    user_info = db.users.find_one({'username': current_username}) or {}
    now = datetime.now(timezone.utc).isoformat()
    tags = extract_hashtags(content)
    quote_doc = {
        'username': current_username,
        'profile_name': user_info.get('profile_name', current_username),
        'profile_pic_real': user_info.get('profile_pic_real', 'profile_pics/profile_placeholder.png'),
        'comment': content,
        'date': now,
        'post_type': 'quote',
        'original_post_id': actual_pid,
        'hashtags': tags
    }

    res = db.posts.insert_one(quote_doc)
    new_quote_id = str(res.inserted_id)

    # Kirim notifikasi quote ke pembuat postingan asli
    create_notification(
        recipient=actual_post.get('username'),
        actor=current_username,
        notif_type='quote',
        post_id=actual_pid
    )

    return jsonify({
        'result': 'success',
        'msg': 'Quote post created successfully',
        'post_id': new_quote_id,
        'original_post_id': actual_pid,
        'comment': content
    }), 201  


def calculate_trending_score(post, now=None, period='all') -> float:
    """
    Menghitung skor trending sebuah postingan:
    - Bobot interaksi:
      Reaksi (heart, stars, thumbs) = 2.0 poin
      Komentar & balasan = 3.5 poin
      Repost / pembagian = 4.0 poin
      Bookmark = 2.5 poin
    - Faktor Recency / Time Decay:
      T = usia postingan dalam jam (minimum 0.1 jam)
      Gravity G: 'today'=1.2, 'week'=1.0, 'all'=0.7
      Score = (Total Engagement + 1.0) / (T + 2.0)^G
    """
    if now is None:
        now = datetime.now(timezone.utc)

    # 1. Hitung total poin interaksi
    reactions = (
        (post.get('count_heart', 0) * 2.0)
        + (post.get('count_stars', 0) * 2.0)
        + (post.get('count_thumbs', 0) * 2.0)
    )
    comments = post.get('count_comments', 0) * 3.5
    reposts = post.get('count_repost', 0) * 4.0
    bookmarks = (1 if post.get('is_bookmarked') else 0) * 2.5

    total_engagement = reactions + comments + reposts + bookmarks

    # 2. Hitung usia postingan dalam jam
    post_date_str = post.get('date')
    hours_age = 0.5
    if post_date_str:
        try:
            if post_date_str.endswith('Z'):
                post_dt = datetime.fromisoformat(post_date_str.replace('Z', '+00:00'))
            else:
                post_dt = datetime.fromisoformat(post_date_str)
            if post_dt.tzinfo is None:
                post_dt = post_dt.replace(tzinfo=timezone.utc)
            delta = now - post_dt
            hours_age = max(0.1, delta.total_seconds() / 3600.0)
        except Exception:
            hours_age = 1.0

    # 3. Penalti gravitasi berdasarkan periode waktu
    gravity = 0.7
    if period == 'today':
        gravity = 1.2
    elif period == 'week':
        gravity = 1.0

    score = (total_engagement + 1.0) / ((hours_age + 2.0) ** gravity)
    return round(score, 4)


@app.route('/explore', methods=['GET'])
def explore_page():
    """Halaman beranda Explore & Trending."""
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return redirect(url_for('login'))

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
        user_info = db.users.find_one({'username': current_username})
        if not user_info:
            return redirect(url_for('login'))

        unread_count = get_unread_count(current_username)
        trending_tags = get_trending_hashtags(limit=5)
        suggested_users = get_suggested_users(current_username, limit=4)

        return render_template(
            'explore.html',
            user_info=user_info,
            unread_count=unread_count,
            trending_tags=trending_tags,
            suggested_users=suggested_users
        )
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return redirect(url_for('login'))


@app.route('/explore/tags/<tag>', methods=['GET'])
def topic_page(tag):
    """Halaman Topik / Hashtag spesifik."""
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return redirect(url_for('login'))

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
        user_info = db.users.find_one({'username': current_username})
        if not user_info:
            return redirect(url_for('login'))

        clean_tag = tag.strip().lower().lstrip('#')
        total_posts = db.posts.count_documents({'hashtags': clean_tag, 'post_type': {'$ne': 'repost'}})
        unread_count = get_unread_count(current_username)
        trending_tags = get_trending_hashtags(limit=5)

        return render_template(
            'topic.html',
            user_info=user_info,
            tag=clean_tag,
            display_tag=f"#{clean_tag}",
            total_posts=total_posts,
            unread_count=unread_count,
            trending_tags=trending_tags
        )
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return redirect(url_for('login'))


@app.route('/api/trending', methods=['GET'])
def get_trending_posts():
    """
    Endpoint untuk mengambil daftar postingan trending dengan dukungan filter periode:
    - today: 24 jam terakhir (gravity 1.2)
    - week: 7 hari terakhir (gravity 1.0)
    - all: seluruh waktu dengan time decay (gravity 0.7)
    """
    token_receive = request.cookies.get('mytoken')
    current_username = None
    if token_receive:
        try:
            payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
            current_username = payload.get('id')
        except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
            pass

    period = request.args.get('period', 'all').lower().strip()
    if period not in ['today', 'week', 'all']:
        period = 'all'

    limit_raw = request.args.get('limit', '20').strip()
    try:
        limit = max(1, min(int(limit_raw), 50))
    except ValueError:
        limit = 20

    now = datetime.now(timezone.utc)
    match_query = {
        '$and': [
            {'post_type': {'$ne': 'repost'}, 'community_visibility': {'$ne': 'private'}},
            PUBLISHED_POST_FILTER,
        ]
    }
    if current_username:
        blocked_or_muted = get_all_blocked_relation_usernames(current_username) | set(get_muted_usernames(current_username))
        if blocked_or_muted:
            match_query['$and'].append({'username': {'$nin': list(blocked_or_muted)}})

    if period == 'today':
        cutoff = (now - timedelta(days=1)).isoformat()
        match_query['$and'].append({'date': {'$gte': cutoff}})
    elif period == 'week':
        cutoff = (now - timedelta(days=7)).isoformat()
        match_query['$and'].append({'date': {'$gte': cutoff}})

    candidate_posts = list(db.posts.find(match_query).sort([('date', -1)]).limit(100))
    if not candidate_posts:
        return jsonify({
            'result': 'success',
            'posts': [],
            'period': period,
            'total': 0
        }), 200

    enriched = enrich_posts_metadata(candidate_posts, current_username)
    for p in enriched:
        p['trending_score'] = calculate_trending_score(p, now=now, period=period)

    # Urutkan berdasarkan skor trending tertinggi
    enriched.sort(key=lambda p: (p['trending_score'], p.get('date', '')), reverse=True)
    trending_posts = enriched[:limit]

    return jsonify({
        'result': 'success',
        'posts': trending_posts,
        'period': period,
        'total': len(trending_posts)
    }), 200


@app.route('/api/trending/hashtags', methods=['GET'])
def get_trending_hashtags_api():
    """Mengembalikan daftar hashtag yang sedang trending beserta jumlah postingannya."""
    period = request.args.get('period', 'all').lower().strip()
    limit_raw = request.args.get('limit', '10').strip()
    try:
        limit = max(1, min(int(limit_raw), 30))
    except ValueError:
        limit = 10

    hashtags = get_trending_hashtags(limit=limit, period=period)
    return jsonify({
        'result': 'success',
        'hashtags': hashtags,
        'period': period,
        'total': len(hashtags)
    }), 200


@app.route('/api/discover/people', methods=['GET'])
def get_discover_people_api():
    """
    Mengembalikan daftar rekomendasi pengguna (suggested users) untuk current_username.
    Memeriksa otentikasi JWT.
    """
    token_receive = request.cookies.get('mytoken')
    if not token_receive:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    try:
        payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
        current_username = payload.get('id')
    except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
        return jsonify({'result': 'fail', 'msg': 'Session expired or invalid'}), 401

    limit_raw = request.args.get('limit', '5').strip()
    try:
        limit = max(1, min(int(limit_raw), 20))
    except ValueError:
        limit = 5

    people = get_suggested_users(current_username=current_username, limit=limit)
    return jsonify({
        'result': 'success',
        'users': people,
        'total': len(people)
    }), 200


@app.route('/api/tags/<tag>/posts', methods=['GET'])
def get_tag_posts_api(tag):
    """
    Mengambil postingan yang memiliki hashtag tertentu.
    Mendukung pengurutan 'trending' atau 'latest', serta pagination cursor.
    """
    token_receive = request.cookies.get('mytoken')
    current_username = None
    if token_receive:
        try:
            payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
            current_username = payload.get('id')
        except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
            pass

    if not tag or not isinstance(tag, str) or not tag.strip():
        return jsonify({'result': 'fail', 'msg': 'Invalid hashtag'}), 400

    clean_tag = tag.strip().lower().lstrip('#')
    sort_mode = request.args.get('sort', 'trending').lower().strip()
    limit_raw = request.args.get('limit', '20').strip()
    cursor = request.args.get('cursor', '').strip()

    try:
        limit = max(1, min(int(limit_raw), 50))
    except ValueError:
        limit = 20

    base_tag_q = {'hashtags': clean_tag, 'post_type': {'$ne': 'repost'}, 'community_visibility': {'$ne': 'private'}}
    if current_username:
        blocked_or_muted = get_all_blocked_relation_usernames(current_username) | set(get_muted_usernames(current_username))
        if blocked_or_muted:
            base_tag_q['username'] = {'$nin': list(blocked_or_muted)}
    query = {'$and': [base_tag_q, PUBLISHED_POST_FILTER]}
    total_count = db.posts.count_documents(query)

    if sort_mode == 'latest':
        if cursor and ObjectId.is_valid(cursor):
            anchor = db.posts.find_one({'_id': ObjectId(cursor)})
            if anchor:
                query = {
                    '$and': [
                        query,
                        {'$or': [
                            {'date': {'$lt': anchor.get('date', '')}},
                            {'date': anchor.get('date', ''), '_id': {'$lt': anchor['_id']}}
                        ]}
                    ]
                }
        posts = list(db.posts.find(query).sort([('date', -1), ('_id', -1)]).limit(limit))
        enriched = enrich_posts_metadata(posts, current_username)
        has_more = (len(posts) == limit)
        next_cursor = str(posts[-1]['_id']) if has_more else None
        return jsonify({
            'result': 'success',
            'tag': clean_tag,
            'posts': enriched,
            'total_count': total_count,
            'has_more': has_more,
            'next_cursor': next_cursor,
            'sort': 'latest'
        }), 200
    else:
        # Trending sort
        posts = list(db.posts.find(query).sort([('date', -1)]).limit(100))
        enriched = enrich_posts_metadata(posts, current_username)
        now = datetime.now(timezone.utc)
        for p in enriched:
            p['trending_score'] = calculate_trending_score(p, now=now, period='all')
        enriched.sort(key=lambda p: (p['trending_score'], p.get('date', '')), reverse=True)
        results = enriched[:limit]
        return jsonify({
            'result': 'success',
            'tag': clean_tag,
            'posts': results,
            'total_count': total_count,
            'has_more': False,
            'next_cursor': None,
            'sort': 'trending'
        }), 200


@app.route('/api/search', methods=['GET'])
def search_api():
    """
    Pencarian menyeluruh di Sweeter:
    - User (berdasarkan username dan profile_name)
    - Postingan (berdasarkan teks comment)
    - Hashtag (berdasarkan nama tag)
    Dilengkapi pengamanan regex escaping untuk mencegah ReDoS & injection.
    """
    token_receive = request.cookies.get('mytoken')
    current_username = None
    if token_receive:
        try:
            payload = jwt.decode(token_receive, SECRET_KEY, algorithms=['HS256'])
            current_username = payload.get('id')
        except (jwt.ExpiredSignatureError, jwt.exceptions.PyJWTError):
            pass

    q = request.args.get('q', '').strip()
    if not q:
        return jsonify({'result': 'fail', 'msg': 'Search query cannot be empty'}), 400

    if len(q) > 100:
        return jsonify({'result': 'fail', 'msg': 'Search query exceeds maximum length of 100 characters'}), 400

    search_type = request.args.get('type', 'all').lower().strip()
    limit_raw = request.args.get('limit', '20').strip()
    try:
        limit = max(1, min(int(limit_raw), 50))
    except ValueError:
        limit = 20

    safe_q = re.escape(q)
    results = {'result': 'success', 'query': q, 'type': search_type, 'users': [], 'posts': [], 'hashtags': []}
    blocked_or_muted = get_all_blocked_relation_usernames(current_username) | set(get_muted_usernames(current_username)) if current_username else set()

    # 1. Search Users
    if search_type in ['all', 'users']:
        clean_user_q = re.escape(q.lstrip('@').strip())
        user_matches = list(db.users.find({
            '$or': [
                {'username': {'$regex': clean_user_q, '$options': 'i'}},
                {'profile_name': {'$regex': clean_user_q, '$options': 'i'}}
            ]
        }, {'password': 0}).limit(limit * 2))

        for u in user_matches:
            uname = u['username']
            if uname in blocked_or_muted:
                continue
            results['users'].append({
                'username': uname,
                'profile_name': u.get('profile_name', uname),
                'profile_pic_real': u.get('profile_pic_real', 'profile_pics/profile_placeholder.png'),
                'profile_info': u.get('profile_info', ''),
                'follower_count': count_followers(uname),
                'is_following': is_following(current_username, uname) if current_username else False,
                'is_mine': (uname == current_username)
            })
            if len(results['users']) >= limit:
                break

    # 2. Search Hashtags (tanpa membocorkan postingan komunitas private)
    if search_type in ['all', 'tags'] or q.startswith('#'):
        clean_tag_q = q.lstrip('#').lower().strip()
        if clean_tag_q:
            safe_tag_q = re.escape(clean_tag_q)
            pipeline = [
                {'$match': {'$and': [{'hashtags': {'$regex': safe_tag_q, '$options': 'i'}, 'post_type': {'$ne': 'repost'}, 'community_visibility': {'$ne': 'private'}}, PUBLISHED_POST_FILTER]}},
                {'$unwind': '$hashtags'},
                {'$match': {'hashtags': {'$regex': safe_tag_q, '$options': 'i'}}},
                {'$group': {'_id': '$hashtags', 'post_count': {'$sum': 1}}},
                {'$sort': {'post_count': -1}},
                {'$limit': limit}
            ]
            tag_matches = list(db.posts.aggregate(pipeline))
            for t in tag_matches:
                t_name = t['_id']
                results['hashtags'].append({
                    'tag': t_name,
                    'display_tag': f"#{t_name}",
                    'post_count': t['post_count'],
                    'url': f"/explore/tags/{t_name}"
                })

    # 3. Search Posts
    if search_type in ['all', 'posts']:
        base_post_q = {'comment': {'$regex': safe_q, '$options': 'i'}, 'post_type': {'$ne': 'repost'}, 'community_visibility': {'$ne': 'private'}}
        if blocked_or_muted:
            base_post_q['username'] = {'$nin': list(blocked_or_muted)}
        post_query = {'$and': [base_post_q, PUBLISHED_POST_FILTER]}
        post_matches = list(db.posts.find(post_query).sort([('date', -1)]).limit(limit))
        results['posts'] = enrich_posts_metadata(post_matches, current_username)

    return jsonify(results), 200  


# ==========================================
# DRAFT POSTS & AUTOSAVE SUBSYSTEM
# ==========================================

DRAFT_RATE_LIMIT_MAX = int(os.getenv("DRAFT_RATE_LIMIT_MAX", "60"))
DRAFT_RATE_LIMIT_WINDOW = int(os.getenv("DRAFT_RATE_LIMIT_WINDOW", "60"))
_draft_rate_buckets = defaultdict(deque)
_draft_rate_lock = threading.Lock()


def _check_draft_rate_limit(username: str) -> bool:
    """Sliding-window per-user rate limiter untuk melindungi endpoint draft/autosave dari penyalahgunaan."""
    if app.config.get("DISABLE_DRAFT_RATE_LIMIT"):
        return True
    now_ts = time.monotonic()
    cutoff = now_ts - DRAFT_RATE_LIMIT_WINDOW
    with _draft_rate_lock:
        bucket = _draft_rate_buckets[username]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= DRAFT_RATE_LIMIT_MAX:
            return False
        bucket.append(now_ts)
    return True


def _serialize_draft(doc: dict) -> dict:
    """Mengubah dokumen MongoDB draft menjadi dictionary siap-JSON yang aman."""
    if not doc:
        return None
    return {
        '_id': str(doc['_id']),
        'user_id': doc.get('user_id', ''),
        'content': doc.get('content', ''),
        'images': doc.get('images') if isinstance(doc.get('images'), list) else [],
        'version': int(doc.get('version', 1)),
        'client_draft_key': doc.get('client_draft_key'),
        'created_at': doc.get('created_at', ''),
        'updated_at': doc.get('updated_at', ''),
        'last_saved_at': doc.get('last_saved_at', doc.get('updated_at', '')),
    }


def _parse_draft_request_payload(existing_images=None):
    """
    Mengekstrak dan memvalidasi payload draft dari JSON atau multipart/form-data.
    Mengembalikan dict berisi: content, kept_images, removed_filenames, new_files,
    version, client_seq, client_draft_key, atau melempar ValueError.
    """
    json_body = request.get_json(silent=True) if request.is_json else None

    if json_body is not None:
        raw_content = json_body.get('content')
        if raw_content is None:
            raw_content = json_body.get('comment')
        raw_version = json_body.get('version')
        raw_seq = json_body.get('client_seq')
        raw_key = json_body.get('client_draft_key')
        has_keep_param = ('keep_images' in json_body)
        raw_keep = json_body.get('keep_images')
    else:
        raw_content = request.form.get('content')
        if raw_content is None:
            raw_content = request.form.get('comment_give') or request.form.get('comment')
        raw_version = request.form.get('version')
        raw_seq = request.form.get('client_seq')
        raw_key = request.form.get('client_draft_key')
        has_keep_param = ('keep_images' in request.form)
        raw_keep = request.form.getlist('keep_images') if has_keep_param else None

    if raw_content is None:
        content = ''
    elif isinstance(raw_content, str):
        content = raw_content.strip()
    else:
        raise ValueError('Format konten draft tidak valid.')

    if len(content) > 5000:
        raise ValueError('Panjang konten draft melebihi batas maksimal 5000 karakter.')

    # Parse version & client_seq opsional untuk kontrol konkurensi
    version = None
    if raw_version not in (None, ''):
        try:
            version = int(raw_version)
            if version < 0:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError('Parameter version tidak valid.')

    client_seq = None
    if raw_seq not in (None, ''):
        try:
            client_seq = int(raw_seq)
            if client_seq < 0:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError('Parameter client_seq tidak valid.')

    client_draft_key = None
    if isinstance(raw_key, str) and raw_key.strip():
        clean_key = raw_key.strip()
        if len(clean_key) > 100 or not re.match(r'^[a-zA-Z0-9_-]+$', clean_key):
            raise ValueError('Parameter client_draft_key tidak valid.')
        client_draft_key = clean_key

    # Kelola gambar yang dipertahankan vs gambar baru
    base_images = list(existing_images) if isinstance(existing_images, list) else []
    new_files = []
    for key in ('images', 'images[]', 'file_give'):
        new_files.extend(request.files.getlist(key))

    if has_keep_param:
        if isinstance(raw_keep, list):
            if len(raw_keep) == 1 and isinstance(raw_keep[0], str) and raw_keep[0].strip().startswith('['):
                try:
                    parsed = json.loads(raw_keep[0])
                    keep_filenames = {str(x).strip() for x in (parsed if isinstance(parsed, list) else []) if str(x).strip()}
                except Exception:
                    raise ValueError('Format keep_images tidak valid.')
            else:
                keep_filenames = {str(x).strip() for x in raw_keep if str(x).strip()}
        elif isinstance(raw_keep, str) and raw_keep.strip().startswith('['):
            try:
                parsed = json.loads(raw_keep)
                keep_filenames = {str(x).strip() for x in (parsed if isinstance(parsed, list) else []) if str(x).strip()}
            except Exception:
                raise ValueError('Format keep_images tidak valid.')
        else:
            keep_filenames = set()

        kept_images = [img for img in base_images if img.get('filename') in keep_filenames]
        removed_filenames = [
            img.get('filename') for img in base_images
            if img.get('filename') and img.get('filename') not in keep_filenames
        ]
    else:
        kept_images = list(base_images)
        removed_filenames = []

    if len(kept_images) + len(new_files) > MAX_POST_IMAGES_COUNT:
        raise ValueError(f'Maksimal {MAX_POST_IMAGES_COUNT} gambar dalam satu draft.')

    return {
        'content': content,
        'kept_images': kept_images,
        'removed_filenames': removed_filenames,
        'new_files': new_files,
        'version': version,
        'client_seq': client_seq,
        'client_draft_key': client_draft_key,
    }


def _get_owned_draft_or_error(draft_id: str, current_username: str):
    """Memvalidasi format draft_id, keberadaan dokumen, dan kepemilikan oleh current_username."""
    if not draft_id or not ObjectId.is_valid(draft_id):
        return None, (jsonify({'result': 'fail', 'msg': 'Invalid draft ID format'}), 400)

    draft_doc = db.drafts.find_one({'_id': ObjectId(draft_id)})
    if not draft_doc:
        return None, (jsonify({'result': 'fail', 'msg': 'Draft not found'}), 404)

    if draft_doc.get('user_id') != current_username:
        return None, (jsonify({'result': 'fail', 'msg': 'You do not have permission to access this draft'}), 403)

    return draft_doc, None


@app.route('/drafts', methods=['GET'])
def drafts_page():
    """Halaman khusus manajemen draft postingan milik pengguna yang terautentikasi."""
    payload = get_current_user_from_token()
    if not payload:
        return redirect(url_for('login'))

    current_username = payload.get('id')
    user_info = db.users.find_one({'username': current_username}, {'_id': False})
    if not user_info:
        return redirect(url_for('login'))

    draft_count = db.drafts.count_documents({'user_id': current_username})
    return render_template(
        'drafts.html',
        user_info=user_info,
        current_user=user_info,
        draft_count=draft_count,
    )


@app.route('/api/drafts/count', methods=['GET'])
def get_drafts_count_api():
    """Mengembalikan jumlah draft tersimpan milik pengguna aktif."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    count = db.drafts.count_documents({'user_id': payload.get('id')})
    return jsonify({'result': 'success', 'draft_count': count}), 200


@app.route('/api/drafts', methods=['GET'])
def list_drafts_api():
    """Mengambil daftar draft milik pengguna aktif, diurutkan dari pembaruan terbaru, dengan cursor pagination."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    cursor = request.args.get('cursor', '').strip()
    limit_raw = request.args.get('limit', '20').strip()
    try:
        limit = max(1, min(int(limit_raw), 50))
    except ValueError:
        return jsonify({'result': 'fail', 'msg': 'Invalid limit parameter'}), 400

    query = {'user_id': current_username}
    total_count = db.drafts.count_documents({'user_id': current_username})

    if cursor:
        if not ObjectId.is_valid(cursor):
            return jsonify({'result': 'fail', 'msg': 'Invalid cursor parameter'}), 400
        anchor = db.drafts.find_one({'_id': ObjectId(cursor), 'user_id': current_username})
        if not anchor:
            return jsonify({'result': 'fail', 'msg': 'Cursor not found'}), 404
        anchor_ts = anchor.get('updated_at', '')
        query = {
            '$and': [
                {'user_id': current_username},
                {'$or': [
                    {'updated_at': {'$lt': anchor_ts}},
                    {'updated_at': anchor_ts, '_id': {'$lt': anchor['_id']}}
                ]}
            ]
        }

    docs = list(db.drafts.find(query).sort([('updated_at', -1), ('_id', -1)]).limit(limit))
    drafts = [_serialize_draft(d) for d in docs]
    has_more = (len(docs) == limit)
    next_cursor = str(docs[-1]['_id']) if has_more else None

    return jsonify({
        'result': 'success',
        'drafts': drafts,
        'total_count': total_count,
        'has_more': has_more,
        'next_cursor': next_cursor,
    }), 200


@app.route('/api/drafts', methods=['POST'])
def create_draft_api():
    """
    Membuat draft baru (manual save maupun autosave awal).
    Menggunakan client_draft_key opsional untuk mencegah duplikasi dari request bersamaan/klik ganda.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not _check_draft_rate_limit(current_username):
        return jsonify({'result': 'fail', 'msg': 'Terlalu banyak permintaan penyimpanan draft. Coba sesaat lagi.'}), 429

    try:
        parsed = _parse_draft_request_payload(existing_images=None)
    except ValueError as err:
        return jsonify({'result': 'fail', 'msg': str(err)}), 400

    content = parsed['content']
    new_files = parsed['new_files']
    client_key = parsed['client_draft_key']

    if not content and len(new_files) == 0:
        return jsonify({'result': 'fail', 'msg': 'Konten draft atau minimal satu gambar wajib diisi.'}), 400

    # Validasi seluruh gambar sebelum menulis ke disk
    validated_new = []
    for f in new_files:
        try:
            validated_new.append(validate_post_image_file(f))
        except ValueError as err:
            return jsonify({'result': 'fail', 'msg': str(err)}), 400

    # Idempotency check jika client_draft_key sudah ada untuk user ini
    if client_key:
        existing_by_key = db.drafts.find_one({'user_id': current_username, 'client_draft_key': client_key})
        if existing_by_key:
            return _perform_draft_update(existing_by_key, parsed, validated_new, status_code=200)

    saved_images = []
    try:
        for data_bytes, ext, mime_type, _size in validated_new:
            saved_images.append(save_post_image_file(data_bytes, ext, mime_type))

        now_iso = datetime.now(timezone.utc).isoformat()
        doc = {
            'user_id': current_username,
            'content': content,
            'images': saved_images,
            'version': 1,
            'last_client_seq': parsed['client_seq'] or 0,
            'created_at': now_iso,
            'updated_at': now_iso,
            'last_saved_at': now_iso,
        }
        if client_key:
            doc['client_draft_key'] = client_key

        try:
            res = db.drafts.insert_one(doc)
        except DuplicateKeyError:
            # Jika race condition menyisipkan key yang sama bersamaan, rollback file baru dan update dokumen yang ada
            for img in saved_images:
                safe_delete_post_image(img.get('filename'), check_db_refs=False)
            saved_images = []
            existing_by_key = db.drafts.find_one({'user_id': current_username, 'client_draft_key': client_key})
            if existing_by_key:
                return _perform_draft_update(existing_by_key, parsed, validated_new, status_code=200)
            raise

        doc['_id'] = res.inserted_id
        return jsonify({
            'result': 'success',
            'msg': 'Draft berhasil disimpan.',
            'draft': _serialize_draft(doc),
        }), 201
    except Exception as exc:
        for img in saved_images:
            safe_delete_post_image(img.get('filename'), check_db_refs=False)
        return jsonify({'result': 'fail', 'msg': f'Gagal menyimpan draft: {exc}'}), 500


def _perform_draft_update(draft_doc: dict, parsed: dict, validated_new: list, status_code: int = 200):
    """Helper internal pembaruan draft dengan proteksi version/sequence dan rollback aman."""
    draft_id = str(draft_doc['_id'])
    current_version = int(draft_doc.get('version', 1))
    last_seq = int(draft_doc.get('last_client_seq', 0))

    req_version = parsed.get('version')
    if req_version is not None and req_version < current_version:
        return jsonify({
            'result': 'fail',
            'code': 'STALE_VERSION',
            'msg': 'Versi draft lebih lama diabaikan agar tidak menimpa perubahan terbaru.',
            'current_version': current_version,
        }), 409

    req_seq = parsed.get('client_seq')
    if req_seq is not None and req_seq < last_seq:
        return jsonify({
            'result': 'fail',
            'code': 'STALE_SEQUENCE',
            'msg': 'Request autosave kadaluarsa diabaikan.',
            'current_version': current_version,
        }), 409

    content = parsed['content']
    kept_images = parsed['kept_images']
    removed_filenames = parsed['removed_filenames']

    if not content and (len(kept_images) + len(validated_new)) == 0:
        return jsonify({'result': 'fail', 'msg': 'Konten draft atau minimal satu gambar wajib diisi.'}), 400

    saved_new_images = []
    try:
        for data_bytes, ext, mime_type, _size in validated_new:
            saved_new_images.append(save_post_image_file(data_bytes, ext, mime_type))

        final_images = kept_images + saved_new_images
        now_iso = datetime.now(timezone.utc).isoformat()
        new_version = current_version + 1
        new_seq = req_seq if req_seq is not None else last_seq

        db.drafts.update_one(
            {'_id': draft_doc['_id']},
            {'$set': {
                'content': content,
                'images': final_images,
                'version': new_version,
                'last_client_seq': new_seq,
                'updated_at': now_iso,
                'last_saved_at': now_iso,
            }}
        )
    except Exception as exc:
        for img in saved_new_images:
            safe_delete_post_image(img.get('filename'), check_db_refs=False)
        return jsonify({'result': 'fail', 'msg': f'Gagal memperbarui draft: {exc}'}), 500

    for old_fname in removed_filenames:
        safe_delete_post_image(old_fname, check_db_refs=True)

    updated_doc = db.drafts.find_one({'_id': draft_doc['_id']}) or {
        **draft_doc,
        'content': content,
        'images': final_images,
        'version': new_version,
        'updated_at': now_iso,
        'last_saved_at': now_iso,
    }
    return jsonify({
        'result': 'success',
        'msg': 'Draft diperbarui.',
        'draft': _serialize_draft(updated_doc),
    }), status_code


@app.route('/api/drafts/<draft_id>', methods=['GET'])
def get_single_draft_api(draft_id):
    """Mengambil satu dokumen draft milik pengguna aktif."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    draft_doc, err_resp = _get_owned_draft_or_error(draft_id, payload.get('id'))
    if err_resp:
        return err_resp

    return jsonify({
        'result': 'success',
        'draft': _serialize_draft(draft_doc),
    }), 200


@app.route('/api/drafts/<draft_id>', methods=['PUT', 'POST'])
def update_draft_api(draft_id):
    """Memperbarui draft yang sudah ada (digunakan oleh autosave dan manual save)."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not _check_draft_rate_limit(current_username):
        return jsonify({'result': 'fail', 'msg': 'Terlalu banyak permintaan penyimpanan draft. Coba sesaat lagi.'}), 429

    draft_doc, err_resp = _get_owned_draft_or_error(draft_id, current_username)
    if err_resp:
        return err_resp

    existing_images = draft_doc.get('images') if isinstance(draft_doc.get('images'), list) else []
    try:
        parsed = _parse_draft_request_payload(existing_images=existing_images)
    except ValueError as err:
        return jsonify({'result': 'fail', 'msg': str(err)}), 400

    validated_new = []
    for f in parsed['new_files']:
        try:
            validated_new.append(validate_post_image_file(f))
        except ValueError as err:
            return jsonify({'result': 'fail', 'msg': str(err)}), 400

    return _perform_draft_update(draft_doc, parsed, validated_new, status_code=200)


@app.route('/api/drafts/<draft_id>', methods=['DELETE'])
@app.route('/api/drafts/<draft_id>/delete', methods=['POST'])
def delete_draft_api(draft_id):
    """Menghapus draft milik pengguna aktif dan membersihkan file gambar yang tidak lagi direferensikan."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    draft_doc, err_resp = _get_owned_draft_or_error(draft_id, current_username)
    if err_resp:
        return err_resp

    db.drafts.delete_one({'_id': ObjectId(draft_id)})

    for img in (draft_doc.get('images') or []):
        if isinstance(img, dict) and img.get('filename'):
            safe_delete_post_image(img['filename'], check_db_refs=True)

    return jsonify({
        'result': 'success',
        'msg': 'Draft berhasil dihapus.',
        'draft_id': draft_id,
    }), 200


@app.route('/api/drafts/<draft_id>/publish', methods=['POST'])
def publish_draft_api(draft_id):
    """
    Memublikasikan draft menjadi postingan publik:
    1. Memvalidasi kepemilikan draft & mengunci secara atomik (is_publishing) agar klik ganda tidak membuat duplikat.
    2. Menggunakan kembali _create_published_post() tanpa menduplikasi logika pembuatan postingan.
    3. Menghapus draft HANYA setelah postingan publik berhasil disimpan; gagal -> draft tetap utuh.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    draft_doc, err_resp = _get_owned_draft_or_error(draft_id, current_username)
    if err_resp:
        return err_resp

    user_info = db.users.find_one({'username': current_username})
    if not user_info:
        return jsonify({'result': 'fail', 'msg': 'User profile not found'}), 404

    # Kunci draft secara atomik untuk mencegah duplikasi publikasi dari request paralel/berulang
    lock_res = db.drafts.update_one(
        {'_id': ObjectId(draft_id), 'user_id': current_username, 'is_publishing': {'$ne': True}},
        {'$set': {'is_publishing': True}}
    )
    if getattr(lock_res, 'modified_count', 0) == 0:
        return jsonify({
            'result': 'fail',
            'msg': 'Draft sedang dipublikasikan atau sudah dipublikasikan.'
        }), 409

    saved_new_images = []
    try:
        # Jika request publish membawa pembaruan terakhir dari editor (JSON/multipart), gunakan; jika kosong pakai draft tersimpan
        has_inline_payload = bool(
            request.is_json
            or request.form
            or request.files
        )
        existing_images = draft_doc.get('images') if isinstance(draft_doc.get('images'), list) else []

        if has_inline_payload:
            parsed = _parse_draft_request_payload(existing_images=existing_images)
            final_content = parsed['content']
            kept_images = parsed['kept_images']
            removed_filenames = parsed['removed_filenames']

            validated_new = []
            for f in parsed['new_files']:
                validated_new.append(validate_post_image_file(f))

            for data_bytes, ext, mime_type, _size in validated_new:
                saved_new_images.append(save_post_image_file(data_bytes, ext, mime_type))

            final_images = kept_images + saved_new_images
        else:
            final_content = (draft_doc.get('content') or '').strip()
            final_images = list(existing_images)
            removed_filenames = []

        date_str = request.form.get('date_give') if request.form else None
        if not date_str and request.is_json:
            date_str = (request.get_json(silent=True) or {}).get('date_give')

        created_post = _create_published_post(
            user_info=user_info,
            comment_text=final_content,
            date_str=date_str,
            images_list=final_images,
        )
    except ValueError as err:
        # Validasi gagal -> batalkan file baru, buka kunci draft agar tetap utuh
        for img in saved_new_images:
            safe_delete_post_image(img.get('filename'), check_db_refs=False)
        db.drafts.update_one({'_id': ObjectId(draft_id)}, {'$set': {'is_publishing': False}})
        return jsonify({'result': 'fail', 'msg': str(err)}), 400
    except Exception as exc:
        for img in saved_new_images:
            safe_delete_post_image(img.get('filename'), check_db_refs=False)
        db.drafts.update_one({'_id': ObjectId(draft_id)}, {'$set': {'is_publishing': False}})
        return jsonify({'result': 'fail', 'msg': f'Gagal memublikasikan draft: {exc}'}), 500

    # Hanya hapus draft setelah postingan publik berhasil tersimpan
    db.drafts.delete_one({'_id': ObjectId(draft_id)})

    # Bersihkan file draft yang dibuang saat publish (jika ada)
    for old_fname in removed_filenames:
        safe_delete_post_image(old_fname, check_db_refs=True)

    return jsonify({
        'result': 'success',
        'msg': 'Draft berhasil dipublikasikan.',
        'post_id': created_post['_id'],
        'post': created_post,
        'draft_id': draft_id,
    }), 201


# ==========================================
# COMMUNITY / CIRCLES SUBSYSTEM
# ==========================================

COMMUNITY_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]$")
RESERVED_COMMUNITY_SLUGS = {
    "all", "discover", "joined", "created", "invited", "new", "create",
    "edit", "delete", "api", "admin", "settings", "members", "requests",
}


def _normalize_community_slug(raw_val: str) -> str:
    """Menormalisasi string menjadi candidate slug huruf kecil dengan tanda hubung."""
    if not raw_val or not isinstance(raw_val, str):
        return ""
    s = raw_val.strip().lower()
    s = re.sub(r"[\s_]+", "-", s)
    s = re.sub(r"[^a-z0-9-]", "", s)
    s = re.sub(r"-{2,}", "-", s).strip("-")
    return s


def _sync_community_member_count(community_id: str) -> int:
    """Menghitung ulang dan menyinkronkan member_count di db.communities secara akurat."""
    cid = str(community_id)
    cnt = db.community_members.count_documents({"community_id": cid})
    db.communities.update_one({"_id": ObjectId(cid)}, {"$set": {"member_count": cnt}})
    return cnt


def _resolve_community(identifier: str):
    """Mencari komunitas berdasarkan slug (prioritas) atau ObjectId."""
    if not identifier or not isinstance(identifier, str):
        return None
    clean = identifier.strip()
    if not clean:
        return None
    doc = db.communities.find_one({"slug": clean.lower()})
    if doc:
        return doc
    if ObjectId.is_valid(clean):
        return db.communities.find_one({"_id": ObjectId(clean)})
    return None


def _serialize_community(doc: dict, current_username: str = None) -> dict:
    """Menserialisasi dokumen komunitas lengkap dengan status keanggotaan, peran, dan aturan."""
    cid = str(doc["_id"])
    membership = _get_community_membership(cid, current_username) if current_username else None
    is_member = bool(membership)
    my_role = membership.get("role") if membership else None
    is_owner = bool(current_username and (doc.get("creator_id") == current_username or my_role in ("creator", "owner")))
    if is_owner and not my_role:
        my_role = "creator"
    is_moderator = (my_role == "moderator")
    can_manage = bool(is_owner or is_moderator)
    is_banned = _is_community_banned(cid, current_username) if current_username else False

    my_request_status = "none"
    if current_username and not is_member and not is_banned:
        pending_inv = db.community_requests.find_one({
            "community_id": cid,
            "user_id": current_username,
            "request_type": "invite",
            "status": "pending",
        })
        if pending_inv:
            my_request_status = "pending_invite"
        else:
            pending_req = db.community_requests.find_one({
                "community_id": cid,
                "user_id": current_username,
                "request_type": "request",
                "status": "pending",
            })
            if pending_req:
                my_request_status = "pending_request"

    rules = [r for r in (doc.get("rules") or []) if isinstance(r, dict)]
    pinned_count = 0
    if hasattr(db, "posts"):
        pinned_count = db.posts.count_documents({"$and": [{"community_id": cid}, PUBLISHED_POST_FILTER, {"is_pinned": True}]})

    pending_reports_count = 0
    if can_manage and hasattr(db, "reports"):
        pending_reports_count = db.reports.count_documents({
            "community_id": cid,
            "status": {"$in": ["pending", "under_review"]},
        })

    return {
        "_id": cid,
        "name": doc.get("name", ""),
        "slug": doc.get("slug", ""),
        "description": doc.get("description", ""),
        "visibility": doc.get("visibility", "public"),
        "profile_image": doc.get("profile_image"),
        "cover_image": doc.get("cover_image"),
        "creator_id": doc.get("creator_id", ""),
        "member_count": int(doc.get("member_count", 0)),
        "rules": rules,
        "rules_count": len(rules),
        "pinned_count": pinned_count,
        "pending_reports_count": pending_reports_count,
        "created_at": doc.get("created_at", ""),
        "updated_at": doc.get("updated_at", ""),
        "is_member": is_member,
        "is_banned": is_banned,
        "my_role": my_role,
        "is_owner": is_owner,
        "is_moderator": is_moderator,
        "can_manage": can_manage,
        "my_request_status": my_request_status,
    }


def _recalc_or_get_community_response(doc: dict, current_username: str = None) -> dict:
    """Helper ringan mengambil ulang doc komunitas terbaru dan menserialisasinya."""
    fresh = db.communities.find_one({"_id": doc["_id"]}) or doc
    return _serialize_community(fresh, current_username)


@app.route('/communities', methods=['GET'])
def communities_page():
    """Halaman direktori & penemuan Community / Circles."""
    payload = get_current_user_from_token()
    if not payload:
        return redirect(url_for('login'))

    current_username = payload.get('id')
    user_info = db.users.find_one({'username': current_username}, {'_id': False})
    if not user_info:
        return redirect(url_for('login'))

    return render_template('communities.html', user_info=user_info, current_user=user_info)


@app.route('/communities/<slug>', methods=['GET'])
@app.route('/c/<slug>', methods=['GET'])
def community_detail_page(slug):
    """Halaman detail sebuah Community / Circle beserta feed, anggota, dan manajemen."""
    payload = get_current_user_from_token()
    if not payload:
        return redirect(url_for('login'))

    current_username = payload.get('id')
    user_info = db.users.find_one({'username': current_username}, {'_id': False})
    if not user_info:
        return redirect(url_for('login'))

    comm_doc = _resolve_community(slug)
    if not comm_doc:
        return render_template('404.html', username=slug, current_user=user_info), 404

    return render_template(
        'community_detail.html',
        user_info=user_info,
        current_user=user_info,
        community=_serialize_community(comm_doc, current_username),
    )


@app.route('/api/communities', methods=['GET'])
def list_communities_api():
    """
    Mengambil daftar komunitas dengan filter tab ('all', 'discover', 'joined', 'created', 'invited'),
    pencarian query 'q', serta pagination cursor & limit.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    tab = request.args.get('tab', 'all').lower().strip()
    q = request.args.get('q', '').strip()
    cursor = request.args.get('cursor', '').strip()
    limit_raw = request.args.get('limit', '20').strip()

    try:
        limit = max(1, min(int(limit_raw), 50))
    except ValueError:
        return jsonify({'result': 'fail', 'msg': 'Invalid limit parameter'}), 400

    joined_ids = _get_user_joined_community_ids(current_username)
    joined_oids = [ObjectId(cid) for cid in joined_ids if ObjectId.is_valid(cid)]

    if tab == 'joined':
        if not joined_oids:
            return jsonify({'result': 'success', 'communities': [], 'has_more': False, 'next_cursor': None}), 200
        base_filter = {'_id': {'$in': joined_oids}}
    elif tab == 'created':
        base_filter = {'creator_id': current_username}
    elif tab == 'invited':
        req_docs = list(db.community_requests.find({
            'user_id': current_username,
            'status': 'pending',
        }))
        req_oids = [ObjectId(r['community_id']) for r in req_docs if ObjectId.is_valid(r.get('community_id', ''))]
        if not req_oids:
            return jsonify({'result': 'success', 'communities': [], 'has_more': False, 'next_cursor': None}), 200
        base_filter = {'_id': {'$in': req_oids}}
    elif tab == 'discover':
        base_filter = {'visibility': 'public'}
        if joined_oids:
            base_filter = {'visibility': 'public', '_id': {'$nin': joined_oids}}
    else:
        # 'all': jika user mengetik pencarian, tampilkan public maupun private metadata agar dapat mengajukan permintaan bergabung;
        # tanpa pencarian, tampilkan komunitas public + komunitas privat yang diikuti user
        if q:
            base_filter = {}
        elif joined_oids:
            base_filter = {'$or': [{'visibility': 'public'}, {'_id': {'$in': joined_oids}}]}
        else:
            base_filter = {'visibility': 'public'}

    query_parts = [base_filter] if base_filter else []
    if q:
        safe_q = re.escape(q[:60])
        query_parts.append({
            '$or': [
                {'name': {'$regex': safe_q, '$options': 'i'}},
                {'slug': {'$regex': safe_q, '$options': 'i'}},
                {'description': {'$regex': safe_q, '$options': 'i'}},
            ]
        })

    if cursor:
        if not ObjectId.is_valid(cursor):
            return jsonify({'result': 'fail', 'msg': 'Invalid cursor parameter'}), 400
        anchor = db.communities.find_one({'_id': ObjectId(cursor)})
        if not anchor:
            return jsonify({'result': 'fail', 'msg': 'Cursor not found'}), 404
        anchor_ts = anchor.get('created_at', '')
        query_parts.append({
            '$or': [
                {'created_at': {'$lt': anchor_ts}},
                {'created_at': anchor_ts, '_id': {'$lt': anchor['_id']}},
            ]
        })

    final_query = {'$and': query_parts} if len(query_parts) > 1 else (query_parts[0] if query_parts else {})
    docs = list(db.communities.find(final_query).sort([('created_at', -1), ('_id', -1)]).limit(limit + 1))
    has_more = len(docs) > limit
    docs = docs[:limit]
    next_cursor = str(docs[-1]['_id']) if has_more else None

    return jsonify({
        'result': 'success',
        'communities': [_serialize_community(d, current_username) for d in docs],
        'has_more': has_more,
        'next_cursor': next_cursor,
    }), 200


@app.route('/api/communities', methods=['POST'])
def create_community_api():
    """Membuat Community / Circle baru beserta foto profil & sampul opsional."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    user_info = db.users.find_one({'username': current_username})
    if not user_info:
        return jsonify({'result': 'fail', 'msg': 'User profile not found'}), 404

    json_body = request.get_json(silent=True) if request.is_json else None
    if json_body is not None:
        raw_name = json_body.get('name', '')
        raw_slug = json_body.get('slug', '')
        raw_desc = json_body.get('description', '')
        raw_vis = json_body.get('visibility', 'public')
    else:
        raw_name = request.form.get('name', '')
        raw_slug = request.form.get('slug', '')
        raw_desc = request.form.get('description', '')
        raw_vis = request.form.get('visibility', 'public')

    if not isinstance(raw_name, str) or not raw_name.strip():
        return jsonify({'result': 'fail', 'msg': 'Nama komunitas wajib diisi.'}), 400
    name = raw_name.strip()
    if len(name) < 3 or len(name) > 60:
        return jsonify({'result': 'fail', 'msg': 'Nama komunitas harus terdiri dari 3 hingga 60 karakter.'}), 400

    slug_input = raw_slug if (isinstance(raw_slug, str) and raw_slug.strip()) else name
    slug = _normalize_community_slug(slug_input)
    if not slug or not COMMUNITY_SLUG_RE.match(slug):
        return jsonify({
            'result': 'fail',
            'msg': 'Slug komunitas harus 3–40 karakter huruf kecil, angka, atau tanda hubung (-).'
        }), 400
    if slug in RESERVED_COMMUNITY_SLUGS:
        return jsonify({'result': 'fail', 'msg': 'Slug tersebut tidak tersedia karena dicadangkan sistem.'}), 400

    if raw_desc is None:
        description = ''
    elif isinstance(raw_desc, str):
        description = raw_desc.strip()
    else:
        return jsonify({'result': 'fail', 'msg': 'Format deskripsi tidak valid.'}), 400
    if len(description) > 500:
        return jsonify({'result': 'fail', 'msg': 'Deskripsi komunitas maksimal 500 karakter.'}), 400

    visibility = str(raw_vis or 'public').strip().lower()
    if visibility not in ('public', 'private'):
        return jsonify({'result': 'fail', 'msg': 'Visibilitas komunitas harus "public" atau "private".'}), 400

    # Cek duplikasi slug sebelum upload gambar
    if db.communities.find_one({'slug': slug}):
        return jsonify({'result': 'fail', 'msg': f'Identifier "/c/{slug}" sudah digunakan komunitas lain.'}), 409

    # Validasi optional profile_image & cover_image menggunakan validator gambar existing
    avatar_file = request.files.get('profile_image') or request.files.get('avatar')
    cover_file = request.files.get('cover_image') or request.files.get('cover')

    validated_avatar = None
    validated_cover = None
    try:
        if avatar_file and (avatar_file.filename or '').strip():
            validated_avatar = validate_post_image_file(avatar_file)
        if cover_file and (cover_file.filename or '').strip():
            validated_cover = validate_post_image_file(cover_file)
    except ValueError as err:
        return jsonify({'result': 'fail', 'msg': str(err)}), 400

    saved_avatar = None
    saved_cover = None
    try:
        if validated_avatar:
            saved_avatar = save_community_image_file(*validated_avatar[:3])
        if validated_cover:
            saved_cover = save_community_image_file(*validated_cover[:3])

        now_iso = datetime.now(timezone.utc).isoformat()
        doc = {
            'name': name,
            'slug': slug,
            'description': description,
            'visibility': visibility,
            'profile_image': saved_avatar,
            'cover_image': saved_cover,
            'creator_id': current_username,
            'member_count': 1,
            'created_at': now_iso,
            'updated_at': now_iso,
        }

        try:
            res = db.communities.insert_one(doc)
        except DuplicateKeyError:
            if saved_avatar:
                safe_delete_community_image(saved_avatar['filename'], check_db_refs=False)
            if saved_cover:
                safe_delete_community_image(saved_cover['filename'], check_db_refs=False)
            return jsonify({'result': 'fail', 'msg': f'Identifier "/c/{slug}" sudah digunakan komunitas lain.'}), 409

        cid = str(res.inserted_id)
        doc['_id'] = res.inserted_id

        # Daftarkan creator sebagai anggota dengan role 'creator'
        db.community_members.insert_one({
            'community_id': cid,
            'user_id': current_username,
            'role': 'creator',
            'joined_at': now_iso,
        })

        return jsonify({
            'result': 'success',
            'msg': 'Komunitas berhasil dibuat.',
            'community': _serialize_community(doc, current_username),
        }), 201
    except Exception as exc:
        if saved_avatar:
            safe_delete_community_image(saved_avatar['filename'], check_db_refs=False)
        if saved_cover:
            safe_delete_community_image(saved_cover['filename'], check_db_refs=False)
        return jsonify({'result': 'fail', 'msg': f'Gagal membuat komunitas: {exc}'}), 500


@app.route('/api/communities/<identifier>', methods=['GET'])
def get_community_api(identifier):
    """Mengambil detail metadata satu komunitas berdasarkan slug atau ID."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404

    return jsonify({
        'result': 'success',
        'community': _serialize_community(comm_doc, payload.get('id')),
    }), 200


@app.route('/api/communities/<identifier>/update', methods=['PUT', 'POST'])
def update_community_api(identifier):
    """Memperbarui metadata & gambar komunitas (khusus creator atau moderator)."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404

    cid = str(comm_doc['_id'])
    if not _is_community_owner(comm_doc, current_username):
        return jsonify({'result': 'fail', 'msg': 'Hanya pemilik (Owner) komunitas yang dapat mengubah pengaturan komunitas.'}), 403

    json_body = request.get_json(silent=True) if request.is_json else None
    src = json_body if json_body is not None else request.form

    updates = {}
    if 'name' in src and src.get('name') is not None:
        new_name = str(src.get('name')).strip()
        if len(new_name) < 3 or len(new_name) > 60:
            return jsonify({'result': 'fail', 'msg': 'Nama komunitas harus 3–60 karakter.'}), 400
        updates['name'] = new_name

    if 'description' in src and src.get('description') is not None:
        new_desc = str(src.get('description')).strip()
        if len(new_desc) > 500:
            return jsonify({'result': 'fail', 'msg': 'Deskripsi maksimal 500 karakter.'}), 400
        updates['description'] = new_desc

    if 'visibility' in src and src.get('visibility') is not None:
        new_vis = str(src.get('visibility')).strip().lower()
        if new_vis not in ('public', 'private'):
            return jsonify({'result': 'fail', 'msg': 'Visibilitas harus "public" atau "private".'}), 400
        updates['visibility'] = new_vis

    avatar_file = request.files.get('profile_image') or request.files.get('avatar')
    cover_file = request.files.get('cover_image') or request.files.get('cover')
    validated_avatar = None
    validated_cover = None
    try:
        if avatar_file and (avatar_file.filename or '').strip():
            validated_avatar = validate_post_image_file(avatar_file)
        if cover_file and (cover_file.filename or '').strip():
            validated_cover = validate_post_image_file(cover_file)
    except ValueError as err:
        return jsonify({'result': 'fail', 'msg': str(err)}), 400

    old_avatar_fname = (comm_doc.get('profile_image') or {}).get('filename') if isinstance(comm_doc.get('profile_image'), dict) else None
    old_cover_fname = (comm_doc.get('cover_image') or {}).get('filename') if isinstance(comm_doc.get('cover_image'), dict) else None
    saved_avatar = None
    saved_cover = None

    try:
        if validated_avatar:
            saved_avatar = save_community_image_file(*validated_avatar[:3])
            updates['profile_image'] = saved_avatar
        if validated_cover:
            saved_cover = save_community_image_file(*validated_cover[:3])
            updates['cover_image'] = saved_cover

        if updates:
            updates['updated_at'] = datetime.now(timezone.utc).isoformat()
            db.communities.update_one({'_id': comm_doc['_id']}, {'$set': updates})

            # Sinkronkan visibilitas/nama pada postingan komunitas jika berubah
            post_sync = {}
            if 'visibility' in updates:
                post_sync['community_visibility'] = updates['visibility']
            if 'name' in updates:
                post_sync['community_name'] = updates['name']
            if post_sync:
                db.posts.update_many({'community_id': cid}, {'$set': post_sync})
    except Exception as exc:
        if saved_avatar:
            safe_delete_community_image(saved_avatar['filename'], check_db_refs=False)
        if saved_cover:
            safe_delete_community_image(saved_cover['filename'], check_db_refs=False)
        return jsonify({'result': 'fail', 'msg': f'Gagal memperbarui komunitas: {exc}'}), 500

    if saved_avatar and old_avatar_fname and old_avatar_fname != saved_avatar['filename']:
        safe_delete_community_image(old_avatar_fname, check_db_refs=True)
    if saved_cover and old_cover_fname and old_cover_fname != saved_cover['filename']:
        safe_delete_community_image(old_cover_fname, check_db_refs=True)

    return jsonify({
        'result': 'success',
        'msg': 'Komunitas berhasil diperbarui.',
        'community': _recalc_or_get_community_response(comm_doc, current_username),
    }), 200


@app.route('/api/communities/<identifier>', methods=['DELETE'])
@app.route('/api/communities/<identifier>/delete', methods=['POST'])
def delete_community_api(identifier):
    """Menghapus komunitas beserta seluruh keanggotaan, permintaan, dan postingannya (khusus creator)."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404

    if comm_doc.get('creator_id') != current_username:
        return jsonify({'result': 'fail', 'msg': 'Hanya pembuat komunitas yang dapat menghapus komunitas ini.'}), 403

    cid = str(comm_doc['_id'])
    comm_posts = list(db.posts.find({'community_id': cid}))

    db.communities.delete_one({'_id': comm_doc['_id']})
    db.community_members.delete_many({'community_id': cid})
    db.community_requests.delete_many({'community_id': cid})
    if hasattr(db, 'community_bans'):
        db.community_bans.delete_many({'community_id': cid})
    if hasattr(db, 'community_moderation_logs'):
        db.community_moderation_logs.delete_many({'community_id': cid})
    if hasattr(db, 'reports'):
        db.reports.delete_many({'community_id': cid})

    for p in comm_posts:
        _delete_post_with_cascade(p)

    for key in ('profile_image', 'cover_image'):
        img_obj = comm_doc.get(key)
        if isinstance(img_obj, dict) and img_obj.get('filename'):
            safe_delete_community_image(img_obj['filename'], check_db_refs=True)

    return jsonify({'result': 'success', 'msg': 'Komunitas berhasil dihapus.'}), 200


@app.route('/api/communities/<identifier>/join', methods=['POST'])
def join_community_api(identifier):
    """
    Bergabung ke komunitas:
    - Public community: langsung menjadi member.
    - Private community: berhasil jika memiliki undangan tertunda; jika tidak ada undangan -> 403.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404

    cid = str(comm_doc['_id'])
    if _is_community_banned(cid, current_username):
        return jsonify({
            'result': 'fail',
            'code': 'COMMUNITY_BANNED',
            'msg': 'Anda telah diblokir (banned) dari komunitas ini dan tidak dapat bergabung kembali.'
        }), 403
    if _is_community_member(cid, current_username):
        return jsonify({'result': 'fail', 'msg': 'Anda sudah menjadi anggota komunitas ini.'}), 409

    visibility = comm_doc.get('visibility', 'public')
    pending_invite = db.community_requests.find_one({
        'community_id': cid,
        'user_id': current_username,
        'request_type': 'invite',
        'status': 'pending',
    })

    if visibility == 'private' and not pending_invite:
        return jsonify({
            'result': 'fail',
            'code': 'PRIVATE_COMMUNITY',
            'msg': 'Komunitas ini bersifat privat. Ajukan permintaan bergabung atau tunggu undangan pengelola.'
        }), 403

    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        db.community_members.insert_one({
            'community_id': cid,
            'user_id': current_username,
            'role': 'member',
            'joined_at': now_iso,
        })
    except DuplicateKeyError:
        return jsonify({'result': 'fail', 'msg': 'Anda sudah menjadi anggota komunitas ini.'}), 409

    if pending_invite:
        db.community_requests.update_one(
            {'_id': pending_invite['_id']},
            {'$set': {'status': 'approved', 'updated_at': now_iso}}
        )
    # Bersihkan permintaan pending lain jika ada
    db.community_requests.delete_many({
        'community_id': cid,
        'user_id': current_username,
        'status': 'pending',
    })

    _sync_community_member_count(cid)
    return jsonify({
        'result': 'success',
        'msg': 'Berhasil bergabung ke komunitas.',
        'community': _recalc_or_get_community_response(comm_doc, current_username),
    }), 200


@app.route('/api/communities/<identifier>/leave', methods=['POST'])
def leave_community_api(identifier):
    """Keluar dari suatu komunitas. Creator tunggal tidak dapat meninggalkan komunitas tanpa menghapusnya."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404

    cid = str(comm_doc['_id'])
    membership = _get_community_membership(cid, current_username)
    if not membership:
        return jsonify({'result': 'fail', 'msg': 'Anda bukan anggota komunitas ini.'}), 400

    if membership.get('role') == 'creator':
        return jsonify({
            'result': 'fail',
            'msg': 'Pembuat komunitas tidak dapat keluar secara langsung. Hapus komunitas jika ingin menutupnya.'
        }), 400

    db.community_members.delete_one({'community_id': cid, 'user_id': current_username})
    _sync_community_member_count(cid)

    return jsonify({
        'result': 'success',
        'msg': 'Berhasil keluar dari komunitas.',
        'community': _recalc_or_get_community_response(comm_doc, current_username),
    }), 200


@app.route('/api/communities/<identifier>/request', methods=['POST'])
def request_join_community_api(identifier):
    """Mengajukan permintaan bergabung ke komunitas privat."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404

    cid = str(comm_doc['_id'])
    if _is_community_banned(cid, current_username):
        return jsonify({
            'result': 'fail',
            'code': 'COMMUNITY_BANNED',
            'msg': 'Anda telah diblokir (banned) dari komunitas ini dan tidak dapat mengajukan permintaan bergabung.'
        }), 403
    if _is_community_member(cid, current_username):
        return jsonify({'result': 'fail', 'msg': 'Anda sudah menjadi anggota komunitas ini.'}), 409

    if comm_doc.get('visibility') == 'public':
        return jsonify({'result': 'fail', 'msg': 'Komunitas publik dapat langsung diikuti tanpa persetujuan.'}), 400

    # Jika user sebenarnya sudah punya undangan pending, langsung terima
    pending_invite = db.community_requests.find_one({
        'community_id': cid,
        'user_id': current_username,
        'request_type': 'invite',
        'status': 'pending',
    })
    now_iso = datetime.now(timezone.utc).isoformat()
    if pending_invite:
        db.community_members.insert_one({
            'community_id': cid,
            'user_id': current_username,
            'role': 'member',
            'joined_at': now_iso,
        })
        db.community_requests.update_one(
            {'_id': pending_invite['_id']},
            {'$set': {'status': 'approved', 'updated_at': now_iso}}
        )
        _sync_community_member_count(cid)
        return jsonify({
            'result': 'success',
            'msg': 'Undangan tersedia — Anda langsung bergabung ke komunitas.',
            'community': _recalc_or_get_community_response(comm_doc, current_username),
        }), 200

    existing_req = db.community_requests.find_one({
        'community_id': cid,
        'user_id': current_username,
        'request_type': 'request',
        'status': 'pending',
    })
    if existing_req:
        return jsonify({'result': 'fail', 'msg': 'Permintaan bergabung Anda masih menunggu persetujuan.'}), 409

    db.community_requests.insert_one({
        'community_id': cid,
        'user_id': current_username,
        'request_type': 'request',
        'status': 'pending',
        'invited_by': None,
        'created_at': now_iso,
        'updated_at': now_iso,
    })

    create_notification(
        recipient=comm_doc.get('creator_id'),
        actor=current_username,
        notif_type='community_join_request',
        message=f"meminta bergabung ke komunitas {comm_doc.get('name', '')}."
    )

    return jsonify({
        'result': 'success',
        'msg': 'Permintaan bergabung berhasil dikirim.',
        'community': _recalc_or_get_community_response(comm_doc, current_username),
    }), 201


@app.route('/api/communities/<identifier>/request/cancel', methods=['POST'])
def cancel_join_request_api(identifier):
    """Membatalkan permintaan bergabung yang masih pending."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404

    cid = str(comm_doc['_id'])
    db.community_requests.delete_many({
        'community_id': cid,
        'user_id': current_username,
        'request_type': 'request',
        'status': 'pending',
    })
    return jsonify({
        'result': 'success',
        'msg': 'Permintaan bergabung dibatalkan.',
        'community': _recalc_or_get_community_response(comm_doc, current_username),
    }), 200


@app.route('/api/communities/<identifier>/invite', methods=['POST'])
def invite_to_community_api(identifier):
    """Mengundang pengguna ke komunitas (khusus creator/moderator)."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404

    cid = str(comm_doc['_id'])
    membership = _get_community_membership(cid, current_username)
    if not membership or membership.get('role') not in ('creator', 'moderator'):
        return jsonify({'result': 'fail', 'msg': 'Hanya pengelola komunitas yang dapat mengirim undangan.'}), 403

    json_body = request.get_json(silent=True) if request.is_json else None
    target_username = (json_body.get('username') if json_body else request.form.get('username', '') or '').strip().lstrip('@')
    if not target_username:
        return jsonify({'result': 'fail', 'msg': 'Username target wajib diisi.'}), 400

    target_user = db.users.find_one({'username': target_username})
    if not target_user:
        return jsonify({'result': 'fail', 'msg': 'Pengguna tidak ditemukan.'}), 404

    if _is_community_banned(cid, target_username):
        return jsonify({'result': 'fail', 'msg': f'@{target_username} sedang diblokir (banned) dari komunitas ini.'}), 403

    if _is_community_member(cid, target_username):
        return jsonify({'result': 'fail', 'msg': f'@{target_username} sudah menjadi anggota komunitas ini.'}), 409

    now_iso = datetime.now(timezone.utc).isoformat()
    # Jika target sudah mengirim request pending, langsung setujui saat pengelola mengundangnya
    pending_req = db.community_requests.find_one({
        'community_id': cid,
        'user_id': target_username,
        'request_type': 'request',
        'status': 'pending',
    })
    if pending_req:
        db.community_members.insert_one({
            'community_id': cid,
            'user_id': target_username,
            'role': 'member',
            'joined_at': now_iso,
        })
        db.community_requests.update_one(
            {'_id': pending_req['_id']},
            {'$set': {'status': 'approved', 'updated_at': now_iso}}
        )
        _sync_community_member_count(cid)
        create_notification(
            recipient=target_username,
            actor=current_username,
            notif_type='community_request_approved',
            message=f"menyetujui permintaan Anda bergabung ke {comm_doc.get('name', '')}."
        )
        return jsonify({'result': 'success', 'msg': f'Permintaan @{target_username} langsung disetujui dan ditambahkan.'}), 200

    existing_invite = db.community_requests.find_one({
        'community_id': cid,
        'user_id': target_username,
        'request_type': 'invite',
        'status': 'pending',
    })
    if existing_invite:
        return jsonify({'result': 'fail', 'msg': f'Undangan untuk @{target_username} sudah dikirim sebelumnya.'}), 409

    db.community_requests.insert_one({
        'community_id': cid,
        'user_id': target_username,
        'request_type': 'invite',
        'status': 'pending',
        'invited_by': current_username,
        'created_at': now_iso,
        'updated_at': now_iso,
    })

    create_notification(
        recipient=target_username,
        actor=current_username,
        notif_type='community_invite',
        message=f"mengundang Anda bergabung ke komunitas {comm_doc.get('name', '')}."
    )
    return jsonify({'result': 'success', 'msg': f'Undangan berhasil dikirim ke @{target_username}.'}), 201


@app.route('/api/communities/<identifier>/invite/accept', methods=['POST'])
def accept_community_invite_api(identifier):
    """Menerima undangan bergabung ke komunitas."""
    return join_community_api(identifier)


@app.route('/api/communities/<identifier>/invite/decline', methods=['POST'])
def decline_community_invite_api(identifier):
    """Menolak undangan bergabung ke komunitas."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404

    cid = str(comm_doc['_id'])
    inv = db.community_requests.find_one({
        'community_id': cid,
        'user_id': current_username,
        'request_type': 'invite',
        'status': 'pending',
    })
    if not inv:
        return jsonify({'result': 'fail', 'msg': 'Undangan tidak ditemukan.'}), 404

    db.community_requests.update_one(
        {'_id': inv['_id']},
        {'$set': {'status': 'rejected', 'updated_at': datetime.now(timezone.utc).isoformat()}}
    )
    return jsonify({
        'result': 'success',
        'msg': 'Undangan ditolak.',
        'community': _recalc_or_get_community_response(comm_doc, current_username),
    }), 200


@app.route('/api/communities/<identifier>/requests', methods=['GET'])
def list_community_requests_api(identifier):
    """Melihat daftar permintaan bergabung & undangan tertunda (khusus creator/moderator)."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404

    cid = str(comm_doc['_id'])
    membership = _get_community_membership(cid, current_username)
    if not membership or membership.get('role') not in ('creator', 'moderator'):
        return jsonify({'result': 'fail', 'msg': 'Anda tidak memiliki izin melihat permintaan keanggotaan.'}), 403

    pending_docs = list(db.community_requests.find({
        'community_id': cid,
        'status': 'pending',
    }).sort([('created_at', -1)]))

    usernames = list({r['user_id'] for r in pending_docs if r.get('user_id')})
    users_map = {}
    if usernames:
        for u in db.users.find({'username': {'$in': usernames}}, {'password': 0}):
            users_map[u['username']] = u

    enriched = []
    for r in pending_docs:
        u = users_map.get(r['user_id'], {})
        enriched.append({
            '_id': str(r['_id']),
            'user_id': r['user_id'],
            'profile_name': u.get('profile_name', r['user_id']),
            'profile_pic_real': u.get('profile_pic_real', 'profile_pics/profile_placeholder.png'),
            'request_type': r.get('request_type', 'request'),
            'invited_by': r.get('invited_by'),
            'created_at': r.get('created_at', ''),
        })

    return jsonify({'result': 'success', 'requests': enriched}), 200


@app.route('/api/communities/<identifier>/requests/<target_username>/approve', methods=['POST'])
def approve_community_request_api(identifier, target_username):
    """Menyetujui permintaan bergabung user ke komunitas privat (khusus creator/moderator)."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404

    cid = str(comm_doc['_id'])
    membership = _get_community_membership(cid, current_username)
    if not membership or membership.get('role') not in ('creator', 'moderator'):
        return jsonify({'result': 'fail', 'msg': 'Anda tidak memiliki izin menyetujui permintaan.'}), 403

    req_doc = db.community_requests.find_one({
        'community_id': cid,
        'user_id': target_username,
        'request_type': 'request',
        'status': 'pending',
    })
    if not req_doc:
        return jsonify({'result': 'fail', 'msg': 'Permintaan bergabung tidak ditemukan.'}), 404

    if _is_community_banned(cid, target_username):
        return jsonify({'result': 'fail', 'msg': f'@{target_username} sedang diblokir (banned) dari komunitas ini. Unban terlebih dahulu sebelum menyetujui.'}), 403

    now_iso = datetime.now(timezone.utc).isoformat()
    if not _is_community_member(cid, target_username):
        db.community_members.insert_one({
            'community_id': cid,
            'user_id': target_username,
            'role': 'member',
            'joined_at': now_iso,
        })
    db.community_requests.update_one(
        {'_id': req_doc['_id']},
        {'$set': {'status': 'approved', 'updated_at': now_iso}}
    )
    _sync_community_member_count(cid)

    create_notification(
        recipient=target_username,
        actor=current_username,
        notif_type='community_request_approved',
        message=f"menyetujui permintaan bergabung Anda ke {comm_doc.get('name', '')}."
    )

    return jsonify({
        'result': 'success',
        'msg': f'@{target_username} disetujui menjadi anggota.',
        'community': _recalc_or_get_community_response(comm_doc, current_username),
    }), 200


@app.route('/api/communities/<identifier>/requests/<target_username>/reject', methods=['POST'])
def reject_community_request_api(identifier, target_username):
    """Menolak permintaan bergabung user ke komunitas privat (khusus creator/moderator)."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404

    cid = str(comm_doc['_id'])
    membership = _get_community_membership(cid, current_username)
    if not membership or membership.get('role') not in ('creator', 'moderator'):
        return jsonify({'result': 'fail', 'msg': 'Anda tidak memiliki izin menolak permintaan.'}), 403

    req_doc = db.community_requests.find_one({
        'community_id': cid,
        'user_id': target_username,
        'status': 'pending',
    })
    if not req_doc:
        return jsonify({'result': 'fail', 'msg': 'Permintaan atau undangan tidak ditemukan.'}), 404

    db.community_requests.update_one(
        {'_id': req_doc['_id']},
        {'$set': {'status': 'rejected', 'updated_at': datetime.now(timezone.utc).isoformat()}}
    )
    return jsonify({'result': 'success', 'msg': f'Permintaan @{target_username} ditolak.'}), 200


@app.route('/api/communities/<identifier>/members', methods=['GET'])
def list_community_members_api(identifier):
    """Mengambil daftar anggota komunitas (komunitas privat hanya dapat dilihat oleh anggotanya)."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404

    cid = str(comm_doc['_id'])
    if comm_doc.get('visibility') == 'private' and not _is_community_member(cid, current_username):
        return jsonify({'result': 'fail', 'msg': 'Daftar anggota komunitas privat hanya dapat dilihat oleh anggota.'}), 403

    memberships = list(db.community_members.find({'community_id': cid}).sort([('joined_at', 1)]))
    usernames = [m['user_id'] for m in memberships if m.get('user_id')]
    users_map = {}
    if usernames:
        for u in db.users.find({'username': {'$in': usernames}}, {'password': 0}):
            users_map[u['username']] = u

    members = []
    for m in memberships:
        uname = m['user_id']
        u = users_map.get(uname, {})
        members.append({
            'username': uname,
            'profile_name': u.get('profile_name', uname),
            'profile_pic_real': u.get('profile_pic_real', 'profile_pics/profile_placeholder.png'),
            'profile_info': u.get('profile_info', ''),
            'role': m.get('role', 'member'),
            'joined_at': m.get('joined_at', ''),
        })

    return jsonify({'result': 'success', 'members': members, 'total': len(members)}), 200


@app.route('/api/communities/<identifier>/members/<target_username>/remove', methods=['POST'])
def remove_community_member_api(identifier, target_username):
    """Mengeluarkan anggota dari komunitas (khusus creator/moderator; creator tidak bisa dikeluarkan)."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404

    cid = str(comm_doc['_id'])
    actor_m = _get_community_membership(cid, current_username)
    if not actor_m or actor_m.get('role') not in ('creator', 'moderator'):
        return jsonify({'result': 'fail', 'msg': 'Anda tidak memiliki izin mengeluarkan anggota.'}), 403

    target_m = _get_community_membership(cid, target_username)
    if not target_m:
        return jsonify({'result': 'fail', 'msg': 'Anggota tidak ditemukan.'}), 404

    if target_m.get('role') in ('creator', 'owner') or comm_doc.get('creator_id') == target_username:
        return jsonify({'result': 'fail', 'msg': 'Pemilik komunitas tidak dapat dikeluarkan.'}), 400
    if actor_m.get('role') == 'moderator' and target_m.get('role') == 'moderator':
        return jsonify({'result': 'fail', 'msg': 'Hanya pemilik komunitas yang dapat mengeluarkan moderator.'}), 403

    json_body = request.get_json(silent=True) if request.is_json else None
    reason = ((json_body.get('reason') if json_body else request.form.get('reason', '')) or '').strip()[:300]

    db.community_members.delete_one({'community_id': cid, 'user_id': target_username})
    _sync_community_member_count(cid)
    _log_community_moderation(
        community_id=cid,
        actor_username=current_username,
        action_type='kick_member',
        target_type='user',
        target_id=target_username,
        target_user=target_username,
        reason=reason,
        details={'previous_role': target_m.get('role', 'member')},
    )
    if target_username != current_username:
        msg_reason = f" Alasan: {reason}" if reason else ""
        create_notification(
            recipient=target_username,
            actor=current_username,
            notif_type='community_moderation',
            message=f"mengeluarkan Anda dari komunitas {comm_doc.get('name', '')}.{msg_reason}",
        )
    return jsonify({
        'result': 'success',
        'msg': f'@{target_username} telah dikeluarkan dari komunitas.',
        'community': _recalc_or_get_community_response(comm_doc, current_username),
    }), 200


@app.route('/api/communities/<identifier>/members/<target_username>/role', methods=['POST'])
def update_community_member_role_api(identifier, target_username):
    """Mengubah peran anggota menjadi 'moderator' atau 'member' (khusus owner)."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404

    if not _is_community_owner(comm_doc, current_username):
        return jsonify({'result': 'fail', 'msg': 'Hanya pemilik (Owner) komunitas yang dapat mengubah peran anggota.'}), 403

    if target_username == current_username:
        return jsonify({'result': 'fail', 'msg': 'Anda tidak dapat mengubah peran diri sendiri.'}), 400

    json_body = request.get_json(silent=True) if request.is_json else None
    new_role = ((json_body.get('role') if json_body else request.form.get('role', '')) or '').strip().lower()
    if new_role not in ('member', 'moderator'):
        return jsonify({'result': 'fail', 'msg': 'Peran harus "member" atau "moderator".'}), 400

    cid = str(comm_doc['_id'])
    target_m = _get_community_membership(cid, target_username)
    if not target_m:
        return jsonify({'result': 'fail', 'msg': 'Anggota tidak ditemukan.'}), 404
    if target_m.get('role') in ('creator', 'owner') or comm_doc.get('creator_id') == target_username:
        return jsonify({'result': 'fail', 'msg': 'Peran pemilik komunitas tidak dapat diturunkan.'}), 400

    old_role = target_m.get('role', 'member')
    db.community_members.update_one(
        {'community_id': cid, 'user_id': target_username},
        {'$set': {'role': new_role}}
    )
    _log_community_moderation(
        community_id=cid,
        actor_username=current_username,
        action_type='role_change',
        target_type='user',
        target_id=target_username,
        target_user=target_username,
        details={'old_role': old_role, 'new_role': new_role},
    )
    create_notification(
        recipient=target_username,
        actor=current_username,
        notif_type='community_moderation',
        message=f"mengubah peran Anda di komunitas {comm_doc.get('name', '')} menjadi {'Moderator' if new_role == 'moderator' else 'Member'}.",
    )
    return jsonify({'result': 'success', 'msg': f'Peran @{target_username} diperbarui menjadi {new_role}.'}), 200


@app.route('/api/communities/<identifier>/posts', methods=['GET', 'POST'])
def community_posts_api(identifier):
    """Mengambil atau membuat postingan di dalam sebuah Community / Circle."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404

    cid = str(comm_doc['_id'])
    is_member = _is_community_member(cid, current_username)

    if request.method == 'GET':
        if comm_doc.get('visibility') == 'private' and not is_member:
            return jsonify({'result': 'fail', 'msg': 'Postingan komunitas privat hanya dapat dilihat oleh anggotanya.'}), 403

        cursor = request.args.get('cursor', '').strip()
        limit_raw = request.args.get('limit', '20').strip()
        try:
            limit = max(1, min(int(limit_raw), 50))
        except ValueError:
            return jsonify({'result': 'fail', 'msg': 'Invalid limit parameter'}), 400

        if cursor:
            if not ObjectId.is_valid(cursor):
                return jsonify({'result': 'fail', 'msg': 'Invalid cursor parameter'}), 400
            anchor = db.posts.find_one({'_id': ObjectId(cursor), 'community_id': cid})
            if not anchor:
                return jsonify({'result': 'fail', 'msg': 'Cursor not found'}), 404
            query = {
                '$and': [
                    {'community_id': cid},
                    PUBLISHED_POST_FILTER,
                    {'is_pinned': {'$ne': True}},
                    {'$or': [
                        {'date': {'$lt': anchor.get('date', '')}},
                        {'date': anchor.get('date', ''), '_id': {'$lt': anchor['_id']}},
                    ]}
                ]
            }
            regular_docs = list(db.posts.find(query).sort([('date', -1), ('_id', -1)]).limit(limit + 1))
            has_more = len(regular_docs) > limit
            regular_docs = regular_docs[:limit]
            docs = regular_docs
        else:
            pinned_docs = list(
                db.posts.find({'$and': [{'community_id': cid}, PUBLISHED_POST_FILTER, {'is_pinned': True}]})
                .sort([('pinned_at', -1), ('_id', -1)])
                .limit(MAX_PINNED_COMMUNITY_POSTS)
            )
            regular_docs = list(
                db.posts.find({'$and': [{'community_id': cid}, PUBLISHED_POST_FILTER, {'is_pinned': {'$ne': True}}]})
                .sort([('date', -1), ('_id', -1)])
                .limit(limit + 1)
            )
            has_more = len(regular_docs) > limit
            regular_docs = regular_docs[:limit]
            docs = pinned_docs + regular_docs

        posts = enrich_posts_metadata(docs, current_username)
        next_cursor = str(regular_docs[-1]['_id']) if (has_more and regular_docs) else None
        return jsonify({
            'result': 'success',
            'posts': posts,
            'has_more': has_more,
            'next_cursor': next_cursor,
        }), 200

    # POST: membuat postingan ke dalam komunitas (wajib member dan tidak di-ban)
    access_err = _check_community_posting_access(comm_doc, current_username)
    if access_err:
        return access_err

    user_info = db.users.find_one({'username': current_username})
    if not user_info:
        return jsonify({'result': 'fail', 'msg': 'User profile not found'}), 404

    json_body = request.get_json(silent=True) if request.is_json else None
    is_poll_comm = (
        (json_body is not None and (json_body.get('post_type') == 'poll' or any(k in json_body for k in ('options', 'poll_options'))))
        or (json_body is None and ((request.form.get('post_type') or '').strip().lower() == 'poll' or any(k in request.form for k in ('options', 'options[]', 'poll_options', 'poll_options[]'))))
    )
    if is_poll_comm:
        return _create_poll_post_from_request(user_info, override_community=comm_doc)

    if json_body is not None:
        comment_receive = (json_body.get('comment') or json_body.get('comment_give') or '').strip()
        date_receive = json_body.get('date_give') or datetime.now(timezone.utc).isoformat()
    else:
        comment_receive = (request.form.get('comment_give') or request.form.get('comment') or '').strip()
        date_receive = request.form.get('date_give') or datetime.now(timezone.utc).isoformat()

    raw_files = []
    for key in ('images', 'images[]', 'file_give'):
        raw_files.extend(request.files.getlist(key))

    if len(raw_files) > MAX_POST_IMAGES_COUNT:
        return jsonify({'result': 'fail', 'msg': f'Maksimal {MAX_POST_IMAGES_COUNT} gambar dalam satu postingan.'}), 400
    if not comment_receive and len(raw_files) == 0:
        return jsonify({'result': 'fail', 'msg': 'Isi postingan atau minimal satu gambar wajib diisi.'}), 400
    if len(comment_receive) > 5000:
        return jsonify({'result': 'fail', 'msg': 'Panjang postingan melebihi batas maksimal 5000 karakter.'}), 400

    validated_payloads = []
    for f in raw_files:
        try:
            validated_payloads.append(validate_post_image_file(f))
        except ValueError as err:
            return jsonify({'result': 'fail', 'msg': str(err)}), 400

    saved_images = []
    try:
        for data_bytes, ext, mime_type, _size in validated_payloads:
            saved_images.append(save_post_image_file(data_bytes, ext, mime_type))

        created_doc = _create_published_post(
            user_info=user_info,
            comment_text=comment_receive,
            date_str=date_receive,
            images_list=saved_images,
            community=comm_doc,
        )
        return jsonify({
            'result': 'success',
            'msg': 'Postingan komunitas berhasil dibuat.',
            'post_id': created_doc['_id'],
            'post': created_doc,
        }), 201
    except ValueError as verr:
        for img in saved_images:
            safe_delete_post_image(img.get('filename'), check_db_refs=False)
        return jsonify({'result': 'fail', 'msg': str(verr)}), 400
    except Exception as exc:
        for img in saved_images:
            safe_delete_post_image(img.get('filename'), check_db_refs=False)
        return jsonify({'result': 'fail', 'msg': f'Gagal membuat postingan komunitas: {exc}'}), 500


# ==========================================
# COMMUNITY RULES & MODERATION ENDPOINTS
# ==========================================

COMMUNITY_REPORT_STATUS_TO_CANONICAL = {
    'pending': 'pending',
    'reviewed': 'under_review',
    'under_review': 'under_review',
    'resolved': 'resolved',
    'dismissed': 'rejected',
    'rejected': 'rejected',
}

COMMUNITY_REPORT_CANONICAL_TO_DISPLAY = {
    'pending': 'pending',
    'under_review': 'reviewed',
    'resolved': 'resolved',
    'rejected': 'dismissed',
}


def _require_community_moderator_ctx(identifier, owner_only=False):
    """Helper validasi autentikasi dan otorisasi komunitas (owner atau moderator)."""
    payload = get_current_user_from_token()
    if not payload:
        return None, None, None, (jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401)
    current_username = payload.get('id')
    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return None, None, None, (jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404)
    cid = str(comm_doc['_id'])
    if owner_only:
        if not _is_community_owner(comm_doc, current_username):
            return None, None, None, (jsonify({'result': 'fail', 'msg': 'Hanya pemilik (Owner) komunitas yang memiliki izin melakukan tindakan ini.'}), 403)
    else:
        if not _can_moderate_community(cid, current_username, comm_doc):
            return None, None, None, (jsonify({'result': 'fail', 'msg': 'Hanya owner atau moderator komunitas yang memiliki izin melakukan tindakan ini.'}), 403)
    return current_username, comm_doc, cid, None


@app.route('/api/communities/<identifier>/rules', methods=['GET', 'POST'])
def community_rules_api(identifier):
    """Mengambil atau menambahkan aturan komunitas (create khusus Owner)."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401
    current_username = payload.get('id')
    comm_doc = _resolve_community(identifier)
    if not comm_doc:
        return jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404
    cid = str(comm_doc['_id'])

    if request.method == 'GET':
        if comm_doc.get('visibility') == 'private' and not _is_community_member(cid, current_username):
            return jsonify({'result': 'fail', 'msg': 'Aturan komunitas privat hanya dapat dilihat oleh anggota.'}), 403
        rules = [r for r in (comm_doc.get('rules') or []) if isinstance(r, dict)]
        return jsonify({'result': 'success', 'rules': rules}), 200

    # POST: tambah aturan baru (khusus Owner)
    if not _is_community_owner(comm_doc, current_username):
        return jsonify({'result': 'fail', 'msg': 'Hanya pemilik (Owner) komunitas yang dapat membuat aturan.'}), 403

    existing_rules = [r for r in (comm_doc.get('rules') or []) if isinstance(r, dict)]
    if len(existing_rules) >= MAX_COMMUNITY_RULES:
        return jsonify({'result': 'fail', 'msg': f'Maksimal {MAX_COMMUNITY_RULES} aturan per komunitas.'}), 400

    json_body = request.get_json(silent=True) if request.is_json else None
    src = json_body if json_body is not None else request.form
    title = (src.get('title') or '').strip()
    description = (src.get('description') or '').strip()
    if len(title) < 3 or len(title) > COMMUNITY_RULE_TITLE_MAX:
        return jsonify({'result': 'fail', 'msg': f'Judul aturan harus 3–{COMMUNITY_RULE_TITLE_MAX} karakter.'}), 400
    if len(description) > COMMUNITY_RULE_DESC_MAX:
        return jsonify({'result': 'fail', 'msg': f'Deskripsi aturan maksimal {COMMUNITY_RULE_DESC_MAX} karakter.'}), 400

    now_iso = datetime.now(timezone.utc).isoformat()
    new_rule = {
        'id': uuid.uuid4().hex[:12],
        'title': title,
        'description': description,
        'order': len(existing_rules) + 1,
        'created_by': current_username,
        'created_at': now_iso,
        'updated_at': now_iso,
    }
    updated_rules = existing_rules + [new_rule]
    db.communities.update_one({'_id': comm_doc['_id']}, {'$set': {'rules': updated_rules, 'updated_at': now_iso}})
    _log_community_moderation(
        community_id=cid,
        actor_username=current_username,
        action_type='rule_create',
        target_type='rule',
        target_id=new_rule['id'],
        details={'title': title},
    )
    return jsonify({'result': 'success', 'msg': 'Aturan komunitas berhasil ditambahkan.', 'rule': new_rule, 'rules': updated_rules}), 201


@app.route('/api/communities/<identifier>/rules/<rule_id>', methods=['PUT', 'POST'])
@app.route('/api/communities/<identifier>/rules/<rule_id>/delete', methods=['POST', 'DELETE'])
def community_rule_item_api(identifier, rule_id):
    """Mengedit atau menghapus satu aturan komunitas (khusus Owner, tanpa menghapus konten lama)."""
    is_delete = request.path.endswith('/delete') or request.method == 'DELETE'
    current_username, comm_doc, cid, err_resp = _require_community_moderator_ctx(identifier, owner_only=True)
    if err_resp:
        return err_resp

    rules = [dict(r) for r in (comm_doc.get('rules') or []) if isinstance(r, dict)]
    idx = next((i for i, r in enumerate(rules) if r.get('id') == rule_id), None)
    if idx is None:
        return jsonify({'result': 'fail', 'msg': 'Aturan komunitas tidak ditemukan.'}), 404

    now_iso = datetime.now(timezone.utc).isoformat()
    if is_delete:
        removed = rules.pop(idx)
        for i, r in enumerate(rules):
            r['order'] = i + 1
        db.communities.update_one({'_id': comm_doc['_id']}, {'$set': {'rules': rules, 'updated_at': now_iso}})
        _log_community_moderation(
            community_id=cid,
            actor_username=current_username,
            action_type='rule_delete',
            target_type='rule',
            target_id=rule_id,
            details={'title': removed.get('title', '')},
        )
        return jsonify({'result': 'success', 'msg': 'Aturan berhasil dihapus.', 'rules': rules}), 200

    json_body = request.get_json(silent=True) if request.is_json else None
    src = json_body if json_body is not None else request.form
    rule = rules[idx]
    if 'title' in src and src.get('title') is not None:
        title = str(src.get('title')).strip()
        if len(title) < 3 or len(title) > COMMUNITY_RULE_TITLE_MAX:
            return jsonify({'result': 'fail', 'msg': f'Judul aturan harus 3–{COMMUNITY_RULE_TITLE_MAX} karakter.'}), 400
        rule['title'] = title
    if 'description' in src and src.get('description') is not None:
        desc = str(src.get('description')).strip()
        if len(desc) > COMMUNITY_RULE_DESC_MAX:
            return jsonify({'result': 'fail', 'msg': f'Deskripsi aturan maksimal {COMMUNITY_RULE_DESC_MAX} karakter.'}), 400
        rule['description'] = desc
    rule['updated_at'] = now_iso
    rules[idx] = rule
    db.communities.update_one({'_id': comm_doc['_id']}, {'$set': {'rules': rules, 'updated_at': now_iso}})
    _log_community_moderation(
        community_id=cid,
        actor_username=current_username,
        action_type='rule_update',
        target_type='rule',
        target_id=rule_id,
        details={'title': rule.get('title', '')},
    )
    return jsonify({'result': 'success', 'msg': 'Aturan berhasil diperbarui.', 'rule': rule, 'rules': rules}), 200


@app.route('/api/communities/<identifier>/posts/<post_id>/pin', methods=['POST'])
@app.route('/api/communities/<identifier>/posts/<post_id>/unpin', methods=['POST', 'DELETE'])
def pin_community_post_api(identifier, post_id):
    """Menyematkan (pin) atau melepas pin postingan komunitas (Owner/Moderator)."""
    is_unpin = request.path.endswith('/unpin') or request.method == 'DELETE'
    current_username, comm_doc, cid, err_resp = _require_community_moderator_ctx(identifier, owner_only=False)
    if err_resp:
        return err_resp

    if not ObjectId.is_valid(post_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400
    post_doc = db.posts.find_one({'_id': ObjectId(post_id), 'community_id': cid})
    if not post_doc or not is_post_published(post_doc):
        return jsonify({'result': 'fail', 'msg': 'Postingan komunitas tidak ditemukan.'}), 404

    now_iso = datetime.now(timezone.utc).isoformat()
    if is_unpin:
        db.posts.update_one(
            {'_id': post_doc['_id']},
            {'$set': {'is_pinned': False, 'pinned_at': None, 'pinned_by': None}}
        )
        _log_community_moderation(
            community_id=cid,
            actor_username=current_username,
            action_type='unpin_post',
            target_type='post',
            target_id=post_id,
            target_user=post_doc.get('username'),
        )
        return jsonify({'result': 'success', 'msg': 'Pin postingan berhasil dilepas.', 'is_pinned': False, 'post_id': post_id}), 200

    if not post_doc.get('is_pinned'):
        pinned_count = db.posts.count_documents({'$and': [{'community_id': cid}, PUBLISHED_POST_FILTER, {'is_pinned': True}]})
        if pinned_count >= MAX_PINNED_COMMUNITY_POSTS:
            return jsonify({'result': 'fail', 'msg': f'Maksimal {MAX_PINNED_COMMUNITY_POSTS} postingan yang dapat disematkan di komunitas.'}), 400

    db.posts.update_one(
        {'_id': post_doc['_id']},
        {'$set': {'is_pinned': True, 'pinned_at': now_iso, 'pinned_by': current_username}}
    )
    _log_community_moderation(
        community_id=cid,
        actor_username=current_username,
        action_type='pin_post',
        target_type='post',
        target_id=post_id,
        target_user=post_doc.get('username'),
    )
    return jsonify({'result': 'success', 'msg': 'Postingan berhasil disematkan.', 'is_pinned': True, 'post_id': post_id}), 200


@app.route('/api/communities/<identifier>/posts/<post_id>/delete', methods=['POST', 'DELETE'])
def moderate_delete_community_post_api(identifier, post_id):
    """Menghapus postingan komunitas oleh Owner atau Moderator beserta pencatatan alasan."""
    current_username, comm_doc, cid, err_resp = _require_community_moderator_ctx(identifier, owner_only=False)
    if err_resp:
        return err_resp

    if not ObjectId.is_valid(post_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400
    post_doc = db.posts.find_one({'_id': ObjectId(post_id), 'community_id': cid})
    if not post_doc:
        return jsonify({'result': 'fail', 'msg': 'Postingan komunitas tidak ditemukan.'}), 404

    json_body = request.get_json(silent=True) if request.is_json else None
    reason = ((json_body.get('reason') if json_body else request.form.get('reason', '')) or '').strip()[:300]
    target_author = post_doc.get('username')

    _delete_post_with_cascade(post_doc)
    _log_community_moderation(
        community_id=cid,
        actor_username=current_username,
        action_type='delete_post',
        target_type='post',
        target_id=post_id,
        target_user=target_author,
        reason=reason,
        details={'excerpt': (post_doc.get('comment') or '')[:140]},
    )
    if target_author and target_author != current_username:
        msg_reason = f" Alasan: {reason}" if reason else ""
        create_notification(
            recipient=target_author,
            actor=current_username,
            notif_type='community_moderation',
            message=f"menghapus postingan Anda di komunitas {comm_doc.get('name', '')}.{msg_reason}",
        )
    return jsonify({'result': 'success', 'msg': 'Postingan komunitas berhasil dihapus oleh moderator.', 'post_id': post_id}), 200


@app.route('/api/communities/<identifier>/comments/<comment_id>/delete', methods=['POST', 'DELETE'])
def moderate_delete_community_comment_api(identifier, comment_id):
    """Menghapus komentar pada postingan komunitas oleh Owner atau Moderator."""
    current_username, comm_doc, cid, err_resp = _require_community_moderator_ctx(identifier, owner_only=False)
    if err_resp:
        return err_resp

    if not ObjectId.is_valid(comment_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid comment ID format'}), 400
    comment_doc = db.comments.find_one({'_id': ObjectId(comment_id)})
    if not comment_doc:
        return jsonify({'result': 'fail', 'msg': 'Komentar tidak ditemukan.'}), 404

    parent_pid = str(comment_doc.get('post_id') or '')
    if not ObjectId.is_valid(parent_pid):
        return jsonify({'result': 'fail', 'msg': 'Postingan induk komentar tidak valid.'}), 404
    parent_post = db.posts.find_one({'_id': ObjectId(parent_pid), 'community_id': cid})
    if not parent_post:
        return jsonify({'result': 'fail', 'msg': 'Komentar ini tidak berada dalam komunitas ini.'}), 404

    if comment_doc.get('is_deleted', False):
        return jsonify({'result': 'fail', 'msg': 'Komentar sudah dihapus sebelumnya.'}), 400

    json_body = request.get_json(silent=True) if request.is_json else None
    reason = ((json_body.get('reason') if json_body else request.form.get('reason', '')) or '').strip()[:300]
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    target_author = comment_doc.get('username')

    db.comments.update_one(
        {'_id': comment_doc['_id']},
        {
            '$set': {
                'is_deleted': True,
                'deleted_by_moderator': True,
                'deleted_by': current_username,
                'moderation_reason': reason,
                'content': '[Komentar ini dihapus oleh moderator komunitas]',
                'updated_at': now_iso,
            }
        }
    )
    if hasattr(db, 'comment_reactions'):
        db.comment_reactions.delete_many({'comment_id': comment_id})
    cleanup_notifications_for_comment(comment_id)

    _log_community_moderation(
        community_id=cid,
        actor_username=current_username,
        action_type='delete_comment',
        target_type='comment',
        target_id=comment_id,
        target_user=target_author,
        reason=reason,
        details={'post_id': parent_pid, 'excerpt': (comment_doc.get('content') or '')[:140]},
    )
    if target_author and target_author != current_username:
        msg_reason = f" Alasan: {reason}" if reason else ""
        create_notification(
            recipient=target_author,
            actor=current_username,
            notif_type='community_moderation',
            post_id=parent_pid,
            message=f"menghapus komentar Anda di komunitas {comm_doc.get('name', '')}.{msg_reason}",
        )
    return jsonify({'result': 'success', 'msg': 'Komentar berhasil dihapus oleh moderator.', 'comment_id': comment_id}), 200


@app.route('/api/communities/<identifier>/bans', methods=['GET'])
def list_community_bans_api(identifier):
    """Menampilkan daftar pengguna yang diblokir (banned) dari komunitas (Owner/Moderator)."""
    current_username, comm_doc, cid, err_resp = _require_community_moderator_ctx(identifier, owner_only=False)
    if err_resp:
        return err_resp

    if not hasattr(db, 'community_bans'):
        return jsonify({'result': 'success', 'bans': []}), 200

    ban_docs = list(db.community_bans.find({'community_id': cid}).sort([('banned_at', -1)]))
    usernames = [b.get('user_id') for b in ban_docs if b.get('user_id')]
    users_map = {}
    if usernames:
        for u in db.users.find({'username': {'$in': usernames}}, {'password': 0}):
            users_map[u['username']] = u

    bans = []
    for b in ban_docs:
        uname = b.get('user_id')
        u = users_map.get(uname, {})
        bans.append({
            '_id': str(b.get('_id', '')),
            'user_id': uname,
            'profile_name': u.get('profile_name', uname),
            'profile_pic_real': u.get('profile_pic_real', 'profile_pics/profile_placeholder.png'),
            'banned_by': b.get('banned_by', ''),
            'reason': b.get('reason', ''),
            'banned_at': b.get('banned_at', ''),
        })
    return jsonify({'result': 'success', 'bans': bans}), 200


@app.route('/api/communities/<identifier>/members/<target_username>/ban', methods=['POST'])
def ban_community_member_api(identifier, target_username):
    """Memblokir (ban) pengguna dari komunitas dan mencegahnya bergabung kembali (Owner/Moderator)."""
    current_username, comm_doc, cid, err_resp = _require_community_moderator_ctx(identifier, owner_only=False)
    if err_resp:
        return err_resp

    target_username = (target_username or '').strip().lstrip('@')
    if not target_username or target_username == current_username:
        return jsonify({'result': 'fail', 'msg': 'Target pengguna tidak valid untuk di-ban.'}), 400

    target_user = db.users.find_one({'username': target_username})
    if not target_user:
        return jsonify({'result': 'fail', 'msg': 'Pengguna tidak ditemukan.'}), 404

    if comm_doc.get('creator_id') == target_username:
        return jsonify({'result': 'fail', 'msg': 'Pemilik komunitas tidak dapat di-ban.'}), 400

    actor_is_owner = _is_community_owner(comm_doc, current_username)
    target_m = _get_community_membership(cid, target_username)
    if target_m:
        if target_m.get('role') in ('creator', 'owner'):
            return jsonify({'result': 'fail', 'msg': 'Pemilik komunitas tidak dapat di-ban.'}), 400
        if not actor_is_owner and target_m.get('role') == 'moderator':
            return jsonify({'result': 'fail', 'msg': 'Hanya pemilik komunitas yang dapat mem-ban moderator.'}), 403

    json_body = request.get_json(silent=True) if request.is_json else None
    reason = ((json_body.get('reason') if json_body else request.form.get('reason', '')) or '').strip()[:300]
    now_iso = datetime.now(timezone.utc).isoformat()

    db.community_members.delete_many({'community_id': cid, 'user_id': target_username})
    db.community_requests.delete_many({'community_id': cid, 'user_id': target_username})
    if hasattr(db, 'community_bans'):
        db.community_bans.update_one(
            {'community_id': cid, 'user_id': target_username},
            {'$set': {'banned_by': current_username, 'reason': reason, 'banned_at': now_iso}},
            upsert=True,
        )
    _sync_community_member_count(cid)

    _log_community_moderation(
        community_id=cid,
        actor_username=current_username,
        action_type='ban_member',
        target_type='user',
        target_id=target_username,
        target_user=target_username,
        reason=reason,
    )
    msg_reason = f" Alasan: {reason}" if reason else ""
    create_notification(
        recipient=target_username,
        actor=current_username,
        notif_type='community_moderation',
        message=f"memblokir (ban) Anda dari komunitas {comm_doc.get('name', '')}.{msg_reason}",
    )
    return jsonify({
        'result': 'success',
        'msg': f'@{target_username} telah di-ban dari komunitas.',
        'community': _recalc_or_get_community_response(comm_doc, current_username),
    }), 200


@app.route('/api/communities/<identifier>/members/<target_username>/unban', methods=['POST', 'DELETE'])
def unban_community_member_api(identifier, target_username):
    """Mencabut status ban pengguna pada komunitas (Owner/Moderator)."""
    current_username, comm_doc, cid, err_resp = _require_community_moderator_ctx(identifier, owner_only=False)
    if err_resp:
        return err_resp

    target_username = (target_username or '').strip().lstrip('@')
    if not hasattr(db, 'community_bans'):
        return jsonify({'result': 'fail', 'msg': 'Data ban tidak ditemukan.'}), 404

    del_res = db.community_bans.delete_one({'community_id': cid, 'user_id': target_username})
    if del_res.deleted_count == 0:
        return jsonify({'result': 'fail', 'msg': f'@{target_username} tidak sedang berada dalam daftar ban.'}), 404

    _log_community_moderation(
        community_id=cid,
        actor_username=current_username,
        action_type='unban_member',
        target_type='user',
        target_id=target_username,
        target_user=target_username,
    )
    return jsonify({'result': 'success', 'msg': f'Ban terhadap @{target_username} telah dicabut.'}), 200


@app.route('/api/communities/<identifier>/moderation/reports', methods=['GET'])
def list_community_moderation_reports_api(identifier):
    """Antrean laporan khusus owner dan moderator komunitas (terintegrasi dengan db.reports)."""
    current_username, comm_doc, cid, err_resp = _require_community_moderator_ctx(identifier, owner_only=False)
    if err_resp:
        return err_resp

    if not hasattr(db, 'reports'):
        return jsonify({'result': 'success', 'reports': [], 'counts': {}}), 200

    status_param = (request.args.get('status') or 'all').strip().lower()
    query = {'community_id': cid}
    if status_param and status_param != 'all':
        canonical = COMMUNITY_REPORT_STATUS_TO_CANONICAL.get(status_param)
        if not canonical:
            return jsonify({'result': 'fail', 'msg': 'Filter status laporan tidak valid.'}), 400
        query['status'] = canonical

    docs = list(db.reports.find(query).sort([('created_at', -1)]).limit(100))
    reports = []
    for r in docs:
        canon_status = r.get('status', 'pending')
        disp_status = r.get('community_status') or COMMUNITY_REPORT_CANONICAL_TO_DISPLAY.get(canon_status, canon_status)
        reports.append({
            '_id': str(r['_id']),
            'community_id': cid,
            'reporter_id': r.get('reporter_id'),
            'target_type': r.get('target_type'),
            'target_id': r.get('target_id'),
            'target_author': r.get('target_author'),
            'target_snapshot': r.get('target_snapshot') or {},
            'reason': r.get('reason'),
            'reason_label': r.get('reason_label'),
            'description': r.get('description', ''),
            'status': canon_status,
            'community_status': disp_status,
            'moderation_notes': r.get('moderation_notes') or [],
            'resolved_by': r.get('resolved_by'),
            'resolved_at': r.get('resolved_at'),
            'created_at': r.get('created_at', ''),
            'updated_at': r.get('updated_at', ''),
        })

    counts = {
        'all': db.reports.count_documents({'community_id': cid}),
        'pending': db.reports.count_documents({'community_id': cid, 'status': 'pending'}),
        'reviewed': db.reports.count_documents({'community_id': cid, 'status': 'under_review'}),
        'resolved': db.reports.count_documents({'community_id': cid, 'status': 'resolved'}),
        'dismissed': db.reports.count_documents({'community_id': cid, 'status': 'rejected'}),
    }
    return jsonify({'result': 'success', 'reports': reports, 'counts': counts}), 200


@app.route('/api/communities/<identifier>/moderation/reports/<report_id>', methods=['POST'])
def update_community_moderation_report_api(identifier, report_id):
    """Meninjau, menambah catatan, dan menyelesaikan laporan konten komunitas (Owner/Moderator)."""
    current_username, comm_doc, cid, err_resp = _require_community_moderator_ctx(identifier, owner_only=False)
    if err_resp:
        return err_resp

    if not ObjectId.is_valid(report_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid report ID format'}), 400

    report_doc = db.reports.find_one({'_id': ObjectId(report_id), 'community_id': cid})
    if not report_doc:
        return jsonify({'result': 'fail', 'msg': 'Laporan komunitas tidak ditemukan.'}), 404

    json_body = request.get_json(silent=True) if request.is_json else None
    src = json_body if json_body is not None else request.form

    raw_status = (src.get('status') or '').strip().lower()
    note_text = (src.get('note') or '').strip()[:500]
    action_taken = (src.get('action') or 'none').strip().lower()

    if not raw_status and not note_text and action_taken in ('', 'none'):
        return jsonify({'result': 'fail', 'msg': 'Minimal satu pembaruan status, catatan, atau tindakan wajib diisi.'}), 400

    now_iso = datetime.now(timezone.utc).isoformat()
    updates = {'updated_at': now_iso}

    if raw_status:
        canonical = COMMUNITY_REPORT_STATUS_TO_CANONICAL.get(raw_status)
        if not canonical:
            return jsonify({'result': 'fail', 'msg': 'Status laporan tidak valid. Gunakan pending, reviewed, resolved, atau dismissed.'}), 400
        updates['status'] = canonical
        updates['community_status'] = COMMUNITY_REPORT_CANONICAL_TO_DISPLAY.get(canonical, canonical)
        if canonical in ('resolved', 'rejected'):
            updates['resolved_by'] = current_username
            updates['resolved_at'] = now_iso
        else:
            updates['resolved_by'] = None
            updates['resolved_at'] = None

    # Eksekusi tindakan opsional langsung dari antrean moderasi
    target_type = report_doc.get('target_type')
    target_id = report_doc.get('target_id')
    target_author = report_doc.get('target_author')
    reason_for_action = note_text or report_doc.get('reason_label') or ''

    if action_taken == 'delete_post' and target_type == 'post' and ObjectId.is_valid(str(target_id)):
        pdoc = db.posts.find_one({'_id': ObjectId(target_id), 'community_id': cid})
        if pdoc:
            _delete_post_with_cascade(pdoc)
            _log_community_moderation(
                community_id=cid,
                actor_username=current_username,
                action_type='delete_post',
                target_type='post',
                target_id=target_id,
                target_user=target_author,
                reason=reason_for_action,
                details={'from_report_id': report_id},
            )
    elif action_taken == 'delete_comment' and target_type in ('comment', 'reply') and ObjectId.is_valid(str(target_id)):
        cdoc = db.comments.find_one({'_id': ObjectId(target_id)})
        if cdoc and not cdoc.get('is_deleted', False):
            db.comments.update_one(
                {'_id': cdoc['_id']},
                {'$set': {
                    'is_deleted': True,
                    'deleted_by_moderator': True,
                    'deleted_by': current_username,
                    'moderation_reason': reason_for_action,
                    'content': '[Komentar ini dihapus oleh moderator komunitas]',
                    'updated_at': datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
                }}
            )
            if hasattr(db, 'comment_reactions'):
                db.comment_reactions.delete_many({'comment_id': str(cdoc['_id'])})
            cleanup_notifications_for_comment(str(cdoc['_id']))
            _log_community_moderation(
                community_id=cid,
                actor_username=current_username,
                action_type='delete_comment',
                target_type='comment',
                target_id=target_id,
                target_user=target_author,
                reason=reason_for_action,
                details={'from_report_id': report_id},
            )
    elif action_taken == 'ban_user' and target_author:
        if comm_doc.get('creator_id') != target_author:
            db.community_members.delete_many({'community_id': cid, 'user_id': target_author})
            db.community_requests.delete_many({'community_id': cid, 'user_id': target_author})
            if hasattr(db, 'community_bans'):
                db.community_bans.update_one(
                    {'community_id': cid, 'user_id': target_author},
                    {'$set': {'banned_by': current_username, 'reason': reason_for_action, 'banned_at': now_iso}},
                    upsert=True,
                )
            _sync_community_member_count(cid)
            _log_community_moderation(
                community_id=cid,
                actor_username=current_username,
                action_type='ban_member',
                target_type='user',
                target_id=target_author,
                target_user=target_author,
                reason=reason_for_action,
                details={'from_report_id': report_id},
            )
    elif action_taken == 'kick_user' and target_author:
        if comm_doc.get('creator_id') != target_author:
            del_m = db.community_members.delete_one({'community_id': cid, 'user_id': target_author})
            if del_m.deleted_count > 0:
                _sync_community_member_count(cid)
                _log_community_moderation(
                    community_id=cid,
                    actor_username=current_username,
                    action_type='kick_member',
                    target_type='user',
                    target_id=target_author,
                    target_user=target_author,
                    reason=reason_for_action,
                    details={'from_report_id': report_id},
                )

    update_ops = {'$set': updates}
    if note_text:
        actor_role = 'owner' if _is_community_owner(comm_doc, current_username) else 'moderator'
        update_ops['$push'] = {
            'moderation_notes': {
                'author': current_username,
                'role': actor_role,
                'note': note_text,
                'action': action_taken if action_taken != 'none' else None,
                'created_at': now_iso,
            }
        }

    db.reports.update_one({'_id': report_doc['_id']}, update_ops)
    _log_community_moderation(
        community_id=cid,
        actor_username=current_username,
        action_type='report_update',
        target_type='report',
        target_id=report_id,
        target_user=target_author,
        reason=note_text,
        details={'status': updates.get('community_status') or report_doc.get('community_status'), 'action': action_taken},
    )

    updated = db.reports.find_one({'_id': report_doc['_id']}) or report_doc
    return jsonify({
        'result': 'success',
        'msg': 'Laporan komunitas berhasil diperbarui.',
        'report': {
            '_id': str(updated['_id']),
            'status': updated.get('status', 'pending'),
            'community_status': updated.get('community_status') or COMMUNITY_REPORT_CANONICAL_TO_DISPLAY.get(updated.get('status', 'pending'), 'pending'),
            'moderation_notes': updated.get('moderation_notes') or [],
            'resolved_by': updated.get('resolved_by'),
            'resolved_at': updated.get('resolved_at'),
        },
    }), 200


@app.route('/api/communities/<identifier>/moderation/logs', methods=['GET'])
def list_community_moderation_logs_api(identifier):
    """Riwayat tindakan dan alasan moderasi komunitas (khusus Owner/Moderator)."""
    current_username, comm_doc, cid, err_resp = _require_community_moderator_ctx(identifier, owner_only=False)
    if err_resp:
        return err_resp

    if not hasattr(db, 'community_moderation_logs'):
        return jsonify({'result': 'success', 'logs': []}), 200

    action_filter = (request.args.get('action_type') or '').strip()
    try:
        limit = max(1, min(int(request.args.get('limit', '50')), 100))
    except ValueError:
        limit = 50

    q = {'community_id': cid}
    if action_filter and action_filter != 'all':
        q['action_type'] = action_filter

    raw_logs = list(db.community_moderation_logs.find(q).sort([('created_at', -1)]).limit(limit))
    actors = list({l.get('actor_username') for l in raw_logs if l.get('actor_username')})
    users_map = {}
    if actors:
        for u in db.users.find({'username': {'$in': actors}}, {'profile_name': 1, 'username': 1}):
            users_map[u['username']] = u.get('profile_name', u['username'])

    logs = []
    for l in raw_logs:
        actor = l.get('actor_username', '')
        logs.append({
            '_id': str(l.get('_id', '')),
            'community_id': cid,
            'actor_username': actor,
            'actor_profile_name': users_map.get(actor, actor),
            'action_type': l.get('action_type', ''),
            'target_type': l.get('target_type'),
            'target_id': l.get('target_id'),
            'target_user': l.get('target_user'),
            'reason': l.get('reason', ''),
            'details': l.get('details') or {},
            'created_at': l.get('created_at', ''),
        })
    return jsonify({'result': 'success', 'logs': logs}), 200


# ==========================================
# DIRECT MESSAGING (DM) SUBSYSTEM
# ==========================================

DM_MAX_MESSAGE_LENGTH = 2000
DM_EDIT_WINDOW_SECONDS = int(os.getenv("DM_EDIT_WINDOW_SECONDS", "900"))  # 15 menit


def _emit_dm_realtime_event(event_name: str, payload: dict):
    """
    Hook event terdesentralisasi agar integrasi Flask-SocketIO (realtime push) dapat
    dipasang di masa depan tanpa mengubah kontrak endpoint HTTP yang sudah ada.
    """
    hook = app.config.get("DM_REALTIME_HOOK")
    if callable(hook):
        try:
            hook(event_name, payload)
        except Exception:
            pass


def _is_dm_account_active(user_doc: dict) -> bool:
    """Memeriksa apakah akun pengguna aktif (tidak deactivated atau suspended)."""
    if not user_doc:
        return False
    if user_doc.get("is_deactivated") or user_doc.get("is_suspended"):
        return False
    status_val = str(user_doc.get("status") or user_doc.get("account_status") or "active").strip().lower()
    return status_val not in ("deactivated", "suspended", "disabled", "banned")


def _is_dm_blocked(user_a: str, user_b: str, doc_a: dict = None, doc_b: dict = None) -> bool:
    """Memeriksa status blokir dua arah melalui koleksi db.blocks maupun daftar blocked_users."""
    if not user_a or not user_b:
        return False
    if hasattr(db, "blocks"):
        blk = db.blocks.find_one({
            "$or": [
                {"blocker": user_a, "blocked": user_b},
                {"blocker": user_b, "blocked": user_a},
            ]
        })
        if blk:
            return True
    if doc_a and user_b in (doc_a.get("blocked_users") or []):
        return True
    if doc_b and user_a in (doc_b.get("blocked_users") or []):
        return True
    return False


def _is_dm_muted(recipient: str, sender: str) -> bool:
    """Memeriksa apakah recipient membisukan sender (tetap boleh mengirim pesan, tanpa notifikasi)."""
    if not recipient or not sender or not hasattr(db, "mutes"):
        return False
    return bool(db.mutes.find_one({"muter": recipient, "muted": sender}))


def _can_dm_pair(sender_doc: dict, recipient_doc: dict):
    """
    Memvalidasi kebijakan keamanan & privasi antara pengirim dan penerima DM:
    - Kedua akun wajib aktif (bukan deactivated/suspended).
    - Tidak saling memblokir (arah mana pun).
    - Akun privat / dm_policy mengharuskan relasi follow atau kebijakan yang sesuai.
    Mengembalikan (allowed: bool, error_msg: str).
    """
    if not _is_dm_account_active(sender_doc):
        return False, "Akun Anda sedang dinonaktifkan atau ditangguhkan dan tidak dapat mengirim pesan."
    if not recipient_doc or not _is_dm_account_active(recipient_doc):
        return False, "Pengguna tujuan tidak tersedia atau sedang tidak aktif."

    sender_u = sender_doc.get("username")
    recipient_u = recipient_doc.get("username")
    if _is_dm_blocked(sender_u, recipient_u, sender_doc, recipient_doc):
        return False, "Pesan tidak dapat dikirim karena salah satu pengguna telah memblokir akun lainnya."

    dm_policy = str(recipient_doc.get("dm_policy") or "default").strip().lower()
    if dm_policy == "none":
        return False, "Pengguna ini menonaktifkan penerimaan pesan langsung."
    if dm_policy == "followers" and not is_following(sender_u, recipient_u):
        return False, "Pengguna ini hanya menerima pesan dari pengikutnya."
    if dm_policy == "following" and not is_following(recipient_u, sender_u):
        return False, "Pengguna ini hanya menerima pesan dari akun yang diikutinya."

    if recipient_doc.get("is_private"):
        has_connection = is_following(sender_u, recipient_u) or is_following(recipient_u, sender_u)
        if not has_connection:
            return False, "Akun privat hanya menerima pesan dari pengikut atau akun yang terhubung."

    return True, ""


def _dm_participant_key(user_a: str, user_b: str) -> str:
    pair = sorted([str(user_a).strip(), str(user_b).strip()])
    return f"{pair[0]}::{pair[1]}"


def _parse_iso_dt(iso_str: str):
    if not iso_str or not isinstance(iso_str, str):
        return None
    try:
        return datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    except ValueError:
        return None


def _within_dm_edit_window(msg_doc: dict) -> bool:
    created = _parse_iso_dt(msg_doc.get("created_at", ""))
    if not created:
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    elapsed = (datetime.now(timezone.utc) - created).total_seconds()
    return elapsed <= DM_EDIT_WINDOW_SECONDS


def _get_owned_conversation_or_error(conv_id: str, current_username: str):
    """Memvalidasi format ID, keberadaan percakapan, dan otorisasi keanggotaan percakapan."""
    if not conv_id or not ObjectId.is_valid(conv_id):
        return None, (jsonify({"result": "fail", "msg": "Invalid conversation ID format"}), 400)
    conv_doc = db.conversations.find_one({"_id": ObjectId(conv_id)})
    if not conv_doc:
        return None, (jsonify({"result": "fail", "msg": "Conversation not found"}), 404)
    if current_username not in (conv_doc.get("participants") or []):
        return None, (jsonify({"result": "fail", "msg": "You do not have access to this conversation"}), 403)
    return conv_doc, None


def _get_visible_last_message(cid: str, current_username: str):
    """Mengambil pesan terakhir yang belum dihapus untuk current_username pada percakapan cid."""
    docs = list(
        db.messages.find({"conversation_id": cid, "deleted_for": {"$ne": current_username}})
        .sort([("created_at", -1), ("_id", -1)])
        .limit(1)
    )
    return docs[0] if docs else None


def _serialize_dm_conversation(conv_doc: dict, current_username: str, users_map: dict = None) -> dict:
    cid = str(conv_doc["_id"])
    participants = list(conv_doc.get("participants") or [])
    other_username = next((p for p in participants if p != current_username), current_username)

    if users_map is not None:
        me_doc = users_map.get(current_username) or db.users.find_one({"username": current_username}, {"password": 0})
        other_doc = users_map.get(other_username) or db.users.find_one({"username": other_username}, {"password": 0})
    else:
        me_doc = db.users.find_one({"username": current_username}, {"password": 0})
        other_doc = db.users.find_one({"username": other_username}, {"password": 0})

    unread_count = db.messages.count_documents({
        "conversation_id": cid,
        "recipient_id": current_username,
        "is_read": False,
        "deleted_for": {"$ne": current_username},
    })

    can_message, restriction_msg = _can_dm_pair(me_doc or {}, other_doc)
    is_blocked = _is_dm_blocked(current_username, other_username, me_doc, other_doc)

    # Pastikan preview terbaru tidak menampilkan pesan yang telah dihapus oleh current_username
    last_visible = _get_visible_last_message(cid, current_username)
    if last_visible:
        preview = (last_visible.get("content") or "")[:120]
        last_at = last_visible.get("created_at", conv_doc.get("last_message_at", ""))
        last_sender = last_visible.get("sender_id")
    else:
        preview = ""
        last_at = conv_doc.get("created_at", "")
        last_sender = None

    return {
        "_id": cid,
        "participants": participants,
        "other_user": {
            "username": other_username,
            "profile_name": (other_doc or {}).get("profile_name", other_username),
            "profile_pic_real": (other_doc or {}).get("profile_pic_real", "profile_pics/profile_placeholder.png"),
            "is_active": _is_dm_account_active(other_doc),
            "is_private": bool((other_doc or {}).get("is_private", False)),
        },
        "last_message_preview": preview,
        "last_message_sender": last_sender,
        "last_message_at": last_at,
        "unread_count": int(unread_count),
        "is_blocked": bool(is_blocked),
        "can_message": bool(can_message),
        "restriction_reason": restriction_msg,
        "created_at": conv_doc.get("created_at", ""),
        "updated_at": conv_doc.get("updated_at", ""),
    }


def _serialize_dm_message(msg_doc: dict, current_username: str) -> dict:
    is_mine = (msg_doc.get("sender_id") == current_username)
    return {
        "_id": str(msg_doc["_id"]),
        "conversation_id": msg_doc.get("conversation_id", ""),
        "sender_id": msg_doc.get("sender_id", ""),
        "recipient_id": msg_doc.get("recipient_id", ""),
        "content": msg_doc.get("content", ""),
        "reply_to_id": msg_doc.get("reply_to_id"),
        "reply_to_snapshot": msg_doc.get("reply_to_snapshot"),
        "is_mine": is_mine,
        "is_edited": bool(msg_doc.get("is_edited", False)),
        "edited_at": msg_doc.get("edited_at"),
        "is_read": bool(msg_doc.get("is_read", False)),
        "read_at": msg_doc.get("read_at"),
        "can_edit": bool(is_mine and _within_dm_edit_window(msg_doc)),
        "created_at": msg_doc.get("created_at", ""),
        "delivered": True,
    }


@app.route('/messages', methods=['GET'])
@app.route('/inbox', methods=['GET'])
@app.route('/messages/<conversation_id>', methods=['GET'])
def messages_inbox_page(conversation_id=None):
    """Halaman Inbox & Direct Messaging (desktop split-pane & navigasi mobile)."""
    payload = get_current_user_from_token()
    if not payload:
        return redirect(url_for('login'))

    current_username = payload.get('id')
    user_info = db.users.find_one({'username': current_username}, {'_id': False})
    if not user_info:
        return redirect(url_for('login'))

    initial_to = (request.args.get('to') or '').strip().lstrip('@')
    initial_cid = conversation_id or (request.args.get('conversation_id') or '').strip()
    return render_template(
        'messages.html',
        user_info=user_info,
        current_user=user_info,
        initial_to=initial_to,
        initial_conversation_id=initial_cid,
    )


@app.route('/api/messages/unread_count', methods=['GET'])
def dm_unread_count_api():
    """Mengembalikan jumlah total pesan langsung belum dibaca milik pengguna aktif."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    count = db.messages.count_documents({
        'recipient_id': current_username,
        'is_read': False,
        'deleted_for': {'$ne': current_username},
    })
    return jsonify({'result': 'success', 'unread_count': int(count)}), 200


@app.route('/api/messages/conversations', methods=['GET'])
def list_dm_conversations_api():
    """Mengambil daftar percakapan pengguna diurutkan dari aktivitas terbaru dengan cursor pagination."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    cursor = (request.args.get('cursor') or '').strip()
    limit_raw = (request.args.get('limit') or '20').strip()
    try:
        limit = max(1, min(int(limit_raw), 50))
    except ValueError:
        return jsonify({'result': 'fail', 'msg': 'Invalid limit parameter'}), 400

    query = {'participants': current_username}
    if cursor:
        if not ObjectId.is_valid(cursor):
            return jsonify({'result': 'fail', 'msg': 'Invalid cursor parameter'}), 400
        anchor = db.conversations.find_one({'_id': ObjectId(cursor), 'participants': current_username})
        if not anchor:
            return jsonify({'result': 'fail', 'msg': 'Cursor not found'}), 404
        anchor_ts = anchor.get('last_message_at', '')
        query = {
            '$and': [
                {'participants': current_username},
                {'$or': [
                    {'last_message_at': {'$lt': anchor_ts}},
                    {'last_message_at': anchor_ts, '_id': {'$lt': anchor['_id']}},
                ]}
            ]
        }

    docs = list(db.conversations.find(query).sort([('last_message_at', -1), ('_id', -1)]).limit(limit + 1))
    has_more = len(docs) > limit
    docs = docs[:limit]

    all_usernames = {current_username}
    for d in docs:
        for p in (d.get('participants') or []):
            all_usernames.add(p)
    users_map = {u['username']: u for u in db.users.find({'username': {'$in': list(all_usernames)}}, {'password': 0})}

    conversations = [_serialize_dm_conversation(d, current_username, users_map=users_map) for d in docs]
    next_cursor = str(docs[-1]['_id']) if has_more else None
    return jsonify({
        'result': 'success',
        'conversations': conversations,
        'has_more': has_more,
        'next_cursor': next_cursor,
    }), 200


@app.route('/api/messages/conversations', methods=['POST'])
def create_or_open_dm_conversation_api():
    """
    Membuat percakapan 1-ke-1 baru atau membuka percakapan yang sudah ada (mencegah duplikasi).
    Menegakkan blokir, status akun nonaktif/ditangguhkan, dan aturan akun privat.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    sender_doc = db.users.find_one({'username': current_username}, {'password': 0})
    if not sender_doc:
        return jsonify({'result': 'fail', 'msg': 'User profile not found'}), 404

    json_body = request.get_json(silent=True) if request.is_json else None
    raw_recipient = (
        (json_body.get('recipient') or json_body.get('username') or json_body.get('recipient_username'))
        if json_body is not None else
        (request.form.get('recipient') or request.form.get('username') or request.form.get('recipient_username'))
    )
    recipient_username = str(raw_recipient or '').strip().lstrip('@')
    if not recipient_username:
        return jsonify({'result': 'fail', 'msg': 'Username penerima wajib diisi.'}), 400
    if recipient_username == current_username:
        return jsonify({'result': 'fail', 'msg': 'Anda tidak dapat memulai percakapan dengan diri sendiri.'}), 400

    recipient_doc = db.users.find_one({'username': recipient_username}, {'password': 0})
    if not recipient_doc:
        return jsonify({'result': 'fail', 'msg': 'Pengguna tujuan tidak ditemukan.'}), 404

    pkey = _dm_participant_key(current_username, recipient_username)
    existing = db.conversations.find_one({'participant_key': pkey})
    if existing:
        return jsonify({
            'result': 'success',
            'msg': 'Percakapan ditemukan.',
            'created': False,
            'conversation': _serialize_dm_conversation(existing, current_username),
        }), 200

    # Untuk percakapan baru, tegakkan aturan keamanan & privasi secara ketat
    allowed, reason_msg = _can_dm_pair(sender_doc, recipient_doc)
    if not allowed:
        return jsonify({'result': 'fail', 'msg': reason_msg}), 403

    now_iso = datetime.now(timezone.utc).isoformat()
    conv_doc = {
        'participants': sorted([current_username, recipient_username]),
        'participant_key': pkey,
        'last_message_id': None,
        'last_message_preview': '',
        'last_message_sender': None,
        'last_message_at': now_iso,
        'created_by': current_username,
        'created_at': now_iso,
        'updated_at': now_iso,
    }
    try:
        res = db.conversations.insert_one(conv_doc)
        conv_doc['_id'] = res.inserted_id
        status_code = 201
        created_flag = True
    except DuplicateKeyError:
        conv_doc = db.conversations.find_one({'participant_key': pkey})
        status_code = 200
        created_flag = False

    return jsonify({
        'result': 'success',
        'msg': 'Percakapan siap digunakan.',
        'created': created_flag,
        'conversation': _serialize_dm_conversation(conv_doc, current_username),
    }), status_code


@app.route('/api/messages/conversations/<conversation_id>', methods=['GET'])
def get_single_dm_conversation_api(conversation_id):
    """Mengambil detail satu percakapan milik pengguna aktif."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    conv_doc, err_resp = _get_owned_conversation_or_error(conversation_id, current_username)
    if err_resp:
        return err_resp

    return jsonify({
        'result': 'success',
        'conversation': _serialize_dm_conversation(conv_doc, current_username),
    }), 200


@app.route('/api/messages/conversations/<conversation_id>/messages', methods=['GET'])
def list_dm_messages_api(conversation_id):
    """
    Mengambil pesan dalam percakapan secara kronologis (oldest -> newest untuk tampilan chat)
    dengan cursor pagination ke belakang ('cursor' / 'before_id') dan dukungan polling 'after_id'.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    conv_doc, err_resp = _get_owned_conversation_or_error(conversation_id, current_username)
    if err_resp:
        return err_resp

    cid = str(conv_doc['_id'])
    cursor = (request.args.get('cursor') or request.args.get('before_id') or '').strip()
    after_id = (request.args.get('after_id') or '').strip()
    limit_raw = (request.args.get('limit') or '30').strip()
    try:
        limit = max(1, min(int(limit_raw), 50))
    except ValueError:
        return jsonify({'result': 'fail', 'msg': 'Invalid limit parameter'}), 400

    base_filter = {
        'conversation_id': cid,
        'deleted_for': {'$ne': current_username},
    }

    if after_id:
        if not ObjectId.is_valid(after_id):
            return jsonify({'result': 'fail', 'msg': 'Invalid after_id parameter'}), 400
        anchor = db.messages.find_one({'_id': ObjectId(after_id), 'conversation_id': cid})
        if anchor:
            query = {
                '$and': [
                    base_filter,
                    {'$or': [
                        {'created_at': {'$gt': anchor.get('created_at', '')}},
                        {'created_at': anchor.get('created_at', ''), '_id': {'$gt': anchor['_id']}},
                    ]}
                ]
            }
        else:
            query = base_filter
        docs = list(db.messages.find(query).sort([('created_at', 1), ('_id', 1)]).limit(limit))
        return jsonify({
            'result': 'success',
            'messages': [_serialize_dm_message(m, current_username) for m in docs],
            'has_more': False,
            'next_cursor': None,
        }), 200

    query = base_filter
    if cursor:
        if not ObjectId.is_valid(cursor):
            return jsonify({'result': 'fail', 'msg': 'Invalid cursor parameter'}), 400
        anchor = db.messages.find_one({'_id': ObjectId(cursor), 'conversation_id': cid})
        if not anchor:
            return jsonify({'result': 'fail', 'msg': 'Cursor not found'}), 404
        anchor_ts = anchor.get('created_at', '')
        query = {
            '$and': [
                base_filter,
                {'$or': [
                    {'created_at': {'$lt': anchor_ts}},
                    {'created_at': anchor_ts, '_id': {'$lt': anchor['_id']}},
                ]}
            ]
        }

    # Ambil terbaru terlebih dahulu untuk slicing efisien, lalu balik ke urutan kronologis
    docs_desc = list(db.messages.find(query).sort([('created_at', -1), ('_id', -1)]).limit(limit + 1))
    has_more = len(docs_desc) > limit
    docs_desc = docs_desc[:limit]
    docs_chrono = list(reversed(docs_desc))
    next_cursor = str(docs_chrono[0]['_id']) if (has_more and docs_chrono) else None

    return jsonify({
        'result': 'success',
        'messages': [_serialize_dm_message(m, current_username) for m in docs_chrono],
        'has_more': has_more,
        'next_cursor': next_cursor,
        'conversation': _serialize_dm_conversation(conv_doc, current_username),
    }), 200


@app.route('/api/messages/conversations/<conversation_id>/messages', methods=['POST'])
def send_dm_message_api(conversation_id):
    """Mengirim pesan teks baru (dengan dukungan reply_to_id) pada percakapan terautentikasi."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    conv_doc, err_resp = _get_owned_conversation_or_error(conversation_id, current_username)
    if err_resp:
        return err_resp

    cid = str(conv_doc['_id'])
    participants = list(conv_doc.get('participants') or [])
    recipient_username = next((p for p in participants if p != current_username), None)
    if not recipient_username:
        return jsonify({'result': 'fail', 'msg': 'Invalid conversation participants'}), 400

    sender_doc = db.users.find_one({'username': current_username}, {'password': 0})
    recipient_doc = db.users.find_one({'username': recipient_username}, {'password': 0})
    allowed, reason_msg = _can_dm_pair(sender_doc or {}, recipient_doc)
    if not allowed:
        return jsonify({'result': 'fail', 'msg': reason_msg}), 403

    json_body = request.get_json(silent=True) if request.is_json else None
    raw_content = json_body.get('content') if json_body is not None else (request.form.get('content') or request.form.get('message'))
    raw_reply_id = json_body.get('reply_to_id') if json_body is not None else request.form.get('reply_to_id')

    if not isinstance(raw_content, str) or not raw_content.strip():
        return jsonify({'result': 'fail', 'msg': 'Isi pesan tidak boleh kosong.'}), 400
    content = raw_content.strip()
    if len(content) > DM_MAX_MESSAGE_LENGTH:
        return jsonify({'result': 'fail', 'msg': f'Panjang pesan maksimal {DM_MAX_MESSAGE_LENGTH} karakter.'}), 400

    reply_to_id = None
    reply_snapshot = None
    if raw_reply_id is not None and str(raw_reply_id).strip():
        clean_rid = str(raw_reply_id).strip()
        if not ObjectId.is_valid(clean_rid):
            return jsonify({'result': 'fail', 'msg': 'Format reply_to_id tidak valid.'}), 400
        target_reply = db.messages.find_one({'_id': ObjectId(clean_rid), 'conversation_id': cid})
        if not target_reply or current_username in (target_reply.get('deleted_for') or []):
            return jsonify({'result': 'fail', 'msg': 'Pesan yang dibalas tidak ditemukan dalam percakapan ini.'}), 404
        reply_to_id = clean_rid
        reply_snapshot = {
            '_id': clean_rid,
            'sender_id': target_reply.get('sender_id', ''),
            'content': (target_reply.get('content') or '')[:120],
        }

    now_iso = datetime.now(timezone.utc).isoformat()
    msg_doc = {
        'conversation_id': cid,
        'sender_id': current_username,
        'recipient_id': recipient_username,
        'content': content,
        'reply_to_id': reply_to_id,
        'reply_to_snapshot': reply_snapshot,
        'is_edited': False,
        'edited_at': None,
        'deleted_for': [],
        'is_read': False,
        'read_at': None,
        'created_at': now_iso,
    }
    res = db.messages.insert_one(msg_doc)
    msg_doc['_id'] = res.inserted_id
    mid_str = str(res.inserted_id)

    db.conversations.update_one(
        {'_id': conv_doc['_id']},
        {'$set': {
            'last_message_id': mid_str,
            'last_message_preview': content[:160],
            'last_message_sender': current_username,
            'last_message_at': now_iso,
            'updated_at': now_iso,
        }}
    )

    # Notifikasi DM terdeduplikasi per percakapan (hanya jika penerima tidak membisukan pengirim)
    if not _is_dm_muted(recipient_username, current_username):
        create_notification(
            recipient=recipient_username,
            actor=current_username,
            notif_type='direct_message',
            conversation_id=cid,
            message=f"mengirim pesan: {content[:50]}{'...' if len(content) > 50 else ''}"
        )

    serialized = _serialize_dm_message(msg_doc, current_username)
    _emit_dm_realtime_event('dm_message_sent', {'conversation_id': cid, 'message': serialized})

    return jsonify({
        'result': 'success',
        'msg': 'Pesan berhasil dikirim.',
        'message': serialized,
    }), 201


@app.route('/api/messages/conversations/<conversation_id>/read', methods=['POST'])
def mark_dm_conversation_read_api(conversation_id):
    """Menandai seluruh pesan masuk pada percakapan ini sebagai telah dibaca."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    conv_doc, err_resp = _get_owned_conversation_or_error(conversation_id, current_username)
    if err_resp:
        return err_resp

    cid = str(conv_doc['_id'])
    now_iso = datetime.now(timezone.utc).isoformat()
    upd = db.messages.update_many(
        {
            'conversation_id': cid,
            'recipient_id': current_username,
            'is_read': False,
        },
        {'$set': {'is_read': True, 'read_at': now_iso}}
    )
    mark_dm_notifications_read(current_username, cid)

    total_unread = db.messages.count_documents({
        'recipient_id': current_username,
        'is_read': False,
        'deleted_for': {'$ne': current_username},
    })
    _emit_dm_realtime_event('dm_read_receipt', {'conversation_id': cid, 'reader': current_username, 'read_at': now_iso})

    return jsonify({
        'result': 'success',
        'msg': 'Percakapan ditandai telah dibaca.',
        'marked_count': int(getattr(upd, 'modified_count', 0)),
        'unread_count': int(total_unread),
        'read_at': now_iso,
    }), 200


@app.route('/api/messages/<message_id>', methods=['PUT', 'PATCH', 'POST'])
@app.route('/api/messages/<message_id>/edit', methods=['POST'])
def edit_dm_message_api(message_id):
    """Mengedit isi pesan milik pengirim dalam batas waktu pengeditan yang diizinkan."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not message_id or not ObjectId.is_valid(message_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid message ID format'}), 400

    msg_doc = db.messages.find_one({'_id': ObjectId(message_id)})
    if not msg_doc or current_username in (msg_doc.get('deleted_for') or []):
        return jsonify({'result': 'fail', 'msg': 'Message not found'}), 404

    conv_doc, err_resp = _get_owned_conversation_or_error(msg_doc.get('conversation_id'), current_username)
    if err_resp:
        return err_resp

    if msg_doc.get('sender_id') != current_username:
        return jsonify({'result': 'fail', 'msg': 'You can only edit your own messages'}), 403

    sender_doc = db.users.find_one({'username': current_username}, {'password': 0})
    if not _is_dm_account_active(sender_doc):
        return jsonify({'result': 'fail', 'msg': 'Akun Anda sedang nonaktif atau ditangguhkan.'}), 403

    if not _within_dm_edit_window(msg_doc):
        return jsonify({'result': 'fail', 'msg': 'Batas waktu pengeditan pesan telah berakhir.'}), 400

    json_body = request.get_json(silent=True) if request.is_json else None
    raw_content = json_body.get('content') if json_body is not None else request.form.get('content')
    if not isinstance(raw_content, str) or not raw_content.strip():
        return jsonify({'result': 'fail', 'msg': 'Isi pesan tidak boleh kosong.'}), 400
    new_content = raw_content.strip()
    if len(new_content) > DM_MAX_MESSAGE_LENGTH:
        return jsonify({'result': 'fail', 'msg': f'Panjang pesan maksimal {DM_MAX_MESSAGE_LENGTH} karakter.'}), 400

    now_iso = datetime.now(timezone.utc).isoformat()
    db.messages.update_one(
        {'_id': msg_doc['_id']},
        {'$set': {'content': new_content, 'is_edited': True, 'edited_at': now_iso}}
    )
    if conv_doc.get('last_message_id') == str(msg_doc['_id']):
        db.conversations.update_one(
            {'_id': conv_doc['_id']},
            {'$set': {'last_message_preview': new_content[:160], 'updated_at': now_iso}}
        )

    updated = db.messages.find_one({'_id': msg_doc['_id']}) or {**msg_doc, 'content': new_content, 'is_edited': True, 'edited_at': now_iso}
    serialized = _serialize_dm_message(updated, current_username)
    _emit_dm_realtime_event('dm_message_edited', {'conversation_id': str(conv_doc['_id']), 'message': serialized})

    return jsonify({
        'result': 'success',
        'msg': 'Pesan berhasil diperbarui.',
        'message': serialized,
    }), 200


@app.route('/api/messages/<message_id>', methods=['DELETE'])
@app.route('/api/messages/<message_id>/delete', methods=['POST'])
def delete_dm_message_for_self_api(message_id):
    """Menghapus pesan hanya untuk pengguna aktif (delete for yourself) secara aman."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not message_id or not ObjectId.is_valid(message_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid message ID format'}), 400

    msg_doc = db.messages.find_one({'_id': ObjectId(message_id)})
    if not msg_doc:
        return jsonify({'result': 'fail', 'msg': 'Message not found'}), 404

    conv_doc, err_resp = _get_owned_conversation_or_error(msg_doc.get('conversation_id'), current_username)
    if err_resp:
        return err_resp

    db.messages.update_one(
        {'_id': msg_doc['_id']},
        {'$addToSet': {'deleted_for': current_username}}
    )

    return jsonify({
        'result': 'success',
        'msg': 'Pesan dihapus untuk Anda.',
        'message_id': str(msg_doc['_id']),
        'conversation_id': str(conv_doc['_id']),
    }), 200


# ==========================================
# COMMENT & REPLY REACTIONS SUBSYSTEM
# ==========================================

COMMENT_REACTION_TYPES = ("like", "love", "haha", "wow", "sad", "angry")
COMMENT_REACTION_EMOJIS = {
    "like": "❤️",
    "love": "🥰",
    "haha": "😂",
    "wow": "😮",
    "sad": "😢",
    "angry": "😡",
}


def _batch_comment_reactions_metadata(comment_ids: list, current_username: str = None, blocked_users: set = None) -> dict:
    """
    Mengambil ringkasan reaksi untuk sekumpulan komentar/reply dalam satu batch query
    untuk menghindari N+1 database queries.
    """
    if not comment_ids or not hasattr(db, "comment_reactions"):
        return {}

    clean_ids = [str(cid) for cid in comment_ids if cid]
    if not clean_ids:
        return {}

    blocked_set = set(blocked_users) if blocked_users else set()
    summary = {
        cid: {
            "reaction_count": 0,
            "reaction_counts": {},
            "my_reaction": None,
            "has_reacted": False,
        }
        for cid in clean_ids
    }

    rows = db.comment_reactions.find(
        {"target_id": {"$in": clean_ids}},
        {"target_id": 1, "username": 1, "reaction_type": 1},
    )
    for row in rows:
        cid = str(row.get("target_id", ""))
        uname = row.get("username")
        rtype = row.get("reaction_type")
        if cid not in summary or rtype not in COMMENT_REACTION_TYPES:
            continue
        if uname and uname in blocked_set and uname != current_username:
            continue

        entry = summary[cid]
        entry["reaction_count"] += 1
        entry["reaction_counts"][rtype] = entry["reaction_counts"].get(rtype, 0) + 1
        if current_username and uname == current_username:
            entry["my_reaction"] = rtype
            entry["has_reacted"] = True

    return summary


def _get_accessible_comment_or_error(comment_id: str, current_username: str):
    """
    Memvalidasi format comment_id, keberadaan komentar/reply, status tidak terhapus,
    keberadaan post induk, serta batasan privasi, blokir, dan akun aktif.
    """
    if not comment_id or not ObjectId.is_valid(comment_id):
        return None, None, (jsonify({"result": "fail", "msg": "Invalid comment ID format"}), 400)

    comment_doc = db.comments.find_one({"_id": ObjectId(comment_id)})
    if not comment_doc:
        return None, None, (jsonify({"result": "fail", "msg": "Comment not found"}), 404)

    if comment_doc.get("is_deleted", False):
        return None, None, (jsonify({"result": "fail", "msg": "Cannot react to a deleted comment or reply"}), 400)

    post_id_str = str(comment_doc.get("post_id", ""))
    if not post_id_str or not ObjectId.is_valid(post_id_str):
        return None, None, (jsonify({"result": "fail", "msg": "Parent post not found"}), 404)

    post_doc = db.posts.find_one({"_id": ObjectId(post_id_str)})
    if not post_doc:
        return None, None, (jsonify({"result": "fail", "msg": "Parent post not found"}), 404)

    if is_account_deactivated(current_username):
        return None, None, (jsonify({"result": "fail", "msg": "Deactivated accounts cannot perform this action"}), 403)

    if not _user_can_access_post(post_doc, current_username):
        return None, None, (jsonify({"result": "fail", "msg": "You do not have access to this post"}), 403)

    comment_author = comment_doc.get("username")
    if comment_author and comment_author != current_username:
        if has_block_relation(current_username, comment_author):
            return None, None, (jsonify({"result": "fail", "msg": "Cannot react due to block restrictions"}), 403)
        if not can_view_user_content(current_username, comment_author):
            return None, None, (jsonify({"result": "fail", "msg": "You do not have permission to view or react to this comment"}), 403)

    return comment_doc, post_doc, None


def _get_single_comment_reaction_summary(comment_id: str, current_username: str) -> dict:
    blocked_related = get_all_blocked_relation_usernames(current_username) if current_username else set()
    meta_map = _batch_comment_reactions_metadata([comment_id], current_username, blocked_users=blocked_related)
    return meta_map.get(str(comment_id), {
        "reaction_count": 0,
        "reaction_counts": {},
        "my_reaction": None,
        "has_reacted": False,
    })


@app.route('/api/comments/<comment_id>/reactions', methods=['POST', 'PUT'])
def toggle_comment_reaction_api(comment_id):
    """
    Menambahkan, mengubah, atau menghapus reaksi (toggle) pada komentar maupun nested reply.
    Satu pengguna hanya dapat memiliki satu reaksi aktif per target (race-safe dengan unique index).
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    json_body = request.get_json(silent=True) if request.is_json else None
    src = json_body if json_body is not None else request.form

    # Tolak upaya IDOR / spoofing identitas user lain melalui body request
    spoof_user = src.get('username') or src.get('user_id')
    if spoof_user and str(spoof_user).strip() != current_username:
        return jsonify({'result': 'fail', 'msg': 'Identity spoofing is forbidden'}), 403

    raw_type = src.get('reaction_type') or src.get('type') or ''
    reaction_type = str(raw_type).strip().lower()
    if reaction_type not in COMMENT_REACTION_TYPES:
        return jsonify({
            'result': 'fail',
            'msg': f"Invalid reaction type. Allowed: {', '.join(COMMENT_REACTION_TYPES)}"
        }), 400

    comment_doc, post_doc, err_resp = _get_accessible_comment_or_error(comment_id, current_username)
    if err_resp:
        return err_resp

    target_id = str(comment_doc['_id'])
    post_id = str(post_doc['_id'])
    target_type = 'reply' if comment_doc.get('parent_comment_id') else 'comment'
    comment_owner = comment_doc.get('username')
    now_iso = datetime.now(timezone.utc).isoformat()

    existing = db.comment_reactions.find_one({
        'target_id': target_id,
        'username': current_username,
    })

    action = 'added'
    if existing:
        if existing.get('reaction_type') == reaction_type:
            # Klik reaksi yang sama -> hapus (toggle off)
            db.comment_reactions.delete_one({'_id': existing['_id']})
            action = 'removed'
            if comment_owner and comment_owner != current_username:
                cleanup_comment_reaction_notification(comment_owner, current_username, target_id)
        else:
            # Pilih reaksi berbeda -> perbarui reaksi aktif
            db.comment_reactions.update_one(
                {'_id': existing['_id']},
                {'$set': {'reaction_type': reaction_type, 'updated_at': now_iso}}
            )
            action = 'updated'
    else:
        doc = {
            'target_id': target_id,
            'target_type': target_type,
            'post_id': post_id,
            'username': current_username,
            'reaction_type': reaction_type,
            'created_at': now_iso,
            'updated_at': now_iso,
        }
        try:
            db.comment_reactions.insert_one(doc)
        except DuplicateKeyError:
            # Tangani race condition request bersamaan secara aman
            db.comment_reactions.update_one(
                {'target_id': target_id, 'username': current_username},
                {'$set': {'reaction_type': reaction_type, 'updated_at': now_iso}}
            )
            action = 'updated'

    # Notifikasi hanya saat menambahkan/mengubah reaksi pada komentar/reply pengguna lain (tanpa mute/block)
    if action in ('added', 'updated') and comment_owner and comment_owner != current_username:
        if not is_muted(comment_owner, current_username) and not has_block_relation(comment_owner, current_username):
            emoji = COMMENT_REACTION_EMOJIS.get(reaction_type, '')
            kind_label = 'balasan' if target_type == 'reply' else 'komentar'
            create_notification(
                recipient=comment_owner,
                actor=current_username,
                notif_type='comment_reaction',
                post_id=post_id,
                comment_id=target_id,
                action_type=reaction_type,
                message=f"memberikan reaksi {emoji} ({reaction_type}) pada {kind_label} Anda."
            )

    summary = _get_single_comment_reaction_summary(target_id, current_username)
    return jsonify({
        'result': 'success',
        'msg': f'Comment reaction {action}',
        'action': action,
        'target_id': target_id,
        'target_type': target_type,
        'post_id': post_id,
        **summary,
    }), 200


@app.route('/api/comments/<comment_id>/reactions', methods=['DELETE'])
def remove_comment_reaction_api(comment_id):
    """Menghapus reaksi aktif milik pengguna saat ini pada komentar atau reply secara idempotent."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comment_doc, post_doc, err_resp = _get_accessible_comment_or_error(comment_id, current_username)
    if err_resp:
        return err_resp

    target_id = str(comment_doc['_id'])
    comment_owner = comment_doc.get('username')

    res = db.comment_reactions.delete_one({'target_id': target_id, 'username': current_username})
    if comment_owner and comment_owner != current_username:
        cleanup_comment_reaction_notification(comment_owner, current_username, target_id)

    summary = _get_single_comment_reaction_summary(target_id, current_username)
    return jsonify({
        'result': 'success',
        'msg': 'Comment reaction removed' if getattr(res, 'deleted_count', 0) > 0 else 'No active reaction to remove',
        'target_id': target_id,
        'post_id': str(post_doc['_id']),
        **summary,
    }), 200


@app.route('/api/comments/<comment_id>/reactions', methods=['GET'])
def get_comment_reactions_api(comment_id):
    """Mengambil ringkasan jumlah, breakdown per tipe, dan status reaksi pengguna aktif."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comment_doc, post_doc, err_resp = _get_accessible_comment_or_error(comment_id, current_username)
    if err_resp:
        return err_resp

    target_id = str(comment_doc['_id'])
    summary = _get_single_comment_reaction_summary(target_id, current_username)
    return jsonify({
        'result': 'success',
        'target_id': target_id,
        'target_type': 'reply' if comment_doc.get('parent_comment_id') else 'comment',
        'post_id': str(post_doc['_id']),
        **summary,
    }), 200


@app.route('/api/comments/<comment_id>/reactions/users', methods=['GET'])
def get_comment_reaction_users_api(comment_id):
    """Mengambil daftar pengguna yang memberikan reaksi pada komentar/reply dengan filter opsional per tipe."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    comment_doc, post_doc, err_resp = _get_accessible_comment_or_error(comment_id, current_username)
    if err_resp:
        return err_resp

    target_id = str(comment_doc['_id'])
    filter_type = (request.args.get('type') or '').strip().lower()
    if filter_type and filter_type not in COMMENT_REACTION_TYPES:
        return jsonify({'result': 'fail', 'msg': 'Invalid reaction type filter'}), 400

    limit_raw = (request.args.get('limit') or '50').strip()
    try:
        limit = max(1, min(int(limit_raw), 100))
    except ValueError:
        return jsonify({'result': 'fail', 'msg': 'Invalid limit parameter'}), 400

    query = {'target_id': target_id}
    if filter_type:
        query['reaction_type'] = filter_type

    blocked_related = get_all_blocked_relation_usernames(current_username) if current_username else set()
    rows = [
        r for r in db.comment_reactions.find(query).sort([('updated_at', -1), ('_id', -1)]).limit(limit)
        if r.get('username') not in blocked_related
    ]

    usernames = list({r.get('username') for r in rows if r.get('username')})
    users_map = {}
    if usernames:
        for u in db.users.find({'username': {'$in': usernames}}, {'password': 0}):
            if not u.get('is_deactivated'):
                users_map[u['username']] = u

    users_list = []
    for r in rows:
        uname = r.get('username')
        u = users_map.get(uname)
        if not u:
            continue
        users_list.append({
            'username': uname,
            'profile_name': u.get('profile_name', uname),
            'profile_pic_real': u.get('profile_pic_real', 'profile_pics/profile_placeholder.png'),
            'reaction_type': r.get('reaction_type'),
            'updated_at': r.get('updated_at', ''),
        })

    summary = _get_single_comment_reaction_summary(target_id, current_username)
    return jsonify({
        'result': 'success',
        'target_id': target_id,
        'users': users_list,
        'total': len(users_list),
        **summary,
    }), 200


# ==========================================
# POST & PROFILE ANALYTICS SUBSYSTEM
# ==========================================

ANALYTICS_VALID_RANGES = {
    '7d': 7,
    '30d': 30,
    '90d': 90,
    'all': None,
}
ANALYTICS_RATE_LIMIT_MAX = int(os.getenv("ANALYTICS_RATE_LIMIT_MAX", "120"))
ANALYTICS_RATE_LIMIT_WINDOW = int(os.getenv("ANALYTICS_RATE_LIMIT_WINDOW", "60"))
_analytics_rate_buckets = defaultdict(deque)
_analytics_rate_lock = threading.Lock()
_BOT_UA_TOKENS = ("googlebot", "bingbot", "slurp", "duckduckbot", "baiduspider", "yandexbot", "ahrefsbot", "semrushbot")


def _check_analytics_rate_limit(username: str) -> bool:
    """Sliding-window per-user rate limiter untuk melindungi endpoint tracking analitik."""
    if app.config.get("DISABLE_ANALYTICS_RATE_LIMIT"):
        return True
    now_ts = time.monotonic()
    cutoff = now_ts - ANALYTICS_RATE_LIMIT_WINDOW
    with _analytics_rate_lock:
        bucket = _analytics_rate_buckets[username]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= ANALYTICS_RATE_LIMIT_MAX:
            return False
        bucket.append(now_ts)
    return True


def _is_automated_bot_request() -> bool:
    ua = (request.headers.get("User-Agent") or "").lower()
    return any(tok in ua for tok in _BOT_UA_TOKENS)


def _parse_analytics_range(raw_range: str):
    """Memvalidasi parameter rentang tanggal ('7d', '30d', '90d', 'all') dan menghitung cutoff UTC."""
    key = (raw_range or '30d').strip().lower()
    if key not in ANALYTICS_VALID_RANGES:
        raise ValueError("Rentang tanggal tidak valid. Pilih: 7d, 30d, 90d, atau all.")
    days = ANALYTICS_VALID_RANGES[key]
    cutoff_iso = None
    if days is not None:
        cutoff_dt = (datetime.now(timezone.utc) - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
        cutoff_iso = cutoff_dt.isoformat()
    return key, days, cutoff_iso


def _utc_day_str(dt_val=None) -> str:
    dt_obj = dt_val or datetime.now(timezone.utc)
    if dt_obj.tzinfo is None:
        dt_obj = dt_obj.replace(tzinfo=timezone.utc)
    return dt_obj.astimezone(timezone.utc).strftime("%Y-%m-%d")


def _extract_utc_day(iso_str: str):
    dt = _parse_iso_dt(iso_str)
    if not dt:
        return None
    return _utc_day_str(dt)


def _date_in_cutoff(iso_str: str, cutoff_iso: str) -> bool:
    if not cutoff_iso:
        return True
    dt = _parse_iso_dt(iso_str)
    cutoff_dt = _parse_iso_dt(cutoff_iso)
    if not dt or not cutoff_dt:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    if cutoff_dt.tzinfo is None:
        cutoff_dt = cutoff_dt.replace(tzinfo=timezone.utc)
    return dt >= cutoff_dt


def _build_date_axis(days: int = None, observed_dates=None) -> list:
    """Membangun daftar tanggal UTC harian [YYYY-MM-DD, ...] secara konsisten."""
    today = datetime.now(timezone.utc).date()
    if days is not None:
        start = today - timedelta(days=max(0, days - 1))
        return [(start + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days)]

    valid_days = sorted({d for d in (observed_dates or []) if d and len(d) == 10})
    if not valid_days:
        start = today - timedelta(days=6)
        return [(start + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)]
    try:
        start = datetime.strptime(valid_days[0], "%Y-%m-%d").date()
        span = min(max(1, (today - start).days + 1), 180)
        start = today - timedelta(days=span - 1)
        return [(start + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(span)]
    except ValueError:
        return [today.strftime("%Y-%m-%d")]


def _batch_post_analytics_metrics(post_ids: list, cutoff_iso: str = None) -> dict:
    """
    Mengumpulkan metrik interaksi & tayangan untuk sekumpulan post_id secara batch (tanpa N+1 query).
    Membedakan metrik seumur hidup ('lifetime') dan aktivitas ber-timestamp pada rentang waktu ('period').
    """
    clean_ids = [str(pid) for pid in (post_ids or []) if pid]
    metrics = {
        pid: {
            'lifetime': {
                'impressions': 0,
                'unique_viewers': 0,
                'likes': 0,
                'stars': 0,
                'thumbs': 0,
                'total_reactions': 0,
                'comments': 0,
                'reposts': 0,
                'quotes': 0,
                'bookmarks': 0,
                'poll_votes': 0,
                'total_engagement': 0,
            },
            'period': {
                'impressions': 0,
                'unique_viewers': 0,
                'likes': 0,
                'stars': 0,
                'thumbs': 0,
                'total_reactions': 0,
                'comments': 0,
                'reposts': 0,
                'quotes': 0,
                'bookmarks': 0,
                'poll_votes': 0,
                'total_engagement': 0,
                'legacy_untimestamped_reactions': 0,
            },
        }
        for pid in clean_ids
    }
    if not clean_ids:
        return metrics

    unique_viewers_life = defaultdict(set)
    unique_viewers_period = defaultdict(set)

    # 1. Post Impressions
    if hasattr(db, 'post_impressions'):
        for imp in db.post_impressions.find({'post_id': {'$in': clean_ids}}):
            pid = str(imp.get('post_id', ''))
            if pid not in metrics:
                continue
            metrics[pid]['lifetime']['impressions'] += 1
            if imp.get('viewer_key'):
                unique_viewers_life[pid].add(imp['viewer_key'])
            if _date_in_cutoff(imp.get('created_at', ''), cutoff_iso):
                metrics[pid]['period']['impressions'] += 1
                if imp.get('viewer_key'):
                    unique_viewers_period[pid].add(imp['viewer_key'])

    # 2. Reactions (likes / stars / thumbs) — bedakan yang bertimestamp & historis tanpa created_at
    for coll_name, field_key in (('likes', 'likes'), ('stars', 'stars'), ('thumbs', 'thumbs')):
        coll = getattr(db, coll_name, None)
        if coll is None:
            continue
        for r in coll.find({'post_id': {'$in': clean_ids}}):
            pid = str(r.get('post_id', ''))
            if pid not in metrics:
                continue
            metrics[pid]['lifetime'][field_key] += 1
            created = r.get('created_at')
            if cutoff_iso is None:
                metrics[pid]['period'][field_key] += 1
            elif created:
                if _date_in_cutoff(created, cutoff_iso):
                    metrics[pid]['period'][field_key] += 1
            else:
                metrics[pid]['period']['legacy_untimestamped_reactions'] += 1

    # 3. Comments (termasuk reply pada post terkait)
    for c in db.comments.find({'post_id': {'$in': clean_ids}}):
        pid = str(c.get('post_id', ''))
        if pid not in metrics:
            continue
        metrics[pid]['lifetime']['comments'] += 1
        if _date_in_cutoff(c.get('created_at', ''), cutoff_iso):
            metrics[pid]['period']['comments'] += 1

    # 4. Reposts & Quotes terhadap post_ids
    for sp in db.posts.find({'original_post_id': {'$in': clean_ids}}):
        opid = str(sp.get('original_post_id', ''))
        if opid not in metrics:
            continue
        ptype = sp.get('post_type')
        if ptype == 'repost':
            metrics[opid]['lifetime']['reposts'] += 1
            if _date_in_cutoff(sp.get('date', ''), cutoff_iso):
                metrics[opid]['period']['reposts'] += 1
        elif ptype == 'quote':
            metrics[opid]['lifetime']['quotes'] += 1
            if _date_in_cutoff(sp.get('date', ''), cutoff_iso):
                metrics[opid]['period']['quotes'] += 1

    # 5. Bookmarks
    for bm in db.bookmarks.find({'post_id': {'$in': clean_ids}}):
        pid = str(bm.get('post_id', ''))
        if pid not in metrics:
            continue
        metrics[pid]['lifetime']['bookmarks'] += 1
        if _date_in_cutoff(bm.get('created_at', ''), cutoff_iso):
            metrics[pid]['period']['bookmarks'] += 1

    # 6. Poll Votes (tidak dihitung sebagai reaksi/like)
    if hasattr(db, 'poll_votes'):
        for pv in db.poll_votes.find({'poll_post_id': {'$in': clean_ids}}):
            pid = str(pv.get('poll_post_id', ''))
            if pid not in metrics:
                continue
            metrics[pid]['lifetime']['poll_votes'] += 1
            if _date_in_cutoff(pv.get('created_at', ''), cutoff_iso):
                metrics[pid]['period']['poll_votes'] += 1

    # Hitung agregasi total_reactions, total_engagement, unique_viewers & engagement_rate
    for pid, data in metrics.items():
        data['lifetime']['unique_viewers'] = len(unique_viewers_life[pid])
        data['period']['unique_viewers'] = len(unique_viewers_period[pid])

        for scope in ('lifetime', 'period'):
            sc = data[scope]
            sc['total_reactions'] = sc['likes'] + sc['stars'] + sc['thumbs']
            sc['total_engagement'] = sc['total_reactions'] + sc['comments'] + sc['reposts'] + sc['quotes'] + sc['bookmarks']
            impr = sc['impressions']
            if impr > 0:
                sc['engagement_rate'] = round((sc['total_engagement'] / impr) * 100.0, 2)
                sc['engagement_rate_available'] = True
            else:
                sc['engagement_rate'] = None
                sc['engagement_rate_available'] = False

    return metrics


def _upsert_daily_analytics_snapshot(username: str):
    """
    Menyimpan atau memperbarui snapshot analitik harian hari ini (UTC) secara idempotent.
    Aman dijalankan pada multi-worker Gunicorn tanpa scheduler in-memory yang rapuh.
    """
    if not username or not hasattr(db, 'daily_analytics'):
        return None
    today_utc = _utc_day_str()
    today_start = f"{today_utc}T00:00:00"

    followers_cnt = db.follows.count_documents({'following': username})
    following_cnt = db.follows.count_documents({'follower': username})

    user_posts = list(db.posts.find({'$and': [{'username': username, 'post_type': {'$ne': 'repost'}}, PUBLISHED_POST_FILTER]}, {'_id': 1, 'date': 1}))
    post_ids = [str(p['_id']) for p in user_posts]
    posts_today = sum(1 for p in user_posts if _extract_utc_day(p.get('date', '')) == today_utc)

    impr_today = 0
    if post_ids and hasattr(db, 'post_impressions'):
        impr_today = db.post_impressions.count_documents({
            'post_author': username,
            'dedup_bucket': today_utc,
        })

    visits_today = 0
    if hasattr(db, 'profile_visits'):
        visits_today = db.profile_visits.count_documents({
            'profile_user_id': username,
            'dedup_bucket': today_utc,
        })

    # Hitung engagement ber-timestamp hari ini
    eng_today = 0
    if post_ids:
        batch = _batch_post_analytics_metrics(post_ids, cutoff_iso=today_start)
        eng_today = sum(v['period']['total_engagement'] for v in batch.values())

    now_iso = datetime.now(timezone.utc).isoformat()
    db.daily_analytics.update_one(
        {'user_id': username, 'date': today_utc},
        {'$set': {
            'followers_count': int(followers_cnt),
            'following_count': int(following_cnt),
            'posts_count': int(posts_today),
            'impressions_count': int(impr_today),
            'engagement_count': int(eng_today),
            'profile_visits_count': int(visits_today),
            'updated_at': now_iso,
        }},
        upsert=True,
    )
    return today_utc


@app.route('/analytics', methods=['GET'])
def profile_analytics_page():
    """Halaman Dashboard Profile Analytics untuk pengguna terautentikasi."""
    payload = get_current_user_from_token()
    if not payload:
        return redirect(url_for('login'))

    current_username = payload.get('id')
    user_info = db.users.find_one({'username': current_username}, {'_id': False})
    if not user_info:
        return redirect(url_for('login'))

    _upsert_daily_analytics_snapshot(current_username)
    return render_template('analytics.html', user_info=user_info, current_user=user_info)


@app.route('/analytics/posts/<post_id>', methods=['GET'])
def post_analytics_page(post_id):
    """Halaman detail analitik untuk satu postingan milik pengguna aktif."""
    payload = get_current_user_from_token()
    if not payload:
        return redirect(url_for('login'))

    current_username = payload.get('id')
    user_info = db.users.find_one({'username': current_username}, {'_id': False})
    if not user_info:
        return redirect(url_for('login'))

    if not post_id or not ObjectId.is_valid(post_id):
        return render_template('404.html', username=post_id, current_user=user_info), 404

    post_doc = db.posts.find_one({'_id': ObjectId(post_id)})
    if not post_doc:
        return render_template('404.html', username=post_id, current_user=user_info), 404

    if post_doc.get('username') != current_username:
        return jsonify({'result': 'fail', 'msg': 'Anda tidak memiliki izin melihat analitik postingan pengguna lain.'}), 403

    if not is_post_published(post_doc):
        return render_template('404.html', username=post_id, current_user=user_info), 404

    return render_template(
        'post_analytics.html',
        user_info=user_info,
        current_user=user_info,
        post_id=post_id,
    )


@app.route('/api/analytics/impressions', methods=['POST'])
def track_post_impressions_api():
    """
    Mencatat tayangan (impressions) postingan dari viewport pengguna terautentikasi.
    - Deduplikasi 1 tayangan per post per viewer per hari UTC (24 jam).
    - Mengecualikan tayangan oleh pemilik postingan sendiri.
    - Menghormati batasan akses komunitas privat, akun privat, dan blokir.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    if _is_automated_bot_request():
        return jsonify({'result': 'success', 'recorded': 0, 'deduplicated': 0, 'skipped': 0}), 200

    viewer = payload.get('id')
    if not _check_analytics_rate_limit(viewer):
        return jsonify({'result': 'fail', 'msg': 'Terlalu banyak permintaan tracking.'}), 429

    json_body = request.get_json(silent=True) if request.is_json else None
    if json_body is not None:
        raw_ids = json_body.get('post_ids')
        if raw_ids is None and json_body.get('post_id'):
            raw_ids = [json_body.get('post_id')]
    else:
        raw_single = request.form.get('post_id')
        raw_ids = [raw_single] if raw_single else request.form.getlist('post_ids')

    if not isinstance(raw_ids, list) or len(raw_ids) == 0:
        return jsonify({'result': 'fail', 'msg': 'Daftar post_ids wajib diisi.'}), 400
    if len(raw_ids) > 50:
        return jsonify({'result': 'fail', 'msg': 'Maksimal 50 post_ids per permintaan tracking.'}), 400

    valid_oids = []
    seen_str = set()
    for item in raw_ids:
        pid_str = str(item or '').strip()
        if pid_str and pid_str not in seen_str and ObjectId.is_valid(pid_str):
            seen_str.add(pid_str)
            valid_oids.append(ObjectId(pid_str))

    if not valid_oids:
        return jsonify({'result': 'fail', 'msg': 'Tidak ada post_id valid untuk dicatat.'}), 400

    posts_map = {str(p['_id']): p for p in db.posts.find({'_id': {'$in': valid_oids}})}
    today_utc = _utc_day_str()
    now_iso = datetime.now(timezone.utc).isoformat()
    viewer_key = f"u:{viewer}"

    recorded = 0
    deduplicated = 0
    skipped = 0
    touched_authors = set()

    for oid in valid_oids:
        pid = str(oid)
        post_doc = posts_map.get(pid)
        if not post_doc:
            skipped += 1
            continue

        author = post_doc.get('username')
        if not author or author == viewer:
            skipped += 1
            continue

        if has_block_relation(viewer, author) or not _user_can_access_post(post_doc, viewer):
            skipped += 1
            continue

        dedup_key = f"{pid}::{viewer_key}::{today_utc}"
        if db.post_impressions.find_one({'dedup_key': dedup_key}):
            deduplicated += 1
            continue

        doc = {
            'post_id': pid,
            'post_author': author,
            'viewer_key': viewer_key,
            'dedup_bucket': today_utc,
            'dedup_key': dedup_key,
            'created_at': now_iso,
        }
        try:
            db.post_impressions.insert_one(doc)
            recorded += 1
            touched_authors.add(author)
        except DuplicateKeyError:
            deduplicated += 1

    for author in touched_authors:
        _upsert_daily_analytics_snapshot(author)

    return jsonify({
        'result': 'success',
        'recorded': recorded,
        'deduplicated': deduplicated,
        'skipped': skipped,
    }), 200


@app.route('/api/analytics/profile-visits', methods=['POST'])
def track_profile_visit_api():
    """
    Mencatat kunjungan ke halaman profil pengguna lain.
    - Mengecualikan kunjungan pemilik profil sendiri.
    - Deduplikasi 1 kunjungan per visitor per profil per hari UTC (24 jam).
    - Menegakkan blokir & aturan visibilitas akun privat.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    if _is_automated_bot_request():
        return jsonify({'result': 'success', 'recorded': False, 'reason': 'bot_ignored'}), 200

    visitor = payload.get('id')
    if not _check_analytics_rate_limit(visitor):
        return jsonify({'result': 'fail', 'msg': 'Terlalu banyak permintaan tracking.'}), 429

    json_body = request.get_json(silent=True) if request.is_json else None
    raw_target = (
        (json_body.get('username') or json_body.get('profile_username'))
        if json_body is not None else
        (request.form.get('username') or request.form.get('profile_username'))
    )
    target_username = str(raw_target or '').strip().lstrip('@')
    if not target_username:
        return jsonify({'result': 'fail', 'msg': 'Username profil wajib diisi.'}), 400

    target_user = db.users.find_one({'username': target_username}, {'username': 1, 'is_private': 1, 'is_deactivated': 1})
    if not target_user:
        return jsonify({'result': 'fail', 'msg': 'Profil pengguna tidak ditemukan.'}), 404

    if target_username == visitor:
        return jsonify({'result': 'success', 'recorded': False, 'deduplicated': False, 'reason': 'self_visit'}), 200

    if has_block_relation(visitor, target_username) or not can_view_user_content(visitor, target_username):
        return jsonify({'result': 'fail', 'msg': 'Anda tidak memiliki akses ke profil ini.'}), 403

    today_utc = _utc_day_str()
    now_iso = datetime.now(timezone.utc).isoformat()
    visitor_key = f"u:{visitor}"
    dedup_key = f"{target_username}::{visitor_key}::{today_utc}"

    if db.profile_visits.find_one({'dedup_key': dedup_key}):
        return jsonify({'result': 'success', 'recorded': False, 'deduplicated': True}), 200

    doc = {
        'profile_user_id': target_username,
        'visitor_key': visitor_key,
        'dedup_bucket': today_utc,
        'dedup_key': dedup_key,
        'created_at': now_iso,
    }
    try:
        db.profile_visits.insert_one(doc)
        _upsert_daily_analytics_snapshot(target_username)
        return jsonify({'result': 'success', 'recorded': True, 'deduplicated': False}), 201
    except DuplicateKeyError:
        return jsonify({'result': 'success', 'recorded': False, 'deduplicated': True}), 200


@app.route('/api/analytics/posts/<post_id>', methods=['GET'])
def get_post_analytics_api(post_id):
    """
    Mengembalikan analitik privat lengkap untuk satu postingan milik pengguna aktif:
    overview seumur hidup vs rentang terpilih, breakdown interaksi, engagement rate,
    serta tren performa harian dari data aktual (tanpa data palsu).
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not post_id or not ObjectId.is_valid(post_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    post_doc = db.posts.find_one({'_id': ObjectId(post_id)})
    if not post_doc:
        return jsonify({'result': 'fail', 'msg': 'Post not found'}), 404

    if post_doc.get('username') != current_username:
        return jsonify({'result': 'fail', 'msg': 'You do not have permission to view analytics for this post'}), 403

    if not is_post_published(post_doc):
        return jsonify({'result': 'fail', 'msg': 'Postingan terjadwal belum dipublikasikan sehingga belum memiliki data analitik.'}), 400

    try:
        range_key, days, cutoff_iso = _parse_analytics_range(request.args.get('range', '30d'))
    except ValueError as err:
        return jsonify({'result': 'fail', 'msg': str(err)}), 400

    pid = str(post_doc['_id'])
    metrics_map = _batch_post_analytics_metrics([pid], cutoff_iso=cutoff_iso)
    m = metrics_map[pid]

    # Bangun deret performa harian dari event aktual bertimestamp
    daily_buckets = defaultdict(lambda: {'impressions': 0, 'engagement': 0, 'comments': 0, 'reposts': 0, 'quotes': 0, 'bookmarks': 0, 'reactions': 0, 'poll_votes': 0})
    observed_days = []
    pub_day = _extract_utc_day(post_doc.get('date', ''))
    if pub_day:
        observed_days.append(pub_day)

    if hasattr(db, 'post_impressions'):
        for imp in db.post_impressions.find({'post_id': pid}):
            if _date_in_cutoff(imp.get('created_at', ''), cutoff_iso):
                d = _extract_utc_day(imp.get('created_at', ''))
                if d:
                    observed_days.append(d)
                    daily_buckets[d]['impressions'] += 1

    for c in db.comments.find({'post_id': pid}):
        if _date_in_cutoff(c.get('created_at', ''), cutoff_iso):
            d = _extract_utc_day(c.get('created_at', ''))
            if d:
                observed_days.append(d)
                daily_buckets[d]['comments'] += 1
                daily_buckets[d]['engagement'] += 1

    for sp in db.posts.find({'original_post_id': pid}):
        if _date_in_cutoff(sp.get('date', ''), cutoff_iso):
            d = _extract_utc_day(sp.get('date', ''))
            if d:
                observed_days.append(d)
                if sp.get('post_type') == 'repost':
                    daily_buckets[d]['reposts'] += 1
                    daily_buckets[d]['engagement'] += 1
                elif sp.get('post_type') == 'quote':
                    daily_buckets[d]['quotes'] += 1
                    daily_buckets[d]['engagement'] += 1

    for bm in db.bookmarks.find({'post_id': pid}):
        if _date_in_cutoff(bm.get('created_at', ''), cutoff_iso):
            d = _extract_utc_day(bm.get('created_at', ''))
            if d:
                observed_days.append(d)
                daily_buckets[d]['bookmarks'] += 1
                daily_buckets[d]['engagement'] += 1

    for coll_name in ('likes', 'stars', 'thumbs'):
        coll = getattr(db, coll_name, None)
        if coll is None:
            continue
        for r in coll.find({'post_id': pid}):
            created = r.get('created_at')
            if created and _date_in_cutoff(created, cutoff_iso):
                d = _extract_utc_day(created)
                if d:
                    observed_days.append(d)
                    daily_buckets[d]['reactions'] += 1
                    daily_buckets[d]['engagement'] += 1

    if hasattr(db, 'poll_votes') and post_doc.get('post_type') == 'poll':
        for pv in db.poll_votes.find({'poll_post_id': pid}):
            created = pv.get('created_at')
            if created and _date_in_cutoff(created, cutoff_iso):
                d = _extract_utc_day(created)
                if d:
                    observed_days.append(d)
                    daily_buckets[d]['poll_votes'] += 1

    axis = _build_date_axis(days=days, observed_dates=observed_days)
    performance_series = [{'date': d, **daily_buckets[d]} for d in axis]

    poll_analytics_payload = None
    if post_doc.get('post_type') == 'poll' and isinstance(post_doc.get('poll'), dict):
        counts_map = batch_aggregate_poll_votes([pid]).get(pid, {})
        enriched_poll = _build_enriched_poll_payload(
            post_doc,
            counts_map,
            my_vote_option_id=None,
            current_username=current_username,
            sync_closure=True,
        )
        life_impr = m['lifetime']['impressions']
        total_votes = enriched_poll['total_votes']
        participation_rate = round((total_votes / life_impr) * 100.0, 2) if life_impr > 0 else None
        poll_analytics_payload = {
            'question': enriched_poll['question'],
            'status': enriched_poll['status'],
            'is_closed': enriched_poll['is_closed'],
            'created_at': enriched_poll['created_at'],
            'ends_at': enriched_poll['ends_at'],
            'remaining_seconds': enriched_poll['remaining_seconds'],
            'total_votes': total_votes,
            'period_votes': m['period']['poll_votes'],
            'unique_voters': total_votes,
            'participation_rate': participation_rate,
            'participation_rate_available': life_impr > 0,
            'options': enriched_poll['options'],
        }

    return jsonify({
        'result': 'success',
        'range': range_key,
        'post': {
            '_id': pid,
            'comment': post_doc.get('comment', ''),
            'date': post_doc.get('date', ''),
            'post_type': post_doc.get('post_type', 'original'),
            'images': post_doc.get('images') if isinstance(post_doc.get('images'), list) else [],
            'community_slug': post_doc.get('community_slug'),
            'community_name': post_doc.get('community_name'),
        },
        'lifetime': m['lifetime'],
        'period': m['period'],
        'poll_analytics': poll_analytics_payload,
        'engagement_formula': '(Total Reactions [Likes + Stars + Thumbs] + Comments + Reposts + Quotes + Bookmarks) / Impressions * 100%',
        'performance_series': performance_series,
        'tracking_notes': {
            'impressions_dedup_window': '24h_utc_per_authenticated_viewer',
            'legacy_untimestamped_reactions': m['period']['legacy_untimestamped_reactions'],
            'no_fabricated_history': True,
        },
    }), 200


@app.route('/api/analytics/profile', methods=['GET'])
def get_profile_analytics_api():
    """Mengembalikan ringkasan Profile Analytics (overview lifetime & aktivitas rentang terpilih)."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    try:
        range_key, _days, cutoff_iso = _parse_analytics_range(request.args.get('range', '30d'))
    except ValueError as err:
        return jsonify({'result': 'fail', 'msg': str(err)}), 400

    _upsert_daily_analytics_snapshot(current_username)

    total_followers = db.follows.count_documents({'following': current_username})
    total_following = db.follows.count_documents({'follower': current_username})

    user_posts = list(db.posts.find({'$and': [{'username': current_username, 'post_type': {'$ne': 'repost'}}, PUBLISHED_POST_FILTER]}, {'_id': 1, 'date': 1}))
    post_ids = [str(p['_id']) for p in user_posts]
    posts_in_period = sum(1 for p in user_posts if _date_in_cutoff(p.get('date', ''), cutoff_iso))

    # Followers baru pada periode (berdasarkan db.follows.created_at)
    new_followers_period = 0
    for f in db.follows.find({'following': current_username}):
        if cutoff_iso is None or _date_in_cutoff(f.get('created_at', ''), cutoff_iso):
            new_followers_period += 1

    # Profile visits (lifetime & period)
    visits_lifetime = 0
    visits_period = 0
    if hasattr(db, 'profile_visits'):
        for v in db.profile_visits.find({'profile_user_id': current_username}):
            visits_lifetime += 1
            if _date_in_cutoff(v.get('created_at', ''), cutoff_iso):
                visits_period += 1

    batch = _batch_post_analytics_metrics(post_ids, cutoff_iso=cutoff_iso)

    def _agg_scope(scope_name: str) -> dict:
        keys = ('impressions', 'likes', 'stars', 'thumbs', 'total_reactions', 'comments', 'reposts', 'quotes', 'bookmarks', 'poll_votes', 'total_engagement')
        out = {k: sum(item[scope_name][k] for item in batch.values()) for k in keys}
        impr = out['impressions']
        out['engagement_rate'] = round((out['total_engagement'] / impr) * 100.0, 2) if impr > 0 else None
        out['engagement_rate_available'] = impr > 0
        if scope_name == 'period':
            out['legacy_untimestamped_reactions'] = sum(item['period']['legacy_untimestamped_reactions'] for item in batch.values())
        return out

    lifetime_agg = _agg_scope('lifetime')
    period_agg = _agg_scope('period')

    return jsonify({
        'result': 'success',
        'range': range_key,
        'overview_lifetime': {
            'total_followers': int(total_followers),
            'total_following': int(total_following),
            'total_posts': len(user_posts),
            'total_profile_visits': visits_lifetime,
            'total_impressions': lifetime_agg['impressions'],
            'total_likes_received': lifetime_agg['likes'],
            'total_stars_received': lifetime_agg['stars'],
            'total_thumbs_received': lifetime_agg['thumbs'],
            'total_reactions_received': lifetime_agg['total_reactions'],
            'total_comments_received': lifetime_agg['comments'],
            'total_reposts_received': lifetime_agg['reposts'],
            'total_quotes_received': lifetime_agg['quotes'],
            'total_bookmarks_received': lifetime_agg['bookmarks'],
            'total_poll_votes_received': lifetime_agg['poll_votes'],
            'total_engagement': lifetime_agg['total_engagement'],
            'engagement_rate': lifetime_agg['engagement_rate'],
            'engagement_rate_available': lifetime_agg['engagement_rate_available'],
        },
        'period_summary': {
            'new_followers': new_followers_period,
            'posts_published': posts_in_period,
            'profile_visits': visits_period,
            'impressions': period_agg['impressions'],
            'likes_received': period_agg['likes'],
            'stars_received': period_agg['stars'],
            'thumbs_received': period_agg['thumbs'],
            'reactions_received': period_agg['total_reactions'],
            'comments_received': period_agg['comments'],
            'reposts_received': period_agg['reposts'],
            'quotes_received': period_agg['quotes'],
            'bookmarks_received': period_agg['bookmarks'],
            'poll_votes_received': period_agg['poll_votes'],
            'total_engagement': period_agg['total_engagement'],
            'engagement_rate': period_agg['engagement_rate'],
            'engagement_rate_available': period_agg['engagement_rate_available'],
        },
        'engagement_formula': '(Total Reactions [Likes + Stars + Thumbs] + Comments + Reposts + Quotes + Bookmarks) / Impressions * 100%',
        'tracking_notes': {
            'legacy_untimestamped_reactions': period_agg['legacy_untimestamped_reactions'],
            'follower_history_note': 'Jumlah follower historis hanya direkam mulai hari snapshot harian dibuat; pengikut baru pada rentang dihitung dari relasi follow aktif.',
            'no_fabricated_history': True,
        },
    }), 200


@app.route('/api/analytics/profile/growth', methods=['GET'])
def get_profile_growth_api():
    """Mengembalikan deret tren pertumbuhan akun harian tanpa mengarang histori sebelum snapshot."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    try:
        range_key, days, cutoff_iso = _parse_analytics_range(request.args.get('range', '30d'))
    except ValueError as err:
        return jsonify({'result': 'fail', 'msg': str(err)}), 400

    _upsert_daily_analytics_snapshot(current_username)

    user_posts = list(db.posts.find({'$and': [{'username': current_username, 'post_type': {'$ne': 'repost'}}, PUBLISHED_POST_FILTER]}, {'_id': 1, 'date': 1}))
    post_ids = [str(p['_id']) for p in user_posts]

    buckets = defaultdict(lambda: {
        'posts_published': 0,
        'impressions': 0,
        'engagement': 0,
        'profile_visits': 0,
        'new_followers': 0,
        'followers_snapshot': None,
    })
    observed = []

    for p in user_posts:
        if _date_in_cutoff(p.get('date', ''), cutoff_iso):
            d = _extract_utc_day(p.get('date', ''))
            if d:
                observed.append(d)
                buckets[d]['posts_published'] += 1

    for f in db.follows.find({'following': current_username}):
        created = f.get('created_at')
        if created and _date_in_cutoff(created, cutoff_iso):
            d = _extract_utc_day(created)
            if d:
                observed.append(d)
                buckets[d]['new_followers'] += 1

    if hasattr(db, 'profile_visits'):
        for v in db.profile_visits.find({'profile_user_id': current_username}):
            if _date_in_cutoff(v.get('created_at', ''), cutoff_iso):
                d = _extract_utc_day(v.get('created_at', ''))
                if d:
                    observed.append(d)
                    buckets[d]['profile_visits'] += 1

    if post_ids:
        if hasattr(db, 'post_impressions'):
            for imp in db.post_impressions.find({'post_id': {'$in': post_ids}}):
                if _date_in_cutoff(imp.get('created_at', ''), cutoff_iso):
                    d = _extract_utc_day(imp.get('created_at', ''))
                    if d:
                        observed.append(d)
                        buckets[d]['impressions'] += 1
        for c in db.comments.find({'post_id': {'$in': post_ids}}):
            if _date_in_cutoff(c.get('created_at', ''), cutoff_iso):
                d = _extract_utc_day(c.get('created_at', ''))
                if d:
                    observed.append(d)
                    buckets[d]['engagement'] += 1
        for sp in db.posts.find({'original_post_id': {'$in': post_ids}}):
            if _date_in_cutoff(sp.get('date', ''), cutoff_iso) and sp.get('post_type') in ('repost', 'quote'):
                d = _extract_utc_day(sp.get('date', ''))
                if d:
                    observed.append(d)
                    buckets[d]['engagement'] += 1
        for bm in db.bookmarks.find({'post_id': {'$in': post_ids}}):
            if _date_in_cutoff(bm.get('created_at', ''), cutoff_iso):
                d = _extract_utc_day(bm.get('created_at', ''))
                if d:
                    observed.append(d)
                    buckets[d]['engagement'] += 1
        for coll_name in ('likes', 'stars', 'thumbs'):
            coll = getattr(db, coll_name, None)
            if coll is None:
                continue
            for r in coll.find({'post_id': {'$in': post_ids}}):
                created = r.get('created_at')
                if created and _date_in_cutoff(created, cutoff_iso):
                    d = _extract_utc_day(created)
                    if d:
                        observed.append(d)
                        buckets[d]['engagement'] += 1

    if hasattr(db, 'daily_analytics'):
        for snap in db.daily_analytics.find({'user_id': current_username}):
            sdate = snap.get('date')
            if sdate:
                observed.append(sdate)
                buckets[sdate]['followers_snapshot'] = snap.get('followers_count')

    axis = _build_date_axis(days=days, observed_dates=observed)
    series = [{'date': d, **buckets[d]} for d in axis]

    return jsonify({
        'result': 'success',
        'range': range_key,
        'series': series,
    }), 200


@app.route('/api/analytics/profile/top-posts', methods=['GET'])
def get_profile_top_posts_api():
    """Mengembalikan daftar postingan terbaik milik user terurut berdasarkan metrik tertentu dan ber-pagination."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    try:
        range_key, _days, cutoff_iso = _parse_analytics_range(request.args.get('range', '30d'))
    except ValueError as err:
        return jsonify({'result': 'fail', 'msg': str(err)}), 400

    sort_by = (request.args.get('sort') or 'engagement').strip().lower()
    if sort_by not in ('engagement', 'impressions', 'likes', 'comments'):
        sort_by = 'engagement'

    try:
        page = max(1, int(request.args.get('page', '1')))
        limit = max(1, min(int(request.args.get('limit', '10')), 20))
    except ValueError:
        return jsonify({'result': 'fail', 'msg': 'Invalid pagination parameters'}), 400

    user_posts = list(db.posts.find({'$and': [{'username': current_username, 'post_type': {'$ne': 'repost'}}, PUBLISHED_POST_FILTER]}))
    if cutoff_iso:
        # Filter postingan dalam rentang atau aktivitas pada rentang; jika range='all' tampilkan semua
        pass
    post_ids = [str(p['_id']) for p in user_posts]
    metrics_map = _batch_post_analytics_metrics(post_ids, cutoff_iso=cutoff_iso)

    enriched = []
    scope = 'lifetime' if range_key == 'all' else 'period'
    for p in user_posts:
        pid = str(p['_id'])
        m = metrics_map[pid][scope]
        life = metrics_map[pid]['lifetime']
        enriched.append({
            '_id': pid,
            'comment': p.get('comment', ''),
            'post_type': p.get('post_type', 'original'),
            'date': p.get('date', ''),
            'images_count': len(p.get('images') or []),
            'impressions': m['impressions'],
            'likes': m['likes'],
            'comments': m['comments'],
            'reposts': m['reposts'],
            'quotes': m['quotes'],
            'bookmarks': m['bookmarks'],
            'poll_votes': m['poll_votes'],
            'total_reactions': m['total_reactions'],
            'total_engagement': m['total_engagement'],
            'engagement_rate': m['engagement_rate'],
            'engagement_rate_available': m['engagement_rate_available'],
            'lifetime_impressions': life['impressions'],
            'lifetime_engagement': life['total_engagement'],
        })

    sort_field_map = {
        'impressions': 'impressions',
        'engagement': 'total_engagement',
        'likes': 'likes',
        'comments': 'comments',
    }
    sf = sort_field_map[sort_by]
    enriched.sort(key=lambda x: (x[sf], x['total_engagement'], x['date']), reverse=True)

    total_posts = len(enriched)
    start = (page - 1) * limit
    end = start + limit
    sliced = enriched[start:end]

    return jsonify({
        'result': 'success',
        'range': range_key,
        'sort': sort_by,
        'page': page,
        'limit': limit,
        'total_posts': total_posts,
        'has_more': end < total_posts,
        'posts': sliced,
    }), 200


# ==========================================
# SCHEDULED POSTS & CONTENT CALENDAR SUBSYSTEM
# ==========================================


def _get_effective_timezone_args(user_doc: dict = None):
    req_tz = (
        request.args.get('tz')
        or request.args.get('timezone')
        or (request.form.get('timezone') if request.form else None)
        or (request.form.get('tz') if request.form else None)
    )
    req_offset = (
        request.args.get('tz_offset')
        or request.args.get('tz_offset_minutes')
        or (request.form.get('tz_offset') if request.form else None)
        or (request.form.get('tz_offset_minutes') if request.form else None)
    )
    if request.is_json:
        jb = request.get_json(silent=True) or {}
        req_tz = req_tz or jb.get('timezone') or jb.get('tz')
        req_offset = req_offset if req_offset is not None else (jb.get('tz_offset') if 'tz_offset' in jb else jb.get('tz_offset_minutes'))
    if not req_tz and user_doc:
        req_tz = user_doc.get('timezone')
    return req_tz, req_offset


def _serialize_scheduled_post(doc: dict, tz_name: str = None, tz_offset_minutes=None) -> dict:
    pub_status = doc.get('publication_status') or 'published'
    sched_utc = doc.get('scheduled_at') or ''
    pub_utc = doc.get('published_at') or (doc.get('date') if pub_status == 'published' else None)
    effective_utc = pub_utc if pub_status == 'published' else (sched_utc or doc.get('created_at') or doc.get('date') or '')

    eff_tz = tz_name or doc.get('scheduled_timezone') or 'UTC'
    sched_local = _sw_format_in_timezone(sched_utc, tz_name=eff_tz, tz_offset_minutes=tz_offset_minutes) if sched_utc else None
    effective_local = _sw_format_in_timezone(effective_utc, tz_name=eff_tz, tz_offset_minutes=tz_offset_minutes)

    return {
        '_id': str(doc['_id']),
        'username': doc.get('username'),
        'profile_name': doc.get('profile_name', ''),
        'profile_pic_real': doc.get('profile_pic_real', 'profile_pics/profile_placeholder.png'),
        'comment': doc.get('comment', ''),
        'hashtags': doc.get('hashtags') if isinstance(doc.get('hashtags'), list) else [],
        'images': doc.get('images') if isinstance(doc.get('images'), list) else [],
        'privacy': doc.get('privacy', 'public'),
        'post_type': doc.get('post_type', 'original'),
        'poll': doc.get('poll') if doc.get('post_type') == 'poll' else None,
        'community_id': doc.get('community_id'),
        'community_name': doc.get('community_name'),
        'community_slug': doc.get('community_slug'),
        'publication_status': pub_status,
        'scheduled_at': sched_utc,
        'published_at': pub_utc,
        'date': doc.get('date', ''),
        'created_at': doc.get('created_at', doc.get('date', '')),
        'updated_at': doc.get('updated_at', doc.get('date', '')),
        'failed_at': doc.get('failed_at'),
        'cancelled_at': doc.get('cancelled_at'),
        'last_error': doc.get('last_error'),
        'publish_attempts': int(doc.get('publish_attempts') or 0),
        'scheduled_timezone': doc.get('scheduled_timezone') or eff_tz,
        'scheduled_local': sched_local,
        'effective_local': effective_local,
        'local_date': effective_local.get('local_date', ''),
        'local_time': effective_local.get('local_time', ''),
        'source_draft_id': doc.get('source_draft_id'),
    }


def _get_owned_scheduled_post_or_error(post_id: str, username: str):
    if not post_id or not ObjectId.is_valid(post_id):
        return None, (jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400)
    post_doc = db.posts.find_one({'_id': ObjectId(post_id)})
    if not post_doc:
        return None, (jsonify({'result': 'fail', 'msg': 'Postingan terjadwal tidak ditemukan.'}), 404)
    if post_doc.get('username') != username:
        return None, (jsonify({'result': 'fail', 'msg': 'Anda tidak memiliki izin mengakses postingan terjadwal ini.'}), 403)
    return post_doc, None


def _resolve_target_community_checked(comm_id_raw: str, comm_slug_raw: str, username: str):
    cid_str = (comm_id_raw or '').strip()
    slug_str = (comm_slug_raw or '').strip().lower()
    if not cid_str and not slug_str:
        return None, None
    if not hasattr(db, 'communities'):
        return None, (jsonify({'result': 'fail', 'msg': 'Community module unavailable'}), 500)
    if cid_str:
        if not ObjectId.is_valid(cid_str):
            return None, (jsonify({'result': 'fail', 'msg': 'Invalid community ID format'}), 400)
        comm = db.communities.find_one({'_id': ObjectId(cid_str)})
    else:
        comm = db.communities.find_one({'slug': slug_str})
    if not comm:
        return None, (jsonify({'result': 'fail', 'msg': 'Komunitas tidak ditemukan.'}), 404)
    access_err = _check_community_posting_access(comm, username)
    if access_err:
        return None, access_err
    return comm, None


def _parse_keep_images_param(json_body, existing_images: list):
    base_images = list(existing_images) if isinstance(existing_images, list) else []
    has_keep = (json_body is not None and 'keep_images' in json_body) or ('keep_images' in request.form)
    if not has_keep:
        return list(base_images), []

    if json_body is not None:
        raw_keep = json_body.get('keep_images') or []
        keep_set = {str(x).strip() for x in (raw_keep if isinstance(raw_keep, list) else []) if str(x).strip()}
    else:
        keep_list = request.form.getlist('keep_images')
        if len(keep_list) == 1 and keep_list[0].strip().startswith('['):
            try:
                parsed = json.loads(keep_list[0])
                keep_set = {str(x).strip() for x in (parsed if isinstance(parsed, list) else []) if str(x).strip()}
            except Exception:
                raise ValueError('Format keep_images tidak valid.')
        else:
            keep_set = {str(x).strip() for x in keep_list if str(x).strip()}

    kept = [img for img in base_images if img.get('filename') in keep_set]
    removed = [img.get('filename') for img in base_images if img.get('filename') and img.get('filename') not in keep_set]
    return kept, removed


@app.route('/scheduled-posts', methods=['GET'])
def scheduled_posts_page():
    """Halaman manajemen Scheduled Posts privat milik pengguna terautentikasi."""
    payload = get_current_user_from_token()
    if not payload:
        return redirect(url_for('login'))

    current_username = payload.get('id')
    user_info = db.users.find_one({'username': current_username}, {'_id': False})
    if not user_info:
        return redirect(url_for('login'))

    scheduled_count = db.posts.count_documents({'username': current_username, 'publication_status': 'scheduled'})
    return render_template(
        'scheduled_posts.html',
        user_info=user_info,
        current_user=user_info,
        scheduled_count=scheduled_count,
        user_timezone=user_info.get('timezone') or 'UTC',
    )


@app.route('/content-calendar', methods=['GET'])
def content_calendar_page():
    """Halaman Content Calendar untuk melihat dan mengelola jadwal serta histori publikasi."""
    payload = get_current_user_from_token()
    if not payload:
        return redirect(url_for('login'))

    current_username = payload.get('id')
    user_info = db.users.find_one({'username': current_username}, {'_id': False})
    if not user_info:
        return redirect(url_for('login'))

    return render_template(
        'content_calendar.html',
        user_info=user_info,
        current_user=user_info,
        user_timezone=user_info.get('timezone') or 'UTC',
    )


@app.route('/api/account/timezone', methods=['POST', 'PUT'])
def update_account_timezone_api():
    """Menyimpan preferensi zona waktu pengguna untuk tampilan jadwal dan kalender."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    json_body = request.get_json(silent=True) if request.is_json else None
    raw_tz = (json_body.get('timezone') if json_body is not None else request.form.get('timezone')) or ''
    raw_offset = json_body.get('tz_offset') if json_body is not None else request.form.get('tz_offset')

    _tz_obj, resolved_label = _sw_resolve_timezone(tz_name=raw_tz, tz_offset_minutes=raw_offset)
    db.users.update_one({'username': current_username}, {'$set': {'timezone': resolved_label}})
    return jsonify({'result': 'success', 'timezone': resolved_label}), 200


@app.route('/api/drafts/<draft_id>/schedule', methods=['POST'])
def schedule_existing_draft_api(draft_id):
    """Shortcut menjadwalkan draft tersimpan tanpa menduplikasi dokumen."""
    return create_scheduled_post_api(override_draft_id=draft_id)


@app.route('/api/posts/schedule', methods=['POST'])
def create_scheduled_post_api(override_draft_id: str = None):
    """
    Menjadwalkan postingan baru (atau memindahkan draft tersimpan menjadi scheduled post ber-ID sama)
    untuk dipublikasikan oleh worker terpisah pada waktu UTC yang tervalidasi.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    user_info = db.users.find_one({'username': current_username})
    if not user_info:
        return jsonify({'result': 'fail', 'msg': 'User profile not found'}), 404
    if user_info.get('is_deactivated') or user_info.get('is_suspended') or user_info.get('is_restricted'):
        return jsonify({'result': 'fail', 'msg': 'Akun Anda sedang dibatasi atau dinonaktifkan sehingga tidak dapat menjadwalkan postingan.'}), 403

    json_body = request.get_json(silent=True) if request.is_json else None
    tz_name, tz_offset = _get_effective_timezone_args(user_info)
    _tz_obj, resolved_tz_label = _sw_resolve_timezone(tz_name=tz_name, tz_offset_minutes=tz_offset)

    if json_body is not None:
        raw_content = json_body.get('comment') if 'comment' in json_body else (json_body.get('comment_give') if 'comment_give' in json_body else json_body.get('content'))
        raw_sched = json_body.get('scheduled_at')
        privacy_raw = (json_body.get('privacy') or json_body.get('privacy_give') or user_info.get('default_post_privacy') or 'public')
        comm_id_raw = json_body.get('community_id') or ''
        comm_slug_raw = json_body.get('community_slug') or ''
        draft_id = override_draft_id or (json_body.get('draft_id') or '')
        post_type_req = (json_body.get('post_type') or '').strip().lower()
        is_poll_req = post_type_req == 'poll' or any(k in json_body for k in ('options', 'poll_options'))
    else:
        raw_content = request.form.get('comment_give')
        if raw_content is None:
            raw_content = request.form.get('comment')
        if raw_content is None:
            raw_content = request.form.get('content')
        raw_sched = request.form.get('scheduled_at')
        privacy_raw = (request.form.get('privacy_give') or request.form.get('privacy') or user_info.get('default_post_privacy') or 'public')
        comm_id_raw = request.form.get('community_id') or ''
        comm_slug_raw = request.form.get('community_slug') or ''
        draft_id = override_draft_id or (request.form.get('draft_id') or '')
        post_type_req = (request.form.get('post_type') or '').strip().lower()
        is_poll_req = post_type_req == 'poll' or any(k in request.form for k in ('options', 'options[]', 'poll_options', 'poll_options[]'))

    draft_id = str(draft_id or '').strip()

    try:
        _sched_dt, sched_utc_iso = _sw_parse_scheduled_at_utc(
            raw_sched,
            tz_name=tz_name,
            tz_offset_minutes=tz_offset,
            require_future=True,
        )
    except ValueError as err:
        return jsonify({'result': 'fail', 'msg': str(err)}), 400

    target_comm, comm_err = _resolve_target_community_checked(str(comm_id_raw), str(comm_slug_raw), current_username)
    if comm_err:
        return comm_err

    draft_doc = None
    existing_images = []
    if draft_id:
        draft_doc, derr = _get_owned_draft_or_error(draft_id, current_username)
        if derr:
            return derr
        existing_images = draft_doc.get('images') if isinstance(draft_doc.get('images'), list) else []
        if raw_content is None:
            raw_content = draft_doc.get('content', '')

    if raw_content is None:
        comment_clean = ''
    elif isinstance(raw_content, str):
        comment_clean = raw_content.strip()
    else:
        return jsonify({'result': 'fail', 'msg': 'Format konten postingan tidak valid.'}), 400

    poll_data = None
    if is_poll_req:
        try:
            poll_data = _extract_poll_inputs_from_request(json_body=json_body, fallback_comment=comment_clean)
            if not comment_clean:
                comment_clean = poll_data.get('question', '').strip()
        except ValueError as err:
            return jsonify({'result': 'fail', 'msg': str(err)}), 400

    try:
        kept_images, removed_filenames = _parse_keep_images_param(json_body, existing_images)
    except ValueError as err:
        return jsonify({'result': 'fail', 'msg': str(err)}), 400

    raw_files = []
    for key in ('images', 'images[]', 'file_give'):
        raw_files.extend(request.files.getlist(key))

    total_img_count = len(kept_images) + len(raw_files)
    if total_img_count > MAX_POST_IMAGES_COUNT:
        return jsonify({'result': 'fail', 'msg': f'Maksimal {MAX_POST_IMAGES_COUNT} gambar dalam satu postingan.'}), 400

    if not comment_clean and total_img_count == 0 and not poll_data:
        return jsonify({'result': 'fail', 'msg': 'Isi postingan atau minimal satu gambar wajib diisi.'}), 400

    if len(comment_clean) > 5000:
        return jsonify({'result': 'fail', 'msg': 'Panjang postingan melebihi batas maksimal 5000 karakter.'}), 400

    validated_new = []
    for file_item in raw_files:
        try:
            validated_new.append(validate_post_image_file(file_item))
        except ValueError as err:
            return jsonify({'result': 'fail', 'msg': str(err)}), 400

    if draft_doc:
        lock_res = db.drafts.update_one(
            {'_id': ObjectId(draft_id), 'user_id': current_username, 'is_publishing': {'$ne': True}},
            {'$set': {'is_publishing': True}},
        )
        if getattr(lock_res, 'modified_count', 0) == 0:
            return jsonify({'result': 'fail', 'msg': 'Draft sedang diproses oleh permintaan lain.'}), 409

    saved_new_images = []
    try:
        for data_bytes, ext, mime_type, _size in validated_new:
            saved_new_images.append(save_post_image_file(data_bytes, ext, mime_type))

        final_images = kept_images + saved_new_images
        privacy_clean = str(privacy_raw or 'public').strip().lower()
        if privacy_clean not in ('public', 'followers', 'private'):
            privacy_clean = 'public'

        now_iso = _sw_utc_iso()
        tags = extract_hashtags(comment_clean)
        created_at_val = (draft_doc.get('created_at') if draft_doc else None) or now_iso

        doc = {
            'username': current_username,
            'profile_name': user_info.get('profile_name'),
            'profile_pic_real': user_info.get('profile_pic_real'),
            'comment': comment_clean,
            'hashtags': tags,
            'images': final_images,
            'privacy': privacy_clean,
            'publication_status': 'scheduled',
            'scheduled_at': sched_utc_iso,
            'scheduled_timezone': resolved_tz_label,
            'published_at': None,
            'date': created_at_val,
            'created_at': created_at_val,
            'updated_at': now_iso,
            'publish_attempts': 0,
            'publishing_started_at': None,
            'publishing_worker_id': None,
            'last_error': None,
            'failed_at': None,
            'cancelled_at': None,
            'notifications_dispatched': False,
        }
        if poll_data:
            doc['post_type'] = 'poll'
            doc['poll'] = poll_data
        if target_comm:
            doc['community_id'] = str(target_comm['_id'])
            doc['community_name'] = target_comm.get('name', '')
            doc['community_slug'] = target_comm.get('slug', '')
            doc['community_visibility'] = target_comm.get('visibility', 'public')

        if draft_doc:
            # Pertahankan identitas _id draft agar tidak terjadi dua salinan berbeda
            doc['_id'] = ObjectId(draft_id)
            doc['source_draft_id'] = draft_id
            db.posts.insert_one(doc)
            db.drafts.delete_one({'_id': ObjectId(draft_id)})
            for old_fname in removed_filenames:
                safe_delete_post_image(old_fname, check_db_refs=True)
        else:
            res = db.posts.insert_one(doc)
            doc['_id'] = res.inserted_id

        return jsonify({
            'result': 'success',
            'msg': 'Postingan berhasil dijadwalkan.',
            'post_id': str(doc['_id']),
            'post': _serialize_scheduled_post(doc, tz_name=resolved_tz_label, tz_offset_minutes=tz_offset),
        }), 201
    except Exception as exc:
        for img in saved_new_images:
            safe_delete_post_image(img.get('filename'), check_db_refs=False)
        if draft_doc:
            db.drafts.update_one({'_id': ObjectId(draft_id)}, {'$set': {'is_publishing': False}})
        return jsonify({'result': 'fail', 'msg': f'Gagal menjadwalkan postingan: {exc}'}), 500


@app.route('/api/posts/scheduled', methods=['GET'])
def list_scheduled_posts_api():
    """Mengambil daftar postingan terjadwal (privat, hanya milik pengguna terautentikasi)."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    user_info = db.users.find_one({'username': current_username}, {'timezone': 1}) or {}
    tz_name, tz_offset = _get_effective_timezone_args(user_info)

    status_filter = (request.args.get('status') or 'scheduled').strip().lower()
    if status_filter not in ('scheduled', 'failed', 'cancelled', 'publishing', 'all'):
        return jsonify({'result': 'fail', 'msg': 'Filter status tidak valid.'}), 400

    try:
        page = max(1, int(request.args.get('page', '1')))
        limit = max(1, min(int(request.args.get('limit', '20')), 50))
    except ValueError:
        return jsonify({'result': 'fail', 'msg': 'Parameter pagination tidak valid.'}), 400

    if status_filter == 'all':
        query = {
            'username': current_username,
            'publication_status': {'$in': ['scheduled', 'publishing', 'failed', 'cancelled']},
        }
        sort_spec = [('scheduled_at', -1), ('_id', -1)]
    else:
        query = {
            'username': current_username,
            'publication_status': status_filter,
        }
        sort_spec = [('scheduled_at', 1), ('_id', 1)] if status_filter == 'scheduled' else [('updated_at', -1), ('_id', -1)]

    all_matching = list(db.posts.find(query).sort(sort_spec))
    total = len(all_matching)
    start = (page - 1) * limit
    sliced = all_matching[start:start + limit]

    counts = {
        'scheduled': db.posts.count_documents({'username': current_username, 'publication_status': 'scheduled'}),
        'failed': db.posts.count_documents({'username': current_username, 'publication_status': 'failed'}),
        'cancelled': db.posts.count_documents({'username': current_username, 'publication_status': 'cancelled'}),
        'publishing': db.posts.count_documents({'username': current_username, 'publication_status': 'publishing'}),
    }

    return jsonify({
        'result': 'success',
        'status': status_filter,
        'page': page,
        'limit': limit,
        'total': total,
        'has_more': (start + limit) < total,
        'counts': counts,
        'posts': [_serialize_scheduled_post(d, tz_name=tz_name, tz_offset_minutes=tz_offset) for d in sliced],
    }), 200


@app.route('/api/posts/<post_id>/schedule', methods=['GET'])
def get_single_scheduled_post_api(post_id):
    """Mengambil detail satu postingan terjadwal milik pengguna aktif."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    post_doc, err = _get_owned_scheduled_post_or_error(post_id, current_username)
    if err:
        return err

    user_info = db.users.find_one({'username': current_username}, {'timezone': 1}) or {}
    tz_name, tz_offset = _get_effective_timezone_args(user_info)
    return jsonify({
        'result': 'success',
        'post': _serialize_scheduled_post(post_doc, tz_name=tz_name, tz_offset_minutes=tz_offset),
    }), 200


@app.route('/api/posts/<post_id>/schedule', methods=['PUT', 'POST'])
@app.route('/api/posts/<post_id>/reschedule', methods=['PUT', 'POST'])
def update_scheduled_post_api(post_id):
    """
    Memperbarui konten, media, privasi, komunitas, dan/atau waktu jadwal postingan terjadwal
    tanpa memublikasikannya dan dengan mempertahankan ID dokumen yang sama.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    post_doc, err = _get_owned_scheduled_post_or_error(post_id, current_username)
    if err:
        return err

    cur_status = post_doc.get('publication_status', 'published')
    if cur_status == 'published':
        return jsonify({'result': 'fail', 'msg': 'Postingan yang sudah dipublikasikan tidak dapat dijadwalkan ulang.'}), 409
    if cur_status == 'publishing':
        return jsonify({'result': 'fail', 'msg': 'Postingan sedang diproses oleh worker publikasi.'}), 409

    user_info = db.users.find_one({'username': current_username}) or {}
    json_body = request.get_json(silent=True) if request.is_json else None
    tz_name, tz_offset = _get_effective_timezone_args(user_info)
    _tz_obj, resolved_tz_label = _sw_resolve_timezone(tz_name=tz_name or post_doc.get('scheduled_timezone'), tz_offset_minutes=tz_offset)

    if json_body is not None:
        raw_content = json_body.get('comment') if 'comment' in json_body else (json_body.get('comment_give') if 'comment_give' in json_body else json_body.get('content'))
        raw_sched = json_body.get('scheduled_at')
        privacy_raw = json_body.get('privacy') if 'privacy' in json_body else json_body.get('privacy_give')
        has_comm_param = ('community_id' in json_body or 'community_slug' in json_body)
        comm_id_raw = json_body.get('community_id') or ''
        comm_slug_raw = json_body.get('community_slug') or ''
    else:
        raw_content = request.form.get('comment_give')
        if raw_content is None:
            raw_content = request.form.get('comment')
        if raw_content is None:
            raw_content = request.form.get('content')
        raw_sched = request.form.get('scheduled_at')
        privacy_raw = request.form.get('privacy_give') if 'privacy_give' in request.form else request.form.get('privacy')
        has_comm_param = ('community_id' in request.form or 'community_slug' in request.form)
        comm_id_raw = request.form.get('community_id') or ''
        comm_slug_raw = request.form.get('community_slug') or ''

    new_content = post_doc.get('comment', '') if raw_content is None else (raw_content.strip() if isinstance(raw_content, str) else None)
    if new_content is None:
        return jsonify({'result': 'fail', 'msg': 'Format konten postingan tidak valid.'}), 400
    if len(new_content) > 5000:
        return jsonify({'result': 'fail', 'msg': 'Panjang postingan melebihi batas maksimal 5000 karakter.'}), 400

    updates = {}
    if raw_sched is not None and str(raw_sched).strip():
        try:
            _sched_dt, sched_utc_iso = _sw_parse_scheduled_at_utc(
                str(raw_sched),
                tz_name=resolved_tz_label,
                tz_offset_minutes=tz_offset,
                require_future=True,
            )
        except ValueError as verr:
            return jsonify({'result': 'fail', 'msg': str(verr)}), 400
        updates['scheduled_at'] = sched_utc_iso
        updates['scheduled_timezone'] = resolved_tz_label
        # Rescheduling failed or cancelled post restores it to scheduled queue
        if cur_status in ('failed', 'cancelled'):
            updates['publication_status'] = 'scheduled'
            updates['last_error'] = None
            updates['failed_at'] = None
            updates['cancelled_at'] = None
    elif cur_status != 'scheduled':
        return jsonify({'result': 'fail', 'msg': 'Berikan waktu jadwal baru di masa depan untuk menjadwalkan ulang postingan ini.'}), 400

    existing_images = post_doc.get('images') if isinstance(post_doc.get('images'), list) else []
    try:
        kept_images, removed_filenames = _parse_keep_images_param(json_body, existing_images)
    except ValueError as verr:
        return jsonify({'result': 'fail', 'msg': str(verr)}), 400

    new_files = []
    for key in ('images', 'images[]', 'file_give'):
        new_files.extend(request.files.getlist(key))

    total_imgs = len(kept_images) + len(new_files)
    if total_imgs > MAX_POST_IMAGES_COUNT:
        return jsonify({'result': 'fail', 'msg': f'Maksimal {MAX_POST_IMAGES_COUNT} gambar dalam satu postingan.'}), 400

    if not new_content and total_imgs == 0 and post_doc.get('post_type') != 'poll':
        return jsonify({'result': 'fail', 'msg': 'Isi postingan atau minimal satu gambar wajib diisi.'}), 400

    validated_new = []
    for file_item in new_files:
        try:
            validated_new.append(validate_post_image_file(file_item))
        except ValueError as verr:
            return jsonify({'result': 'fail', 'msg': str(verr)}), 400

    if has_comm_param:
        if str(comm_id_raw).strip() or str(comm_slug_raw).strip():
            target_comm, comm_err = _resolve_target_community_checked(str(comm_id_raw), str(comm_slug_raw), current_username)
            if comm_err:
                return comm_err
            updates['community_id'] = str(target_comm['_id'])
            updates['community_name'] = target_comm.get('name', '')
            updates['community_slug'] = target_comm.get('slug', '')
            updates['community_visibility'] = target_comm.get('visibility', 'public')
        else:
            updates['community_id'] = None
            updates['community_name'] = None
            updates['community_slug'] = None
            updates['community_visibility'] = None

    if privacy_raw is not None:
        p_clean = str(privacy_raw).strip().lower()
        if p_clean in ('public', 'followers', 'private'):
            updates['privacy'] = p_clean

    saved_new_images = []
    try:
        for data_bytes, ext, mime_type, _size in validated_new:
            saved_new_images.append(save_post_image_file(data_bytes, ext, mime_type))
        final_images = kept_images + saved_new_images
        now_iso = _sw_utc_iso()
        updates.update({
            'comment': new_content,
            'hashtags': extract_hashtags(new_content),
            'images': final_images,
            'updated_at': now_iso,
        })
        db.posts.update_one(
            {'_id': ObjectId(post_id), 'username': current_username, 'publication_status': {'$in': ['scheduled', 'failed', 'cancelled']}},
            {'$set': updates},
        )
    except Exception as exc:
        for img in saved_new_images:
            safe_delete_post_image(img.get('filename'), check_db_refs=False)
        return jsonify({'result': 'fail', 'msg': f'Gagal memperbarui jadwal postingan: {exc}'}), 500

    for old_fname in removed_filenames:
        safe_delete_post_image(old_fname, check_db_refs=True)

    updated_doc = db.posts.find_one({'_id': ObjectId(post_id)})
    return jsonify({
        'result': 'success',
        'msg': 'Jadwal postingan berhasil diperbarui.',
        'post': _serialize_scheduled_post(updated_doc, tz_name=resolved_tz_label, tz_offset_minutes=tz_offset),
    }), 200


@app.route('/api/posts/<post_id>/schedule', methods=['DELETE'])
@app.route('/api/posts/<post_id>/cancel-schedule', methods=['POST'])
def cancel_scheduled_post_api(post_id):
    """Membatalkan jadwal publikasi postingan tanpa menghapus kontennya secara permanen."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    post_doc, err = _get_owned_scheduled_post_or_error(post_id, current_username)
    if err:
        return err

    cur_status = post_doc.get('publication_status', 'published')
    if cur_status == 'published':
        return jsonify({'result': 'fail', 'msg': 'Postingan yang sudah dipublikasikan tidak dapat dibatalkan.'}), 409
    if cur_status == 'publishing':
        return jsonify({'result': 'fail', 'msg': 'Postingan sedang diproses oleh worker publikasi.'}), 409

    now_iso = _sw_utc_iso()
    db.posts.update_one(
        {'_id': ObjectId(post_id), 'username': current_username},
        {'$set': {
            'publication_status': 'cancelled',
            'cancelled_at': now_iso,
            'updated_at': now_iso,
        }},
    )
    updated_doc = db.posts.find_one({'_id': ObjectId(post_id)})
    user_info = db.users.find_one({'username': current_username}, {'timezone': 1}) or {}
    tz_name, tz_offset = _get_effective_timezone_args(user_info)
    return jsonify({
        'result': 'success',
        'msg': 'Jadwal publikasi berhasil dibatalkan.',
        'post': _serialize_scheduled_post(updated_doc, tz_name=tz_name, tz_offset_minutes=tz_offset),
    }), 200


@app.route('/api/posts/<post_id>/publish-now', methods=['POST'])
def publish_scheduled_post_now_api(post_id):
    """Memublikasikan postingan terjadwal seketika melalui pipeline worker atomik yang sama."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    outcome = _sw_publish_now(post_id, current_username, target_db=db)
    status_name = outcome.get('status')
    if status_name == 'invalid_id':
        return jsonify({'result': 'fail', 'msg': outcome.get('error')}), 400
    if status_name == 'not_found':
        return jsonify({'result': 'fail', 'msg': outcome.get('error')}), 404
    if status_name == 'forbidden':
        return jsonify({'result': 'fail', 'msg': outcome.get('error')}), 403
    if status_name == 'conflict':
        return jsonify({'result': 'fail', 'msg': outcome.get('error')}), 409
    if status_name == 'failed':
        return jsonify({'result': 'fail', 'msg': outcome.get('error') or 'Gagal memublikasikan postingan.'}), 400
    if status_name != 'published':
        return jsonify({'result': 'fail', 'msg': 'Postingan tidak dapat dipublikasikan saat ini.'}), 409

    pub_doc = db.posts.find_one({'_id': ObjectId(post_id)})
    enriched = enrich_posts_metadata([pub_doc], current_username) if pub_doc else []
    return jsonify({
        'result': 'success',
        'msg': 'Postingan berhasil dipublikasikan sekarang.',
        'post_id': post_id,
        'published_at': outcome.get('published_at'),
        'post': enriched[0] if enriched else None,
    }), 200


@app.route('/api/posts/<post_id>/return-to-draft', methods=['POST'])
def return_scheduled_post_to_draft_api(post_id):
    """Mengembalikan postingan terjadwal/dibatalkan/gagal ke koleksi Draft tanpa membuat salinan ganda."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    post_doc, err = _get_owned_scheduled_post_or_error(post_id, current_username)
    if err:
        return err

    cur_status = post_doc.get('publication_status', 'published')
    if cur_status in ('published', 'publishing'):
        return jsonify({'result': 'fail', 'msg': 'Postingan yang sudah atau sedang dipublikasikan tidak dapat dikembalikan ke draft.'}), 409
    if post_doc.get('post_type') == 'poll':
        return jsonify({'result': 'fail', 'msg': 'Polling terjadwal tidak didukung untuk disimpan sebagai draft teks.'}), 400

    now_iso = _sw_utc_iso()
    oid = ObjectId(post_id)
    draft_doc = {
        '_id': oid,
        'user_id': current_username,
        'content': post_doc.get('comment', ''),
        'images': post_doc.get('images') if isinstance(post_doc.get('images'), list) else [],
        'version': 1,
        'last_client_seq': 0,
        'created_at': post_doc.get('created_at', now_iso),
        'updated_at': now_iso,
        'last_saved_at': now_iso,
        'is_publishing': False,
    }
    try:
        db.drafts.delete_one({'_id': oid})
        db.drafts.insert_one(draft_doc)
        db.posts.delete_one({'_id': oid, 'username': current_username, 'publication_status': {'$in': ['scheduled', 'failed', 'cancelled']}})
    except Exception as exc:
        db.drafts.delete_one({'_id': oid})
        return jsonify({'result': 'fail', 'msg': f'Gagal mengembalikan postingan ke draft: {exc}'}), 500

    return jsonify({
        'result': 'success',
        'msg': 'Postingan dikembalikan ke Drafts.',
        'draft': _serialize_draft(draft_doc),
    }), 200


@app.route('/api/calendar/posts', methods=['GET'])
def get_calendar_posts_api():
    """
    Mengambil postingan terjadwal, dipublikasikan, gagal, dan dibatalkan milik pengguna aktif
    untuk rentang tanggal kalender yang diminta (dikonversi sesuai timezone pengguna).
    Hanya mengquery rentang tanggal relevan di MongoDB (tidak pernah memuat seluruh database).
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    user_info = db.users.find_one({'username': current_username}, {'timezone': 1}) or {}
    tz_name, tz_offset = _get_effective_timezone_args(user_info)
    tz_obj, resolved_tz_label = _sw_resolve_timezone(tz_name=tz_name, tz_offset_minutes=tz_offset)

    month_param = (request.args.get('month') or '').strip()
    week_start_param = (request.args.get('week_start') or '').strip()
    start_param = (request.args.get('start') or '').strip()
    end_param = (request.args.get('end') or '').strip()
    status_filter = (request.args.get('status') or 'all').strip().lower()

    if status_filter not in ('all', 'scheduled', 'published', 'failed', 'cancelled'):
        return jsonify({'result': 'fail', 'msg': 'Filter status kalender tidak valid.'}), 400

    if start_param and end_param:
        s_str, e_str = start_param, end_param
    elif week_start_param:
        try:
            ws = datetime.strptime(week_start_param, '%Y-%m-%d').date()
            s_str = ws.strftime('%Y-%m-%d')
            e_str = (ws + timedelta(days=6)).strftime('%Y-%m-%d')
        except ValueError:
            return jsonify({'result': 'fail', 'msg': 'Format week_start tidak valid (YYYY-MM-DD).'}), 400
    elif month_param:
        try:
            parts = month_param.split('-')
            yr, mo = int(parts[0]), int(parts[1])
            first_day = datetime(yr, mo, 1).date()
            next_month = datetime(yr + (1 if mo == 12 else 0), (1 if mo == 12 else mo + 1), 1).date()
            last_day = next_month - timedelta(days=1)
            s_str = first_day.strftime('%Y-%m-%d')
            e_str = last_day.strftime('%Y-%m-%d')
        except Exception:
            return jsonify({'result': 'fail', 'msg': 'Format month tidak valid (YYYY-MM).'}), 400
    else:
        local_today = datetime.now(tz_obj).date()
        first_day = local_today.replace(day=1)
        next_month = datetime(first_day.year + (1 if first_day.month == 12 else 0), (1 if first_day.month == 12 else first_day.month + 1), 1).date()
        last_day = next_month - timedelta(days=1)
        s_str = first_day.strftime('%Y-%m-%d')
        e_str = last_day.strftime('%Y-%m-%d')

    try:
        utc_start_iso, utc_end_iso, tz_label = _sw_get_local_range_utc_bounds(
            s_str, e_str, tz_name=resolved_tz_label, tz_offset_minutes=tz_offset
        )
    except ValueError as err:
        return jsonify({'result': 'fail', 'msg': str(err)}), 400

    range_branches = []
    if status_filter in ('all', 'published'):
        range_branches.append({
            '$and': [
                PUBLISHED_POST_FILTER,
                {'date': {'$gte': utc_start_iso, '$lte': utc_end_iso}},
            ]
        })
    if status_filter in ('all', 'scheduled', 'failed', 'cancelled'):
        non_pub_statuses = ['scheduled', 'publishing', 'failed', 'cancelled'] if status_filter == 'all' else [status_filter]
        range_branches.append({
            'publication_status': {'$in': non_pub_statuses},
            'scheduled_at': {'$gte': utc_start_iso, '$lte': utc_end_iso},
        })

    query = {
        'username': current_username,
        'post_type': {'$ne': 'repost'},
        '$or': range_branches,
    }
    docs = list(db.posts.find(query).limit(300))

    items = []
    by_date = defaultdict(list)
    summary = {'scheduled': 0, 'published': 0, 'failed': 0, 'cancelled': 0}

    for d in docs:
        item = _serialize_scheduled_post(d, tz_name=tz_label, tz_offset_minutes=tz_offset)
        st = item['publication_status']
        ldate = item['local_date']
        if not ldate or ldate < s_str or ldate > e_str:
            continue
        if st in summary:
            summary[st] += 1
        elif st == 'publishing':
            summary['scheduled'] += 1
        items.append(item)
        by_date[ldate].append(item)

    items.sort(key=lambda x: (x.get('local_date', ''), x.get('local_time', ''), x.get('_id', '')))
    for k in by_date:
        by_date[k].sort(key=lambda x: (x.get('local_time', ''), x.get('_id', '')))

    return jsonify({
        'result': 'success',
        'start': s_str,
        'end': e_str,
        'utc_start': utc_start_iso,
        'utc_end': utc_end_iso,
        'timezone': tz_label,
        'status': status_filter,
        'total': len(items),
        'summary': summary,
        'items': items,
        'by_date': dict(by_date),
    }), 200


# ==========================================
# BOOKMARK COLLECTIONS SUBSYSTEM
# ==========================================

BOOKMARK_COLLECTION_NAME_MAX = 80
BOOKMARK_COLLECTION_DESC_MAX = 300
MAX_COLLECTIONS_PER_USER = 100


def _normalize_collection_name(name: str) -> str:
    return re.sub(r'\s+', ' ', str(name or '')).strip().lower()


def _validate_collection_inputs(raw_name, raw_desc=None, name_required: bool = True):
    clean_name = None
    norm_name = None
    if raw_name is not None:
        if not isinstance(raw_name, str):
            raise ValueError('Format nama koleksi tidak valid.')
        clean_name = re.sub(r'\s+', ' ', raw_name).strip()
        if not clean_name:
            raise ValueError('Nama koleksi tidak boleh kosong.')
        if len(clean_name) > BOOKMARK_COLLECTION_NAME_MAX:
            raise ValueError(f'Nama koleksi maksimal {BOOKMARK_COLLECTION_NAME_MAX} karakter.')
        norm_name = clean_name.lower()
    elif name_required:
        raise ValueError('Nama koleksi wajib diisi.')

    clean_desc = None
    if raw_desc is not None:
        if not isinstance(raw_desc, str):
            raise ValueError('Format deskripsi koleksi tidak valid.')
        clean_desc = raw_desc.strip()
        if len(clean_desc) > BOOKMARK_COLLECTION_DESC_MAX:
            raise ValueError(f'Deskripsi koleksi maksimal {BOOKMARK_COLLECTION_DESC_MAX} karakter.')

    return clean_name, norm_name, clean_desc


def _batch_collection_post_counts(collection_ids: list, owner_username: str) -> dict:
    """Mengambil jumlah postingan dalam daftar koleksi secara batch (tanpa N+1 query)."""
    counts = {str(cid): 0 for cid in (collection_ids or []) if cid}
    if not counts or not hasattr(db, 'bookmark_collection_items'):
        return counts

    cid_list = list(counts.keys())
    try:
        pipeline = [
            {'$match': {'owner_id': owner_username, 'collection_id': {'$in': cid_list}}},
            {'$group': {'_id': '$collection_id', 'count': {'$sum': 1}}},
        ]
        for row in db.bookmark_collection_items.aggregate(pipeline):
            cid_val = str(row.get('_id', ''))
            if cid_val in counts:
                counts[cid_val] = int(row.get('count', 0))
    except Exception:
        for item in db.bookmark_collection_items.find({'owner_id': owner_username, 'collection_id': {'$in': cid_list}}):
            cid_val = str(item.get('collection_id', ''))
            if cid_val in counts:
                counts[cid_val] += 1
    return counts


def _serialize_bookmark_collection(doc: dict, post_count: int = 0, contains_post=None) -> dict:
    out = {
        '_id': str(doc['_id']),
        'owner_id': doc.get('owner_id'),
        'name': doc.get('name', ''),
        'description': doc.get('description', ''),
        'post_count': int(post_count),
        'created_at': doc.get('created_at', ''),
        'updated_at': doc.get('updated_at', ''),
    }
    if contains_post is not None:
        out['contains_post'] = bool(contains_post)
    return out


def _get_owned_collection_or_error(collection_id: str, username: str):
    if not hasattr(db, 'bookmark_collections'):
        return None, (jsonify({'result': 'fail', 'msg': 'Bookmark collections unavailable'}), 500)
    if not collection_id or not ObjectId.is_valid(collection_id):
        return None, (jsonify({'result': 'fail', 'msg': 'Invalid collection ID format'}), 400)
    coll = db.bookmark_collections.find_one({'_id': ObjectId(collection_id)})
    if not coll:
        return None, (jsonify({'result': 'fail', 'msg': 'Koleksi tidak ditemukan.'}), 404)
    if coll.get('owner_id') != username:
        return None, (jsonify({'result': 'fail', 'msg': 'Anda tidak memiliki izin mengakses koleksi ini.'}), 403)
    return coll, None


def _ensure_base_bookmark_exists(username: str, post_id: str):
    """Memastikan record bookmark utama di db.bookmarks ada tanpa membuat duplikasi."""
    existing = db.bookmarks.find_one({'username': username, 'post_id': post_id})
    if existing:
        return existing
    now_iso = datetime.now(timezone.utc).isoformat()
    doc = {
        'username': username,
        'post_id': post_id,
        'created_at': now_iso,
    }
    try:
        res = db.bookmarks.insert_one(doc)
        doc['_id'] = res.inserted_id
        return doc
    except DuplicateKeyError:
        return db.bookmarks.find_one({'username': username, 'post_id': post_id})


@app.route('/bookmarks/collections/<collection_id>', methods=['GET'])
def bookmark_collection_detail_page(collection_id):
    """Halaman detail privat untuk satu koleksi bookmark milik pengguna."""
    payload = get_current_user_from_token()
    if not payload:
        return redirect(url_for('login'))

    current_username = payload.get('id')
    user_info = db.users.find_one({'username': current_username}, {'_id': False})
    if not user_info:
        return redirect(url_for('login'))

    if not collection_id or not ObjectId.is_valid(collection_id):
        return render_template('404.html', username=collection_id, current_user=user_info), 404

    coll = db.bookmark_collections.find_one({'_id': ObjectId(collection_id)})
    if not coll:
        return render_template('404.html', username=collection_id, current_user=user_info), 404

    if coll.get('owner_id') != current_username:
        return jsonify({'result': 'fail', 'msg': 'Anda tidak memiliki izin melihat koleksi privat ini.'}), 403

    post_count = db.bookmark_collection_items.count_documents({
        'collection_id': str(coll['_id']),
        'owner_id': current_username,
    })
    serialized = _serialize_bookmark_collection(coll, post_count=post_count)
    return render_template(
        'bookmark_collection_detail.html',
        user_info=user_info,
        current_user=user_info,
        collection=serialized,
    )


@app.route('/api/bookmark-collections', methods=['GET'])
def list_bookmark_collections_api():
    """Mengambil daftar koleksi bookmark privat milik pengguna terautentikasi."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not hasattr(db, 'bookmark_collections'):
        return jsonify({'result': 'success', 'collections': [], 'total': 0}), 200

    sort_by = (request.args.get('sort') or 'created_desc').strip().lower()
    q_filter = (request.args.get('q') or '').strip().lower()
    check_post_id = (request.args.get('post_id') or '').strip()

    sort_map = {
        'created_desc': [('created_at', -1), ('_id', -1)],
        'newest': [('created_at', -1), ('_id', -1)],
        'created_asc': [('created_at', 1), ('_id', 1)],
        'oldest': [('created_at', 1), ('_id', 1)],
        'name_asc': [('normalized_name', 1), ('_id', 1)],
        'name_desc': [('normalized_name', -1), ('_id', -1)],
    }
    sort_spec = sort_map.get(sort_by, [('created_at', -1), ('_id', -1)])

    docs = list(db.bookmark_collections.find({'owner_id': current_username}).sort(sort_spec))
    if q_filter:
        docs = [
            d for d in docs
            if q_filter in (d.get('name') or '').lower() or q_filter in (d.get('description') or '').lower()
        ]

    cids = [str(d['_id']) for d in docs]
    counts_map = _batch_collection_post_counts(cids, current_username)

    post_member_set = None
    if check_post_id and ObjectId.is_valid(check_post_id) and hasattr(db, 'bookmark_collection_items'):
        post_member_set = set(db.bookmark_collection_items.distinct('collection_id', {
            'owner_id': current_username,
            'post_id': check_post_id,
        }))

    collections = [
        _serialize_bookmark_collection(
            d,
            post_count=counts_map.get(str(d['_id']), 0),
            contains_post=(str(d['_id']) in post_member_set) if post_member_set is not None else None,
        )
        for d in docs
    ]

    return jsonify({
        'result': 'success',
        'collections': collections,
        'total': len(collections),
        'sort': sort_by,
    }), 200


@app.route('/api/bookmark-collections', methods=['POST'])
def create_bookmark_collection_api():
    """Membuat koleksi bookmark baru milik pengguna terautentikasi."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if db.bookmark_collections.count_documents({'owner_id': current_username}) >= MAX_COLLECTIONS_PER_USER:
        return jsonify({'result': 'fail', 'msg': f'Maksimal {MAX_COLLECTIONS_PER_USER} koleksi per akun.'}), 400

    json_body = request.get_json(silent=True) if request.is_json else None
    raw_name = (json_body.get('name') if json_body is not None else request.form.get('name'))
    raw_desc = (json_body.get('description') if json_body is not None else request.form.get('description'))
    if raw_desc is None:
        raw_desc = ''

    try:
        clean_name, norm_name, clean_desc = _validate_collection_inputs(raw_name, raw_desc, name_required=True)
    except ValueError as err:
        return jsonify({'result': 'fail', 'msg': str(err)}), 400

    if db.bookmark_collections.find_one({'owner_id': current_username, 'normalized_name': norm_name}):
        return jsonify({'result': 'fail', 'msg': 'Anda sudah memiliki koleksi dengan nama tersebut.'}), 409

    now_iso = datetime.now(timezone.utc).isoformat()
    doc = {
        'owner_id': current_username,
        'name': clean_name,
        'normalized_name': norm_name,
        'description': clean_desc or '',
        'created_at': now_iso,
        'updated_at': now_iso,
    }
    try:
        res = db.bookmark_collections.insert_one(doc)
        doc['_id'] = res.inserted_id
    except DuplicateKeyError:
        return jsonify({'result': 'fail', 'msg': 'Anda sudah memiliki koleksi dengan nama tersebut.'}), 409

    return jsonify({
        'result': 'success',
        'msg': 'Koleksi bookmark berhasil dibuat.',
        'collection': _serialize_bookmark_collection(doc, post_count=0),
    }), 201


@app.route('/api/bookmark-collections/<collection_id>', methods=['GET'])
def get_bookmark_collection_api(collection_id):
    """Mengambil metadata detail satu koleksi bookmark milik pengguna."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    coll, err = _get_owned_collection_or_error(collection_id, current_username)
    if err:
        return err

    count_val = db.bookmark_collection_items.count_documents({
        'collection_id': str(coll['_id']),
        'owner_id': current_username,
    })
    return jsonify({
        'result': 'success',
        'collection': _serialize_bookmark_collection(coll, post_count=count_val),
    }), 200


@app.route('/api/bookmark-collections/<collection_id>', methods=['PUT', 'POST'])
def update_bookmark_collection_api(collection_id):
    """Memperbarui nama dan/atau deskripsi koleksi bookmark milik pengguna."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    coll, err = _get_owned_collection_or_error(collection_id, current_username)
    if err:
        return err

    json_body = request.get_json(silent=True) if request.is_json else None
    if json_body is not None:
        has_name = 'name' in json_body
        raw_name = json_body.get('name')
        has_desc = 'description' in json_body
        raw_desc = json_body.get('description')
    else:
        has_name = 'name' in request.form
        raw_name = request.form.get('name')
        has_desc = 'description' in request.form
        raw_desc = request.form.get('description')

    if not has_name and not has_desc:
        return jsonify({'result': 'fail', 'msg': 'Berikan nama atau deskripsi baru untuk diperbarui.'}), 400

    try:
        clean_name, norm_name, clean_desc = _validate_collection_inputs(
            raw_name if has_name else None,
            raw_desc if has_desc else None,
            name_required=has_name,
        )
    except ValueError as verr:
        return jsonify({'result': 'fail', 'msg': str(verr)}), 400

    updates = {'updated_at': datetime.now(timezone.utc).isoformat()}
    if has_name:
        dup = db.bookmark_collections.find_one({
            'owner_id': current_username,
            'normalized_name': norm_name,
            '_id': {'$ne': ObjectId(collection_id)},
        })
        if dup:
            return jsonify({'result': 'fail', 'msg': 'Anda sudah memiliki koleksi dengan nama tersebut.'}), 409
        updates['name'] = clean_name
        updates['normalized_name'] = norm_name

    if has_desc:
        updates['description'] = clean_desc or ''

    try:
        db.bookmark_collections.update_one(
            {'_id': ObjectId(collection_id), 'owner_id': current_username},
            {'$set': updates},
        )
    except DuplicateKeyError:
        return jsonify({'result': 'fail', 'msg': 'Anda sudah memiliki koleksi dengan nama tersebut.'}), 409

    updated_doc = db.bookmark_collections.find_one({'_id': ObjectId(collection_id)})
    post_count = db.bookmark_collection_items.count_documents({
        'collection_id': str(coll['_id']),
        'owner_id': current_username,
    })
    return jsonify({
        'result': 'success',
        'msg': 'Koleksi berhasil diperbarui.',
        'collection': _serialize_bookmark_collection(updated_doc, post_count=post_count),
    }), 200


@app.route('/api/bookmark-collections/<collection_id>', methods=['DELETE'])
@app.route('/api/bookmark-collections/<collection_id>/delete', methods=['POST'])
def delete_bookmark_collection_api(collection_id):
    """
    Menghapus koleksi bookmark milik pengguna beserta daftar keanggotaan di dalamnya.
    Tidak menghapus postingan asli dan tidak menghapus bookmark umum di db.bookmarks.
    """
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    coll, err = _get_owned_collection_or_error(collection_id, current_username)
    if err:
        return err

    cid = str(coll['_id'])
    db.bookmark_collections.delete_one({'_id': ObjectId(cid), 'owner_id': current_username})
    db.bookmark_collection_items.delete_many({'collection_id': cid, 'owner_id': current_username})

    return jsonify({
        'result': 'success',
        'msg': 'Koleksi berhasil dihapus. Bookmark utama Anda tetap tersimpan.',
        'collection_id': cid,
    }), 200


@app.route('/api/bookmark-collections/<collection_id>/posts/<post_id>', methods=['POST'])
def add_post_to_bookmark_collection_api(collection_id, post_id):
    """Menambahkan postingan ke dalam koleksi bookmark tertentu (otomatis menyimpan bookmark utama jika belum ada)."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    coll, err = _get_owned_collection_or_error(collection_id, current_username)
    if err:
        return err

    if not post_id or not ObjectId.is_valid(post_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    post_doc = db.posts.find_one({'_id': ObjectId(post_id)})
    if not post_doc:
        return jsonify({'result': 'fail', 'msg': 'Post not found'}), 404
    if not _user_can_access_post(post_doc, current_username):
        return jsonify({'result': 'fail', 'msg': 'Anda tidak memiliki akses ke postingan ini.'}), 403

    cid = str(coll['_id'])
    pid = str(post_doc['_id'])

    # Pastikan bookmark utama tersimpan tanpa duplikasi
    _ensure_base_bookmark_exists(current_username, pid)

    # Cek jika sudah menjadi anggota koleksi ini
    existing_item = db.bookmark_collection_items.find_one({
        'collection_id': cid,
        'post_id': pid,
        'owner_id': current_username,
    })
    if existing_item:
        cnt = db.bookmark_collection_items.count_documents({'collection_id': cid, 'owner_id': current_username})
        return jsonify({
            'result': 'success',
            'msg': 'Postingan sudah tersimpan dalam koleksi ini.',
            'added': False,
            'already_in_collection': True,
            'collection_id': cid,
            'post_id': pid,
            'post_count': cnt,
        }), 200

    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        db.bookmark_collection_items.insert_one({
            'collection_id': cid,
            'post_id': pid,
            'owner_id': current_username,
            'created_at': now_iso,
        })
        added_flag = True
        status_code = 201
    except DuplicateKeyError:
        added_flag = False
        status_code = 200

    # Tangani edge case jika koleksi dihapus paralel saat request berjalan
    if not db.bookmark_collections.find_one({'_id': ObjectId(cid), 'owner_id': current_username}):
        db.bookmark_collection_items.delete_many({'collection_id': cid, 'owner_id': current_username})
        return jsonify({'result': 'fail', 'msg': 'Koleksi baru saja dihapus.'}), 404

    cnt = db.bookmark_collection_items.count_documents({'collection_id': cid, 'owner_id': current_username})
    return jsonify({
        'result': 'success',
        'msg': 'Postingan ditambahkan ke koleksi.' if added_flag else 'Postingan sudah ada di koleksi.',
        'added': added_flag,
        'already_in_collection': not added_flag,
        'collection_id': cid,
        'post_id': pid,
        'post_count': cnt,
    }), status_code


@app.route('/api/bookmark-collections/<collection_id>/posts/<post_id>', methods=['DELETE'])
@app.route('/api/bookmark-collections/<collection_id>/posts/<post_id>/remove', methods=['POST'])
def remove_post_from_bookmark_collection_api(collection_id, post_id):
    """Menghapus postingan dari koleksi tertentu tanpa menghapus bookmark utama maupun postingan asli."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    coll, err = _get_owned_collection_or_error(collection_id, current_username)
    if err:
        return err

    if not post_id or not ObjectId.is_valid(post_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    cid = str(coll['_id'])
    pid = str(post_id)
    res = db.bookmark_collection_items.delete_one({
        'collection_id': cid,
        'post_id': pid,
        'owner_id': current_username,
    })
    cnt = db.bookmark_collection_items.count_documents({'collection_id': cid, 'owner_id': current_username})
    return jsonify({
        'result': 'success',
        'msg': 'Postingan dihapus dari koleksi.',
        'removed': getattr(res, 'deleted_count', 0) > 0,
        'collection_id': cid,
        'post_id': pid,
        'post_count': cnt,
    }), 200


@app.route('/api/bookmarks/<post_id>/collections', methods=['PUT', 'POST'])
def sync_post_bookmark_collections_api(post_id):
    """Menyelaraskan keanggotaan koleksi untuk satu postingan milik pengguna (dipakai picker multi-koleksi)."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not post_id or not ObjectId.is_valid(post_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    post_doc = db.posts.find_one({'_id': ObjectId(post_id)})
    if not post_doc:
        return jsonify({'result': 'fail', 'msg': 'Post not found'}), 404
    if not _user_can_access_post(post_doc, current_username):
        return jsonify({'result': 'fail', 'msg': 'Anda tidak memiliki akses ke postingan ini.'}), 403

    json_body = request.get_json(silent=True) if request.is_json else None
    raw_cids = json_body.get('collection_ids') if json_body is not None else request.form.getlist('collection_ids')
    if not isinstance(raw_cids, list):
        return jsonify({'result': 'fail', 'msg': 'collection_ids harus berupa array.'}), 400

    target_cids = []
    seen = set()
    for cid in raw_cids:
        cstr = str(cid or '').strip()
        if not cstr or cstr in seen:
            continue
        if not ObjectId.is_valid(cstr):
            return jsonify({'result': 'fail', 'msg': f'Invalid collection ID: {cstr}'}), 400
        seen.add(cstr)
        target_cids.append(cstr)

    if target_cids:
        owned_docs = list(db.bookmark_collections.find({
            '_id': {'$in': [ObjectId(x) for x in target_cids]},
            'owner_id': current_username,
        }))
        if len(owned_docs) != len(target_cids):
            return jsonify({'result': 'fail', 'msg': 'Satu atau lebih koleksi tidak ditemukan atau bukan milik Anda.'}), 403
        _ensure_base_bookmark_exists(current_username, str(post_doc['_id']))

    pid = str(post_doc['_id'])
    current_items = list(db.bookmark_collection_items.find({'owner_id': current_username, 'post_id': pid}))
    existing_cids = {it.get('collection_id') for it in current_items}
    desired_cids = set(target_cids)

    to_add = desired_cids - existing_cids
    to_remove = existing_cids - desired_cids

    if to_remove:
        db.bookmark_collection_items.delete_many({
            'owner_id': current_username,
            'post_id': pid,
            'collection_id': {'$in': list(to_remove)},
        })

    now_iso = datetime.now(timezone.utc).isoformat()
    for cid in to_add:
        try:
            db.bookmark_collection_items.insert_one({
                'collection_id': cid,
                'post_id': pid,
                'owner_id': current_username,
                'created_at': now_iso,
            })
        except DuplicateKeyError:
            pass

    return jsonify({
        'result': 'success',
        'msg': 'Koleksi bookmark berhasil diperbarui.',
        'post_id': pid,
        'collection_ids': list(desired_cids),
        'is_bookmarked': bool(db.bookmarks.find_one({'username': current_username, 'post_id': pid})),
    }), 200


@app.route('/api/bookmark-collections/<collection_id>/posts', methods=['GET'])
def get_bookmark_collection_posts_api(collection_id):
    """Mengambil postingan di dalam satu koleksi milik pengguna dengan pagination, sorting, & pencarian."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    coll, err = _get_owned_collection_or_error(collection_id, current_username)
    if err:
        return err

    cid = str(coll['_id'])
    cursor = (request.args.get('cursor') or '').strip()
    sort_dir_raw = (request.args.get('sort') or 'newest').strip().lower()
    sort_dir = 1 if sort_dir_raw == 'oldest' else -1
    q_filter = (request.args.get('q') or '').strip().lower()

    limit_raw = (request.args.get('limit') or '20').strip()
    try:
        limit = max(1, min(int(limit_raw), 50))
    except ValueError:
        return jsonify({'result': 'fail', 'msg': 'Invalid limit parameter'}), 400

    base_q = {'collection_id': cid, 'owner_id': current_username}
    if cursor:
        if not ObjectId.is_valid(cursor):
            return jsonify({'result': 'fail', 'msg': 'Invalid cursor parameter'}), 400
        anchor = db.bookmark_collection_items.find_one({'_id': ObjectId(cursor), 'collection_id': cid, 'owner_id': current_username})
        if not anchor:
            return jsonify({'result': 'fail', 'msg': 'Cursor not found'}), 404
        c_date = anchor.get('created_at', '')
        c_id = anchor['_id']
        cmp_op = '$gt' if sort_dir == 1 else '$lt'
        item_q = {
            '$and': [
                base_q,
                {'$or': [
                    {'created_at': {cmp_op: c_date}},
                    {'created_at': c_date, '_id': {cmp_op: c_id}},
                ]},
            ]
        }
    else:
        item_q = base_q

    sort_spec = [('created_at', sort_dir), ('_id', sort_dir)]

    if q_filter:
        # Ketika ada pencarian teks dalam koleksi, evaluasi item dalam urutan bookmark & paginasi hasil yang cocok
        all_items = list(db.bookmark_collection_items.find(item_q).sort(sort_spec).limit(200))
        post_oids = [ObjectId(it['post_id']) for it in all_items if ObjectId.is_valid(it.get('post_id', ''))]
        posts_map = {str(p['_id']): p for p in db.posts.find({'_id': {'$in': post_oids}})}

        valid_posts = []
        stale_item_ids = []
        matched_items = []
        for it in all_items:
            pid = it.get('post_id')
            pdoc = posts_map.get(pid)
            if not pdoc:
                stale_item_ids.append(it['_id'])
                continue
            if not _user_can_access_post(pdoc, current_username):
                continue
            haystack = f"{pdoc.get('comment', '')} {pdoc.get('username', '')} {pdoc.get('profile_name', '')}".lower()
            tags_str = ' '.join(pdoc.get('hashtags') or []).lower()
            if q_filter in haystack or q_filter in tags_str:
                matched_items.append(it)
                valid_posts.append(pdoc)
                if len(valid_posts) >= limit + 1:
                    break

        if stale_item_ids:
            db.bookmark_collection_items.delete_many({'_id': {'$in': stale_item_ids}})

        has_more = len(valid_posts) > limit
        valid_posts = valid_posts[:limit]
        matched_items = matched_items[:limit]
        next_cursor = str(matched_items[-1]['_id']) if (has_more and matched_items) else None
    else:
        item_docs = list(db.bookmark_collection_items.find(item_q).sort(sort_spec).limit(limit + 1))
        has_more = len(item_docs) > limit
        page_items = item_docs[:limit]

        post_oids = [ObjectId(it['post_id']) for it in page_items if ObjectId.is_valid(it.get('post_id', ''))]
        posts_map = {str(p['_id']): p for p in db.posts.find({'_id': {'$in': post_oids}})}

        valid_posts = []
        stale_item_ids = []
        for it in page_items:
            pid = it.get('post_id')
            pdoc = posts_map.get(pid)
            if not pdoc:
                stale_item_ids.append(it['_id'])
                continue
            if not _user_can_access_post(pdoc, current_username):
                continue
            valid_posts.append(pdoc)

        if stale_item_ids:
            db.bookmark_collection_items.delete_many({'_id': {'$in': stale_item_ids}})

        next_cursor = str(page_items[-1]['_id']) if (has_more and page_items) else None

    enriched_posts = enrich_posts_metadata(valid_posts, current_username)
    total_count = db.bookmark_collection_items.count_documents({'collection_id': cid, 'owner_id': current_username})

    return jsonify({
        'result': 'success',
        'collection': _serialize_bookmark_collection(coll, post_count=total_count),
        'posts': enriched_posts,
        'total_count': total_count,
        'has_more': has_more,
        'next_cursor': next_cursor,
    }), 200


# ==========================================
# FEED PERSONALIZATION & CONTENT CONTROLS SUBSYSTEM
# ==========================================

_TOPIC_RE = re.compile(r'^[a-z0-9_]{1,50}$')


def _normalize_topics_list(raw_val, field_label: str) -> list:
    if raw_val is None:
        return []
    if not isinstance(raw_val, list):
        raise ValueError(f'{field_label} harus berupa array string.')
    if len(raw_val) > MAX_FEED_TOPICS_COUNT:
        raise ValueError(f'{field_label} maksimal {MAX_FEED_TOPICS_COUNT} topik.')
    seen = set()
    cleaned = []
    for item in raw_val:
        if not isinstance(item, str):
            raise ValueError(f'Item pada {field_label} harus berupa teks.')
        tag = item.strip().lstrip('#').lower()
        if not tag:
            continue
        if not _TOPIC_RE.match(tag):
            raise ValueError(f'Topik "{item}" tidak valid (gunakan 1-50 huruf, angka, atau underscore).')
        if tag not in seen:
            seen.add(tag)
            cleaned.append(tag)
    return cleaned


def _normalize_keywords_list(raw_val) -> list:
    if raw_val is None:
        return []
    if not isinstance(raw_val, list):
        raise ValueError('muted_keywords harus berupa array string.')
    if len(raw_val) > MAX_FEED_KEYWORDS_COUNT:
        raise ValueError(f'Kata kunci dibisukan maksimal {MAX_FEED_KEYWORDS_COUNT} item.')
    seen = set()
    cleaned = []
    for item in raw_val:
        if not isinstance(item, str):
            raise ValueError('Setiap kata kunci harus berupa teks.')
        kw = re.sub(r'\s+', ' ', item).strip().lower()
        if not kw:
            continue
        if len(kw) < 2 or len(kw) > 60:
            raise ValueError('Setiap kata kunci dibisukan harus 2-60 karakter.')
        if kw not in seen:
            seen.add(kw)
            cleaned.append(kw)
    return cleaned


def _normalize_reduced_accounts(raw_val) -> list:
    if raw_val is None:
        return []
    if not isinstance(raw_val, list):
        raise ValueError('reduced_accounts harus berupa array username.')
    if len(raw_val) > MAX_REDUCED_ACCOUNTS_COUNT:
        raise ValueError(f'Daftar akun yang dikurangi maksimal {MAX_REDUCED_ACCOUNTS_COUNT} akun.')
    seen = set()
    cleaned = []
    for item in raw_val:
        if not isinstance(item, str):
            raise ValueError('Username pada reduced_accounts harus berupa teks.')
        uname = item.strip().lstrip('@').lower()
        if not uname:
            continue
        if not re.match(r'^[a-z0-9_]{3,30}$', uname):
            raise ValueError(f'Username "{item}" tidak valid.')
        if uname not in seen:
            seen.add(uname)
            cleaned.append(uname)
    return cleaned


def _build_feed_preferences_payload(username: str) -> dict:
    prefs = _get_user_feed_preferences(username)
    hidden_cnt = db.feed_feedback.count_documents({'user_id': username, 'feedback_type': 'hide'}) if hasattr(db, 'feed_feedback') else 0
    not_int_cnt = db.feed_feedback.count_documents({'user_id': username, 'feedback_type': 'not_interested'}) if hasattr(db, 'feed_feedback') else 0
    more_cnt = db.feed_feedback.count_documents({'user_id': username, 'feedback_type': 'more_like_this'}) if hasattr(db, 'feed_feedback') else 0
    return {
        'feed_mode': prefs['feed_mode'],
        'preferred_topics': prefs['preferred_topics'],
        'muted_topics': prefs['muted_topics'],
        'muted_keywords': prefs['muted_keywords'],
        'reduced_accounts': prefs['reduced_accounts'],
        'updated_at': prefs['updated_at'],
        'hidden_posts_count': int(hidden_cnt),
        'feedback_counts': {
            'hide': int(hidden_cnt),
            'not_interested': int(not_int_cnt),
            'more_like_this': int(more_cnt),
        },
    }


@app.route('/api/feed/preferences', methods=['GET'])
def get_feed_preferences_api():
    """Mengambil preferensi personalisasi feed privat milik pengguna aktif."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    return jsonify({
        'result': 'success',
        'preferences': _build_feed_preferences_payload(current_username),
    }), 200


@app.route('/api/feed/preferences', methods=['PUT', 'POST'])
def update_feed_preferences_api():
    """Memperbarui atau mereset preferensi feed pengguna (tervalidasi sisi server)."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    json_body = request.get_json(silent=True) if request.is_json else None
    data = json_body if isinstance(json_body, dict) else (request.form.to_dict(flat=True) if request.form else {})

    if data.get('reset') is True or str(data.get('reset') or '').lower() == 'true' or request.args.get('reset') == '1':
        now_iso = datetime.now(timezone.utc).isoformat()
        db.users.update_one(
            {'username': current_username},
            {'$set': {
                'feed_mode': 'following',
                'preferred_topics': [],
                'muted_topics': [],
                'muted_keywords': [],
                'reduced_accounts': [],
                'feed_preferences_updated_at': now_iso,
            }},
        )
        if data.get('clear_feedback') is True and hasattr(db, 'feed_feedback'):
            db.feed_feedback.delete_many({'user_id': current_username})
        return jsonify({
            'result': 'success',
            'msg': 'Preferensi feed telah direset ke pengaturan awal.',
            'preferences': _build_feed_preferences_payload(current_username),
        }), 200

    updates = {}
    if 'feed_mode' in data:
        mode = str(data.get('feed_mode') or '').strip().lower()
        if mode not in VALID_FEED_MODES:
            return jsonify({'result': 'fail', 'msg': 'Mode feed tidak valid. Pilih: following, recommended, atau latest.'}), 400
        updates['feed_mode'] = mode

    try:
        if 'preferred_topics' in data:
            updates['preferred_topics'] = _normalize_topics_list(data.get('preferred_topics'), 'preferred_topics')
        if 'muted_topics' in data:
            updates['muted_topics'] = _normalize_topics_list(data.get('muted_topics'), 'muted_topics')
        if 'muted_keywords' in data:
            updates['muted_keywords'] = _normalize_keywords_list(data.get('muted_keywords'))
        if 'reduced_accounts' in data:
            updates['reduced_accounts'] = _normalize_reduced_accounts(data.get('reduced_accounts'))
    except ValueError as err:
        return jsonify({'result': 'fail', 'msg': str(err)}), 400

    if not updates:
        return jsonify({'result': 'fail', 'msg': 'Tidak ada preferensi valid untuk diperbarui.'}), 400

    updates['feed_preferences_updated_at'] = datetime.now(timezone.utc).isoformat()
    db.users.update_one({'username': current_username}, {'$set': updates})

    return jsonify({
        'result': 'success',
        'msg': 'Preferensi feed berhasil disimpan.',
        'preferences': _build_feed_preferences_payload(current_username),
    }), 200


@app.route('/api/feed/preferences/reset', methods=['POST'])
def reset_feed_preferences_api():
    """Mengembalikan preferensi personalisasi feed pengguna ke default."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    json_body = request.get_json(silent=True) if request.is_json else {}
    now_iso = datetime.now(timezone.utc).isoformat()
    db.users.update_one(
        {'username': current_username},
        {'$set': {
            'feed_mode': 'following',
            'preferred_topics': [],
            'muted_topics': [],
            'muted_keywords': [],
            'reduced_accounts': [],
            'feed_preferences_updated_at': now_iso,
        }},
    )
    if (json_body or {}).get('clear_feedback') is True and hasattr(db, 'feed_feedback'):
        db.feed_feedback.delete_many({'user_id': current_username})

    return jsonify({
        'result': 'success',
        'msg': 'Preferensi personalisasi feed berhasil direset.',
        'preferences': _build_feed_preferences_payload(current_username),
    }), 200


@app.route('/api/feed/posts/<post_id>/feedback', methods=['POST'])
def submit_post_feed_feedback_api(post_id):
    """Mencatat feedback level postingan ('hide', 'not_interested', 'more_like_this') secara idempotent."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not post_id or not ObjectId.is_valid(post_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    post_doc = db.posts.find_one({'_id': ObjectId(post_id)})
    if not post_doc:
        return jsonify({'result': 'fail', 'msg': 'Post not found'}), 404
    if not _user_can_access_post(post_doc, current_username):
        return jsonify({'result': 'fail', 'msg': 'Anda tidak memiliki akses ke postingan ini.'}), 403

    json_body = request.get_json(silent=True) if request.is_json else None
    raw_type = (
        (json_body.get('feedback_type') or json_body.get('type'))
        if json_body is not None else
        (request.form.get('feedback_type') or request.form.get('type'))
    )
    ftype = str(raw_type or '').strip().lower()
    if ftype not in VALID_FEED_FEEDBACK_TYPES:
        return jsonify({'result': 'fail', 'msg': 'Tipe feedback tidak valid. Pilih: hide, not_interested, atau more_like_this.'}), 400

    tags = post_doc.get('hashtags') if isinstance(post_doc.get('hashtags'), list) else extract_hashtags(post_doc.get('comment', ''))
    now_iso = datetime.now(timezone.utc).isoformat()
    pid = str(post_doc['_id'])

    try:
        db.feed_feedback.update_one(
            {'user_id': current_username, 'post_id': pid},
            {
                '$set': {
                    'feedback_type': ftype,
                    'post_author': post_doc.get('username', ''),
                    'post_hashtags': tags,
                    'updated_at': now_iso,
                },
                '$setOnInsert': {
                    'user_id': current_username,
                    'post_id': pid,
                    'created_at': now_iso,
                },
            },
            upsert=True,
        )
    except DuplicateKeyError:
        db.feed_feedback.update_one(
            {'user_id': current_username, 'post_id': pid},
            {'$set': {'feedback_type': ftype, 'updated_at': now_iso}},
        )

    return jsonify({
        'result': 'success',
        'msg': 'Feedback postingan disimpan.',
        'post_id': pid,
        'feedback_type': ftype,
        'hidden': ftype == 'hide',
    }), 200


@app.route('/api/feed/posts/<post_id>/feedback', methods=['DELETE'])
def remove_post_feed_feedback_api(post_id):
    """Membatalkan (Undo) feedback postingan milik pengguna aktif."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not post_id or not ObjectId.is_valid(post_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    res = db.feed_feedback.delete_one({'user_id': current_username, 'post_id': str(post_id)})
    return jsonify({
        'result': 'success',
        'msg': 'Feedback postingan dibatalkan.',
        'post_id': str(post_id),
        'removed': getattr(res, 'deleted_count', 0) > 0,
    }), 200


@app.route('/api/feed/hidden-posts', methods=['GET'])
def list_hidden_feed_posts_api():
    """Mengambil daftar postingan yang disembunyikan oleh pengguna aktif untuk ditinjau/dipulihkan."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not hasattr(db, 'feed_feedback'):
        return jsonify({'result': 'success', 'hidden_posts': [], 'total': 0}), 200

    fb_docs = list(db.feed_feedback.find({
        'user_id': current_username,
        'feedback_type': 'hide',
    }).sort([('updated_at', -1), ('_id', -1)]).limit(50))

    post_oids = [ObjectId(fb['post_id']) for fb in fb_docs if ObjectId.is_valid(fb.get('post_id', ''))]
    posts_map = {str(p['_id']): p for p in db.posts.find({'_id': {'$in': post_oids}})}

    items = []
    stale_fb_ids = []
    for fb in fb_docs:
        pid = fb.get('post_id')
        pdoc = posts_map.get(pid)
        if not pdoc:
            stale_fb_ids.append(fb['_id'])
            continue
        accessible = _user_can_access_post(pdoc, current_username)
        items.append({
            'post_id': pid,
            'author': pdoc.get('username') if accessible else fb.get('post_author', ''),
            'snippet': ((pdoc.get('comment') or '')[:120] if accessible else 'Postingan saat ini tidak tersedia (privat/diblokir).'),
            'hidden_at': fb.get('updated_at') or fb.get('created_at', ''),
            'accessible': accessible,
        })

    if stale_fb_ids:
        db.feed_feedback.delete_many({'_id': {'$in': stale_fb_ids}})

    return jsonify({
        'result': 'success',
        'hidden_posts': items,
        'total': len(items),
    }), 200


@app.route('/api/feed/hidden-posts/<post_id>', methods=['DELETE'])
def unhide_feed_post_api(post_id):
    """Memulihkan satu postingan yang sebelumnya disembunyikan oleh pengguna aktif."""
    payload = get_current_user_from_token()
    if not payload:
        return jsonify({'result': 'fail', 'msg': 'Authentication required'}), 401

    current_username = payload.get('id')
    if not post_id or not ObjectId.is_valid(post_id):
        return jsonify({'result': 'fail', 'msg': 'Invalid post ID format'}), 400

    res = db.feed_feedback.delete_one({
        'user_id': current_username,
        'post_id': str(post_id),
        'feedback_type': 'hide',
    })
    return jsonify({
        'result': 'success',
        'msg': 'Postingan dikembalikan ke feed Anda.',
        'post_id': str(post_id),
        'restored': getattr(res, 'deleted_count', 0) > 0,
    }), 200


if __name__ == "__main__":
    app.run('0.0.0.0', port=5000, debug=True)
