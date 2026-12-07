"""Play a locally produced animation from the diary, keeping its buffer alive."""
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QMovie


class MemoryMovie(QMovie):
    def __init__(self, data, parent):
        super().__init__(parent)
        self.buffer = QBuffer(self)
        self.buffer.setData(data)
        self.buffer.open(QIODevice.ReadOnly)
        self.setDevice(self.buffer)
        self.setFormat(b"gif")
