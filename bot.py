import numpy as np
import mss
import time
import json
import ctypes
import threading
import tkinter as tk
import pydirectinput
from pynput.keyboard import Listener

pydirectinput.PAUSE    = 0
pydirectinput.FAILSAFE = False

# Prioridade alta de processo
try:
    ctypes.windll.kernel32.SetPriorityClass(
        ctypes.windll.kernel32.GetCurrentProcess(), 0x00000080)
except Exception:
    pass

# ── Config ───────────────────────────────────────────────────────────────────
TECLAS       = ['z', 'x', 'n', 'm']
HIT_ABS_Y    = 131
SCREEN_LEFT  = 380
SCREEN_WIDTH = 530
_STRIP_PAD   = 10
STRIP_H      = _STRIP_PAD * 2 + 4
HIT_Y        = _STRIP_PAD
BAND_H       = 3
X_MARGIN     = 16
SCAN_OFFSETS = (-6, 0, 6)
PRESS_TH     = 128.0
RELEASE_TH   = 51.0
LOG_FILE     = "osu_log.json"

MONITOR = {
    "top":    HIT_ABS_Y - _STRIP_PAD,
    "left":   SCREEN_LEFT,
    "width":  SCREEN_WIDTH,
    "height": STRIP_H,
}
H = MONITOR["height"]
W = MONITOR["width"]

# ── Pré-compute de slices (mesma lógica do Python original) ──────────────────
col_x1 = np.zeros(4, dtype=np.int32)
col_x2 = np.zeros(4, dtype=np.int32)
for _i in range(4):
    _col_w      = W // 4
    _c          = _i * _col_w + _col_w // 2
    col_x1[_i]  = max(0, _c - X_MARGIN)
    col_x2[_i]  = min(W, _c + X_MARGIN)

row_y1 = max(0, HIT_Y + min(SCAN_OFFSETS))
row_y2 = min(H, HIT_Y + max(SCAN_OFFSETS) + BAND_H)

def all_scores_fast(raw_bgra: np.ndarray) -> np.ndarray:
    """Canal R (índice 2 em BGRA) no band de scan."""
    band   = raw_bgra[row_y1:row_y2, :, 2]
    scores = np.empty(4, dtype=np.float32)
    for i in range(4):
        roi       = band[:, col_x1[i]:col_x2[i]]
        scores[i] = float(roi.max()) if roi.size else 0.0
    return scores

# ── Estado compartilhado ─────────────────────────────────────────────────────
pressed     = [False] * 4
ativo       = False
stop_event  = threading.Event()
logs        = []

# Leitura pela GUI (GIL garante atomicidade em listas simples)
gui_scores  = [0.0] * 4
gui_pressed = [False] * 4
gui_fps     = 0.0

_epoch_offset = time.time() - time.perf_counter()

def log_event(tipo, coluna, valor):
    logs.append({
        "tempo":  round(time.perf_counter() + _epoch_offset, 4),
        "tipo":   tipo,
        "coluna": int(coluna),
        "valor":  round(float(valor), 2),
    })

def save_log():
    with open(LOG_FILE, "w", encoding="utf-8") as f:
        json.dump(logs, f, indent=2)
    print(f"[osu-bot] Log salvo. ({len(logs)} eventos)")

# ── Keyboard listener ────────────────────────────────────────────────────────
def on_key_press(key):
    global ativo
    try:
        if key.char == 'p':
            ativo = not ativo
            print(f"[osu-bot] BOT {'ON' if ativo else 'OFF'}")
        elif key.char == 'o':
            save_log()
        elif key.char == 'q':
            stop_event.set()
    except Exception:
        pass

Listener(on_press=on_key_press).start()

# ── Loop de captura (roda em thread separada) ────────────────────────────────
def capture_loop():
    global gui_fps

    frame_count = 0
    start_time  = time.perf_counter()

    with mss.mss() as sct:
        while not stop_event.is_set():
            shot   = sct.grab(MONITOR)
            frame  = np.frombuffer(shot.raw, dtype=np.uint8).reshape(H, W, 4)
            scores = all_scores_fast(frame)
            frame_count += 1

            # Atualiza GUI
            for i in range(4):
                gui_scores[i] = float(scores[i])

            if ativo:
                for i in range(4):
                    s = scores[i]
                    if not pressed[i] and s >= PRESS_TH:
                        pydirectinput.keyDown(TECLAS[i])
                        pressed[i]     = True
                        gui_pressed[i] = True
                        log_event("PRESS", i, s)
                    elif pressed[i] and s < RELEASE_TH:
                        pydirectinput.keyUp(TECLAS[i])
                        pressed[i]     = False
                        gui_pressed[i] = False
                        log_event("RELEASE", i, s)
            else:
                for i in range(4):
                    if pressed[i]:
                        pydirectinput.keyUp(TECLAS[i])
                        pressed[i] = False
                    gui_pressed[i] = False

            if frame_count % 200 == 0:
                elapsed = time.perf_counter() - start_time
                if elapsed > 0:
                    gui_fps = frame_count / elapsed

    elapsed = time.perf_counter() - start_time
    print(f"[osu-bot] {frame_count} frames em {elapsed:.2f}s "
          f"= {frame_count/elapsed:.1f} FPS")
    save_log()

threading.Thread(target=capture_loop, daemon=True).start()

# ═══════════════════════════════════════════════════════════════════════════════
#  OVERLAY GUI (roda na thread principal — requisito do tkinter no Windows)
# ═══════════════════════════════════════════════════════════════════════════════
LANE_COLORS = ['#FF6468', '#50BEFF', '#50E68C', '#FFCD32']
LABELS      = ['Z', 'X', 'N', 'M']
GUI_W       = 296
GUI_H       = 220


def _pill_points(x0, y0, x1, y1, r=8):
    """Polygon points for a rounded rectangle (used as pill)."""
    return [
        x0 + r, y0,  x1 - r, y0,
        x1,     y0,  x1,     y0 + r,
        x1,     y1 - r, x1,  y1,
        x1 - r, y1,  x0 + r, y1,
        x0,     y1,  x0,     y1 - r,
        x0,     y0 + r, x0,  y0,
    ]


class BotOverlay:
    LA_TOP = 54
    LA_BOT = GUI_H - 38
    LA_H   = LA_BOT - LA_TOP
    GAP    = 6
    LW     = (GUI_W - 20 - GAP * 3) // 4

    def __init__(self, root: tk.Tk):
        self.root = root
        root.title("osu!bot")
        root.geometry(f"{GUI_W}x{GUI_H}+30+30")
        root.configure(bg='#0E0E16')
        root.overrideredirect(True)
        root.wm_attributes('-topmost', True)
        root.wm_attributes('-alpha', 0.93)

        self._dx = self._dy = 0
        root.bind('<ButtonPress-1>',  self._drag_start)
        root.bind('<B1-Motion>',      self._drag_move)

        self.canvas = tk.Canvas(root, width=GUI_W, height=GUI_H,
                                bg='#0E0E16', highlightthickness=0)
        self.canvas.pack()

        self._build_static()
        self._build_dynamic()
        self._tick()

    # ── Drag ─────────────────────────────────────────────────────────────────
    def _drag_start(self, e):
        self._dx = e.x_root - self.root.winfo_x()
        self._dy = e.y_root - self.root.winfo_y()

    def _drag_move(self, e):
        self.root.geometry(f"+{e.x_root - self._dx}+{e.y_root - self._dy}")

    # ── Close ─────────────────────────────────────────────────────────────────
    def _close(self, _=None):
        stop_event.set()
        self.root.after(150, self.root.destroy)

    # ── Static elements ───────────────────────────────────────────────────────
    def _build_static(self):
        c = self.canvas
        c.create_text(14, 18, text='osu!bot', anchor='w',
                      font=('Consolas', 14, 'bold'), fill='#D2D2F0')
        # separator
        c.create_line(10, 48, GUI_W - 10, 48, fill='#1E1E32', width=1)
        # threshold dash per lane
        for i in range(4):
            lx  = 10 + i * (self.LW + self.GAP)
            th_y = self.LA_BOT - int(PRESS_TH / 255.0 * self.LA_H)
            c.create_line(lx, th_y, lx + self.LW, th_y,
                          fill='#585830', dash=(3, 3), width=1)
        # close ×
        x_id = c.create_text(GUI_W - 14, 12, text='×',
                              font=('Consolas', 14), fill='#44446A')
        c.tag_bind(x_id, '<Button-1>', self._close)

    # ── Dynamic elements ──────────────────────────────────────────────────────
    def _build_dynamic(self):
        c = self.canvas
        LA_TOP, LA_BOT = self.LA_TOP, self.LA_BOT
        LW, GAP        = self.LW,     self.GAP

        # Status pill (polygon for rounded look)
        self._pill    = c.create_polygon(_pill_points(GUI_W-84, 9, GUI_W-10, 28),
                                         fill='#28BE55', outline='', smooth=True)
        self._pill_tx = c.create_text(GUI_W - 47, 18, text='ON ',
                                      font=('Consolas', 11, 'bold'), fill='#FFFFFF')
        # FPS
        self._fps_tx = c.create_text(14, 38, text='0 FPS', anchor='w',
                                     font=('Consolas', 10), fill='#5A5A82')

        self._fills   = []
        self._borders = []
        self._sv_tx   = []
        self._lbl_tx  = []

        for i in range(4):
            lx = 10 + i * (LW + GAP)
            # bg
            c.create_rectangle(lx, LA_TOP, lx + LW, LA_BOT,
                               fill='#1C1C2A', outline='')
            # fill rect (starts at bottom with zero height)
            f = c.create_rectangle(lx + 2, LA_BOT, lx + LW - 2, LA_BOT,
                                   fill=LANE_COLORS[i], outline='', state='hidden')
            self._fills.append(f)
            # border
            b = c.create_rectangle(lx, LA_TOP, lx + LW, LA_BOT,
                                   fill='', outline='#2D2D42', width=1)
            self._borders.append(b)
            # score value
            sv = c.create_text(lx + LW // 2, LA_TOP + 9, text='0',
                               font=('Consolas', 9), fill='#46466A')
            self._sv_tx.append(sv)
            # key label
            lbl = c.create_text(lx + LW // 2, LA_BOT + 14, text=LABELS[i],
                                font=('Consolas', 13, 'bold'), fill='#64648C')
            self._lbl_tx.append(lbl)

    # ── Repaint tick (~66 fps) ────────────────────────────────────────────────
    def _tick(self):
        if stop_event.is_set():
            self._close()
            return

        c      = self.canvas
        LA_BOT = self.LA_BOT
        LA_H   = self.LA_H
        LW     = self.LW
        GAP    = self.GAP

        # Status pill
        on = ativo
        c.itemconfig(self._pill,    fill='#28BE55' if on else '#B42D2D')
        c.itemconfig(self._pill_tx, text='ON ' if on else 'OFF')
        c.itemconfig(self._fps_tx,  text=f'{gui_fps:.0f} FPS')

        for i in range(4):
            lx         = 10 + i * (LW + GAP)
            sc         = gui_scores[i]
            frac       = min(sc / 255.0, 1.0)
            fill_h     = int(frac * LA_H)
            is_pressed = gui_pressed[i]

            # Fill
            if fill_h > 1:
                if sc >= PRESS_TH:
                    fill_col = LANE_COLORS[i]
                elif sc >= RELEASE_TH:
                    fill_col = '#A08C3C'
                else:
                    fill_col = '#32324A'
                c.coords(self._fills[i],
                         lx + 2, LA_BOT - fill_h, lx + LW - 2, LA_BOT)
                c.itemconfig(self._fills[i], fill=fill_col, state='normal')
            else:
                c.itemconfig(self._fills[i], state='hidden')

            # Border
            c.itemconfig(self._borders[i],
                         outline=LANE_COLORS[i] if is_pressed else '#2D2D42',
                         width=2 if is_pressed else 1)
            # Score text
            c.itemconfig(self._sv_tx[i],  text=f'{sc:.0f}')
            # Label color
            c.itemconfig(self._lbl_tx[i],
                         fill=LANE_COLORS[i] if is_pressed else '#64648C')

        self.root.after(15, self._tick)


root = tk.Tk()
BotOverlay(root)
root.mainloop()

stop_event.set()