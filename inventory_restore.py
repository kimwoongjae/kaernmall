"""Restore inventory snapshots selected from one backup folder."""
import csv
import io
import json
from pathlib import Path

import database

ITEM_FIELDS = ("item_number", "customer_name", "memo", "location_code", "status",
               "worker", "bundle_id", "created_at", "updated_at")
HISTORY_FIELDS = ("item_number", "group_number", "status", "recorded_at", "source_filename")
MAX_FILE = 100 * 1024 * 1024


def read_backup(files):
    selected = {}
    allowed = {"재고조회.jsonl", "재고조회.csv", "현재상태이력.csv", "현재상태_원본.txt"}
    for file in files:
        name = Path(file.filename.replace("\\", "/")).name
        if name not in allowed or name in selected:
            raise ValueError("한 백업 폴더의 재고조회 백업 파일만 중복 없이 선택해주세요.")
        content = file.read(MAX_FILE + 1)
        if len(content) > MAX_FILE:
            raise ValueError("백업 파일 하나의 크기는 100MB 이하여야 합니다.")
        selected[name] = content
    if "재고조회.jsonl" in selected:
        items = [json.loads(line) for line in selected["재고조회.jsonl"].decode("utf-8-sig").splitlines() if line.strip()]
    elif "재고조회.csv" in selected:
        items = list(csv.DictReader(io.StringIO(selected["재고조회.csv"].decode("utf-8-sig"), newline="")))
        for item in items:
            for key, value in item.items():
                if isinstance(value, str) and len(value) > 1 and value[0] == "'" and value[1:].lstrip().startswith(("=", "+", "-", "@")):
                    item[key] = value[1:]
    else:
        raise ValueError("재고조회.jsonl 또는 재고조회.csv가 필요합니다.")
    seen = set()
    for item in items:
        if not isinstance(item, dict) or not str(item.get("item_number") or "").strip():
            raise ValueError("접수번호가 없는 재고 행이 있습니다.")
        number = str(item["item_number"]).strip()
        if number in seen:
            raise ValueError("중복 접수번호가 있습니다: " + number)
        seen.add(number)
        if any(isinstance(value, (dict, list)) for value in item.values()):
            raise ValueError("재고 행 형식이 올바르지 않습니다.")
        item["item_number"] = number
    history = []
    if "현재상태이력.csv" in selected:
        reader = csv.DictReader(io.StringIO(selected["현재상태이력.csv"].decode("utf-8-sig"), newline=""))
        if not set(HISTORY_FIELDS).issubset(reader.fieldnames or []):
            raise ValueError("현재상태이력 파일 형식이 올바르지 않습니다.")
        history = list(reader)
    raw = selected.get("현재상태_원본.txt")
    raw_count = 0
    if raw is not None:
        reader = csv.reader(io.StringIO(raw.decode("utf-8-sig"), newline=""), delimiter="\t", strict=True)
        headers = next(reader, [])
        if not {"고유번호", "상태"}.issubset({header.strip() for header in headers}):
            raise ValueError("현재상태 원본에 고유번호와 상태 열이 필요합니다.")
        raw_count = sum(1 for row in reader if row)
    return items, history, raw, raw_count


def restore_backup(items, history, raw, raw_count, *, apply=False, overwrite=False, restore_deleted=False,
                   replace_status=False):
    conn = database.get_connection()
    counts = {"inserted": 0, "updated": 0, "skipped": 0, "deleted_skipped": 0, "history_added": 0}
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE" if apply else "BEGIN")
            for item in items:
                number = item["item_number"]
                existing = conn.execute("SELECT * FROM items WHERE item_number = ?", (number,)).fetchone()
                deleted = conn.execute("SELECT 1 FROM deleted_items WHERE item_number = ?", (number,)).fetchone()
                if not existing and deleted and not restore_deleted:
                    counts["deleted_skipped"] += 1
                    continue
                if existing and not overwrite:
                    counts["skipped"] += 1
                    continue
                values = {
                    "item_number": number, "customer_name": item.get("customer_name") or "고객",
                    "memo": item.get("memo") or "", "location_code": item.get("location_code") or "",
                    "status": item.get("status") or "보관중", "worker": item.get("worker") or "작업자",
                    "bundle_id": item.get("bundle_id") or None,
                    "created_at": item.get("created_at") or database.local_now_str(),
                    "updated_at": item.get("updated_at") or database.local_now_str(),
                }
                counts["updated" if existing else "inserted"] += 1
                if not apply:
                    continue
                loc = str(values["location_code"]).strip().upper()
                values["location_code"] = loc
                if loc:
                    name, zone = database.parse_location_name(loc)
                    conn.execute("INSERT OR IGNORE INTO locations (code, name, zone) VALUES (?, ?, ?)", (loc, name, zone))
                if existing:
                    fields = ITEM_FIELDS[1:]
                    conn.execute("UPDATE items SET " + ", ".join(f"{field} = ?" for field in fields) +
                                 " WHERE item_number = ?", [values[field] for field in fields] + [number])
                else:
                    conn.execute("INSERT INTO items (" + ", ".join(ITEM_FIELDS) + ") VALUES (" +
                                 ",".join("?" for _ in ITEM_FIELDS) + ")", [values[field] for field in ITEM_FIELDS])
                    if deleted:
                        conn.execute("DELETE FROM deleted_items WHERE item_number = ?", (number,))
            history_keys = set()
            for row in history:
                values = tuple(str(row.get(field) or "") for field in HISTORY_FIELDS)
                if not values[0] or values in history_keys:
                    continue
                history_keys.add(values)
                exists = conn.execute(
                    "SELECT 1 FROM item_status_history WHERE item_number = ? AND group_number = ? "
                    "AND status = ? AND recorded_at = ? AND source_filename = ?", values
                ).fetchone()
                if not exists:
                    counts["history_added"] += 1
                    if apply:
                        conn.execute("INSERT INTO item_status_history (" + ", ".join(HISTORY_FIELDS) +
                                     ") VALUES (?,?,?,?,?)", values)
            if apply and replace_status and raw is not None:
                conn.execute(
                    "INSERT OR REPLACE INTO international_shipping_upload (id, filename, content, uploaded_at, row_count) "
                    "VALUES (1, ?, ?, ?, ?)",
                    ("현재상태_원본.txt", raw, database.local_now_str(), raw_count)
                )
        return counts
    finally:
        conn.close()
