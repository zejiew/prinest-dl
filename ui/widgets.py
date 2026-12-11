from PySide6.QtCore import QPoint, QRect, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.models import BoardItem, PinItem


class FlowLayout(QLayout):
    """Responsive flow layout for pin and board cards."""

    def __init__(self, parent: QWidget | None = None, margin: int = 8, spacing: int = 14) -> None:
        super().__init__(parent)
        self._items = []
        self._spacing = spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        m = self.contentsMargins()
        effective = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = effective.x()
        y = effective.y()
        line_height = 0

        for item in self._items:
            wid = item.widget()
            if wid and not wid.isVisible():
                continue
            item_size = item.sizeHint()
            next_x = x + item_size.width() + self._spacing
            if next_x - self._spacing > effective.right() and line_height > 0:
                x = effective.x()
                y = y + line_height + self._spacing
                next_x = x + item_size.width() + self._spacing
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), item_size))
            x = next_x
            line_height = max(line_height, item_size.height())

        return y + line_height - rect.y() + m.bottom()


class AsyncImageCache(QNetworkAccessManager):
    """Lightweight async image fetcher + in-memory QPixmap cache."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._cache: dict[str, QPixmap] = {}
        self._pending: dict[str, list] = {}

    def load_image(self, url: str, callback) -> None:
        if not url:
            return
        if url in self._cache:
            callback(self._cache[url])
            return
        if url in self._pending:
            self._pending[url].append(callback)
            return
        self._pending[url] = [callback]
        req = QNetworkRequest(QUrl(url))
        req.setRawHeader(
            b"User-Agent",
            b"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        )
        req.setRawHeader(b"Referer", b"https://www.pinterest.com/")
        reply = self.get(req)
        reply.finished.connect(lambda r=reply, u=url: self._on_finished(r, u))

    def _on_finished(self, reply: QNetworkReply, url: str) -> None:
        callbacks = self._pending.pop(url, [])
        if reply.error() == QNetworkReply.NetworkError.NoError:
            data = reply.readAll()
            pix = QPixmap()
            if pix.loadFromData(bytes(data)):
                self._cache[url] = pix
                for cb in callbacks:
                    try:
                        cb(pix)
                    except RuntimeError:
                        pass
        reply.deleteLater()


def rounded_pixmap(pix: QPixmap, target_size: QSize, radius: int = 12) -> QPixmap:
    scaled = pix.scaled(
        target_size,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    x = max(0, (scaled.width() - target_size.width()) // 2)
    y = max(0, (scaled.height() - target_size.height()) // 2)
    cropped = scaled.copy(x, y, target_size.width(), target_size.height())

    out = QPixmap(target_size)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(0, 0, target_size.width(), target_size.height(), radius, radius)
    painter.setClipPath(path)
    painter.drawPixmap(0, 0, cropped)
    painter.end()
    return out


class PinCardWidget(QFrame):
    """Selectable card for a single Pinterest pin."""

    selection_changed = Signal(bool)
    preview_requested = Signal(object)  # PinItem

    def __init__(
        self,
        pin: PinItem,
        image_cache: AsyncImageCache,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.pin = pin
        self.setFixedSize(212, 288)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        # Thumbnail container
        self.img_label = QLabel("加载中 ✦")
        self.img_label.setFixedSize(196, 210)
        self.img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_label.setStyleSheet(
            "background: #E0F2FE; border-radius: 12px; color: #38BDF8; font-weight: bold;"
        )
        layout.addWidget(self.img_label)

        # Bottom metadata row
        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(2, 0, 2, 0)
        meta_row.setSpacing(6)

        self.checkbox = QCheckBox()
        self.checkbox.setChecked(True)
        self.checkbox.stateChanged.connect(self._on_check_changed)
        meta_row.addWidget(self.checkbox)

        self.res_badge = QLabel(pin.resolution_text)
        self.res_badge.setStyleSheet(
            "background: #E0F2FE; color: #0284C7; border-radius: 8px; "
            "padding: 2px 7px; font-size: 10px; font-weight: 700;"
        )
        meta_row.addWidget(self.res_badge)
        meta_row.addStretch()

        btn_zoom = QPushButton("🔍")
        btn_zoom.setFixedSize(26, 24)
        btn_zoom.setToolTip("查看大图预览")
        btn_zoom.setStyleSheet(
            "QPushButton { background: #F0F9FF; border: 1px solid #BAE6FD; "
            "border-radius: 8px; padding: 0px; font-size: 11px; }"
            "QPushButton:hover { background: #BAE6FD; }"
        )
        btn_zoom.clicked.connect(lambda: self.preview_requested.emit(self.pin))
        meta_row.addWidget(btn_zoom)
        layout.addLayout(meta_row)

        title_text = pin.title or f"Pin #{pin.pin_id}"
        self.title_label = QLabel(title_text)
        self.title_label.setWordWrap(False)
        self.title_label.setStyleSheet("color: #0C4A6E; font-size: 11px; font-weight: 600;")
        self.title_label.setToolTip(title_text)
        layout.addWidget(self.title_label)

        self._update_card_style()
        image_cache.load_image(pin.thumb_url or pin.preview_url, self._set_pixmap)

    def _set_pixmap(self, pix: QPixmap) -> None:
        if not pix.isNull():
            self.img_label.setPixmap(rounded_pixmap(pix, QSize(196, 210), 12))
            if self.pin.width == 0:
                self.res_badge.setText(f"{pix.width()}×{pix.height()}")

    def is_selected(self) -> bool:
        return self.checkbox.isChecked()

    def set_selected(self, selected: bool) -> None:
        self.checkbox.setChecked(selected)

    def _on_check_changed(self) -> None:
        self._update_card_style()
        self.selection_changed.emit(self.checkbox.isChecked())

    def _update_card_style(self) -> None:
        if self.checkbox.isChecked():
            self.setStyleSheet(
                "PinCardWidget { background: #FFFFFF; border: 2px solid #0EA5E9; "
                "border-radius: 15px; }"
                "PinCardWidget:hover { background: #F8FDFF; }"
            )
        else:
            self.setStyleSheet(
                "PinCardWidget { background: rgba(255,255,255,0.82); "
                "border: 1.5px solid #BAE6FD; border-radius: 15px; }"
                "PinCardWidget:hover { border-color: #38BDF8; background: #FFFFFF; }"
            )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.checkbox.toggle()
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        self.preview_requested.emit(self.pin)
        super().mouseDoubleClickEvent(event)


class BoardCardWidget(QFrame):
    """Card representing a user's Pinterest Board (收藏夹)."""

    open_board = Signal(object)      # BoardItem
    download_board = Signal(object)  # BoardItem

    def __init__(
        self,
        board: BoardItem,
        image_cache: AsyncImageCache,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.board = board
        self.setFixedSize(250, 260)
        self.setStyleSheet(
            "BoardCardWidget { background: #FFFFFF; border: 1.5px solid #BAE6FD; "
            "border-radius: 16px; }"
            "BoardCardWidget:hover { border: 2px solid #38BDF8; background: #F8FDFF; }"
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        self.cover_label = QLabel("✨ 收藏夹")
        self.cover_label.setFixedSize(230, 140)
        self.cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cover_label.setStyleSheet(
            "background: qlineargradient(x1:0, y1:0, x2:1, y2:1, "
            "stop:0 #E0F2FE, stop:1 #BAE6FD); "
            "border-radius: 12px; color: #0284C7; font-weight: bold;"
        )
        layout.addWidget(self.cover_label)

        title_row = QHBoxLayout()
        name_lbl = QLabel(board.name)
        name_lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #0C4A6E;")
        name_lbl.setToolTip(board.name)
        title_row.addWidget(name_lbl, 1)

        count_lbl = QLabel(f"✦ {board.pin_count} 图")
        count_lbl.setStyleSheet(
            "background: #E0F2FE; color: #0284C7; border-radius: 9px; "
            "padding: 2px 8px; font-size: 11px; font-weight: 700;"
        )
        title_row.addWidget(count_lbl)
        layout.addLayout(title_row)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_open = QPushButton("预览内容")
        btn_open.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_open.clicked.connect(lambda: self.open_board.emit(self.board))
        btn_dl = QPushButton("下载全部 ✦")
        btn_dl.setObjectName("PrimaryBtn")
        btn_dl.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_dl.clicked.connect(lambda: self.download_board.emit(self.board))
        btn_row.addWidget(btn_open)
        btn_row.addWidget(btn_dl)
        layout.addLayout(btn_row)

        if board.cover_url:
            image_cache.load_image(board.cover_url, self._set_cover)

    def _set_cover(self, pix: QPixmap) -> None:
        if not pix.isNull():
            self.cover_label.setPixmap(rounded_pixmap(pix, QSize(230, 140), 12))


class ImagePreviewDialog(QDialog):
    """Modal preview for a single Pin at higher resolution."""

    download_single = Signal(object)

    def __init__(
        self,
        pin: PinItem,
        image_cache: AsyncImageCache,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.pin = pin
        self.setWindowTitle(f"图片预览 ✦ {pin.title or pin.pin_id}")
        self.resize(760, 680)
        self.setStyleSheet("background: #F0F9FF;")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        self.img_lbl = QLabel("高清图加载中 ✦...")
        self.img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.img_lbl.setStyleSheet(
            "background: #FFFFFF; border: 1.5px solid #BAE6FD; border-radius: 14px; color: #38BDF8;"
        )
        layout.addWidget(self.img_lbl, 1)

        footer = QHBoxLayout()
        info = QLabel(f"📌 {pin.title or pin.pin_id}  |  尺寸: {pin.resolution_text}")
        info.setStyleSheet("color: #0C4A6E; font-weight: 600;")
        footer.addWidget(info, 1)

        btn_dl = QPushButton("下载原图 ✦")
        btn_dl.setObjectName("PrimaryBtn")
        btn_dl.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_dl.clicked.connect(lambda: self.download_single.emit(self.pin))
        footer.addWidget(btn_dl)
        layout.addLayout(footer)

        image_cache.load_image(pin.preview_url or pin.original_url or pin.thumb_url, self._on_img)

    def _on_img(self, pix: QPixmap) -> None:
        if not pix.isNull():
            scaled = pix.scaled(
                710, 560,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.img_lbl.setPixmap(scaled)
