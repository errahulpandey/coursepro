"""File uploads (covers, avatars, lesson attachments, assignment submissions) and serving them."""
import os
import uuid

from flask import Blueprint, abort, request, send_from_directory
from werkzeug.utils import secure_filename

from .db import UPLOAD_DIR
from .utils import current_user, is_staff, one, scope_ids

bp = Blueprint("media", __name__, url_prefix="/media")

IMAGE_EXT = {"png", "jpg", "jpeg", "gif", "webp"}
DOC_EXT = IMAGE_EXT | {"pdf", "doc", "docx", "ppt", "pptx", "xls", "xlsx", "csv", "txt", "md",
                       "zip", "py", "ipynb", "java", "c", "cpp", "js", "html", "css", "sql"}
VIDEO_EXT = {"mp4", "webm", "ogv", "ogg", "mov", "m4v"}
NOTES_EXT = {"pdf", "doc", "docx", "ppt", "pptx", "txt", "md", "odt", "odp"}
KINDS = {"covers": IMAGE_EXT, "avatars": IMAGE_EXT, "lessons": DOC_EXT, "submissions": DOC_EXT,
         "videos": VIDEO_EXT, "notes": NOTES_EXT}
MB = 1024 * 1024
LIMITS = {"covers": 5 * MB, "avatars": 5 * MB, "videos": 500 * MB}  # everything else: 20 MB
VIDEO_MIME = {"mp4": "video/mp4", "m4v": "video/mp4", "mov": "video/quicktime", "webm": "video/webm",
              "ogv": "video/ogg", "ogg": "video/ogg"}


def limit_for(kind):
    return LIMITS.get(kind, 20 * MB)


def save_upload(file, kind):
    """Validate and store an uploaded file. Returns (stored_name, original_name, size) or raises ValueError."""
    if not file or not file.filename:
        return None
    original = secure_filename(file.filename) or "file"
    ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
    if ext not in KINDS[kind]:
        allowed = ", ".join(sorted(KINDS[kind]))
        raise ValueError(f"File type .{ext or '?'} is not allowed. Allowed: {allowed}")
    stored = f"{uuid.uuid4().hex}.{ext}"
    folder = os.path.join(UPLOAD_DIR, kind)
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, stored)
    file.save(path)
    size = os.path.getsize(path)
    if size > limit_for(kind):
        os.remove(path)
        raise ValueError(f"{original} is too large ({size // MB} MB). The limit is {limit_for(kind) // MB} MB.")
    return stored, original, size


def delete_upload(kind, stored):
    if stored:
        try:
            os.remove(os.path.join(UPLOAD_DIR, kind, os.path.basename(stored)))
        except OSError:
            pass


def _can_read_lesson_file(name):
    row = one("""SELECT m.course_id FROM lesson_files f JOIN lessons l ON l.id = f.lesson_id
                 JOIN modules m ON m.id = l.module_id WHERE f.file_path = ?""", (name,))
    if not row:
        return False
    if is_staff():
        ids = scope_ids()
        return ids is None or row["course_id"] in ids
    user = current_user()
    return bool(user and user["student_id"] and one(
        "SELECT 1 FROM enrollments WHERE student_id = ? AND course_id = ? AND status != 'Dropped'",
        (user["student_id"], row["course_id"])))


def _can_read_lesson_media(kind, name):
    col = "video_path" if kind == "videos" else "notes_path"
    row = one(f"""SELECT l.is_preview, m.course_id FROM lessons l JOIN modules m ON m.id = l.module_id
                  WHERE l.{col} = ?""", (name,))
    if not row:
        return False
    if row["is_preview"]:
        return True  # free-preview lessons are public
    if is_staff():
        ids = scope_ids()
        return ids is None or row["course_id"] in ids
    user = current_user()
    return bool(user and user["student_id"] and one(
        "SELECT 1 FROM enrollments WHERE student_id = ? AND course_id = ? AND status != 'Dropped'",
        (user["student_id"], row["course_id"])))


def _can_read_submission(name):
    row = one("""SELECT e.student_id, a.course_id FROM submissions s JOIN enrollments e ON e.id = s.enrollment_id
                 JOIN assignments a ON a.id = s.assignment_id WHERE s.file_path = ?""", (name,))
    if not row:
        return False
    if is_staff():
        ids = scope_ids()
        return ids is None or row["course_id"] in ids
    user = current_user()
    return bool(user and user["student_id"] == row["student_id"])


@bp.route("/<kind>/<name>")
def serve(kind, name):
    if kind not in KINDS or name != os.path.basename(name):
        abort(404)
    if kind == "lessons" and not _can_read_lesson_file(name):
        abort(403 if current_user() else 404)
    if kind == "submissions" and not _can_read_submission(name):
        abort(403 if current_user() else 404)
    if kind in ("videos", "notes") and not _can_read_lesson_media(kind, name):
        abort(403 if current_user() else 404)
    if kind == "videos":
        # streamed inline; send_from_directory answers HTTP Range requests so seeking works
        return send_from_directory(os.path.join(UPLOAD_DIR, kind), name, max_age=0, conditional=True,
                                   mimetype=VIDEO_MIME.get(name.rsplit(".", 1)[-1].lower()))
    if kind == "notes":
        r = one("SELECT notes_name FROM lessons WHERE notes_path = ?", (name,))
        return send_from_directory(os.path.join(UPLOAD_DIR, kind), name, max_age=0,
                                   download_name=r["notes_name"] if r else None,
                                   as_attachment=not name.lower().endswith(".pdf") or request.args.get("download") == "1")
    download_name = None
    if kind == "lessons":
        r = one("SELECT file_name FROM lesson_files WHERE file_path = ?", (name,))
        download_name = r["file_name"] if r else None
    elif kind == "submissions":
        r = one("SELECT file_name FROM submissions WHERE file_path = ?", (name,))
        download_name = r["file_name"] if r else None
    return send_from_directory(os.path.join(UPLOAD_DIR, kind), name, download_name=download_name,
                               as_attachment=kind in ("lessons", "submissions") and name.rsplit(".", 1)[-1] not in IMAGE_EXT | {"pdf"},
                               max_age=86400 if kind in ("covers", "avatars") else 0)
