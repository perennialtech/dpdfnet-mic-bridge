"""Small native desktop UI; inference and device discovery run out of process."""

from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime
import json
from html import escape
import logging
from logging.handlers import QueueHandler, QueueListener, RotatingFileHandler
import os
from pathlib import Path
import platform
import queue
import sys

from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QStyle,
    QSystemTrayIcon,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .desktop_process import child_command
from . import APP_NAME, vbcable

_AUDIO_WARNING = "Audio processing can't keep up. Others may hear gaps."


def _guidance(microphone):
    return f"In your calling app, choose <b>{microphone}</b> as the microphone."


class BridgeWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(560, 320)
        self.process = None
        self.closing = False
        self.stopping = False
        self.endpoint = None
        self.buffer = b""
        self.error_buffer = b""
        self.file_log = None
        self.mode = ""
        self.forced = False
        self.worker_failed = False
        self.inference_degraded = False
        self._health_sequence = 0
        self._notification_processes = set()
        self.vbcable_setup_process = None
        self.status = QLabel("Checking microphones…")
        self.tray = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = QSystemTrayIcon(
                self.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon),
                self,
            )
            self.tray.setToolTip(APP_NAME)
            self.tray.show()
        self.microphones = QComboBox()
        self.refresh = QPushButton("Refresh")
        self.refresh.clicked.connect(self.discover)
        self.start = QPushButton("Start")
        self.start.setEnabled(False)
        self.start.clicked.connect(self.start_bridge)
        self.stop = QPushButton("Stop")
        self.stop.setEnabled(False)
        self.stop.clicked.connect(self.stop_bridge)
        name = "CABLE Output" if platform.system() == "Windows" else "DPDFNet_Mic"
        self.guidance = QLabel(_guidance(name))
        self.guidance.setWordWrap(True)
        self.driver = QLabel()
        self.driver.setWordWrap(True)
        self.driver.setOpenExternalLinks(True)
        self.driver.hide()
        self.install_driver = QPushButton("Install VB-CABLE…")
        self.install_driver.clicked.connect(self.install_vbcable)
        self.install_driver.hide()
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(1500)
        self.log.setMinimumHeight(200)
        self.log.hide()
        self.diagnostics = QPushButton("Show details")
        self.diagnostics.clicked.connect(
            lambda: self.show_diagnostics(self.log.isHidden())
        )
        self.copy_details = QPushButton("Copy details")
        self.copy_details.clicked.connect(
            lambda: QApplication.clipboard().setText(self.log.toPlainText())
        )
        self.copy_details.hide()
        self.open_logs = QPushButton("Open log folder")
        self.open_logs.hide()
        layout = QVBoxLayout()
        layout.addWidget(QLabel("Microphone"))
        row = QHBoxLayout()
        row.addWidget(self.microphones, 1)
        row.addWidget(self.refresh)
        layout.addLayout(row)
        layout.addWidget(self.driver)
        layout.addWidget(self.install_driver)
        buttons = QHBoxLayout()
        buttons.addWidget(self.start)
        buttons.addWidget(self.stop)
        layout.addLayout(buttons)
        layout.addWidget(self.status)
        layout.addWidget(self.guidance)
        details = QHBoxLayout()
        details.addWidget(self.diagnostics)
        details.addWidget(self.copy_details)
        details.addWidget(self.open_logs)
        layout.addLayout(details)
        layout.addWidget(self.log, 1)
        widget = QWidget()
        widget.setLayout(layout)
        self.setCentralWidget(widget)
        self.deadline = QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(self.timed_out)
        self.vbcable_setup_timer = QTimer(self)
        self.vbcable_setup_timer.timeout.connect(self.check_vbcable_setup)
        QTimer.singleShot(0, self.discover)

    def log_message(self, text):
        if not text.strip():
            return
        line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {text.rstrip()}"
        self.log.appendPlainText(line)
        if self.file_log is not None:
            self.file_log.info(line)

    def show_diagnostics(self, visible=True):
        self.log.setVisible(visible)
        self.copy_details.setVisible(visible)
        self.open_logs.setVisible(visible and self.file_log is not None)
        self.diagnostics.setText("Hide details" if visible else "Show details")

    def spawn(self, mode, arguments):
        self.mode = mode
        self.buffer = b""
        self.error_buffer = b""
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.SeparateChannels)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUNBUFFERED", "1")
        env.insert("PYTHONIOENCODING", "utf-8")
        self.process.setProcessEnvironment(env)
        self.process.readyReadStandardOutput.connect(self.read_output)
        self.process.readyReadStandardError.connect(self.read_error)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.process_error)
        executable, arguments = child_command(arguments)
        self.process.start(executable, arguments)

    def discover(self):
        self.start.setEnabled(False)
        self.refresh.setEnabled(False)
        self.microphones.clear()
        self.stopping = False
        self.status.setText("Checking microphones…")
        self.log_message(self.status.text())
        if platform.system() == "Windows":
            self.deadline.start(90000)
        self.spawn("inventory", ["_desktop-inventory"])

    def start_bridge(self):
        if self.process is not None:
            return
        self.start.setEnabled(False)
        self.refresh.setEnabled(False)
        self.microphones.setEnabled(False)
        self.stop.setEnabled(True)
        self.endpoint = None
        self.stopping = self.forced = False
        self.worker_failed = False
        self.inference_degraded = False
        self._health_sequence = 0
        if platform.system() == "Windows":
            self.guidance.setText(_guidance("CABLE Output"))
        self.status.setText("Starting microphone…")
        self.log_message(f"Starting {self.microphones.currentText()}…")
        if platform.system() == "Windows":
            self.deadline.start(90000)
        self.spawn(
            "worker",
            ["_desktop-worker", "--device", str(self.microphones.currentData())],
        )

    def install_vbcable(self):
        if self.vbcable_setup_running():
            return
        if vbcable.driver_installed():
            QMessageBox.information(
                self,
                "VB-CABLE already installed",
                "VB-CABLE is already installed. Restart Windows, then click Refresh.",
            )
            return
        if (
            QMessageBox.question(
                self,
                "Install VB-CABLE?",
                "VB-CABLE is a donationware driver from VB-Audio. Setup requires "
                "administrator approval and a Windows restart. Open the installer?",
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        # The service may have registered while the confirmation was open.
        if self.vbcable_setup_running():
            return
        try:
            self.vbcable_setup_process = vbcable.launch_setup()
        except (OSError, RuntimeError) as exc:
            self.log_message(str(exc))
            QMessageBox.warning(self, "VB-CABLE installation", str(exc))
            return
        self.vbcable_setup_timer.start(1000)
        self.install_driver.hide()
        QMessageBox.information(
            self,
            "VB-CABLE installer launched",
            "Complete setup in the VB-Audio window, restart Windows, "
            "then click Refresh here.",
        )

    def vbcable_setup_running(self):
        if self.vbcable_setup_process is None:
            return False
        try:
            if self.vbcable_setup_process.running():
                return True
        except OSError as exc:
            # An unknown state must not permit a second vendor setup.
            self.vbcable_setup_timer.stop()
            self.log_message(str(exc))
            return True
        self.vbcable_setup_process = None
        self.vbcable_setup_timer.stop()
        return False

    def check_vbcable_setup(self):
        if self.vbcable_setup_running() or self.driver.isHidden():
            return
        if vbcable.driver_installed():
            self.driver.setText(
                "VB-CABLE is registered. Restart Windows, then click Refresh."
            )
            self.status.setText("Restart Windows, then click Refresh.")
            self.install_driver.hide()
        else:
            self.driver.setText(
                "VB-CABLE wasn't installed. Run setup again, or restart Windows and click Refresh."
            )
            self.status.setText(
                "Install VB-CABLE, restart Windows, then click Refresh."
            )
            self.install_driver.setVisible(vbcable.bundled_setup() is not None)

    def stop_bridge(self):
        if self.process is None:
            return
        self.stopping = True
        self.stop.setEnabled(False)
        self.status.setText("Stopping microphone…")
        self.log_message(self.status.text())
        self.process.write(b"stop\n")
        self.process.closeWriteChannel()
        self.deadline.start(10000)

    def timed_out(self):
        if self.process is None:
            return
        self.forced = True
        if self.stopping:
            self.log_message("The audio process did not stop within 10 seconds.")
        else:
            stage = (
                "Microphone discovery" if self.mode == "inventory" else "Audio startup"
            )
            self.log_message(f"{stage} did not finish within 90 seconds.")
        self.show_diagnostics()
        self.process.kill()

    def show_inventory(self, microphones, driver_ready):
        for item in microphones:
            self.microphones.addItem(item["name"], item["key"])
        self.driver.setVisible(not driver_ready)
        self.install_driver.hide()
        self.start.setEnabled(bool(microphones) and driver_ready)
        if driver_ready:
            status = (
                "Ready to start."
                if microphones
                else "No microphones found. Connect one and click Refresh."
            )
        elif vbcable.driver_installed():
            self.log_message("VB-CABLE is registered, but no usable pair was found.")
            self.driver.setText(
                "VB-CABLE isn't available as an audio device. "
                "Restart Windows, check Sound settings, then click Refresh. "
                '<a href="https://vb-audio.com/Cable/">VB-Audio support</a>.'
            )
            status = "Restart Windows, then click Refresh."
        elif self.vbcable_setup_running():
            self.driver.setText(
                "Complete VB-CABLE setup in the VB-Audio window, restart Windows, then click Refresh."
            )
            status = "Waiting for VB-CABLE setup."
        else:
            self.log_message("VB-CABLE is not installed.")
            self.driver.setText(
                "VB-CABLE isn't installed. Install it, restart Windows, then click Refresh. "
                '<a href="https://www.vb-cable.com">VB-Audio website</a>.'
            )
            self.install_driver.setVisible(vbcable.bundled_setup() is not None)
            status = "Install VB-CABLE, restart Windows, then click Refresh."
        self.status.setText(status)
        self.log_message(status)

    def read_output(self):
        data = self.buffer + bytes(self.process.readAllStandardOutput())
        *lines, self.buffer = data.split(b"\n")
        for line in lines:
            try:
                message = json.loads(line)
            except ValueError:
                self.log_message(line.decode("utf-8", errors="replace"))
                continue
            if self.mode == "inventory" and "microphones" in message:
                self.show_inventory(message["microphones"], message["driver_ready"])
            elif message.get("event") == "ready" and not self.stopping:
                self.deadline.stop()
                if message.get("microphone"):
                    microphone = escape(str(message["microphone"]))
                    self.guidance.setText(_guidance(microphone))
                    self.log_message(
                        f"Use {message['microphone']} in your calling app."
                    )
                if not self.inference_degraded:
                    self.status.setText("Noise reduction is on.")
            elif message.get("event") == "endpoints":
                self.endpoint = message
            elif (
                message.get("event") == "inference_health"
                and self.mode == "worker"
                and not self.stopping
            ):
                # Callbacks may be queued in a different order from monitor
                # transitions. Ignore older events rather than clearing a
                # warning for an earlier recovery.
                sequence = message["sequence"]
                if sequence <= self._health_sequence:
                    continue
                self._health_sequence = sequence
                self.log_message(
                    f"Audio processing is {message['state']} "
                    f"(real-time factor {message['rtf']:.2f})."
                )
                degraded = message["state"] == "degraded"
                if degraded != self.inference_degraded:
                    self.inference_degraded = degraded
                    self.status.setText(
                        _AUDIO_WARNING if degraded else "Noise reduction is on."
                    )
                    if degraded:
                        self.notify_overload()

    def read_error(self):
        # A pipe read can split a Windows device name inside a UTF-8 character.
        data = self.error_buffer + bytes(self.process.readAllStandardError())
        *lines, self.error_buffer = data.split(b"\n")
        for line in lines:
            self.log_message(line.decode("utf-8", errors="replace"))

    def notify_overload(self):
        if platform.system() == "Linux":
            # Observe the exit status asynchronously. Successful process launch
            # does not mean the desktop notification server accepted the request.
            notifier = QProcess(self)
            notifier.setProgram("notify-send")
            notifier.setArguments([f"--app-name={APP_NAME}", APP_NAME, _AUDIO_WARNING])
            env = QProcessEnvironment.systemEnvironment()
            if getattr(sys, "frozen", False):
                original = env.value("LD_LIBRARY_PATH_ORIG")
                if original:
                    env.insert("LD_LIBRARY_PATH", original)
                else:
                    env.remove("LD_LIBRARY_PATH")
            notifier.setProcessEnvironment(env)
            self._notification_processes.add(notifier)
            notifier.finished.connect(
                lambda code, status, process=notifier: self._notification_finished(
                    process, code, status
                )
            )
            notifier.errorOccurred.connect(
                lambda error, process=notifier: self._notification_error(process, error)
            )
            notifier.start()
            QTimer.singleShot(
                3000, lambda process=notifier: self._notification_timeout(process)
            )
            return
        self._notification_fallback()

    def _notification_fallback(self):
        if self.tray is not None:
            self.tray.showMessage(
                APP_NAME, _AUDIO_WARNING, QSystemTrayIcon.MessageIcon.Warning
            )

    def _notification_finished(self, process, code, status):
        self._complete_notification(
            process, code == 0 and status == QProcess.ExitStatus.NormalExit
        )

    def _notification_error(self, process, error):
        # Crashed is also emitted when kill() is requested. The finished
        # signal, not that error, establishes that the child has exited.
        if error == QProcess.ProcessError.FailedToStart:
            self._complete_notification(process, False)

    def _notification_timeout(self, process):
        if process in self._notification_processes:
            # Wait for QProcess.finished before releasing the running child.
            process.kill()

    def _complete_notification(self, process, succeeded):
        if process not in self._notification_processes:
            return
        self._notification_processes.remove(process)
        if not succeeded and not self.closing:
            self._notification_fallback()
        process.deleteLater()
        if self.closing and self.process is None and not self._notification_processes:
            QTimer.singleShot(0, self.close)

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.log_message(self.process.errorString())
            self.finished(2, QProcess.ExitStatus.CrashExit)

    def finished(self, code, exit_status):
        self.deadline.stop()
        self.read_output()
        self.read_error()
        self.log_message(self.buffer.decode("utf-8", errors="replace"))
        self.log_message(self.error_buffer.decode("utf-8", errors="replace"))
        previous_mode = self.mode
        if code or exit_status == QProcess.ExitStatus.CrashExit:
            result = (
                "crashed" if exit_status == QProcess.ExitStatus.CrashExit else "exited"
            )
            self.log_message(
                f"The {previous_mode} process {result} with code {code} "
                f"(0x{code & 0xFFFFFFFF:08X})."
            )
            code = code or 2
        if previous_mode == "worker":
            self.worker_failed = self.forced or (code != 0 and not self.stopping)
        if previous_mode == "cleanup" and self.worker_failed:
            code = code or 2
        process = self.process
        self.process = None
        process.deleteLater()
        if previous_mode == "worker" and self.endpoint is not None:
            endpoint, self.endpoint = self.endpoint, None
            # The child normally cleaned up already. Verify ownership before a
            # recovery pass, including when a native crash skipped its finally.
            self.spawn(
                "cleanup",
                ["_desktop-cleanup", endpoint["sink"], json.dumps(endpoint["modules"])],
            )
            self.status.setText("Finishing shutdown…")
            if code != 0 and not self.stopping:
                self.show_diagnostics()
            return
        self.stop.setEnabled(False)
        self.refresh.setEnabled(True)
        self.microphones.setEnabled(True)
        if previous_mode != "inventory":
            self.start.setEnabled(
                self.microphones.count() > 0 and self.driver.isHidden()
            )
            if code == 0:
                self.status.setText("Stopped.")
        if code != 0:
            self.status.setText(
                "Couldn't list microphones. Check details and click Refresh."
                if previous_mode == "inventory"
                else "Audio failed. Check details, then click Refresh."
            )
            self.show_diagnostics()
        if self.closing:
            self.close()

    def closeEvent(self, event):
        if self.process is not None:
            self.closing = True
            if self.mode == "worker":
                if not self.stopping:
                    self.stop_bridge()
            elif self.mode == "inventory":
                self.process.kill()
            event.ignore()
        else:
            # Leave the window alive until QProcess.finished releases each
            # notifier. Closing must neither block Qt nor delete live children.
            self.closing = True
            self.vbcable_setup_timer.stop()
            if self.vbcable_setup_process is not None:
                self.vbcable_setup_process.close()
                self.vbcable_setup_process = None
            for notifier in tuple(self._notification_processes):
                if notifier.state() == QProcess.ProcessState.NotRunning:
                    self._complete_notification(notifier, True)
                else:
                    notifier.kill()
            if self._notification_processes:
                event.ignore()
            else:
                event.accept()


def desktop_main() -> int:
    app = QApplication.instance() or QApplication([sys.argv[0]])
    app.setApplicationName(APP_NAME)
    try:
        window = BridgeWindow()
        with ExitStack() as cleanup:
            state = None
            if sys.platform == "win32" and os.getenv("LOCALAPPDATA"):
                state = Path(os.environ["LOCALAPPDATA"])
            elif sys.platform == "linux":
                state = Path(os.getenv("XDG_STATE_HOME", ""))
                if not state.is_absolute():
                    state = Path.home() / ".local/state"
            if state is not None:
                directory = state / APP_NAME
                try:
                    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                    handler = RotatingFileHandler(
                        directory / "bridge.log",
                        maxBytes=512 * 1024,
                        backupCount=1,
                        encoding="utf-8",
                    )
                except OSError as exc:
                    window.log_message(f"Could not save the diagnostic log. {exc}")
                else:
                    cleanup.callback(handler.close)
                    messages = queue.SimpleQueue()
                    listener = QueueListener(messages, handler)
                    listener.start()
                    cleanup.callback(listener.stop)
                    window.file_log = logging.Logger("desktop")
                    window.file_log.addHandler(QueueHandler(messages))
                    window.open_logs.clicked.connect(
                        lambda: QDesktopServices.openUrl(
                            QUrl.fromLocalFile(str(directory))
                        )
                    )
            window.show()
            return app.exec()
    except Exception as exc:
        QMessageBox.critical(None, APP_NAME, str(exc))
        return 2
