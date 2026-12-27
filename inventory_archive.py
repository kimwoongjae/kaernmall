"""Periodic, consistent exports of the full inventory view."""
import csv
import datetime
import io
import json
import logging
import os
import threading
import time
import uuid

import chat_archive
import database

log = logging.getLogger(__name__)
INTERVAL = 6 * 60 * 60
_lock = threading.Lock()
_started = False


def _write_csv(path, fields, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            # Prevent spreadsheet formulas when opening user-entered text.
            safe = {key: ("'" + value if isinstance(value, str) and
                           value.lstrip().startswith(("=", "+", "-", "@")) else value)
                    for key, value in row.items()}
            writer.writerow(safe)


def _shipping_status(content):
    if not content:
        return {}
    parsed = csv.reader(io.StringIO(content.decode("utf-8-sig"), newline=""), delimiter="\t")
    headers = next(parsed, [])
    number = next((i for i, name in enumerate(headers) if name.strip() == "고유번호"), None)
    status = next((i for i, name in enumerate(headers) if name.strip() == "상태"), None)
    if number is None or status is None:
        return {}
    result = {}
    for row in parsed:
        if len(row) > max(number, status):
            result[row[number].strip()] = row[status].strip()
    return result


def export_inventory(label=""):
    """Export all statuses without applying the web page's default filters."""
    conn = database.get_connection()
    try:
        with conn:
            conn.execute("BEGIN")
            cursor = conn.execute("SELECT * FROM items ORDER BY updated_at DESC, item_number DESC")
            fields = [column[0] for column in cursor.description] + ["international_status"]
            items = [dict(row) for row in cursor]
            upload = conn.execute("SELECT * FROM international_shipping_upload WHERE id = 1").fetchone()
            raw = bytes(upload["content"]) if upload else b""
            try:
                statuses = _shipping_status(raw)
            except (UnicodeDecodeError, csv.Error):
                log.exception("현재상태 원본 해석 실패, 원본은 그대로 저장합니다")
                statuses = {}
            for item in items:
                item["international_status"] = statuses.get(str(item["item_number"]).strip(), "")
            history_cursor = conn.execute("SELECT * FROM item_status_history ORDER BY id")
            history_fields = [column[0] for column in history_cursor.description]
            history = [dict(row) for row in history_cursor]
    finally:
        conn.close()

    root = chat_archive.chat_root() / "재고조회"
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now(database.APP_TIMEZONE).strftime("%Y-%m-%d_%H%M%S")
    name = (label + "_" if label else "") + stamp + "_" + uuid.uuid4().hex[:8]
    temporary = root / ("." + name + ".tmp")
    temporary.mkdir()
    _write_csv(temporary / "재고조회.csv", fields, items)
    with (temporary / "재고조회.jsonl").open("w", encoding="utf-8") as file:
        for item in items:
            file.write(json.dumps(item, ensure_ascii=False) + "\n")
    _write_csv(temporary / "현재상태이력.csv", history_fields, history)
    if upload:
        (temporary / "현재상태_원본.txt").write_bytes(raw)
    os.replace(temporary, root / name)
    log.info("재고조회 전체 저장 완료 %s (%s건)", root / name, len(items))


def _claim():
    conn = database.get_connection()
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            values = {row["key"]: row["value"] for row in conn.execute(
                "SELECT key, value FROM app_meta WHERE key IN ('inventory_archive_last', 'inventory_archive_lease')"
            )}
            if now - float(values.get("inventory_archive_last", "0")) < INTERVAL:
                return False
            if float(values.get("inventory_archive_lease", "0")) > now:
                return False
            conn.execute("INSERT OR REPLACE INTO app_meta (key, value) VALUES ('inventory_archive_lease', ?)",
                         (str(now + 3600),))
            return True
    finally:
        conn.close()


def _finish(success):
    conn = database.get_connection()
    try:
        with conn:
            if success:
                conn.execute("INSERT OR REPLACE INTO app_meta (key, value) VALUES ('inventory_archive_last', ?)",
                             (str(time.time()),))
            conn.execute("DELETE FROM app_meta WHERE key = 'inventory_archive_lease'")
    finally:
        conn.close()


def _run():
    while True:
        claimed = False
        try:
            claimed = _claim()
            if claimed:
                export_inventory()
                _finish(True)
                claimed = False
        except Exception:
            log.exception("재고조회 자동 저장 실패")
            if claimed:
                try:
                    _finish(False)
                except Exception:
                    log.exception("재고조회 저장 상태 갱신 실패")
        time.sleep(60)


def start_inventory_archive():
    global _started
    with _lock:
        if not _started:
            threading.Thread(target=_run, daemon=True, name="inventory-archive").start()
            _started = True
