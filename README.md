# 📦 카에루몰 스마트 창고 로케이션 & QR 관리 시스템

스마트폰 여러 대에서 동시에 접속하여 창고 선반(자리) QR과 상품 라벨지 QR을 스캔하고, 실시간으로 보관 위치를 저장 및 조회하는 모바일 친화적 웹 애플리케이션입니다.

---

## 🚀 주요 기능

재고 조회 화면의 **백업파일 업로드**에서 같은 저장 시점 폴더의 파일을 모두 선택할 수 있습니다. `재고조회.jsonl`을 우선 사용하고 없으면 CSV를 사용합니다. 복원 전에 추가·수정·제외 건수를 확인합니다. 기본값은 기존 재고 유지이며, 기존 정보 덮어쓰기와 삭제 기록 복원은 선택해야 합니다. 현재상태 원본 교체도 선택할 수 있습니다. 실행 직전 현재 재고는 `복원전_` 이름으로 별도 저장합니다.

### 채팅 파일과 재고 데이터 저장 위치

Windows 기본 채팅 폴더는 `C:\KaeruChatFiles`입니다. 새 사진은 `사진/날짜/` 아래에, 기타 첨부파일은 `첨부파일/날짜/` 아래에 저장합니다. 채팅방별 전체 대화는 `채팅방/채팅방 이름/대화.txt`에 UTF-8로 갱신합니다. 같은 이름이 겹치면 방 번호를 붙이며, 파일명에 쓸 수 없는 문자는 바꿉니다.

서버 시작 시 기존 사진을 새 위치로 복사하고 DB의 첨부 경로를 갱신합니다. 기존 원본은 남겨 둡니다. 방 이름을 바꾸면 새 이름으로 대화 파일이 생성됩니다. 이전 이름의 파일은 자동 삭제하지 않습니다. 파일 백업 실패는 서버 로그에 기록되며 SQLite의 대화 원본은 유지됩니다.

재고 조회의 `items`, 위치 관련 `locations`, 현재상태 업로드 자료는 SQLite `warehouse.db`에 저장합니다. 메인 컴퓨터 실행기를 사용하면 기본 위치는 `%LOCALAPPDATA%\KaeruMallWarehouse\data\warehouse.db`입니다. 직접 실행하면 기본적으로 프로젝트 폴더의 DB를 사용하며 `WAREHOUSE_DB_PATH`로 변경할 수 있습니다. Render는 별도 DB를 사용합니다.

서버 실행 중 6시간마다 채팅 저장 폴더 아래 `재고조회/날짜_시간_번호/`에 전체 재고 스냅샷을 저장합니다. `재고조회.csv`에는 모든 상태의 재고와 국제배송 현재상태가 들어갑니다. 원래 값 보존용 `재고조회.jsonl`, 상태 변경 이력 `현재상태이력.csv`, 업로드 자료가 있으면 `현재상태_원본.txt`도 저장합니다. 서버가 꺼져 있으면 저장하지 못하며 다음 시작 시 마지막 저장으로부터 6시간이 지났으면 저장합니다. 과거 스냅샷은 자동 삭제하지 않습니다.

채팅 폴더는 `KAERU_CHAT_UPLOAD_DIR` 환경 변수로 변경할 수 있습니다. Windows 이외의 환경에서는 기본적으로 DB 옆의 `chat_files`를 사용합니다.

### 접속자 음성 통화

- 사이트 오른쪽 아래 **접속자 통화**를 열고 녹취를 저장할 채팅방과 상대를 선택합니다. 상대가 녹취에 동의하고 수락하면 연결됩니다.
- 양쪽 브라우저가 각자의 마이크 음성을 약 20초 단위로 서버에 전송합니다. 서버는 Cloudflare Workers AI Whisper로 변환하고 통화 종료 후 채팅방에 텍스트를 게시합니다. AI 도우미에서 해당 통화 기록을 검색할 수 있습니다.
- 마이크는 HTTPS 또는 localhost에서 권한을 허용해야 합니다. 통화 중 페이지를 이동하면 통화가 종료되므로 통화 종료 버튼을 먼저 눌러주세요.
- 종료된 통화의 텍스트 기록은 `통화내역/YYYY-MM-DD/YYYYMMDD_HHMMSS_발신자_수신자_통화ID.txt`에 저장하며, 업무 채팅에도 게시합니다.
- 서버에 기존 `CF_ACCOUNT_ID`, `CF_API_TOKEN` 설정과 Workers AI 사용 권한이 필요합니다. 변환 요청에 사용량이 발생할 수 있습니다. 변환에 성공한 음성 조각은 DB에서 제거되고 텍스트가 남습니다. 실패한 음성은 재시도를 위해 DB에 남을 수 있습니다.
- 기본 연결은 STUN을 사용합니다. 서로 다른 네트워크에서 연결이 실패하면 TURN 서버를 준비하고 `CHAT_ICE_SERVERS` 환경 변수에 WebRTC ICE 서버 JSON 배열을 설정하세요. 예를 들어 `[{"urls":"turn:turn.example.com:3478","username":"사용자","credential":"암호"}]` 형식입니다.
- 브라우저가 닫혀 있거나 모바일에서 백그라운드 실행이 중단되면 수신과 녹취가 보장되지 않습니다. 실제 업무 사용 전 두 기기에서 연결과 녹취 저장을 확인하세요.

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
