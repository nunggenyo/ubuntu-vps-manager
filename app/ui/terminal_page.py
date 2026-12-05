"""Terminal interaktif (PTY sebenar) di atas sambungan SSH sedia ada.

Mengapa halaman ini wujud: "Execution Logs → Custom command" menjalankan arahan melalui
``exec_command`` tanpa PTY dan menutup stdin serta-merta, jadi sebarang arahan yang bertanya
sesuatu (``ssh-keygen``, ``sudo``, ``passwd``, ``apt install`` tanpa ``-y``) atau memerlukan skrin
penuh (``nano``, ``htop``) terus gagal. Di sini setiap tab membuka ``invoke_shell`` dengan PTY,
bait output disuap ke emulator ``pyte`` dan dilukis semula; papan kekunci dihantar kembali ke pelayan.

Keselamatan: output terminal TIDAK disimpan ke pangkalan data log dan kata laluan yang disimpan
tidak pernah ditaip secara automatik. Apa yang anda taip (termasuk kata laluan sudo) pergi terus ke pelayan.

Kebergantungan: ``pip install pyte`` (Python tulen). Jika tiada, halaman ini memaparkan arahan
pemasangan dan aplikasi lain berjalan seperti biasa.
"""
from __future__ import annotations

import threading
import traceback
from collections import deque

try:
    import pyte
except ImportError:  # app tetap boleh dibuka tanpa pyte
    pyte = None  # type: ignore[assignment]

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QGuiApplication, QKeyEvent, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QMenu, QTabWidget, QVBoxLayout, QWidget

from ..context import AppContext
from ..workers import error_text, post, run_async
from .common import require_session
from .widgets import PageHeader, button, confirm, label

# --------------------------------------------------------------------------- #
# Warna ANSI (16 warna asas) – 0-7 biasa, 8-15 terang
# --------------------------------------------------------------------------- #
_ANSI = {
    "dark": ["#2b3245", "#ef5350", "#2ecc71", "#f5a623", "#4c8dff", "#c678dd", "#2bc3d4", "#d5dae6",
             "#5c6784", "#ff7a77", "#5fe08f", "#ffc255", "#7aa8ff", "#dd9cf0", "#5fdbe9", "#ffffff"],
    "light": ["#1a2133", "#c62828", "#1b8a4b", "#b37400", "#1f55d6", "#8e44ad", "#00838f", "#7d869b",
              "#68728a", "#e53935", "#2ea05f", "#d9890b", "#3f7bff", "#a85cc2", "#0097a7", "#4a5368"],
}
_NAMES = {"black": 0, "red": 1, "green": 2, "brown": 3, "yellow": 3, "blue": 4, "magenta": 5, "cyan": 6, "white": 7}
_COLOR_INDEX = {**_NAMES, **{"bright" + k: v + 8 for k, v in _NAMES.items()}}

_SCROLLBACK = 3000
_MARGIN_X, _MARGIN_Y = 8, 6


# --------------------------------------------------------------------------- #
# Skrin pyte dengan scrollback, skrin alternatif (vim/nano/less/htop) dan balasan ke pelayan
# --------------------------------------------------------------------------- #
if pyte is not None:

    class _Screen(pyte.Screen):
        """``pyte.Screen`` + perkara yang diperlukan oleh terminal sebenar."""

        def __init__(self, cols: int, rows: int) -> None:
            # atribut mesti wujud sebelum super().__init__() kerana ia memanggil reset()
            self.scrollback: deque = deque(maxlen=_SCROLLBACK)
            self.pushed = 0            # bilangan baris yang pernah masuk scrollback
            self.alt = False           # sedang dalam skrin alternatif?
            self._saved = None
            self.app_cursor = False    # DECCKM (anak panah mod aplikasi)
            self.bracketed = False     # bracketed paste (mod 2004)
            self.reply = None          # callable(str): hantar balasan (cth. kedudukan kursor) ke pelayan
            super().__init__(cols, rows)

        # -- scrollback: simpan baris yang tertolak keluar dari atas skrin ------------------
        def index(self) -> None:
            if not self.alt:
                m = self.margins
                top, bottom = (m.top, m.bottom) if m else (0, self.lines - 1)
                if self.cursor.y == bottom and top == 0:
                    row = self.buffer[0]
                    self.scrollback.append([row[x] for x in range(self.columns)])
                    self.pushed += 1
            super().index()

        # -- mod peribadi: 1 (anak panah), 2004 (bracketed paste), 47/1047/1049 (skrin alt) ---
        def set_mode(self, *modes, **kwargs) -> None:
            if kwargs.get("private"):
                for m in modes:
                    if m == 1:
                        self.app_cursor = True
                    elif m == 2004:
                        self.bracketed = True
                    elif m in (47, 1047, 1049):
                        self._enter_alt()
            super().set_mode(*modes, **kwargs)

        def reset_mode(self, *modes, **kwargs) -> None:
            if kwargs.get("private"):
                for m in modes:
                    if m == 1:
                        self.app_cursor = False
                    elif m == 2004:
                        self.bracketed = False
                    elif m in (47, 1047, 1049):
                        self._leave_alt()
            super().reset_mode(*modes, **kwargs)

        def _enter_alt(self) -> None:
            if self.alt:
                return
            self.alt = True
            self._saved = ({y: dict(row) for y, row in self.buffer.items()}, self.cursor.x, self.cursor.y)
            self.erase_in_display(2)
            self.set_margins()
            self.cursor_position()

        def _leave_alt(self) -> None:
            if not self.alt:
                return
            self.alt = False
            data, x, y = self._saved
            self._saved = None
            self.buffer.clear()
            for yy, row in data.items():
                for xx, ch in row.items():
                    self.buffer[yy][xx] = ch
            self.cursor.x, self.cursor.y = x, y
            self.dirty.update(range(self.lines))

        # -- pertanyaan daripada program (DSR/DA) mesti dijawab, kalau tidak ia tergantung ---
        def write_process_input(self, data: str) -> None:
            if self.reply:
                self.reply(data)


# --------------------------------------------------------------------------- #
# Pemetaan kekunci → jujukan escape
# --------------------------------------------------------------------------- #
K = Qt.Key
_ARROWS = {K.Key_Up: "A", K.Key_Down: "B", K.Key_Right: "C", K.Key_Left: "D", K.Key_Home: "H", K.Key_End: "F"}
_TILDE = {K.Key_Insert: 2, K.Key_Delete: 3, K.Key_PageUp: 5, K.Key_PageDown: 6}
_F_SS3 = {K.Key_F1: "P", K.Key_F2: "Q", K.Key_F3: "R", K.Key_F4: "S"}
_F_NUM = {K.Key_F5: 15, K.Key_F6: 17, K.Key_F7: 18, K.Key_F8: 19, K.Key_F9: 20, K.Key_F10: 21,
          K.Key_F11: 23, K.Key_F12: 24}
_CTRL_SYMBOLS = {K.Key_Space: 0, K.Key_At: 0, K.Key_BracketLeft: 27, K.Key_Backslash: 28,
                 K.Key_BracketRight: 29, K.Key_AsciiCircum: 30, K.Key_Underscore: 31, K.Key_Slash: 31}


class TerminalWidget(QWidget):
    """Satu sesi terminal: lukis skrin pyte, terima papan kekunci, urus saluran SSH."""

    finished = Signal()            # saluran ditutup (pelayan keluar / sambungan putus)
    font_size_changed = Signal(int)

    def __init__(self, font_size: int = 11) -> None:
        super().__init__()
        self._alive = True
        self._connecting = True
        self._chan = None
        self._pending: list[str] = []
        self._screen = _Screen(100, 30)
        self._screen.reply = self._send_text
        self._stream = pyte.ByteStream(self._screen)
        self._offset = 0                          # berapa baris skrol ke atas daripada bawah
        self._sel: tuple[tuple[int, int], tuple[int, int]] | None = None
        self._anchor: tuple[int, int] | None = None
        self._font_size = max(7, min(32, font_size))
        self._repaint = QTimer(self)
        self._repaint.setSingleShot(True)
        self._repaint.timeout.connect(self.update)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.IBeamCursor)
        self.setMinimumSize(240, 140)
        self._apply_font()

    # ------------------------------------------------------------------ font --
    def _apply_font(self) -> None:
        f = QFont()
        f.setFamilies(["Cascadia Mono", "Consolas", "Ubuntu Mono", "DejaVu Sans Mono", "Menlo", "Courier New"])
        f.setStyleHint(QFont.StyleHint.Monospace)
        f.setFixedPitch(True)
        f.setPointSize(self._font_size)
        self._font = f
        self._bold = QFont(f)
        self._bold.setBold(True)
        fm = QFontMetrics(f)
        self._cw = max(1, fm.horizontalAdvance("M"))
        self._ch = max(1, fm.height())
        self._asc = fm.ascent()
        self._fit()

    def _zoom(self, delta: int) -> None:
        size = max(7, min(32, self._font_size + delta)) if delta else 11
        if size != self._font_size:
            self._font_size = size
            self._apply_font()
            self.font_size_changed.emit(size)

    # ------------------------------------------------------------------ grid --
    def grid(self) -> tuple[int, int]:
        cols = max(20, (self.width() - 2 * _MARGIN_X) // self._cw)
        rows = max(5, (self.height() - 2 * _MARGIN_Y) // self._ch)
        return cols, rows

    def _fit(self) -> None:
        cols, rows = self.grid()
        if (cols, rows) != (self._screen.columns, self._screen.lines):
            self._screen.resize(rows, cols)
            self._offset = min(self._offset, len(self._screen.scrollback))
            self._sel = None
            if self._chan is not None:
                try:
                    self._chan.resize_pty(width=cols, height=rows)
                except Exception:
                    pass
        self.update()

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._fit()

    # --------------------------------------------------------------- saluran --
    def attach(self, chan) -> None:
        """Dipanggil (thread GUI) selepas ``open_shell`` berjaya."""
        if not self._alive:
            try:
                chan.close()
            except Exception:
                pass
            return
        self._chan = chan
        self._connecting = False
        cols, rows = self.grid()
        try:
            chan.resize_pty(width=cols, height=rows)  # saiz mungkin berubah semasa menyambung
        except Exception:
            pass
        threading.Thread(target=self._read_loop, args=(chan,), daemon=True).start()
        pending, self._pending = self._pending, []
        for text in pending:
            self.send_text(text)

    def show_error(self, message: str) -> None:
        if not self._alive:  # tab ditutup semasa masih menyambung
            return
        self._connecting = False
        self._feed(("\r\n\x1b[31mGagal membuka terminal: " + message + "\x1b[0m\r\n").encode())
        self.finished.emit()

    def _read_loop(self, chan) -> None:
        try:
            while True:
                data = chan.recv(65536)
                if not data:
                    break
                post(lambda d=data: self._feed(d))
        except Exception:
            pass
        post(lambda: self._on_closed(chan))

    def _on_closed(self, chan) -> None:
        try:
            if not self._alive or chan is not self._chan:
                return
            self._chan = None
            self._feed("\r\n\x1b[33m[Sesi ditutup]\x1b[0m\r\n".encode())
            self.finished.emit()
        except RuntimeError:  # objek Qt sudah dipadam
            pass

    def shutdown(self) -> None:
        self._alive = False
        chan, self._chan = self._chan, None
        if chan is not None:
            try:
                chan.close()
            except Exception:
                pass

    def usable(self) -> bool:
        return self._alive and (self._chan is not None or self._connecting)

    # ------------------------------------------------------------------ I/O --
    def _feed(self, data: bytes) -> None:
        if not self._alive:
            return
        try:
            before = self._screen.pushed
            try:
                self._stream.feed(data)
            except Exception:  # urutan escape pelik: jana semula parser (generator yang mati tidak pulih)
                traceback.print_exc()
                self._stream = pyte.ByteStream(self._screen)
            added = self._screen.pushed - before
            if self._offset and added:
                self._offset = min(self._offset + added, len(self._screen.scrollback))
            self._screen.dirty.clear()
            if not self._repaint.isActive():
                self._repaint.start(15)
        except RuntimeError:
            pass

    def _send(self, data: bytes) -> None:
        chan = self._chan
        if chan is None or not data:
            return
        try:
            chan.sendall(data)
        except Exception:
            pass

    def _send_text(self, text: str) -> None:
        self._send(text.encode("utf-8"))

    def send_text(self, text: str) -> None:
        self._offset = 0
        self._send_text(text)

    def queue_text(self, text: str) -> None:
        """Hantar teks; jika shell belum sedia, simpan dan hantar sebaik ia bersambung."""
        if self._chan is not None:
            self.send_text(text)
        else:
            self._pending.append(text)

    # ------------------------------------------------------------- papan kekunci --
    def focusNextPrevChild(self, nxt: bool) -> bool:  # noqa: N802  Tab mesti sampai ke shell
        return False

    def event(self, e) -> bool:
        if e.type() == QEvent.Type.ShortcutOverride:
            e.accept()
            return True
        return super().event(e)

    def keyPressEvent(self, e: QKeyEvent) -> None:  # noqa: N802
        key, mods = e.key(), e.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        if ctrl and shift and key == K.Key_C or ctrl and key == K.Key_Insert:
            self.copy()
            return
        if ctrl and shift and key == K.Key_V or shift and key == K.Key_Insert:
            self.paste()
            return
        if ctrl and key in (K.Key_Plus, K.Key_Equal):
            self._zoom(1)
            return
        if ctrl and key == K.Key_Minus:
            self._zoom(-1)
            return
        if ctrl and key == K.Key_0:
            self._zoom(0)
            return
        if shift and key in (K.Key_PageUp, K.Key_PageDown):
            page = max(1, self._screen.lines - 1)
            self._scroll(page if key == K.Key_PageUp else -page)
            return
        data = self._encode_key(e)
        if data is None:
            super().keyPressEvent(e)
            return
        self._offset = 0
        self._send(data)

    def _encode_key(self, e: QKeyEvent) -> bytes | None:
        key, mods = e.key(), e.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        m = 1 + (1 if shift else 0) + (2 if alt else 0) + (4 if ctrl else 0)  # kod pengubah xterm
        esc = b"\x1b" if alt else b""
        if key in _ARROWS:
            f = _ARROWS[key]
            if m > 1:
                return f"\x1b[1;{m}{f}".encode()
            return (("\x1bO" if self._screen.app_cursor else "\x1b[") + f).encode()
        if key in _TILDE:
            n = _TILDE[key]
            return (f"\x1b[{n};{m}~" if m > 1 else f"\x1b[{n}~").encode()
        if key in _F_SS3:
            f = _F_SS3[key]
            return (f"\x1b[1;{m}{f}" if m > 1 else f"\x1bO{f}").encode()
        if key in _F_NUM:
            n = _F_NUM[key]
            return (f"\x1b[{n};{m}~" if m > 1 else f"\x1b[{n}~").encode()
        if key == K.Key_Backtab:
            return b"\x1b[Z"
        if key in (K.Key_Return, K.Key_Enter):
            return esc + b"\r"
        if key == K.Key_Backspace:
            return esc + b"\x7f"
        if key == K.Key_Tab:
            return esc + b"\t"
        if key == K.Key_Escape:
            return b"\x1b"
        if ctrl:
            if int(K.Key_A) <= int(key) <= int(K.Key_Z):
                return esc + bytes([int(key) - 0x40])
            if key in _CTRL_SYMBOLS:
                return esc + bytes([_CTRL_SYMBOLS[key]])
        text = e.text()
        if text and (ord(text[0]) >= 32) and ord(text[0]) != 127:
            return esc + text.encode("utf-8")
        return None

    # --------------------------------------------------------------- skrol / zum --
    def _scroll(self, lines: int) -> None:
        self._offset = max(0, min(len(self._screen.scrollback), self._offset + lines))
        self.update()

    def wheelEvent(self, e) -> None:  # noqa: N802
        dy = e.angleDelta().y()
        if not dy:
            return
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._zoom(1 if dy > 0 else -1)
            return
        steps = max(1, abs(dy) // 40)
        if self._screen.alt:  # less/vim/man: roda tetikus = anak panah
            arrow = ("\x1bO" if self._screen.app_cursor else "\x1b[") + ("A" if dy > 0 else "B")
            self._send_text(arrow * steps)
        else:
            self._scroll(steps if dy > 0 else -steps)

    # ------------------------------------------------------- pilihan / salin / tampal --
    def _line(self, abs_row: int) -> list:
        sb = self._screen.scrollback
        if abs_row < len(sb):
            return list(sb[abs_row])
        y = abs_row - len(sb)
        if 0 <= y < self._screen.lines:
            buf = self._screen.buffer[y]
            return [buf[x] for x in range(self._screen.columns)]
        return []

    def _cell_at(self, pos: QPoint) -> tuple[int, int]:
        col = max(0, min(self._screen.columns - 1, (pos.x() - _MARGIN_X) // self._cw))
        row = max(0, min(self._screen.lines - 1, (pos.y() - _MARGIN_Y) // self._ch))
        return len(self._screen.scrollback) - self._offset + row, col

    def mousePressEvent(self, e) -> None:  # noqa: N802
        self.setFocus()
        if e.button() == Qt.MouseButton.LeftButton:
            self._anchor = self._cell_at(e.position().toPoint())
            self._sel = None
            self.update()

    def mouseMoveEvent(self, e) -> None:  # noqa: N802
        if self._anchor is not None and e.buttons() & Qt.MouseButton.LeftButton:
            cell = self._cell_at(e.position().toPoint())
            self._sel = (self._anchor, cell) if cell != self._anchor else None
            self.update()

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        self._anchor = None

    def selected_text(self) -> str:
        if not self._sel:
            return ""
        (r1, c1), (r2, c2) = sorted(self._sel)
        out: list[str] = []
        for r in range(r1, r2 + 1):
            row = self._line(r)
            if not row:
                out.append("\n")
                continue
            a = c1 if r == r1 else 0
            b = c2 if r == r2 else len(row) - 1
            raw = "".join(ch.data for ch in row[a:b + 1])
            # baris penuh yang berakhir bukan-kosong ialah baris yang dibalut: sambung tanpa baris baharu
            wrapped = r != r2 and b == len(row) - 1 and row[-1].data.strip() != ""
            out.append(raw if wrapped else raw.rstrip() + "\n")
        return "".join(out).rstrip("\n")

    def copy(self) -> None:
        text = self.selected_text()
        if text:
            QGuiApplication.clipboard().setText(text)

    def paste(self) -> None:
        text = QGuiApplication.clipboard().text()
        if not text:
            return
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if "\n" in text.rstrip("\n") and not self._screen.bracketed:
            if not confirm(self, "Tampal berbilang baris",
                           "Teks yang ditampal mengandungi beberapa baris dan setiap baris akan terus "
                           "dijalankan oleh shell.\n\nTeruskan?", danger=False, yes="Tampal"):
                return
        text = text.replace("\n", "\r")
        if self._screen.bracketed:
            text = "\x1b[200~" + text + "\x1b[201~"
        self.send_text(text)

    def contextMenuEvent(self, e) -> None:  # noqa: N802
        menu = QMenu(self)
        a_copy = menu.addAction("Salin  (Ctrl+Shift+C)")
        a_copy.setEnabled(bool(self._sel))
        a_paste = menu.addAction("Tampal  (Ctrl+Shift+V)")
        menu.addSeparator()
        a_int = menu.addAction("Hantar Ctrl+C (hentikan arahan)")
        a_clear = menu.addAction("Kosongkan skrin (Ctrl+L)")
        chosen = menu.exec(e.globalPos())
        if chosen is a_copy:
            self.copy()
        elif chosen is a_paste:
            self.paste()
        elif chosen is a_int:
            self.send_text("\x03")
        elif chosen is a_clear:
            self.send_text("\x0c")

    # --------------------------------------------------------------------- lukis --
    def _qcolor(self, name: str, default: QColor, palette: list[QColor]) -> QColor:
        if name == "default":
            return default
        idx = _COLOR_INDEX.get(name)
        if idx is not None:
            return palette[idx]
        if len(name) == 6:
            c = QColor("#" + name)
            if c.isValid():
                return c
        return default

    def paintEvent(self, _e) -> None:  # noqa: N802
        from . import theme  # import lewat: elak kitaran dan baca tema semasa setiap kali lukis

        pal = theme.pal()
        palette = [QColor(c) for c in _ANSI[theme.current()]]
        bg0, fg0, sel_bg = QColor(pal["input"]), QColor(pal["text"]), QColor(pal["select"])
        p = QPainter(self)
        p.fillRect(self.rect(), bg0)
        p.setFont(self._font)
        sc = self._screen
        cols, rows, cw, ch = sc.columns, sc.lines, self._cw, self._ch
        top = len(sc.scrollback) - self._offset
        sel = sorted(self._sel) if self._sel else None

        def selected(r: int, c: int) -> bool:
            return bool(sel) and sel[0] <= (r, c) <= sel[1]

        bold_on = False
        for vy in range(rows):
            r = top + vy
            row = self._line(r)
            y = _MARGIN_Y + vy * ch
            for x in range(min(cols, len(row))):
                c = row[x]
                fg = self._qcolor(c.fg, fg0, palette)
                bg = self._qcolor(c.bg, bg0, palette)
                if c.reverse:
                    fg, bg = bg, fg
                if selected(r, x):
                    bg, fg = sel_bg, fg0
                px = _MARGIN_X + x * cw
                if bg != bg0:
                    p.fillRect(px, y, cw, ch, bg)
                data = c.data
                if data and data != " ":
                    if bool(c.bold) != bold_on:
                        bold_on = bool(c.bold)
                        p.setFont(self._bold if bold_on else self._font)
                    p.setPen(fg)
                    p.drawText(px, y + self._asc, data)
                if c.underscore:
                    p.setPen(fg)
                    p.drawLine(px, y + ch - 2, px + cw, y + ch - 2)

        cur = sc.cursor
        if self._offset == 0 and not cur.hidden and cur.y < rows and cur.x < cols:
            px, py = _MARGIN_X + cur.x * cw, _MARGIN_Y + cur.y * ch
            if self.hasFocus():
                p.fillRect(px, py, cw, ch, fg0)
                data = sc.buffer[cur.y][cur.x].data
                if data and data != " ":
                    p.setFont(self._font)
                    p.setPen(bg0)
                    p.drawText(px, py + self._asc, data)
            else:
                p.setPen(QPen(fg0, 1))
                p.drawRect(px, py, cw - 1, ch - 1)
        p.end()

    def focusInEvent(self, e) -> None:  # noqa: N802
        super().focusInEvent(e)
        self.update()

    def focusOutEvent(self, e) -> None:  # noqa: N802
        super().focusOutEvent(e)
        self.update()


# --------------------------------------------------------------------------- #
# Halaman
# --------------------------------------------------------------------------- #
class TerminalPage(QWidget):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.ctx = ctx
        self._counter = 0

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)
        lay.addWidget(PageHeader("Terminal", "Shell interaktif sebenar (PTY) – untuk ssh-keygen, sudo, nano, htop dan arahan yang bertanya"))

        bar = QHBoxLayout()
        bar.addWidget(button("＋ Tab baharu", "primary", lambda: self.new_tab(), "Buka shell baharu pada VPS aktif"))
        bar.addWidget(button("Salin", handler=self._copy, tip="Salin teks yang dipilih (Ctrl+Shift+C)"))
        bar.addWidget(button("Tampal", handler=self._paste, tip="Tampal ke terminal (Ctrl+Shift+V)"))
        bar.addWidget(label("Ctrl+C = hentikan arahan · Ctrl+Shift+C/V = salin/tampal · Ctrl+roda = zum", "Muted"), 1)
        lay.addLayout(bar)

        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.tabCloseRequested.connect(self._close_tab)
        self.tabs.currentChanged.connect(lambda _i: self._focus_current())
        lay.addWidget(self.tabs, 1)

        self.placeholder = QWidget()
        pl = QVBoxLayout(self.placeholder)
        pl.addStretch()
        self.placeholder_text = label("", "Muted", True)
        self.placeholder_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pl.addWidget(self.placeholder_text)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(button("Buka VPS Manager", handler=lambda: self.ctx.navigate.emit("vps")))
        row.addStretch()
        pl.addLayout(row)
        pl.addStretch()
        lay.addWidget(self.placeholder, 1)

        ctx.sessions.changed.connect(lambda _s: self._sync())
        self._sync()

    # ------------------------------------------------------------------ keadaan --
    def _sync(self) -> None:
        has_tabs = self.tabs.count() > 0
        self.tabs.setVisible(has_tabs)
        self.placeholder.setVisible(not has_tabs)
        if pyte is None:
            self.placeholder_text.setText("Modul 'pyte' belum dipasang.\n\nJalankan:  pip install pyte\n\nkemudian mulakan semula aplikasi.")
        elif self.ctx.active_session() is None:
            self.placeholder_text.setText("Belum bersambung ke VPS.\nPilih pelayan di VPS Manager dan tekan Connect, kemudian kembali ke sini.")
        else:
            self.placeholder_text.setText("Tiada tab terminal. Tekan  ＋ Tab baharu.")

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        if pyte is not None and self.tabs.count() == 0 and self.ctx.active_session() is not None:
            self.new_tab()
        self._sync()
        self._focus_current()

    def _current(self) -> TerminalWidget | None:
        w = self.tabs.currentWidget()
        return w if isinstance(w, TerminalWidget) else None

    def _focus_current(self) -> None:
        w = self._current()
        if w is not None:
            w.setFocus()

    def _copy(self) -> None:
        if (w := self._current()) is not None:
            w.copy()
            w.setFocus()

    def _paste(self) -> None:
        if (w := self._current()) is not None:
            w.paste()
            w.setFocus()

    # --------------------------------------------------------------------- tab --
    def new_tab(self, initial: str | None = None) -> None:
        if pyte is None:
            self._sync()
            return
        sess = require_session(self.ctx, self)
        if sess is None:
            return
        server = self.ctx.active_server()
        self._counter += 1
        try:
            size = int(self.ctx.db.get_setting("terminal_font_size", "11") or 11)
        except ValueError:
            size = 11
        term = TerminalWidget(size)
        term.font_size_changed.connect(lambda s: self.ctx.db.set_setting("terminal_font_size", str(s)))
        term.finished.connect(lambda t=term: self._mark_closed(t))
        title = f"{server.name} · {self._counter}" if server else f"Terminal {self._counter}"
        self.tabs.setCurrentIndex(self.tabs.addTab(term, title))
        self._sync()
        if initial:
            term.queue_text(initial)
        cols, rows = term.grid()
        run_async(lambda: sess.open_shell(cols, rows), term.attach, lambda exc: term.show_error(error_text(exc)))
        term.setFocus()

    def _mark_closed(self, term: TerminalWidget) -> None:
        i = self.tabs.indexOf(term)
        if i >= 0 and not self.tabs.tabText(i).startswith("✖"):
            self.tabs.setTabText(i, "✖ " + self.tabs.tabText(i))

    def _close_tab(self, index: int) -> None:
        w = self.tabs.widget(index)
        self.tabs.removeTab(index)
        if isinstance(w, TerminalWidget):
            w.shutdown()
        if w is not None:
            w.deleteLater()
        self._sync()

    def run_command(self, cmd: str) -> None:
        """Jalankan ``cmd`` dalam terminal (tab semasa jika hidup, jika tidak tab baharu)."""
        cur = self._current()
        if cur is not None and cur.usable():
            cur.queue_text(cmd + "\r")
        else:
            self.new_tab(initial=cmd + "\r")
