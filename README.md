# Kiwoom Trading Application

A comprehensive stock trading application using Kiwoom.com API with web-based interface for account management, order execution, and chart visualization.

## Raspberry Pi 메시지

PC 브라우저에서 [Pi 메시지 화면](https://sojucoin.com/stock/pi-chat)을
열거나 잔고 화면에서 **Pi 메시지**를 선택합니다.
앱 계정으로 로그인하고 **서명 개인키**를 선택한 뒤,
맨 위 입력줄에 메시지를 쓰고 **전송**을 누릅니다. 입력줄 아래에 최신
메시지 50건과 각 메시지의 상태가 표시됩니다. Pi는 검증 결과와 함께
받은 원문 앞에 수신 순번을 붙여 돌려줍니다. 예를 들어 첫 메시지가
`안녕`이면 `응답: [1] 안녕`이 표시됩니다. 서명 검증이 실패해도 Pi는
같은 형식으로 받은 내용을 돌려주고, 화면에 `인증 오류`를 함께 표시합니다.
Pi는 2초 간격으로 서버에 접속합니다. 마지막 요청에서 3초가 지나면
입력줄 위에 `Raspberry Pi 응답 없음`을 표시합니다. 1초는 연결 지연을
감안한 여유이며, 열린 화면은 매초 상태를 확인합니다.

### 메시지용 키

관리자 PC에서 메시지 서명용 키 쌍을 생성합니다. 기존
`chat-browser-private.pem`과 `chat-browser-public.pem`이 있으면 그대로 사용합니다.
브라우저에서 읽는 개인키는 암호 입력이 필요 없는 PKCS#8 PEM 형식입니다.

```bash
umask 077
mkdir -p pi-keys
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out pi-keys/chat-browser-private.pem
openssl pkey -in pi-keys/chat-browser-private.pem -pubout -out pi-keys/chat-browser-public.pem
```

Pi에서 `ubuntu` 계정으로 키 디렉터리를 준비합니다.

```bash
install -d -m 700 /home/ubuntu/keys
```

`chat-browser-public.pem`을 Pi의 `/home/ubuntu/keys/`로 복사합니다.
`chat-browser-private.pem`은 관리자 PC에서 계정 소유자만 읽을 수 있게
보관합니다. 로그인 후 개인키를 브라우저에서 선택하고, 페이지를 새로
열면 다시 선택합니다. HTTPS로 접속하세요.
브라우저는 메시지 ID와 본문에 RSA-PSS/SHA-256 서명을 생성합니다.
서버는 메시지 ID, 본문, Base64 서명을 받아 대기열에 저장합니다.
Pi는 공개키로 서명을 검증하고, 검증 결과와 순번이 붙은 응답을 서버에
돌려줍니다.

서명 암호화 버전에서 업그레이드할 때는 서버와 Pi 클라이언트를 함께
업데이트하고 열린 채팅 페이지를 새로고침합니다. 기존 응답 기록은
유지되며, 암호화된 서명이 달린 대기 메시지는 `인증 오류`로 표시되므로
다시 전송합니다. Pi에 이전 암호화 키를 설치했다면
`chat-pi-private.pem`과 `chat-pi-public.pem`을 제거합니다.

### 메시지 서버와 Pi 실행

서버에서 `requirements.txt`의 의존성을 설치하고 `task.json` 또는
환경 변수에 `PI_CHAT_DEVICE_TOKEN`을 설정합니다. 아래 명령으로 임의 토큰을
생성해 서버와 Pi에 같은 값을 설정합니다.

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

`autotr.py`를 기존 방식대로 실행하고 HTTPS 프록시에서 `/stock/pi-chat`과
`/stock/api/pi-chat` 하위 경로를 전달합니다. 대기열과 결과는
`pi-chat.sqlite3`에 유지됩니다. 다른 경로를 쓰려면 서버의
`PI_CHAT_DB`를 설정하고 서버의 로컬 디스크에 두며, 해당 상위 디렉터리에
쓰기 권한을 부여합니다. Pi 메시지 서버는 WAL 재설정 결함이 수정된 SQLite
버전에서 WAL 모드를 활성화합니다. DB 잠금이 계속되면 API는 HTTP 503과
`Retry-After: 1`을 반환합니다.

Pi에 저장소의 `piclient/chat_client.py`를
`/home/ubuntu/pi-message/chat_client.py`로 복사합니다.
서비스는 시스템 Python의 `requests`와 `cryptography`를 사용합니다.
Pi는 수신 순번을 `/home/ubuntu/pi-data/pi-chat-state.sqlite3`에 기록합니다.
상위 디렉터리가 없으면 클라이언트가 생성합니다.
재시작하거나 응답 전송을 재시도해도 같은 메시지 ID는 같은 번호를
사용합니다. 다른 경로를 쓰려면 Pi의 `PI_CHAT_STATE_DB`에 지정합니다.
이전 기본 경로(`/home/ubuntu/piclient/pi-chat-state.sqlite3`)에 DB가
있으면 순번을 이어 쓰도록 서비스를 중지한 상태에서 기존 DB를 새 경로로
옮긴 뒤 다시 시작합니다.
순번 응답 기능을 적용할 때 서버와 Pi 클라이언트를 함께 업데이트합니다.
기존 응답 기록은 이전 형식으로 표시됩니다.

```bash
sudo apt-get install python3-requests python3-cryptography python3-rpi.gpio python3-yaml ffmpeg
sudo groupadd -f --system gpio
sudo install -m 644 piclient/99-pi-message-gpio.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules
sudo udevadm trigger --sysname-match=gpiomem
```

root 소유, 권한 `0600`으로 `/etc/kiwoom-pi-chat.env`를 만들어 아래 값을
설정합니다. 서버가 사설 CA를 쓰는 경우에만 `PI_CA_BUNDLE`을 추가합니다.
Pi에는 `task.json`을 둘 필요가 없습니다. 이 파일은 웹 서버의
`autotr.py`가 작업 디렉터리에서 읽는 설정입니다.

```ini
PI_SERVER_URL=https://example.net
PI_CHAT_DEVICE_TOKEN=<서버에 설정한 토큰>
# PI_CA_BUNDLE=/home/ubuntu/keys/server-ca.pem
# PI_CAMERA_DEVICE=/dev/video0
```

```bash
sudo install -m 644 pi-message.service /etc/systemd/system/pi-message.service
sudo systemctl daemon-reload
sudo systemctl enable --now pi-message.service
sudo systemctl status --no-pager pi-message.service
```

### Motor 1 및 Motor 2

28BYJ 스텝 모터는 ULN2003 드라이버에 연결합니다. 드라이버의 IN1, IN2,
IN3, IN4는 각각 BCM GPIO 20, 21, 16, 26에 연결하고 Pi와 드라이버의
GND를 공통으로 연결합니다.

`/stock/pi-chat`의 제어 화면에서 서명 개인키를 선택한 뒤 **Motor 1**의
스텝 수를 입력하고 **이동**을 누릅니다. `100`은 전진 100스텝,
`-100`은 후진 100스텝입니다. 한 번에 1~500 풀 스텝을 지정할 수 있으며,
풀 스텝 하나마다 드라이버의 IN1~IN4를 하프 스텝 시퀀스로 두 번 전환합니다.
이동이 끝나면 모터 코일의 전류를 차단합니다. 처리 결과는 **메시지 보기**에
표시됩니다. Pi는 서명 검증을 통과한 `motor1:` 명령만 실행하며 응답을
재전송할 때 같은 이동을 반복하지 않습니다.

각 모터의 **설정**에서 IN1~IN4 순서로 서로 다른 BCM 번호 네 개를
공백이나 쉼표로 구분해 입력합니다. 두 모터는 포트를 공유할 수 없습니다.
풀 스텝 간격은 2~100ms 범위에서 설정할 수 있습니다. Motor 1 기본값은
`20,21,16,26`과 4ms입니다. Motor 2는 포트를 저장한 뒤 이동할 수 있습니다.
Pi는 로컬 DB에 보관한 두 모터의 포트와 간격을 폴링할 때 서버에 전송합니다.
서버가 받은 설정을 DB에 저장하고 제어 화면에 표시합니다.

Pi에서 모터를 직접 테스트할 때는 서비스와 GPIO를 동시에 사용하지 않도록
`pi-message.service`를 잠시 중지합니다. `chat_client.py`와 같은 디렉터리의
`mtest.py`를 실행한 뒤 서비스를 다시 시작합니다.

```bash
sudo systemctl stop pi-message.service
sudo python3 /home/ubuntu/pi-message/mtest.py 20 21 16 26 100
sudo systemctl start pi-message.service
```

Pi의 로컬 날짜를 기준으로 `/tmp/piyyyymmdd.log`에 폴링과 응답 전송
결과를 기록합니다. 시작할 때와 실행 중 매분 로그를 확인하고, 최종 수정
시각이 48시간 이상 지난 서비스 계정 소유 로그 파일을 삭제합니다.

| API | 인증 | 동작 |
| --- | --- | --- |
| `GET /stock/api/pi-chat` | 로그인 세션 | 연결 상태와 최근 메시지 조회 |
| `POST /stock/api/pi-chat` | 로그인 세션 | 메시지와 Base64 서명 등록 |
| `POST /stock/api/pi-chat/next` | Pi Bearer 토큰 | 연결 시각 갱신 및 가장 오래된 대기 메시지 조회 |
| `POST /stock/api/pi-chat/{id}/result` | Pi Bearer 토큰 | `outcome`과 `reply` 저장 및 대기열의 서명 제거. `reply` 형식은 `[수신 순번] 받은 메시지` |

### Wi-Fi 자동 연결 등록

메시지 화면에서 개인키를 선택한 뒤 `wifi:'SSID','비밀번호'` 형식으로
보냅니다. 예를 들어 `wifi:'Home:WiFi','example1234'`에서 SSID는
`Home:WiFi`입니다. 각 필드는 작은따옴표로 감쌉니다. 필드 안의
작은따옴표는 `\'`, 역슬래시는 `\\`로 입력합니다. 콜론과 쉼표는
따옴표 안에서 그대로 씁니다. SSID는 UTF-8 기준 1~32바이트이며,
비밀번호는 WPA-PSK의 인쇄 가능한 ASCII 8~63자 또는 64자리 16진수 키입니다.
이 Netplan 구성에서는 SSID에 큰따옴표나 제어 문자를 사용할 수 없습니다.

Pi는 서명이 유효할 때만 기존 Netplan `wlan0`의 자동 연결 목록에
추가합니다. 같은 SSID를 다시 등록하면 관리 파일의 해당 키를 갱신합니다.
저장 전에 기존 설정과 합쳐 격리된 경로에서 `netplan generate`로
검증합니다. 다른 설정 파일에 이미 등록된 SSID는 해당 파일에서 관리합니다.
현재 연결을 끊지 않도록 즉시 적용하지 않으며, 다음 부팅이나 관리자가
`netplan apply`를 실행할 때 반영됩니다. Pi에는 파생된 PSK가
`/etc/netplan/99-pi-message-wifi.yaml`에 권한 `0600`으로 저장됩니다.

`wifi:`로 시작하는 메시지는 Wi-Fi 명령 전용입니다. 형식 오류나
서명 오류 시에도 입력 원문을 응답으로 표시하지 않습니다. 일반 메시지는
받은 내용을 응답으로 돌려줍니다.
서버는 전송 대기 중에는 서명 검증에 필요한 원문을 보관합니다.
조회 화면에서는 원문을 가리고 Pi 응답을 저장할 때 원문을 제거합니다.

웹 서버를 먼저 업데이트한 후 Pi에서 아래 보조 프로그램을 설치하고
수정한 `chat_client.py`로 `pi-message.service`를 재시작합니다.
아래 명령은 Pi의 `wlan0`가 이미 Netplan으로 설정되어 있는 경우에 사용합니다.

```bash
sudo visudo -cf ./pi-message-wifi.sudoers
sudo install -o root -g root -m 0755 wifi_config.py /usr/local/sbin/pi-message-wifi
sudo install -o root -g root -m 0440 pi-message-wifi.sudoers /etc/sudoers.d/pi-message-wifi
sudo systemctl restart pi-message.service
```

### USB 카메라

Pi는 USB 카메라의 1280×720 MJPEG 스트림을 계속 열어 둡니다. 노출이
안정되도록 스트림 시작 후 첫 1초를 건너뛰고, 메시지 폴링과 별도로
2초마다 JPEG를 서버에 전송합니다. 기본 장치는
`/dev/video0`이며, 다른 장치는
`PI_CAMERA_DEVICE`로 선택합니다. 서비스는 카메라 접근을 위해 `video`
그룹 권한으로도 실행됩니다.

PC에서 [Pi 카메라 화면](https://sojucoin.com/stock/pi-camera)에 접속하고
로그인하면 **이미지**와 **동영상** 목록을 볼 수 있습니다. 항목을 선택하면
원본 이미지를 보거나 동영상을 재생할 수 있습니다. 각 항목의 **선택**에
체크하고 **선택 삭제**를 누르면 선택한 이미지와 동영상이 함께 삭제됩니다.
탭을 바꾸거나 다음 페이지를 불러와도 선택은 유지됩니다.

서버는 가장 오래된 JPEG부터 300장씩 10fps로 인코딩해 약 30초 길이의
H.264 MP4를 만듭니다. MP4 저장과 원본 300장 삭제는 하나의 DB 트랜잭션으로
처리합니다. 변환에는 서버의 PATH에 있는 `libx264` 지원 FFmpeg가 필요합니다.
이미지와 동영상은 `PI_CHAT_DB`에 보관합니다. HTTPS 프록시에서
`/stock/pi-camera`와 `/stock/api/pi-chat/images`, `/stock/api/pi-chat/videos`
하위 경로 및 `/stock/api/pi-chat/media/delete`,
`/stock/api/pi-chat/camera-errors` 하위 경로를 전달합니다.

카메라 변환 오류는 별도 SQLite 파일에 쌓입니다. 기본 경로는
`pi-chat.camera-errors.sqlite3`이며, **오류 기록** 탭에서 원인을
열어 보거나 개별 기록을 삭제할 수 있습니다.

| API | 인증 | 동작 |
| --- | --- | --- |
| `POST /stock/api/pi-chat/images` | Pi Bearer 토큰 | `image/jpeg` 본문을 최대 2 MiB까지 저장 |
| `GET /stock/api/pi-chat/images` | 로그인 세션 | 최신 이미지 목록. `before`로 이전 페이지 조회 |
| `GET /stock/api/pi-chat/images/{id}` | 로그인 세션 | JPEG 조회 |
| `DELETE /stock/api/pi-chat/images/{id}` | 로그인 세션 | 선택한 JPEG 삭제 |
| `GET /stock/api/pi-chat/videos` | 로그인 세션 | 최신 MP4 목록. `before`로 이전 페이지 조회 |
| `GET /stock/api/pi-chat/videos/{id}` | 로그인 세션 | MP4 재생 및 바이트 범위 요청 |
| `DELETE /stock/api/pi-chat/videos/{id}` | 로그인 세션 | 선택한 MP4 삭제 |
| `POST /stock/api/pi-chat/media/delete` | 로그인 세션 | `images`와 `videos`에 담긴 ID만 한 번에 삭제 |
| `GET /stock/api/pi-chat/camera-errors` | 로그인 세션 | 변환 오류 기록. `before`로 이전 페이지 조회 |
| `DELETE /stock/api/pi-chat/camera-errors/{id}` | 로그인 세션 | 선택한 오류 기록 삭제 |

### COM6 배포와 검증 기록

- COM6에서 Pi 콘솔을 115200 baud로 연결합니다. `ubuntu login:`이
  보이면 Pi에 로그인해야 합니다. PuTTY로 로그인했다면 셸을 종료하지
  않은 채 창을 닫아 COM6을 비운 뒤 배포 연결을 엽니다.
- 메시지 폴링이 HTTP 404이면 해당 API가 운영 서버와 HTTPS 프록시에
  배포됐는지 확인합니다. HTTP 503과 `Pi chat device token is missing`이
  함께 나오면 웹 서버에서 `PI_CHAT_DEVICE_TOKEN`을 읽지 못한 상태입니다.
  서버에 Pi와 같은 토큰을 설정한 뒤 `autotr.py`를 재시작합니다.
- 2026-11-30 카메라 수정본을 Pi에 배포했습니다. FFmpeg로 USB 스트림을
  유지한 상태에서 연속 10장의 촬영 간격은 1.99~2.01초였습니다. 이미지
  윗부분의 평균 밝기 범위는 255단계 중 약 1단계였고, 확인 구간에
  `Failed to resubmit video URB`가 새로 기록되지 않았습니다. 운영
  서버의 이미지 업로드 응답은 HTTP 204였습니다.
- 같은 날 GPIO 수정본을 배포하고 `pi-message.service`를 재시작했습니다.
  메시지 폴링 HTTP 204와 GPIO 20·21·23·24의 초기 HIGH를 확인했습니다.
  토글 순서는 모의 GPIO로 검증했고 실제 릴레이는 작동시키지 않았습니다.
- Wi-Fi 명령의 이스케이프, 채팅 기록 가림, GPIO 명령 및 일반 에코와의
  호환성은 로컬에서 확인했습니다. 이 기능은 Pi에 배포하지 않았습니다.

## Raspberry Pi 작업 관리

서버 한 인스턴스가 Raspberry Pi 한 대의 작업을 관리합니다. Pi는 사설 IP에서
HTTPS로 서버에 연결할 수 있으면 됩니다. 공유기에서 Pi로 들어오는 포트를
개방할 필요가 없습니다. 서버는 작업을 SQLite에 저장하며, 등록·조회용 관리자
토큰과 폴링·결과 보고용 Pi 토큰을 각각 검증합니다.

### 설치와 키 준비

서버, Pi, 관리자 PC에서 Python 3.11 이상과 가상 환경을 사용합니다.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Windows PowerShell에서는 `py -m venv .venv`와
`.\.venv\Scripts\Activate.ps1`로 가상 환경을 만들고 활성화합니다.

관리자 PC에서 암호화된 Ed25519 개인키와 배포용 공개키를 생성합니다.

```bash
mkdir -m 700 pi-keys
openssl genpkey -algorithm ED25519 -aes-256-cbc -out pi-keys/admin-private.pem
openssl pkey -in pi-keys/admin-private.pem -pubout -out pi-keys/admin-public.pem
python -c "import secrets; print(secrets.token_urlsafe(32)); print(secrets.token_urlsafe(32))"
```

첫 번째 토큰은 관리자용, 두 번째 토큰은 Pi용으로 사용합니다. 개인키는
관리자 PC에 보관하고, 공개키를 서버와 Pi의 서비스 계정이 읽을 수 있는
고정 경로에 배포합니다. 서비스 계정 외의 사용자가 공개키를 바꿀 수
없도록 파일과 상위 디렉터리의 쓰기 권한을 제한합니다.

### 서버 실행

`autotr.py`는 시작할 때 작업 디렉터리의 `task.json`에서 아래 설정을 읽습니다.
`task.json`을 만들고 최상위에 필요한 키를 추가한 뒤 값을 JSON 문자열로 지정합니다.
실행 환경에 이미 설정된 변수는 우선 적용됩니다.

| 환경 변수 | 값 |
| --- | --- |
| `PI_ADMIN_TOKEN` | 관리자 토큰 |
| `PI_DEVICE_TOKEN` | Pi 토큰 |
| `PI_DEVICE_ID` | 예를 들어 `pi-home`. Pi와 작업 서명 시 같은 값 사용 |
| `PI_PUBLIC_KEY` | 배포한 Ed25519 공개키 PEM 경로 |
| `PI_TASK_DB` | 영속 SQLite 경로. 기본값은 소스 옆 `pi-tasks.sqlite3` |

서버 계정만 쓸 수 있는 디렉터리에 SQLite를 둡니다. 기존 거래 앱과 같이
운영할 때는 기존 방식대로 `autotr.py`를 실행하면 작업 라우트도 제공됩니다.
Pi 관리 API만 운영할 때는 HTTPS 인증서로 독립 실행할 수 있습니다.

```bash
python -m uvicorn pi_api:app --host 0.0.0.0 --port 8443 \
  --ssl-certfile /path/to/fullchain.pem --ssl-keyfile /path/to/tls-key.pem
```

HTTPS 리버스 프록시가 있으면 Uvicorn을 루프백에 바인딩하고 프록시에서
TLS를 종료해도 됩니다. Pi에 지정하는 서버 이름은 인증서의 이름과 일치해야
합니다.

### Pi 클라이언트 실행

| 환경 변수 | 값 |
| --- | --- |
| `PI_SERVER_URL` | 예를 들어 `https://pi-api.example.net:8443` |
| `PI_DEVICE_ID`, `PI_DEVICE_TOKEN` | 서버 설정과 같은 장비 ID와 Pi 토큰 |
| `PI_PUBLIC_KEY` | Pi에 배포한 Ed25519 공개키 PEM 경로 |
| `PI_STATE_DB` | Pi 전용 계정이 소유한 영속 SQLite 경로 |
| `PI_CA_BUNDLE` | 사설 CA로 발급한 서버 인증서를 사용할 경우 CA PEM 경로 |
| `PI_CONFIG_PATH` | `sync_config` 사용 시 전용 JSON 설정 파일의 절대 경로 |

Pi에서 DB와 설정의 상위 디렉터리를 먼저 만들고 전용 서비스 계정으로
`python client.py`를 실행합니다. 시스템 시간을 동기화하고 하나의 Pi에서
동일한 상태 DB를 유지합니다. 클라이언트는 평상시 2초마다 폴링하며 작업은
순차 실행합니다. 응답 전송이 실패하면 저장된 결과를 다시 보고합니다.
요청 로그는 Pi의 로컬 날짜를 기준으로 `/tmp/piYYYYMMDD.log`에 기록합니다.
클라이언트는 시작할 때와 실행 중 매분 마지막 수정 시각이 48시간 지난 로그를
삭제합니다.
실행 중 프로세스가 종료되면 해당 작업을 재시도하지 않고 재시작 후
`interrupted` 결과를 보고합니다.

상시 실행에는 `deploy/pi/kiwoom-pi-client.service`를 사용할 수 있습니다.
Pi의 `/home/ubuntu/kiwoom-pi-client`에 `client.py`, `pi_protocol.py`,
`requirements.txt`를 복사하고 그 디렉터리에서 `ubuntu` 계정으로
`.venv`를 만든 뒤 의존성을 설치합니다. 공개키를
`/etc/kiwoom-pi-admin-public.pem`에 설치하고,
`deploy/pi/kiwoom-pi-client.env.example`을 기반으로 root 소유,
권한 `0600`의 `/etc/kiwoom-pi-client.env`를 설정합니다.
이 유닛은 상태 DB를 `/home/ubuntu/state.sqlite3`에, 앱 설정 파일을
`/var/lib/kiwoom-pi-client/app-config.json`에 저장합니다.

```bash
sudo install -m 644 kiwoom-pi-client.service /etc/systemd/system/kiwoom-pi-client.service
sudo systemctl daemon-reload
sudo systemctl enable --now kiwoom-pi-client.service
sudo systemctl status --no-pager kiwoom-pi-client.service
```

| 작업 | 동작 |
| --- | --- |
| `get_system_status` | CPU, 메모리, 루트 파일시스템 사용률(%)을 반환 |
| `restart_app` | 로컬의 `kiwoomapp.service`만 재시작. 호스트에서 Pi 전용 계정에 이 유닛의 재시작 권한을 부여해야 함 |
| `sync_config` | `{"log_level":"INFO","sample_interval_seconds":30}` 형식의 JSON을 지정된 경로에 원자적으로 교체. 파일은 클라이언트 소유, 권한은 `0600`이며 설정을 읽는 앱은 이 스키마와 읽기 권한이 필요 |

### 작업 제출 및 조회

관리자 PC에서 아래 명령을 실행합니다. 기본 만료 시간은 5분이며
`--ttl`로 최대 15분까지 지정할 수 있습니다. `sync_config`를 서명할
때는 `--config config.json`을 추가합니다.

```bash
python sign_pi_task.py --key pi-keys/admin-private.pem --device pi-home get_system_status
```

브라우저에서 서버의 `/tasks/ui`를 열고 관리자 토큰을 입력합니다.
서명 명령이 출력한 JSON을 붙여넣어 등록하고 **작업 조회**를 눌러 상태와
결과를 확인합니다. API를 직접 사용할 때는 아래 모든 요청에
`Authorization: Bearer <TOKEN>` 헤더를 넣습니다.

| 요청 | 토큰 | 동작 |
| --- | --- | --- |
| `POST /tasks` | 관리자 | 서명된 JSON 등록. 성공 시 201 |
| `GET /tasks` | 관리자 | 최신 50건과 이전 페이지 커서 조회 |
| `GET /tasks/next` | Pi | 만료 전 대기 작업 반환. 없으면 204 |
| `POST /tasks/{id}/result` | Pi | 실행 결과 저장. 동일한 결과 재보고는 204 |

### 관리자용 Qt 앱

관리자 PC에서 작업을 선택한 뒤 **서명하고 제출**을 누르면, 로컬 Ed25519
개인키로 서명하고 서버의 `POST /tasks`에 HTTPS로 전송합니다. 실행 결과는
서버의 `/tasks/ui`에서 확인합니다.

```powershell
python -m pip install -r requirements-admin.txt
python pi_admin_ui.py
```

앱에 서버 HTTPS 주소, Pi 장비 ID, 관리자 토큰을 입력합니다. 사설 CA를
사용하는 서버라면 CA 인증서 PEM 파일도 선택합니다. 개인키 기본 경로는
`pi-keys/admin-private.pem`입니다. 같은 Windows 계정으로 생성한
`admin-private-password.clixml`이 개인키 옆에 있으면 암호 입력란을
비워도 됩니다. 다른 개인키의 암호는 입력란에 직접 입력합니다.

다른 관리자 PC에서 앱을 실행할 때는 암호화된
`pi-keys/admin-private.pem`을 별도로 전송해 앱 폴더 아래의
`pi-keys`에 둡니다. 이 폴더는 Git에서 제외됩니다. Windows 암호
파일은 생성한 PC의 Windows 계정에서만 복호화됩니다. 원래 PC에서
아래 명령으로 암호를 확인한 뒤, 대상 PC의 Qt 앱에서 **개인키 암호**
입력란에 넣습니다. 개인키와 암호는 별도로 전달합니다.

```powershell
$secret = Import-Clixml -LiteralPath pi-keys/admin-private-password.clixml
[System.Net.NetworkCredential]::new('', $secret).Password
```

## Features

### Core Functionality
- **Account Holdings Management**: View and manage stock holdings across multiple accounts
- **Order Management**: Place buy orders, view unexecuted orders, and cancel orders
- **Interested Stocks**: Track and manage stocks of interest with custom parameters
- **Auto Trading**: Configure automatic buy/sell modes per account
- **Chart Visualization**: View daily and minute candlestick charts with volume bars
- **Authentication**: Secure token-based authentication system

### UI Features
- **Responsive Design**: Mobile-friendly interface with adaptive layouts
- **Real-time Updates**: Auto-refresh every second for live data
- **Interactive Tables**: Click rows to populate buy/interested stock forms
- **Account Selection**: Multi-account checkbox selection for buy orders
- **Horizontal Scrolling**: Scrollable charts and tables for large datasets

## Project Structure

```
kiwoomapp/
├── autotr.py          # Main backend application (FastAPI)
├── autotr.html        # Main application UI (HTML/JS)
├── login.html         # Login page UI (HTML/JS)
├── datagather.py      # Chart data gathering and visualization service
├── interested_stocks.json  # Interested stocks configuration
├── auto_sell_enabled.json # Auto-sell configuration per account
├── chart_data/        # Chart data storage (daily and minute)
│   └── day/           # Daily and minute chart JSON files
└── README.md          # This file
```

## Recent Modifications

### UI/UX Improvements

#### Mobile Responsiveness
- Added mobile detection based on screen width (≤1600px) and touch capability
- Optimized column widths for mobile devices:
  - Account column: "ACCOUNT" → "ACCNT" (4 digits width)
  - Code column: Fixed to 6 digits
  - Name column: Increased to 200px to prevent wrapping
  - Qty column: Fixed to 8 digits in account holdings
  - TYPE column: Fixed to 6 digits in orders section
  - ORDER/CURRENT column: Adjusted width for better display
- Reduced cell padding to minimize wasted space
- Fixed horizontal scrolling for interested stocks section in mobile

#### Table Improvements
- **Account Holdings Section**:
  - Header changed: "AVG BUY PRICE" → "AVGCUR PRC"
  - PRESET PRC/RATE column width: 10 digits (mobile)
  - Qty column width: 8 digits (mobile)
  - Left padding reduced in mobile environment
  - Account header width increased to prevent wrapping

- **Orders Section**:
  - Header changed: "ORDER TYPE" → "TYPE" (mobile)
  - Header changed: "ORDER QTY" → "QTY" (mobile)
  - Right-justified columns: ORDER QTY, ORDER/CURRENT, REMAIN
  - Fixed column widths for consistent display
  - Increased font size for account cells
  - Reduced header height in mobile

- **Interested Stocks Section**:
  - Column headers: "SELLPRICE" → "PRICE", "SELLRATE" → "RATE", "SELLGAP" → "GAP"
  - Fixed column widths:
    - COLOR: 6 digits
    - BType: 6 digits
    - BAmount: 8 digits
    - PRICE: 8 digits
    - RATE: 5 digits
    - GAP: 4 digits
    - Action: 6 digits
  - Section width: Auto (not full width)
  - Horizontal scrolling enabled in mobile

#### Buy Section
- Section header: "Buy Order" → "Buy"
- Input field width limits:
  - Code: 8 digits
  - Name: 20 digits (read-only in mobile, 16 digits width)
  - Price: 6 digits (8 digits width in mobile)
  - Amount: 8 digits (8 digits width in mobile)
- Account selection: Checkbox-based multi-account selection
- Validation: Requires at least one account to be selected
- Account checkboxes aligned with other form fields

### Code Organization

#### HTML/JavaScript Separation
- **autotr.html**: Extracted all HTML and JavaScript from `autotr.py` main application
  - Size: ~91KB
  - Dynamic content: `{IP_SUFFIX}` placeholder replaced at runtime
  - Reduced `autotr.py` by ~2,700 lines

- **login.html**: Extracted login page HTML and JavaScript
  - Size: ~3.8KB
  - Dynamic content: `{IP_SUFFIX}` placeholder replaced at runtime
  - Reduced `autotr.py` by ~149 lines

- **Benefits**:
  - Easier maintenance of frontend code
  - No need to restart backend when modifying HTML/JS
  - Better separation of concerns
  - Authentication and backend logic remain unaffected

### Backend Improvements

#### Buy Order System
- **Multi-Account Support**: Buy orders can be placed for multiple accounts simultaneously
- **Account Selection**: Frontend sends comma-separated account list
- **Individual Execution**: Backend processes each account order separately
- **Validation**: Ensures at least one account is selected before submission
- **API Endpoint**: `/api/buy-order` accepts `accounts` array parameter

#### Cleanup System
- **Automatic Cleanup**: Removes old entries from `interested_stocks.json`
- **Criteria**: Entries older than 10 days that are not in current account holdings
- **Schedule**: Runs daily at 20:30
- **Implementation**: `cleanup_old_interested_stocks()` function with date-based filtering

#### Account Management
- **Account API**: New endpoint `/api/accounts` returns list of available accounts
- **Account Checkboxes**: Dynamically populated from API
- **Auto-Sell Configuration**: Per-account auto-trading mode (NONE, BUY, SELL, BOTH)

### Chart Features (datagather.py)

#### Chart Viewer
- **Stock List**: Displays all available chart data sorted by date and stock code
- **Dual Pane Layout**: Left pane for stock list, right pane for charts
- **Chart Types**:
  - Daily candlestick charts with volume bars
  - Minute candlestick charts with volume bars
- **Chart Features**:
  - Pole chart format (3px width, 1px gap)
  - Color coding: Red (close ≥ open), Blue (close < open)
  - Vertical scaling based on price range
  - Horizontal scrolling with always-visible scrollbar
  - Synchronized scrolling between candlestick and volume charts
  - Rightmost (latest) data visible by default

#### Minute Chart Indicators
- **384-Period Window**: Moving window for price calculations
- **Auxiliary Lines**:
  - Top line (Magenta): Maximum price in window
  - Yellow line: Calculated as `high - (high - low) * 4 / 10`
  - Division line (Green): Midpoint `(minPrice + maxPrice) / 2`
  - Bottom line: Minimum price in window
- **Extension Logic**: Lines extend for 260 candles when no new high appears
- **Day Change Markers**: Vertical dashed lines when date changes

#### Chart Data Management
- **File Organization**: Daily and minute charts stored separately
- **Date Display**: Shows date in stock list for multiple chart files per stock
- **Delete Functionality**: Delete button to remove specific chart data files
- **API Endpoints**:
  - `/api/chart-data/{stock_code}/daily`: Get daily chart data
  - `/api/chart-data/{stock_code}/minute`: Get minute chart data
  - `DELETE /api/chart-data/{stock_code}/{date_str}`: Delete chart data

### Bug Fixes

#### UI Fixes
- Fixed flickering in orders section (mobile/desktop text switching)
- Fixed horizontal scrolling in interested stocks section (mobile)
- Fixed duplicate day candles in daily charts
- Fixed minute chart timestamp display (full YYYYMMDDHHMMSS format)
- Fixed volume chart height (one-fourth of candlestick chart)
- Fixed pole chart color determination (proper open/close comparison)
- Fixed vertical scaling (relative to viewport bounds)

#### Data Handling
- Added deduplication for chart data
- Fixed chronological sorting (oldest left, latest right)
- Fixed price parsing (removed minus signs, handled commas)
- Fixed account holdings price extraction for buy section

## API Endpoints

### Authentication
- `GET /login`, `/stock/login`: Login page
- `POST /api/login`: Authenticate and receive token
- `POST /api/logout`: Logout and invalidate token

### Main Application
- `GET /stock`: Main application page (requires authentication)
- `GET /api/account-data`: Get account holdings data
- `GET /api/miche-data`: Get unexecuted orders
- `GET /api/interested-stocks`: Get interested stocks list
- `GET /api/accounts`: Get list of available accounts
- `GET /api/auto-sell`: Get auto-sell configuration

### Trading Operations
- `POST /api/buy-order`: Place buy order(s) for selected accounts
- `POST /api/cancel-order`: Cancel an unexecuted order
- `POST /api/interested-stocks`: Add/update interested stock
- `DELETE /api/interested-stocks/{stock_code}`: Remove interested stock
- `POST /api/auto-sell`: Update auto-sell configuration

### Chart Data (datagather.py)
- `GET /charts`, `/stock/data/charts`: Chart viewer page
- `GET /api/chart-data/{stock_code}/daily`: Get daily chart data
- `GET /api/chart-data/{stock_code}/minute`: Get minute chart data
- `DELETE /api/chart-data/{stock_code}/{date_str}`: Delete chart data

## Configuration

### Environment Variables
- `KIWOOM_SK`, `KIWOOM_AK`: Kiwoom API credentials
- `SK_0130`, `AK_0130`: Additional account credentials
- `LOGIN_USERNAME`, `LOGIN_PASSWORD`: Web interface login credentials
- `SECRET_KEY`: Token encryption key (auto-generated if not set)

### Data Files
- `interested_stocks.json`: Interested stocks configuration
- `auto_sell_enabled.json`: Auto-sell settings per account
- `chart_data/day/`: Chart data storage directory

## Running the Application

### Backend (autotr.py)
```bash
python autotr.py
```

### Chart Data Service (datagather.py)
```bash
python datagather.py
```

## Technical Details

### Authentication
- Token-based authentication using cookies
- Tokens expire after 24 hours
- Automatic token cleanup for expired tokens

### Data Updates
- Account holdings: Updated every 1 second
- Orders: Updated every 1 second
- Interested stocks: Updated every 1 second
- Charts: Loaded on-demand when stock is selected

### Mobile Detection
- Criteria: Touch device AND screen width ≤ 1600px
- Cached state to prevent flickering
- Dynamic text replacement for mobile-optimized labels

## File Sizes
- `autotr.py`: ~2,200 lines (reduced from ~5,000+ lines)
- `autotr.html`: ~91KB
- `login.html`: ~3.8KB

## Notes
- HTML files use `{IP_SUFFIX}` placeholder which is replaced at runtime
- All API endpoints require authentication except login page
- Chart data is stored in JSON format with timestamp-based filenames
- Mobile optimizations apply to screens ≤1600px width with touch capability

20251228.
let name the analysis as bounce analysis. modify datagather.py. make a csv file that contains bounce analysis dataset. the dataset contains 16 days peak date, high price, low price, its minute bounce low price, bounce high price, daily moving average values at daily paek date, trading amount of peak date. peak dates occur several times in one daily chart. as many peak date occur when 16 days window move. consider the peak date when trde_prica is greater then 150000. this csv building is done when user click 'Make CSV'. add 'Make CSV' button to /stock/data page.

during merge minutes chart data and daily chart data, overwrite existing same datetime record by new downloaded chart data.

when make csv file, follow this instruction.
trace daily chart from old to new. test if that day's high price is 16 days highest price.
if not highest, continue to next day.
if highest, then test if that day's trading amount is larger then 150000.
if not larger, continue to next day. if yes, then test bounce from that day using minutes chart. 
if that date do not have corresponding minutes chart data including that data and consecutive 4 days, continue to next day.
before test bounce get the difference between low and high price
during 16 days to that day. calculatel the difference high minus low as dif16. name high price as h16, low price as l16.
calculate (high - dif16/2) as touch_price. calculate (high-low)/5 as gap, then during 2 days after that day trace minutes chart to find low price go under touch_price.
if low price do not go under touch_price in 2 days after high date, do not record this high date and continue to next day.
if low price go down under touch_price in 2 days, call that low price as low_bounce. trace next minutes chart for 3 days that consequent high price go over (low_bounce + gap)
and the high price go over touch_price. if the two go over conditions are met, tag that date as success, otherwise false.
now save the stock code, success/failure, highest date, trading amount, gap/dif16,
5 days moving average closing price of daily chart as ma5, 
10 days moving average closing price of daily chart as ma10,
20 days moving average closing price of daily chart as ma20, 
60 days moving average closing price of daily chart as ma60, 
120 days moving average closing price of daily chart as ma120.
save ma5 / ma10 as ma5_10,
save ma10 / ma20 as ma10_20,
save ma20 / ma60 as ma20_60,
save ma60 / ma120 as ma60_120.


in making csv, do not merge all daily chart into one daily chart for one stock. just make csv per each daily chart, each stock code. do not merge all minutes into one minutes chart. use minutes chart with corresponding date part in file name.

to make csv, days count is not calendar days, but count of data items. so, corresponding minutes chart data shod get from those date value in data. not in calendar days count.


add one button "Look CSV" in /stock/data page. when user click that button, show a page simillar to charts page. the origianl charts page display all stocks chart under /char_data/day directory. but this look page shows csv file list to select. and when user select a csv file, it list stock code and name at left pane. then show chart at right pane. on right page, display daily chart in upper area, display minutes chart at lower page. as the csv file contain daily chart file name and minutes chart file name. thus the backend should read those files. in chart area draw a vertical lie at left of highest date in daily chart. and display S on success, F on failure at the left of the vertical line. in minutes chart fill the background of minutes chart that have highest date date value in cntr_tm. one day amount of minutes chart. on success background is light yellow, on failure light blue. do not add other actions not provided.

modify autotr.py. save jango data when its content is changed. load jango data at initial startup. when jango data change, test if existing holdings are removed, that is sold. if sold, then change btype of that stock code in interested_stocks to 'SCL' if its previous btype is 'CL'. when change btype to 'SCL', cancel buy orders of that stock code.

when compare jango data, do not compare deeply. compare stock code and amount are enough. do not save price, profit rate, etc.

previoud jango should be updated when jango is changed.

previous_jango_data_simplified is initialized at startup and dail_work iis called after that. why test if previous_jango_data_simplified is none every time?

ui에 uploads/image를 image list로 볼 수 있는 button을 추가한다. 목록은 화면 너비에 따라서 타일 형식으로 보여준다.  이미지 파일 이름으로 오름차순 또는 내림차순으로 정렬 가능하다.

uploads/image를  popup으로 보여주지 않는다. 다른 페이지로 이동해서 보여준다. 이동해서 보여주는 화면에는 이전화면 버튼을 추가한다.

이미지 그리드에서 이미지를 클릭하면 원래 크기로 보여주는 기능 추가

이미지 그리드는 화면 전체 너비를 사용하도록 한다. 각각의 셀의 폭은 현재의 두 배로 한다. 각가의 셀에 파일 이름을 표시한다.

in mobile environment, layout of  buttons "data", "Images", "Logout", etc. should be responsive.

손절 기능을 구현한다. 주식 보유 화면에서 보유 종목의 행을 클릭하면 나타나는 매도 가격(sell price), 수익률(sell rate), 매도 갭(sell gap)을 구현한 화면 우측에 에 손절 금액 입력 칸과 손절 버튼을 표시한다. 손절 버튼의 caption은 CUT이다. 사용자가 CUT 버튼을 클릭하면 1. sell price, sell rate, sell gap을 모두 0으로 설정한다. 2. 현재 선택한 종목의 매수, 매도 주문을 모두 취소한다. 3. 매수 가격과 현재 가격의 차액과 거래수수료 0.23%로 손절 금액에 따른 매도 수량을 계산하고, 계산된 수량만큼 매도 주문을 수행한다. 매도 관련 수칙가 모두 0이 되어 해당 종목은 별도의 설정이 있기 전에는 자동 매도가 되지 않게 된다.

CUT  기능을 하나의 backend api로 구성하라. 여러개의 backend를 호출하도록 구성하지 않는다.

보유 종목을 클릭해서 나오는 필드에서 Bmount를 제거. Apply 버튼, Cancel 버튼을 Sell Gap 우측으로 이동.  "손절 금액" 레이블 제거.

CUT 관련 입력 창과 버튼을 Sell Price, Rate, Gap과 동일한 에이아웃에 배치

손절 가격을 계산한 후에 매도할 때대에 지정가로 매도하도록 수정

손절 수량 계산은 제미나이에게 일임. - 주식을 손절할 때에 손절할 총 금액을 지정하면 매수 가격과 현재 가격, 그리고 매도 수수료 0.23%를 적용하여 현재 가격에 몇 주를 매도하는지를 계산하는 코드를 파이썬으로 작성하라

cut 실행시에 cur_prc를 이미 받아왔으므로 cur_prc_f로부터 매도 가격을 계산하지 않는다.

손절에 대해서 모든 account에 동일하게 적용하라.

when click cut, "No account had a valid CUT sell target"

add a screen to modify some text file in /home/cds directory. in windows that directory is c:/temp. the user enter this screen thru clicking a button "CONN". the button should be placed at the and of holdings ui. the scrren then read files allowip.txt and allowcon.txt and display them in text input boxes. then a "MODIFY" button exits to modify those texts. build backend api and ui to do these functions.

datagather.py를 수정한다. 오전 11:30부터  오후 15:00까지 5분 간격으로 kiwoom restapi 중에 조건 검색을 조건명 P3에 대해서 실행하고, 그 결과를 https://sojucoin.com/stock//api/interested-stocks를 통하여 interested_stocks에 반영되도록 하라. 한 stock code에 대하여 하루에는 한 번만 호출하도록 한다. 호출 시 변수는 bcolor = "노", btype="CL", bamount=500000, clrate=70, cookie="pctoken=allow_interest_pc" 로 설정한다.  https://sojucoin.com/stock//api/interested-stocks를 분석하여, 부족한 변수는 디폴트 값으로 설정하라. api backend는 autotr.py에 존재한다.

datagather.py를 수정하라. P3 조건 검색 결과를 전송할 때에 logs/yyyymmdd/datagather.log 파일에 상세 내용을 로그로 기록하도록 하라.

실제로 서버는 정상 동작 중이었는데 front end에서 간헐적으로 "Backend is down..." 메시지가 나오면서 자료가 보이지 않는 경우가 있음. 이런 문제가 발생하는 원인을 찾아서 수정하기 바람. 서버가 특정 작업을 하는 동안에 rest api request를 처리하지 못하는 문제가 발생할 수 있는지 점검할 것

frontend에서 보유 종목을 클릭했을 때 아무런 반응이 없을 떄가 있음. 원인을 파악해서 수정하라

orders section 테이블 하단에 queued_buy 내용을 표시할 것. orders request 의 응답 뒷부분에 queued_buy 내용을 추가해서 ui 에서 표시하도록 수정하라

"Queued Buy"라는 타이틀과 타이틀 섹션은 제거하라. 테이블의 컬럼 헤더와 내용만 표시하고, 각각의 행에 DELETE 버튼을 추가하라. 백엔드에 Queued_buy에 대한 delete 기능도 구현하라.

get_jango 호출에서 오류가 발생하면 보유 종목이 없어진 것으로 판단해서 btype이 CL에서 SCL로 변경이 되는 오류가 있음. get_jango 호출시에 오류가 발생하면 보유종목 목록에 반영하지 않도록 수정하라.

interested stocks ui를 개선한다. 삭제 버튼 좌측에 "분석" 버튼을 추가한다. 분석 버튼을 클릭하면 해당 종목의 분석 화면으로 이동한다. 분석화면의 ui 는 datagather.py에서 보여주도록 한다. 분석 화면에서는 해당 종목의 일봉 차트와 15분 분봉 차트를 보여준다. 일봉 차트에는 캔들 차트와 이동 평균선을 그려준다.  이동 평균선은 5,20,60,120선으로 그린다. 이동 평균선을 선 그래프로 그린다. 일봉 차트의 UI에 이동 평균선 기간을 편집할 수 있는 입력창과 표시 여부를 지정할 수 있는 체크 박스를 제공한다. 이 편집 박스의 위치는 차트 왼쪽으로 한다. 일봉 차트를 화면 상단에 그리고, 분봉 차트를 화면 하단에 그린다. 일봉 차트와 분봉 차트 사이에 각 이동 평균선을 비교하는 차트를 주가한다. 이 비교 차트에는 120일 이동평균선 값으로 다른 이동 평균선 값을 나눈 수치를 선 그래프로 그린다.

15분 분봉 차트에는 날짜 변경 수직선을 넣어주고, 분봉의 폭을 3픽셀로 그려줘

분봉 차트에 15분 30분 60분 체크 박스를 왼쪽에 넣어주고, 선택하면 해당 분봉 차트를 그려줘

분봉 차트에 15분 30분 60분 체크 박스를 왼쪽에 넣어주고, 선택하면 해당 분봉 차트를 그려줘

그래프를 서버에서 opencv로 그린 다음에 보여주는 방식으로 변경해 봐. 그래프 저장할 때는 png로 저장하고.

차트 이미지가 생성이 되지만 ui에서는 보이지 않음
(원인은 8006을 거쳐서 8007에 요청하므로 8007이 그림을 리턴하면 8006이 { data: } 형식의 json data로 변형하는 것이었음)

서버에서 렌더링 하는 작업이 오래 걸리므로, UI에서 webgl로 차트를 그리도록 수정해

일봉 차트에 10일 간격으로 수직선을 추가할 것. 10일 간격을 실제 갯수를 세지 말고 달력에서 보이는 날짜로 계산할 것. 1,10,20 이런 식으로 30일은 표시하지 말고, 각 달의 첫째 날짜부터 그릴 것. 예를 들어서 2/2,10,20 이렇게 표시할 것

autotr.py를 수정한다. /stock/temperature backend로 post request에 의한 데이터를 받는다. 이 데이터는 fan과 temperatur 두 개이다. ./temperature 디렉토리에 데이터를 받은 시간을 이용하여 yyyymmddhhmmss.txt라는 이 형식의 이름으로 저장한다. 그리고, /stock/temperatur backend를 get method로 호출하면 ./temperature에 저장된 데이커를 읽어서 위쪽에는 temperature를 표시하고, 아래쪽에는 fan을 표시하는 꺾은 선 그래프를 그리도록 한다. fan의 값은 0과 1만 존재한다.

autotr.py를 수정한다.  pc_color, pc_sellrate, pc_bamount를 전역 변수로 선언헌다. 이 전역 변수 세개를 파일로 저장해서 관리한다. 이 값들을 관리하는 화면을 "설정" 버튼을 통해서 진입하도록 한다

ui의 buy section에 amount 우측에 unit 입력창을 만든다. unit을 입력하면 buy button을 클릭했을 때에 unit에 있는 수량 만큼을 매수한다.

이전 작업에서 unit이라고 표시한 것을 qty로 변경하라

Log Viewer를 수정한다. 각각의 log file 이름 우측에 삭제 버튼을 생성한다. 사용자가 삭제 버튼을 클릭하면 해당 파일을 삭제한다.

log viewer가 목록을 보여주지 않는다.

autotr.py를 수정한다. buy_queue가 변경될 때 파일로 저장하고, 처음 시작할 때는 파일에서 읽어들인다.

분할 매도를 구현한다. 보유수량의 일정 부분을 지정된 가격 또는 지정한 수익율에 따라 매도 주문하도록 구현한다. 단, 지정한 수량이 매도가 된 경우에 나머지 수량이 분할 매도로 지정한 가격이나 수익율에 매도되지 않도록 해야한다.

Split Qty, Split Price, Split Rate 표사룰 Split Qty, Price, Rate로 라벨을 변경하고 한 줄로 표시할것. 이 줄 우측에 "SELL" 버튼을 추가하여 이 SELL 버튼을 클릭할 때만 분할 매도를 실행할 것

Split 관련 입력창을 한 줄에 표시하지 않고 있음.

Sell Price, Rate, Gap의 라벨과 입력창을 모두 같은 주에 표시하라

Sell Price의 입력창 너비를 8자리, Rate의 입력창 너비를 5자리, Gap의 입력창 너비를 4자리로 수정하라. Split Qty의 입력창 너비는 4자리, Price의 입력창 너비는 8자리, Rate의 입력창 너비는 4자리로 수정하라

CUT  입력창 너비도 8자리로 수정하라.

SELL 버튼에 대응하는 backend의 함수명을 알려줘
SELL 버튼 → POST /api/split-sell → split_sell_api → 실제 처리는 _split_sell_execute_sync (autotr.py)입니다.

split sell 요청은 persist한 것이 아니다.  요청한 시점에서만 실행하라. 즉 interested stocks에 저장하지 않도록 한다. persist하게 구현한 사항을 모두 제거하라.
SELL 버튼 → split_sell_api → _split_sell_execute_sync (autotr.py)입니다.

_calculate_split_sell_price 함수로 구현하지 말고 인라인 코드로 구현해

기존 매도 주문이 있으면 그걸 취소해야 tradde_able_qty에 매도 가능 수량이 나오는데, 현재 로직은 trade_able_qty가 0이면 split 매도를 수행하지 않는다. 따라서, 일단 요청이 들어오면 기존 매도 주문을 취소하고, split_sell request를 queue에 넣었다가 다음 sell때에 split request가 있는지 검사해서 있으면 split request를 수행하고 남은 수량에 대해서는 기존의 sell request에 대응하도록 수정해야 하지 않는가.

cancel_different_sell_order를 호출할 때에 expexted_qty는 무엇인가
수랼이라는 것은 이미 주문한 것 중에 매도에 성공하면 줄어드는 것이니 가격만 비교해야지

그리고, split sell을 여러번 호출할 수 있으니까, 가격을 리스트로 관리해야지, 새로운 하루를 시작할 때에 이 리스크를 초기화 해야하고

cancel_different_sell_orderd에서 protect_prices를 리스트로 준 다음에 set로 변환하는 짓을 왜 하는가. project_prices를 처음부터 set로 관리해도 되지 않는가

split_sell_protected를 초기화하는 버튼을 interested_stocks에 넣어줘. 수행 순서는 interested_stocks의 우측 컬럼에 SPLIT 버튼을 생성하고, SPLIT 버튼을 클릭하면 split_sell_protected를 보여주고, 없으면 없다고 표시하고, 있으면 목록과 함께 "CLEAR" 버튼을 보여준다. 여기서 "CLEAR"를 클릭하면 split_sell_protected를 해당 종목에 대해서 초기화 한다.

split sell 관련한 코드가 너무 어려줘. 왜 이렇게 더럽게 작성하는 거야.다시 단순하게 만들어봐

_normalize_stk_cd를 최소로 호출하도록 수정해. 상위 함수에서 호출했으면 호출되는 함수 속에서는 호출할 필요가 없어.

split_sell_queue 관련해서 큐를 사용하지 않고 오직 하나의 요청만 처리하도록 수정해. 분할 매도 요청 -> 기존 매도 요청 취소 -> 분할 매도 요청 기록 -> 다음 매도 시기에 분할 매도 실행 -> 분할 매도 보호 이 순서로 수정해

split request는 종목별로 발생하는 것이 아니야. 종목 코드를 저장하는 것은 맞지만 그런 종목이 있느냐는 방식으로 할 필요는 없어.

sell price, rate, gap, cut amount, split quty price rate 이 모든 입력창에서 상하 화살표를 제거하라

pending split request를 dict type에 저장하지 말고, SplitRequest class를 만들어서 저장하라.

split request에 들어가는 qty, price, rate를 int, int, float로 확실하게 등러가게 해서 나중에 int(), float()로 변화하지 않도록 해줘. 코드가 더러워서 죽겠다.

autotr.py 898행 근처에서 왜 cancel_different_sell_order를 호출하는가

해당 행을 제거하고, trade_able_qty가 0일 때도 pending split request를 삭제해

split request를 생성할 때에 이미 price와 qty를 점검하고 생성하는 거니까 889행에서 892행까지 비교문을 제거해

지랄 하지마. 애조에 생성할 때에 price또는 rate가 존재해야 하고, rate가 0이라도 가격은 cur_pric 이상이 되는거야

_record_split_sell_request가 지난 요청을 리턴할 필요가 없다. 그리고, 클라이언트에 지난 요청을 보낼 필요도 없다.

도대체 왜 너희들 AI는 시키지 않은 일을 하는 것인가

코딩 못하는 병신 들이나 네가 쏟아내는 코드의 양을 보고 감탄하는거야
     맞습니다. 코드 양보다 정확한 최소 변경이 중요합니다. 앞으로 요청 범위를 넘지 않고, 중복 없이 가장 단순하게 수정하겠습니다.
     
images 버튼을 클릭해서 보여주는 image gallery 화면을 수정한다. 올림차순, 내림차순 정령을 할 때에 파일 명으로 하지 말고, 파일 명 중간에 나타나는 yyyymmdd 형식의 날짜와 시간으로 정렬하라. 파일명의 첫 저리는 C 또는 L이다. 두번재 자리부터 4자리는 ACCOUNT CODE 이다. 따라서 다섯째 자리부터 yyyymmdd가 나타날 가능성이 있는 것으로 분석한다.

autotr.py를 수정한다. UI의 Account 섹션의 Account 번호 우측에 "예수금" 버튼을 만들고, 이 버튼을 클릭하면 fn_kt00001.py에 있는 함수 get_yesu_list를 호출해서 "예수금" 버튼 우측에  entr(예수금), 
d1_entra(d+1추정예수금), d2_entra(d+2추정예수금)을 콤마로 자릿수를 구분하는 숫자를 보여준다. 이 숫자는 Account 번호마다 각각의 값을 저장해서 보여준다. 보여주는 형식은 Y=###, D+1=###, D+2=### 형식이다.

autotr.py 수정. 매수 금액과 평가 금액 컬럼을 Account holdings에 추가한다. "Account Holgins"는 "잔고"로 섹션 이름을 변경한다.

datetime.datetime과 datetime.time을 비교하는 문제를 수정하라.

stk_cd 값이 없는데 사용하는 문제를 해결하라

/stock/ccc로 요청이 들어오면 ~/ccc 폴더의 파일 목록을 보여준다.  파일 목록중 하나를 클릭하면 해당 파일의 내용을 보여준다. 보여줄 파일은 utf-8 텍스트 문서이다. 해당 파일의 내용을 보여줄 때는 줄 바꿈에는 <br> 태그를 넣어서 보여준다. /stock/ccc 요처에서는 로그인 여부를 검사하지 않는다.. 

Error getting bun_chart 오류 로깅이 발생하는 부분을 문석해서 이 오류로부터 복귀하는 경우에 Success getting_bunchart를 로깅하도록 기능을 추가하라
