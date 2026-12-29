"""Capturas a PDF - contenedor de imagenes con editor y exportacion a PDF.

Pega capturas (Win+Shift+S se añaden solas), carga imagenes o PDFs, pinta, escribe,
tapa, recorta y exporta todo como un PDF. Se abre con pythonw (sin ventana de consola).
Atajos: V mover, B pincel, H marcador, E borrador, T texto, R rectangulo, A flecha,
X tapar, C recortar · Ctrl+V pegar como pagina · Ctrl+Shift+V pegar encima ·
Ctrl+O abrir · Ctrl+S exportar PDF · Ctrl+Z / Ctrl+Y · Supr borra lo seleccionado ·
Ctrl+rueda zoom · rueda del medio arrastra la hoja.
"""
import datetime
import hashlib
import math
import os
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QMarginsF, QPointF, QRectF, QSize, QSizeF, Qt, QTimer, QUrl
from PySide6.QtGui import (QAction, QActionGroup, QBrush, QColor, QDesktopServices, QFont,
                           QIcon, QImage, QImageReader, QKeySequence, QPageLayout, QPageSize,
                           QPainter, QPainterPath, QPdfWriter, QPen, QPixmap, QUndoCommand,
                           QUndoGroup, QUndoStack)
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QColorDialog, QFileDialog,
                               QGraphicsItem, QGraphicsPathItem, QGraphicsPixmapItem,
                               QGraphicsRectItem, QGraphicsScene, QGraphicsTextItem,
                               QGraphicsView, QLabel, QListWidget, QListWidgetItem, QMainWindow,
                               QMessageBox, QSlider, QSplitter, QStackedWidget, QToolBar,
                               QToolButton, QWidget, QSizePolicy)

APP = 'Capturas a PDF'
VERSION = '1.1'
ANOT = 'anot'  # marca de los objetos dibujados encima (todo menos la imagen de fondo)
CARPETA_PDF = Path.home() / 'Documents' / 'Capturas a PDF'
DATOS = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'Capturas a PDF'
RECUPERAR = DATOS / 'recuperar'  # autoguardado: si el programa se cierra de golpe, aqui estan tus paginas
ERRORES = DATOS / 'errores.log'
EXT_IMAGEN = {'.png', '.jpg', '.jpeg', '.bmp', '.gif', '.webp', '.tif', '.tiff', '.jfif'}

HERRAMIENTAS = [  # clave, texto del boton, tecla, ayuda de la barra de estado
    ('mover', '🖐 Mover', 'V', 'Clic para seleccionar y arrastrar. Supr borra lo seleccionado. Doble clic en un texto para editarlo.'),
    ('pincel', '✏️ Pincel', 'B', 'Arrastra para dibujar a mano alzada.'),
    ('marcador', '🖍 Marcador', 'H', 'Resaltador semitransparente, como un fosforito.'),
    ('borrador', '🧽 Borrador', 'E', 'Pasa por encima de un trazo, texto o figura para quitarlo.'),
    ('texto', '🔤 Texto', 'T', 'Clic donde quieras escribir. Clic fuera para terminar.'),
    ('rect', '▭ Rectángulo', 'R', 'Arrastra para enmarcar algo.'),
    ('flecha', '➜ Flecha', 'A', 'Arrastra desde el inicio hasta la punta.'),
    ('tapar', '⬛ Tapar', 'X', 'Arrastra para tapar algo con el color de fondo de donde empiezas.'),
    ('recortar', '✂️ Recortar', 'C', 'Arrastra el área que quieres conservar de la página.'),
]
PALETA = ['#e03131', '#f08c00', '#fab005', '#2f9e44', '#1971c2', '#7048e8', '#000000', '#ffffff']


def es_anotacion(item):
    return item is not None and item.data(0) == ANOT and item.parentItem() is None


def marcar(item):
    item.setData(0, ANOT)
    item.setFlags(QGraphicsItem.ItemIsSelectable | QGraphicsItem.ItemIsMovable)
    return item


def huella(img: QImage) -> str:
    img = img.convertToFormat(QImage.Format_RGBA8888)
    return hashlib.md5(bytes(img.constBits())[:img.sizeInBytes()]).hexdigest()


# ---------------------------------------------------------------- deshacer / rehacer
class Agregar(QUndoCommand):
    def __init__(self, escena, items, texto):
        super().__init__(texto)
        self.escena, self.items = escena, list(items)

    def redo(self):
        for it in self.items:
            if it.scene() is None:
                self.escena.addItem(it)

    def undo(self):
        for it in self.items:
            if it.scene() is not None:
                self.escena.removeItem(it)


class Quitar(Agregar):
    def redo(self):
        super().undo()

    def undo(self):
        super().redo()


class Mover(QUndoCommand):
    def __init__(self, cambios):
        super().__init__('mover')
        self.cambios = cambios  # {item: (antes, despues)}

    def redo(self):
        for it, (_, despues) in self.cambios.items():
            it.setPos(despues)

    def undo(self):
        for it, (antes, _) in self.cambios.items():
            it.setPos(antes)


class Recortar(QUndoCommand):
    def __init__(self, pagina, rect: QRectF):
        super().__init__('recortar')
        self.pagina = pagina
        self.antes = pagina.fondo.pixmap()
        self.despues = self.antes.copy(rect.toRect())
        self.dx, self.dy = rect.left(), rect.top()

    def redo(self):
        self.pagina.poner_fondo(self.despues)
        for it in self.pagina.anotaciones():
            it.moveBy(-self.dx, -self.dy)

    def undo(self):
        self.pagina.poner_fondo(self.antes)
        for it in self.pagina.anotaciones():
            it.moveBy(self.dx, self.dy)


# ---------------------------------------------------------------- pagina
class TextoEditable(QGraphicsTextItem):
    """Texto que se edita al crearlo o con doble clic, y deja de editarse al salir."""

    def empezar_edicion(self):
        self.setTextInteractionFlags(Qt.TextEditorInteraction)
        self.setFocus(Qt.MouseFocusReason)
        cursor = self.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.setTextCursor(cursor)

    def focusOutEvent(self, e):
        self.setTextInteractionFlags(Qt.NoTextInteraction)
        cursor = self.textCursor()
        cursor.clearSelection()
        self.setTextCursor(cursor)
        super().focusOutEvent(e)

    def mouseDoubleClickEvent(self, e):
        self.empezar_edicion()
        super().mouseDoubleClickEvent(e)


class Pagina:
    def __init__(self, imagen: QImage, nombre: str):
        self.nombre = nombre
        self.escena = QGraphicsScene()
        self.fondo = QGraphicsPixmapItem(QPixmap.fromImage(imagen))
        self.fondo.setTransformationMode(Qt.SmoothTransformation)
        self.fondo.setZValue(-1_000_000)
        self.escena.addItem(self.fondo)
        self.escena.setSceneRect(self.fondo.boundingRect())
        self.historial = QUndoStack()
        self._z = 0

    def poner_fondo(self, pixmap: QPixmap):
        self.fondo.setPixmap(pixmap)
        self.escena.setSceneRect(QRectF(0, 0, pixmap.width(), pixmap.height()))

    def anotaciones(self):
        return [it for it in self.escena.items() if es_anotacion(it)]

    def siguiente_z(self):
        self._z += 1
        return self._z

    def dibujar(self, painter: QPainter, destino: QRectF, limpio=True):
        """Pinta la pagina. limpio=True (exportar): sin marcos de seleccion ni cursor de texto."""
        if not limpio:  # miniaturas: no tocar el foco, o se cortaria el texto que se escribe
            self.escena.render(painter, destino, self.escena.sceneRect())
            return
        seleccion = self.escena.selectedItems()
        self.escena.clearSelection()
        self.escena.clearFocus()
        self.escena.render(painter, destino, self.escena.sceneRect())
        for it in seleccion:
            it.setSelected(True)

    def a_imagen(self, ancho=None, limpio=True) -> QImage:
        r = self.escena.sceneRect()
        ancho = ancho or int(r.width())
        alto = max(1, round(r.height() * ancho / max(1, r.width())))
        img = QImage(ancho, alto, QImage.Format_ARGB32)
        img.fill(Qt.white)
        p = QPainter(img)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
        self.dibujar(p, QRectF(0, 0, ancho, alto), limpio)
        p.end()
        return img


# ---------------------------------------------------------------- lienzo
class Lienzo(QGraphicsView):
    def __init__(self, ventana):
        super().__init__()
        self.v = ventana
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
        self.setBackgroundBrush(QColor('#0f1115'))
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setViewportUpdateMode(QGraphicsView.FullViewportUpdate)
        self.setFrameShape(QGraphicsView.NoFrame)
        self.setAcceptDrops(False)
        self.viewport().setAcceptDrops(False)
        self.inicio = None
        self.temporal = None
        self.trazo = None
        self.borrados = []
        self.posiciones = {}
        self.arrastre_medio = None

    # --- utilidades
    def pagina(self):
        return self.v.pagina_actual()

    def lapiz(self, ancho=None, alfa=255):
        c = QColor(self.v.color)
        c.setAlpha(alfa)
        return QPen(c, ancho or self.v.grosor, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)

    def ajustar(self):
        """Encaja la pagina en la ventana, sin agrandarla mas de su tamaño real."""
        pag = self.pagina()
        if not pag:
            return
        self.resetTransform()
        r = pag.escena.sceneRect()
        vista = self.viewport().rect().adjusted(24, 24, -24, -24)
        if r.width() > 0 and r.height() > 0:
            escala = min(1.0, vista.width() / r.width(), vista.height() / r.height())
            self.scale(escala, escala)
        self.centerOn(r.center())

    def event(self, e):
        # Mientras se escribe un texto, las letras (B, T, E...) van al texto y no cambian de herramienta
        if e.type() == QEvent.ShortcutOverride:
            pag = self.pagina()
            foco = pag.escena.focusItem() if pag else None
            if (isinstance(foco, QGraphicsTextItem) and foco.textInteractionFlags() & Qt.TextEditorInteraction
                    and not e.modifiers() & Qt.ControlModifier):
                e.accept()
                return True
        return super().event(e)

    def wheelEvent(self, e):
        if e.modifiers() & Qt.ControlModifier:
            factor = 1.15 if e.angleDelta().y() > 0 else 1 / 1.15
            self.scale(factor, factor)
            self.v.mostrar_zoom()
        else:
            super().wheelEvent(e)

    @staticmethod
    def flecha(a: QPointF, b: QPointF, grosor: float) -> QPainterPath:
        camino = QPainterPath(a)
        camino.lineTo(b)
        ang = math.atan2(b.y() - a.y(), b.x() - a.x())
        largo = 10 + grosor * 3.5
        for giro in (math.radians(150), math.radians(-150)):
            camino.moveTo(b)
            camino.lineTo(b + QPointF(math.cos(ang + giro) * largo, math.sin(ang + giro) * largo))
        return camino

    # --- raton
    def mousePressEvent(self, e):
        pag = self.pagina()
        if e.button() == Qt.MiddleButton:
            self.arrastre_medio = e.position()
            self.setCursor(Qt.ClosedHandCursor)
            return
        if not pag or e.button() != Qt.LeftButton:
            return super().mousePressEvent(e)
        h = self.v.herramienta
        p = self.mapToScene(e.position().toPoint())
        bajo = self.itemAt(e.position().toPoint())

        if h == 'mover':
            super().mousePressEvent(e)
            self.posiciones = {it: it.pos() for it in pag.escena.selectedItems()}
            return
        if h == 'texto':
            if isinstance(bajo, TextoEditable):
                bajo.empezar_edicion()
                return super().mousePressEvent(e)
            if pag.escena.focusItem():  # el primer clic fuera solo termina el texto que se escribia
                pag.escena.clearFocus()
                return
            t = marcar(TextoEditable())
            fuente = QFont('Segoe UI', 10 + self.v.grosor * 2)
            fuente.setBold(True)
            t.setFont(fuente)
            t.setDefaultTextColor(QColor(self.v.color))
            t.setPos(p - QPointF(4, fuente.pointSizeF() * 0.9))
            t.setZValue(pag.siguiente_z())
            pag.historial.push(Agregar(pag.escena, [t], 'texto'))
            t.empezar_edicion()
            return
        self.inicio = p
        if h in ('pincel', 'marcador'):
            ancho = self.v.grosor * (4 if h == 'marcador' else 1)
            self.trazo = QPainterPath(p)
            self.trazo.lineTo(p + QPointF(0.01, 0.01))  # un clic deja un punto
            item = marcar(QGraphicsPathItem(self.trazo))
            item.setPen(self.lapiz(ancho, 110 if h == 'marcador' else 255))
            item.setZValue(pag.siguiente_z())
            pag.escena.addItem(item)
            self.temporal = item
        elif h == 'borrador':
            self.borrados = []
            self.borrar_en(p)
        elif h in ('rect', 'tapar', 'recortar'):
            item = QGraphicsRectItem(QRectF(p, p))
            if h == 'rect':
                item.setPen(self.lapiz())
            elif h == 'tapar':
                img = pag.fondo.pixmap().toImage()
                x, y = int(p.x()), int(p.y())
                color = img.pixelColor(x, y) if img.valid(x, y) else QColor('white')
                item.setPen(Qt.NoPen)
                item.setBrush(color)
            else:
                item.setPen(QPen(QColor('#4dabf7'), 0, Qt.DashLine))
                item.setBrush(QColor(77, 171, 247, 40))
            item.setZValue(pag.siguiente_z())
            pag.escena.addItem(item)
            self.temporal = item
        elif h == 'flecha':
            item = marcar(QGraphicsPathItem(self.flecha(p, p, self.v.grosor)))
            item.setPen(self.lapiz())
            item.setZValue(pag.siguiente_z())
            pag.escena.addItem(item)
            self.temporal = item

    def mouseMoveEvent(self, e):
        if self.arrastre_medio is not None:
            d = e.position() - self.arrastre_medio
            self.arrastre_medio = e.position()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - int(d.x()))
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - int(d.y()))
            return
        h = self.v.herramienta
        p = self.mapToScene(e.position().toPoint())
        if self.inicio is None:
            return super().mouseMoveEvent(e)
        if h in ('pincel', 'marcador') and self.temporal:
            ultimo = self.trazo.currentPosition()
            medio = (ultimo + p) / 2
            self.trazo.quadTo(ultimo, medio)  # curva suave entre puntos
            self.temporal.setPath(self.trazo)
        elif h == 'borrador':
            self.borrar_en(p)
        elif h in ('rect', 'tapar', 'recortar') and self.temporal:
            self.temporal.setRect(QRectF(self.inicio, p).normalized())
        elif h == 'flecha' and self.temporal:
            self.temporal.setPath(self.flecha(self.inicio, p, self.v.grosor))

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MiddleButton:
            self.arrastre_medio = None
            self.v.poner_cursor()
            return
        pag = self.pagina()
        h = self.v.herramienta
        if not pag:
            return super().mouseReleaseEvent(e)
        if h == 'mover':
            super().mouseReleaseEvent(e)
            cambios = {it: (antes, it.pos()) for it, antes in self.posiciones.items()
                       if it.scene() and it.pos() != antes}
            if cambios:
                pag.historial.push(Mover(cambios))
            self.posiciones = {}
            return
        if self.inicio is None:
            return super().mouseReleaseEvent(e)
        p = self.mapToScene(e.position().toPoint())
        diminuto = (p - self.inicio).manhattanLength() < 4
        item, self.temporal = self.temporal, None
        if h in ('pincel', 'marcador') and item:
            pag.historial.push(Agregar(pag.escena, [item], 'trazo'))
        elif h == 'borrador' and self.borrados:
            pag.historial.push(Quitar(pag.escena, self.borrados, 'borrar'))
            self.borrados = []
        elif h in ('rect', 'tapar', 'flecha') and item:
            if diminuto:
                pag.escena.removeItem(item)
            else:
                marcar(item)
                pag.historial.push(Agregar(pag.escena, [item], h))
        elif h == 'recortar' and item:
            area = item.rect().intersected(pag.escena.sceneRect())
            pag.escena.removeItem(item)
            if area.width() >= 8 and area.height() >= 8:
                pag.historial.push(Recortar(pag, QRectF(area.toRect())))
                self.ajustar()
        self.inicio = None

    def borrar_en(self, p: QPointF):
        pag = self.pagina()
        r = max(4.0, self.v.grosor * 1.5) / max(0.05, self.transform().m11())
        zona = QPainterPath()
        zona.addEllipse(p, r, r)
        for it in pag.escena.items(zona):
            if es_anotacion(it) and it not in self.borrados:
                pag.escena.removeItem(it)
                self.borrados.append(it)


# ---------------------------------------------------------------- ventana
class Ventana(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f'{APP}  ·  v{VERSION}')
        self.resize(1360, 860)
        self.setAcceptDrops(True)
        self.paginas = {}  # id -> Pagina
        self.siguiente_id = 1
        self.herramienta = 'pincel'
        self.color = '#e03131'
        self.grosor = 4
        self.grupo_historial = QUndoGroup(self)
        self.ultima_captura = None

        # lista de paginas (izquierda)
        self.lista = QListWidget()
        self.lista.setIconSize(QSize(176, 176))
        self.lista.setDragDropMode(QAbstractItemView.InternalMove)
        self.lista.setSelectionMode(QAbstractItemView.SingleSelection)
        self.lista.setSpacing(2)
        self.lista.setMinimumWidth(170)
        self.lista.currentItemChanged.connect(self.cambiar_pagina)
        self.lista.model().rowsMoved.connect(lambda *_: self.renumerar())

        # lienzo o pantalla vacia (derecha)
        self.lienzo = Lienzo(self)
        vacio = QLabel('📸\n\nPulsa  Win + Shift + S  y haz una captura:\naparece aquí sola.\n\n'
                       'O arrastra imágenes o PDFs a esta ventana,\npulsa Ctrl+V para pegar o Ctrl+O para abrir archivos.')
        vacio.setAlignment(Qt.AlignCenter)
        vacio.setObjectName('vacio')
        self.pila = QStackedWidget()
        self.pila.addWidget(vacio)
        self.pila.addWidget(self.lienzo)

        division = QSplitter()
        division.addWidget(self.lista)
        division.addWidget(self.pila)
        division.setStretchFactor(1, 1)
        division.setSizes([220, 1140])
        self.setCentralWidget(division)

        self.crear_barras()
        self.zoom = QLabel()
        self.statusBar().addPermanentWidget(self.zoom)
        self.elegir_herramienta('pincel')

        # miniaturas: se refrescan poco despues de cada cambio
        self.reloj_miniatura = QTimer(self, singleShot=True, interval=250, timeout=self.refrescar_miniatura)

        # capturas automaticas desde el portapapeles (Win+Shift+S)
        self.portapapeles = QApplication.clipboard()
        img = self.portapapeles.image()
        self.ultima_captura = huella(img) if not img.isNull() else None
        self.portapapeles.dataChanged.connect(self.portapapeles_cambio)

        # autoguardado: 3 s despues del ultimo cambio se guarda una copia de todas las paginas
        self.reloj_auto = QTimer(self, singleShot=True, interval=3000, timeout=self.autoguardar)
        self.lista.model().rowsMoved.connect(lambda *_: self.reloj_auto.start())
        QTimer.singleShot(300, self.ofrecer_recuperar)

    # --- autoguardado y recuperacion
    def autoguardar(self):
        for pag in self.paginas.values():
            foco = pag.escena.focusItem()
            if isinstance(foco, QGraphicsTextItem) and foco.textInteractionFlags() & Qt.TextEditorInteraction:
                return self.reloj_auto.start()  # se esta escribiendo: se guarda al terminar
        try:
            nueva = DATOS / 'recuperar.nueva'
            if nueva.exists():
                for f in nueva.iterdir():
                    f.unlink()
            nueva.mkdir(parents=True, exist_ok=True)
            nombres = []
            for i, pag in enumerate(self.paginas_en_orden(), 1):
                pag.a_imagen().save(str(nueva / f'{i:03d}.png'))
                nombres.append(pag.nombre)
            (nueva / 'nombres.txt').write_text('\n'.join(nombres), encoding='utf-8')
            if RECUPERAR.exists():  # cambio atomico: nunca queda una copia a medias
                for f in RECUPERAR.iterdir():
                    f.unlink()
                RECUPERAR.rmdir()
            nueva.rename(RECUPERAR)
        except OSError as error:
            registrar(f'autoguardado: {error}')

    def ofrecer_recuperar(self):
        archivos = sorted(RECUPERAR.glob('*.png')) if RECUPERAR.exists() else []
        if not archivos:
            return
        r = QMessageBox.question(
            self, APP, f'La última vez el programa se cerró sin terminar.\n\n'
                       f'¿Recuperar las {len(archivos)} página(s) que tenías?\n'
                       '(Vuelven como imágenes: lo dibujado queda pegado a la página.)')
        if r == QMessageBox.Yes:
            nombres_txt = RECUPERAR / 'nombres.txt'
            nombres = nombres_txt.read_text(encoding='utf-8').splitlines() if nombres_txt.exists() else []
            for i, f in enumerate(archivos):
                self.agregar_pagina(QImage(str(f)), nombres[i] if i < len(nombres) else f.stem, elegir=(i == 0))
        else:
            self.borrar_autoguardado()

    @staticmethod
    def borrar_autoguardado():
        if RECUPERAR.exists():
            for f in RECUPERAR.iterdir():
                f.unlink()
            RECUPERAR.rmdir()

    # --- barras
    def crear_barras(self):
        barra = QToolBar('Principal')
        barra.setMovable(False)
        barra.setIconSize(QSize(18, 18))
        self.addToolBar(barra)

        def accion(texto, atajo, funcion, ayuda):
            a = QAction(texto, self)
            if atajo:
                a.setShortcut(QKeySequence(atajo))
            a.setToolTip(f'{ayuda}  ({atajo})' if atajo else ayuda)
            a.triggered.connect(funcion)
            barra.addAction(a)
            return a

        accion('📋 Pegar', 'Ctrl+V', self.pegar_como_pagina, 'Pegar del portapapeles como página nueva')
        accion('➕ Pegar encima', 'Ctrl+Shift+V', self.pegar_encima, 'Pegar la imagen copiada encima de esta página')
        accion('📂 Abrir', 'Ctrl+O', self.abrir_archivos, 'Cargar imágenes o PDFs')
        barra.addSeparator()

        self.grupo_herr = QActionGroup(self)
        self.acciones_herr = {}
        for clave, texto, tecla, ayuda in HERRAMIENTAS:
            a = QAction(texto, self, checkable=True)
            a.setShortcut(QKeySequence(tecla))
            a.setToolTip(f'{ayuda}  ({tecla})')
            a.triggered.connect(lambda _=False, c=clave: self.elegir_herramienta(c))
            self.grupo_herr.addAction(a)
            barra.addAction(a)
            self.acciones_herr[clave] = a

        # barra 2: historial, color, grosor, paginas y exportar
        barra2 = QToolBar('Documento')
        barra2.setMovable(False)
        self.addToolBarBreak()
        self.addToolBar(barra2)
        deshacer = self.grupo_historial.createUndoAction(self, '↶ Deshacer')
        deshacer.setShortcut(QKeySequence.Undo)
        rehacer = self.grupo_historial.createRedoAction(self, '↷ Rehacer')
        rehacer.setShortcuts([QKeySequence('Ctrl+Y'), QKeySequence('Ctrl+Shift+Z')])
        barra2.addAction(deshacer)
        barra2.addAction(rehacer)
        barra2.addSeparator()
        barra = barra2  # el color y el grosor van en esta segunda fila

        # color y grosor
        self.boton_color = QToolButton()
        self.boton_color.setToolTip('Elegir cualquier color')
        self.boton_color.clicked.connect(self.elegir_color)
        barra.addWidget(self.boton_color)
        for c in PALETA:
            b = QToolButton()
            b.setObjectName('muestra')
            b.setFixedSize(22, 22)
            b.setStyleSheet(f'QToolButton#muestra {{ background: {c}; border-radius: 11px; border: 2px solid #2a2e38; }}'
                            f'QToolButton#muestra:pressed {{ border-color: #ffffff; }}')
            b.setToolTip(c)
            b.clicked.connect(lambda _=False, c=c: self.poner_color(c))
            barra.addWidget(b)
        self.poner_color(self.color)
        barra.addWidget(QLabel('  Grosor '))
        self.deslizador = QSlider(Qt.Horizontal)
        self.deslizador.setRange(1, 40)
        self.deslizador.setValue(self.grosor)
        self.deslizador.setFixedWidth(110)
        self.deslizador.valueChanged.connect(self.poner_grosor)
        barra.addWidget(self.deslizador)
        self.etiqueta_grosor = QLabel(f' {self.grosor} ')
        barra.addWidget(self.etiqueta_grosor)
        barra2.addSeparator()
        for texto, atajo, funcion, ayuda in [
            ('🔍 Ajustar', 'Ctrl+0', lambda: (self.lienzo.ajustar(), self.mostrar_zoom()), 'Ver la página entera'),
            ('⧉ Duplicar página', 'Ctrl+D', self.duplicar_pagina, 'Copia de la página actual'),
            ('🗑 Quitar página', 'Ctrl+Del', self.quitar_pagina, 'Quita la página actual'),
            ('🖼 Guardar PNG', 'Ctrl+Shift+S', self.guardar_png, 'Guardar la página actual como imagen'),
        ]:
            a = QAction(texto, self)
            a.setShortcut(QKeySequence(atajo))
            a.setToolTip(f'{ayuda}  ({atajo})')
            a.triggered.connect(funcion)
            barra2.addAction(a)
        borrar = QAction(self)
        borrar.setShortcut(QKeySequence.Delete)
        borrar.triggered.connect(self.borrar_seleccion)
        self.addAction(borrar)

        relleno = QWidget()
        relleno.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        barra2.addWidget(relleno)
        self.auto = QAction('⚡ Capturas automáticas', self, checkable=True, checked=True)
        self.auto.setToolTip('Cada captura de Win+Shift+S se añade sola como página nueva')
        barra2.addAction(self.auto)
        exportar = QToolButton()
        exportar.setObjectName('exportar')
        exportar.setText('📄  Exportar PDF')
        exportar.setToolTip('Guardar todas las páginas en un PDF  (Ctrl+S)')
        exportar.clicked.connect(self.exportar_pdf)
        barra2.addWidget(exportar)
        a = QAction(self)
        a.setShortcut(QKeySequence.Save)
        a.triggered.connect(self.exportar_pdf)
        self.addAction(a)

    # --- estado
    def pagina_actual(self):
        item = self.lista.currentItem()
        return self.paginas.get(item.data(Qt.UserRole)) if item else None

    def paginas_en_orden(self):
        return [self.paginas[self.lista.item(i).data(Qt.UserRole)] for i in range(self.lista.count())]

    def elegir_herramienta(self, clave):
        pag = self.pagina_actual()
        if pag and pag.escena.focusItem():
            pag.escena.clearFocus()
        self.herramienta = clave
        self.acciones_herr[clave].setChecked(True)
        self.lienzo.setDragMode(QGraphicsView.RubberBandDrag if clave == 'mover' else QGraphicsView.NoDrag)
        self.poner_cursor()
        ayuda = next(a for c, _, _, a in HERRAMIENTAS if c == clave)
        self.statusBar().showMessage(ayuda)

    def poner_cursor(self):
        cursores = {'mover': Qt.ArrowCursor, 'texto': Qt.IBeamCursor}
        self.lienzo.viewport().setCursor(cursores.get(self.herramienta, Qt.CrossCursor))

    def poner_color(self, color):
        self.color = QColor(color).name()
        icono = QPixmap(18, 18)
        icono.fill(QColor(self.color))
        self.boton_color.setIcon(QIcon(icono))
        self.aplicar_a_seleccion()

    def elegir_color(self):
        c = QColorDialog.getColor(QColor(self.color), self, 'Color')
        if c.isValid():
            self.poner_color(c.name())

    def poner_grosor(self, valor):
        self.grosor = valor
        self.etiqueta_grosor.setText(f' {valor} ')
        self.aplicar_a_seleccion()

    def aplicar_a_seleccion(self):
        """Si hay objetos seleccionados, el color y el grosor nuevos se les aplican."""
        pag = self.pagina_actual()
        if not pag:
            return
        for it in pag.escena.selectedItems():
            if isinstance(it, QGraphicsTextItem):
                it.setDefaultTextColor(QColor(self.color))
                f = it.font()
                f.setPointSize(10 + self.grosor * 2)
                it.setFont(f)
            elif isinstance(it, (QGraphicsPathItem, QGraphicsRectItem)) and it.pen().style() != Qt.NoPen:
                pen = it.pen()
                c = QColor(self.color)
                c.setAlpha(pen.color().alpha())
                pen.setColor(c)
                pen.setWidthF(self.grosor * (4 if pen.color().alpha() < 255 else 1))
                it.setPen(pen)

    def mostrar_zoom(self):
        self.zoom.setText(f'{round(self.lienzo.transform().m11() * 100)} %  ')

    # --- paginas
    def agregar_pagina(self, imagen: QImage, nombre: str, elegir=True):
        if imagen.isNull():
            return None
        pag = Pagina(imagen.convertToFormat(QImage.Format_ARGB32), nombre)
        pid = self.siguiente_id
        self.siguiente_id += 1
        self.paginas[pid] = pag
        self.grupo_historial.addStack(pag.historial)
        pag.escena.changed.connect(lambda _=None: (self.reloj_miniatura.start(), self.reloj_auto.start()))
        self.reloj_auto.start()
        item = QListWidgetItem(nombre)
        item.setData(Qt.UserRole, pid)
        item.setIcon(QIcon(QPixmap.fromImage(pag.a_imagen(176))))
        item.setSizeHint(QSize(190, 200))
        self.lista.addItem(item)
        if elegir:
            self.lista.setCurrentItem(item)
        self.pila.setCurrentWidget(self.lienzo)
        self.renumerar()
        return pag

    def renumerar(self):
        for i in range(self.lista.count()):
            it = self.lista.item(i)
            pag = self.paginas[it.data(Qt.UserRole)]
            it.setText(f'{i + 1}. {pag.nombre}')

    def cambiar_pagina(self, actual, _anterior):
        pag = self.pagina_actual()
        if not pag:
            self.pila.setCurrentIndex(0)
            return
        self.lienzo.setScene(pag.escena)
        self.grupo_historial.setActiveStack(pag.historial)
        self.pila.setCurrentWidget(self.lienzo)
        QTimer.singleShot(0, lambda: (self.lienzo.ajustar(), self.mostrar_zoom()))

    def refrescar_miniatura(self):
        item = self.lista.currentItem()
        pag = self.pagina_actual()
        if item and pag:
            item.setIcon(QIcon(QPixmap.fromImage(pag.a_imagen(176, limpio=False))))

    def quitar_pagina(self):
        item = self.lista.currentItem()
        if not item:
            return
        pag = self.paginas.pop(item.data(Qt.UserRole))
        self.grupo_historial.removeStack(pag.historial)
        self.lista.takeItem(self.lista.row(item))
        self.renumerar()
        self.reloj_auto.start()
        if self.lista.count() == 0:
            self.lienzo.setScene(None)
            self.pila.setCurrentIndex(0)

    def duplicar_pagina(self):
        pag = self.pagina_actual()
        if pag:
            self.agregar_pagina(pag.a_imagen(), pag.nombre + ' (copia)')

    def borrar_seleccion(self):
        pag = self.pagina_actual()
        if not pag:
            return
        foco = pag.escena.focusItem()
        if isinstance(foco, QGraphicsTextItem) and foco.textInteractionFlags() & Qt.TextEditorInteraction:
            return  # Supr dentro de un texto borra letras, no el texto entero
        items = [it for it in pag.escena.selectedItems() if es_anotacion(it)]
        if items:
            pag.historial.push(Quitar(pag.escena, items, 'borrar'))

    # --- entradas: portapapeles, archivos, arrastrar
    def portapapeles_cambio(self):
        if not self.auto.isChecked():
            return
        img = self.portapapeles.image()
        if img.isNull():
            return
        h = huella(img)
        if h == self.ultima_captura:  # Windows avisa dos veces por la misma captura
            return
        self.ultima_captura = h
        self.agregar_pagina(img, 'Captura ' + datetime.datetime.now().strftime('%H:%M:%S'))
        self.statusBar().showMessage('Captura añadida como página nueva.', 3000)
        if self.isMinimized():
            self.showNormal()

    def pegar_como_pagina(self):
        datos = self.portapapeles.mimeData()
        if datos.hasUrls():
            return self.cargar([u.toLocalFile() for u in datos.urls() if u.isLocalFile()])
        img = self.portapapeles.image()
        if img.isNull():
            return self.statusBar().showMessage('El portapapeles no tiene ninguna imagen.', 3000)
        self.ultima_captura = huella(img)
        self.agregar_pagina(img, 'Pegado ' + datetime.datetime.now().strftime('%H:%M:%S'))

    def pegar_encima(self):
        pag = self.pagina_actual()
        img = self.portapapeles.image()
        if not pag or img.isNull():
            return self.statusBar().showMessage('Necesitas una página abierta y una imagen copiada.', 3000)
        self.ultima_captura = huella(img)
        pix = QPixmap.fromImage(img)
        r = pag.escena.sceneRect()
        if pix.width() > r.width() * 0.8:
            pix = pix.scaledToWidth(int(r.width() * 0.8), Qt.SmoothTransformation)
        item = marcar(QGraphicsPixmapItem(pix))
        item.setTransformationMode(Qt.SmoothTransformation)
        item.setPos(r.center() - QPointF(pix.width() / 2, pix.height() / 2))
        item.setZValue(pag.siguiente_z())
        pag.historial.push(Agregar(pag.escena, [item], 'pegar'))
        self.elegir_herramienta('mover')
        item.setSelected(True)

    def abrir_archivos(self):
        rutas, _ = QFileDialog.getOpenFileNames(
            self, 'Abrir imágenes o PDFs', str(Path.home() / 'Pictures'),
            'Imágenes y PDF (*.png *.jpg *.jpeg *.bmp *.gif *.webp *.tif *.tiff *.jfif *.pdf);;Todos (*.*)')
        self.cargar(rutas)

    def cargar(self, rutas):
        hechas = 0
        for ruta in rutas:
            ext = Path(ruta).suffix.lower()
            try:
                if ext == '.pdf':
                    import pymupdf
                    with pymupdf.open(ruta) as doc:
                        for n, hoja in enumerate(doc, 1):
                            pix = hoja.get_pixmap(dpi=150, alpha=False)
                            img = QImage(pix.samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888).copy()
                            self.agregar_pagina(img, f'{Path(ruta).stem} p{n}', elegir=(n == 1))
                            hechas += 1
                elif ext in EXT_IMAGEN:
                    lector = QImageReader(ruta)
                    lector.setAutoTransform(True)  # respeta la rotacion de las fotos del celular
                    img = lector.read()
                    if self.agregar_pagina(img, Path(ruta).stem):
                        hechas += 1
            except Exception as error:  # un archivo dañado no tumba el programa
                QMessageBox.warning(self, APP, f'No pude abrir:\n{ruta}\n\n{error}')
        if hechas:
            self.statusBar().showMessage(f'{hechas} página(s) añadida(s).', 3000)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() or e.mimeData().hasImage():
            e.acceptProposedAction()

    def dropEvent(self, e):
        if e.mimeData().hasUrls():
            self.cargar([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])
        elif e.mimeData().hasImage():
            self.agregar_pagina(QImage(e.mimeData().imageData()), 'Arrastrada')

    # --- salidas
    def exportar_pdf(self):
        paginas = self.paginas_en_orden()
        if not paginas:
            return QMessageBox.information(self, APP, 'Todavía no hay páginas. Haz una captura o abre archivos.')
        CARPETA_PDF.mkdir(parents=True, exist_ok=True)
        sugerido = CARPETA_PDF / f"capturas {datetime.datetime.now():%Y-%m-%d %H-%M}.pdf"
        ruta, _ = QFileDialog.getSaveFileName(self, 'Exportar PDF', str(sugerido), 'PDF (*.pdf)')
        if not ruta:
            return
        if not ruta.lower().endswith('.pdf'):
            ruta += '.pdf'
        exportar_pdf(paginas, ruta)
        self.statusBar().showMessage(f'PDF guardado: {ruta}', 6000)
        if QMessageBox.question(self, APP, f'PDF guardado con {len(paginas)} página(s).\n\n¿Abrirlo ahora?') == QMessageBox.Yes:
            QDesktopServices.openUrl(QUrl.fromLocalFile(ruta))

    def guardar_png(self):
        pag = self.pagina_actual()
        if not pag:
            return
        CARPETA_PDF.mkdir(parents=True, exist_ok=True)
        ruta, _ = QFileDialog.getSaveFileName(self, 'Guardar página como imagen',
                                              str(CARPETA_PDF / f'{pag.nombre}.png'.replace(':', '-')), 'PNG (*.png)')
        if ruta:
            pag.a_imagen().save(ruta)
            self.statusBar().showMessage(f'Imagen guardada: {ruta}', 5000)

    def closeEvent(self, e):
        if self.paginas and QMessageBox.question(
                self, APP, 'Hay páginas sin exportar. ¿Cerrar de todas formas?') != QMessageBox.Yes:
            return e.ignore()
        self.reloj_auto.stop()
        self.borrar_autoguardado()  # cierre normal: no hay nada que recuperar
        e.accept()


def exportar_pdf(paginas, ruta):
    """Cada pagina del PDF mide lo mismo que su imagen (sin margenes ni reescalado)."""
    pdf = QPdfWriter(ruta)
    pdf.setResolution(96)
    pdf.setCreator(APP)
    pdf.setTitle(Path(ruta).stem)

    def tamano(pag):
        r = pag.escena.sceneRect()
        return QPageSize(QSizeF(r.width() * 72 / 96, r.height() * 72 / 96), QPageSize.Point, '', QPageSize.ExactMatch)

    pdf.setPageLayout(QPageLayout(tamano(paginas[0]), QPageLayout.Portrait, QMarginsF(0, 0, 0, 0)))
    pintor = QPainter(pdf)
    pintor.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
    for i, pag in enumerate(paginas):
        if i:
            pdf.setPageLayout(QPageLayout(tamano(pag), QPageLayout.Portrait, QMarginsF(0, 0, 0, 0)))
            pdf.newPage()
        r = pag.escena.sceneRect()
        pag.dibujar(pintor, QRectF(0, 0, r.width(), r.height()))
    pintor.end()


ESTILO = """
QMainWindow, QWidget { background: #15171c; color: #e6e8ee; font-family: 'Segoe UI'; font-size: 10pt; }
QToolBar { background: #1b1e25; border: none; border-bottom: 1px solid #262a33; padding: 6px 8px; spacing: 4px; }
QToolButton { background: transparent; border: 1px solid transparent; border-radius: 8px; padding: 6px 10px; color: #e6e8ee; }
QToolButton:hover { background: #262a33; }
QToolButton:pressed { background: #313643; }
QToolButton:checked { background: #364fc7; color: #ffffff; }
QToolButton#exportar { background: #e8590c; color: #ffffff; font-weight: 600; padding: 7px 16px; }
QToolButton#exportar:hover { background: #f76707; }
QToolButton#exportar:pressed { background: #d9480f; }
QListWidget { background: #111318; border: none; padding: 8px; outline: none; }
QListWidget::item { border-radius: 10px; padding: 6px; color: #aeb4c2; }
QListWidget::item:hover { background: #1b1e25; }
QListWidget::item:selected { background: #24304f; color: #ffffff; }
QLabel#vacio { color: #8a92a3; font-size: 13pt; }
QStatusBar { background: #1b1e25; color: #9aa1b1; border-top: 1px solid #262a33; }
QSplitter::handle { background: #262a33; width: 1px; }
QSlider::groove:horizontal { height: 4px; background: #313643; border-radius: 2px; }
QSlider::handle:horizontal { width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; background: #e6e8ee; }
QSlider::sub-page:horizontal { background: #4c6ef5; border-radius: 2px; }
QToolTip { background: #262a33; color: #e6e8ee; border: 1px solid #3a3f4b; padding: 4px 6px; }
QScrollBar:vertical { background: transparent; width: 10px; }
QScrollBar::handle:vertical { background: #313643; border-radius: 5px; min-height: 30px; }
QScrollBar:horizontal { background: transparent; height: 10px; }
QScrollBar::handle:horizontal { background: #313643; border-radius: 5px; min-width: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
"""


def registrar(texto):
    try:
        DATOS.mkdir(parents=True, exist_ok=True)
        with open(ERRORES, 'a', encoding='utf-8') as f:
            f.write(f'{datetime.datetime.now():%Y-%m-%d %H:%M:%S}  v{VERSION}  {texto}\n')
    except OSError:
        pass


def error_inesperado(tipo, valor, rastro):
    """Un fallo dentro del programa se anota y se avisa, pero el programa sigue abierto."""
    import traceback
    registrar(''.join(traceback.format_exception(tipo, valor, rastro)))
    try:
        QMessageBox.warning(None, APP, f'Algo falló, pero el programa sigue abierto y tus páginas están a salvo.\n\n'
                                       f'{valor}\n\nDetalle en: {ERRORES}')
    except Exception:
        pass


def autoprueba(archivos, salida):
    """capturas_a_pdf --autoprueba entrada... salida.pdf : carga, exporta y sale (sin ventana).
    Sirve para comprobar que el .exe funciona en una PC nueva. Devuelve 0 si salio bien."""
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    app = QApplication(sys.argv[:1])
    v = Ventana()
    v.reloj_auto.stop()
    v.cargar(archivos)
    paginas = v.paginas_en_orden()
    if paginas:
        exportar_pdf(paginas, salida)
    bien = bool(paginas) and Path(salida).exists() and Path(salida).stat().st_size > 0
    print(f'autoprueba: {len(paginas)} pagina(s) -> {salida}: {"OK" if bien else "FALLO"}')
    v.paginas.clear()
    return 0 if bien else 1


def main():
    if len(sys.argv) >= 4 and sys.argv[1] == '--autoprueba':
        sys.exit(autoprueba(sys.argv[2:-1], sys.argv[-1]))
    sys.excepthook = error_inesperado
    if sys.platform == 'win32':  # icono propio en la barra de tareas (y no el de Python)
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('QueSeVea.CapturasAPDF')
    app = QApplication(sys.argv)
    app.setApplicationName(APP)
    carpeta = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent))  # _MEIPASS = dentro del .exe
    if (carpeta / 'icono.ico').exists():
        app.setWindowIcon(QIcon(str(carpeta / 'icono.ico')))
    app.setStyle('Fusion')
    app.setStyleSheet(ESTILO)
    v = Ventana()
    v.showMaximized()
    if len(sys.argv) > 1:  # abrir archivos pasados por "Abrir con" o arrastrados al icono
        v.cargar(sys.argv[1:])
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
