import os, sys, socket, webbrowser, time, subprocess

def get_local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

if __name__ == "__main__":
    local_ip = get_local_ip()
    port = 5000
    url = f"http://localhost:{port}"
    mobile_url = f"http://{local_ip}:{port}"

    print("=" * 65)
    print("   📦 카에루몰 스마트 창고 로케이션 & QR 관리 서버 시작")
    print("=" * 65)
    print(f"🖥️  관리자 PC 접속 주소:     {url}")
    print(f"📱 스마트폰 현장 접속 주소: {mobile_url}")
    print("=" * 65)
    print("💡 Android는 같은 Wi-Fi에서 아래 주소로 접속할 수 있습니다.")
    print(f"   {mobile_url}")
    print("📱 iPhone Safari 카메라 스캔은 HTTPS 주소가 필요합니다.")
    print("   Render/Railway 등에 HTTPS로 배포한 주소를 사용해주세요.")
    print("=" * 65)
    print("서버를 종료하려면 이 창을 닫거나 Ctrl+C를 누르세요.\n")

    # 브라우저 자동 오픈
    try:
        webbrowser.open(url)
    except Exception:
        pass

    # Flask 앱 실행
    from app import app
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
