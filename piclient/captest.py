import cv2
import time

# 1. USB 카메라 열기 (V4L2 백엔드 사용)
cap = cv2.VideoCapture(0, cv2.CAP_V4L2)

if not cap.isOpened():
    print("카메라를 열 수 없습니다. 연결 상태나 장치 번호(/dev/video0)를 확인하세요.")
    exit()

# 2. LifeCam HD-3000 최적 설정 (MJPG 포맷, 1280x720 HD, 30fps)
cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
cap.set(cv2.CAP_PROP_FPS, 30)

# 3. 실제 적용된 해상도 및 FPS 확인
actual_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
actual_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
actual_fps = cap.get(cv2.CAP_PROP_FPS)
print(f"적용된 해상도: {actual_width} x {actual_height}, FPS: {actual_fps}")

# 4. TrueColor(자동 노출 및 색감 보정) 안정화를 위해 초기 프레임 버리기
for _ in range(10):
    cap.read()
    time.sleep(0.03)

# 5. 프레임 캡처 및 파일 저장
ret, frame = cap.read()

if ret:
    filename = "lifecam_hd3000_1280x720.jpg"
    cv2.imwrite(filename, frame)
    print(f"캡처 및 저장 완료: {filename} (이미지 크기: {frame.shape[1]}x{frame.shape[0]})")
else:
    print("프레임을 읽어오는 데 실패했습니다.")

# 6. 자원 해제
cap.release()
