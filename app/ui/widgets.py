"""Reusable dashboard building blocks."""
from __future__ import annotations

from collections import deque
from typing import Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSizePolicy,
                               QVBoxLayout, QWidget)

from . import theme


def repolish(w: QWidget) -> None:
    w.style().unpolish(w)
    w.style().polish(w)
    w.update()


def button(text: str, kind: str = "secondary", handler: Callable | None = None, tip: str = "") -> QPushButton:
    b = QPushButton(text)
    b.setProperty("kind", kind)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if tip:
        b.setToolTip(tip)
    if handler:
        b.clicked.connect(lambda _checked=False: handler())
    return b


def label(text: str = "", name: str = "", wrap: bool = False) -> QLabel:
    lb = QLabel(text)
    if name:
        lb.setObjectName(name)
    lb.setWordWrap(wrap)
    return lb


def confirm(parent: QWidget | None, title: str, text: str, danger: bool = True, yes: str = "Continue") -> bool:
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning if danger else QMessageBox.Icon.Question)
    box.setWindowTitle(title)
    box.setText(text)
    yes_btn = box.addButton(yes, QMessageBox.ButtonRole.AcceptRole)
    no_btn = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(no_btn)
    box.exec()
    return box.clickedButton() is yes_btn


def info(parent: QWidget | None, title: str, text: str) -> None:
    QMessageBox.information(parent, title, text)


def warn(parent: QWidget | None, title: str, text: str) -> None:
    QMessageBox.warning(parent, title, text)


class PageHeader(QWidget):
    def __init__(self, title: str, subtitle: str = "") -> None:
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        lay.addWidget(label(title, "Title"))
        if subtitle:
            lay.addWidget(label(subtitle, "Subtitle"))
        self.row = QHBoxLayout()  # optional right-aligned actions can be added by pages


class Card(QFrame):
    def __init__(self, title: str = "", margins: int = 16) -> None:
        super().__init__()
        self.setObjectName("Card")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(margins, margins - 2, margins, margins)
        self.body.setSpacing(8)
        if title:
            self.body.addWidget(label(title, "SectionTitle"))


class StatCard(Card):
    def __init__(self, title: str, value: str = "-", sub: str = "") -> None:
        super().__init__()
        self.body.addWidget(label(title.upper(), "CardTitle"))
        self.value = label(value, "CardValue", wrap=True)
        self.sub = label(sub, "Muted", wrap=True)
        self.body.addWidget(self.value)
        self.body.addWidget(self.sub)
        self.body.addStretch()

    def set(self, value: str, sub: str = "") -> None:
        self.value.setText(value)
        self.sub.setText(sub)


class Badge(QLabel):
    def __init__(self, text: str = "", kind: str = "idle") -> None:
        super().__init__(text)
        self.setObjectName("Badge")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.set(text, kind)

    def set(self, text: str, kind: str) -> None:
        self.setText(text)
        self.setProperty("kind", kind)
        repolish(self)


STATE_KIND = {"connected": "ok", "connecting": "warn", "disconnected": "idle"}


def level_color(pct: float) -> QColor:
    return theme.color("ok") if pct < 60 else theme.color("warn") if pct < 85 else theme.color("bad")


class StatusDot(QWidget):
    def __init__(self, state: str = "disconnected") -> None:
        super().__init__()
        self.state = state
        self.setFixedSize(14, 14)

    def set_state(self, state: str) -> None:
        self.state = state
        self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = {"connected": theme.color("ok"), "connecting": theme.color("warn")}.get(self.state, theme.color("muted"))
        p.setPen(Qt.PenStyle.NoPen)
        glow = QColor(c)
        glow.setAlpha(60)
        p.setBrush(glow)
        p.drawEllipse(0, 0, 14, 14)
        p.setBrush(c)
        p.drawEllipse(3, 3, 8, 8)


class Gauge(QWidget):
    """Ring gauge showing a percentage."""

    def __init__(self, title: str) -> None:
        super().__init__()
        self.title, self.value, self.detail = title, 0.0, ""
        self.setMinimumSize(150, 170)

    def set(self, value: float, detail: str = "") -> None:
        self.value, self.detail = max(0.0, min(100.0, value)), detail
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(170, 190)

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        d = min(w - 20, h - 62)
        rect = QRectF((w - d) / 2, 8, d, d)
        pen = QPen(theme.color("border"), 11)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawArc(rect, 0, 360 * 16)
        pen.setColor(level_color(self.value))
        p.setPen(pen)
        p.drawArc(rect, 90 * 16, int(-self.value * 3.6 * 16))
        p.setPen(theme.color("text"))
        f = QFont(self.font())
        f.setPointSize(17)
        f.setBold(True)
        p.setFont(f)
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, f"{self.value:.0f}%")
        f.setPointSize(10)
        f.setBold(True)
        p.setFont(f)
        p.setPen(theme.color("text"))
        p.drawText(QRectF(0, d + 14, w, 18), Qt.AlignmentFlag.AlignCenter, self.title)
        f.setBold(False)
        f.setPointSize(9)
        p.setFont(f)
        p.setPen(theme.color("muted"))
        p.drawText(QRectF(0, d + 32, w, 18), Qt.AlignmentFlag.AlignCenter, self.detail)


class LineChart(QWidget):
    """Rolling multi-series 0-100 % chart."""

    def __init__(self, series: dict[str, str], points: int = 60) -> None:
        super().__init__()
        self.colors = series
        self.data = {k: deque(maxlen=points) for k in series}
        self.points = points
        self.setMinimumHeight(190)

    def push(self, **values: float) -> None:
        for k, v in values.items():
            self.data[k].append(max(0.0, min(100.0, v)))
        self.update()

    def clear(self) -> None:
        for d in self.data.values():
            d.clear()
        self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        left, top, right, bottom = 36, 10, 10, 26
        w, h = self.width() - left - right, self.height() - top - bottom
        if w <= 0 or h <= 0:
            return
        p.setFont(QFont(self.font().family(), 8))
        for pct in (0, 25, 50, 75, 100):
            y = top + h - h * pct / 100
            p.setPen(QPen(theme.color("border"), 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(left, y), QPointF(left + w, y))
            p.setPen(theme.color("muted"))
            p.drawText(QRectF(0, y - 8, left - 6, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, f"{pct}%")
        step = w / max(self.points - 1, 1)
        lx = left
        for name, hexcolor in self.colors.items():
            pts = list(self.data[name])
            if not pts:
                continue
            c = QColor(hexcolor)
            start = left + w - step * (len(pts) - 1)
            path = QPainterPath()
            for i, v in enumerate(pts):
                pt = QPointF(start + i * step, top + h - h * v / 100)
                path.moveTo(pt) if i == 0 else path.lineTo(pt)
            fill = QPainterPath(path)
            fill.lineTo(QPointF(start + (len(pts) - 1) * step, top + h))
            fill.lineTo(QPointF(start, top + h))
            fill.closeSubpath()
            fc = QColor(c)
            fc.setAlpha(35)
            p.fillPath(fill, fc)
            p.setPen(QPen(c, 2))
            p.drawPath(path)
        for name, hexcolor in self.colors.items():  # legend
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(hexcolor))
            p.drawEllipse(QPointF(lx + 4, self.height() - 11), 4, 4)
            p.setPen(theme.color("muted"))
            p.drawText(QPointF(lx + 14, self.height() - 7), name)
            lx += 90
