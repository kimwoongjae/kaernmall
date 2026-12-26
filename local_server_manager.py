"""Run the KaeruMall warehouse app on Windows and update it from GitHub."""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from io import BytesIO
from pathlib import Path, PurePosixPath
from datetime import datetime


OWNER = "kimwoongjae"
REPOSITORY = "kaernmall"
BRANCH = "main"
POLL_SECONDS = 300
BACKUP_INTERVAL_SECONDS = 6 * 60 * 60
TUNNEL_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)
SCRIPT_DIR = Path(__file__).resolve().parent
PORT = int(os.environ.get("KAERU_LOCAL_PORT", "5055"))

LOCAL_APP_DATA = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
RUNTIME_DIR = LOCAL_APP_DATA / "KaeruMallWarehouse"
RELEASES_DIR = RUNTIME_DIR / "releases"
DATA_DIR = RUNTIME_DIR / "data"
BACKUP_DIR = RUNTIME_DIR / "backups"
CHAT_FILES_DIR = Path(os.environ.get("KAERU_CHAT_UPLOAD_DIR", r"C:\KaeruChatFiles"))
LOG_DIR = RUNTIME_DIR / "logs"
DB_PATH = DATA_DIR / "warehouse.db"
VENV_DIR = RUNTIME_DIR / "venv"
VENV_PYTHON = VENV_DIR / "Scripts" / "python.exe"
TUNNEL_LOG = LOG_DIR / "cloudflared.log"
URL_FILE = SCRIPT_DIR / "public_url.txt"
STOP_REQUEST_FILE = RUNTIME_DIR / "stop.request"
MANAGER_PID_FILE = RUNTIME_DIR / "manager.pid"

server_process: subprocess.Popen | None = None
tunnel_process: subprocess.Popen | None = None
tunnel_log_handle = None
active_release: Path | None = None
active_sha = ""
last_telegram_sent_url = ""
last_telegram_missing_notice_url = ""
next_telegram_retry_at = 0.0


def log(message: str) -> None:
    print(time.strftime("[%Y-%m-%d %H:%M:%S] ") + message, flush=True)


def run(command: list[str], *, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(command, cwd=cwd, text=True, encoding="utf-8", errors="replace", capture_output=True)
    if check and result.returncode:
        details = (result.stdout + "\n" + result.stderr).strip()
        raise RuntimeError(f"명령 실행 실패: {' '.join(command)}\n{details}")
    return result


def ensure_runtime() -> None:
    for path in (RUNTIME_DIR, RELEASES_DIR, DATA_DIR, LOG_DIR, BACKUP_DIR):
        path.mkdir(parents=True, exist_ok=True)
    if not DB_PATH.exists():
        source_db = SCRIPT_DIR / "warehouse.db"
        if source_db.exists():
            source = sqlite3.connect(f"file:{source_db.as_posix()}?mode=ro", uri=True)
            target = sqlite3.connect(DB_PATH)
            try:
                source.backup(target)
                log(f"기존 PC 데이터베이스를 안전하게 복사했습니다: {source_db}")
            finally:
                target.close()
                source.close()
        else:
            log("기존 PC 데이터베이스가 없어 새 데이터베이스로 시작합니다.")


def backup_local_data() -> None:
    """Save a consistent SQLite snapshot and preserve chat uploads on the PC."""
    if not DB_PATH.exists():
        log("자동 백업 대기: 창고 데이터베이스가 아직 생성되지 않았습니다.")
        return

    now = datetime.now()
    stamp = now.strftime("%Y-%m-%d_%H%M%S")
    snapshot = BACKUP_DIR / "warehouse_latest.db"
    temporary = BACKUP_DIR / f"warehouse_latest_{stamp}.db.tmp"
    source = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True, timeout=30)
    target = sqlite3.connect(temporary, timeout=30)
    try:
        source.backup(target)
        target.commit()
    finally:
        target.close()
        source.close()
    os.replace(temporary, snapshot)
    daily_snapshot = BACKUP_DIR / f"warehouse_{now:%Y-%m-%d}.db"
    if not daily_snapshot.exists():
        daily_temporary = daily_snapshot.with_suffix(".db.tmp")
        shutil.copy2(snapshot, daily_temporary)
        os.replace(daily_temporary, daily_snapshot)

    copied_files = 0
    if CHAT_FILES_DIR.is_dir():
        archived_chat_files = BACKUP_DIR / "chat_files"

        def copy_if_changed(source_path: str, target_path: str) -> str:
            nonlocal copied_files
            source_file = Path(source_path)
            target_file = Path(target_path)
            if (target_file.is_file() and target_file.stat().st_size == source_file.stat().st_size
                    and target_file.stat().st_mtime_ns >= source_file.stat().st_mtime_ns):
                return str(target_file)
            target_file.parent.mkdir(parents=True, exist_ok=True)
            result = shutil.copy2(source_file, target_file)
            copied_files += 1
            return result

        shutil.copytree(CHAT_FILES_DIR, archived_chat_files, dirs_exist_ok=True, copy_function=copy_if_changed)

    log(f"C드라이브 자동 백업 완료: {snapshot}, {daily_snapshot} (첨부파일 신규/변경 {copied_files}개)")


def latest_github_sha() -> str:
    url = f"https://api.github.com/repos/{OWNER}/{REPOSITORY}/commits/{BRANCH}"
    request = urllib.request.Request(
        url,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "KaeruMall-local-server"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"GitHub에서 최신 버전을 확인하지 못했습니다 (HTTP {exc.code}).") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"GitHub 연결 실패: {exc}") from exc
    sha = str(payload.get("sha", ""))
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise RuntimeError("GitHub에서 올바른 커밋 번호를 받지 못했습니다.")
    return sha


def safe_extract_release(archive_data: bytes, destination: Path) -> None:
    staging = destination.with_name(destination.name + ".tmp")
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    root_prefix: str | None = None
    try:
        with zipfile.ZipFile(BytesIO(archive_data)) as archive:
            for entry in archive.infolist():
                parts = PurePosixPath(entry.filename).parts
                if len(parts) < 2:
                    continue
                if root_prefix is None:
                    root_prefix = parts[0]
                if parts[0] != root_prefix:
                    continue
                relative = Path(*parts[1:])
                target = (staging / relative).resolve()
                if not target.is_relative_to(staging.resolve()):
                    raise RuntimeError("GitHub 압축 파일에 안전하지 않은 경로가 있습니다.")
                if entry.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(entry) as source, target.open("wb") as output:
                        shutil.copyfileobj(source, output)
        if not (staging / "app.py").exists() or not (staging / "requirements.txt").exists():
            raise RuntimeError("내려받은 GitHub 버전에 사이트 실행 파일이 없습니다.")
        if destination.exists():
            shutil.rmtree(destination)
        staging.replace(destination)
    except Exception:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise


def prepare_release(sha: str) -> Path:
    release = RELEASES_DIR / sha
    if release.exists():
        return release
    log(f"GitHub에서 사이트 파일을 내려받습니다: {sha[:12]}")
    url = f"https://api.github.com/repos/{OWNER}/{REPOSITORY}/zipball/{sha}"
    request = urllib.request.Request(url, headers={"User-Agent": "KaeruMall-local-server"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            archive_data = response.read()
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as exc:
        raise RuntimeError(f"사이트 파일을 내려받지 못했습니다: {exc}") from exc
    safe_extract_release(archive_data, release)
    return release


def ensure_venv() -> None:
    if not VENV_PYTHON.exists():
        log("전용 Python 환경을 준비합니다.")
        run([sys.executable, "-m", "venv", str(VENV_DIR)])


def install_dependencies(release: Path) -> None:
    log("사이트에 필요한 Python 패키지를 확인합니다.")
    run([str(VENV_PYTHON), "-m", "pip", "install", "--disable-pip-version-check", "-r", str(release / "requirements.txt")])
    run([str(VENV_PYTHON), "-m", "pip", "install", "--disable-pip-version-check", "waitress>=3.0.0"])


def app_environment(release: Path) -> dict[str, str]:
    env = os.environ.copy()
    env["WAREHOUSE_DB_PATH"] = str(DB_PATH)
    env["PYTHONPATH"] = str(release)
    env["PYTHONIOENCODING"] = "utf-8"
    env["FLASK_DEBUG"] = "0"
    env["KAERU_LOCAL_PORT"] = str(PORT)
    return env


def start_server(release: Path) -> None:
    global server_process, active_release
    command = [
        str(VENV_PYTHON), "-c",
        "from waitress import serve; from app import app; serve(app, host='127.0.0.1', port=int(__import__('os').environ.get('KAERU_LOCAL_PORT', '5055')), threads=8)",
    ]
    server_process = subprocess.Popen(command, cwd=release, env=app_environment(release))
    active_release = release
    log(f"사이트 서버 실행 중: http://127.0.0.1:{PORT} (GitHub {release.name[:12]})")


def stop_server() -> None:
    global server_process
    if server_process and server_process.poll() is None:
        server_process.terminate()
        try:
            server_process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server_process.kill()
            server_process.wait(timeout=5)
    server_process = None


def set_public_url(value: str | None) -> None:
    try:
        if value:
            URL_FILE.write_text(value + "\n", encoding="utf-8")
        elif URL_FILE.exists():
            URL_FILE.unlink()
    except OSError as exc:
        log(f"URL 파일 저장 실패: {exc}")


def read_telegram_config() -> tuple[str, str]:
    config_path = SCRIPT_DIR / "telegram_api.txt"
    if not config_path.exists():
        return "", ""
    values: dict[str, str] = {}
    try:
        for line in config_path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip().upper()] = value.strip()
    except OSError as exc:
        log(f"Telegram 설정 파일을 읽지 못했습니다: {exc}")
        return "", ""
    token = values.get("BOT_TOKEN") or values.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = values.get("CHAT_ID") or values.get("TELEGRAM_CHAT_ID", "")
    if token.lower().startswith("your_") or chat_id.lower().startswith("your_"):
        return "", ""
    return token, chat_id


def notify_telegram(public_url: str) -> bool:
    global last_telegram_sent_url, last_telegram_missing_notice_url, next_telegram_retry_at
    if not public_url or last_telegram_sent_url == public_url:
        return last_telegram_sent_url == public_url

    token, chat_id = read_telegram_config()
    if not token or not chat_id:
        if last_telegram_missing_notice_url != public_url:
            log("Telegram 알림 대기 중: telegram_api.txt에 BOT_TOKEN과 CHAT_ID를 입력하세요.")
            last_telegram_missing_notice_url = public_url
        return False

    now = time.monotonic()
    if now < next_telegram_retry_at:
        return False
    next_telegram_retry_at = now + 30

    endpoint = f"https://api.telegram.org/bot{token}/sendMessage"
    body = json.dumps({
        "chat_id": chat_id,
        "text": f"카에루몰 메인 컴퓨터 서버 주소가 준비됐습니다.\n{public_url}",
        "disable_web_page_preview": True,
    }).encode("utf-8")
    request = urllib.request.Request(
        endpoint,
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": "KaeruMall-local-server"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            result = json.load(response)
        if not result.get("ok"):
            log("Telegram 전송 실패: Bot Token 또는 Chat ID를 확인하세요.")
            return False
    except urllib.error.HTTPError as exc:
        log(f"Telegram 전송 실패 (HTTP {exc.code}). Bot Token과 Chat ID를 확인하세요.")
        return False
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        log(f"Telegram 연결 실패: {exc}")
        return False

    last_telegram_sent_url = public_url
    last_telegram_missing_notice_url = ""
    log("새 서버 주소를 Telegram으로 전송했습니다.")
    return True


def start_tunnel() -> None:
    global tunnel_process, tunnel_log_handle
    cloudflared = shutil.which("cloudflared")
    if not cloudflared:
        raise RuntimeError("cloudflared를 찾을 수 없습니다. 네이버연동 컴퓨터에 Cloudflare Tunnel을 설치해주세요.")
    if tunnel_log_handle:
        tunnel_log_handle.close()
    tunnel_log_handle = TUNNEL_LOG.open("w", encoding="utf-8", errors="replace")
    protocol = os.environ.get("CLOUDFLARED_PROTOCOL", "http2").strip().lower()
    if protocol not in {"http2", "quic", "auto"}:
        protocol = "http2"
    edge_ip_version = os.environ.get("CLOUDFLARED_EDGE_IP_VERSION", "4").strip().lower()
    if edge_ip_version not in {"4", "6", "auto"}:
        edge_ip_version = "4"
    tunnel_process = subprocess.Popen(
        [
            cloudflared, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{PORT}",
            "--protocol", protocol, "--edge-ip-version", edge_ip_version,
        ],
        cwd=RUNTIME_DIR,
        stdout=tunnel_log_handle,
        stderr=subprocess.STDOUT,
    )
    set_public_url(None)
    log(f"Cloudflare 임시 HTTPS 주소를 여는 중입니다 (protocol={protocol}, IPv{edge_ip_version}).")


def update_public_url() -> None:
    try:
        contents = TUNNEL_LOG.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return
    matches = TUNNEL_URL_RE.findall(contents)
    if matches:
        url = matches[-1]
        old = URL_FILE.read_text(encoding="utf-8").strip() if URL_FILE.exists() else ""
        if url != old:
            set_public_url(url)
            log(f"외부 접속 주소: {url}")
            log(f"주소 파일: {URL_FILE}")
        notify_telegram(url)


def prune_releases(keep_sha: str) -> None:
    releases = sorted((p for p in RELEASES_DIR.iterdir() if p.is_dir() and p.name != keep_sha), key=lambda p: p.stat().st_mtime, reverse=True)
    for release in releases[2:]:
        shutil.rmtree(release, ignore_errors=True)


def stop_children() -> None:
    global tunnel_process, tunnel_log_handle
    stop_server()
    if tunnel_process and tunnel_process.poll() is None:
        tunnel_process.terminate()
        try:
            tunnel_process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            tunnel_process.kill()
            tunnel_process.wait(timeout=5)
    tunnel_process = None
    if tunnel_log_handle:
        tunnel_log_handle.close()
        tunnel_log_handle = None


def main() -> int:
    global active_sha
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ensure_runtime()
    STOP_REQUEST_FILE.unlink(missing_ok=True)
    MANAGER_PID_FILE.write_text(str(os.getpid()), encoding="ascii")
    log("카에루몰 메인 컴퓨터 서버 관리자를 시작합니다.")
    log(f"창고 데이터 파일: {DB_PATH}")
    log(f"자동 백업 폴더: {BACKUP_DIR}")
    log(f"GitHub 업데이트 확인 간격: {POLL_SECONDS}초")

    try:
        ensure_venv()
        active_sha = latest_github_sha()
        release = prepare_release(active_sha)
        install_dependencies(release)
        start_server(release)
        start_tunnel()

        next_poll = time.monotonic()
        next_url_check = time.monotonic()
        next_backup = 0.0
        while True:
            if STOP_REQUEST_FILE.exists():
                STOP_REQUEST_FILE.unlink(missing_ok=True)
                log("종료 요청을 받았습니다. 사이트 서버와 터널을 닫습니다.")
                stop_children()
                set_public_url(None)
                return 0

            now = time.monotonic()
            if now >= next_backup:
                try:
                    backup_local_data()
                except Exception as exc:
                    log(f"C드라이브 자동 백업 실패: {exc}")
                next_backup = time.monotonic() + BACKUP_INTERVAL_SECONDS

            if now >= next_url_check:
                update_public_url()
                next_url_check = now + 2

            if server_process and server_process.poll() is not None:
                log("사이트 서버가 종료되어 5초 후 다시 시작합니다.")
                time.sleep(5)
                start_server(active_release)

            if tunnel_process and tunnel_process.poll() is not None:
                exit_code = tunnel_process.returncode
                try:
                    tunnel_lines = TUNNEL_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-12:]
                    for line in tunnel_lines:
                        log(f"cloudflared: {line}")
                except OSError:
                    pass
                log(f"Cloudflare Tunnel이 종료됐습니다 (exit={exit_code}). 15초 후 다시 연결합니다.")
                set_public_url(None)
                time.sleep(15)
                start_tunnel()
                next_url_check = time.monotonic()

            if now >= next_poll:
                try:
                    latest_sha = latest_github_sha()
                    if latest_sha != active_sha:
                        log(f"GitHub 새 버전을 발견했습니다: {latest_sha[:12]}")
                        new_release = prepare_release(latest_sha)
                        install_dependencies(new_release)
                        stop_server()
                        active_sha = latest_sha
                        start_server(new_release)
                        prune_releases(active_sha)
                        log("사이트 업데이트 적용 완료. Render는 GitHub 자동 배포를 계속 사용합니다.")
                except Exception as exc:
                    log(f"업데이트 확인/적용 실패. 현재 실행 중인 버전을 유지합니다: {exc}")
                next_poll = time.monotonic() + POLL_SECONDS

            time.sleep(1)
    except KeyboardInterrupt:
        log("종료 요청을 받았습니다. 사이트 서버와 터널을 닫습니다.")
        stop_children()
        set_public_url(None)
        return 0
    except Exception as exc:
        log(f"시작 실패: {exc}")
        stop_children()
        return 1
    finally:
        try:
            if MANAGER_PID_FILE.read_text(encoding="ascii").strip() == str(os.getpid()):
                MANAGER_PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        STOP_REQUEST_FILE.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
