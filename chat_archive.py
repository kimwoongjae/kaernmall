"""Filesystem copies of chat attachments and room transcripts."""
import logging
import os
import re
import shutil
import uuid
from pathlib import Path

import database

log = logging.getLogger(__name__)
PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif", ".heic", ".heif"}


def chat_root():
    configured = os.environ.get("KAERU_CHAT_UPLOAD_DIR", "").strip()
    if configured:
        return Path(configured)
    if os.name == "nt":
        return Path(r"C:\KaeruChatFiles")
    return Path(database.DB_PATH).resolve().parent / "chat_files"


def is_photo(name, content_type=""):
    return Path(name).suffix.lower() in PHOTO_EXTENSIONS


def safe_room_name(name):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name)).strip(" .")[:100].rstrip(" .")
    if not name or name.upper().split(".")[0] in {
        "CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))
    }:
        name = "채팅방_" + (name or "이름없음")
    return name


def room_folders(rooms):
    used = set()
    result = {}
    for room in rooms:
        base = safe_room_name(room["name"])
        name = base
        if name.casefold() in used:
            name = f"{base} ({room['id']})"
        while name.casefold() in used:
            name += "_"
        used.add(name.casefold())
        result[room["id"]] = name
    return result


def export_rooms(room_id=None):
    """Serialize snapshot writers with SQLite; replace each text file atomically."""
    conn = database.get_connection()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            rooms = conn.execute("SELECT id, name FROM chat_rooms ORDER BY id").fetchall()
            folders = room_folders(rooms)
            for room in rooms:
                if room_id is not None and room["id"] != room_id:
                    continue
                folder = chat_root() / "채팅방" / folders[room["id"]]
                folder.mkdir(parents=True, exist_ok=True)
                temporary = folder / f".대화_{uuid.uuid4().hex}.tmp"
                try:
                    with temporary.open("w", encoding="utf-8-sig", newline="\n") as output:
                        output.write(f"채팅방: {room['name']}\n\n")
                        messages = conn.execute(
                            "SELECT id, worker, message, created_at, source FROM chat_messages "
                            "WHERE room_id = ? ORDER BY created_at, id", (room["id"],)
                        )
                        for message in messages:
                            output.write(f"[{message['created_at']}] {message['worker']} ({message['source']})\n")
                            if message["message"]:
                                output.write(message["message"] + "\n")
                            for attachment in conn.execute(
                                "SELECT original_name, stored_name FROM chat_attachments WHERE message_id = ? ORDER BY id",
                                (message["id"],)
                            ):
                                output.write(f"[첨부] {attachment['original_name']} | {attachment['stored_name']}\n")
                            output.write("\n")
                    os.replace(temporary, folder / "대화.txt")
                finally:
                    temporary.unlink(missing_ok=True)
    finally:
        conn.close()


def refresh_archive(room_id=None):
    try:
        export_rooms(room_id)
    except Exception:
        log.exception("채팅방 텍스트 백업 실패")


def migrate_photos():
    """Copy legacy photos before updating their DB paths. Keep originals intact."""
    root = chat_root().resolve()
    conn = database.get_connection()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("SELECT id, original_name, stored_name, content_type FROM chat_attachments").fetchall()
            for row in rows:
                stored = Path(row["stored_name"])
                if not is_photo(row["original_name"]) or stored.parts[0] == "사진":
                    continue
                source = (root / stored).resolve()
                if root not in source.parents or not source.is_file():
                    continue
                relative = Path("사진") / stored
                destination = (root / relative).resolve()
                if root not in destination.parents:
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.exists():
                    relative = relative.with_name(f"{uuid.uuid4().hex}_{stored.name}")
                    destination = root / relative
                shutil.copy2(source, destination)
                conn.execute("UPDATE chat_attachments SET stored_name = ? WHERE id = ?",
                             (relative.as_posix(), row["id"]))
    finally:
        conn.close()


def initialize_archive():
    try:
        migrate_photos()
    except Exception:
        log.exception("기존 채팅 사진 정리 실패")
    refresh_archive()
