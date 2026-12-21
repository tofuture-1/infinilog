"""DM helper transport. No widgets, settings or capture history."""
import json
from pathlib import Path
import sys

from PySide6 import QtCore
from app.can.dm_can_native import WIRE_PREFIX, find_library


class DmAdapter(QtCore.QObject):
    message = QtCore.Signal(object)
    finished = QtCore.Signal(str, int, bool, str)
    label = "DM CAN"

    def __init__(self, root, library="", parent=None):
        super().__init__(parent)
        self.root = root
        self.library = library
        self.operation = ""
        self.pending = bytearray()
        self.errors = bytearray()
        self.stopping = False
        self.process = QtCore.QProcess(self)
        self.process.readyReadStandardOutput.connect(self._read)
        self.process.readyReadStandardError.connect(self._read_error)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._error)

    def library_path(self):
        return find_library(self.root) or (self.library if self.library and Path(self.library).is_file() else "")

    def start(self, operation, *args):
        path = self.root if operation == "install" else self.library_path()
        if self.operation or not path:
            return False
        self.operation = operation
        self.pending.clear()
        self.errors.clear()
        self.stopping = False
        entry = [] if getattr(sys, "frozen", False) else [str(Path(__file__).resolve().parents[2] / "infinilog.py")]
        self.process.start(sys.executable, [*entry, "--can-native-helper", operation, str(path), *map(str, args)])
        return True

    def _read(self):
        self.feed(bytes(self.process.readAllStandardOutput()))

    def feed(self, chunk):
        self.pending.extend(chunk)
        lines = self.pending.split(b"\n")
        self.pending = lines.pop()
        prefix = WIRE_PREFIX.encode()
        for line in lines:
            if line.startswith(prefix):
                try:
                    msg = json.loads(line[len(prefix):])
                    if not isinstance(msg, dict):
                        raise ValueError()
                except ValueError:
                    msg = {"error": "Invalid CAN helper message"}
                self.message.emit(msg)

    def _read_error(self):
        self.errors.extend(bytes(self.process.readAllStandardError()))
        del self.errors[:-4096]

    def stop(self):
        if self.operation:
            self.stopping = True
            self.process.write(b"stop\n")
            self.process.closeWriteChannel()
            if not self.process.waitForFinished(1000):
                self.process.kill()
                self.process.waitForFinished(1000)

    def _finished(self, code, _status):
        if not self.operation:
            return
        self._read()
        self._read_error()
        operation, self.operation = self.operation, ""
        self.finished.emit(operation, code, self.stopping, self.errors.decode("utf8", "replace").strip())

    def _error(self, error):
        if error == QtCore.QProcess.ProcessError.FailedToStart:
            self.message.emit({"error": self.process.errorString()})
            self._finished(1, None)
