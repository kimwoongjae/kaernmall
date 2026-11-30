"""Run and keep the KaeruMall warehouse app updated on this Windows PC."""

from __future__ import annotations

import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path


REPO_URL = "https://github.com/kimwoongjae/kaernmall.git"
BRANCH = "main"
POLL_SECONDS = 60
TUNNEL_URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com", re.IGNORECASE)
SCRIPT_DIR = Path(__file__).resolve().parent
PORT = int(os.environ.get("KAERU_LOCAL_PORT", "5055"))

LOCAL_APP_DATA = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local"))
RUNTIME_DIR = LOCAL_APP_DATA / "KaeruMallWarehouse"
SOURCE_DIR = RUNTIME_DIR / "source"
RELEASES_DIR = RUNTIME_DIR / "releases"
DATA_DIR = RUNTIME_DIR / "data"
LOG_DIR = RUNTIME_DIR / "logs"
DB_PATH = DATA_DIR / "warehouse.db"
VENV_DIR = RUNTIME_DIR / "venv"
VENV_PYTHON = VENV_DIR / "Scripts" / "python.exe"
TUNNEL_LOG = LOG_DIR / "cloudflared.log"
URL_FILE = SCRIPT_DIR / "public_url.txt"

server_process: subprocess.Popen | None = None
tunnel_process: subprocess.Popen | None = None
tunnel_log_handle = None
active_release: Path | None = None
active_sha = ""


def log(message: str) -> None:
    print(time.strftime("[%Y-%m-%d %H:%M:%S] ") + message, flush=True)


def run(command: list[str], *, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(command, cwd=cwd, text=True, encoding="utf-8", errors="replace", capture_output=True)
    if check and result.returncode:
        details = (result.stdout + "\n" + result.stderr).strip()
        raise RuntimeError(f"명령 실행 실패: {' '.join(command)}\n{details}")
    return result


def ensure_runtime() -> None:
    for path in (RUNTIME_DIR, RELEASES_DIR, DATA_DIR, LOG_DIR):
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


def ensure_source() -> None:
    if not (SOURCE_DIR / ".git").exists():
        if SOURCE_DIR.exists():
            shutil.rmtree(SOURCE_DIR)
        log("GitHub 저장소를 메인 컴퓨터용 폴더에 처음 내려받습니다.")
        run(["git", "clone", "--branch", BRANCH, "--single-branch", REPO_URL, str(SOURCE_DIR)])
    else:
        origin = run(["git", "remote", "get-url", "origin"], cwd=SOURCE_DIR).stdout.strip()
        if origin.rstrip("/") != REPO_URL.rstrip("/"):
            raise RuntimeError(f"저장소 주소가 예상과 다릅니다: {origin}")


def fetch_latest() -> str:
    run(["git", "fetch", "--quiet", "origin", BRANCH], cwd=SOURCE_DIR)
    return run(["git", "rev-parse", f"origin/{BRANCH}"], cwd=SOURCE_DIR).stdout.strip()


def prepare_release(sha: str) -> Path:
    release = RELEASES_DIR / sha
    if not release.exists():
        run(["git", "worktree", "add", "--detach", str(release), sha], cwd=SOURCE_DIR)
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
    return env


def start_server(release: Path) -> None:
    global server_process, active_release
    command = [
        str(VENV_PYTHON), "-c",
        "from waitress import serve; from app import app; serve(app, host='127.0.0.1', port=int(__import__('os').environ.get('KAERU_LOCAL_PORT', '5055')), threads=8)",
    ]
    env = app_environment(release)
    env["KAERU_LOCAL_PORT"] = str(PORT)
    server_process = subprocess.Popen(command, cwd=release, env=env)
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


def start_tunnel() -> None:
    global tunnel_process, tunnel_log_handle
    cloudflared = shutil.which("cloudflared")
    if not cloudflared:
        raise RuntimeError("cloudflared를 찾을 수 없습니다. Cloudflare Tunnel을 설치해주세요.")
    if tunnel_log_handle:
        tunnel_log_handle.close()
    tunnel_log_handle = TUNNEL_LOG.open("w", encoding="utf-8", errors="replace")
    tunnel_process = subprocess.Popen(
        [cloudflared, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{PORT}"],
        cwd=RUNTIME_DIR,
        stdout=tunnel_log_handle,
        stderr=subprocess.STDOUT,
    )
    set_public_url(None)
    log("Cloudflare 임시 HTTPS 주소를 여는 중입니다.")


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


def prune_releases(keep: set[str]) -> None:
    releases = sorted((p for p in RELEASES_DIR.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime, reverse=True)
    for release in releases[3:]:
        if release.name in keep:
            continue
        result = run(["git", "worktree", "remove", "--force", str(release)], cwd=SOURCE_DIR, check=False)
        if result.returncode == 0:
            log(f"오래된 사이트 버전을 정리했습니다: {release.name[:12]}")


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
    log("카에루몰 메인 컴퓨터 서버 관리자를 시작합니다.")
    log(f"창고 데이터 파일: {DB_PATH}")
    log(f"GitHub 업데이트 확인 간격: {POLL_SECONDS}초")

    try:
        ensure_source()
        ensure_venv()
        active_sha = fetch_latest()
        release = prepare_release(active_sha)
        install_dependencies(release)
        start_server(release)
        start_tunnel()

        next_poll = time.monotonic()
        next_url_check = time.monotonic()
        while True:
            now = time.monotonic()
            if now >= next_url_check:
                update_public_url()
                next_url_check = now + 2

            if server_process and server_process.poll() is not None:
                log("사이트 서버가 종료되어 5초 후 다시 시작합니다.")
                time.sleep(5)
                start_server(active_release)

            if tunnel_process and tunnel_process.poll() is not None:
                log("Cloudflare Tunnel이 종료되어 다시 연결합니다.")
                time.sleep(3)
                start_tunnel()
                next_url_check = time.monotonic()

            if now >= next_poll:
                try:
                    latest_sha = fetch_latest()
                    if latest_sha != active_sha:
                        log(f"GitHub 새 버전을 발견했습니다: {latest_sha[:12]}")
                        new_release = prepare_release(latest_sha)
                        install_dependencies(new_release)
                        stop_server()
                        active_sha = latest_sha
                        start_server(new_release)
                        prune_releases({active_sha, new_release.name})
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


if __name__ == "__main__":
    raise SystemExit(main())
