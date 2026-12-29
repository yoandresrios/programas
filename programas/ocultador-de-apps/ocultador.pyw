"""Ocultador de Apps - esconde las apps que elijas de la barra de tareas y de Alt+Tab.

Ctrl+M        muestra / vuelve a ocultar las apps elegidas (solo asi se ven).
Ctrl+Shift+M  abre la configuracion (elegir apps, activar / desactivar).
Corre en segundo plano, sin icono en la barra de tareas ni en Alt+Tab, y arranca con Windows.
Si se cerrara de golpe, al volver a arrancar recupera las ventanas que tenia escondidas.
  OcultadorApps.exe --mostrar-todo   saca a la vista todo lo escondido (emergencia)
  OcultadorApps.exe --autoprueba     comprueba que funciona con charmap.exe (devuelve 0 si va bien)
"""
import ctypes
import datetime
import json
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import (Property, QAbstractNativeEventFilter, QEasingCurve, QFileInfo, QPointF,
                            QPropertyAnimation, QRect, QRectF, QSize, Qt, QTimer)
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QIcon, QLinearGradient, QPainter, QPen,
                           QPixmap)
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (QAbstractButton, QApplication, QFileIconProvider, QFrame,
                               QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton, QStyle,
                               QStyledItemDelegate, QVBoxLayout, QWidget)

APP = 'Ocultador de Apps'
VERSION = '1.1'
DATOS = Path(os.environ.get('APPDATA', str(Path.home()))) / APP
CONFIG = DATOS / 'config.json'
OCULTAS = DATOS / 'ocultas.json'   # ventanas escondidas ahora (para recuperarlas si algo falla)
ERRORES = DATOS / 'errores.log'
RECURSOS = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))  # _MEIPASS = dentro del .exe
SERVIDOR = f'OcultadorDeApps-{os.environ.get("USERNAME", "usuario")}'
PROHIBIDAS = {'explorer.exe', 'dwm.exe', 'csrss.exe', 'winlogon.exe', 'searchhost.exe', 'searchapp.exe',
              'startmenuexperiencehost.exe', 'shellexperiencehost.exe', 'textinputhost.exe',
              'lockapp.exe', 'taskmgr.exe', 'ocultadorapps.exe', 'applicationframehost.exe'}
ID_ALTERNAR, ID_CONFIG = 0x4D31, 0x4D32
MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x2, 0x4, 0x4000
WM_HOTKEY = 0x0312

# ---------------------------------------------------------------- Windows (ctypes)
user32 = ctypes.WinDLL('user32', use_last_error=True)
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
dwmapi = ctypes.WinDLL('dwmapi')
ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [ENUM, wintypes.LPARAM]
user32.EnumChildWindows.argtypes = [wintypes.HWND, ENUM, wintypes.LPARAM]
for f in ('IsWindowVisible', 'IsWindow', 'IsIconic', 'SetForegroundWindow', 'GetWindowTextLengthW'):
    getattr(user32, f).argtypes = [wintypes.HWND]
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindow.argtypes = [wintypes.HWND, ctypes.c_uint]
user32.GetWindow.restype = wintypes.HWND
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]


def ventanas_de_nivel_superior():
    lista = []
    user32.EnumWindows(ENUM(lambda h, _: lista.append(h) or True), 0)
    return lista


def pid_de(hwnd):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


_rutas = {}


def ruta_de_proceso(pid):
    if pid in _rutas:
        return _rutas[pid]
    ruta = ''
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if h:
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            ruta = buf.value
        kernel32.CloseHandle(h)
    # Solo se recuerda lo que se pudo leer: un juego con antitrampas no deja leerse los primeros
    # segundos, y si se recordara el fallo esa ventana no se reconoceria nunca (fallo de la v1.0).
    if ruta:
        if len(_rutas) > 2000:
            _rutas.clear()
        _rutas[pid] = ruta
    return ruta


def olvidar_rutas():  # los PID se reutilizan: la memoria se renueva cada minuto
    _rutas.clear()


def ruta_de_ventana(hwnd):
    """Ruta del .exe de la ventana. Las apps de la Tienda viven dentro de ApplicationFrameHost:
    se busca la ventana hija que pertenece a la app de verdad."""
    ruta = ruta_de_proceso(pid_de(hwnd))
    if ruta.lower().endswith('applicationframehost.exe'):
        propio = pid_de(hwnd)
        hijos = []
        user32.EnumChildWindows(hwnd, ENUM(lambda h, _: hijos.append(h) or True), 0)
        for h in hijos:
            p = pid_de(h)
            if p != propio:
                return ruta_de_proceso(p)
    return ruta


version_dll = ctypes.WinDLL('version')
_nombres = {}


def nombre_bonito(ruta, exe):
    """Nombre que trae el propio programa ("Fortnite", "Visual Studio Code"...); si no tiene, el del .exe."""
    if ruta in _nombres:
        return _nombres[ruta]
    nombre = ''
    try:
        n = version_dll.GetFileVersionInfoSizeW(ruta, None)
        if n:
            datos = ctypes.create_string_buffer(n)
            if version_dll.GetFileVersionInfoW(ruta, 0, n, datos):
                ptr, largo = ctypes.c_void_p(), wintypes.UINT()
                idiomas = []
                if version_dll.VerQueryValueW(datos, r'\VarFileInfo\Translation', ctypes.byref(ptr),
                                              ctypes.byref(largo)) and largo.value:
                    pares = (wintypes.WORD * (largo.value // 2)).from_address(ptr.value)
                    idiomas = [f'{pares[i]:04x}{pares[i + 1]:04x}' for i in range(0, len(pares), 2)]
                for idioma in idiomas + ['040904b0', '040904e4', '0c0a04b0']:
                    for campo in ('FileDescription', 'ProductName'):
                        if version_dll.VerQueryValueW(datos, rf'\StringFileInfo\{idioma}\{campo}',
                                                      ctypes.byref(ptr), ctypes.byref(largo)) and largo.value > 1:
                            nombre = ctypes.wstring_at(ptr.value, largo.value - 1).strip()
                            if nombre:
                                break
                    if nombre:
                        break
    except OSError:
        pass
    if not nombre or nombre.lower().replace('-', '').replace(' ', '') == Path(exe).stem.lower().replace('-', ''):
        nombre = nombre or Path(exe).stem
    _nombres[ruta] = nombre
    return nombre


def exe_de_ventana(hwnd):
    return Path(ruta_de_ventana(hwnd)).name.lower()


def titulo(hwnd):
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def oculta_por_windows(hwnd):  # "cloaked": apps de la Tienda suspendidas, otros escritorios virtuales
    v = ctypes.c_int(0)
    dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(v), 4)
    return v.value != 0


def es_ventana_de_app(hwnd):
    """Ventana que el usuario ve en la barra de tareas: visible, sin dueño, con titulo y no de herramienta."""
    return (user32.IsWindowVisible(hwnd) and not user32.GetWindow(hwnd, 4)
            and not (user32.GetWindowLongW(hwnd, -20) & 0x80) and user32.GetWindowTextLengthW(hwnd) > 0
            and not oculta_por_windows(hwnd))


def apps_abiertas():
    """{exe: (ruta, titulo de una de sus ventanas)} de las apps con ventana en la barra de tareas."""
    apps = {}
    for h in ventanas_de_nivel_superior():
        if es_ventana_de_app(h):
            ruta = ruta_de_ventana(h)
            exe = Path(ruta).name.lower()
            if exe and exe not in PROHIBIDAS and exe not in apps:
                apps[exe] = (ruta, titulo(h))
    return apps


def registrar(texto):
    try:
        DATOS.mkdir(parents=True, exist_ok=True)
        with open(ERRORES, 'a', encoding='utf-8') as f:
            f.write(f'{datetime.datetime.now():%Y-%m-%d %H:%M:%S}  v{VERSION}  {texto}\n')
    except OSError:
        pass


# ---------------------------------------------------------------- el motor
class Ocultador:
    """Esconde (SW_HIDE) las ventanas visibles de las apps elegidas y recuerda cuales fueron,
    para volver a mostrar exactamente esas y no ventanas internas que la app tuviera escondidas."""

    def __init__(self):
        self.config = {'activado': True, 'apps': {}, 'ocultas_ahora': True}
        self.escondidas = []  # hwnd en el orden en que se escondieron
        self.cargar()

    # --- configuracion (se guarda en cada cambio)
    def cargar(self):
        try:
            self.config.update(json.loads(CONFIG.read_text(encoding='utf-8')))
        except (OSError, ValueError):
            pass
        try:  # ventanas que quedaron escondidas si el programa se cerro de golpe
            self.escondidas = [h for h in json.loads(OCULTAS.read_text(encoding='utf-8')) if user32.IsWindow(h)]
        except (OSError, ValueError):
            self.escondidas = []

    def guardar(self):
        try:
            DATOS.mkdir(parents=True, exist_ok=True)
            CONFIG.write_text(json.dumps(self.config, indent=2, ensure_ascii=False), encoding='utf-8')
        except OSError as e:
            registrar(f'guardar config: {e}')

    def guardar_escondidas(self):
        try:
            DATOS.mkdir(parents=True, exist_ok=True)
            OCULTAS.write_text(json.dumps(self.escondidas), encoding='utf-8')
        except OSError as e:
            registrar(f'guardar ocultas: {e}')

    @property
    def elegidas(self):
        return {e for e in self.config['apps'] if e not in PROHIBIDAS}

    def coincide(self, hwnd):
        """¿Esta ventana es de una app elegida? Tambien cuenta su familia: muchos programas tienen
        procesos hermanos (Fortnite: ...Shipping.exe y ...Shipping_EAC_EOS.exe, el del antitrampas).
        Hermano = mismo nombre base al principio, o mismo carpeta (salvo la de Windows)."""
        ruta = ruta_de_ventana(hwnd)
        if not ruta:
            return False
        exe = Path(ruta).name.lower()
        if exe in PROHIBIDAS:
            return False
        if exe in self.elegidas:
            return True
        tallo, carpeta = Path(exe).stem, Path(ruta).parent
        windows = Path(os.environ.get('WINDIR', r'C:\Windows')).resolve()
        for elegida, ruta_elegida in self.config['apps'].items():
            base = Path(elegida).stem
            if len(base) >= 4 and tallo.startswith(base):
                return True
            if ruta_elegida and Path(ruta_elegida).parent == carpeta and windows not in carpeta.resolve().parents \
                    and carpeta.resolve() != windows:
                return True
        return False

    def debe_ocultar(self):
        return self.config['activado'] and self.config['ocultas_ahora'] and bool(self.elegidas)

    # --- acciones
    def esconder_lo_visible(self):
        """Esconde las ventanas visibles de las apps elegidas. Se llama varias veces por segundo
        mientras estan ocultas: si una app se vuelve a abrir sola, desaparece al momento."""
        elegidas = self.elegidas
        if not elegidas:
            return 0
        nuevas = 0
        for h in ventanas_de_nivel_superior():
            if user32.IsWindowVisible(h) and not oculta_por_windows(h) and self.coincide(h):
                user32.ShowWindow(h, 0)  # SW_HIDE
                if h not in self.escondidas:
                    self.escondidas.append(h)
                nuevas += 1
        if nuevas:
            self.guardar_escondidas()
        return nuevas

    def mostrar_todo(self):
        vivas = [h for h in self.escondidas if user32.IsWindow(h)]
        for h in vivas:
            user32.ShowWindow(h, 8)  # SW_SHOWNA: aparece sin robar el foco
        principales = [h for h in vivas if not user32.GetWindow(h, 4) and not user32.IsIconic(h)]
        if principales:
            user32.SetForegroundWindow(principales[0])
        self.escondidas = []
        self.guardar_escondidas()
        return len(vivas)

    def alternar(self):
        """Ctrl+M: si estan ocultas las muestra; si estan a la vista las esconde."""
        if not self.config['activado']:
            return 'desactivado'
        self.config['ocultas_ahora'] = not self.config['ocultas_ahora']
        self.guardar()
        if self.config['ocultas_ahora']:
            self.esconder_lo_visible()
            return 'ocultas'
        self.mostrar_todo()
        return 'visibles'

    def poner_activado(self, activo):
        self.config['activado'] = activo
        self.guardar()
        if not activo:
            self.mostrar_todo()
        elif self.config['ocultas_ahora']:
            self.esconder_lo_visible()

    def elegir(self, exe, ruta, si):
        if si:
            self.config['apps'][exe] = ruta
        else:
            self.config['apps'].pop(exe, None)
            # la que se quita de la lista (y su familia) vuelve a la vista
            quedan = []
            for h in self.escondidas:
                if user32.IsWindow(h) and not self.coincide(h):
                    user32.ShowWindow(h, 8)
                else:
                    quedan.append(h)
            self.escondidas = quedan
            self.guardar_escondidas()
        self.guardar()
        if si and self.debe_ocultar():
            self.esconder_lo_visible()


# ---------------------------------------------------------------- teclas globales
class FiltroTeclas(QAbstractNativeEventFilter):
    def __init__(self, al_pulsar):
        super().__init__()
        self.al_pulsar = al_pulsar

    def nativeEventFilter(self, tipo, mensaje):
        if bytes(tipo) in (b'windows_generic_MSG', b'windows_dispatcher_MSG'):
            msg = wintypes.MSG.from_address(int(mensaje))
            if msg.message == WM_HOTKEY:
                self.al_pulsar(msg.wParam)
                return True, 0
        return False, 0


# ---------------------------------------------------------------- ventana de configuracion
# Estilo: negro profundo + rojo. Sin marco de Windows, esquinas redondeadas, tarjetas por app.
ROJO, ROJO_OSCURO, ROJO_SUAVE = '#ff2a3a', '#b3101f', '#2a0d12'
FONDO, PANEL, BORDE = '#0b0b0e', '#121217', '#24242c'
TEXTO, TEXTO_2 = '#f4f4f6', '#8d8d99'
ROL_EXE, ROL_RUTA, ROL_DETALLE, ROL_MARCADA = Qt.UserRole, Qt.UserRole + 1, Qt.UserRole + 2, Qt.UserRole + 3

ESTILO = f"""
QWidget {{ color: {TEXTO}; font-family: 'Segoe UI'; font-size: 10pt; background: transparent; }}
QFrame#marco {{ background: {FONDO}; border: 1px solid {BORDE}; border-radius: 18px; }}
QLabel#marca {{ font-size: 15pt; font-weight: 800; letter-spacing: 3px; }}
QLabel#version {{ color: {TEXTO_2}; font-size: 8.5pt; letter-spacing: 1px; }}
QLabel#seccion {{ color: {TEXTO_2}; font-size: 8pt; font-weight: 700; letter-spacing: 2px; }}
QLabel#ayuda {{ color: {TEXTO_2}; font-size: 9pt; }}
QLabel#tecla {{ background: #1b1b22; border: 1px solid #2e2e38; border-bottom: 2px solid #3a3a46;
               border-radius: 6px; padding: 2px 8px; font-weight: 700; font-size: 9pt; }}
QFrame#estado {{ background: {PANEL}; border: 1px solid {BORDE}; border-radius: 14px; }}
QFrame#estado[modo="oculto"] {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #1d0a0e, stop:1 #120a0c);
                               border: 1px solid #5a1520; }}
QLabel#estadoGrande {{ font-size: 17pt; font-weight: 800; letter-spacing: 2px; }}
QLabel#estadoGrande[modo="oculto"] {{ color: {ROJO}; }}
QLabel#estadoGrande[modo="apagado"] {{ color: {TEXTO_2}; }}
QLabel#estadoChico {{ color: {TEXTO_2}; }}
QListWidget {{ background: transparent; border: none; outline: none; }}
QPushButton {{ background: #18181e; border: 1px solid {BORDE}; border-radius: 10px; padding: 9px 16px; font-weight: 600; }}
QPushButton:hover {{ background: #202028; border-color: #34343f; }}
QPushButton:pressed {{ background: #15151a; }}
QPushButton#principal {{ border: none; color: white;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {ROJO}, stop:1 {ROJO_OSCURO}); }}
QPushButton#principal:hover {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #ff4655, stop:1 #c8162a); }}
QPushButton#principal:pressed {{ background: {ROJO_OSCURO}; }}
QPushButton#principal:disabled {{ background: #1b1b22; color: #55555f; }}
QPushButton#cerrar {{ background: transparent; border: none; color: {TEXTO_2}; font-size: 13pt; padding: 2px 8px; }}
QPushButton#cerrar:hover {{ color: {ROJO}; }}
QPushButton#salir {{ background: transparent; border: none; color: #6b6b76; font-weight: 400; padding: 4px 0; }}
QPushButton#salir:hover {{ color: {ROJO}; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 4px 0; }}
QScrollBar::handle:vertical {{ background: #2a2a33; border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {ROJO_OSCURO}; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ height: 0; background: none; }}
QMessageBox {{ background: {FONDO}; }}
"""


class Interruptor(QAbstractButton):
    """Interruptor tipo pildora. La bolita se desliza en 160 ms (ease-out): confirma el cambio sin frenar."""

    def __init__(self, encendido=False):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(encendido)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(52, 28)
        self._x = 1.0 if encendido else 0.0
        self._anim = QPropertyAnimation(self, b'pos_bolita', self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self.toggled.connect(self._mover)

    def _get(self):
        return self._x

    def _set(self, v):
        self._x = v
        self.update()

    pos_bolita = Property(float, _get, _set)

    def _mover(self, encendido):
        self._anim.stop()
        self._anim.setStartValue(self._x)
        self._anim.setEndValue(1.0 if encendido else 0.0)
        self._anim.start()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(1, 1, self.width() - 2, self.height() - 2)
        fondo = QLinearGradient(r.topLeft(), r.topRight())
        if self.isChecked():
            fondo.setColorAt(0, QColor(ROJO))
            fondo.setColorAt(1, QColor(ROJO_OSCURO))
        else:
            fondo.setColorAt(0, QColor('#24242c'))
            fondo.setColorAt(1, QColor('#24242c'))
        p.setPen(Qt.NoPen)
        p.setBrush(fondo)
        p.drawRoundedRect(r, r.height() / 2, r.height() / 2)
        d = r.height() - 6
        x = r.left() + 3 + self._x * (r.width() - d - 6)
        p.setBrush(QColor('#ffffff'))
        p.drawEllipse(QRectF(x, r.top() + 3, d, d))


class TarjetaApp(QStyledItemDelegate):
    """Cada app es una tarjeta: icono, nombre, detalle y una casilla roja a la derecha."""

    def sizeHint(self, opcion, indice):
        return QSize(opcion.rect.width(), 60)

    def paint(self, p, opcion, indice):
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(opcion.rect).adjusted(2, 3, -6, -3)
        marcada = bool(indice.data(ROL_MARCADA))
        encima = bool(opcion.state & QStyle.State_MouseOver)
        p.setPen(QPen(QColor('#4a1420' if marcada else ('#2e2e38' if encima else BORDE)), 1))
        p.setBrush(QColor(ROJO_SUAVE if marcada else ('#16161c' if encima else PANEL)))
        p.drawRoundedRect(r, 12, 12)
        if marcada:  # filo rojo a la izquierda
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(ROJO))
            p.drawRoundedRect(QRectF(r.left(), r.top() + 12, 3, r.height() - 24), 1.5, 1.5)
        icono = indice.data(Qt.DecorationRole)
        if icono:
            icono.paint(p, QRect(int(r.left()) + 14, int(r.center().y()) - 14, 28, 28))
        nombre = QFont('Segoe UI', 10)
        nombre.setWeight(QFont.DemiBold)
        p.setFont(nombre)
        p.setPen(QColor(TEXTO))
        ancho_texto = int(r.width()) - 56 - 50
        p.drawText(QRect(int(r.left()) + 56, int(r.top()) + 9, ancho_texto, 22), Qt.AlignLeft | Qt.AlignVCenter,
                   QFontMetrics(nombre).elidedText(indice.data(Qt.DisplayRole), Qt.ElideRight, ancho_texto))
        detalle = QFont('Segoe UI', 8)
        p.setFont(detalle)
        p.setPen(QColor(TEXTO_2))
        p.drawText(QRect(int(r.left()) + 56, int(r.top()) + 29, ancho_texto, 18), Qt.AlignLeft | Qt.AlignVCenter,
                   QFontMetrics(detalle).elidedText(indice.data(ROL_DETALLE) or '', Qt.ElideRight, ancho_texto))
        caja = QRectF(r.right() - 38, r.center().y() - 11, 22, 22)
        if marcada:
            degradado = QLinearGradient(caja.topLeft(), caja.bottomRight())
            degradado.setColorAt(0, QColor(ROJO))
            degradado.setColorAt(1, QColor(ROJO_OSCURO))
            p.setPen(Qt.NoPen)
            p.setBrush(degradado)
            p.drawRoundedRect(caja, 7, 7)
            p.setPen(QPen(QColor('white'), 2.4, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            c = caja.center()
            p.drawPolyline([QPointF(c.x() - 5, c.y()), QPointF(c.x() - 1.5, c.y() + 3.5), QPointF(c.x() + 5, c.y() - 4)])
        else:
            p.setPen(QPen(QColor('#3a3a46'), 1.6))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(caja, 7, 7)
        p.restore()


class Configuracion(QWidget):
    def __init__(self, motor: Ocultador, salir):
        # Qt.Tool: sin boton en la barra de tareas y fuera de Alt+Tab. Sin marco: el diseño es propio.
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.motor = motor
        self.setWindowTitle(APP)
        self.resize(560, 700)
        self.iconos = QFileIconProvider()
        self._arrastre = None

        marco = QFrame()
        marco.setObjectName('marco')
        sombra = QGraphicsDropShadowEffect(blurRadius=42, xOffset=0, yOffset=10, color=QColor(0, 0, 0, 200))
        marco.setGraphicsEffect(sombra)
        exterior = QVBoxLayout(self)
        exterior.setContentsMargins(22, 18, 22, 26)
        exterior.addWidget(marco)

        # cabecera (se arrastra para mover la ventana)
        logo = QLabel()
        logo.setPixmap(QIcon(str(RECURSOS / 'icono.ico')).pixmap(38, 38) if (RECURSOS / 'icono.ico').exists() else QPixmap())
        marca = QLabel('OCULTADOR')
        marca.setObjectName('marca')
        version = QLabel(f'DE APPS  ·  v{VERSION}')
        version.setObjectName('version')
        textos = QVBoxLayout()
        textos.setSpacing(0)
        textos.addWidget(marca)
        textos.addWidget(version)
        self.interruptor = Interruptor(motor.config['activado'])
        self.interruptor.toggled.connect(self.cambiar_activado)
        cerrar = QPushButton('✕')
        cerrar.setObjectName('cerrar')
        cerrar.setCursor(Qt.PointingHandCursor)
        cerrar.setToolTip('Cerrar (Esc). El programa sigue funcionando.')
        cerrar.clicked.connect(self.hide)
        cabecera = QHBoxLayout()
        cabecera.setSpacing(12)
        cabecera.addWidget(logo)
        cabecera.addLayout(textos)
        cabecera.addStretch()
        cabecera.addWidget(self.interruptor)
        cabecera.addSpacing(6)
        cabecera.addWidget(cerrar)

        # tarjeta de estado
        self.tarjeta = QFrame()
        self.tarjeta.setObjectName('estado')
        self.estado_grande = QLabel()
        self.estado_grande.setObjectName('estadoGrande')
        self.estado_chico = QLabel()
        self.estado_chico.setObjectName('estadoChico')
        self.estado_chico.setWordWrap(True)
        self.boton_alternar = QPushButton()
        self.boton_alternar.setObjectName('principal')
        self.boton_alternar.setCursor(Qt.PointingHandCursor)
        self.boton_alternar.setMinimumWidth(150)
        self.boton_alternar.clicked.connect(self.alternar)
        izquierda = QVBoxLayout()
        izquierda.setSpacing(2)
        izquierda.addWidget(self.estado_grande)
        izquierda.addWidget(self.estado_chico)
        capa_t = QHBoxLayout(self.tarjeta)
        capa_t.setContentsMargins(18, 14, 14, 14)
        capa_t.addLayout(izquierda, 1)
        capa_t.addWidget(self.boton_alternar, 0, Qt.AlignVCenter)

        # lista de apps
        titulo_lista = QLabel('APPS A ESCONDER')
        titulo_lista.setObjectName('seccion')
        actualizar = QPushButton('Actualizar')
        actualizar.setToolTip('Volver a leer las apps abiertas')
        actualizar.setCursor(Qt.PointingHandCursor)
        actualizar.setStyleSheet('padding: 5px 12px; font-size: 9pt;')
        actualizar.clicked.connect(self.rellenar)
        fila_lista = QHBoxLayout()
        fila_lista.addWidget(titulo_lista)
        fila_lista.addStretch()
        fila_lista.addWidget(actualizar)
        self.lista = QListWidget()
        self.lista.setItemDelegate(TarjetaApp(self.lista))
        self.lista.setMouseTracking(True)
        self.lista.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.lista.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.lista.setSelectionMode(QListWidget.NoSelection)
        self.lista.setCursor(Qt.PointingHandCursor)
        self.lista.itemClicked.connect(self.marcar)

        # pie: atajos
        pie = QHBoxLayout()
        pie.setSpacing(6)
        for t in ('Ctrl', '+', 'M'):
            l = QLabel(t)
            l.setObjectName('tecla' if t != '+' else 'ayuda')
            pie.addWidget(l)
        texto_pie = QLabel(' mostrar / esconder      ')
        texto_pie.setObjectName('ayuda')
        pie.addWidget(texto_pie)
        for t in ('Ctrl', '+', 'Shift', '+', 'M'):
            l = QLabel(t)
            l.setObjectName('tecla' if t != '+' else 'ayuda')
            pie.addWidget(l)
        texto_pie2 = QLabel(' este panel')
        texto_pie2.setObjectName('ayuda')
        pie.addWidget(texto_pie2)
        pie.addStretch()
        salir_ = QPushButton('Salir del todo: muestra las apps y cierra el programa')
        salir_.setObjectName('salir')
        salir_.setCursor(Qt.PointingHandCursor)
        salir_.clicked.connect(salir)

        capa = QVBoxLayout(marco)
        capa.setContentsMargins(22, 18, 22, 14)
        capa.setSpacing(14)
        capa.addLayout(cabecera)
        capa.addWidget(self.tarjeta)
        capa.addLayout(fila_lista)
        capa.addWidget(self.lista, 1)
        capa.addLayout(pie)
        capa.addWidget(salir_, 0, Qt.AlignLeft)
        self.rellenar()

    # --- arrastrar la ventana desde arriba
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and e.position().y() < 110:
            self._arrastre = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if self._arrastre is not None:
            self.move(e.globalPosition().toPoint() - self._arrastre)

    def mouseReleaseEvent(self, e):
        self._arrastre = None

    def rellenar(self):
        self.lista.clear()
        abiertas = apps_abiertas()
        todas = dict(abiertas)
        for exe, ruta in self.motor.config['apps'].items():
            todas.setdefault(exe, (ruta, ''))
        elegidas = self.motor.config['apps']
        for exe in sorted(todas, key=lambda e: (e not in elegidas, e)):
            ruta, tit = todas[exe]
            if exe in abiertas:
                detalle = tit
            elif any(user32.IsWindow(h) and exe_de_ventana(h) == exe for h in self.motor.escondidas):
                detalle = 'Escondida ahora'
            else:
                detalle = 'No está abierta · se esconderá al abrirla'
            item = QListWidgetItem(nombre_bonito(ruta, exe) if ruta else Path(exe).stem)
            item.setData(ROL_EXE, exe)
            item.setData(ROL_RUTA, ruta)
            item.setData(ROL_DETALLE, detalle)
            item.setData(ROL_MARCADA, exe in elegidas)
            if ruta and Path(ruta).exists():
                item.setIcon(self.iconos.icon(QFileInfo(ruta)))
            self.lista.addItem(item)
        self.pintar_estado()

    def marcar(self, item):
        marcada = not item.data(ROL_MARCADA)
        item.setData(ROL_MARCADA, marcada)
        self.motor.elegir(item.data(ROL_EXE), item.data(ROL_RUTA), marcada)
        self.pintar_estado()

    def cambiar_activado(self, activo):
        self.motor.poner_activado(activo)
        self.pintar_estado()

    def alternar(self):
        self.motor.alternar()
        self.rellenar()

    def pintar_estado(self):
        c = self.motor.config
        n = len(self.motor.elegidas)
        if not c['activado']:
            modo, grande = 'apagado', 'DESACTIVADO'
            chico = 'Todo se ve normal. Tus apps elegidas siguen guardadas.'
            boton = 'Esconder ahora'
        elif c['ocultas_ahora']:
            modo, grande = 'oculto', 'ESCONDIDAS'
            chico = f'{n} app(s) fuera de la barra de tareas y de Alt+Tab.'
            boton = 'Mostrar ahora'
        else:
            modo, grande = 'visible', 'A LA VISTA'
            chico = f'{n} app(s) visibles. Ctrl+M las vuelve a esconder.'
            boton = 'Esconder ahora'
        for w in (self.tarjeta, self.estado_grande):
            w.setProperty('modo', modo)
            w.style().unpolish(w)
            w.style().polish(w)
        self.estado_grande.setText(grande)
        self.estado_chico.setText(chico)
        self.boton_alternar.setText(boton)
        self.boton_alternar.setEnabled(c['activado'] and n > 0)

    def abrir(self):
        # La ventana sale al instante con el estado; la lista (iconos y nombres de cada app, lo lento)
        # se rellena justo despues. Sin animacion: se abre con un atajo de teclado, tiene que ser inmediata.
        self.pintar_estado()
        pantalla = QApplication.primaryScreen().availableGeometry()
        self.move(pantalla.center() - self.rect().center())
        self.show()
        self.raise_()
        self.activateWindow()
        QTimer.singleShot(0, self.rellenar)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(e)

    def closeEvent(self, e):  # cerrar solo esconde la ventana; el programa sigue
        e.ignore()
        self.hide()


# ---------------------------------------------------------------- arranque
def error_inesperado(tipo, valor, rastro):
    import traceback
    registrar(''.join(traceback.format_exception(tipo, valor, rastro)))


def avisar_a_la_instancia(orden):
    s = QLocalSocket()
    s.connectToServer(SERVIDOR)
    if s.waitForConnected(500):
        s.write(orden.encode())
        s.waitForBytesWritten(500)
        s.disconnectFromServer()
        return True
    return False


def autoprueba():
    """Abre charmap.exe, lo esconde, comprueba que no se ve, lo muestra y comprueba que se ve."""
    import subprocess
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    global CONFIG, OCULTAS
    tmp = Path(os.environ.get('TEMP', '.')) / 'ocultador-autoprueba'
    tmp.mkdir(exist_ok=True)
    CONFIG, OCULTAS = tmp / 'config.json', tmp / 'ocultas.json'
    for f in (CONFIG, OCULTAS):
        f.unlink(missing_ok=True)
    proc = subprocess.Popen(['charmap.exe'])
    try:
        ventana = 0
        for _ in range(50):
            time.sleep(0.1)
            ventana = next((h for h in ventanas_de_nivel_superior()
                            if user32.IsWindowVisible(h) and exe_de_ventana(h) == 'charmap.exe'), 0)
            if ventana:
                break
        m = Ocultador()
        m.config['ocultas_ahora'] = True
        m.elegir('charmap.exe', 'C:\\Windows\\System32\\charmap.exe', True)
        escondida = ventana and not user32.IsWindowVisible(ventana)
        m.alternar()
        visible = ventana and user32.IsWindowVisible(ventana)
        bien = bool(ventana and escondida and visible)
        print(f'autoprueba: ventana={bool(ventana)} escondida={bool(escondida)} vuelve={bool(visible)}: '
              f'{"OK" if bien else "FALLO"}')
        return 0 if bien else 1
    finally:
        proc.terminate()


def main():
    if '--autoprueba' in sys.argv:
        sys.exit(autoprueba())
    sys.excepthook = error_inesperado
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setStyle('Fusion')
    app.setStyleSheet(ESTILO)
    if (RECURSOS / 'icono.ico').exists():
        app.setWindowIcon(QIcon(str(RECURSOS / 'icono.ico')))

    # Una sola copia: si ya esta corriendo, se le pide que abra la configuracion (o que muestre todo)
    orden = 'mostrar' if '--mostrar-todo' in sys.argv else 'config'
    if avisar_a_la_instancia(orden):
        return
    if orden == 'mostrar':  # no estaba corriendo: se recuperan las ventanas guardadas y se sale
        Ocultador().mostrar_todo()
        return

    motor = Ocultador()

    def salir():
        motor.mostrar_todo()
        app.quit()

    ventana = Configuracion(motor, salir)

    def al_pulsar(id_tecla):
        if id_tecla == ID_ALTERNAR:
            motor.alternar()
            if ventana.isVisible():
                ventana.rellenar()
        elif id_tecla == ID_CONFIG:
            ventana.abrir()

    filtro = FiltroTeclas(al_pulsar)
    app.installNativeEventFilter(filtro)
    faltan = []
    if not user32.RegisterHotKey(None, ID_ALTERNAR, MOD_CONTROL | MOD_NOREPEAT, ord('M')):
        faltan.append('Ctrl+M')
    if not user32.RegisterHotKey(None, ID_CONFIG, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, ord('M')):
        faltan.append('Ctrl+Shift+M')

    servidor = QLocalServer()
    # corre como admin: deja que el acceso del menu Inicio (sin admin) le hable para abrir la configuracion
    servidor.setSocketOptions(QLocalServer.WorldAccessOption)
    QLocalServer.removeServer(SERVIDOR)
    servidor.listen(SERVIDOR)

    def orden_recibida():
        s = servidor.nextPendingConnection()
        s.waitForReadyRead(500)
        texto = bytes(s.readAll()).decode(errors='ignore')
        if texto == 'mostrar':
            motor.config['ocultas_ahora'] = False
            motor.guardar()
            motor.mostrar_todo()
        else:
            ventana.abrir()

    servidor.newConnection.connect(orden_recibida)

    # Vigilante: mientras esten ocultas, lo que aparezca de esas apps se vuelve a esconder
    vigilante = QTimer()
    vigilante.setInterval(300)
    vigilante.timeout.connect(lambda: motor.esconder_lo_visible() if motor.debe_ocultar() else None)
    vigilante.start()
    renovar = QTimer()  # cada minuto se olvidan los nombres de procesos (los PID se reutilizan)
    renovar.setInterval(60_000)
    renovar.timeout.connect(olvidar_rutas)
    renovar.start()
    app.aboutToQuit.connect(motor.mostrar_todo)  # al cerrar sesion o salir, nada queda escondido

    if faltan:
        registrar(f'no pude reservar {", ".join(faltan)} (otro programa lo usa)')
        QMessageBox.warning(None, APP, f'Otro programa ya usa {", ".join(faltan)}.\n'
                                       'Ciérralo y vuelve a abrir el Ocultador.')
    if '--config' in sys.argv or not motor.config['apps']:
        ventana.abrir()  # la primera vez se abre sola para elegir apps
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
