"""Musica a Apple Music - sueltas tus archivos de audio o video y salen en MP3 con titulo, artista y portada,
directo a tu biblioteca de Apple Music (que los sube a tu nube para el iPhone).

Se abre con pythonw (sin consola). Ctrl+O elige archivos. Tambien acepta archivos soltados sobre el icono.
"""
import itertools
import os
import sys
import traceback
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QObject, QPropertyAnimation, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QKeySequence, QPainter, QPainterPath, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QFrame, QGraphicsOpacityEffect,
                               QHBoxLayout, QLabel, QMainWindow, QMessageBox, QProgressBar,
                               QPushButton, QScrollArea, QVBoxLayout, QWidget)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import motor  # noqa: E402

APP, VERSION = motor.APP, motor.VERSION
ROJO, VERDE, GRIS = '#fa2d48', '#30d158', '#8e8e93'
ICONOS = "'Segoe Fluent Icons', 'Segoe MDL2 Assets'"  # fuente de iconos de Windows 10 y 11
QUITAR, CARPETA_ICONO, REINTENTAR = '\uE711', '\uE8B7', '\uE72C'  # cerrar, carpeta, reintentar


# ---------------------------------------------------------------- trabajo en segundo plano
class Trabajador(QObject):
    """Procesa la cola de una en una y, al vaciarse,
    manda a Apple Music todo lo nuevo de una sola vez."""
    herramientas = Signal(str, bool)       # texto, listas
    progreso = Signal(int, float, str)     # id, fraccion, texto
    terminado = Signal(int, dict)          # id, resultado de motor.procesar
    fallo = Signal(int, str)               # id, mensaje
    apple = Signal(list, bool, str)        # ids, ok, mensaje

    def __init__(self):
        super().__init__()
        self.cola, self.para_apple = [], []
        self.calidad, self.con_apple = '320', True
        self.listas = False
        self.cancelar = False

    def preparar(self):
        try:
            faltan = motor.preparar_herramientas(lambda t, f: self.herramientas.emit(f'{t} {f:.0%}', False))
            if faltan:
                self.herramientas.emit('Faltan herramientas: ' + ', '.join(faltan) + ' (revisa tu internet).', False)
                return
            self.listas = True
            self.herramientas.emit('Listo', True)
        except Exception as e:  # sin internet la primera vez: se reintenta al convertir
            motor.registrar('preparar: ' + traceback.format_exc())
            self.herramientas.emit(f'No se pudieron preparar las herramientas: {e}', False)

    def trabajar(self):
        if not self.listas:
            self.preparar()
        while self.cola:
            ident, entrada = self.cola.pop(0)
            self.cancelar = False
            try:
                r = motor.procesar(entrada, self.calidad, aviso=lambda f, t, i=ident: self.progreso.emit(i, f, t),
                                   detener=lambda: self.cancelar)
                if not r['repetida'] and self.con_apple:
                    self.para_apple.append((ident, r['ruta']))
                self.terminado.emit(ident, r)
            except InterruptedError:
                self.fallo.emit(ident, 'Cancelado')
            except Exception as e:
                motor.registrar(f'{entrada}: ' + traceback.format_exc())
                self.fallo.emit(ident, str(e) or e.__class__.__name__)
        if self.con_apple and self.para_apple:
            tanda, self.para_apple = self.para_apple, []
            ids = [i for i, _ in tanda]
            try:
                ok, msg = motor.agregar_a_apple_music([r for _, r in tanda],
                                                      lambda t: self.progreso.emit(-1, 0, t))
            except Exception as e:
                motor.registrar('apple: ' + traceback.format_exc())
                ok, msg = False, f'No se pudo agregar a Apple Music: {e}'
            if not ok:
                self.para_apple = tanda + self.para_apple  # quedan pendientes para el boton "Reintentar"
            self.apple.emit(ids, ok, msg)


class Hilo(QThread):
    def __init__(self, funcion):
        super().__init__()
        self.funcion = funcion

    def run(self):
        self.funcion()


# ---------------------------------------------------------------- una fila de la lista
def portada_redonda(datos_jpg, lado=52):
    pix = QPixmap()
    if not datos_jpg or not pix.loadFromData(datos_jpg):
        pix = QPixmap(lado, lado)
        pix.fill(QColor('#2c2c30'))
        p = QPainter(pix)
        p.setPen(QColor(GRIS))
        f = p.font()
        f.setPointSize(18)
        p.setFont(f)
        p.drawText(pix.rect(), Qt.AlignCenter, '♪')
        p.end()
    pix = pix.scaled(lado * 2, lado * 2, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    salida = QPixmap(lado * 2, lado * 2)
    salida.fill(Qt.transparent)
    p = QPainter(salida)
    p.setRenderHint(QPainter.Antialiasing)
    camino = QPainterPath()
    camino.addRoundedRect(0, 0, lado * 2, lado * 2, 12, 12)
    p.setClipPath(camino)
    p.drawPixmap(0, 0, pix)
    p.end()
    salida.setDevicePixelRatio(2)
    return salida


class Fila(QFrame):
    reintentar = Signal(int)
    quitar = Signal(int)

    def __init__(self, ident, entrada, titulo=''):
        super().__init__()
        self.ident, self.entrada, self.ruta, self.estado = ident, entrada, '', 'pendiente'
        self.setObjectName('fila')
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(12)
        self.portada = QLabel()
        self.portada.setFixedSize(52, 52)
        self.portada.setPixmap(portada_redonda(None))
        lay.addWidget(self.portada)
        textos = QVBoxLayout()
        textos.setSpacing(3)
        self.titulo = QLabel(titulo or self.nombre_corto(entrada))
        self.titulo.setObjectName('titulo')
        self.detalle = QLabel('En espera')
        self.detalle.setObjectName('detalle')
        self.barra = QProgressBar()
        self.barra.setRange(0, 1000)
        self.barra.setTextVisible(False)
        self.barra.setFixedHeight(3)
        textos.addWidget(self.titulo)
        textos.addWidget(self.detalle)
        textos.addWidget(self.barra)
        lay.addLayout(textos, 1)
        self.boton = QPushButton(QUITAR)
        self.boton.setObjectName('mini')
        self.boton.setToolTip('Quitar de la lista')
        self.boton.setFixedSize(30, 30)
        self.boton.clicked.connect(self.accion)
        lay.addWidget(self.boton)
        # entrada suave (180 ms, ease-out): la fila aparece, no "salta"
        efecto = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(efecto)
        self.anim = QPropertyAnimation(efecto, b'opacity', self)
        self.anim.setDuration(180)
        self.anim.setStartValue(0.0)
        self.anim.setEndValue(1.0)
        self.anim.setEasingCurve(QEasingCurve.OutCubic)
        self.anim.finished.connect(lambda: self.setGraphicsEffect(None))  # sin efecto: se dibuja mas nitido
        self.anim.start()

    @staticmethod
    def nombre_corto(entrada):
        return Path(entrada).name

    def accion(self):
        if self.estado == 'error':
            self.reintentar.emit(self.ident)
        elif self.estado in ('listo', 'apple', 'repetida') and self.ruta:
            os.startfile(Path(self.ruta).parent) if sys.platform == 'win32' else None
        else:
            self.quitar.emit(self.ident)

    def poner(self, estado, texto, fraccion=None, color=None):
        self.estado = estado
        self.detalle.setText(texto)
        self.detalle.setStyleSheet(f'color: {color};' if color else '')
        if fraccion is not None:
            self.barra.setValue(int(fraccion * 1000))
        self.barra.setVisible(estado == 'trabajando')
        iconos = {'error': (REINTENTAR, 'Reintentar'), 'listo': (CARPETA_ICONO, 'Mostrar en la carpeta'),
                  'apple': (CARPETA_ICONO, 'Mostrar en la carpeta'), 'repetida': (CARPETA_ICONO, 'Mostrar en la carpeta')}
        icono, ayuda = iconos.get(estado, (QUITAR, 'Quitar de la lista'))
        self.boton.setText(icono)
        self.boton.setToolTip(ayuda)
        self.boton.setEnabled(estado != 'trabajando')


# ---------------------------------------------------------------- ventana
class Ventana(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP)
        self.setMinimumSize(640, 560)
        self.resize(760, 720)
        self.setAcceptDrops(True)
        self.ids = itertools.count(1)
        self.filas = {}
        self.ajustes = motor.leer_json(motor.AJUSTES, {'calidad': '320', 'apple': True})

        central = QWidget()
        self.setCentralWidget(central)
        raiz = QVBoxLayout(central)
        raiz.setContentsMargins(24, 22, 24, 16)
        raiz.setSpacing(14)

        cabeza = QLabel(f'<span style="color:{ROJO}">♪</span>&nbsp; Música a Apple Music')
        cabeza.setObjectName('cabeza')
        sub = QLabel('Tu beat, el demo de un amigo, tu banda en vivo: si la canción es tuya o te dieron permiso, '
                     'suéltala aquí. Sale con título, artista y portada, directo a tu Apple Music.')
        sub.setObjectName('sub')
        sub.setWordWrap(True)
        raiz.addWidget(cabeza)
        raiz.addWidget(sub)

        fila_botones = QHBoxLayout()
        fila_botones.setSpacing(10)
        self.b_archivos = QPushButton('Elegir archivos…')
        self.b_archivos.setObjectName('principal')
        self.b_archivos.setToolTip('Elegir archivos de audio o video (Ctrl+O)')
        self.b_archivos.clicked.connect(self.elegir_archivos)
        self.c_apple = QCheckBox('Agregar a Apple Music')
        self.c_apple.setChecked(self.ajustes.get('apple', True))
        self.c_apple.setToolTip('Al terminar, las pone en tu biblioteca de Apple Music.\n'
                                'Con "Sincronizar biblioteca" activado, aparecen en tu iPhone.')
        self.c_apple.toggled.connect(self.guardar_ajustes)
        self.calidad = QComboBox()
        self.calidad.addItem('320 kbps · máxima', '320')
        self.calidad.addItem('V0 · ~245 kbps, más ligero', 'v0')
        self.calidad.setCurrentIndex(0 if self.ajustes.get('calidad', '320') == '320' else 1)
        self.calidad.currentIndexChanged.connect(self.guardar_ajustes)
        fila_botones.addWidget(self.b_archivos)
        fila_botones.addWidget(self.c_apple)
        fila_botones.addStretch(1)
        fila_botones.addWidget(self.calidad)
        raiz.addLayout(fila_botones)

        self.aviso = QLabel()  # franja para avisos de Apple Music o de canciones a medias
        self.aviso.setObjectName('aviso')
        self.aviso.setWordWrap(True)
        self.aviso.setOpenExternalLinks(False)
        self.aviso.linkActivated.connect(self.enlace_aviso)
        self.aviso.hide()
        raiz.addWidget(self.aviso)

        self.vacio = QLabel('Suelta aquí tu canción')
        self.vacio.setObjectName('vacio')
        self.vacio.setAlignment(Qt.AlignCenter)
        self.lista_w = QWidget()
        self.lista = QVBoxLayout(self.lista_w)
        self.lista.setContentsMargins(0, 0, 0, 0)
        self.lista.setSpacing(8)
        self.lista.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.lista_w)
        scroll.setFrameShape(QFrame.NoFrame)
        raiz.addWidget(self.vacio, 1)
        raiz.addWidget(scroll, 1)
        self.scroll = scroll
        scroll.hide()

        pie = QHBoxLayout()
        self.estado = QLabel('Preparando herramientas…')
        self.estado.setObjectName('pie')
        b_carpeta = QPushButton('Abrir carpeta')
        b_carpeta.setObjectName('enlace')
        b_carpeta.clicked.connect(lambda: (motor.CARPETA.mkdir(parents=True, exist_ok=True),
                                           QDesktopServices.openUrl(QUrl.fromLocalFile(str(motor.CARPETA)))))
        b_limpiar = QPushButton('Limpiar terminadas')
        b_limpiar.setObjectName('enlace')
        b_limpiar.clicked.connect(self.limpiar)
        pie.addWidget(self.estado, 1)
        pie.addWidget(b_limpiar)
        pie.addWidget(b_carpeta)
        raiz.addLayout(pie)

        QShortcut(QKeySequence('Ctrl+O'), self, self.elegir_archivos)

        self.trabajador = Trabajador()
        self.trabajador.herramientas.connect(self.herramientas_cambio)
        self.trabajador.progreso.connect(self.en_progreso)
        self.trabajador.terminado.connect(self.en_terminado)
        self.trabajador.fallo.connect(self.en_fallo)
        self.trabajador.apple.connect(self.en_apple)
        self.hilo = None
        self.hilo_preparar = Hilo(self.trabajador.preparar)
        self.hilo_preparar.start()
        QTimer.singleShot(0, self.recuperar)

    # --- entradas
    def elegir_archivos(self):
        filtro = 'Audio y video (' + ' '.join(f'*{e}' for e in sorted(motor.EXT_MEDIOS)) + ');;Todos (*)'
        archivos, _ = QFileDialog.getOpenFileNames(self, 'Elige canciones o videos', str(Path.home()), filtro)
        if archivos:
            self.agregar(archivos)

    def agregar(self, entradas, titulos=None, al_principio=False):
        nuevas = []
        for n, entrada in enumerate(entradas):
            p = Path(entrada)
            if p.is_dir():  # una carpeta: todo lo que tenga sonido dentro
                self.agregar(sorted(str(f) for f in p.rglob('*') if f.suffix.lower() in motor.EXT_MEDIOS))
                continue
            ident = next(self.ids)
            fila = Fila(ident, entrada, (titulos or {}).get(n, ''))
            fila.reintentar.connect(self.reintentar)
            fila.quitar.connect(self.quitar)
            self.filas[ident] = fila
            self.lista.insertWidget(self.lista.count() - 1, fila)
            nuevas.append((ident, entrada))
        if not nuevas:
            return
        self.vacio.hide()
        self.scroll.show()
        if al_principio:
            self.trabajador.cola[:0] = nuevas
        else:
            self.trabajador.cola.extend(nuevas)
        self.guardar_cola()
        self.arrancar()

    def arrancar(self):
        self.trabajador.calidad = self.calidad.currentData()
        self.trabajador.con_apple = self.c_apple.isChecked()
        if self.hilo and self.hilo.isRunning():
            return  # el hilo que ya corre recoge lo nuevo de la cola
        if self.hilo_preparar.isRunning():
            self.hilo_preparar.finished.connect(self.arrancar, Qt.SingleShotConnection)
            return
        self.hilo = Hilo(self.trabajador.trabajar)
        self.hilo.finished.connect(self.hilo_termino)
        self.hilo.start()

    def hilo_termino(self):
        if self.trabajador.cola:  # llego algo justo cuando acababa
            self.arrancar()
        self.guardar_cola()

    # --- señales del trabajador
    def herramientas_cambio(self, texto, listas):
        self.estado.setText(texto)

    def en_progreso(self, ident, fraccion, texto):
        if ident == -1:
            self.estado.setText(texto)
            return
        if ident in self.filas:
            self.filas[ident].poner('trabajando', texto, fraccion)

    def en_terminado(self, ident, r):
        fila = self.filas.get(ident)
        if not fila:
            return
        d = r['datos']
        fila.ruta = r['ruta']
        fila.titulo.setText(d['titulo'])
        fila.portada.setPixmap(portada_redonda(r.get('portada')))
        if r['repetida']:
            fila.poner('repetida', f"{d['artista']} · ya la tenías, no se duplicó", color=GRIS)
        else:
            espera = ' · esperando a Apple Music' if self.c_apple.isChecked() else ''
            fila.poner('listo', f"{d['artista']} · MP3 listo{espera}", color=VERDE if not espera else None)
        self.guardar_cola()

    def en_fallo(self, ident, mensaje):
        if ident in self.filas:
            self.filas[ident].poner('error', mensaje, color=ROJO)
        self.guardar_cola()

    def en_apple(self, ids, ok, mensaje):
        for i in ids:
            fila = self.filas.get(i)
            if fila and ok:
                fila.poner('apple', fila.detalle.text().split(' · ')[0] + ' · en tu Apple Music ✓', color=VERDE)
        if ok:
            self.mostrar_aviso(mensaje, VERDE)
            self.estado.setText('Listo')
        else:
            self.mostrar_aviso(f'{mensaje} &nbsp;<a href="apple">Reintentar</a>', ROJO)
        self.guardar_cola()
        self.activateWindow()

    # --- acciones de las filas
    def reintentar(self, ident):
        fila = self.filas.get(ident)
        if fila:
            fila.poner('pendiente', 'En espera')
            self.trabajador.cola.append((ident, fila.entrada))
            self.arrancar()

    def quitar(self, ident):
        self.trabajador.cola = [c for c in self.trabajador.cola if c[0] != ident]
        fila = self.filas.pop(ident, None)
        if fila:
            fila.deleteLater()
        self.guardar_cola()

    def limpiar(self):
        for ident in [i for i, f in self.filas.items() if f.estado in ('apple', 'repetida') or
                      (f.estado == 'listo' and not self.c_apple.isChecked())]:
            self.quitar(ident)
        if not self.filas:
            self.scroll.hide()
            self.vacio.show()

    def enlace_aviso(self, enlace):
        self.aviso.hide()
        if enlace == 'apple':
            self.trabajador.con_apple = True
            self.arrancar()
        elif enlace == 'seguir':
            pendientes = self.pendientes_guardados
            self.agregar([e['entrada'] for e in pendientes], {n: e.get('titulo', '') for n, e in enumerate(pendientes)})

    def mostrar_aviso(self, html, color):
        # Qt no aplica el color de "a" de la hoja de estilos al texto enriquecido: va en cada enlace
        self.aviso.setText(html.replace('<a href=', f'<a style="color:{ROJO}; font-weight:600; '
                                                   f'text-decoration:none" href='))
        self.aviso.setStyleSheet(f'border-left: 3px solid {color};')
        self.aviso.show()

    # --- autoguardado de la cola
    def guardar_cola(self):
        cola = [{'entrada': f.entrada, 'estado': f.estado, 'titulo': f.titulo.text(), 'ruta': f.ruta}
                for f in self.filas.values() if f.estado not in ('apple', 'repetida')]
        motor.guardar_json(motor.COLA, cola)

    def recuperar(self):
        guardada = motor.leer_json(motor.COLA, [])
        self.pendientes_guardados = [e for e in guardada if e.get('estado') in ('pendiente', 'trabajando', 'error')]
        sin_apple = [e for e in guardada if e.get('estado') == 'listo' and e.get('ruta') and Path(e['ruta']).exists()]
        if sin_apple:
            self.trabajador.para_apple.extend((next(self.ids), e['ruta']) for e in sin_apple)
        if self.pendientes_guardados:
            n = len(self.pendientes_guardados)
            self.mostrar_aviso(('Te quedó una canción' if n == 1 else f'Te quedaron {n} canciones') + ' a medias la última vez. '
                               '<a href="seguir">Seguir con ellas</a>', ROJO)
        elif sin_apple:
            self.mostrar_aviso('Hubo canciones que no llegaron a Apple Music la última vez. '
                               '<a href="apple">Agregarlos ahora</a>', ROJO)

    def guardar_ajustes(self):
        self.ajustes = {'calidad': self.calidad.currentData(), 'apple': self.c_apple.isChecked()}
        motor.guardar_json(motor.AJUSTES, self.ajustes)
        self.trabajador.calidad, self.trabajador.con_apple = self.ajustes['calidad'], self.ajustes['apple']

    # --- arrastrar y soltar
    def resaltar(self, si):
        self.vacio.setProperty('encima', si)
        self.vacio.style().unpolish(self.vacio)
        self.vacio.style().polish(self.vacio)

    def dragEnterEvent(self, e):
        if any(u.isLocalFile() for u in e.mimeData().urls()):
            e.acceptProposedAction()
            self.resaltar(True)

    def dragLeaveEvent(self, e):
        self.resaltar(False)

    def dropEvent(self, e):
        self.resaltar(False)
        archivos = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if archivos:
            e.acceptProposedAction()
            self.agregar(list(dict.fromkeys(archivos)))

    def closeEvent(self, e):
        trabajando = bool(self.trabajador.cola) or (self.hilo is not None and self.hilo.isRunning())
        if trabajando and QMessageBox.question(
                self, APP, 'Todavía hay canciones en proceso. Si cierras, se guardan y podrás seguir '
                           'la próxima vez. ¿Cerrar?') != QMessageBox.Yes:
            e.ignore()
            return
        self.guardar_cola()
        e.accept()

    def terminar_hilos(self, segundos=3):
        """Al cerrar: cancela lo que este en curso y espera un poco. Devuelve True si todo paro."""
        self.trabajador.cancelar = True
        self.trabajador.cola.clear()
        hilos = [h for h in (self.hilo, self.hilo_preparar) if h is not None]
        return all(h.wait(int(segundos * 1000)) for h in hilos)


def _marca_svg():
    """La palomita blanca del checkbox (Qt solo la dibuja desde un archivo de imagen)."""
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
ESTILO = f"""
* {{ font-family: 'Segoe UI Variable Text', 'Segoe UI'; font-size: 10pt; color: #f2f2f3; }}
QMainWindow, QWidget {{ background: #141416; }}
QLabel#cabeza {{ font-size: 19pt; font-weight: 600; font-family: 'Segoe UI Variable Display', 'Segoe UI'; }}
QLabel#sub, QLabel#pie {{ color: {GRIS}; }}
QLabel#vacio {{ color: #b4b4ba; font-size: 15pt; font-weight: 600; border: 2px dashed #3a3a41; border-radius: 16px;
    background: #19191c; }}
QLabel#vacio[encima="true"] {{ border-color: {ROJO}; color: #ffffff; background: #24161a; }}
QLabel#aviso {{ background: #1c1c1f; border-radius: 8px; padding: 10px 12px; }}
QLabel#aviso a {{ color: {ROJO}; }}
QPushButton {{ background: #26262a; border: 1px solid #33333a; border-radius: 9px; padding: 8px 14px; }}
QPushButton:hover {{ background: #2e2e33; }}
QPushButton:pressed {{ background: #222225; padding-top: 9px; padding-bottom: 7px; }}
QPushButton#principal {{ background: {ROJO}; border: none; font-weight: 600; padding: 8px 22px; }}
QPushButton#principal:hover {{ background: #ff4560; }}
QPushButton#principal:pressed {{ background: #e0223c; }}
QPushButton#mini {{ background: transparent; border: none; border-radius: 15px; padding: 0; color: {GRIS};
    font-family: {ICONOS}; font-size: 10pt; }}
QPushButton#mini:hover {{ background: #2c2c30; color: #f2f2f3; }}
QPushButton#enlace {{ background: transparent; border: none; color: {GRIS}; padding: 4px 8px; }}
QPushButton#enlace:hover {{ color: #f2f2f3; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 5px; border: 1px solid #44444b; background: #1c1c1f; }}
QCheckBox::indicator:checked {{ background: {ROJO}; border-color: {ROJO}; image: url("{MARCA}"); }}
QComboBox {{ background: #26262a; border: 1px solid #33333a; border-radius: 9px; padding: 7px 10px; }}
QComboBox QAbstractItemView {{ background: #1c1c1f; border: 1px solid #33333a; selection-background-color: #2e2e33; }}
QFrame#fila {{ background: #1c1c1f; border: 1px solid #242428; border-radius: 12px; }}
QFrame#fila QLabel {{ background: transparent; }}
QLabel#titulo {{ font-weight: 600; }}
QLabel#detalle {{ color: {GRIS}; font-size: 9pt; }}
QProgressBar {{ background: #2c2c30; border: none; border-radius: 1px; }}
QProgressBar::chunk {{ background: {ROJO}; border-radius: 1px; }}
QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 8px; }}
QScrollBar::handle:vertical {{ background: #313136; border-radius: 4px; min-height: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QToolTip {{ background: #26262a; color: #f2f2f3; border: 1px solid #33333a; padding: 4px 8px; }}
"""


def error_inesperado(tipo, valor, rastro):
    """Un fallo se anota y se avisa, pero el programa sigue abierto (la cola esta guardada)."""
    motor.registrar(''.join(traceback.format_exception(tipo, valor, rastro)))
    try:
        QMessageBox.warning(None, APP, f'Algo falló, pero el programa sigue abierto y tu lista está guardada.\n\n'
                                       f'{valor}\n\nDetalle en: {motor.ERRORES}')
    except Exception:
        pass


def autoprueba():
    """--autoprueba : prepara ffmpeg, convierte un tono a una carpeta temporal y revisa el MP3.
    No toca Apple Music. Devuelve 0 si todo salio bien."""
    import tempfile
    from mutagen.id3 import ID3
    from mutagen.mp3 import MP3
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    QApplication(sys.argv[:1])
    faltan = motor.preparar_herramientas()
    print('herramientas:', 'OK' if not faltan else f'faltan {faltan}')
    tmp = tempfile.mkdtemp(prefix='mp3am_prueba_')
    tono = Path(tmp) / 'Prueba - Tono (Official Video).wav'
    motor.correr([motor.ruta_herramienta('ffmpeg'), '-y', '-v', 'error', '-f', 'lavfi', '-i',
                  'sine=frequency=440:duration=3', tono])
    bien = not faltan
    for entrada in [str(tono)]:
        try:
            r = motor.procesar(entrada, carpeta=tmp)
            mp3, tags = MP3(r['ruta']), ID3(r['ruta'])
            ok = mp3.info.bitrate >= 300000 and str(tags.get('TIT2')) == r['datos']['titulo']
            print(f"{Path(r['ruta']).name}: {mp3.info.bitrate // 1000} kbps, portada={'sí' if tags.getall('APIC') else 'no'}:",
                  'OK' if ok else 'FALLO')
            bien &= ok
        except Exception as e:
            print(f'{entrada}: FALLO {e}')
            bien = False
    print('autoprueba:', 'OK' if bien else 'FALLO')
    return 0 if bien else 1


def main():
    if len(sys.argv) >= 2 and sys.argv[1] == '--autoprueba':
        sys.exit(autoprueba())
    sys.excepthook = error_inesperado
    if sys.platform == 'win32':  # icono propio en la barra de tareas (y no el de Python)
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('QueSeVea.MusicaAAppleMusic')
    app = QApplication(sys.argv)
    app.setApplicationName(APP)
    carpeta = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))
    if (carpeta / 'icono.ico').exists():
        app.setWindowIcon(QIcon(str(carpeta / 'icono.ico')))
    app.setStyle('Fusion')
    app.setStyleSheet(ESTILO)
    v = Ventana()
    v.show()
    if len(sys.argv) > 1:  # archivos pasados por "Enviar a" o arrastrados al icono
        v.agregar(sys.argv[1:])
    codigo = app.exec()
    if not v.terminar_hilos():
        os._exit(codigo)  # una conversion larga no debe dejar el programa colgado al cerrar (la lista ya se guardo)
    sys.exit(codigo)


if __name__ == '__main__':
    main()
