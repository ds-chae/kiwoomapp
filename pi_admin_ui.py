"""Local Qt application for signing and submitting Raspberry Pi tasks."""

import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import Qt, QUrl
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest, QSslCertificate, QSslConfiguration
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from pi_protocol import AppConfig, Task
from sign_pi_task import sign_task


def unlock_windows_password(path: Path) -> bytes:
    script = """
    $ErrorActionPreference = 'Stop'
    $secret = Import-Clixml -LiteralPath $env:KIWOOM_SIGNING_PASSWORD_FILE
    if ($secret -isnot [Security.SecureString]) { throw 'Expected a protected password' }
    [Console]::Write([Net.NetworkCredential]::new('', $secret).Password)
    """
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-NonInteractive", "-Command", script],
        env={**os.environ, "KIWOOM_SIGNING_PASSWORD_FILE": str(path.resolve())},
        capture_output=True, check=True, timeout=8, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return result.stdout


class AdminWindow(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Raspberry Pi 작업 제출")
        self.resize(640, 490)
        self.network = QNetworkAccessManager(self)
        self.reply: QNetworkReply | None = None
        self.task_id = ""

        self.server = QLineEdit()
        self.server.setPlaceholderText("https://pi-api.example.net:8443")
        self.server.setText(os.getenv("PI_SERVER_URL", ""))
        self.device = QLineEdit(os.getenv("PI_DEVICE_ID", "pi-home"))
        self.token = self.secret_field()
        self.token.setText(os.getenv("PI_ADMIN_TOKEN", ""))
        self.ca_path = QLineEdit(os.getenv("PI_CA_BUNDLE", ""))
        self.key_path = QLineEdit(str(Path(__file__).resolve().parent / "pi-keys/admin-private.pem"))
        self.key_password = self.secret_field()
        self.key_password.setPlaceholderText("Windows 암호 파일이 있으면 비워도 됩니다")
        self.operation = QComboBox()
        self.operation.addItem("시스템 상태 조회", "get_system_status")
        self.operation.addItem("앱 재시작", "restart_app")
        self.operation.addItem("설정 동기화", "sync_config")
        self.ttl = QSpinBox()
        self.ttl.setRange(1, 900)
        self.ttl.setValue(300)
        self.ttl.setSuffix("초")
        self.log_level = QComboBox()
        self.log_level.addItems(["DEBUG", "INFO", "WARNING", "ERROR"])
        self.log_level.setCurrentText("INFO")
        self.interval = QSpinBox()
        self.interval.setRange(1, 3600)
        self.interval.setValue(30)
        self.interval.setSuffix("초")
        self.config = QGroupBox("앱 설정")
        config_layout = QFormLayout(self.config)
        config_layout.addRow("로그 수준", self.log_level)
        config_layout.addRow("수집 주기", self.interval)

        form = QFormLayout()
        form.addRow("API 서버", self.server)
        form.addRow("장비 ID", self.device)
        form.addRow("관리자 토큰", self.token)
        form.addRow("사설 CA (선택)", self.file_field(self.ca_path))
        form.addRow("Ed25519 개인키", self.file_field(self.key_path))
        form.addRow("개인키 암호", self.key_password)
        form.addRow("작업", self.operation)
        form.addRow("유효 기간", self.ttl)

        self.submit = QPushButton("서명하고 제출")
        self.submit.clicked.connect(self.submit_task)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.config)
        layout.addWidget(self.submit)
        layout.addWidget(self.status)
        layout.addStretch()
        self.operation.currentIndexChanged.connect(self.update_config)
        self.update_config()

    @staticmethod
    def secret_field() -> QLineEdit:
        field = QLineEdit()
        field.setEchoMode(QLineEdit.EchoMode.Password)
        return field

    def file_field(self, field: QLineEdit) -> QHBoxLayout:
        def choose() -> None:
            filename, _ = QFileDialog.getOpenFileName(self, "파일 선택", field.text())
            if filename:
                field.setText(filename)

        browse = QPushButton("찾아보기")
        browse.clicked.connect(choose)
        row = QHBoxLayout()
        row.addWidget(field)
        row.addWidget(browse)
        return row

    def update_config(self) -> None:
        self.config.setVisible(self.operation.currentData() == "sync_config")

    def submit_task(self) -> None:
        if self.reply is not None:
            return
        base = QUrl(self.server.text().strip(), QUrl.ParsingMode.StrictMode)
        if (
            not base.isValid() or base.scheme() != "https" or not base.host()
            or base.userInfo() or base.hasQuery() or base.hasFragment()
        ):
            self.status.setText("유효한 HTTPS 서버 주소를 입력하세요.")
            return
        token = self.token.text().strip()
        if not token.isascii() or not token.isprintable() or " " in token:
            self.status.setText("유효한 관리자 토큰을 입력하세요.")
            return

        base.setPath(base.path().rstrip("/") + "/tasks")
        request = QNetworkRequest(base)
        request.setTransferTimeout(15000)
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.ManualRedirectPolicy,
        )
        request.setRawHeader(b"Authorization", b"Bearer " + token.encode("ascii"))
        request.setHeader(QNetworkRequest.KnownHeaders.ContentTypeHeader, "application/json")
        custom_ca = self.ca_path.text().strip()
        if custom_ca:
            try:
                certificates = QSslCertificate.fromData(Path(custom_ca).read_bytes())
            except OSError:
                certificates = []
            if not certificates:
                self.status.setText("사설 CA 인증서를 읽을 수 없습니다.")
                return
            tls = QSslConfiguration.defaultConfiguration()
            tls.setCaCertificates(tls.caCertificates() + certificates)
            request.setSslConfiguration(tls)

        operation = self.operation.currentData()
        task_id = uuid4()
        try:
            task = Task(
                task_id=task_id, device_id=self.device.text().strip(),
                expires_at=datetime.now(timezone.utc) + timedelta(seconds=self.ttl.value()),
                operation=operation,
                config=AppConfig(
                    log_level=self.log_level.currentText(),
                    sample_interval_seconds=self.interval.value(),
                ) if operation == "sync_config" else None,
            )
        except ValueError:
            self.status.setText("장비 ID를 확인하세요. 영문, 숫자, 밑줄, 하이픈을 사용할 수 있습니다.")
            return

        key_path = Path(self.key_path.text().strip())
        password = self.key_password.text().encode("utf-8") or None
        try:
            password_file = key_path.with_name(key_path.stem + "-password.clixml")
            if password is None and sys.platform == "win32" and password_file.is_file():
                password = unlock_windows_password(password_file)
            envelope = sign_task(task, key_path, password)
        except (OSError, TypeError, ValueError, subprocess.SubprocessError):
            self.status.setText("서명에 실패했습니다. 개인키 경로와 암호를 확인하세요.")
            return

        self.task_id = str(task_id)
        self.submit.setEnabled(False)
        self.status.setText("서명된 작업을 전송하는 중입니다.")
        self.reply = self.network.post(request, envelope.model_dump_json().encode("utf-8"))
        self.reply.finished.connect(self.submission_finished)

    def submission_finished(self) -> None:
        reply = self.reply
        assert reply is not None
        code = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if code == 201 and reply.error() == QNetworkReply.NetworkError.NoError:
            message = f"서버에 등록했습니다. 작업 ID {self.task_id}"
        elif code is not None:
            message = f"서버 제출 응답 HTTP {code} · 작업 ID {self.task_id}"
        else:
            message = f"서버 응답을 확인하지 못했습니다. 작업 ID {self.task_id}로 등록 여부를 확인하세요."
        self.status.setText(message)
        self.reply = None
        reply.deleteLater()
        self.submit.setEnabled(True)


if __name__ == "__main__":
    application = QApplication(sys.argv)
    window = AdminWindow()
    window.show()
    sys.exit(application.exec())
