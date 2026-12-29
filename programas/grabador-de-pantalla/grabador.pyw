"""Grabador de Pantalla - graba la pantalla con un atajo, por clips, y los une en un solo MP4.

Ctrl+J graba / pausa / sigue. Ctrl+Shift+J termina y une todo en un MP4 (con el sonido de la PC y, si
quieres, tu microfono). Vive en la bandeja (junto al reloj) y arranca con Windows. Sin consola (pythonw).
"""
import os
import shutil
import sys
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import (QAbstractNativeEventFilter, QEasingCurve, QMimeData, QObject,
                            QPropertyAnimation, QSequentialAnimationGroup, Qt, QTimer, QUrl, Signal)
from PySide6.QtGui import QAction, QColor, QDesktopServices, QIcon, QPainter, QPen, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QFileDialog, QFrame,
                               QGraphicsOpacityEffect, QHBoxLayout, QLabel, QMenu, QMessageBox, QPushButton,
                               QRadioButton, QSystemTrayIcon, QVBoxLayout, QWidget)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import grabador_motor as motor  # noqa: E402

APP, VERSION = motor.APP, motor.VERSION
SERVIDOR = 'QueSeVea.GrabadorPantalla'
RECURSOS = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
ROJO, AMBAR, VERDE, GRIS = '#ff3b4e', '#ffb340', '#30d158', '#8e8e93'
ICONOS = "'Segoe Fluent Icons', 'Segoe MDL2 Assets'"
I_PAUSA, I_GRABAR, I_GUARDAR, I_CANCELAR = '', '', '', ''
ATAJOS = {  # nombre en pantalla: (modificadores de grabar/pausar, de terminar)
    'Ctrl+J': (0x0002, 0x0002 | 0x0004),
    'Ctrl+Alt+J': (0x0002 | 0x0001, 0x0002 | 0x0001 | 0x0004),
}
ID_GRABAR, ID_TERMINAR = 1, 2
WM_HOTKEY, MOD_NOREPEAT = 0x0312, 0x4000
AJUSTES_BASE = {'atajo': 'Ctrl+J', 'audio_pc': True, 'microfono': False, 'nombre_mic': None, 'fps': 30,
                'calidad': 23, 'barra': True, 'carpeta': str(motor.CARPETA), 'codificador': None}


def tiempo(segundos):
    s = int(segundos)
    return f'{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}' if s >= 3600 else f'{s // 60:02d}:{s % 60:02d}'


def icono_estado(estado):
    """Icono de la bandeja: circulo vacio (libre), rojo (grabando) o pausa ambar."""
    pix = QPixmap(64, 64)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    if estado == 'grabando':
        p.setBrush(QColor(ROJO))
        p.setPen(Qt.NoPen)
        p.drawEllipse(8, 8, 48, 48)
    elif estado == 'pausa':
        p.setBrush(QColor(AMBAR))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(14, 10, 13, 44, 4, 4)
        p.drawRoundedRect(37, 10, 13, 44, 4, 4)
    else:
        p.setPen(QPen(QColor(ROJO), 7))
        p.setBrush(Qt.NoBrush)
        p.drawEllipse(10, 10, 44, 44)
        p.setBrush(QColor(ROJO))
        p.setPen(Qt.NoPen)
        p.drawEllipse(23, 23, 18, 18)
    p.end()
    return QIcon(pix)


def excluir_de_captura(widget):
    """La ventana se ve en la pantalla pero no sale en el video (Windows 10 2004 o mas nuevo)."""
    try:
        import ctypes
        ctypes.windll.user32.SetWindowDisplayAffinity(int(widget.winId()), 0x11)  # WDA_EXCLUDEFROMCAPTURE
    except Exception:
        pass


# ---------------------------------------------------------------- el cerebro: estados y clips
class Grabador(QObject):
    cambio = Signal()                 # el estado cambio (para refrescar barra, bandeja y panel)
    aviso = Signal(str, str)          # texto, color
    progreso_union = Signal(float, str)
    video_listo = Signal(str)
    error = Signal(str)

    def __init__(self):
        super().__init__()
        self.ajustes = {**AJUSTES_BASE, **motor.leer_json(motor.AJUSTES, {})}
        self.estado = 'preparando'  # preparando | libre | grabando | pausa | ocupado | uniendo
        self.clip = None
        self.numero = 0
        self.acumulado = 0.0      # segundos de los clips ya terminados
        self.inicio_clip = None
        self.hilo = ThreadPoolExecutor(max_workers=1)  # empezar/parar clips sin congelar la ventana
        self.ultimo = None
        self.atajo = self.ajustes['atajo']  # el que funciona de verdad (si otro programa usa el preferido, el otro)

    # --- preparacion (ffmpeg y el codificador de esta PC)
    def preparar(self):
        def tarea():
            try:
                if not motor.preparar_ffmpeg(lambda f: self.aviso.emit(f'Bajando ffmpeg (solo la primera vez)… {f:.0%}', GRIS)):
                    raise RuntimeError('No se pudo preparar ffmpeg (revisa tu internet).')
                guardado = self.ajustes.get('codificador')
                if not guardado or self.ajustes.get('fps_probado') != self.ajustes['fps']:
                    self.aviso.emit('Probando la tarjeta gráfica…', GRIS)
                    cod = motor.elegir_codificador(self.ajustes['fps'])
                    if not cod:
                        raise RuntimeError('No pude grabar la pantalla con ningún codificador.')
                    self.ajustes.update(codificador=cod, fps_probado=self.ajustes['fps'])
                    self.guardar()
                self.estado = 'libre'
                self.cambio.emit()
            except Exception as e:
                motor.registrar('preparar: ' + traceback.format_exc())
                self.error.emit(str(e))
        self.hilo.submit(tarea)

    def guardar(self):
        motor.guardar_json(motor.AJUSTES, self.ajustes)

    def segundos(self):
        actual = (time.perf_counter() - self.inicio_clip) if self.estado == 'grabando' and self.inicio_clip else 0
        return self.acumulado + actual

    def clips_pendientes(self):
        return len(motor.clips_de_sesion()) if motor.SESION.exists() else 0

    # --- acciones (las llaman los atajos y los botones)
    def alternar(self):
        if self.estado in ('libre', 'pausa'):
            self._empezar_clip()
        elif self.estado == 'grabando':
            self._parar_clip()
        elif self.estado == 'preparando':
            self.aviso.emit('Un momento: estoy preparando la grabadora…', AMBAR)

    def terminar(self):
        if self.estado == 'grabando':
            self._parar_clip(y_unir=True)
        elif self.estado == 'pausa' or (self.estado == 'libre' and self.clips_pendientes()):
            self._unir()

    def descartar(self):
        if self.estado == 'grabando':
            self._parar_clip(despues=lambda: self._borrar())
        elif self.estado in ('pausa', 'libre'):
            self._borrar()

    def _borrar(self):
        motor.borrar_sesion()
        self.numero, self.acumulado, self.clip = 0, 0.0, None
        self.estado = 'libre'
        self.cambio.emit()

    def _empezar_clip(self):
        if self.numero == 0 and self.clips_pendientes():  # habia clips de una sesion anterior: se siguen
            self.numero = self.clips_pendientes()
            self.acumulado = sum(motor.duracion(c) for c in motor.clips_de_sesion())
        self.estado = 'ocupado'
        self.cambio.emit()

        def tarea():
            try:
                self.numero += 1
                self.clip = motor.Clip(self.numero, self.ajustes)
                self.clip.empezar()
                self.inicio_clip = time.perf_counter()
                self.estado = 'grabando'
            except Exception as e:
                motor.registrar('empezar: ' + traceback.format_exc())
                self.numero -= 1
                self.estado = 'pausa' if self.numero else 'libre'
                self.error.emit(f'No se pudo empezar a grabar: {e}')
            self.cambio.emit()
        self.hilo.submit(tarea)

    def _parar_clip(self, y_unir=False, despues=None):
        self.estado = 'ocupado'
        self.cambio.emit()

        def tarea():
            try:
                ok, detalle = self.clip.terminar()
                self.acumulado += time.perf_counter() - self.inicio_clip
                self.inicio_clip = None
                if not ok:
                    self.error.emit('Ese clip no se pudo guardar: ' + (detalle or 'ffmpeg no respondió'))
            except Exception as e:
                motor.registrar('parar: ' + traceback.format_exc())
                self.error.emit(f'Error al pausar: {e}')
            self.estado = 'pausa'
            self.cambio.emit()
            if despues:
                despues()
            elif y_unir:
                self._unir()
        self.hilo.submit(tarea)

    def _unir(self):
        self.estado = 'uniendo'
        self.cambio.emit()
        destino = motor.nombre_nuevo(self.ajustes.get('carpeta') or motor.CARPETA)

        def tarea():
            try:
                final = motor.unir(destino, aviso=lambda f, t: self.progreso_union.emit(f, t))
                motor.borrar_sesion()
                self.numero, self.acumulado = 0, 0.0
                self.ultimo = str(final)
                self.estado = 'libre'
                self.cambio.emit()
                self.video_listo.emit(str(final))
            except Exception as e:
                motor.registrar('unir: ' + traceback.format_exc())
                self.estado = 'pausa'  # los clips siguen guardados: se puede reintentar
                self.cambio.emit()
                self.error.emit(f'No se pudo unir el video (tus clips siguen guardados): {e}')
        self.hilo.submit(tarea)


# ---------------------------------------------------------------- la barra flotante
class Barra(QWidget):
    def __init__(self, g):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.g = g
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)  # no le roba el foco a lo que estas grabando
        caja = QFrame(self)
        caja.setObjectName('barra')
        fuera = QHBoxLayout(self)
        fuera.setContentsMargins(0, 0, 0, 0)
        fuera.addWidget(caja)
        lay = QHBoxLayout(caja)
        lay.setContentsMargins(14, 6, 8, 6)
        lay.setSpacing(10)
        self.punto = QLabel('●')
        self.punto.setObjectName('punto')
        self.texto = QLabel('00:00')
        self.texto.setObjectName('reloj')
        self.detalle = QLabel('')
        self.detalle.setObjectName('detalleBarra')
        lay.addWidget(self.punto)
        lay.addWidget(self.texto)
        lay.addWidget(self.detalle)
        lay.addStretch(1)
        self.b_pausa = self._boton(I_PAUSA, 'Pausar / seguir', g.alternar)
        self.b_guardar = self._boton(I_GUARDAR, 'Terminar y guardar el MP4', g.terminar)
        self.b_cancelar = self._boton(I_CANCELAR, 'Descartar esta grabación', self.confirmar_descarte)
        for b in (self.b_pausa, self.b_guardar, self.b_cancelar):
            lay.addWidget(b)
        self.setFixedSize(360, 46)
        # el punto rojo "respira" mientras graba: dice que esta grabando sin distraer
        efecto = QGraphicsOpacityEffect(self.punto)
        self.punto.setGraphicsEffect(efecto)
        self.latido = QSequentialAnimationGroup(self)
        for a, b in ((1.0, 0.3), (0.3, 1.0)):
            anim = QPropertyAnimation(efecto, b'opacity')
            anim.setDuration(700)
            anim.setStartValue(a)
            anim.setEndValue(b)
            anim.setEasingCurve(QEasingCurve.InOutSine)
            self.latido.addAnimation(anim)
        self.latido.setLoopCount(-1)
        self.efecto = efecto
        self.arrastre = None
        self.reloj = QTimer(self)
        self.reloj.timeout.connect(self.refrescar)
        self.reloj.start(250)

    def _boton(self, icono, ayuda, accion):
        b = QPushButton(icono)
        b.setObjectName('icono')
        b.setToolTip(ayuda)
        b.setFixedSize(32, 32)
        b.setFocusPolicy(Qt.NoFocus)
        b.clicked.connect(accion)
        return b

    def confirmar_descarte(self):
        if QMessageBox.question(None, APP, '¿Descartar todo lo grabado en esta sesión?') == QMessageBox.Yes:
            self.g.descartar()

    def mostrar(self):
        if not self.isVisible():
            pantalla = QApplication.primaryScreen().availableGeometry()
            self.move(pantalla.center().x() - self.width() // 2, pantalla.top() + 12)
            self.show()
            excluir_de_captura(self)

    def refrescar(self):
        g = self.g
        e = g.estado
        self.texto.setText(tiempo(g.segundos()))
        if e == 'grabando':
            self.punto.setStyleSheet(f'color: {ROJO};')
            self.detalle.setText(f'Clip {g.numero}')
            self.b_pausa.setText(I_PAUSA)
            self.b_pausa.setStyleSheet('')
            if self.latido.state() != QPropertyAnimation.Running:
                self.latido.start()
        else:
            self.latido.stop()
            self.efecto.setOpacity(1.0)
            if e == 'pausa':
                self.punto.setStyleSheet(f'color: {AMBAR};')
                self.detalle.setText(f'En pausa · {g.atajo} sigue')
                self.b_pausa.setText(I_GRABAR)
                self.b_pausa.setStyleSheet(f'color: {ROJO};')
            elif e == 'ocupado':
                self.detalle.setText('…')
        for b in (self.b_pausa, self.b_guardar, self.b_cancelar):
            b.setEnabled(e in ('grabando', 'pausa'))

    def mostrar_union(self, fraccion, texto):
        self.punto.setStyleSheet(f'color: {GRIS};')
        self.texto.setText(f'{fraccion:.0%}')
        self.detalle.setText(texto)

    # se puede mover arrastrandola
    def mousePressEvent(self, e):
        self.arrastre = e.globalPosition().toPoint() - self.pos()

    def mouseMoveEvent(self, e):
        if self.arrastre is not None:
            self.move(e.globalPosition().toPoint() - self.arrastre)

    def mouseReleaseEvent(self, e):
        self.arrastre = None


# ---------------------------------------------------------------- "Tu video esta listo"
class VideoListo(QWidget):
    def __init__(self):
        super().__init__(None, Qt.WindowStaysOnTopHint)
        self.setWindowTitle('Tu video está listo')
        self.setFixedWidth(500)
        self.ruta = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(10)
        titulo = QLabel(f'<span style="color:{VERDE}">●</span>&nbsp; Tu video está listo')
        titulo.setObjectName('cabeza')
        self.nombre = QLabel()
        self.nombre.setObjectName('nombre')
        self.nombre.setWordWrap(True)
        self.datos = QLabel()
        self.datos.setObjectName('sub')
        self.datos.setWordWrap(True)
        lay.addWidget(titulo)
        lay.addWidget(self.nombre)
        lay.addWidget(self.datos)
        fila = QHBoxLayout()
        self.b_copiar = QPushButton('Copiar')
        self.b_copiar.setObjectName('principal')
        self.b_copiar.setToolTip('Para pegarlo en WhatsApp, Discord, un correo o una carpeta (Ctrl+V)')
        self.b_copiar.clicked.connect(self.copiar)
        b_guardar = QPushButton('Guardar como…')
        b_guardar.clicked.connect(self.guardar_como)
        b_abrir = QPushButton('Abrir')
        b_abrir.clicked.connect(lambda: os.startfile(self.ruta))
        b_carpeta = QPushButton('Ver en carpeta')
        b_carpeta.clicked.connect(lambda: __import__('subprocess').Popen(['explorer', '/select,', self.ruta]))
        for b in (self.b_copiar, b_guardar, b_abrir, b_carpeta):
            fila.addWidget(b)
        lay.addLayout(fila)

    def mostrar(self, ruta):
        self.ruta = ruta
        p = Path(ruta)
        self.nombre.setText(p.name)
        mb = p.stat().st_size / 1e6
        self.datos.setText(f'{tiempo(motor.duracion(p))} · {mb:.1f} MB · guardado en {p.parent}')
        self.b_copiar.setText('Copiar')
        self.adjustSize()
        pantalla = QApplication.primaryScreen().availableGeometry()
        self.move(pantalla.right() - self.width() - 24, pantalla.bottom() - self.height() - 24)
        self.show()
        self.raise_()
        self.activateWindow()

    def copiar(self):
        datos = QMimeData()
        datos.setUrls([QUrl.fromLocalFile(self.ruta)])  # Windows lo recibe como un archivo copiado
        QApplication.clipboard().setMimeData(datos)
        self.b_copiar.setText('Copiado ✓')

    def guardar_como(self):
        destino, _ = QFileDialog.getSaveFileName(self, 'Guardar video como', self.ruta, 'Video MP4 (*.mp4)')
        if destino and Path(destino) != Path(self.ruta):
            shutil.move(self.ruta, destino)
            self.mostrar(destino)


# ---------------------------------------------------------------- panel de ajustes
class Panel(QWidget):
    def __init__(self, g, reservar_atajos):
        super().__init__()
        self.g, self.reservar_atajos = g, reservar_atajos
        self.setWindowTitle(APP)
        self.setFixedWidth(500)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(26, 22, 26, 20)
        lay.setSpacing(12)
        cabeza = QLabel(f'<span style="color:{ROJO}">●</span>&nbsp; Grabador de Pantalla')
        cabeza.setObjectName('cabeza')
        lay.addWidget(cabeza)
        self.guia = QLabel()
        self.guia.setObjectName('guia')
        self.guia.setWordWrap(True)
        lay.addWidget(self.guia)
        self.pendiente = QLabel()
        self.pendiente.setObjectName('aviso')
        self.pendiente.setWordWrap(True)
        self.pendiente.linkActivated.connect(self.enlace)
        lay.addWidget(self.pendiente)

        lay.addWidget(self._titulo('Atajo'))
        self.grupo = QButtonGroup(self)
        fila = QHBoxLayout()
        for nombre in ATAJOS:
            r = QRadioButton(nombre)
            r.setChecked(g.atajo == nombre)
            r.toggled.connect(lambda on, n=nombre: on and self.cambiar_atajo(n))
            self.grupo.addButton(r)
            fila.addWidget(r)
        lay.addLayout(fila)
        self.nota_atajo = QLabel()
        self.nota_atajo.setObjectName('sub')
        self.nota_atajo.setWordWrap(True)
        lay.addWidget(self.nota_atajo)

        lay.addWidget(self._titulo('Sonido'))
        self.c_pc = QCheckBox('Sonido de la PC (lo que oyes: videos, juegos, música)')
        self.c_pc.setChecked(g.ajustes['audio_pc'])
        self.c_pc.toggled.connect(lambda v: self.poner('audio_pc', v))
        self.c_mic = QCheckBox('Mi micrófono')
        self.c_mic.setChecked(g.ajustes['microfono'])
        self.c_mic.toggled.connect(lambda v: self.poner('microfono', v))
        self.mics = QComboBox()
        try:
            nombres = motor.dispositivos_mic()
        except Exception:
            nombres = []
        self.mics.addItem('Micrófono predeterminado de Windows', None)
        for n in nombres:
            self.mics.addItem(n, n)
        i = self.mics.findData(g.ajustes.get('nombre_mic'))
        self.mics.setCurrentIndex(max(i, 0))
        self.mics.currentIndexChanged.connect(lambda: self.poner('nombre_mic', self.mics.currentData()))
        lay.addWidget(self.c_pc)
        fila = QHBoxLayout()
        fila.addWidget(self.c_mic)
        fila.addWidget(self.mics, 1)
        lay.addLayout(fila)

        lay.addWidget(self._titulo('Video'))
        fila = QHBoxLayout()
        self.fps = QComboBox()
        self.fps.addItem('30 fps · recomendado', 30)
        self.fps.addItem('60 fps · más fluido, pesa el doble', 60)
        self.fps.setCurrentIndex(0 if g.ajustes['fps'] == 30 else 1)
        self.fps.currentIndexChanged.connect(self.cambiar_fps)
        self.c_barra = QCheckBox('Mostrar la barra mientras grabo (no sale en el video)')
        self.c_barra.setChecked(g.ajustes['barra'])
        self.c_barra.toggled.connect(lambda v: self.poner('barra', v))
        fila.addWidget(self.fps)
        fila.addStretch(1)
        lay.addLayout(fila)
        lay.addWidget(self.c_barra)

        lay.addWidget(self._titulo('Dónde se guardan'))
        fila = QHBoxLayout()
        self.carpeta = QLabel(g.ajustes['carpeta'])
        self.carpeta.setObjectName('sub')
        b = QPushButton('Cambiar…')
        b.clicked.connect(self.elegir_carpeta)
        b2 = QPushButton('Abrir')
        b2.clicked.connect(lambda: (Path(g.ajustes['carpeta']).mkdir(parents=True, exist_ok=True),
                                    QDesktopServices.openUrl(QUrl.fromLocalFile(g.ajustes['carpeta']))))
        fila.addWidget(self.carpeta, 1)
        fila.addWidget(b)
        fila.addWidget(b2)
        lay.addLayout(fila)
        self.estado = QLabel()
        self.estado.setObjectName('pie')
        lay.addWidget(self.estado)
        g.cambio.connect(self.refrescar)
        g.aviso.connect(lambda t, c: self.estado.setText(t))
        self.refrescar()

    def _titulo(self, texto):
        l = QLabel(texto.upper())
        l.setObjectName('seccion')
        return l

    def poner(self, clave, valor):
        self.g.ajustes[clave] = valor
        self.g.guardar()

    def cambiar_atajo(self, nombre):
        self.poner('atajo', nombre)
        self.reservar_atajos()
        self.refrescar()

    def cambiar_fps(self):
        self.poner('fps', self.fps.currentData())
        self.g.ajustes['codificador'] = None  # se vuelve a probar con los fps nuevos
        if self.g.estado == 'libre':
            self.g.estado = 'preparando'
            self.g.preparar()

    def elegir_carpeta(self):
        d = QFileDialog.getExistingDirectory(self, 'Carpeta para los videos', self.g.ajustes['carpeta'])
        if d:
            self.poner('carpeta', d)
            self.carpeta.setText(d)

    def enlace(self, cual):
        if cual == 'unir':
            self.g.terminar()
        elif cual == 'descartar' and QMessageBox.question(self, APP, '¿Borrar esos clips?') == QMessageBox.Yes:
            self.g.descartar()

    def refrescar(self):
        g, a = self.g, self.g.atajo
        self.guia.setText(f'<b>{a}</b> empieza a grabar, pausa y sigue. Cada tramo es un clip.<br>'
                          f'<b>{a.replace("J", "Shift+J")}</b> termina y une todos los clips en un solo MP4.')
        for r in self.grupo.buttons():  # marca el atajo que funciona de verdad
            r.blockSignals(True)
            r.setChecked(r.text() == a)
            r.blockSignals(False)
        preferido = g.ajustes['atajo']
        self.nota_atajo.setVisible(preferido != a)
        self.nota_atajo.setText(f'{preferido} lo usa otro programa de esta PC, así que uso {a}. Si cierras ese '
                                f'programa, vuelve a elegir {preferido} aquí.')
        pend = g.clips_pendientes() if g.estado in ('libre', 'preparando') else 0
        self.pendiente.setVisible(bool(pend))
        if pend:
            self.pendiente.setText(f'Tienes una grabación sin terminar ({pend} clip(s)). '
                                   f'<a href="unir">Unir y guardar</a> · <a href="descartar">Descartar</a>')
        cod = g.ajustes.get('codificador') or ''
        tarjeta = {'h264_nvenc': 'tarjeta NVIDIA', 'h264_qsv': 'gráficos Intel', 'h264_amf': 'tarjeta AMD',
                   'libx264': 'procesador'}.get(cod, '')
        textos = {'preparando': 'Preparando…', 'libre': f'Listo · graba con la {tarjeta}' if tarjeta else 'Listo',
                  'grabando': 'Grabando…', 'pausa': 'En pausa', 'ocupado': '…', 'uniendo': 'Uniendo los clips…'}
        self.estado.setText(textos.get(g.estado, ''))

    def abrir(self):
        self.refrescar()
        self.show()
        self.raise_()
        self.activateWindow()


class FiltroTeclas(QAbstractNativeEventFilter):
    def __init__(self, al_pulsar):
        super().__init__()
        self.al_pulsar = al_pulsar
        self.ultima = 0.0

    def nativeEventFilter(self, tipo, mensaje):
        if bytes(tipo) in (b'windows_generic_MSG', b'windows_dispatcher_MSG'):
            from ctypes import wintypes
            msg = wintypes.MSG.from_address(int(mensaje))
            if msg.message == WM_HOTKEY:
                if time.time() - self.ultima > 0.35:  # un toque = una accion, aunque la tecla rebote
                    self.ultima = time.time()
                    self.al_pulsar(msg.wParam)
                return True, 0
        return False, 0



def _marca_svg():
    """La palomita blanca de las casillas (Qt solo la dibuja desde un archivo de imagen)."""
    ruta = motor.DATOS / 'marca.svg'
    try:
        motor.DATOS.mkdir(parents=True, exist_ok=True)
        ruta.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 18 18"><path d="M4.5 9.5l3 3 6-7" '
                        'fill="none" stroke="white" stroke-width="2.2" stroke-linecap="round" '
                        'stroke-linejoin="round"/></svg>', encoding='utf-8')
    except OSError:
        pass
    return ruta.as_posix()


MARCA = _marca_svg()
PUNTO = (motor.DATOS / 'punto.svg').as_posix()
try:
    Path(PUNTO).write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16"><circle cx="8" cy="8" r="3.2" '
                           'fill="white"/></svg>', encoding='utf-8')
except OSError:
    pass
ESTILO = f"""
* {{ font-family: 'Segoe UI Variable Text', 'Segoe UI'; font-size: 10pt; color: #f2f2f3; }}
QWidget {{ background: #141416; }}
QLabel#cabeza {{ font-size: 16pt; font-weight: 600; font-family: 'Segoe UI Variable Display', 'Segoe UI'; }}
QLabel#guia {{ color: #d0d0d4; line-height: 140%; }}
QLabel#sub, QLabel#pie {{ color: {GRIS}; }}
QLabel#nombre {{ font-weight: 600; }}
QLabel#seccion {{ color: #6e6e75; font-size: 8pt; font-weight: 600; letter-spacing: 1px; padding-top: 6px; }}
QLabel#aviso {{ background: #1c1c1f; border-left: 3px solid {AMBAR}; border-radius: 8px; padding: 10px 12px; }}
QLabel#aviso a {{ color: {ROJO}; }}
QPushButton {{ background: #26262a; border: 1px solid #33333a; border-radius: 9px; padding: 7px 13px; }}
QPushButton:hover {{ background: #2e2e33; }}
QPushButton:pressed {{ background: #222225; padding-top: 8px; padding-bottom: 6px; }}
QPushButton#principal {{ background: {ROJO}; border: none; font-weight: 600; }}
QPushButton#principal:hover {{ background: #ff5566; }}
QCheckBox, QRadioButton {{ spacing: 8px; background: transparent; }}
QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 5px; border: 1px solid #55555c; background: #1c1c1f; }}
QCheckBox::indicator:checked {{ background: {ROJO}; border-color: {ROJO}; image: url({MARCA}); }}
QRadioButton::indicator {{ width: 16px; height: 16px; border-radius: 9px; border: 1px solid #55555c; background: #1c1c1f; }}
QRadioButton::indicator:checked {{ background: {ROJO}; border-color: {ROJO}; image: url({PUNTO}); }}
QComboBox {{ background: #26262a; border: 1px solid #33333a; border-radius: 9px; padding: 6px 10px; }}
QComboBox QAbstractItemView {{ background: #1c1c1f; border: 1px solid #33333a; selection-background-color: #2e2e33; }}
QFrame#barra {{ background: rgba(20, 20, 22, 235); border: 1px solid #34343a; border-radius: 23px; }}
QFrame#barra QLabel {{ background: transparent; }}
QLabel#punto {{ font-size: 13pt; }}
QLabel#reloj {{ font-weight: 600; font-size: 11pt; font-family: 'Segoe UI Variable Display', 'Segoe UI'; }}
QLabel#detalleBarra {{ color: {GRIS}; font-size: 9pt; }}
QPushButton#icono {{ background: transparent; border: none; border-radius: 16px; padding: 0;
    font-family: {ICONOS}; font-size: 11pt; color: #d0d0d4; }}
QPushButton#icono:hover {{ background: #2e2e33; color: white; }}
QPushButton#icono:pressed {{ background: #3a3a40; }}
QPushButton#icono:disabled {{ color: #4a4a50; }}
QMenu {{ background: #1c1c1f; border: 1px solid #33333a; padding: 4px; }}
QMenu::item {{ padding: 6px 22px; border-radius: 6px; }}
QMenu::item:selected {{ background: #2e2e33; }}
QToolTip {{ background: #26262a; color: #f2f2f3; border: 1px solid #33333a; padding: 4px 8px; }}
"""


def reservar_atajos(g):
    """Reserva el atajo preferido (grabar/pausar + terminar). Si otro programa ya lo usa, prueba el otro.
    Devuelve el que quedo activo, o None si ninguno."""
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
    user32.UnregisterHotKey(None, ID_GRABAR)
    user32.UnregisterHotKey(None, ID_TERMINAR)
    preferido = g.ajustes['atajo']
    for nombre in [preferido] + [n for n in ATAJOS if n != preferido]:
        mod_g, mod_t = ATAJOS[nombre]
        if user32.RegisterHotKey(None, ID_GRABAR, mod_g | MOD_NOREPEAT, ord('J')):
            if user32.RegisterHotKey(None, ID_TERMINAR, mod_t | MOD_NOREPEAT, ord('J')):
                g.atajo = nombre
                if nombre != preferido:
                    motor.registrar(f'{preferido} lo usa otro programa: uso {nombre}')
                return nombre
            user32.UnregisterHotKey(None, ID_GRABAR)
    motor.registrar('no pude reservar ningun atajo')
    return None


def error_inesperado(tipo, valor, rastro):
    motor.registrar(''.join(traceback.format_exception(tipo, valor, rastro)))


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
    """GrabadorPantalla.exe --autoprueba : graba 2 clips de 2 s, los une y revisa el MP4. 0 = bien."""
    import tempfile
    sesion = Path(tempfile.mkdtemp(prefix='grabador_prueba_'))
    try:
        listo = motor.preparar_ffmpeg()
        cod = motor.elegir_codificador(30) if listo else None
        print('ffmpeg:', 'OK' if listo else 'FALLA', '| codificador:', cod)
        if not cod:
            return 1
        import winsound
        for n in (1, 2):
            c = motor.Clip(n, {'codificador': cod, 'fps': 30, 'calidad': 23, 'audio_pc': True}, sesion)
            c.empezar()
            if n == 1:
                time.sleep(0.5)
                winsound.Beep(880, 300)  # un pitido corto: el audio de la PC tiene que captarlo
                time.sleep(1.2)
            else:
                time.sleep(2)
            print(f'clip {n}:', c.terminar()[0])
        raw = sesion / 'clip_001_pc.raw'
        pico = max(abs(int.from_bytes(raw.read_bytes()[i:i + 2], 'little', signed=True))
                   for i in range(0, raw.stat().st_size, 2)) if raw.exists() and raw.stat().st_size else 0
        print(f'audio de la PC: pico {pico} de 32767:', 'OK' if pico > 300 else 'FALLO (no se oyó el pitido)')
        final = motor.unir(sesion / 'prueba.mp4', sesion)
        r = motor.correr([motor.herramienta('ffprobe'), '-v', 'error', '-show_entries',
                          'stream=codec_type,pix_fmt', '-of', 'csv=p=0', final])
        dur = motor.duracion(final)
        bien = 3.5 < dur < 5.5 and 'video,yuv420p' in r.stdout and 'audio' in r.stdout and pico > 300
        print(f'MP4: {dur:.1f} s, pistas: {r.stdout.split()}:', 'OK' if bien else 'FALLO')
        return 0 if bien else 1
    finally:
        shutil.rmtree(sesion, ignore_errors=True)


def main():
    if '--autoprueba' in sys.argv:
        sys.exit(autoprueba())
    sys.excepthook = error_inesperado
    threading.excepthook = lambda a: motor.registrar(''.join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback)))
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('QueSeVea.GrabadorPantalla')
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName(APP)
    app.setStyle('Fusion')
    app.setStyleSheet(ESTILO)
    if (RECURSOS / 'icono.ico').exists():
        app.setWindowIcon(QIcon(str(RECURSOS / 'icono.ico')))
    if avisar_a_la_instancia('panel'):  # ya estaba corriendo: que abra su panel
        return

    g = Grabador()
    barra = Barra(g)
    listo = VideoListo()

    def reservar():
        preferido = g.ajustes['atajo']
        activo = reservar_atajos(g)
        if activo is None:
            QMessageBox.warning(None, APP, 'Otros programas ya usan Ctrl+J y Ctrl+Alt+J. Cierra el que los use '
                                           'y vuelve a abrir el Grabador.')
        elif activo != preferido:
            bandeja.showMessage(APP, f'Otro programa de esta PC ya usa {preferido}. El Grabador usa {activo} '
                                     f'(y {activo.replace("J", "Shift+J")} para terminar).', QSystemTrayIcon.Information, 9000)
        al_cambiar_ref[0]()

    al_cambiar_ref = [lambda: None]
    panel = Panel(g, lambda: reservar())
    filtro = FiltroTeclas(lambda ident: g.alternar() if ident == ID_GRABAR else g.terminar())
    app.installNativeEventFilter(filtro)

    bandeja = QSystemTrayIcon(icono_estado('libre'))
    menu = QMenu()
    a_grabar = QAction('Grabar / pausar')
    a_grabar.triggered.connect(g.alternar)
    a_terminar = QAction('Terminar y guardar MP4')
    a_terminar.triggered.connect(g.terminar)
    a_mic = QAction('Grabar mi micrófono', checkable=True)
    a_mic.setChecked(g.ajustes['microfono'])
    a_mic.toggled.connect(lambda v: (panel.c_mic.setChecked(v)))
    panel.c_mic.toggled.connect(a_mic.setChecked)
    a_panel = QAction('Ajustes…')
    a_panel.triggered.connect(panel.abrir)
    a_carpeta = QAction('Abrir carpeta de videos')
    a_carpeta.triggered.connect(lambda: (Path(g.ajustes['carpeta']).mkdir(parents=True, exist_ok=True),
                                         os.startfile(g.ajustes['carpeta'])))
    a_salir = QAction('Salir')

    def salir():
        if g.estado in ('grabando', 'ocupado'):
            g.alternar()  # pausa: el clip queda guardado y se ofrece unirlo la proxima vez
            QTimer.singleShot(1500, app.quit)
        else:
            app.quit()
    a_salir.triggered.connect(salir)
    for a in (a_grabar, a_terminar, None, a_mic, a_panel, a_carpeta, None, a_salir):
        menu.addSeparator() if a is None else menu.addAction(a)
    bandeja.setContextMenu(menu)
    bandeja.activated.connect(lambda motivo: panel.abrir() if motivo == QSystemTrayIcon.Trigger else None)
    bandeja.show()

    def al_cambiar():
        e = g.estado
        bandeja.setIcon(icono_estado(e if e in ('grabando', 'pausa') else 'libre'))
        atajo = g.atajo
        a_grabar.setText(('Pausar' if e == 'grabando' else 'Seguir grabando' if e == 'pausa' else 'Grabar')
                         + f'\t{atajo}')
        a_terminar.setText(f'Terminar y guardar MP4\t{atajo.replace("J", "Shift+J")}')
        a_terminar.setEnabled(e in ('grabando', 'pausa') or (e == 'libre' and g.clips_pendientes() > 0))
        bandeja.setToolTip({'grabando': 'Grabando…', 'pausa': 'En pausa', 'uniendo': 'Uniendo el video…'}
                           .get(e, f'{APP} · {atajo} para grabar'))
        if e in ('grabando', 'pausa', 'ocupado', 'uniendo') and g.ajustes['barra']:
            barra.mostrar()
        elif e in ('libre', 'preparando'):
            barra.hide()
        barra.refrescar()

    g.cambio.connect(al_cambiar)
    al_cambiar_ref[0] = lambda: (al_cambiar(), panel.refrescar())
    reservar()
    g.progreso_union.connect(barra.mostrar_union)
    g.video_listo.connect(listo.mostrar)
    g.error.connect(lambda t: bandeja.showMessage(APP, t, QSystemTrayIcon.Warning, 8000))
    g.aviso.connect(lambda t, c: bandeja.setToolTip(t))

    servidor = QLocalServer()
    QLocalServer.removeServer(SERVIDOR)
    servidor.listen(SERVIDOR)

    def orden():
        s = servidor.nextPendingConnection()
        s.waitForReadyRead(500)
        panel.abrir()
    servidor.newConnection.connect(orden)

    app.aboutToQuit.connect(lambda: g.clip and g.estado == 'grabando' and g.clip.terminar())
    al_cambiar()
    g.preparar()
    if '--fondo' not in sys.argv or g.clips_pendientes():
        panel.abrir()
    elif not motor.AJUSTES.exists():
        bandeja.showMessage(APP, f'Listo. {g.atajo} para grabar la pantalla.', QSystemTrayIcon.Information, 5000)
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
