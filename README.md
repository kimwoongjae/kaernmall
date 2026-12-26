# 📦 카에루몰 스마트 창고 로케이션 & QR 관리 시스템

스마트폰 여러 대에서 동시에 접속하여 창고 선반(자리) QR과 상품 라벨지 QR을 스캔하고, 실시간으로 보관 위치를 저장 및 조회하는 모바일 친화적 웹 애플리케이션입니다.

---

## 🚀 주요 기능

1. **📱 모바일 QR 카메라 스캐너 (`/scanner`)**
   - 별도 앱 설치 없이 스마트폰 브라우저에서 바로 카메라 스캔 지원 (HTML5 QR Code)
   - 선반의 **[자리 QR]** 스캔 시 현재 위치 자동 고정 (예: `A-01`)
   - **[상품 라벨지 QR]** 스캔 시 접수번호(단건/다건) 및 고객명을 자동 파싱하여 해당 자리에 1초 만에 저장
   - 스캔 성공 시 오디오 비프음 및 진동 피드백

2. **🏷️ 자리(선반) QR 라벨 인쇄 (`/locations`)**
   - 창고 선반/랙에 부착할 자리용 QR 코드 라벨(예: `A-01`, `B-02` 등) 생성
   - 60x40mm 라벨 프린터(Xprinter) 및 일반 A4 출력 지원

3. **📋 실시간 재고 & 자리 검색 대시보드 (`/inventory`)**
   - 접수번호, 고객명, 또는 자리 코드로 현재 보관 중인 위치 실시간 검색
   - 보관 자리 이동 및 출고 완료 처리 기능 지원

---

## 💻 로컬 실행 방법 (PC)

```bash
# 1. 패키지 설치
pip install -r requirements.txt

# 2. 서버 실행
python server_launcher.py
```

- **관리자 PC 접속:** `http://localhost:5000`
- **Android 스마트폰:** 같은 Wi-Fi에서 `http://[PC_IP주소]:5000` 접속 가능
- **iPhone (Safari):** 카메라 보안 정책상 PC의 로컬 IP 주소로 접속하는 HTTP 페이지에서는 스캔할 수 없습니다. 아래 메인 컴퓨터 서버 실행 방법의 HTTPS 주소를 사용하세요.

### 메인 컴퓨터 서버 (무료, GitHub 자동 업데이트)
- `메인컴퓨터_서버_시작.bat`을 실행하면 Git을 설치하지 않아도 GitHub `main`의 사이트를 별도 폴더에 내려받아 실행하고, Cloudflare Quick Tunnel HTTPS 주소를 만듭니다. Python 3와 Cloudflare Tunnel은 필요합니다.
- 실행 창에 표시된 HTTPS 주소로 휴대폰에서 접속하세요. 주소는 서버를 다시 켤 때 바뀔 수 있습니다. 실행 창을 닫거나 `Ctrl+C`를 누르면 서버가 종료됩니다.
- 사이트 코드를 GitHub `main`에 올리면 Render는 기존 Auto Deploy로 배포되고, 이 PC 서버는 약 5분 간격으로 새 버전을 확인해 자동으로 업데이트합니다.
- 새 Cloudflare 주소를 Telegram으로 받으려면 프로젝트 폴더의 `telegram_api.txt`에 `BOT_TOKEN=`과 `CHAT_ID=` 값을 입력하세요. 이 파일은 GitHub에 업로드되지 않습니다.
- PC 서버의 SQLite 데이터는 `%LOCALAPPDATA%\KaeruMallWarehouse\data\warehouse.db`에 저장됩니다. 첫 실행 때 프로젝트 폴더의 기존 `warehouse.db`가 있으면 복사합니다. Render와 PC의 데이터베이스는 별개이며 서로 자동 동기화되지 않습니다.
- PC 서버를 `메인컴퓨터_서버_시작.bat`으로 실행하면 재고와 채팅 메시지를 포함한 DB를 C드라이브의 `%LOCALAPPDATA%\KaeruMallWarehouse\backups`에 자동 백업합니다. 서버 시작 직후와 이후 6시간마다 `warehouse_latest.db`를 갱신하고, 날짜별 DB 사본도 보관합니다. 채팅 첨부파일은 `C:\KaeruChatFiles`에 저장되며 같은 백업 폴더의 `chat_files`에도 신규·변경 파일을 복사합니다.
- 이 방식은 Render 무료 인스턴스 시간 대신 PC의 전원·인터넷을 사용합니다. Cloudflare Quick Tunnel은 테스트용 임시 주소라 상시 가동이 보장되지는 않습니다.
- AI 도우미는 Cloudflare Workers AI를 사용합니다. 메인 컴퓨터에서는 `%LOCALAPPDATA%\KaeruMallWarehouse\data\cloudflare_ai.txt` 파일에 `CF_ACCOUNT_ID=계정ID`와 `CF_API_TOKEN=토큰`을 각각 한 줄씩 저장한 뒤 서버를 다시 실행하세요. 이 파일은 GitHub에 올라가지 않습니다. Render 배포를 쓸 때는 Render 서비스의 Environment에 같은 이름으로 등록하세요.
- AI 기본 프롬프트는 메인 컴퓨터의 `%LOCALAPPDATA%\KaeruMallWarehouse\data\ai_system_prompt.txt`에서 편집할 수 있습니다. 서버 시작 시 저장소의 기본 파일을 한 번 복사하며 기존 파일은 덮어쓰지 않습니다. 저장 후 다음 AI 요청부터 적용됩니다. DB 직접 조회 응답에는 프롬프트가 적용되지 않습니다.

### Render 데이터 보존
- Render Free 웹 서비스의 파일 시스템은 임시 저장소라 재시작, 스핀다운 후 재기동, 재배포 때 SQLite 데이터가 사라집니다. 장소와 재고를 계속 보존하려면 유료 웹 서비스에 영구 디스크를 연결하고 `WAREHOUSE_DB_PATH=/var/data/warehouse.db` 환경 변수를 설정하세요.
- 로컬 실행에서는 `WAREHOUSE_DB_PATH`를 지정하지 않으면 프로젝트 폴더의 `warehouse.db`를 사용합니다.

---

## 🌐 클라우드 배포 (Render, Railway 등)
- `Procfile` 및 `requirements.txt`가 포함되어 있어 Render 또는 Railway에 레포지토리를 연결하면 무료로 즉시 HTTPS 배포가 가능합니다.
