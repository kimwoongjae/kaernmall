import sqlite3
import os
import re
import datetime
from zoneinfo import ZoneInfo


APP_TIMEZONE = ZoneInfo("Asia/Seoul")


def local_now_str():
    """Return the current Korea/Japan time in the database's existing text format."""
    return datetime.datetime.now(APP_TIMEZONE).strftime("%Y-%m-%d %H:%M:%S")

DB_PATH = os.environ.get(
    "WAREHOUSE_DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "warehouse.db"),
)

def parse_location_name(code):
    """새 위치 코드 A-1-1-1: A열, 1번 단스, 1층, 1번 박스."""
    code_clean = code.strip().upper()
    if code_clean.startswith("LOC:"):
        code_clean = code_clean[4:].strip()

    special = re.fullmatch(r'^(SS|S)(\d+)-(\d+)$', code_clean)
    if special:
        aisle, group_num, box_num = special.groups()
        return f"{aisle}열 박스 {int(group_num)}-{int(box_num)}", f"{aisle}열"

    m = re.fullmatch(r'^([A-Z0-9]+)-(\d+)-(\d+)-(\d+)$', code_clean)
    if m:
        aisle, rack, floor, box = m.groups()
        return f"{aisle}열 {rack}번 단스 {floor}층 ({int(box)}번 박스)", f"{aisle}열"

    # 압축형 구형 코드는 데이터 호환을 위해 읽습니다.
    m = re.fullmatch(r'^([A-Z0-9]+)-(\d{3,4})$', code_clean)
    if m:
        digits = m.group(2)[-3:]
        return f"{m.group(1)}열 {digits[0]}번 단스 {digits[1]}층 ({int(digits[2])}번 박스)", f"{m.group(1)}열"

    if "-" in code_clean:
        z = code_clean.split("-")[0]
        return code_clean, f"{z}구역"

    return code_clean, "기타"

def location_zone_code(code):
    """Return the aisle identifier for standard and S/SS box-only codes."""
    code_clean = str(code or "").strip().upper()
    special = re.fullmatch(r"^(SS|S)\d+-\d+$", code_clean)
    if special:
        return special.group(1)
    if "-" in code_clean:
        return code_clean.split("-", 1)[0]
    return ""


def display_location_code(code):
    """Show standard location codes compactly; preserve S/SS box-only codes."""
    code_clean = str(code or "").strip().upper()
    if re.fullmatch(r"^(SS|S)\d+-\d+$", code_clean):
        return code_clean
    match = re.fullmatch(r"([A-Z0-9]+)-(\d+)-(\d+)-(\d+)", code_clean)
    if match:
        aisle, rack, floor, box = match.groups()
        display = f"{aisle}{int(rack)}-{int(floor)}"
        if int(box) != 0:
            display += f"-{int(box)}"
        return display
    match = re.fullmatch(r"([A-Z0-9]+)-(\d{3,4})", code_clean)
    if match:
        digits = match.group(2)[-3:]
        display = f"{match.group(1)}{int(digits[0])}-{int(digits[1])}"
        if int(digits[2]) != 0:
            display += f"-{int(digits[2])}"
        return display
    return code_clean


def get_connection():
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_connection()
    with conn:
        # 1. 자리(로케이션) 테이블
        conn.execute("""
            CREATE TABLE IF NOT EXISTS locations (
                code TEXT PRIMARY KEY,
                name TEXT,
                zone TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # 2. 입고 상품 및 자리 매핑 테이블
        conn.execute("""
            CREATE TABLE IF NOT EXISTS items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_number TEXT NOT NULL UNIQUE,
                customer_name TEXT NOT NULL,
                memo TEXT NOT NULL DEFAULT '',
                location_code TEXT NOT NULL,
                status TEXT DEFAULT '보관중',
                worker TEXT DEFAULT '작업자',
                bundle_id TEXT DEFAULT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (location_code) REFERENCES locations(code)
            )
        """)

        # 기존 DB 마이그레이션: bundle_id 컬럼이 없으면 추가
        try:
            conn.execute("SELECT bundle_id FROM items LIMIT 1")
        except Exception:
            conn.execute("ALTER TABLE items ADD COLUMN bundle_id TEXT DEFAULT NULL")
        try:
            conn.execute("SELECT memo FROM items LIMIT 1")
        except Exception:
            conn.execute("ALTER TABLE items ADD COLUMN memo TEXT NOT NULL DEFAULT ''")

        # 3. 스캔 및 이력 로그 테이블
        conn.execute("""
            CREATE TABLE IF NOT EXISTS scan_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_number TEXT,
                customer_name TEXT,
                location_code TEXT,
                action TEXT,
                worker TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS app_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS location_aliases (
                alias_code TEXT PRIMARY KEY,
                location_code TEXT NOT NULL
            )
        """)

        # 삭제한 재고를 다른 기기의 로컬 백업이 다시 복원하지 않도록 기록합니다.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS deleted_items (
                item_number TEXT PRIMARY KEY,
                deleted_at TEXT NOT NULL,
                deleted_by TEXT DEFAULT '관리자'
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS inventory_audits (
                audit_id TEXT PRIMARY KEY,
                worker TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT '진행중',
                started_at TEXT NOT NULL,
                ended_at TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS inventory_audit_expected (
                audit_id TEXT NOT NULL,
                item_number TEXT NOT NULL,
                location_code TEXT NOT NULL,
                PRIMARY KEY (audit_id, item_number),
                FOREIGN KEY (audit_id) REFERENCES inventory_audits(audit_id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS inventory_audit_scans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                audit_id TEXT NOT NULL,
                item_number TEXT NOT NULL,
                location_code TEXT NOT NULL,
                worker TEXT NOT NULL,
                scanned_at TEXT NOT NULL,
                FOREIGN KEY (audit_id) REFERENCES inventory_audits(audit_id) ON DELETE CASCADE
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_inventory_audit_scans_audit_item ON inventory_audit_scans(audit_id, item_number, id)")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS outbound_ready (
                group_number TEXT PRIMARY KEY,
                updated_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT '보관'
            )
        """)
        outbound_columns = {row[1] for row in conn.execute("PRAGMA table_info(outbound_ready)").fetchall()}
        if "status" not in outbound_columns:
            conn.execute("ALTER TABLE outbound_ready ADD COLUMN status TEXT NOT NULL DEFAULT '보관'")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS outbound_shipments (
                group_number TEXT PRIMARY KEY,
                shipped_at TEXT NOT NULL,
                item_count INTEGER NOT NULL DEFAULT 0
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS international_shipping_upload (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                filename TEXT NOT NULL,
                content BLOB NOT NULL,
                uploaded_at TEXT NOT NULL,
                row_count INTEGER NOT NULL
            )
        """)

        # 현재상태 TXT 업로드에서 접수번호별 상태 변경 이력을 보존합니다.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS item_status_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                item_number TEXT NOT NULL,
                group_number TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                recorded_at TEXT NOT NULL,
                source_filename TEXT NOT NULL DEFAULT ''
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_item_status_history_item_id ON item_status_history(item_number, id)")

        conn.execute("""
            CREATE TABLE IF NOT EXISTS chat_rooms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        conn.execute(
            "INSERT OR IGNORE INTO chat_rooms (id, name, created_at) VALUES (1, ?, ?)",
            ("업무 채팅", local_now_str()),
        )
        conn.execute("""
            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                worker TEXT NOT NULL,
                message TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'chat',
                reply_to_id INTEGER,
                room_id INTEGER NOT NULL DEFAULT 1
            )
        """)
        chat_message_columns = {row["name"] for row in conn.execute("PRAGMA table_info(chat_messages)").fetchall()}
        if "reply_to_id" not in chat_message_columns:
            conn.execute("ALTER TABLE chat_messages ADD COLUMN reply_to_id INTEGER")
        if "room_id" not in chat_message_columns:
            conn.execute("ALTER TABLE chat_messages ADD COLUMN room_id INTEGER NOT NULL DEFAULT 1")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_chat_messages_id ON chat_messages(id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_chat_messages_created ON chat_messages(created_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_chat_messages_room_id ON chat_messages(room_id, id)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS chat_workers (
                name TEXT PRIMARY KEY,
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS chat_attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id INTEGER NOT NULL,
                original_name TEXT NOT NULL,
                stored_name TEXT NOT NULL UNIQUE,
                content_type TEXT NOT NULL DEFAULT 'application/octet-stream',
                size_bytes INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (message_id) REFERENCES chat_messages(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS chat_reactions (
                message_id INTEGER NOT NULL,
                worker TEXT NOT NULL,
                reaction TEXT NOT NULL DEFAULT 'OK',
                created_at TEXT NOT NULL,
                PRIMARY KEY (message_id, worker, reaction),
                FOREIGN KEY (message_id) REFERENCES chat_messages(id) ON DELETE CASCADE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS chat_imports (
                content_hash TEXT PRIMARY KEY,
                source_name TEXT NOT NULL,
                imported_at TEXT NOT NULL,
                message_count INTEGER NOT NULL DEFAULT 0
            )
        """)

        # 작업자별로 독립된 피킹 그룹 목록을 저장합니다.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS picking_groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                worker TEXT NOT NULL,
                group_number TEXT NOT NULL,
                added_at TEXT NOT NULL,
                UNIQUE(worker, group_number)
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_picking_groups_worker_id ON picking_groups(worker, id)")

        # 피킹 완료 표시를 작업자와 상품별로 서버에 저장합니다.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS picking_checks (
                worker TEXT NOT NULL,
                group_number TEXT NOT NULL,
                item_number TEXT NOT NULL,
                checked_at TEXT NOT NULL,
                PRIMARY KEY(worker, group_number, item_number)
            )
        """)

        # 기존 4자리(1000번대 포함) 코드를 3자리로 옮깁니다.
        # 원래 QR 라벨을 계속 스캔할 수 있도록 예전 코드는 별칭으로 남깁니다.
        migrated = conn.execute(
            "SELECT value FROM app_meta WHERE key = 'location_codes_without_row_migrated'"
        ).fetchone()
        if not migrated:
            legacy_locations = conn.execute(
                "SELECT code FROM locations WHERE code LIKE '%-%'"
            ).fetchall()
            for legacy in legacy_locations:
                old_code = str(legacy["code"]).strip().upper()
                match = re.fullmatch(r"([A-Z0-9]+)-(\d)(\d)(\d)(\d)", old_code)
                if not match:
                    continue
                zone, _row, rack, floor, box = match.groups()
                new_code = f"{zone}-{rack}{floor}{box}"
                new_name, new_zone = parse_location_name(new_code)
                conn.execute(
                    "INSERT OR IGNORE INTO locations (code, name, zone) VALUES (?, ?, ?)",
                    (new_code, new_name, new_zone),
                )
                conn.execute(
                    "UPDATE items SET location_code = ? WHERE location_code = ?",
                    (new_code, old_code),
                )
                conn.execute(
                    "UPDATE scan_logs SET location_code = ? WHERE location_code = ?",
                    (new_code, old_code),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO location_aliases (alias_code, location_code) VALUES (?, ?)",
                    (old_code, new_code),
                )
                conn.execute("DELETE FROM locations WHERE code = ?", (old_code,))
            conn.execute(
                "INSERT OR REPLACE INTO app_meta (key, value) VALUES ('location_codes_without_row_migrated', '1')"
            )

        # 압축 코드(A-110)를 구분 코드(A-1-1-0)로 바꿉니다.
        # 재고와 이력은 새 코드로 연결하고, 기존 QR 코드는 alias로 계속 인식합니다.
        explicit_migrated = conn.execute(
            "SELECT value FROM app_meta WHERE key = 'location_codes_explicit_segments_migrated'"
        ).fetchone()
        if not explicit_migrated:
            old_rows = conn.execute("SELECT code FROM locations").fetchall()
            for row in old_rows:
                old_code = str(row["code"]).strip().upper()
                match = re.fullmatch(r"([A-Z0-9]+)-(\d{3,4})", old_code)
                if not match:
                    continue
                aisle, digits = match.groups()
                digits = digits[-3:]
                new_code = f"{aisle}-{digits[0]}-{digits[1]}-{digits[2]}"
                new_name, new_zone = parse_location_name(new_code)
                conn.execute(
                    "INSERT OR IGNORE INTO locations (code, name, zone) VALUES (?, ?, ?)",
                    (new_code, new_name, new_zone),
                )
                conn.execute("UPDATE locations SET name = ?, zone = ? WHERE code = ?", (new_name, new_zone, new_code))
                conn.execute("UPDATE items SET location_code = ? WHERE location_code = ?", (new_code, old_code))
                conn.execute("UPDATE scan_logs SET location_code = ? WHERE location_code = ?", (new_code, old_code))
                conn.execute("UPDATE location_aliases SET location_code = ? WHERE location_code = ?", (new_code, old_code))
                conn.execute(
                    "INSERT OR REPLACE INTO location_aliases (alias_code, location_code) VALUES (?, ?)",
                    (old_code, new_code),
                )
                conn.execute("DELETE FROM locations WHERE code = ?", (old_code,))
            conn.execute(
                "INSERT OR REPLACE INTO app_meta (key, value) VALUES ('location_codes_explicit_segments_migrated', '1')"
            )

        # 기존 장소 코드는 시작 시 자동 삭제하지 않습니다. 데이터 보존을 우선합니다.

        seeded = conn.execute(
            "SELECT value FROM app_meta WHERE key = 'standard_locations_seeded'"
        ).fetchone()
        if not seeded:
            # 새 DB에만 기본 A/B 구역을 한 번 생성합니다. 이후 사용자가 삭제한 구역은 재시작 후에도 복구하지 않습니다.
            standard_locations = []
            for zone_char in ['A', 'B']:
                for rack_num in range(1, 6):  # 100번대: 1~5번 렉
                    for floor_num in range(1, 6):  # 10번대: 1~5층
                        for box_num in [0, 1, 2, 3]:
                            code = f"{zone_char}-{rack_num}-{floor_num}-{box_num}"
                            name, zone = parse_location_name(code)
                            standard_locations.append((code, name, zone))

            conn.executemany("""
                INSERT OR IGNORE INTO locations (code, name, zone) VALUES (?, ?, ?)
            """, standard_locations)
            conn.execute(
                "INSERT OR IGNORE INTO app_meta (key, value) VALUES ('standard_locations_seeded', '1')"
            )

    conn.close()

if __name__ == "__main__":
    init_db()
    print("Database initialized successfully.")
