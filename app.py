import os
import re
import io
import uuid
import json
import socket
import datetime
from functools import lru_cache
from flask import Flask, render_template, request, jsonify, send_file, redirect, url_for
import qrcode
from PIL import Image

import database

app = Flask(__name__)
database.init_db()

LOCATION_DIMENSION_DEFAULTS = {"row": True, "rack": True, "floor": True, "box": True}


def get_location_dimension_settings(conn):
    saved = conn.execute(
        "SELECT value FROM app_meta WHERE key = 'location_dimension_settings'"
    ).fetchone()
    if not saved:
        return LOCATION_DIMENSION_DEFAULTS.copy()
    try:
        values = json.loads(saved["value"])
    except (TypeError, ValueError):
        values = {}
    return {key: bool(values.get(key, default))
            for key, default in LOCATION_DIMENSION_DEFAULTS.items()}


def fixed_dimension_value(enabled, value, neutral):
    """코드는 4자리 형식을 유지하고, 미사용 자릿수는 중립값으로 고정한다."""
    return str(value) if enabled else str(neutral)


def migrate_legacy_box4_locations():
    """이전 버그로 생긴 3자리 박스 4 코드를 1000번대 자리로 보충합니다."""
    conn = database.get_connection()
    legacy_box4 = conn.execute(
        """SELECT 1 FROM locations
           WHERE code LIKE '%-%'
             AND LENGTH(SUBSTR(code, INSTR(code, '-') + 1)) = 3
             AND SUBSTR(code, -1, 1) = '4'
           LIMIT 1"""
    ).fetchone()
    if not legacy_box4:
        conn.close()
        return

    rows = conn.execute(
        "SELECT code FROM locations WHERE code LIKE '%-%'"
    ).fetchall()
    slots = set()
    for row in rows:
        match = re.fullmatch(r"([A-Z0-9]+)-(\d{4})", str(row["code"]).upper())
        if match:
            zone, digits = match.groups()
            slots.add((zone, digits[0], digits[1], digits[2]))

    with conn:
        for zone, warehouse_row, rack, floor in slots:
            code = f"{zone}-{warehouse_row}{rack}{floor}4"
            name, zone_name = database.parse_location_name(code)
            conn.execute(
                "INSERT OR IGNORE INTO locations (code, name, zone) VALUES (?, ?, ?)",
                (code, name, zone_name),
            )
    conn.close()


migrate_legacy_box4_locations()

def get_local_ip():
    """창고 공유기(LAN/Wi-Fi) 내 현재 PC의 IP 주소 자동 조회"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

# --------------------------------------------------------------------------
# 페이지 라우트
# --------------------------------------------------------------------------
@app.route("/")
def index():
    return redirect(url_for("scanner"))

@app.route("/scanner")
def scanner():
    local_ip = get_local_ip()
    conn = database.get_connection()
    locations = conn.execute("SELECT code, name, zone FROM locations ORDER BY code ASC").fetchall()
    conn.close()
    return render_template("scanner.html", local_ip=local_ip, locations=locations)

@app.route("/inventory")
def inventory():
    conn = database.get_connection()
    locations = conn.execute("SELECT code, name FROM locations ORDER BY code ASC").fetchall()
    conn.close()
    return render_template("inventory.html", locations=locations)

@app.route("/locations")
def locations():
    conn = database.get_connection()
    loc_list = conn.execute("SELECT code, name, zone FROM locations ORDER BY code ASC").fetchall()
    dimension_settings = get_location_dimension_settings(conn)
    conn.close()

    # 1000번대가 없는 3자리 레거시 코드만 QR 인쇄/관리 목록에서 제외합니다.
    loc_list = [
        loc for loc in loc_list
        if not re.fullmatch(r"[A-Z0-9]+-\d{3}", loc["code"], re.IGNORECASE)
    ]

    zones_set = set()
    rows_set = set()   # 1000번대 (열)
    racks_set = set()  # 100번대 (렉)
    floors_set = set() # 10번대 (층)
    boxes_set = set()  # 1번대 (박스)
    for l in loc_list:
        code = l["code"]
        if "-" in code:
            parts = code.split("-", 1)
            if parts[0]:
                zones_set.add(parts[0])
            num_part = parts[1] if len(parts) > 1 else ""
            if len(num_part) == 4 and num_part.isdigit():
                # 4자리: 열(1000) 렉(100) 층(10) 박스(1)
                rows_set.add(num_part[0])
                racks_set.add(num_part[1])
                floors_set.add(num_part[2])
                boxes_set.add(num_part[3])
            elif len(num_part) == 3 and num_part.isdigit():
                # 3자리 기존 호환: 렉(100) 층(10) 박스(1)
                racks_set.add(num_part[0])
                floors_set.add(num_part[1])
                boxes_set.add(num_part[2])

    zones = sorted(list(zones_set))
    rows = sorted(list(rows_set), key=lambda x: int(x)) if rows_set else ["1"]
    racks = sorted(list(racks_set), key=lambda x: int(x)) if racks_set else ["1", "2", "3", "4", "5"]
    floors = sorted(list(floors_set), key=lambda x: int(x)) if floors_set else ["1", "2", "3", "4", "5"]
    boxes = sorted(list(boxes_set), key=lambda x: int(x)) if boxes_set else ["1", "2", "3"]

    storage_warning = bool(os.environ.get("RENDER") and not os.environ.get("WAREHOUSE_DB_PATH"))
    return render_template(
        "locations.html", locations=loc_list, zones=zones, rows=rows,
        racks=racks, floors=floors, boxes=boxes,
        storage_warning=storage_warning, dimension_settings=dimension_settings,
    )


@app.route("/api/locations/dimensions", methods=["GET", "POST"])
def api_locations_dimensions():
    conn = database.get_connection()
    if request.method == "GET":
        settings = get_location_dimension_settings(conn)
        conn.close()
        return jsonify({"success": True, "dimensions": settings})

    data = request.json or {}
    submitted = data.get("dimensions")
    if not isinstance(submitted, dict) or any(
        key not in submitted or not isinstance(submitted[key], bool)
        for key in LOCATION_DIMENSION_DEFAULTS
    ):
        conn.close()
        return jsonify({"success": False, "message": "네 단계의 사용 설정을 모두 지정해주세요."}), 400

    settings = {key: submitted[key] for key in LOCATION_DIMENSION_DEFAULTS}
    with conn:
        conn.execute(
            "INSERT INTO app_meta (key, value) VALUES ('location_dimension_settings', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (json.dumps(settings, ensure_ascii=False),),
        )
    conn.close()
    return jsonify({"success": True, "dimensions": settings,
                    "message": "자리 번호 단계 사용 설정을 저장했습니다."})

# --------------------------------------------------------------------------
# QR 코드 실시간 이미지 생성 라우트
# --------------------------------------------------------------------------
@lru_cache(maxsize=2048)
def make_qr_png(text):
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=6,
        border=2,
    )
    qr.add_data(text)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@app.route("/qr/<path:text>")
def generate_qr(text):
    response = send_file(io.BytesIO(make_qr_png(text)), mimetype="image/png")
    response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return response

# --------------------------------------------------------------------------
# REST API
# --------------------------------------------------------------------------
def is_location_qr(text, conn):
    """장소 QR 코드인지 판별 (LOC: 접두어 또는 DB 등록여부 또는 A-110 패턴)"""
    cleaned = text.strip().upper()
    if cleaned.startswith("LOC:"):
        cleaned = cleaned[4:].strip()

    # DB에 등록된 자리인지 먼저 검사
    row = conn.execute("SELECT code, name FROM locations WHERE code = ?", (cleaned,)).fetchone()
    if row:
        return True, row["code"]

    # 구역-숫자 패턴 검사 (A-110, B-321, C-611 등)
    if re.match(r'^[A-Z0-9]+-\d{3,}$', cleaned):
        return True, cleaned

    return False, ""

@app.route("/api/scan", methods=["POST"])
def api_scan():
    """
    지능형 양방향 스캔 API:
    1. 상품 라벨 먼저 스캔 -> 장소 스캔 시 자동 저장!
    2. 장소 먼저 스캔 -> 상품 라벨 스캔 시 자동 저장!
    3. 연속 상품 스캔 가능!
    """
    data = request.json or {}
    scanned_text = data.get("qr_text", "").strip()
    current_location = data.get("location", "").strip()
    worker = data.get("worker", "작업자").strip() or "작업자"
    pending_items = data.get("pending_items", [])
    pending_customer = data.get("pending_customer", "고객")

    if not scanned_text:
        return jsonify({"success": False, "message": "스캔된 데이터가 없습니다."}), 400

    conn = database.get_connection()

    # 1. 스캔된 텍스트가 [장소 QR] 인지 판정
    is_loc, loc_code = is_location_qr(scanned_text, conn)

    if is_loc:
        loc_row = conn.execute("SELECT code, name, zone FROM locations WHERE code = ?", (loc_code,)).fetchone()
        if not loc_row:
            loc_name, loc_zone = database.parse_location_name(loc_code)
            with conn:
                conn.execute("INSERT OR IGNORE INTO locations (code, name, zone) VALUES (?, ?, ?)", (loc_code, loc_name, loc_zone))
            loc_row = {"code": loc_code, "name": loc_name, "zone": loc_zone}

        # 대기 중인 상품(pending_items)이 있다면 ➡️ 장소 스캔 즉시 자동 매칭 저장!
        if pending_items and len(pending_items) > 0:
            saved_items = []
            now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            # 여러 건이면 bundle_id 생성하여 묶음 추적
            bid = str(uuid.uuid4())[:8] if len(pending_items) > 1 else None
            with conn:
                for num in pending_items:
                    num_str = str(num).strip()
                    existing = conn.execute("SELECT * FROM items WHERE item_number = ?", (num_str,)).fetchone()
                    if existing:
                        conn.execute("""
                            UPDATE items
                            SET customer_name = ?, location_code = ?, status = '보관중', worker = ?, bundle_id = COALESCE(?, bundle_id), updated_at = ?
                            WHERE item_number = ?
                        """, (pending_customer, loc_code, worker, bid, now_str, num_str))
                        action_text = f"자리이동 ({existing['location_code']} ➡️ {loc_code})"
                    else:
                        conn.execute("""
                            INSERT INTO items (item_number, customer_name, location_code, status, worker, bundle_id, created_at, updated_at)
                            VALUES (?, ?, ?, '보관중', ?, ?, ?, ?)
                        """, (num_str, pending_customer, loc_code, worker, bid, now_str, now_str))
                        action_text = f"신규입고 ({loc_code})"

                    conn.execute("""
                        INSERT INTO scan_logs (item_number, customer_name, location_code, action, worker, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                    """, (num_str, pending_customer, loc_code, action_text, worker, now_str))

                    saved_items.append({
                        "item_number": num_str,
                        "customer_name": pending_customer,
                        "location": loc_code,
                        "action": action_text,
                        "time": now_str
                    })

            conn.close()
            return jsonify({
                "success": True,
                "type": "auto_matched_saved",
                "items": saved_items,
                "count": len(saved_items),
                "customer": pending_customer,
                "location": loc_code,
                "location_name": loc_row["name"],
                "message": f"🎉 {pending_customer} ({len(saved_items)}건) ➡️ [{loc_code}]에 자동 매칭 저장 완료!"
            })

        # 대기 상품이 없으면 장소 설정
        conn.close()
        return jsonify({
            "success": True,
            "type": "location_set",
            "location_code": loc_row["code"],
            "location_name": loc_row["name"],
            "message": f"📍 보관 장소가 '{loc_row['code']}'({loc_row['name']})로 설정되었습니다."
        })

    # 2. 스캔된 텍스트가 [상품 라벨지 QR] 인 경우
    lines = [line.strip() for line in scanned_text.splitlines() if line.strip()]
    numbers = []
    customer_name = pending_customer if (pending_customer and pending_customer != "고객") else "고객"

    for line in lines:
        cleaned_num = re.sub(r'[^0-9]', '', line)
        if cleaned_num and 4 <= len(cleaned_num) <= 10:
            numbers.append(cleaned_num)
        else:
            name_cand = re.sub(r'[\r\n\t]+', '', line).strip()
            if name_cand and not name_cand.startswith("http") and not name_cand.upper().startswith("LOC:"):
                customer_name = name_cand

    if not numbers:
        found_nums = re.findall(r'\b\d{6,8}\b', scanned_text)
        if found_nums:
            numbers = found_nums

    if not numbers:
        conn.close()
        return jsonify({"success": False, "message": "스캔 내용에서 상품 번호를 찾을 수 없습니다."}), 400

    # 이미 지정된 장소가 있다면 ➡️ 바로 저장!
    if current_location:
        saved_items = []
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # 여러 건이면 bundle_id 생성
        bid = str(uuid.uuid4())[:8] if len(numbers) > 1 else None

        with conn:
            for num in numbers:
                existing = conn.execute("SELECT * FROM items WHERE item_number = ?", (num,)).fetchone()
                if existing:
                    conn.execute("""
                        UPDATE items
                        SET customer_name = ?, location_code = ?, status = '보관중', worker = ?, bundle_id = COALESCE(?, bundle_id), updated_at = ?
                        WHERE item_number = ?
                    """, (customer_name, current_location, worker, bid, now_str, num))
                    action_text = f"자리이동 ({existing['location_code']} ➡️ {current_location})"
                else:
                    conn.execute("""
                        INSERT INTO items (item_number, customer_name, location_code, status, worker, bundle_id, created_at, updated_at)
                        VALUES (?, ?, ?, '보관중', ?, ?, ?, ?)
                    """, (num, customer_name, current_location, worker, bid, now_str, now_str))
                    action_text = f"신규입고 ({current_location})"

                conn.execute("""
                    INSERT INTO scan_logs (item_number, customer_name, location_code, action, worker, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (num, customer_name, current_location, action_text, worker, now_str))

                saved_items.append({
                    "item_number": num,
                    "customer_name": customer_name,
                    "location": current_location,
                    "action": action_text,
                    "time": now_str
                })

        conn.close()
        return jsonify({
            "success": True,
            "type": "item_saved",
            "items": saved_items,
            "count": len(saved_items),
            "customer": customer_name,
            "location": current_location,
            "message": f"✅ {customer_name} ({len(saved_items)}건) ➡️ [{current_location}] 저장 완료!"
        })

    # 지정된 장소가 없다면 ➡️ 상품 대기 상태 (장소 스캔 유도)
    conn.close()
    return jsonify({
        "success": True,
        "type": "item_pending",
        "pending_items": numbers,
        "pending_customer": customer_name,
        "count": len(numbers),
        "message": f"📦 상품 인식: {customer_name} ({len(numbers)}건) ➡️ 이제 선반의 [장소 QR]을 스캔하세요!"
    })

@app.route("/api/inventory", methods=["GET"])
def api_inventory():
    query = request.args.get("q", "").strip()
    status = request.args.get("status", "보관중").strip()
    location = request.args.get("location", "").strip()
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()

    conn = database.get_connection()

    # ── 번들 검색: query가 있으면 먼저 매칭되는 아이템들의 bundle_id를 수집 ──
    bundle_ids = set()
    if query:
        bid_sql = "SELECT DISTINCT bundle_id FROM items WHERE bundle_id IS NOT NULL AND (item_number LIKE ? OR customer_name LIKE ? OR worker LIKE ?)"
        wildcard = f"%{query}%"
        bid_rows = conn.execute(bid_sql, [wildcard, wildcard, wildcard]).fetchall()
        for r in bid_rows:
            if r["bundle_id"]:
                bundle_ids.add(r["bundle_id"])

    sql = "SELECT * FROM items WHERE 1=1"
    params = []

    if status and status != "전체":
        sql += " AND status = ?"
        params.append(status)

    if location:
        sql += " AND location_code = ?"
        params.append(location)

    if start_date:
        sql += " AND date(updated_at) >= date(?)"
        params.append(start_date)

    if end_date:
        sql += " AND date(updated_at) <= date(?)"
        params.append(end_date)

    if query:
        if bundle_ids:
            # 직접 매칭 OR 같은 bundle_id를 가진 항목 모두 포함
            placeholders = ",".join(["?" for _ in bundle_ids])
            sql += f" AND (item_number LIKE ? OR customer_name LIKE ? OR worker LIKE ? OR bundle_id IN ({placeholders}))"
            wildcard = f"%{query}%"
            params.extend([wildcard, wildcard, wildcard] + list(bundle_ids))
        else:
            sql += " AND (item_number LIKE ? OR customer_name LIKE ? OR worker LIKE ?)"
            wildcard = f"%{query}%"
            params.extend([wildcard, wildcard, wildcard])

    sql += " ORDER BY bundle_id ASC, updated_at DESC LIMIT 1000"

    rows = conn.execute(sql, params).fetchall()
    conn.close()

    items = [dict(row) for row in rows]
    return jsonify({"success": True, "items": items, "count": len(items)})

@app.route("/api/checkout", methods=["POST"])
def api_checkout():
    data = request.json or {}
    item_num = data.get("item_number", "")
    worker = data.get("worker", "작업자")

    conn = database.get_connection()
    with conn:
        conn.execute("""
            UPDATE items SET status = '출고완료', worker = ?, updated_at = CURRENT_TIMESTAMP
            WHERE item_number = ?
        """, (worker, item_num))
        conn.execute("""
            INSERT INTO scan_logs (item_number, action, worker)
            VALUES (?, '출고완료', ?)
        """, (item_num, worker))
    conn.close()
    return jsonify({"success": True, "message": f"{item_num} 출고 처리 완료"})


@app.route("/api/inventory/checkout", methods=["POST"])
@app.route("/api/inventory/checkout_excel", methods=["POST"])
def api_inventory_checkout_list():
    """접수번호 목록을 기준으로 보관중 상품을 일괄 출고 처리합니다."""
    data = request.get_json(silent=True) or {}
    raw_numbers = data.get("item_numbers", [])
    if not isinstance(raw_numbers, list):
        return jsonify({"success": False, "message": "접수번호 목록 형식이 올바르지 않습니다."}), 400

    item_numbers = list(dict.fromkeys(str(value).strip() for value in raw_numbers if str(value).strip()))
    if not item_numbers:
        return jsonify({"success": False, "message": "접수번호 목록이 비어 있습니다."}), 400
    if len(item_numbers) > 5000:
        return jsonify({"success": False, "message": "한 번에 최대 5,000건까지 출고할 수 있습니다."}), 400

    conn = database.get_connection()
    found = {}
    try:
        for offset in range(0, len(item_numbers), 500):
            batch = item_numbers[offset:offset + 500]
            placeholders = ",".join("?" for _ in batch)
            rows = conn.execute(
                f"SELECT item_number, status FROM items WHERE item_number IN ({placeholders})",
                batch,
            ).fetchall()
            found.update({row["item_number"]: row["status"] for row in rows})

        to_ship = [number for number in item_numbers if found.get(number) == "보관중"]
        already_shipped = [number for number in item_numbers if found.get(number) == "출고완료"]
        not_found = [number for number in item_numbers if number not in found]
        other_status = [number for number in item_numbers if number in found and found[number] not in {"보관중", "출고완료"}]

        with conn:
            conn.executemany(
                """UPDATE items
                   SET status = '출고완료', worker = '일괄 출고', updated_at = CURRENT_TIMESTAMP
                   WHERE item_number = ? AND status = '보관중'""",
                [(number,) for number in to_ship],
            )
            conn.executemany(
                """INSERT INTO scan_logs (item_number, action, worker)
                   VALUES (?, '일괄 출고', '일괄 출고')""",
                [(number,) for number in to_ship],
            )
    finally:
        conn.close()

    return jsonify({
        "success": True,
        "requested_count": len(item_numbers),
        "shipped_count": len(to_ship),
        "already_shipped": already_shipped,
        "not_found": not_found,
        "other_status": other_status,
        "message": f"{len(to_ship)}건을 출고완료로 변경했습니다.",
    })

@app.route("/api/item/delete", methods=["POST"])
def api_item_delete():
    """선택한 상품(들) 일괄 삭제"""
    data = request.json or {}
    item_numbers = data.get("item_numbers", [])
    if isinstance(item_numbers, str):
        item_numbers = [item_numbers]

    if not item_numbers:
        return jsonify({"success": False, "message": "삭제할 상품 번호가 전달되지 않았습니다."}), 400

    conn = database.get_connection()
    count = 0
    with conn:
        for num in item_numbers:
            num_str = str(num).strip()
            if num_str:
                conn.execute("DELETE FROM items WHERE item_number = ?", (num_str,))
                conn.execute("""
                    INSERT INTO scan_logs (item_number, action, worker)
                    VALUES (?, '관리자 삭제', ?)
                """, (num_str, data.get("worker", "관리자")))
                count += 1
    conn.close()
    return jsonify({"success": True, "count": count, "message": f"상품 {count}건이 삭제되었습니다."})

@app.route("/api/item/move", methods=["POST"])
def api_item_move():
    """단일 또는 번들 아이템 자리 이동 (bundle_id가 있으면 묶음 전체 이동)"""
    data = request.json or {}
    item_number = str(data.get("item_number", "")).strip()
    new_location = str(data.get("new_location", "")).strip().upper()
    move_bundle = data.get("move_bundle", False)
    worker = str(data.get("worker", "작업자")).strip()

    if not item_number or not new_location:
        return jsonify({"success": False, "message": "접수번호와 이동할 장소를 모두 입력해주세요."}), 400

    conn = database.get_connection()
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # 보관자리가 locations에 없으면 자동 등록
    loc_row = conn.execute("SELECT code FROM locations WHERE code = ?", (new_location,)).fetchone()
    if not loc_row:
        loc_name, loc_zone = database.parse_location_name(new_location)
        with conn:
            conn.execute("INSERT OR IGNORE INTO locations (code, name, zone) VALUES (?, ?, ?)",
                         (new_location, loc_name, loc_zone))

    # 해당 아이템 조회
    item = conn.execute("SELECT * FROM items WHERE item_number = ?", (item_number,)).fetchone()
    if not item:
        conn.close()
        return jsonify({"success": False, "message": f"상품 '{item_number}'을 찾을 수 없습니다."}), 404

    moved_items = []
    old_loc = item["location_code"]

    if move_bundle and item["bundle_id"]:
        # 번들 전체 이동
        bundle_id = item["bundle_id"]
        bundle_rows = conn.execute("SELECT item_number, location_code FROM items WHERE bundle_id = ?", (bundle_id,)).fetchall()
        with conn:
            for row in bundle_rows:
                conn.execute("""
                    UPDATE items SET location_code = ?, worker = ?, updated_at = ? WHERE item_number = ?
                """, (new_location, worker, now_str, row["item_number"]))
                conn.execute("""
                    INSERT INTO scan_logs (item_number, location_code, action, worker, created_at)
                    VALUES (?, ?, ?, ?, ?)
                """, (row["item_number"], new_location, f"묶음이동 ({row['location_code']} ➡️ {new_location})", worker, now_str))
                moved_items.append(row["item_number"])
    else:
        # 단일 이동
        with conn:
            conn.execute("""
                UPDATE items SET location_code = ?, worker = ?, updated_at = ? WHERE item_number = ?
            """, (new_location, worker, now_str, item_number))
            conn.execute("""
                INSERT INTO scan_logs (item_number, location_code, action, worker, created_at)
                VALUES (?, ?, ?, ?, ?)
            """, (item_number, new_location, f"자리이동 ({old_loc} ➡️ {new_location})", worker, now_str))
            moved_items.append(item_number)

    conn.close()
    return jsonify({
        "success": True,
        "count": len(moved_items),
        "items": moved_items,
        "new_location": new_location,
        "message": f"✅ {len(moved_items)}건 ➡️ [{new_location}] 이동 완료!"
    })

@app.route("/api/item/bundle-info", methods=["GET"])
def api_item_bundle_info():
    """특정 접수번호의 번들 정보 조회"""
    item_number = request.args.get("item_number", "").strip()
    if not item_number:
        return jsonify({"success": False, "has_bundle": False})

    conn = database.get_connection()
    item = conn.execute("SELECT bundle_id FROM items WHERE item_number = ?", (item_number,)).fetchone()
    if not item or not item["bundle_id"]:
        conn.close()
        return jsonify({"success": True, "has_bundle": False, "bundle_id": None, "bundle_items": []})

    bundle_rows = conn.execute("SELECT item_number, customer_name, location_code FROM items WHERE bundle_id = ?",
                               (item["bundle_id"],)).fetchall()
    conn.close()
    return jsonify({
        "success": True,
        "has_bundle": True,
        "bundle_id": item["bundle_id"],
        "bundle_count": len(bundle_rows),
        "bundle_items": [dict(r) for r in bundle_rows]
    })

@app.route("/api/item/update", methods=["POST"])
def api_item_update():
    """상품 정보 수정 (접수번호, 고객명, 보관자리, 상태)"""
    data = request.json or {}
    old_number = str(data.get("old_number", "")).strip()
    new_number = str(data.get("item_number", "")).strip()
    customer_name = str(data.get("customer_name", "")).strip()
    location_code = str(data.get("location_code", "")).strip().upper()
    status = str(data.get("status", "보관중")).strip()
    worker = str(data.get("worker", "관리자")).strip()

    if not old_number or not new_number:
        return jsonify({"success": False, "message": "접수번호가 유효하지 않습니다."}), 400

    conn = database.get_connection()
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with conn:
            # 보관자리가 locations에 없으면 자동 등록
            if location_code:
                loc_row = conn.execute("SELECT code FROM locations WHERE code = ?", (location_code,)).fetchone()
                if not loc_row:
                    loc_name, loc_zone = database.parse_location_name(location_code)
                    conn.execute("INSERT OR IGNORE INTO locations (code, name, zone) VALUES (?, ?, ?)",
                                 (location_code, loc_name, loc_zone))

            conn.execute("""
                UPDATE items
                SET item_number = ?, customer_name = ?, location_code = ?, status = ?, worker = ?, updated_at = ?
                WHERE item_number = ?
            """, (new_number, customer_name, location_code, status, worker, now_str, old_number))

            conn.execute("""
                INSERT INTO scan_logs (item_number, customer_name, location_code, action, worker, created_at)
                VALUES (?, ?, ?, '정보수정', ?, ?)
            """, (new_number, customer_name, location_code, worker, now_str))

        conn.close()
        return jsonify({"success": True, "message": f"상품 {new_number} 수정 완료!"})
    except Exception as e:
        conn.close()
        return jsonify({"success": False, "message": f"수정 오류: {str(e)}"}), 500

@app.route("/api/inventory/sync", methods=["POST"])
def api_inventory_sync():
    """
    브라우저(로컬스토리지) 백업 데이터를 서버 DB에 동기화
    (Render 무료 배포 서버가 재부팅되어도 스캔된 데이터가 절대 날아가지 않도록 보장)
    """
    data = request.json or {}
    items = data.get("items", [])
    if not items:
        return jsonify({"success": True, "synced_count": 0, "message": "동기화할 데이터가 없습니다."})

    conn = database.get_connection()
    synced_count = 0
    with conn:
        for it in items:
            num = str(it.get("item_number", "")).strip()
            cust = str(it.get("customer_name", "고객")).strip()
            loc = str(it.get("location_code", "")).strip().upper()
            status = str(it.get("status", "보관중")).strip()
            worker = str(it.get("worker", "작업자")).strip()
            updated_at = it.get("updated_at") or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            if not num:
                continue

            # 로케이션 등록 확인
            if loc:
                loc_row = conn.execute("SELECT code FROM locations WHERE code = ?", (loc,)).fetchone()
                if not loc_row:
                    loc_name, loc_zone = database.parse_location_name(loc)
                    conn.execute("INSERT OR IGNORE INTO locations (code, name, zone) VALUES (?, ?, ?)", (loc, loc_name, loc_zone))

            existing = conn.execute("SELECT item_number FROM items WHERE item_number = ?", (num,)).fetchone()
            if not existing:
                conn.execute("""
                    INSERT INTO items (item_number, customer_name, location_code, status, worker, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (num, cust, loc, status, worker, updated_at, updated_at))
                synced_count += 1

    conn.close()
    return jsonify({"success": True, "synced_count": synced_count, "message": f"{synced_count}건 데이터 영구 복원 동기화 완료"})


@app.route("/api/locations/add", methods=["POST"])
def api_locations_add():
    data = request.json or {}
    custom_code = str(data.get("code", "")).strip().upper()
    custom_name = str(data.get("name", "")).strip()

    if custom_code:
        code = custom_code
        if custom_name:
            name = custom_name
            zone = custom_code.split("-")[0] + "구역" if "-" in custom_code else "기타"
        else:
            name, zone = database.parse_location_name(code)
    else:
        zone_val = str(data.get("zone", "A")).strip().upper()
        row_val = str(data.get("row", "1")).strip()
        rack_val = str(data.get("rack", "1")).strip()
        floor_val = str(data.get("floor", "1")).strip()
        box_val = str(data.get("box", "1")).strip()
        conn = database.get_connection()
        dimensions = get_location_dimension_settings(conn)
        conn.close()
        row_val = fixed_dimension_value(dimensions["row"], row_val, 1)
        rack_val = fixed_dimension_value(dimensions["rack"], rack_val, 1)
        floor_val = fixed_dimension_value(dimensions["floor"], floor_val, 1)
        box_val = fixed_dimension_value(dimensions["box"], box_val, 0)
        if not box_val.isdigit() or not 0 <= int(box_val) <= 9:
            return jsonify({"success": False, "message": "박스 번호는 0~9 사이에서 선택해주세요."}), 400
        box_val = str(int(box_val))

        # 4자리 코드 체계 (열 + 렉 + 층 + 박스)
        code = f"{zone_val}-{row_val}{rack_val}{floor_val}{box_val}"
        if custom_name:
            name = custom_name
            zone = f"{zone_val}구역"
        else:
            name, zone = database.parse_location_name(code)

    conn = database.get_connection()
    try:
        with conn:
            cur = conn.execute("INSERT OR IGNORE INTO locations (code, name, zone) VALUES (?, ?, ?)", (code, name, zone))
        if cur.rowcount == 0:
            conn.close()
            return jsonify({"success": False, "message": f"장소 코드 '{code}'가 이미 있습니다. 기존 장소를 덮어쓰지 않았습니다."}), 409
        conn.close()
        return jsonify({"success": True, "code": code, "name": name, "message": f"자리 '{code}' ({name}) 등록 완료"})
    except Exception as e:
        conn.close()
        return jsonify({"success": False, "message": str(e)}), 400

@app.route("/api/locations/delete", methods=["POST"])
def api_locations_delete():
    """보관 장소 개별/일괄 삭제"""
    data = request.json or {}
    codes = data.get("codes", [])
    if isinstance(codes, str):
        codes = [codes]
    code = data.get("code")
    if code and code not in codes:
        codes.append(code)

    if not codes:
        return jsonify({"success": False, "message": "삭제할 장소 코드가 없습니다."}), 400

    conn = database.get_connection()
    count = 0
    with conn:
        for c in codes:
            c_str = str(c).strip().upper()
            if c_str:
                conn.execute("DELETE FROM locations WHERE code = ?", (c_str,))
                count += 1
    conn.close()
    return jsonify({"success": True, "count": count, "message": f"장소 {count}곳이 삭제되었습니다."})

@app.route("/api/locations/generate_row", methods=["POST"])
def api_locations_generate_row():
    """특정 열 번호를 선택된 구역에 1~5번 렉, 1~5층, 0~3번 박스로 자동 생성"""
    data = request.json or {}
    row_val = str(data.get("row", "")).strip()
    m = re.search(r'\d+', row_val)
    row_num = m.group(0)[0] if m else "1"

    conn = database.get_connection()
    dimensions = get_location_dimension_settings(conn)
    if not dimensions["row"]:
        conn.close()
        return jsonify({"success": False, "message": "1000번대(열)를 사용 중지했습니다. 설정에서 다시 켜주세요."}), 409
    target_zones = data.get("zones", [])
    if isinstance(target_zones, str):
        target_zones = [target_zones]
    if not target_zones:
        db_zones = conn.execute("SELECT DISTINCT SUBSTR(code, 1, INSTR(code, '-') - 1) as z FROM locations WHERE code LIKE '%-%'").fetchall()
        target_zones = [z["z"] for z in db_zones if z["z"]] or ["A", "B"]

    max_rack = int(data.get("max_rack", 5))
    max_floor = int(data.get("max_floor", 5))
    max_box = int(data.get("max_box", 3))

    racks = range(1, max_rack + 1) if dimensions["rack"] else [1]
    floors = range(1, max_floor + 1) if dimensions["floor"] else [1]
    boxes = range(0, max_box + 1) if dimensions["box"] else [0]

    count = 0
    with conn:
        for z in target_zones:
            z_clean = str(z).strip().upper().replace("구역", "")
            if not z_clean:
                continue
            for r in racks:
                for f in floors:
                    for b in boxes:
                        code = f"{z_clean}-{row_num}{r}{f}{b}"
                        name, zone_name = database.parse_location_name(code)
                        cur = conn.execute("INSERT OR IGNORE INTO locations (code, name, zone) VALUES (?, ?, ?)",
                                           (code, name, zone_name))
                        count += cur.rowcount
    conn.close()
    return jsonify({
        "success": True,
        "count": count,
        "row": row_num,
        "message": f"{', '.join(target_zones)}구역에 {row_num}000번대 ({row_num}열, 렉 1~{max_rack}번, 층 1~{max_floor}층, 박스 0~{max_box}번) 총 {count}개 자리가 일괄 생성되었습니다!"
    })

@app.route("/api/locations/generate_rack", methods=["POST"])
def api_locations_generate_rack():
    """특정 렉 번호를 구역 및 열별 1~5층, 0~3번 박스로 자동 생성"""
    data = request.json or {}
    rack_val = str(data.get("rack", "")).strip()
    m = re.search(r'\d+', rack_val)
    rack_num = m.group(0)[0] if m else "1"
    row_val = str(data.get("row", "1")).strip()
    m_row = re.search(r'\d+', row_val)
    row_num = m_row.group(0)[0] if m_row else "1"

    # 대상 구역들 (기본 A, B 또는 기존 DB에 있는 구역들)
    conn = database.get_connection()
    dimensions = get_location_dimension_settings(conn)
    if not dimensions["rack"]:
        conn.close()
        return jsonify({"success": False, "message": "100번대(렉)를 사용 중지했습니다. 설정에서 다시 켜주세요."}), 409
    row_num = fixed_dimension_value(dimensions["row"], row_num, 1)
    target_zones = data.get("zones", [])
    if isinstance(target_zones, str):
        target_zones = [target_zones]
    if not target_zones:
        db_zones = conn.execute("SELECT DISTINCT SUBSTR(code, 1, INSTR(code, '-') - 1) as z FROM locations WHERE code LIKE '%-%'").fetchall()
        target_zones = [z["z"] for z in db_zones if z["z"]]
        if not target_zones:
            target_zones = ["A", "B"]

    max_floor = int(data.get("max_floor", 5))
    max_box = int(data.get("max_box", 3))
    floors = range(1, max_floor + 1) if dimensions["floor"] else [1]
    boxes = range(0, max_box + 1) if dimensions["box"] else [0]

    count = 0
    with conn:
        for z in target_zones:
            z_clean = str(z).strip().upper().replace("구역", "")
            if not z_clean:
                continue
            for floor_num in floors:
                for box_num in boxes:
                    code = f"{z_clean}-{row_num}{rack_num}{floor_num}{box_num}"
                    name, zone_name = database.parse_location_name(code)
                    cur = conn.execute("INSERT OR IGNORE INTO locations (code, name, zone) VALUES (?, ?, ?)",
                                       (code, name, zone_name))
                    count += cur.rowcount
    conn.close()
    return jsonify({
        "success": True,
        "count": count,
        "rack": rack_num,
        "message": f"{', '.join(target_zones)}구역 {row_num}열에 {rack_num}번 렉(100번대) (1~{max_floor}층, 박스 0~{max_box}번) 총 {count}개 자리가 일괄 생성되었습니다!"
    })

@app.route("/api/locations/generate_zone", methods=["POST"])
def api_locations_generate_zone():
    """구역에 누락된 장소 QR을 선택한 코드 단계에 따라 보충 생성합니다."""
    data = request.json or {}
    zone_val = str(data.get("zone", "")).strip().upper().replace("구역", "")
    if not re.fullmatch(r"[A-Z0-9]{1,5}", zone_val):
        return jsonify({"success": False, "message": "구역 코드는 영문 대문자와 숫자 1~5자로 입력해주세요."}), 400

    include_row = bool(data.get("include_row", True))
    include_rack = bool(data.get("include_rack", True))
    include_floor = bool(data.get("include_floor", True))
    include_box = bool(data.get("include_box", True))

    conn = database.get_connection()
    dimensions = get_location_dimension_settings(conn)
    # 기존 장소에서 사용하는 열/렉 번호를 새 구역에 적용합니다.
    existing_rows = conn.execute("SELECT code FROM locations WHERE code LIKE '%-%'").fetchall()
    rows = set()
    racks = set()
    for existing in existing_rows:
        parts = str(existing["code"]).split("-", 1)
        if len(parts) == 2 and len(parts[1]) == 4 and parts[1].isdigit():
            rows.add(int(parts[1][0]))
            racks.add(int(parts[1][1]))
        elif len(parts) == 2 and len(parts[1]) == 3 and parts[1].isdigit():
            racks.add(int(parts[1][0]))

    rows = sorted(rows) if include_row and dimensions["row"] and rows else [1]
    racks = sorted(racks) if include_rack and dimensions["rack"] and racks else ([1, 2, 3, 4, 5] if include_rack and dimensions["rack"] else [1])
    floors = list(range(1, 6)) if include_floor and dimensions["floor"] else [1]
    boxes = [0, 1, 2, 3] if include_box and dimensions["box"] else [0]

    count = 0
    with conn:
        for row_num in rows:
            for rack_num in racks:
                for floor_num in floors:
                    for box_num in boxes:
                        code = f"{zone_val}-{row_num}{rack_num}{floor_num}{box_num}"
                        name, zone_name = database.parse_location_name(code)
                        cur = conn.execute("INSERT OR IGNORE INTO locations (code, name, zone) VALUES (?, ?, ?)",
                                           (code, name, zone_name))
                        count += cur.rowcount
    conn.close()
    return jsonify({
        "success": True,
        "count": count,
        "zone": zone_val,
        "message": f"{zone_val}구역 QR 장소 {count}곳을 추가했습니다. 기존 코드는 유지했습니다. (열 {len(rows)} × 렉 {len(racks)} × 층 {len(floors)} × 박스 {len(boxes)})"
    })

@app.route("/api/locations/generate_floor", methods=["POST"])
def api_locations_generate_floor():
    """특정 층수를 선택된 구역 및 렉에 박스 0~3번과 함께 생성"""
    data = request.json or {}
    floor_val = str(data.get("floor", "")).strip()
    m = re.search(r'\d+', floor_val)
    floor_num = m.group(0)[0] if m else "6"

    conn = database.get_connection()
    dimensions = get_location_dimension_settings(conn)
    if not dimensions["floor"]:
        conn.close()
        return jsonify({"success": False, "message": "10번대(층)를 사용 중지했습니다. 설정에서 다시 켜주세요."}), 409
    # 대상 구역들
    target_zones = data.get("zones", [])
    if isinstance(target_zones, str):
        target_zones = [target_zones]
    if not target_zones:
        db_zones = conn.execute("SELECT DISTINCT SUBSTR(code, 1, INSTR(code, '-') - 1) as z FROM locations WHERE code LIKE '%-%'").fetchall()
        target_zones = [z["z"] for z in db_zones if z["z"]] or ["A", "B"]

    # 기존 4자리 코드에서 실제 사용하는 열과 렉 번호를 조회합니다.
    existing_codes = conn.execute("SELECT code FROM locations WHERE code LIKE '%-%'").fetchall()
    target_rows = set()
    target_racks = set()
    for existing in existing_codes:
        match = re.fullmatch(r"[A-Z0-9]+-(\d{4})", str(existing["code"]).upper())
        if match:
            target_rows.add(match.group(1)[0])
            target_racks.add(match.group(1)[1])
        else:
            match = re.fullmatch(r"[A-Z0-9]+-(\d{3})", str(existing["code"]).upper())
            if match:
                target_rows.add("1")
                target_racks.add(match.group(1)[0])
    target_rows = sorted(target_rows) if dimensions["row"] else ["1"]
    target_racks = sorted(target_racks) if dimensions["rack"] else ["1"]
    if not target_rows:
        target_rows = ["1"]
    if not target_racks:
        target_racks = ["1", "2", "3", "4", "5"] if dimensions["rack"] else ["1"]

    max_box = int(data.get("max_box", 3))
    boxes = range(0, max_box + 1) if dimensions["box"] else [0]

    count = 0
    with conn:
        for z in target_zones:
            z_clean = str(z).strip().upper().replace("구역", "")
            if not z_clean:
                continue
            for row_num in target_rows:
                for r in target_racks:
                    r_clean = str(r).strip()
                    if not r_clean:
                        continue
                    for box_num in boxes:
                        code = f"{z_clean}-{row_num}{r_clean}{floor_num}{box_num}"
                        name, zone_name = database.parse_location_name(code)
                        cur = conn.execute("INSERT OR IGNORE INTO locations (code, name, zone) VALUES (?, ?, ?)",
                                           (code, name, zone_name))
                        count += cur.rowcount
    conn.close()
    return jsonify({
        "success": True,
        "count": count,
        "floor": floor_num,
        "message": f"{', '.join(target_zones)}구역 ({', '.join(target_racks)}번 렉)에 {floor_num}층 자리를 열 {', '.join(target_rows)} 기준 총 {count}개 생성했습니다."
    })

@app.route("/api/locations/generate_box", methods=["POST"])
def api_locations_generate_box():
    """새 박스 번호를 기존 1000번대 열/렉/층 조합마다 생성"""
    data = request.json or {}
    box_val = str(data.get("box", "")).strip()
    m = re.search(r'\d+', box_val)
    box_num = str(int(m.group(0))) if m else "4"
    if not box_num.isdigit() or not 0 <= int(box_num) <= 9:
        return jsonify({"success": False, "message": "박스 번호는 0~9 사이에서 선택해주세요."}), 400

    conn = database.get_connection()
    dimensions = get_location_dimension_settings(conn)
    if not dimensions["box"]:
        conn.close()
        return jsonify({"success": False, "message": "1번대(박스)를 사용 중지했습니다. 설정에서 다시 켜주세요."}), 409
    def normalize_targets(value):
        if isinstance(value, str):
            value = [value]
        return {str(v).strip().upper().replace("구역", "") for v in value or [] if str(v).strip()}

    requested_zones = normalize_targets(data.get("zones"))
    requested_rows = normalize_targets(data.get("rows"))
    requested_racks = normalize_targets(data.get("racks"))
    requested_floors = normalize_targets(data.get("floors"))

    # 네 자리 코드를 기준으로 열/렉/층 조합을 모아 박스 번호를 붙입니다.
    existing_codes = conn.execute("SELECT code FROM locations WHERE code LIKE '%-%'").fetchall()
    location_slots = set()
    legacy_slots = set()
    for existing in existing_codes:
        match = re.fullmatch(r"([A-Z0-9]+)-(\d{4})", str(existing["code"]).upper())
        if match:
            zone, digits = match.groups()
            location_slots.add((zone, digits[0], digits[1], digits[2]))
            continue
        match = re.fullmatch(r"([A-Z0-9]+)-(\d{3})", str(existing["code"]).upper())
        if match:
            zone, digits = match.groups()
            legacy_slots.add((zone, "1", digits[0], digits[1]))

    slots = location_slots or legacy_slots
    if not slots:
        slots = {
            (zone, "1", str(rack), str(floor))
            for zone in (requested_zones or {"A", "B"})
            for rack in range(1, 6)
            for floor in range(1, 6)
        }
    slots = {
        (zone,
         row if dimensions["row"] else "1",
         rack if dimensions["rack"] else "1",
         floor if dimensions["floor"] else "1")
        for zone, row, rack, floor in slots
        if (not requested_zones or zone in requested_zones)
        and (not dimensions["row"] or not requested_rows or row in requested_rows)
        and (not dimensions["rack"] or not requested_racks or rack in requested_racks)
        and (not dimensions["floor"] or not requested_floors or floor in requested_floors)
    }

    count = 0
    with conn:
        for zone, row, rack, floor in sorted(slots):
            code = f"{zone}-{row}{rack}{floor}{box_num}"
            name, zone_name = database.parse_location_name(code)
            cur = conn.execute("INSERT OR IGNORE INTO locations (code, name, zone) VALUES (?, ?, ?)",
                               (code, name, zone_name))
            count += cur.rowcount
    conn.close()
    return jsonify({
        "success": True,
        "count": count,
        "box": box_num,
        "message": f"기존 1000번대 열/렉/층 조합에 {box_num}번 박스 자리를 {count}개 생성했습니다."
    })

@app.route("/api/locations/delete_group", methods=["POST"])
def api_locations_delete_group():
    """특정 렉 번호(100번대), 층수(10번대), 박스(1번대), 구역 전체 일괄 삭제"""
    data = request.json or {}
    del_type = data.get("type", "")
    target = str(data.get("target", "")).strip().upper()

    if not target:
        return jsonify({"success": False, "message": "삭제할 대상이 없습니다."}), 400

    conn = database.get_connection()
    suffix = "SUBSTR(l.code, INSTR(l.code, '-') + 1)"
    if del_type in {"row", "rack", "floor", "box"}:
        if not re.fullmatch(r"\d", target):
            conn.close()
            return jsonify({"success": False, "message": "번호대 값은 0~9의 한 자리 숫자여야 합니다."}), 400
        if del_type == "row":
            where, params, label = f"LENGTH({suffix}) = 4 AND SUBSTR({suffix}, 1, 1) = ?", (target,), f"{target}000번대 열"
        elif del_type == "rack":
            where = f"((LENGTH({suffix}) = 4 AND SUBSTR({suffix}, 2, 1) = ?) OR (LENGTH({suffix}) = 3 AND SUBSTR({suffix}, 1, 1) = ?))"
            params, label = (target, target), f"{target}00번대 렉"
        elif del_type == "floor":
            where = f"((LENGTH({suffix}) = 4 AND SUBSTR({suffix}, 3, 1) = ?) OR (LENGTH({suffix}) = 3 AND SUBSTR({suffix}, 2, 1) = ?))"
            params, label = (target, target), f"{target}층(10번대)"
        else:
            where, params, label = f"LENGTH({suffix}) IN (3, 4) AND SUBSTR({suffix}, -1, 1) = ?", (target,), f"{target}번 박스(1번대)"

        condition = f"{where} AND l.code LIKE '%-%' AND {suffix} NOT GLOB '*[^0-9]*'"
        assigned_count = conn.execute(
            f"SELECT COUNT(*) FROM items i JOIN locations l ON l.code = i.location_code WHERE {condition}", params
        ).fetchone()[0]
        if assigned_count:
            conn.close()
            return jsonify({"success": False, "message": f"{label}에 재고 {assigned_count}건이 연결되어 있어 삭제할 수 없습니다. 먼저 재고를 다른 자리로 이동해주세요."}), 409
        with conn:
            cur = conn.execute(f"DELETE FROM locations WHERE code IN (SELECT l.code FROM locations l WHERE {condition})", params)
            count = cur.rowcount
        msg = f"{label} 전체 {count}개 자리가 일괄 삭제되었습니다."
    elif del_type == "zone":
        zone_clean = target.replace("구역", "")
        if not re.fullmatch(r"[A-Z0-9]{1,5}", zone_clean):
            conn.close()
            return jsonify({"success": False, "message": "구역 코드는 영문 대문자와 숫자 1~5자로 입력해주세요."}), 400
        assigned_count = conn.execute(
            "SELECT COUNT(*) FROM items WHERE location_code LIKE ?", (f"{zone_clean}-%",)
        ).fetchone()[0]
        if assigned_count:
            conn.close()
            return jsonify({"success": False, "message": f"{zone_clean}구역에 상품 {assigned_count}건이 연결되어 있습니다. 먼저 재고조회에서 다른 구역으로 이동해주세요."}), 409
        with conn:
            cur = conn.execute("DELETE FROM locations WHERE code LIKE ? OR zone = ?", (f"{zone_clean}-%", f"{zone_clean}구역"))
            count = cur.rowcount
        msg = f"{zone_clean}구역 전체 {count}개 자리가 일괄 삭제되었습니다."
    else:
        conn.close()
        return jsonify({"success": False, "message": "알 수 없는 삭제 형식입니다."}), 400
    conn.close()
    return jsonify({"success": True, "count": count, "message": msg})

@app.route("/api/locations/generate_standard", methods=["POST"])
def api_locations_generate_standard():
    """A구역, B구역 1열 1~5번 렉 (1~5층, 박스 0~3번) 표준 4자리 세트 일괄 생성"""
    conn = database.get_connection()
    dimensions = get_location_dimension_settings(conn)
    count = 0
    with conn:
        for zone_char in ['A', 'B']:
            for row_num in ([1] if dimensions["row"] else [1]):
                for rack_num in (range(1, 6) if dimensions["rack"] else [1]):
                    for floor_num in (range(1, 6) if dimensions["floor"] else [1]):
                        for box_num in ([0, 1, 2, 3] if dimensions["box"] else [0]):
                            code = f"{zone_char}-{row_num}{rack_num}{floor_num}{box_num}"
                            name, zone = database.parse_location_name(code)
                            conn.execute("INSERT OR IGNORE INTO locations (code, name, zone) VALUES (?, ?, ?)", (code, name, zone))
                            count += 1
    conn.close()
    return jsonify({"success": True, "message": f"보관장소 {count}개 일괄 생성 완료!"})

if __name__ == "__main__":
    local_ip = get_local_ip()
    port = int(os.environ.get("PORT", 5000))
    print("=" * 60)
    print(f"📦 [카에루몰 스마트 창고 로케이션 시스템 서버 시작]")
    print(f"🖥️ PC 접속 주소:     http://localhost:{port}")
    print(f"📱 스마트폰 접속 주소: http://{local_ip}:{port}")
    print("=" * 60)
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
