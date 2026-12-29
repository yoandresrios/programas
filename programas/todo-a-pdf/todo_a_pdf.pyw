"""Todo a PDF - convierte cualquier archivo a PDF para poder leerlo o adjuntarlo en el chat de Claude.

PowerPoint, Word y Excel (con Office, o LibreOffice si no hay Office), imagenes, y cualquier
archivo de texto o codigo (con colores y numeros de linea). El PDF queda junto al original.

Uso:
  Ventana:   doble clic, y arrastrar archivos encima (o "Enviar a > Convertir a PDF").
  Terminal:  python todo_a_pdf.pyw --cli archivo1 archivo2 ...   (imprime la ruta de cada PDF)
  Prueba:    TodoAPDF.exe --autoprueba
"""
import ctypes
import datetime
import html
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

APP = 'Todo a PDF'
VERSION = '1.1'
DATOS = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / APP
ERRORES = DATOS / 'errores.log'
PENDIENTES = DATOS / 'pendientes.json'  # si se cierra a la mitad, aqui quedan los que faltaban
RESPALDO = Path.home() / 'Documents' / APP  # si no se puede escribir junto al original
VENTANA = None  # la ventana abierta (las pruebas la usan)
MARCA = 'Todo a PDF'  # va en los datos del PDF: asi se sabe cuales hizo este programa

EXT_PPT = {'.ppt', '.pptx', '.pptm', '.pps', '.ppsx', '.pot', '.potx', '.odp'}
EXT_WORD = {'.doc', '.docx', '.docm', '.dot', '.dotx', '.rtf', '.odt', '.wpd'}
EXT_EXCEL = {'.xls', '.xlsx', '.xlsm', '.xlsb', '.ods'}
EXT_IMAGEN = {'.png', '.jpg', '.jpeg', '.jfif', '.bmp', '.gif', '.webp', '.tif', '.tiff', '.ico'}
SIN_VENTANA = 0x08000000  # CREATE_NO_WINDOW


def anotar_error(texto):
    try:
        DATOS.mkdir(parents=True, exist_ok=True)
        with open(ERRORES, 'a', encoding='utf-8') as f:
            f.write(f'[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] v{VERSION}\n{texto}\n\n')
    except OSError:
        pass


def es_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# ---------------------------------------------------------------- a donde va el PDF
def nombre_salida(origen: Path) -> Path:
    """origen.pdf junto al original. Solo reemplaza un PDF que este programa hizo de ESE archivo."""
    carpeta = origen.parent
    if not os.access(carpeta, os.W_OK):
        carpeta = RESPALDO
        carpeta.mkdir(parents=True, exist_ok=True)
    base = origen.stem.strip() or 'archivo'
    destino = carpeta / f'{base}.pdf'
    n = 2
    while destino.exists() and not hecho_por_mi(destino, origen):
        destino = carpeta / f'{base} ({n}).pdf'
        n += 1
    return destino


def hecho_por_mi(pdf: Path, origen: Path = None) -> bool:
    try:
        import pymupdf
        with pymupdf.open(pdf) as d:
            meta = d.metadata or {}
        if meta.get('creator') != MARCA:
            return False
        return origen is None or meta.get('subject') == f'Convertido de {origen.name}'
    except Exception:
        return False


def firmar(pdf: Path, origen: Path):
    import pymupdf
    tmp = pdf.with_name(pdf.stem + '.firmando.pdf')
    with pymupdf.open(pdf) as d:
        meta = dict(d.metadata or {})
        meta['creator'] = MARCA
        meta['subject'] = f'Convertido de {origen.name}'
        if not meta.get('title'):
            meta['title'] = origen.stem.strip()
        d.set_metadata(meta)
        d.save(tmp, garbage=1, deflate=True)
    os.replace(tmp, pdf)


# ---------------------------------------------------------------- Office (PowerPoint, Word, Excel)
PS_OFFICE = r'''
$ErrorActionPreference = 'Stop'
$src = '__SRC__'; $out = '__OUT__'; $res = '__RES__'; $tipo = '__TIPO__'
try {
  switch ($tipo) {
    'ppt' {
      $a = New-Object -ComObject PowerPoint.Application
      $abiertas = $a.Presentations.Count
      $p = $a.Presentations.Open($src, -1, 0, 0)
      $p.SaveAs($out, 32); $p.Close()
      if ($abiertas -eq 0) { $a.Quit() }
    }
    'word' {
      $a = New-Object -ComObject Word.Application
      $a.Visible = $false; $a.DisplayAlerts = 0
      $d = $a.Documents.Open($src, $false, $true, $false, 'clave-que-no-existe')
      $d.ExportAsFixedFormat($out, 17); $d.Close(0); $a.Quit()
    }
    'excel' {
      $a = New-Object -ComObject Excel.Application
      $a.Visible = $false; $a.DisplayAlerts = $false
      $w = $a.Workbooks.Open($src, 0, $true, [Type]::Missing, 'clave-que-no-existe')
      $w.ExportAsFixedFormat(0, $out); $w.Close($false); $a.Quit()
    }
  }
  Set-Content -LiteralPath $res -Value 'OK' -Encoding UTF8
} catch {
  Set-Content -LiteralPath $res -Value ('ERR ' + $_.Exception.Message) -Encoding UTF8
}
'''


def comillas_ps(texto):
    return str(texto).replace("'", "''")


def office_a_pdf(origen: Path, destino: Path, tipo: str, espera=300):
    """Convierte con Office. Office no se deja controlar desde un proceso de administrador
    (error 0x800702E4), asi que en ese caso se lanza como usuario normal con runas /trustlevel."""
    tmp = Path(tempfile.mkdtemp(prefix='todoapdf-'))
    script, res = tmp / 'office.ps1', tmp / 'resultado.txt'
    codigo = (PS_OFFICE.replace('__SRC__', comillas_ps(origen)).replace('__OUT__', comillas_ps(destino))
              .replace('__RES__', comillas_ps(res)).replace('__TIPO__', tipo))
    script.write_text(codigo, encoding='utf-8-sig')
    ps = f'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "{script}"'
    try:
        if es_admin():
            subprocess.run(['runas.exe', '/trustlevel:0x20000', f'conhost.exe --headless {ps}'],
                           creationflags=SIN_VENTANA, capture_output=True)
            limite = time.time() + espera
            while not res.exists() and time.time() < limite:
                time.sleep(0.5)
            time.sleep(0.3)
        else:
            subprocess.run(ps, creationflags=SIN_VENTANA, capture_output=True, timeout=espera)
        if not res.exists():
            raise RuntimeError('Office no respondió a tiempo')
        texto = res.read_text(encoding='utf-8-sig').strip()
        if texto != 'OK':
            raise RuntimeError(texto[4:] if texto.startswith('ERR ') else texto)
        if not destino.exists():
            raise RuntimeError('Office no creó el PDF')
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def soffice():
    for base in (os.environ.get('ProgramFiles', r'C:\Program Files'), os.environ.get('ProgramFiles(x86)', '')):
        exe = Path(base) / 'LibreOffice' / 'program' / 'soffice.exe'
        if base and exe.exists():
            return exe
    return shutil.which('soffice')


def libreoffice_a_pdf(origen: Path, destino: Path):
    exe = soffice()
    if not exe:
        raise RuntimeError('Para este archivo hace falta Microsoft Office o LibreOffice')
    tmp = Path(tempfile.mkdtemp(prefix='todoapdf-lo-'))
    try:
        subprocess.run([str(exe), '--headless', '--convert-to', 'pdf', '--outdir', str(tmp), str(origen)],
                       creationflags=SIN_VENTANA, capture_output=True, timeout=300)
        hechos = list(tmp.glob('*.pdf'))
        if not hechos:
            raise RuntimeError('LibreOffice no pudo convertirlo')
        shutil.move(str(hechos[0]), destino)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def hay_office(tipo):
    clase = {'ppt': 'PowerPoint.Application', 'word': 'Word.Application', 'excel': 'Excel.Application'}[tipo]
    try:
        import winreg
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, clase + r'\CLSID'))
        return True
    except OSError:
        return False


# ---------------------------------------------------------------- imagenes
def imagen_a_pdf(origen: Path, destino: Path):
    import pymupdf
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QImage
    img = QImage(str(origen))
    if img.isNull():
        raise RuntimeError('No se pudo abrir la imagen')
    datos = QByteArray()
    buf = QBuffer(datos)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, 'PNG')
    buf.close()
    d = pymupdf.open()
    ancho, alto = img.width() * 0.75, img.height() * 0.75  # pixeles -> puntos (96 ppp)
    pag = d.new_page(width=ancho, height=alto)
    pag.insert_image(pag.rect, stream=bytes(datos))
    d.save(destino)
    d.close()


# ---------------------------------------------------------------- texto y codigo
def leer_texto(origen: Path):
    """Devuelve el texto si el archivo es de texto; None si es binario."""
    crudo = origen.read_bytes()
    if crudo.startswith((b'\xff\xfe', b'\xfe\xff')):
        return crudo.decode('utf-16')
    if b'\x00' in crudo[:8192]:
        return None
    for cod in ('utf-8-sig', 'cp1252'):
        try:
            return crudo.decode(cod)
        except UnicodeDecodeError:
            pass
    return crudo.decode('latin-1')


def edge():
    for base in (os.environ.get('ProgramFiles(x86)', ''), os.environ.get('ProgramFiles', '')):
        exe = Path(base) / 'Microsoft' / 'Edge' / 'Application' / 'msedge.exe'
        if base and exe.exists():
            return str(exe)
    return shutil.which('msedge')


def html_de_codigo(origen: Path, texto: str) -> str:
    from pygments import highlight
    from pygments.formatters import HtmlFormatter
    from pygments.lexers import TextLexer, get_lexer_for_filename, guess_lexer
    try:
        lexer = get_lexer_for_filename(origen.name, texto)
    except Exception:
        try:
            lexer = guess_lexer(texto) if len(texto) > 40 else TextLexer()
        except Exception:
            lexer = TextLexer()
    fmt = HtmlFormatter(linenos='table', style='friendly', nobackground=True)
    cuerpo = highlight(texto.expandtabs(4), lexer, fmt)
    lineas = texto.count('\n') + (0 if texto.endswith('\n') else 1)
    return f'''<!DOCTYPE html><html lang="es"><head><meta charset="utf-8"><title>{html.escape(origen.name)}</title>
<style>
@page {{ size: A4; margin: 14mm 12mm; }}
body {{ font-family: "Segoe UI", sans-serif; color: #1d1d24; margin: 0; }}
header {{ border-bottom: 2px solid #6b3fa0; padding-bottom: 6px; margin-bottom: 10px; }}
h1 {{ font-size: 16px; margin: 0; }}
header p {{ margin: 2px 0 0; font-size: 10.5px; color: #6a6a75; word-break: break-all; }}
table.highlighttable {{ border-collapse: collapse; width: 100%; table-layout: fixed; }}
td.linenos {{ width: 3.2em; vertical-align: top; }}
td.linenos pre {{ color: #a0a0aa; text-align: right; padding-right: 8px; }}
td.code {{ vertical-align: top; }}
pre {{ margin: 0; font: 9.5px/1.45 Consolas, "Cascadia Mono", monospace; white-space: pre-wrap; word-break: break-all; }}
td.linenos pre {{ white-space: pre; }}
{fmt.get_style_defs('.highlight')}
</style></head><body>
<header><h1>{html.escape(origen.name)}</h1>
<p>{html.escape(str(origen))} · {lineas} líneas · {lexer.name}</p></header>
{cuerpo}</body></html>'''


def texto_a_pdf(origen: Path, destino: Path, texto: str):
    exe = edge()
    if not exe:
        raise RuntimeError('Falta Microsoft Edge para imprimir el texto')
    tmp = Path(tempfile.mkdtemp(prefix='todoapdf-txt-'))
    try:
        pagina = tmp / 'codigo.html'
        pagina.write_text(html_de_codigo(origen, texto), encoding='utf-8')
        salida = tmp / 'codigo.pdf'
        for modo in ('--headless', '--headless=new'):  # Edge 156 ya no imprime con el modo "new"
            subprocess.run([exe, modo, '--disable-gpu', '--no-pdf-header-footer', '--print-to-pdf-no-header',
                            f'--user-data-dir={tmp / "perfil"}', f'--print-to-pdf={salida}', pagina.as_uri()],
                           creationflags=SIN_VENTANA, capture_output=True, timeout=180)
            limite = time.time() + 45  # msedge.exe sale antes de terminar de escribir el PDF
            while time.time() < limite and not (salida.exists() and salida.stat().st_size > 0):
                time.sleep(0.25)
            if salida.exists():
                time.sleep(0.5)
                break
        if not salida.exists():
            raise RuntimeError('Edge no pudo imprimir el PDF')
        shutil.move(str(salida), destino)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- el convertidor
def convertir(ruta) -> Path:
    """Convierte un archivo y devuelve la ruta del PDF. Lanza un error con un mensaje claro si no puede."""
    origen = Path(ruta).resolve()
    if not origen.is_file():
        raise RuntimeError('No existe el archivo')
    ext = origen.suffix.lower()
    if ext == '.pdf':
        return origen
    destino = nombre_salida(origen)
    if destino.exists():
        destino.unlink()
    tipo = 'ppt' if ext in EXT_PPT else 'word' if ext in EXT_WORD else 'excel' if ext in EXT_EXCEL else None
    if tipo:
        if hay_office(tipo):
            try:
                office_a_pdf(origen, destino, tipo)
            except Exception as e:
                if not soffice():
                    raise RuntimeError(f'Office no pudo: {e}')
                libreoffice_a_pdf(origen, destino)
        else:
            libreoffice_a_pdf(origen, destino)
    elif ext in EXT_IMAGEN:
        imagen_a_pdf(origen, destino)
    else:
        texto = leer_texto(origen)
        if texto is None:
            raise RuntimeError(f'No sé convertir archivos {ext or "sin extensión"} (no es texto ni Office)')
        texto_a_pdf(origen, destino, texto)
    firmar(destino, origen)
    return destino


# ---------------------------------------------------------------- pendientes (no se pierde nada)
def guardar_pendientes(rutas):
    try:
        DATOS.mkdir(parents=True, exist_ok=True)
        if rutas:
            PENDIENTES.write_text(json.dumps(list(rutas), ensure_ascii=False), encoding='utf-8')
        elif PENDIENTES.exists():
            PENDIENTES.unlink()
    except OSError:
        pass


def leer_pendientes():
    try:
        return [r for r in json.loads(PENDIENTES.read_text(encoding='utf-8')) if Path(r).exists()]
    except Exception:
        return []


# ---------------------------------------------------------------- ventana
def ventana(archivos_iniciales):
    from PySide6.QtCore import QMimeData, QObject, Qt, QThread, QUrl, Signal
    from PySide6.QtGui import QDesktopServices, QIcon
    from PySide6.QtWidgets import (QApplication, QFileDialog, QHBoxLayout, QLabel, QListWidget,
                                   QListWidgetItem, QMainWindow, QMessageBox, QPushButton,
                                   QVBoxLayout, QWidget)

    class Trabajador(QObject):
        empezo = Signal(int)
        termino = Signal(int, str, str)  # fila, pdf, error
        listo = Signal()

        def __init__(self, tareas):
            super().__init__()
            self.tareas = tareas

        def correr(self):
            for fila, ruta in self.tareas:
                self.empezo.emit(fila)
                try:
                    self.termino.emit(fila, str(convertir(ruta)), '')
                except Exception as e:
                    anotar_error(f'{ruta}\n{traceback.format_exc()}')
                    self.termino.emit(fila, '', str(e))
            self.listo.emit()

    class Ventana(QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle(f'{APP} {VERSION}')
            icono = Path(getattr(sys, '_MEIPASS', Path(__file__).parent)) / 'icono.ico'
            if icono.exists():
                self.setWindowIcon(QIcon(str(icono)))
            self.resize(640, 460)
            self.setAcceptDrops(True)
            self.hilo = None
            self.cola = []

            centro = QWidget()
            caja = QVBoxLayout(centro)
            self.zona = QLabel('Arrastra aquí tus archivos\n\nPowerPoint · Word · Excel · imágenes · código y texto')
            self.zona.setObjectName('zona')
            self.zona.setAlignment(Qt.AlignCenter)
            self.zona.setMinimumHeight(120)
            caja.addWidget(self.zona)

            self.lista = QListWidget()
            self.lista.itemDoubleClicked.connect(self.abrir_pdf)
            caja.addWidget(self.lista, 1)

            fila = QHBoxLayout()
            self.b_elegir = QPushButton('📂 Elegir archivos…')
            self.b_copiar = QPushButton('📋 Copiar PDF')
            self.b_carpeta = QPushButton('🗂 Abrir carpeta')
            self.b_copiar.setToolTip('Copia los PDF (y su ruta) para pegarlos en el chat de Claude')
            for b in (self.b_elegir, self.b_copiar, self.b_carpeta):
                fila.addWidget(b)
            self.b_elegir.clicked.connect(self.elegir)
            self.b_copiar.clicked.connect(self.copiar)
            self.b_carpeta.clicked.connect(self.abrir_carpeta)
            caja.addLayout(fila)
            self.estado = QLabel('El PDF queda junto al original. Doble clic en uno para abrirlo.')
            self.estado.setObjectName('estado')
            caja.addWidget(self.estado)
            self.setCentralWidget(centro)
            self.setStyleSheet(ESTILO)

        def dragEnterEvent(self, e):
            if e.mimeData().hasUrls():
                e.acceptProposedAction()
                self.zona.setProperty('encima', True)
                self.zona.style().polish(self.zona)

        def dragLeaveEvent(self, e):
            self.zona.setProperty('encima', False)
            self.zona.style().polish(self.zona)

        def dropEvent(self, e):
            self.dragLeaveEvent(e)
            self.agregar([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])

        def elegir(self):
            rutas, _ = QFileDialog.getOpenFileNames(self, 'Elegir archivos', str(Path.home() / 'Downloads'))
            self.agregar(rutas)

        def agregar(self, rutas):
            nuevas = []
            for r in rutas:
                p = Path(r)
                if p.is_dir():
                    nuevas += [str(x) for x in sorted(p.rglob('*')) if x.is_file() and x.suffix.lower() != '.pdf']
                elif p.is_file():
                    nuevas.append(str(p))
            for r in nuevas:
                it = QListWidgetItem(f'⏳  {Path(r).name}')
                it.setData(Qt.UserRole, r)
                it.setData(Qt.UserRole + 1, '')
                self.lista.addItem(it)
                self.cola.append((self.lista.count() - 1, r))
            self.guardar()
            self.siguiente()

        def guardar(self):
            guardar_pendientes([r for _, r in self.cola] + list(getattr(self, 'en_curso', [])))

        def siguiente(self):
            if self.hilo is not None or not self.cola:
                return
            tareas, self.cola = self.cola, []
            self.en_curso = [r for _, r in tareas]
            self.hilo = QThread()
            self.trab = Trabajador(tareas)
            self.trab.moveToThread(self.hilo)
            self.hilo.started.connect(self.trab.correr)
            self.trab.empezo.connect(self.empezo)
            self.trab.termino.connect(self.termino)
            self.trab.listo.connect(self.hilo.quit)
            self.hilo.finished.connect(self.fin_lote)
            self.hilo.start()

        def empezo(self, fila):
            it = self.lista.item(fila)
            it.setText(f'⚙️  {Path(it.data(Qt.UserRole)).name}  — convirtiendo…')
            self.estado.setText(f'Convirtiendo {Path(it.data(Qt.UserRole)).name}…')

        def termino(self, fila, pdf, error):
            it = self.lista.item(fila)
            nombre = Path(it.data(Qt.UserRole)).name
            if pdf:
                it.setData(Qt.UserRole + 1, pdf)
                it.setText(f'✅  {nombre}  →  {Path(pdf).name}')
                it.setToolTip(pdf)
            else:
                it.setText(f'❌  {nombre}  — {error}')
            if it.data(Qt.UserRole) in self.en_curso:
                self.en_curso.remove(it.data(Qt.UserRole))
            self.guardar()

        def fin_lote(self):
            self.hilo.deleteLater()
            self.hilo = None
            hechos = len(self.pdfs())
            self.estado.setText(f'Listo: {hechos} PDF. «Copiar PDF» y pégalos en el chat, o doble clic para abrir uno.')
            self.siguiente()

        def pdfs(self):
            return [self.lista.item(i).data(Qt.UserRole + 1) for i in range(self.lista.count())
                    if self.lista.item(i).data(Qt.UserRole + 1)]

        def elegidos(self):
            sel = [it.data(Qt.UserRole + 1) for it in self.lista.selectedItems() if it.data(Qt.UserRole + 1)]
            return sel or self.pdfs()

        def copiar(self):
            pdfs = self.elegidos()
            if not pdfs:
                self.estado.setText('Todavía no hay PDF para copiar.')
                return
            m = QMimeData()
            m.setUrls([QUrl.fromLocalFile(p) for p in pdfs])
            m.setText('\n'.join(pdfs))
            QApplication.clipboard().setMimeData(m)
            self.estado.setText(f'Copiado: {len(pdfs)} PDF. Pégalos en el chat (Ctrl+V).')

        def abrir_carpeta(self):
            pdfs = self.elegidos()
            if pdfs:
                subprocess.Popen(['explorer.exe', '/select,', pdfs[-1]])

        def abrir_pdf(self, it):
            pdf = it.data(Qt.UserRole + 1)
            if pdf:
                QDesktopServices.openUrl(QUrl.fromLocalFile(pdf))

        def closeEvent(self, e):
            if self.hilo is not None:
                r = QMessageBox.question(self, APP, 'Todavía está convirtiendo. Si cierras, al abrir de nuevo '
                                         'te ofrezco terminar los que falten. ¿Cerrar?')
                if r != QMessageBox.Yes:
                    e.ignore()
                    return
                self.guardar()
            e.accept()

    global VENTANA
    app = QApplication.instance() or QApplication(sys.argv[:1])
    v = VENTANA = Ventana()
    v.show()
    pendientes = [r for r in leer_pendientes() if r not in archivos_iniciales]
    if pendientes:
        r = QMessageBox.question(v, APP, f'La última vez quedaron {len(pendientes)} archivo(s) sin convertir. '
                                 '¿Los convierto ahora?')
        if r != QMessageBox.Yes:
            guardar_pendientes([])
            pendientes = []
    v.agregar(pendientes + list(archivos_iniciales))
    return app.exec()


ESTILO = '''
QMainWindow, QWidget { background: #f7f6fb; color: #1d1d24; font: 10pt "Segoe UI"; }
QLabel#zona { border: 2px dashed #b9a6d8; border-radius: 14px; background: #ffffff; color: #6b3fa0;
              font: 600 12pt "Segoe UI"; padding: 12px; }
QLabel#zona[encima="true"] { background: #efe7fb; border-color: #6b3fa0; }
QListWidget { background: #ffffff; border: 1px solid #e2deea; border-radius: 10px; padding: 4px; }
QListWidget::item { padding: 6px 4px; }
QListWidget::item:selected { background: #efe7fb; color: #1d1d24; }
QPushButton { background: #6b3fa0; color: white; border: none; border-radius: 8px; padding: 8px 14px; font-weight: 600; }
QPushButton:hover { background: #5a3388; }
QPushButton:pressed { background: #4a2a70; }
QLabel#estado { color: #6a6a75; font-size: 9pt; }
'''


# ---------------------------------------------------------------- terminal y autoprueba
def modo_cli(rutas):
    malos = 0
    for r in rutas:
        try:
            print(f'OK    {r}\n   -> {convertir(r)}', flush=True)
        except Exception as e:
            malos += 1
            anotar_error(f'{r}\n{traceback.format_exc()}')
            print(f'FALLO {r}\n   -> {e}', flush=True)
    return 1 if malos else 0


def autoprueba():
    import pymupdf
    from PySide6.QtGui import QColor, QImage
    tmp = Path(tempfile.mkdtemp(prefix='todoapdf-prueba-'))
    resultados = []
    try:
        (tmp / 'hola.py').write_text('def saludar(nombre):\n    print(f"Hola {nombre}")\n\nsaludar("Ana")\n', encoding='utf-8')
        (tmp / 'notas.txt').write_text('Texto con acentos: canción, año, ñandú.\n' * 120, encoding='cp1252')
        img = QImage(400, 300, QImage.Format_RGB32)
        img.fill(QColor('#6b3fa0'))
        img.save(str(tmp / 'foto.png'))
        (tmp / 'binario.xyz').write_bytes(b'\x00\x01\x02' * 100)
        for nombre, paginas in (('hola.py', 1), ('notas.txt', 2), ('foto.png', 1)):
            try:
                pdf = convertir(tmp / nombre)
                with pymupdf.open(pdf) as d:
                    total = d.page_count
                    texto = d[0].get_text()
                bien = total >= paginas and hecho_por_mi(pdf)
                if nombre == 'hola.py':
                    bien = bien and 'saludar' in texto
                resultados.append((nombre, bien, f'{total} pág.'))
            except Exception as e:
                resultados.append((nombre, False, str(e)))
        try:
            convertir(tmp / 'binario.xyz')
            resultados.append(('binario.xyz rechazado', False, 'no dio error'))
        except RuntimeError:
            resultados.append(('binario.xyz rechazado', True, ''))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    for nombre, bien, nota in resultados:
        print(f'{"OK   " if bien else "FALLA"} {nombre} {nota}')
    todo = all(b for _, b, _ in resultados)
    print(f'autoprueba {APP} {VERSION}: {"OK" if todo else "FALLO"}')
    return 0 if todo else 1


def limpiar_entorno_exe():
    """En el .exe, PyInstaller cambia la carpeta de DLL y el PATH, y los programas que lanzamos
    (Edge, PowerShell) los heredan y fallan. Se dejan como en Windows normal."""
    if not getattr(sys, 'frozen', False):
        return
    try:
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    except Exception:
        pass
    interna = getattr(sys, '_MEIPASS', '')
    if interna:
        os.environ['PATH'] = os.pathsep.join(x for x in os.environ.get('PATH', '').split(os.pathsep)
                                             if x and not x.startswith(interna))
    for var in ('QT_PLUGIN_PATH', 'QML2_IMPORT_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH'):
        os.environ.pop(var, None)


def main():
    args = sys.argv[1:]
    limpiar_entorno_exe()
    if sys.stdout is None:  # .exe sin consola: lo que se imprime va a un archivo
        DATOS.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(DATOS / 'salida.txt', 'w', encoding='utf-8')
    if args[:1] == ['--autoprueba']:
        return autoprueba()
    if args[:1] == ['--cli']:
        return modo_cli(args[1:])
    if args[:1] == ['--version']:
        print(VERSION)
        return 0
    sys.excepthook = lambda t, v, tb: anotar_error(''.join(traceback.format_exception(t, v, tb)))
    return ventana(args)


if __name__ == '__main__':
    sys.exit(main())
