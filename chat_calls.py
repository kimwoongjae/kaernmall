"""Browser voice calls, signaling and speech transcription for work chat."""
import json
import datetime
import os
import sqlite3
import threading
import time
import urllib.request
import urllib.error
import uuid

from flask import Blueprint, jsonify, request

import database
import chat_archive


def create_call_blueprint(account_id, api_token):
    bp = Blueprint('chat_calls', __name__, url_prefix='/api/chat/calls')
    worker_lock = threading.Lock()
    worker_started = False

    def initialize():
        conn = database.get_connection()
        try:
            with conn:
                conn.executescript("""
                    CREATE TABLE IF NOT EXISTS call_presence (
                        client_id TEXT PRIMARY KEY, worker TEXT NOT NULL, seen REAL NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS voice_calls (
                        id TEXT PRIMARY KEY, room_id INTEGER NOT NULL,
                        caller TEXT NOT NULL, callee TEXT NOT NULL,
                        caller_name TEXT NOT NULL, callee_name TEXT NOT NULL,
                        status TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL,
                        summary_message_id INTEGER, archive_path TEXT
                    );
                    CREATE TABLE IF NOT EXISTS voice_signals (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, call_id TEXT NOT NULL,
                        target TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL
                    );
                    CREATE INDEX IF NOT EXISTS idx_voice_signals_target ON voice_signals(call_id, target, id);
                    CREATE TABLE IF NOT EXISTS voice_chunks (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, call_id TEXT NOT NULL,
                        client_id TEXT NOT NULL, sequence INTEGER NOT NULL, started REAL NOT NULL,
                        audio BLOB, transcript TEXT, status TEXT NOT NULL DEFAULT 'pending',
                        attempts INTEGER NOT NULL DEFAULT 0, updated REAL NOT NULL,
                        UNIQUE(call_id, client_id, sequence)
                    );
                """)
                columns = {row['name'] for row in conn.execute('PRAGMA table_info(voice_calls)')}
                if 'archive_path' not in columns:
                    conn.execute('ALTER TABLE voice_calls ADD COLUMN archive_path TEXT')
        finally:
            conn.close()

    initialize()

    def client_id(value):
        value = str(value or '')
        try:
            return value if str(uuid.UUID(value)) == value else ''
        except ValueError:
            return ''

    def participant(conn, call_id, client):
        return conn.execute(
            "SELECT * FROM voice_calls WHERE id = ? AND (caller = ? OR callee = ?)",
            (call_id, client, client),
        ).fetchone()

    def transcribe(audio):
        url = f'https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/run/@cf/openai/whisper'
        req = urllib.request.Request(url, data=audio, method='POST', headers={
            'Authorization': f'Bearer {api_token}', 'Content-Type': 'audio/wav',
        })
        with urllib.request.urlopen(req, timeout=90) as response:
            result = json.loads(response.read().decode('utf-8'))
        if not result.get('success'):
            raise RuntimeError('Cloudflare 음성 변환 실패')
        return str((result.get('result') or {}).get('text') or '').strip()

    def publish_finished(conn, now):
        calls = conn.execute(
            "SELECT * FROM voice_calls WHERE status = 'ended' "
            "AND summary_message_id IS NULL AND updated < ?", (now - 20,),
        ).fetchall()
        for call in calls:
            conn.execute('BEGIN IMMEDIATE')
            current = conn.execute('SELECT summary_message_id, archive_path, updated FROM voice_calls WHERE id = ?', (call['id'],)).fetchone()
            if current['summary_message_id'] and current['archive_path']:
                conn.rollback()
                continue
            if current['updated'] >= now - 20:
                conn.rollback()
                continue
            chunks = conn.execute(
                "SELECT client_id, started, transcript, status FROM voice_chunks WHERE call_id = ? ORDER BY started, id",
                (call['id'],),
            ).fetchall()
            if any(c['status'] in ('pending', 'processing') for c in chunks):
                conn.rollback()
                continue
            names = {call['caller']: call['caller_name'], call['callee']: call['callee_name']}
            lines = [f"통화 기록 · {call['caller_name']} / {call['callee_name']}"]
            for chunk in chunks:
                if chunk['transcript']:
                    stamp = datetime.datetime.fromtimestamp(chunk['started'], database.APP_TIMEZONE).strftime('%H:%M:%S')
                    lines.append(f"[{stamp}] {names.get(chunk['client_id'], '작업자')}: {chunk['transcript']}")
                elif chunk['status'] == 'failed':
                    lines.append(f"[{names.get(chunk['client_id'], '작업자')}] 일부 음성 변환 실패")
            if len(lines) == 1:
                lines.append('인식된 음성이 없습니다.')
            created = datetime.datetime.fromtimestamp(call['created'], database.APP_TIMEZONE)
            transcript = (
                f"통화일시: {created.strftime('%Y-%m-%d %H:%M:%S')}\n"
                f"발신자: {call['caller_name']}\n"
                f"수신자: {call['callee_name']}\n"
                f"상태: {call['status']}\n\n"
                + '\n'.join(lines[1:]) + '\n'
            )
            stamp = created.strftime('%Y%m%d_%H%M%S')
            caller_file = chat_archive.safe_room_name(call['caller_name'])
            callee_file = chat_archive.safe_room_name(call['callee_name'])
            relative = f"통화내역/{created.strftime('%Y-%m-%d')}/{stamp}_{caller_file}_{callee_file}_{call['id'][:8]}.txt"
            archive_path = chat_archive.chat_root() / relative
            with conn:
                archive_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = archive_path.with_name('.' + archive_path.name + '.tmp')
                try:
                    temporary.write_text(transcript, encoding='utf-8-sig')
                    os.replace(temporary, archive_path)
                finally:
                    temporary.unlink(missing_ok=True)
                summary_id = current['summary_message_id']
                if not summary_id:
                    cursor = conn.execute(
                        "INSERT INTO chat_messages (worker, message, created_at, source, room_id) VALUES (?, ?, ?, 'call', ?)",
                        ('통화 기록', '\n'.join(lines), database.local_now_str(), call['room_id']),
                    )
                    summary_id = cursor.lastrowid
                conn.execute("UPDATE voice_calls SET summary_message_id = ?, archive_path = ? WHERE id = ?",
                             (summary_id, relative.replace('\\', '/'), call['id']))
            chat_archive.refresh_archive(call['room_id'])

    def process_audio():
        while True:
            row = None
            conn = database.get_connection()
            try:
                now = time.time()
                with conn:
                    conn.execute("UPDATE voice_calls SET status = 'expired', updated = ? "
                                 "WHERE status = 'ringing' AND updated < ?", (now, now - 60))
                    conn.execute("UPDATE voice_calls SET status = 'ended', updated = ? "
                                 "WHERE status = 'active' AND updated < ?", (now, now - 120))
                    conn.execute("UPDATE voice_chunks SET status = 'pending' WHERE status = 'processing' AND updated < ?",
                                 (now - 180,))
                if account_id and api_token:
                    # Claim one chunk atomically, including across Gunicorn workers.
                    with conn:
                        conn.execute('BEGIN IMMEDIATE')
                        row = conn.execute("SELECT * FROM voice_chunks WHERE status = 'pending' ORDER BY id LIMIT 1").fetchone()
                        if row:
                            conn.execute("UPDATE voice_chunks SET status = 'processing', updated = ? WHERE id = ?",
                                         (now, row['id']))
                if row:
                    try:
                        text = transcribe(bytes(row['audio']))
                        with conn:
                            conn.execute("UPDATE voice_chunks SET transcript = ?, audio = NULL, status = 'done', updated = ? WHERE id = ?",
                                         (text, time.time(), row['id']))
                    except Exception:
                        attempts = row['attempts'] + 1
                        with conn:
                            conn.execute("UPDATE voice_chunks SET status = ?, attempts = ?, updated = ? WHERE id = ?",
                                         ('failed' if attempts >= 3 else 'pending', attempts, time.time(), row['id']))
                        time.sleep(2)
                publish_finished(conn, time.time())
            except Exception:
                time.sleep(3)
            finally:
                conn.close()
            time.sleep(1 if row else 5)

    def start_worker():
        nonlocal worker_started
        with worker_lock:
            if not worker_started:
                threading.Thread(target=process_audio, daemon=True, name='voice-transcription').start()
                worker_started = True

    @bp.before_request
    def start_processing():
        start_worker()

    @bp.route('/presence', methods=['POST'])
    def presence():
        data = request.get_json(silent=True) or {}
        client = client_id(data.get('client_id'))
        name = str(data.get('worker') or '').strip()[:60]
        if not client or not name:
            return jsonify(success=False, message='작업자 정보를 확인해주세요.'), 400
        now = time.time()
        conn = database.get_connection()
        try:
            with conn:
                conn.execute('INSERT OR REPLACE INTO call_presence (client_id, worker, seen) VALUES (?, ?, ?)',
                             (client, name, now))
                conn.execute("UPDATE voice_calls SET updated = ? WHERE status = 'active' AND (caller = ? OR callee = ?)",
                             (now, client, client))
            users = [dict(row) for row in conn.execute(
                'SELECT client_id, worker FROM call_presence WHERE seen > ? AND client_id <> ? ORDER BY worker',
                (now - 30, client),
            )]
            calls = [dict(row) for row in conn.execute(
                "SELECT * FROM voice_calls WHERE (caller = ? OR callee = ?) AND status IN ('ringing', 'active') "
                "ORDER BY created DESC LIMIT 4", (client, client),
            )]
            return jsonify(success=True, users=users, calls=calls, transcription_available=bool(account_id and api_token))
        finally:
            conn.close()

    @bp.route('', methods=['POST'])
    def start_call():
        data = request.get_json(silent=True) or {}
        caller, callee = client_id(data.get('client_id')), client_id(data.get('target'))
        try:
            room = int(data.get('room_id', 1))
        except (TypeError, ValueError):
            return jsonify(success=False, message='채팅방 정보가 올바르지 않습니다.'), 400
        if not caller or not callee or caller == callee or data.get('consent') is not True:
            return jsonify(success=False, message='상대와 녹취 동의를 확인해주세요.'), 400
        if not account_id or not api_token:
            return jsonify(success=False, message='서버의 Cloudflare AI 설정이 필요합니다.'), 503
        conn = database.get_connection()
        try:
            now = time.time()
            with conn:
                conn.execute('BEGIN IMMEDIATE')
                users = {row['client_id']: row['worker'] for row in conn.execute(
                    'SELECT client_id, worker FROM call_presence WHERE client_id IN (?, ?) AND seen > ?',
                    (caller, callee, now - 30),
                )}
                if len(users) != 2 or not conn.execute('SELECT 1 FROM chat_rooms WHERE id = ?', (room,)).fetchone():
                    return jsonify(success=False, message='상대가 접속 중인지 확인해주세요.'), 404
                busy = conn.execute("SELECT 1 FROM voice_calls WHERE status IN ('ringing', 'active') "
                                    'AND (caller IN (?, ?) OR callee IN (?, ?)) AND updated > ?',
                                    (caller, callee, caller, callee, now - 120)).fetchone()
                if busy:
                    return jsonify(success=False, message='상대 또는 내가 통화 중입니다.'), 409
                call_id = str(uuid.uuid4())
                conn.execute('INSERT INTO voice_calls (id, room_id, caller, callee, caller_name, callee_name, status, created, updated) '
                             "VALUES (?, ?, ?, ?, ?, ?, 'ringing', ?, ?)",
                             (call_id, room, caller, callee, users[caller], users[callee], now, now))
            return jsonify(success=True, call_id=call_id)
        finally:
            conn.close()

    @bp.route('/leave', methods=['POST'])
    def leave():
        data = request.get_json(silent=True) or {}
        client = client_id(data.get('client_id'))
        if not client:
            return jsonify(success=False), 400
        conn = database.get_connection()
        try:
            with conn:
                conn.execute('DELETE FROM call_presence WHERE client_id = ?', (client,))
            return jsonify(success=True)
        finally:
            conn.close()

    @bp.route('/<call_id>/action', methods=['POST'])
    def action(call_id):
        data = request.get_json(silent=True) or {}
        client, action_name = client_id(data.get('client_id')), data.get('action')
        conn = database.get_connection()
        try:
            with conn:
                conn.execute('BEGIN IMMEDIATE')
                call = participant(conn, call_id, client)
                if not call:
                    return jsonify(success=False, message='통화를 찾지 못했습니다.'), 404
                if action_name == 'accept' and call['status'] == 'ringing' and client == call['callee'] and data.get('consent') is True:
                    status = 'active'
                elif action_name == 'decline' and call['status'] == 'ringing' and client == call['callee']:
                    status = 'declined'
                elif action_name == 'end' and call['status'] in ('ringing', 'active'):
                    status = 'ended'
                else:
                    return jsonify(success=False, message='통화 상태가 변경되었습니다.'), 409
                conn.execute('UPDATE voice_calls SET status = ?, updated = ? WHERE id = ?', (status, time.time(), call_id))
            return jsonify(success=True)
        finally:
            conn.close()

    @bp.route('/<call_id>/signals', methods=['GET', 'POST'])
    def signals(call_id):
        data = request.get_json(silent=True) or {} if request.method == 'POST' else request.args
        client = client_id(data.get('client_id'))
        conn = database.get_connection()
        try:
            call = participant(conn, call_id, client)
            if not call:
                return jsonify(success=False, message='통화를 찾지 못했습니다.'), 404
            if request.method == 'POST':
                kind, value = data.get('kind'), data.get('data')
                if call['status'] != 'active' or kind not in ('offer', 'answer', 'ice') or len(json.dumps(value)) > 64000:
                    return jsonify(success=False, message='연결 정보가 올바르지 않습니다.'), 400
                target = call['callee'] if client == call['caller'] else call['caller']
                with conn:
                    conn.execute('INSERT INTO voice_signals (call_id, target, kind, data) VALUES (?, ?, ?, ?)',
                                 (call_id, target, kind, json.dumps(value)))
                return jsonify(success=True)
            try:
                after = max(0, int(data.get('after', 0)))
            except (TypeError, ValueError):
                return jsonify(success=False), 400
            rows = conn.execute('SELECT id, kind, data FROM voice_signals WHERE call_id = ? AND target = ? AND id > ? ORDER BY id',
                                (call_id, client, after)).fetchall()
            return jsonify(success=True, status=call['status'], signals=[
                {'id': row['id'], 'kind': row['kind'], 'data': json.loads(row['data'])} for row in rows
            ])
        finally:
            conn.close()

    @bp.route('/<call_id>/audio', methods=['POST'])
    def audio_chunk(call_id):
        client = client_id(request.form.get('client_id'))
        try:
            sequence = int(request.form.get('sequence', ''))
            started = float(request.form.get('started', ''))
        except (TypeError, ValueError):
            return jsonify(success=False), 400
        audio = request.files.get('audio')
        content = audio.read(2 * 1024 * 1024 + 1) if audio else b''
        if sequence < 0 or not content.startswith(b'RIFF') or len(content) > 2 * 1024 * 1024:
            return jsonify(success=False, message='음성 형식이 올바르지 않습니다.'), 400
        conn = database.get_connection()
        try:
            with conn:
                conn.execute('BEGIN IMMEDIATE')
                call = participant(conn, call_id, client)
                if not call or call['status'] not in ('active', 'ended') or call['summary_message_id']:
                    return jsonify(success=False, message='통화 기록이 닫혔습니다.'), 409
                conn.execute('INSERT OR IGNORE INTO voice_chunks (call_id, client_id, sequence, started, audio, updated) '
                             'VALUES (?, ?, ?, ?, ?, ?)', (call_id, client, sequence, started, content, time.time()))
                if call['status'] == 'ended':
                    conn.execute('UPDATE voice_calls SET updated = ? WHERE id = ?', (time.time(), call_id))
            return jsonify(success=True)
        finally:
            conn.close()

    @bp.route('/ice-servers')
    def ice_servers():
        try:
            servers = json.loads(os.environ.get('CHAT_ICE_SERVERS', ''))
            if not isinstance(servers, list) or not servers:
                raise ValueError()
        except (ValueError, TypeError):
            servers = [{'urls': 'stun:stun.l.google.com:19302'}]
        return jsonify(iceServers=servers)

    return bp
