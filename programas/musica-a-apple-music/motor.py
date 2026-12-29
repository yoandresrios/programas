"""Motor de Musica a Apple Music: conversion, etiquetas y envio a Apple Music. Trabaja solo con archivos tuyos.

Sin interfaz: lo usa la ventana (mp3_a_apple_music.pyw) y se puede probar por separado.
"""
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

APP = 'Música a Apple Music'
VERSION = '1.0'
DATOS = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / APP
BIN = DATOS / 'bin'
ERRORES = DATOS / 'errores.log'
COLA = DATOS / 'cola.json'
AJUSTES = DATOS / 'ajustes.json'
CARPETA = Path.home() / 'Music' / APP
SIN_VENTANA = 0x08000000 if sys.platform == 'win32' else 0  # CREATE_NO_WINDOW

FFMPEG = 'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip'
EXT_MEDIOS = {'.mp3', '.m4a', '.aac', '.wav', '.flac', '.ogg', '.opus', '.wma', '.aiff', '.aif', '.alac',
              '.mp4', '.mkv', '.webm', '.mov', '.avi', '.wmv', '.flv', '.m4v', '.3gp', '.mpeg', '.mpg', '.ts'}
CALIDADES = {'320': ['-b:a', '320k'], 'v0': ['-q:a', '0']}


def registrar(texto):
    try:
        DATOS.mkdir(parents=True, exist_ok=True)
        with open(ERRORES, 'a', encoding='utf-8') as f:
            f.write(f'{datetime.datetime.now():%Y-%m-%d %H:%M:%S}  v{VERSION}  {texto}\n')
    except OSError:
        pass


def correr(args, **kw):
    return subprocess.run([str(a) for a in args], capture_output=True, text=True, encoding='utf-8',
                          errors='replace', creationflags=SIN_VENTANA, **kw)


# ---------------------------------------------------------------- herramientas
def ruta_herramienta(nombre):
    """Busca ffmpeg o ffprobe: primero en la carpeta propia, luego en el sistema. None si no esta."""
    if (BIN / f'{nombre}.exe').exists():
        return BIN / f'{nombre}.exe'
    encontrado = shutil.which(nombre)
    return Path(encontrado) if encontrado else None


def _bajar(url, destino, aviso=None):
    with urllib.request.urlopen(url, timeout=60) as r:
        total = int(r.headers.get('Content-Length') or 0)
        hecho = 0
        with open(destino, 'wb') as f:
            while True:
                bloque = r.read(1 << 16)
                if not bloque:
                    break
                f.write(bloque)
                hecho += len(bloque)
                if aviso and total:
                    aviso(hecho / total)


def preparar_herramientas(aviso=lambda texto, fraccion: None):
    """ffmpeg es lo unico que hace falta (la primera vez se baja de su pagina en GitHub). Devuelve lo que falte."""
    archivos = ('ffmpeg.exe', 'ffprobe.exe')
    if not all(ruta_herramienta(Path(a).stem) for a in archivos):
        BIN.mkdir(parents=True, exist_ok=True)
        zip_tmp = BIN / 'ffmpeg.zip'
        _bajar(FFMPEG, zip_tmp, lambda p: aviso('Bajando ffmpeg (solo la primera vez)…', p))
        with zipfile.ZipFile(zip_tmp) as z:
            for miembro in z.namelist():
                if Path(miembro).name in archivos:
                    with z.open(miembro) as src, open(BIN / Path(miembro).name, 'wb') as dst:
                        shutil.copyfileobj(src, dst)
        zip_tmp.unlink(missing_ok=True)
    return [Path(a).stem for a in archivos if not ruta_herramienta(Path(a).stem)]


# ---------------------------------------------------------------- textos
BASURA = re.compile(
    r'\s*[\(\[]\s*(?:official\s*)?(?:music\s*|lyrics?\s*|lyric\s*|hd\s*|4k\s*)?'
    r'(?:video|audio|visuali[sz]er|clip)(?:\s*(?:oficial|official|hd|4k))?\s*[\)\]]'
    r'|\s*[\(\[]\s*(?:video|audio|clip)\s*oficial\s*[\)\]]'
    r'|\s*[\(\[]\s*(?:letra|lyrics?|con letra|hd|hq|4k|explicit|official)\s*[\)\]]', re.I)
SEPARADORES = (' - ', ' – ', ' — ', ' | ')


def limpiar_titulo(titulo):
    titulo = BASURA.sub('', titulo or '').strip()
    titulo = re.sub(r'\s*\|.*$', '', titulo)  # "Cancion | Canal" -> "Cancion"
    return re.sub(r'\s{2,}', ' ', titulo).strip(' -–—')


def limpiar_artista(nombre):
    nombre = re.sub(r'\s*-\s*Topic$', '', nombre or '', flags=re.I)
    nombre = re.sub(r'(VEVO|\s*Official(?: Channel)?)$', '', nombre, flags=re.I)
    return nombre.strip()


def datos_cancion(info):
    """De las etiquetas o del nombre del archivo saca titulo, artista, album y año, ya limpios."""
    artistas = info.get('artists')
    artista = ', '.join(artistas) if artistas else (info.get('artist') or info.get('creator') or '')
    titulo = info.get('track') or ''
    if not titulo:
        titulo = limpiar_titulo(info.get('title') or '')
        for sep in SEPARADORES:
            if sep in titulo:
                izq, titulo = titulo.split(sep, 1)
                artista = artista or izq
                break
    artista = limpiar_artista(artista) or limpiar_artista(info.get('uploader') or info.get('channel') or '')
    titulo = limpiar_titulo(titulo) or 'Sin título'
    album = info.get('album') or titulo
    fecha = str(info.get('release_year') or info.get('release_date') or info.get('upload_date') or '')[:4]
    return {'titulo': titulo, 'artista': artista or 'Desconocido', 'album': album,
            'año': fecha if fecha.isdigit() else '', 'origen': info.get('webpage_url') or ''}


def nombre_archivo(artista, titulo):
    nombre = f'{artista} - {titulo}' if artista and artista != 'Desconocido' else titulo
    nombre = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '', nombre).strip(' .')
    return (nombre[:150] or 'cancion') + '.mp3'


# ---------------------------------------------------------------- lectura del archivo
def info_local(ruta):
    """Titulo/artista/album de un archivo de audio o video (de sus etiquetas o de su nombre)."""
    r = correr([ruta_herramienta('ffprobe'), '-v', 'quiet', '-print_format', 'json',
                '-show_format', '-show_streams', ruta], timeout=60)
    datos = json.loads(r.stdout or '{}')
    tags = {k.lower(): v for k, v in (datos.get('format', {}).get('tags') or {}).items()}
    streams = datos.get('streams') or []
    if not any(s.get('codec_type') == 'audio' for s in streams):
        raise RuntimeError('Ese archivo no tiene sonido.')
    base = {'title': tags.get('title') or Path(ruta).stem, 'artist': tags.get('artist') or '',
            'album': tags.get('album') or '', 'release_year': (tags.get('date') or '')[:4]}
    datos_c = datos_cancion(base)
    duracion = float(datos.get('format', {}).get('duration') or 0)
    portada_adjunta = any(s.get('disposition', {}).get('attached_pic') for s in streams)
    video = any(s.get('codec_type') == 'video' and not s.get('disposition', {}).get('attached_pic')
                for s in streams)
    return datos_c, duracion, portada_adjunta, video


def portada_local(ruta, carpeta_tmp, duracion, adjunta, video):
    destino = Path(carpeta_tmp) / 'portada_local.jpg'
    ff = ruta_herramienta('ffmpeg')
    if adjunta:
        args = [ff, '-y', '-v', 'error', '-i', ruta, '-map', '0:v', '-map', '-0:V', '-frames:v', '1', destino]
    elif video:  # un fotograma a un tercio del video
        args = [ff, '-y', '-v', 'error', '-ss', f'{duracion / 3:.1f}', '-i', ruta, '-frames:v', '1', destino]
    else:
        return None
    correr(args, timeout=120)
    return destino if destino.exists() and destino.stat().st_size else None


# ---------------------------------------------------------------- conversion y etiquetas
def a_mp3(origen, destino, calidad='320', detener=lambda: False):
    args = [ruta_herramienta('ffmpeg'), '-y', '-v', 'error', '-i', origen, '-map', '0:a:0', '-vn',
            '-c:a', 'libmp3lame', *CALIDADES.get(calidad, CALIDADES['320']), '-map_metadata', '-1',
            '-id3v2_version', '3', destino]
    r = correr(args, timeout=3600)
    if detener():
        Path(destino).unlink(missing_ok=True)
        raise InterruptedError('Cancelado')
    if r.returncode != 0 or not Path(destino).exists():
        raise RuntimeError('No se pudo convertir a MP3: ' + (r.stderr.strip().splitlines() or ['?'])[-1])


def portada_cuadrada(origen, lado=1000):
    """Recorta el centro en cuadrado y devuelve JPEG en bytes."""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
    from PySide6.QtGui import QImage
    img = QImage(str(origen))
    if img.isNull():
        return None
    l = min(img.width(), img.height())
    img = img.copy((img.width() - l) // 2, (img.height() - l) // 2, l, l)
    if l > lado:
        img = img.scaled(lado, lado, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    datos = QByteArray()
    buf = QBuffer(datos)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, 'JPG', 92)
    return bytes(datos)


def etiquetar(mp3, datos, portada_jpg=None):
    from mutagen.id3 import APIC, COMM, ID3, TALB, TDRC, TIT2, TPE1, TPE2
    tags = ID3()
    tags.add(TIT2(encoding=3, text=datos['titulo']))
    tags.add(TPE1(encoding=3, text=datos['artista']))
    tags.add(TPE2(encoding=3, text=datos['artista']))
    tags.add(TALB(encoding=3, text=datos['album']))
    if datos.get('año'):
        tags.add(TDRC(encoding=3, text=datos['año']))
    if datos.get('origen'):
        tags.add(COMM(encoding=3, lang='spa', desc='', text=datos['origen']))
    if portada_jpg:
        tags.add(APIC(encoding=3, mime='image/jpeg', type=3, desc='Portada', data=portada_jpg))
    tags.save(mp3, v2_version=3)


def destino_libre(carpeta, nombre):
    """Si ya existe una cancion con ese nombre, devuelve (ruta, True) para no duplicarla."""
    ruta = Path(carpeta) / nombre
    return ruta, ruta.exists()


def procesar(entrada, calidad='320', carpeta=None, aviso=lambda f, t: None, detener=lambda: False):
    """Archivo -> MP3 etiquetado en `carpeta`. Devuelve {'ruta', 'datos', 'repetida'}."""
    carpeta = Path(carpeta or CARPETA)
    carpeta.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='mp3am_') as tmp:
        audio = Path(entrada)
        if not audio.exists():
            raise RuntimeError('El archivo ya no está ahí.')
        aviso(0.1, 'Leyendo la canción…')
        datos, duracion, adjunta, video = info_local(audio)
        portada = portada_local(audio, tmp, duracion, adjunta, video)
        ruta, repetida = destino_libre(carpeta, nombre_archivo(datos['artista'], datos['titulo']))
        jpg = portada_cuadrada(portada) if portada else None
        if repetida:
            return {'ruta': str(ruta), 'datos': datos, 'repetida': True, 'portada': jpg}
        aviso(0.85, 'Convirtiendo a MP3…')
        parcial = ruta.with_suffix('.parcial.mp3')
        a_mp3(audio, parcial, calidad, detener)
        etiquetar(parcial, datos, jpg)
        os.replace(parcial, ruta)  # aparece completo de una vez: nunca queda un MP3 a medias
        aviso(1, 'Listo')
        return {'ruta': str(ruta), 'datos': datos, 'repetida': False, 'portada': jpg}


# ---------------------------------------------------------------- Apple Music
FAMILIA_AM = 'AppleInc.AppleMusicWin_nzyj5cx40ttqa'
BIBLIOTECA_AM = Path.home() / 'Music' / 'Apple Music' / 'Apple Music Library.musiclibrary' / 'Library.musicdb'


def apple_music_instalado():
    return (Path.home() / 'AppData' / 'Local' / 'Microsoft' / 'WindowsApps' / 'AppleMusic.exe').exists()


def _win():
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    k = ctypes.windll.kernel32
    u.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM), wintypes.LPARAM]
    u.EnumChildWindows.argtypes = [wintypes.HWND, ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM),
                                   wintypes.LPARAM]
    u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u.SendMessageW.restype = wintypes.LPARAM
    return ctypes, wintypes, u, k


def _nombre_proceso(pid):
    ctypes, wintypes, u, k = _win()
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ''
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(1024)
        k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n))
        return Path(buf.value).name.lower()
    finally:
        k.CloseHandle(h)


def _ventanas(clase=None, pid=None, visibles=True):
    ctypes, wintypes, u, k = _win()
    halladas = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cada(hwnd, _):
        if visibles and not u.IsWindowVisible(hwnd):
            return True
        if clase:
            b = ctypes.create_unicode_buffer(256)
            u.GetClassNameW(hwnd, b, 256)
            if b.value != clase:
                return True
        p = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if pid is not None and p.value != pid:
            return True
        halladas.append((hwnd, p.value))
        return True

    u.EnumWindows(cada, 0)
    return halladas


def _ventana_apple_music():
    ctypes, wintypes, u, k = _win()
    for hwnd, pid in _ventanas():
        if _nombre_proceso(pid) == 'applemusic.exe':
            b = ctypes.create_unicode_buffer(256)
            u.GetWindowTextW(hwnd, b, 256)
            if b.value == 'Apple Music':
                return hwnd, pid
    return None, None


def _al_frente(hwnd):
    ctypes, wintypes, u, k = _win()
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, 9)  # SW_RESTORE
    # Una pulsacion propia hace que Windows nos deje cambiar el foco. Shift y no Alt: en Apple Music
    # el Alt enciende las "sugerencias de teclas" (LS, LR...) y se traga el Ctrl+O siguiente.
    u.keybd_event(0x10, 0, 0, 0)
    u.keybd_event(0x10, 0, 2, 0)
    u.SetForegroundWindow(hwnd)
    time.sleep(0.4)
    return u.GetForegroundWindow() == hwnd


def _teclas(*vks):
    ctypes, wintypes, u, k = _win()
    for vk in vks:
        u.keybd_event(vk, 0, 0, 0)
    for vk in reversed(vks):
        u.keybd_event(vk, 0, 2, 0)


def _hijo(padre, clase=None, ident=None):
    ctypes, wintypes, u, k = _win()
    encontrado = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cada(hwnd, _):
        if clase:
            b = ctypes.create_unicode_buffer(256)
            u.GetClassNameW(hwnd, b, 256)
            if b.value != clase:
                return True
        if ident is not None and u.GetDlgCtrlID(hwnd) != ident:
            return True
        encontrado.append(hwnd)
        return False

    u.EnumChildWindows(padre, cada, 0)
    return encontrado[0] if encontrado else None


def _poner_texto(hwnd, texto):
    ctypes, wintypes, u, k = _win()
    buf = ctypes.create_unicode_buffer(texto)
    u.SendMessageW(hwnd, 0x000C, 0, ctypes.addressof(buf))  # WM_SETTEXT (Windows lo copia al otro proceso)


def _esperar(condicion, segundos, paso=0.25):
    fin = time.time() + segundos
    while time.time() < fin:
        r = condicion()
        if r:
            return r
        time.sleep(paso)
    return None


def _dialogo_abrir(hwnd_am):
    """El dialogo "Abrir" de una app de la Store no es de Apple Music: lo dibuja pickerhost.exe.
    Se reconoce porque su ventana duena (GW_OWNER) es la de Apple Music."""
    ctypes, wintypes, u, k = _win()
    for h, _ in _ventanas(clase='#32770'):
        if u.GetWindow(h, 4) == hwnd_am:
            return h
    return None


def abrir_apple_music(espera=45):
    hwnd, pid = _ventana_apple_music()
    if hwnd:
        return hwnd, pid
    # Por el Explorador: asi se abre como usuario normal aunque este programa corra como admin
    subprocess.Popen(['explorer.exe', f'shell:AppsFolder\\{FAMILIA_AM}!App'], creationflags=SIN_VENTANA)
    r = _esperar(lambda: _ventana_apple_music()[0] and _ventana_apple_music(), espera, 0.5)
    if not r:
        return None, None
    time.sleep(4)  # que termine de cargar la biblioteca
    return r


def agregar_a_apple_music(rutas, aviso=lambda texto: None):
    """Hace lo mismo que Apple Music > Biblioteca > Agregar archivos (Ctrl+O): abre el dialogo,
    escribe las canciones y pulsa Abrir. Apple Music no copia los MP3: los lee de su carpeta,
    y con "Sincronizar biblioteca" los sube a la nube para el iPhone. Devuelve (ok, mensaje)."""
    if sys.platform != 'win32':
        return False, 'Solo funciona en Windows.'
    if not apple_music_instalado():
        return False, 'Apple Music no está instalado (búscalo en Microsoft Store).'
    rutas = [str(Path(r)) for r in rutas if Path(r).exists()]
    if not rutas:
        return False, 'No hay canciones para agregar.'
    ctypes, wintypes, u, k = _win()
    aviso('Abriendo Apple Music…')
    hwnd, pid = abrir_apple_music()
    if not hwnd:
        return False, 'No se pudo abrir Apple Music.'
    antes = BIBLIOTECA_AM.stat().st_mtime if BIBLIOTECA_AM.exists() else 0
    previa = u.GetForegroundWindow()
    agregadas = 0
    for i in range(0, len(rutas), 12):  # en tandas: el cuadro de nombre no admite textos enormes
        tanda = rutas[i:i + 12]
        aviso(f'Agregando a Apple Music ({min(i + 12, len(rutas))}/{len(rutas)})…')
        dlg = None
        for _ in range(3):
            if not _al_frente(hwnd):  # sin Apple Music delante no se pulsa nada: las teclas irian a otra ventana
                time.sleep(0.7)
                continue
            _teclas(0x1B)  # Esc: cierra menus o sugerencias de teclas que se hayan quedado abiertas
            time.sleep(0.3)
            _teclas(0x11, 0x4F)  # Ctrl+O = Agregar archivos a la biblioteca
            dlg = _esperar(lambda: _dialogo_abrir(hwnd), 6)
            if dlg:
                break
            _teclas(0x1B)  # Esc por si habia un menu o un cuadro de busqueda con el foco
        if not dlg:
            return False, 'Apple Music no abrió su ventana de "Agregar archivos".'
        caja = _esperar(lambda: _hijo(_hijo(dlg, ident=1148) or dlg, clase='Edit'), 5)
        if not caja:
            _teclas(0x1B)
            return False, 'No encontré el cuadro de nombre en la ventana de Apple Music.'
        boton = u.GetDlgItem(dlg, 1)  # IDOK = "Abrir"
        carpetas = {str(Path(r).parent) for r in tanda}
        if len(carpetas) == 1:  # ir a la carpeta y escribir solo los nombres
            _poner_texto(caja, carpetas.pop())
            u.SendMessageW(boton, 0x00F5, 0, 0)  # BM_CLICK: navega, el dialogo sigue abierto
            time.sleep(0.8)
            texto = ' '.join(f'"{Path(r).name}"' for r in tanda) if len(tanda) > 1 else tanda[0]
        else:
            texto = ' '.join(f'"{r}"' for r in tanda)
        caja = _hijo(_hijo(dlg, ident=1148) or dlg, clase='Edit') or caja
        _poner_texto(caja, texto)
        u.SendMessageW(boton, 0x00F5, 0, 0)
        if not _esperar(lambda: not u.IsWindow(dlg) or not u.IsWindowVisible(dlg), 10):
            error = _dialogo_abrir(hwnd)
            _teclas(0x1B)
            _teclas(0x1B)
            return False, 'Apple Music no aceptó los archivos.' + (' (mostró un aviso)' if error else '')
        agregadas += len(tanda)
        time.sleep(1)
    cambio = _esperar(lambda: BIBLIOTECA_AM.exists() and BIBLIOTECA_AM.stat().st_mtime != antes, 30, 1)
    if previa:
        _al_frente(previa)
    if not cambio:
        return False, 'Apple Music recibió las canciones pero no confirmó que entraran (revisa "Agregado recientemente").'
    cuantas = '1 canción' if agregadas == 1 else f'{agregadas} canciones'
    return True, f'{cuantas} en tu biblioteca. Con "Sincronizar biblioteca" activado, también llega a tu iPhone.'


# ---------------------------------------------------------------- cola y ajustes (autoguardado)
def guardar_json(ruta, datos):
    try:
        DATOS.mkdir(parents=True, exist_ok=True)
        tmp = Path(ruta).with_suffix('.tmp')
        tmp.write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding='utf-8')
        os.replace(tmp, ruta)
    except OSError as e:
        registrar(f'No se pudo guardar {ruta}: {e}')


def leer_json(ruta, defecto):
    try:
        return json.loads(Path(ruta).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return defecto
