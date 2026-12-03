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
    """
    보관장소 코드 체계 (A-110, B-321 등) — 3자리 숫자
    - 구역: A, B, C, D 등 임의 영문/숫자
    - 100번대: 렉 순번 (1번, 2번, 3번...)
    - 10번대: 층수 (1층, 2층, 3층...)
    - 1번대: 0~9는 층 내 세부 박스 번호
    """
    code_clean = code.strip().upper()
    if code_clean.startswith("LOC:"):
        code_clean = code_clean[4:].strip()

    # 새 3자리 코드: 구역-렉층박스 (예: A-230)
    m = re.match(r'^([A-Z0-9]+)-(\d)(\d)(\d)$', code_clean)
    if m:
        zone = f"{m.group(1)}구역"
        rack = f"{m.group(2)}번 렉"
        floor = f"{m.group(3)}층"
        box_num = int(m.group(4))
        return f"{zone} {rack} {floor} ({box_num}번 박스)", f"{m.group(1)}구역"

    # 이전 4자리 코드도 기존 라벨/저장 데이터 호환을 위해 읽습니다.
    m = re.match(r'^([A-Z0-9]+)-(\d)(\d)(\d)(\d)$', code_clean)
    if m:
        zone = f"{m.group(1)}구역"
        row = f"{m.group(2)}열"
        rack = f"{m.group(3)}번 렉"
        floor = f"{m.group(4)}층"
        box_num = int(m.group(5))
        box = f" ({box_num}번 박스)"
        return f"{zone} {row} {rack} {floor}{box}", f"{m.group(1)}구역"

    if "-" in code_clean:
        z = code_clean.split("-")[0]
        return code_clean, f"{z}구역"

    return code_clean, "기타"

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
                            code = f"{zone_char}-{rack_num}{floor_num}{box_num}"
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
