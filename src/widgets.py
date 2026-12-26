"""Neo Patisserie themed floating speech bubble, timer dialog, and quick notes."""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .config import (
    ASSETS_DIR,
    BASE_DIR,
    DEFAULT_MENU_ITEM_IDS,
    MENU_CUSTOM_ITEMS,
    MODEL_3D_PATH,
    normalize_menu_items,
)


THEME_QSS = """
QDialog {
    background-color: #1B1816;
    color: #F8EFE2;
    border: 1.5px solid #F3A833;
    border-radius: 12px;
    font-family: "Segoe UI";
}
QLabel {
    color: #F8EFE2;
    font-size: 13px;
}
QLineEdit, QSpinBox, QPlainTextEdit {
    background-color: #27221E;
    color: #FFF7EB;
    border: 1px solid #6E522B;
    border-radius: 8px;
    padding: 6px 8px;
    font-size: 13px;
    selection-background-color: #F3A833;
    selection-color: #1B1816;
}
QLineEdit:focus, QSpinBox:focus, QPlainTextEdit:focus {
    border: 1.5px solid #F3A833;
}
QPushButton {
    background-color: #2E2721;
    color: #FCE8C8;
    border: 1px solid #8A642E;
    border-radius: 8px;
    padding: 6px 14px;
    font-size: 13px;
    font-weight: 600;
}
QPushButton:hover {
    background-color: #3E3329;
    border-color: #F5B449;
}
QPushButton#PrimaryBtn {
    background-color: #E89A25;
    color: #1A1511;
    border-color: #FFD17A;
}
QPushButton#PrimaryBtn:hover {
    background-color: #F5AD3D;
}
"""


class SpeechBubble(QWidget):
    """Non-focus-stealing translucent Neo Patisserie speech bubble."""

    def __init__(self) -> None:
        super().__init__(None)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._text: str = ""
        self._tail_on_right: bool = True
        self._font = QFont("Segoe UI", 10)
        self._font.setWeight(QFont.Weight.Medium)

        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._fade_out)

        self._opacity_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._opacity_anim.setDuration(180)
        self._opacity_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._opacity_anim.finished.connect(self._on_anim_done)
        self._fading_out = False

    def set_always_on_top(self, on_top: bool) -> None:
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, on_top)
        if self.isVisible():
            self.show()

    def show_message(self, text: str, anchor_global: QPoint, char_width: int, duration_ms: int = 4400) -> None:
        if not text:
            return
        self._text = text
        self._fading_out = False
        self._opacity_anim.stop()

        fm = QFontMetrics(self._font)
        max_text_w = 240
        text_rect = fm.boundingRect(QRect(0, 0, max_text_w, 400), Qt.TextFlag.TextWordWrap, text)
        pad_x, pad_y = 16, 12
        tail_h = 10
        w = max(100, text_rect.width() + pad_x * 2)
        h = text_rect.height() + pad_y * 2 + tail_h

        self.resize(w + 8, h + 8)
        self.reposition(anchor_global, char_width)

        self.setWindowOpacity(0.0)
        self.show()
        self._opacity_anim.setStartValue(0.0)
        self._opacity_anim.setEndValue(1.0)
        self._opacity_anim.start()

        self._hide_timer.start(duration_ms)
        self.update()

    def reposition(self, head_top_global: QPoint, char_width: int) -> None:
        if not self.isVisible() and not self._text:
            return
        screen = QGuiApplication.screenAt(head_top_global) or QGuiApplication.primaryScreen()
        avail = screen.availableGeometry()

        bw, bh = self.width(), self.height()
        # Prefer sitting slightly above and to the left/right of head depending on screen side
        if head_top_global.x() > avail.center().x():
            x = head_top_global.x() - bw + int(char_width * 0.22)
            self._tail_on_right = True
        else:
            x = head_top_global.x() + int(char_width * 0.72)
            self._tail_on_right = False

        y = head_top_global.y() - bh + 18
        if y < avail.top() + 8:
            y = head_top_global.y() + 18
        x = max(avail.left() + 8, min(avail.right() - bw - 8, x))
        self.move(x, y)

    def _fade_out(self) -> None:
        self._fading_out = True
        self._opacity_anim.stop()
        self._opacity_anim.setStartValue(self.windowOpacity())
        self._opacity_anim.setEndValue(0.0)
        self._opacity_anim.start()

    def _on_anim_done(self) -> None:
        if self._fading_out:
            self.hide()

    def paintEvent(self, _event) -> None:
        if not self._text:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        margin = 4.0
        tail_h = 10.0
        box_rect = QRectF(margin, margin, self.width() - margin * 2, self.height() - margin * 2 - tail_h)

        path = QPainterPath()
        path.addRoundedRect(box_rect, 12.0, 12.0)

        # Pointer tail
        tx = box_rect.right() - 26.0 if self._tail_on_right else box_rect.left() + 26.0
        tail = QPainterPath()
        tail.moveTo(tx - 7.0, box_rect.bottom() - 1.0)
        tail.lineTo(tx + (8.0 if self._tail_on_right else -8.0), box_rect.bottom() + tail_h)
        tail.lineTo(tx + 7.0, box_rect.bottom() - 1.0)
        tail.closeSubpath()
        path = path.united(tail)

        # Soft drop shadow
        painter.save()
        painter.translate(0, 2)
        painter.fillPath(path, QColor(0, 0, 0, 85))
        painter.restore()

        painter.setBrush(QColor(28, 24, 21, 236))
        painter.setPen(QPen(QColor(245, 178, 66, 235), 1.6))
        painter.drawPath(path)

        painter.setFont(self._font)
        painter.setPen(QColor(255, 244, 226))
        text_box = box_rect.adjusted(14, 9, -14, -9)
        painter.drawText(
            text_box,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap,
            self._text,
        )


class CustomTimerDialog(QDialog):
    """Compact Neo Patisserie dialog to start a custom reminder timer."""

    timer_requested = Signal(int, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Таймер Neo Patisserie")
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        self.setStyleSheet(THEME_QSS)
        self.setFixedWidth(310)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        title = QLabel("Напомнить о важном деле?")
        title.setStyleSheet("font-weight: 700; font-size: 14px; color: #FFD17A;")
        layout.addWidget(title)

        row_min = QHBoxLayout()
        row_min.addWidget(QLabel("Минут:"))
        self.spin_minutes = QSpinBox()
        self.spin_minutes.setRange(1, 360)
        self.spin_minutes.setValue(15)
        row_min.addWidget(self.spin_minutes)
        layout.addLayout(row_min)

        self.edit_label = QLineEdit()
        self.edit_label.setPlaceholderText("Например: достать круассаны / перерыв")
        self.edit_label.setText("Пора сделать небольшой перерыв!")
        layout.addWidget(self.edit_label)

        btns = QHBoxLayout()
        btn_cancel = QPushButton("Отмена")
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("Запустить")
        btn_ok.setObjectName("PrimaryBtn")
        btn_ok.clicked.connect(self._accept_timer)
        btns.addStretch()
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        layout.addLayout(btns)

    def _accept_timer(self) -> None:
        label = self.edit_label.text().strip() or "Время вышло!"
        self.timer_requested.emit(self.spin_minutes.value(), label)
        self.accept()


class QuickNotesDialog(QDialog):
    """Lightweight persistent scratchpad attached to the companion."""

    notes_saved = Signal(str)

    def __init__(self, initial_text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Заметки Neo Patisserie")
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        self.setStyleSheet(THEME_QSS)
        self.resize(340, 260)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        hdr = QLabel("Быстрые заметки и список дел:")
        hdr.setStyleSheet("font-weight: 700; color: #FFD17A;")
        layout.addWidget(hdr)

        self.editor = QPlainTextEdit()
        self.editor.setPlainText(initial_text)
        self.editor.setPlaceholderText("Запиши мысли, задачи или список покупок...")
        layout.addWidget(self.editor)

        btns = QHBoxLayout()
        btn_close = QPushButton("Закрыть")
        btn_close.clicked.connect(self.reject)
        btn_save = QPushButton("Сохранить")
        btn_save.setObjectName("PrimaryBtn")
        btn_save.clicked.connect(self._save)
        btns.addStretch()
        btns.addWidget(btn_close)
        btns.addWidget(btn_save)
        layout.addLayout(btns)

    def _save(self) -> None:
        self.notes_saved.emit(self.editor.toPlainText())
        self.accept()


class _ModeCard(QFrame):
    """Clickable character mode selection card for pre-launch dialog."""

    clicked = Signal(str)
    double_clicked = Signal(str)

    def __init__(
        self,
        mode: str,
        title: str,
        subtitle: str,
        thumb_path: Path,
        crop_top: bool = False,
        enabled: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.mode = mode
        self._selected = False
        self.setEnabled(enabled)
        self.setCursor(Qt.CursorShape.PointingHandCursor if enabled else Qt.CursorShape.ArrowCursor)
        self.setFixedSize(214, 290)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        img_lbl = QLabel()
        img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        img_lbl.setFixedSize(188, 188)
        img_lbl.setStyleSheet("background-color: #25202C; border-radius: 10px;")

        if thumb_path.exists():
            px = QPixmap(str(thumb_path))
            if not px.isNull():
                if crop_top:
                    side = min(px.width(), int(px.height() * 0.45))
                    x0 = (px.width() - side) // 2
                    y0 = int(px.height() * 0.03)
                    px = px.copy(x0, y0, side, side)
                scaled = px.scaled(
                    188,
                    188,
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                if scaled.width() > 188 or scaled.height() > 188:
                    scaled = scaled.copy(
                        max(0, (scaled.width() - 188) // 2),
                        max(0, (scaled.height() - 188) // 2),
                        188,
                        188,
                    )
                img_lbl.setPixmap(scaled)
        layout.addWidget(img_lbl)

        title_lbl = QLabel(title)
        title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title_lbl.setStyleSheet("font-size: 15px; font-weight: 700; color: #FFD17A; background: transparent;")
        layout.addWidget(title_lbl)

        sub_lbl = QLabel(subtitle)
        sub_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub_lbl.setWordWrap(True)
        sub_lbl.setStyleSheet("font-size: 12px; color: #D9CCB8; background: transparent;")
        layout.addWidget(sub_lbl)

        self._apply_style()

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self._apply_style()

    def _apply_style(self) -> None:
        if self._selected:
            self.setStyleSheet(
                "_ModeCard { background-color: #2B231B; border: 2px solid #F3A833; border-radius: 12px; }"
            )
        else:
            self.setStyleSheet(
                "_ModeCard { background-color: #221D1A; border: 1.5px solid #4A3924; border-radius: 12px; }"
                "_ModeCard:hover { border-color: #9E7437; background-color: #28211C; }"
            )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self.clicked.emit(self.mode)
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isEnabled():
            self.double_clicked.emit(self.mode)
        super().mouseDoubleClickEvent(event)


class CharacterSelectDialog(QDialog):
    """Pre-launch Neo Patisserie selector to choose between 2D rig and 3D model."""

    def __init__(self, initial_mode: str = "3d", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Roxy · Neo Patisserie — Выбор персонажа")
        self.setStyleSheet(THEME_QSS)
        self.setFixedWidth(486)

        has_3d = MODEL_3D_PATH.exists()
        self.selected_mode = initial_mode if (initial_mode == "2d" or has_3d) else "2d"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)

        hdr = QLabel("Выберите версию Roxy для запуска:")
        hdr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hdr.setStyleSheet("font-size: 16px; font-weight: 700; color: #FFD17A;")
        layout.addWidget(hdr)

        cards_row = QHBoxLayout()
        cards_row.setSpacing(14)

        thumb_2d = BASE_DIR / "assets_raw" / "base_idle.jpg"
        crop_2d = thumb_2d.exists()
        if not crop_2d:
            thumb_2d = ASSETS_DIR / "tray_icon.png"

        thumb_3d = BASE_DIR / "model-scrap-v2" / "Roxy_Portrait.png"
        if not thumb_3d.exists():
            thumb_3d = ASSETS_DIR / "tray_icon.png"

        self.card_2d = _ModeCard(
            "2d",
            "2D Персонаж",
            "Оригинальный 2D-арт\nЖивой слоёный риг 60 FPS",
            thumb_2d,
            crop_top=crop_2d,
        )
        self.card_3d = _ModeCard(
            "3d",
            "3D Модель",
            "Модель из Blender в OpenGL\nВращение 360° и свечение" if has_3d else "Файл модели не найден",
            thumb_3d,
            crop_top=False,
            enabled=has_3d,
        )

        self.card_2d.clicked.connect(self._select_mode)
        self.card_3d.clicked.connect(self._select_mode)
        self.card_2d.double_clicked.connect(self._launch_mode)
        self.card_3d.double_clicked.connect(self._launch_mode)

        cards_row.addWidget(self.card_2d)
        cards_row.addWidget(self.card_3d)
        layout.addLayout(cards_row)

        hint = QLabel("Подсказка: в 3D-режиме модель можно крутить, зажав правую кнопку мыши.")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setStyleSheet("font-size: 11px; color: #B5A48B;")
        layout.addWidget(hint)

        btns = QHBoxLayout()
        btn_cancel = QPushButton("Отмена")
        btn_cancel.clicked.connect(self.reject)
        self.btn_launch = QPushButton("Запустить")
        self.btn_launch.setObjectName("PrimaryBtn")
        self.btn_launch.setDefault(True)
        self.btn_launch.clicked.connect(self.accept)
        btns.addStretch()
        btns.addWidget(btn_cancel)
        btns.addWidget(self.btn_launch)
        layout.addLayout(btns)

        self._select_mode(self.selected_mode)

    def _select_mode(self, mode: str) -> None:
        self.selected_mode = mode
        self.card_2d.set_selected(mode == "2d")
        self.card_3d.set_selected(mode == "3d")

    def _launch_mode(self, mode: str) -> None:
        self._select_mode(mode)
        self.accept()


def _draw_iso_cube(painter: QPainter, cx: float, cy: float, r: float, stroke: QColor) -> None:
    top = QPolygonF([
        QPointF(cx, cy - r),
        QPointF(cx + r * 0.88, cy - r * 0.45),
        QPointF(cx, cy + r * 0.08),
        QPointF(cx - r * 0.88, cy - r * 0.45),
    ])
    left = QPolygonF([
        QPointF(cx - r * 0.88, cy - r * 0.45),
        QPointF(cx, cy + r * 0.08),
        QPointF(cx, cy + r * 1.02),
        QPointF(cx - r * 0.88, cy + r * 0.48),
    ])
    right = QPolygonF([
        QPointF(cx + r * 0.88, cy - r * 0.45),
        QPointF(cx, cy + r * 0.08),
        QPointF(cx, cy + r * 1.02),
        QPointF(cx + r * 0.88, cy + r * 0.48),
    ])
    painter.setPen(QPen(stroke, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(QColor("#FFE09E"))
    painter.drawPolygon(top)
    painter.setBrush(QColor("#E89A25"))
    painter.drawPolygon(left)
    painter.setBrush(QColor("#B66E18"))
    painter.drawPolygon(right)


def render_menu_item_pixmap(item_id: str, size: int = 44) -> QPixmap:
    """Render a crisp Neo Patisserie vector illustration for a customizable menu item."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(size / 44.0, size / 44.0)

    gold = QColor("#F3A833")
    amber = QColor("#FFD17A")
    cream = QColor("#FFF3DD")
    coral = QColor("#F2796B")
    mint = QColor("#7ED0A6")
    sky = QColor("#89B9F5")
    violet = QColor("#B497F7")
    ink = QColor("#1D1610")

    if item_id == "character_mode":
        painter.setPen(QPen(sky, 1.8))
        painter.setBrush(QColor("#233040"))
        painter.drawRoundedRect(QRectF(8, 11, 16, 16), 3.5, 3.5)
        painter.setPen(cream)
        painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        painter.drawText(QRectF(8, 11, 16, 16), Qt.AlignmentFlag.AlignCenter, "2D")
        _draw_iso_cube(painter, 27.5, 25.0, 10.2, ink)

    elif item_id == "camera_3d":
        _draw_iso_cube(painter, 22, 20.5, 9.5, ink)
        painter.setPen(QPen(sky, 2.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawArc(QRectF(7, 24, 30, 12), 165 * 16, 215 * 16)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(sky)
        painter.drawPolygon(QPolygonF([QPointF(34, 28), QPointF(38, 33), QPointF(30, 34)]))

    elif item_id == "animations":
        painter.setPen(QPen(ink, 1.4))
        painter.setBrush(amber)
        painter.drawRoundedRect(QRectF(14, 17, 15, 16), 7, 7)
        for fx, fy, fh, ang in [(13, 12, 11, -18), (18, 9, 13, -6), (23, 10, 12, 8), (27, 13, 10, 20)]:
            painter.save()
            painter.translate(fx, fy + fh)
            painter.rotate(ang)
            painter.drawRoundedRect(QRectF(-2.2, -fh, 4.4, fh), 2.2, 2.2)
            painter.restore()
        painter.save()
        painter.translate(14, 27)
        painter.rotate(-42)
        painter.drawRoundedRect(QRectF(-2.3, -9, 4.6, 10), 2.3, 2.3)
        painter.restore()
        painter.setPen(QPen(gold, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawArc(QRectF(7, 8, 12, 12), 115 * 16, 65 * 16)
        painter.drawArc(QRectF(27, 8, 11, 11), 5 * 16, 65 * 16)

    elif item_id == "mood":
        painter.setPen(QPen(ink, 1.4))
        painter.setBrush(amber)
        painter.drawEllipse(QPointF(22, 22), 13.5, 13.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(coral)
        painter.drawEllipse(QPointF(14.5, 24), 2.8, 1.8)
        painter.drawEllipse(QPointF(29.5, 24), 2.8, 1.8)
        painter.setPen(QPen(ink, 2.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawArc(QRectF(14, 17, 5.5, 5), 10 * 16, 160 * 16)
        painter.drawArc(QRectF(24.5, 17, 5.5, 5), 10 * 16, 160 * 16)
        painter.drawArc(QRectF(16.5, 22, 11, 7.5), 200 * 16, 140 * 16)

    elif item_id == "music":
        painter.setPen(QPen(violet, 2.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(16, 29), QPointF(16, 12))
        painter.drawLine(QPointF(30, 26), QPointF(30, 10))
        painter.setPen(QPen(amber, 3.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(16, 12), QPointF(30, 10))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(violet)
        painter.drawEllipse(QPointF(13.5, 30), 4.2, 3.4)
        painter.drawEllipse(QPointF(27.5, 27), 4.2, 3.4)
        painter.setBrush(mint)
        painter.drawRoundedRect(QRectF(34, 19, 3, 14), 1.5, 1.5)
        painter.drawRoundedRect(QRectF(7, 23, 3, 10), 1.5, 1.5)

    elif item_id == "timer":
        painter.setPen(QPen(gold, 2.6))
        painter.setBrush(QColor("#2A221A"))
        painter.drawEllipse(QPointF(22, 24), 12.5, 12.5)
        painter.setPen(QPen(amber, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(18, 8.5), QPointF(26, 8.5))
        painter.drawLine(QPointF(22, 9), QPointF(22, 11.5))
        painter.drawLine(QPointF(32, 13), QPointF(34.5, 10.5))
        painter.setPen(QPen(cream, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(22, 24), QPointF(22, 16.5))
        painter.drawLine(QPointF(22, 24), QPointF(28, 26.5))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(amber)
        painter.drawEllipse(QPointF(22, 24), 2.2, 2.2)

    elif item_id == "notes":
        painter.setPen(QPen(ink, 1.3))
        painter.setBrush(cream)
        painter.drawRoundedRect(QRectF(10, 8, 20, 27), 3.5, 3.5)
        painter.setPen(QPen(QColor("#B69C76"), 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for ly in (15, 21, 27):
            painter.drawLine(QPointF(14, ly), QPointF(25, ly))
        painter.save()
        painter.translate(30, 25)
        painter.rotate(35)
        painter.setPen(QPen(ink, 1.1))
        painter.setBrush(gold)
        painter.drawRoundedRect(QRectF(-2.6, -11, 5.2, 17), 1.5, 1.5)
        painter.setBrush(coral)
        painter.drawRoundedRect(QRectF(-2.6, -13.5, 5.2, 3.2), 1.2, 1.2)
        painter.restore()

    elif item_id == "size":
        painter.setPen(QPen(QColor("#8E7A60"), 1.8, Qt.PenStyle.DashLine))
        painter.setBrush(QColor("#241E19"))
        painter.drawRoundedRect(QRectF(9, 9, 26, 26), 4, 4)
        painter.setPen(QPen(amber, 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawLine(QPointF(14, 30), QPointF(30, 14))
        painter.drawPolyline(QPolygonF([QPointF(23, 14), QPointF(30, 14), QPointF(30, 21)]))
        painter.drawPolyline(QPolygonF([QPointF(14, 23), QPointF(14, 30), QPointF(21, 30)]))

    elif item_id == "behavior":
        painter.setPen(QPen(gold, 1.5))
        painter.setBrush(QColor("#3E2F1B"))
        painter.drawRoundedRect(QRectF(9, 12, 26, 9), 4.5, 4.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(amber)
        painter.drawEllipse(QPointF(29.5, 16.5), 3.3, 3.3)
        painter.setPen(QPen(QColor("#6E522B"), 1.5))
        painter.setBrush(QColor("#25201B"))
        painter.drawRoundedRect(QRectF(9, 24, 26, 9), 4.5, 4.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(mint)
        painter.drawEllipse(QPointF(14.5, 28.5), 3.3, 3.3)

    elif item_id == "reset_pos":
        painter.setPen(QPen(cream, 1.8))
        painter.setBrush(QColor("#25201B"))
        painter.drawRoundedRect(QRectF(8, 10, 28, 22), 3.5, 3.5)
        painter.setPen(QPen(amber, 2.3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawLine(QPointF(14, 16), QPointF(27, 25))
        painter.drawPolyline(QPolygonF([QPointF(22, 26), QPointF(28, 25.5), QPointF(27, 20)]))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(coral)
        painter.drawEllipse(QPointF(31, 27), 3.0, 3.0)

    elif item_id == "hide_to_tray":
        painter.setPen(QPen(gold, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolyline(QPolygonF([
            QPointF(10, 25), QPointF(10, 34), QPointF(34, 34), QPointF(34, 25),
        ]))
        painter.setPen(QPen(sky, 2.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawLine(QPointF(22, 9), QPointF(22, 26))
        painter.drawPolyline(QPolygonF([QPointF(15.5, 20.5), QPointF(22, 27), QPointF(28.5, 20.5)]))

    painter.end()
    return pm


class _MenuTileCard(QFrame):
    """Square selectable tile card with custom function picture and label."""

    toggled = Signal(str, bool)

    def __init__(self, item_id: str, label: str, description: str, selected: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.item_id = item_id
        self._selected = selected
        self.setFixedSize(116, 108)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(f"{label}\n{description}")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 10, 8, 8)
        layout.setSpacing(6)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._icon_box = QLabel(self)
        self._icon_box.setFixedSize(48, 48)
        self._icon_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._icon_box.setPixmap(render_menu_item_pixmap(item_id, 40))
        layout.addWidget(self._icon_box, 0, Qt.AlignmentFlag.AlignHCenter)

        self._title_lbl = QLabel(label, self)
        self._title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title_lbl.setWordWrap(True)
        self._title_lbl.setFixedHeight(32)
        layout.addWidget(self._title_lbl)

        self._badge = QLabel(self)
        self._badge.setFixedSize(18, 18)
        self._badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._badge.move(self.width() - 24, 6)
        self._badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._apply_style()

    def is_selected(self) -> bool:
        return self._selected

    def set_selected(self, selected: bool, emit: bool = False) -> None:
        if self._selected == bool(selected):
            return
        self._selected = bool(selected)
        self._apply_style()
        if emit:
            self.toggled.emit(self.item_id, self._selected)

    def _apply_style(self) -> None:
        if self._selected:
            self.setStyleSheet(
                "_MenuTileCard { background-color: #312518; border: 2px solid #F3A833; border-radius: 12px; }"
                "_MenuTileCard:hover { background-color: #3A2C1C; border-color: #FFD17A; }"
            )
            self._icon_box.setStyleSheet(
                "background-color: #1F1914; border: 1px solid #8A642E; border-radius: 12px;"
            )
            self._title_lbl.setStyleSheet(
                "font-size: 11px; font-weight: 700; color: #FFD17A; background: transparent;"
            )
            self._badge.setText("✓")
            self._badge.setStyleSheet(
                "background-color: #F3A833; color: #1A1511; border-radius: 9px; "
                "font-size: 11px; font-weight: 800;"
            )
        else:
            self.setStyleSheet(
                "_MenuTileCard { background-color: #251F1B; border: 1.5px solid #4A3924; border-radius: 12px; }"
                "_MenuTileCard:hover { background-color: #2D251F; border-color: #9E7437; }"
            )
            self._icon_box.setStyleSheet(
                "background-color: #1B1714; border: 1px solid #3C2F20; border-radius: 12px;"
            )
            self._title_lbl.setStyleSheet(
                "font-size: 11px; font-weight: 600; color: #E8DCCB; background: transparent;"
            )
            self._badge.setText("")
            self._badge.setStyleSheet(
                "background-color: #1A1613; border: 1.5px solid #594326; border-radius: 9px;"
            )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.set_selected(not self._selected, emit=True)
            event.accept()
            return
        super().mousePressEvent(event)


class MenuCustomizeDialog(QDialog):
    """Square-tile grid dialog to add or remove items from Roxy's context/tray menu."""

    items_changed = Signal(list)
    GRID_COLS = 4

    def __init__(self, selected_ids: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Настройка меню · Neo Patisserie")
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        self.setStyleSheet(
            THEME_QSS
            + """
            QScrollArea {
                background-color: #1D1814;
                border: 1px solid #594326;
                border-radius: 10px;
            }
            QWidget#MenuCustomizeBody {
                background-color: #1D1814;
            }
            QScrollBar:vertical {
                background: #1B1714;
                width: 10px;
                margin: 4px 2px 4px 2px;
                border-radius: 5px;
            }
            QScrollBar::handle:vertical {
                background: #6E522B;
                min-height: 28px;
                border-radius: 4px;
            }
            QScrollBar::handle:vertical:hover {
                background: #E89A25;
            }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
                height: 0px;
            }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
                background: none;
            }
            """
        )
        self.resize(548, 600)

        self._updating = False
        self._tiles: dict[str, _MenuTileCard] = {}
        active_set = set(normalize_menu_items(selected_ids))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        title = QLabel("Настройка функций меню")
        title.setStyleSheet("font-size: 15px; font-weight: 700; color: #FFD17A;")
        layout.addWidget(title)

        subtitle = QLabel("Нажимай на плитки, чтобы убирать или возвращать пункты в меню по ПКМ и в трее.")
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet("font-size: 12px; color: #D9CCB8;")
        layout.addWidget(subtitle)

        self.count_label = QLabel()
        self.count_label.setStyleSheet("font-size: 12px; font-weight: 600; color: #F3A833;")
        layout.addWidget(self.count_label)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        body = QWidget()
        body.setObjectName("MenuCustomizeBody")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(12, 10, 12, 12)
        body_layout.setSpacing(8)

        categorized: dict[str, list] = {}
        for item in MENU_CUSTOM_ITEMS:
            categorized.setdefault(item.category, []).append(item)

        for cat_idx, (category, items) in enumerate(categorized.items()):
            if cat_idx > 0:
                body_layout.addSpacing(4)
            cat_lbl = QLabel(category)
            cat_lbl.setStyleSheet(
                "font-size: 11px; font-weight: 700; color: #E89A25; text-transform: uppercase; padding-left: 2px;"
            )
            body_layout.addWidget(cat_lbl)

            grid_host = QWidget(body)
            grid = QGridLayout(grid_host)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setSpacing(9)
            grid.setAlignment(Qt.AlignmentFlag.AlignLeft)

            for idx, item in enumerate(items):
                tile = _MenuTileCard(
                    item.id,
                    item.label,
                    item.description,
                    item.id in active_set,
                    parent=grid_host,
                )
                tile.toggled.connect(self._on_tile_toggled)
                row, col = divmod(idx, self.GRID_COLS)
                grid.addWidget(tile, row, col)
                self._tiles[item.id] = tile

            body_layout.addWidget(grid_host)

        body_layout.addStretch()
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)

        btns = QHBoxLayout()
        btns.setSpacing(8)

        self.btn_reset = QPushButton("По умолчанию")
        self.btn_reset.clicked.connect(self._reset_defaults)
        btns.addWidget(self.btn_reset)

        self.btn_clear = QPushButton("Убрать все")
        self.btn_clear.clicked.connect(self._clear_all)
        btns.addWidget(self.btn_clear)

        btns.addStretch()

        self.btn_done = QPushButton("Готово")
        self.btn_done.setObjectName("PrimaryBtn")
        self.btn_done.setDefault(True)
        self.btn_done.clicked.connect(self.accept)
        btns.addWidget(self.btn_done)

        layout.addLayout(btns)
        self._refresh_counter()

    def selected_ids(self) -> list[str]:
        return [item.id for item in MENU_CUSTOM_ITEMS if self._tiles[item.id].is_selected()]

    def set_item_selected(self, item_id: str, selected: bool) -> None:
        if item_id in self._tiles:
            self._tiles[item_id].set_selected(selected, emit=True)

    def _on_tile_toggled(self, _item_id: str, _selected: bool) -> None:
        if self._updating:
            return
        self._emit_current()

    def _reset_defaults(self) -> None:
        default_set = set(DEFAULT_MENU_ITEM_IDS)
        self._updating = True
        try:
            for item_id, tile in self._tiles.items():
                tile.set_selected(item_id in default_set, emit=False)
        finally:
            self._updating = False
        self._emit_current()

    def _clear_all(self) -> None:
        self._updating = True
        try:
            for tile in self._tiles.values():
                tile.set_selected(False, emit=False)
        finally:
            self._updating = False
        self._emit_current()

    def _emit_current(self) -> None:
        self._refresh_counter()
        self.items_changed.emit(self.selected_ids())

    def _refresh_counter(self) -> None:
        count = len(self.selected_ids())
        total = len(MENU_CUSTOM_ITEMS)
        if count == 0:
            note = "в меню останутся только «Настроить меню...» и «Выход»"
        elif count <= 5:
            note = "лёгкое компактное меню"
        else:
            note = "можно убрать лишние пункты"
        self.count_label.setText(f"Показано в меню: {count} из {total} ({note})")
