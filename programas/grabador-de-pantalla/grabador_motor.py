"""Motor del Grabador de Pantalla: graba clips (pantalla + audio de la PC + microfono opcional) y los une
en un solo MP4. Sin interfaz: lo usa grabador.pyw y se puede probar por separado.

Cada clip son archivos sueltos en la carpeta de la sesion (video .mkv + audio crudo .raw). Asi pausar y
seguir es instantaneo, y si el programa se cierra de golpe los clips siguen ahi para unirlos despues.
"""
import datetime
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

APP = 'Grabador de Pantalla'
VERSION = '1.0'
DATOS = Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / APP
BIN = DATOS / 'bin'
SESION = DATOS / 'sesion'
ERRORES = DATOS / 'errores.log'
AJUSTES = DATOS / 'ajustes.json'
CARPETA = Path.home() / 'Videos' / 'Grabaciones'
SIN_VENTANA = 0x08000000 if sys.platform == 'win32' else 0
TASA = 48000  # muestras por segundo del audio
FFMPEG_ZIP = 'https://github.com/yt-dlp/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip'

# Codificadores en orden de preferencia: los de la tarjeta grafica no cargan el procesador.
# (nombre, filtro tras ddagrab, argumentos; {q} = calidad, menor es mejor)
CODIFICADORES = [
    ('h264_nvenc', '', ['-c:v', 'h264_nvenc', '-preset', 'p4', '-rc', 'vbr', '-cq', '{q}', '-b:v', '0']),
    ('h264_qsv', ',hwmap=derive_device=qsv,format=qsv', ['-c:v', 'h264_qsv', '-global_quality', '{q}']),
    ('h264_amf', '', ['-c:v', 'h264_amf', '-quality', 'balanced', '-rc', 'cqp', '-qp_i', '{q}', '-qp_p', '{q}']),
    ('libx264', ',hwdownload,format=bgra', ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '{q}',
                                            '-pix_fmt', 'yuv420p']),
]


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


def leer_json(ruta, defecto):
    try:
        return json.loads(Path(ruta).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return defecto


def guardar_json(ruta, datos):
    try:
        Path(ruta).parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(ruta).with_suffix('.tmp')
        tmp.write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding='utf-8')
        os.replace(tmp, ruta)
    except OSError as e:
        registrar(f'No se pudo guardar {ruta}: {e}')


# ---------------------------------------------------------------- ffmpeg
def herramienta(nombre):
    """ffmpeg o ffprobe: la copia propia (si se bajo) o la del sistema."""
    if (BIN / f'{nombre}.exe').exists():
        return BIN / f'{nombre}.exe'
    encontrado = shutil.which(f'{nombre}.exe')
    return Path(encontrado) if encontrado else None


def preparar_ffmpeg(aviso=lambda fraccion: None):
    """Si la PC no tiene ffmpeg, baja el oficial (una vez, ~150 MB). Devuelve True si quedo listo."""
    if herramienta('ffmpeg') and herramienta('ffprobe'):
        return True
    BIN.mkdir(parents=True, exist_ok=True)
    zip_tmp = BIN / 'ffmpeg.zip'
    with urllib.request.urlopen(FFMPEG_ZIP, timeout=60) as r, open(zip_tmp, 'wb') as f:
        total, hecho = int(r.headers.get('Content-Length') or 0), 0
        while bloque := r.read(1 << 16):
            f.write(bloque)
            hecho += len(bloque)
            if total:
                aviso(hecho / total)
    with zipfile.ZipFile(zip_tmp) as z:
        for miembro in z.namelist():
            if Path(miembro).name in ('ffmpeg.exe', 'ffprobe.exe'):
                with z.open(miembro) as src, open(BIN / Path(miembro).name, 'wb') as dst:
                    shutil.copyfileobj(src, dst)
    zip_tmp.unlink(missing_ok=True)
    return bool(herramienta('ffmpeg') and herramienta('ffprobe'))


def duracion(ruta):
    r = correr([herramienta('ffprobe'), '-v', 'error', '-show_entries', 'format=duration',
                '-of', 'default=nw=1:nk=1', ruta], timeout=60)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def _args_video(codificador, fps, calidad, salida, monitor=0):
    nombre, filtro, args = next(c for c in CODIFICADORES if c[0] == codificador)
    # ddagrab = "Desktop Duplication": copia la pantalla desde la tarjeta grafica, casi sin gastar CPU
    entrada = f'ddagrab=output_idx={monitor}:framerate={fps}:draw_mouse=1{filtro}'
    return ([herramienta('ffmpeg'), '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', entrada]
            + [a.replace('{q}', str(calidad)) for a in args] + ['-g', str(fps * 2), str(salida)])


def elegir_codificador(fps=30):
    """Prueba cada codificador 1 segundo y devuelve el primero que da un video valido (yuv420p, el que
    aceptan iPhone, WhatsApp y todos). En una PC con NVIDIA sale h264_nvenc; con Intel, h264_qsv."""
    prueba = DATOS / 'prueba_codificador.mkv'
    DATOS.mkdir(parents=True, exist_ok=True)
    for nombre, _, _ in CODIFICADORES:
        prueba.unlink(missing_ok=True)
        args = _args_video(nombre, fps, 23, prueba)
        args[args.index('-i') + 2:args.index('-i') + 2] = ['-t', '1']
        correr(args, timeout=60)
        if prueba.exists() and prueba.stat().st_size > 1000:
            r = correr([herramienta('ffprobe'), '-v', 'error', '-select_streams', 'v:0',
                        '-show_entries', 'stream=pix_fmt', '-of', 'default=nw=1:nk=1', prueba], timeout=30)
            if r.stdout.strip() == 'yuv420p':
                prueba.unlink(missing_ok=True)
                return nombre
    prueba.unlink(missing_ok=True)
    return None


# ---------------------------------------------------------------- audio
# soundcard usa COM (componentes de Windows) en modo multihilo. NUNCA se toca desde el hilo principal:
# la ventana (Qt) necesita ahi el modo STA para el portapapeles, los dialogos y arrastrar archivos.
# Por eso solo se usa dentro de hilos propios, y cada hilo inicia su COM (soundcard solo lo hace en el
# primer hilo que lo importa).
def _iniciar_com():
    """COM en modo multihilo, el mismo que usa soundcard (si no, cada hilo nuevo falla con 0x800401f0)."""
    try:
        import ctypes
        ctypes.windll.ole32.CoInitializeEx(None, 0)
    except Exception:
        pass


def _en_hilo(funcion, espera=10):
    """Corre algo de soundcard en un hilo aparte (ver arriba) y devuelve su resultado."""
    caja = {}

    def tarea():
        try:
            import soundcard  # noqa: F401  (la primera vez inicia COM en este hilo)
            _iniciar_com()
            caja['r'] = funcion()
        except Exception as e:
            caja['e'] = e
    h = threading.Thread(target=tarea, daemon=True)
    h.start()
    h.join(espera)
    if 'e' in caja:
        raise caja['e']
    return caja.get('r')


def dispositivos_mic():
    def listar():
        import soundcard as sc
        return [m.name for m in sc.all_microphones(include_loopback=False)]
    return _en_hilo(listar) or []


class GrabadorAudio(threading.Thread):
    """Graba un dispositivo a un archivo .raw (PCM 16 bits, 48 kHz) en un hilo propio.
    - loopback=True: lo que suena en la PC (la salida por defecto: altavoces o audifonos).
    - loopback=False: el microfono.
    Windows no manda nada mientras la PC esta en silencio; para que el audio no se adelante al video,
    los huecos se rellenan con silencio segun el reloj."""

    def __init__(self, ruta, loopback, nombre_mic=None):
        super().__init__(daemon=True)
        self.ruta, self.loopback, self.nombre_mic = Path(ruta), loopback, nombre_mic
        self.canales = 2 if loopback else 1
        self.parar = threading.Event()
        self.listo = threading.Event()
        self.inicio = None   # time.perf_counter() del primer instante grabado
        self.error = None

    def _dispositivo(self):
        import soundcard as sc
        if self.loopback:
            return sc.get_microphone(id=str(sc.default_speaker().name), include_loopback=True)
        if self.nombre_mic:
            for m in sc.all_microphones():
                if m.name == self.nombre_mic:
                    return m
        return sc.default_microphone()

    def run(self):
        import warnings
        import numpy as np
        warnings.simplefilter('ignore')  # soundcard avisa de "discontinuidades" en silencio: ya se rellenan
        try:
            import soundcard  # noqa: F401  (la primera vez inicia COM en este hilo)
        except Exception as e:
            self.error = f'soundcard: {e}'
            registrar(self.error)
            self.listo.set()
            return
        _iniciar_com()  # en los hilos siguientes soundcard ya no lo hace: lo hacemos nosotros
        try:
            with self._dispositivo().recorder(samplerate=TASA, channels=self.canales, blocksize=1024) as r, \
                    open(self.ruta, 'wb') as f:
                self.inicio = time.perf_counter()
                escritas = 0
                self.listo.set()
                while not self.parar.is_set():
                    datos = r.record(numframes=1024)
                    if len(datos) == 0:
                        continue
                    hueco = int((time.perf_counter() - self.inicio) * TASA) - escritas - len(datos)
                    if hueco > TASA // 10:  # mas de 0,1 s sin datos: era silencio
                        f.write(bytes(hueco * self.canales * 2))
                        escritas += hueco
                    muestras = np.clip(datos.reshape(-1, self.canales), -1, 1)
                    f.write((muestras * 32767).astype('<i2').tobytes())
                    f.flush()
                    escritas += len(datos)
        except Exception as e:
            self.error = str(e)
            registrar(f'audio ({"PC" if self.loopback else "micro"}): {e}')
            self.listo.set()


# ---------------------------------------------------------------- un clip
class Clip:
    """Un tramo de grabacion: de un Ctrl+J al siguiente."""

    def __init__(self, numero, ajustes, carpeta=SESION):
        self.numero, self.ajustes = numero, ajustes
        base = Path(carpeta) / f'clip_{numero:03d}'
        self.video = base.with_suffix('.mkv')
        self.audio_pc = Path(f'{base}_pc.raw')
        self.audio_mic = Path(f'{base}_mic.raw')
        self.info = base.with_suffix('.json')
        self.proc = None
        self.hilos = []

    def empezar(self):
        Path(self.video).parent.mkdir(parents=True, exist_ok=True)
        a = self.ajustes
        if a.get('audio_pc', True):
            self.hilos.append(GrabadorAudio(self.audio_pc, True))
        if a.get('microfono', False):
            self.hilos.append(GrabadorAudio(self.audio_mic, False, a.get('nombre_mic')))
        for h in self.hilos:
            h.start()
        for h in self.hilos:
            h.listo.wait(3)
        args = _args_video(a['codificador'], a.get('fps', 30), a.get('calidad', 23), self.video)
        self.proc = subprocess.Popen([str(x) for x in args], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.PIPE, creationflags=SIN_VENTANA)

    def terminar(self):
        """Para el clip. El video y el audio paran en el mismo instante: eso sirve para alinearlos."""
        fin = time.perf_counter()
        try:
            self.proc.stdin.write(b'q')  # 'q' = que ffmpeg cierre el archivo como debe
            self.proc.stdin.flush()
        except OSError:
            pass
        for h in self.hilos:
            h.parar.set()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        error_video = self.proc.stderr.read().decode(errors='replace').strip() if self.proc.stderr else ''
        for h in self.hilos:
            h.join(2)  # si Windows se quedo esperando audio en silencio, no bloquea: el hilo es de fondo
        edad = {('pc' if h.loopback else 'mic'): (fin - h.inicio) if h.inicio else None for h in self.hilos}
        guardar_json(self.info, {'numero': self.numero, 'edad_audio': edad, 'error_video': error_video[-500:],
                                 'microfono': self.ajustes.get('microfono', False)})
        return self.video.exists() and self.video.stat().st_size > 0, error_video


# ---------------------------------------------------------------- sesion y union
def clips_de_sesion(carpeta=SESION):
    return sorted(p for p in Path(carpeta).glob('clip_*.mkv') if p.stat().st_size > 0)


def _filtro_audio(etiqueta, edad, dur):
    """Alinea un audio con su video: lo que el audio empezo antes que el video se recorta, y se rellena
    con silencio hasta durar lo mismo que el video."""
    desfase = (edad - dur) if edad else 0.0
    partes = [f'[{etiqueta}]']
    if desfase > 0:
        partes.append(f'atrim=start={desfase:.3f},asetpts=PTS-STARTPTS,')
    elif desfase < 0:
        partes.append(f'adelay={int(-desfase * 1000)}:all=1,')
    partes.append(f'apad=whole_dur={dur:.3f},atrim=end={dur:.3f}')
    return ''.join(partes)


def unir(destino, carpeta=SESION, aviso=lambda fraccion, texto: None):
    """Une todos los clips de la sesion en un solo MP4. Devuelve la ruta final."""
    carpeta, destino = Path(carpeta), Path(destino)
    clips = clips_de_sesion(carpeta)
    if not clips:
        raise RuntimeError('No hay nada grabado.')
    ff = herramienta('ffmpeg')
    listos = []
    for n, video in enumerate(clips, 1):
        aviso((n - 1) / (len(clips) + 1), f'Preparando clip {n} de {len(clips)}…')
        info = leer_json(video.with_suffix('.json'), {})
        edad = info.get('edad_audio', {})
        dur = duracion(video)
        args = [ff, '-hide_banner', '-loglevel', 'error', '-y', '-i', video]
        pistas = []
        for clave in ('pc', 'mic'):
            raw = video.with_name(f'{video.stem}_{clave}.raw')
            if raw.exists() and raw.stat().st_size > 0:
                canales = 2 if clave == 'pc' else 1
                args += ['-f', 's16le', '-ar', str(TASA), '-ac', str(canales), '-i', raw]
                pistas.append((len(pistas) + 1, edad.get(clave), canales))
        if pistas:
            filtros = []
            for i, (entrada, e, canales) in enumerate(pistas):
                f = _filtro_audio(f'{entrada}:a', e, dur)
                if canales == 1:
                    f += ',pan=stereo|c0=c0|c1=c0'  # el microfono (mono) se oye por los dos lados
                filtros.append(f + f'[a{i}]')
            if len(pistas) == 2:  # audio de la PC + microfono a la vez, sin que el volumen se dispare
                filtros.append('[a0][a1]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]')
            else:
                filtros.append('[a0]anull[a]')
        else:  # sin audio: pista de silencio (asi todos los clips se pueden unir sin recodificar)
            args += ['-f', 'lavfi', '-i', f'anullsrc=r={TASA}:cl=stereo']
            filtros = [f'[1:a]atrim=end={dur:.3f}[a]']
        salida = video.with_name(f'{video.stem}_final.mkv')
        args += ['-filter_complex', ';'.join(filtros), '-map', '0:v:0', '-map', '[a]', '-c:v', 'copy',
                 '-c:a', 'aac', '-b:a', '192k', '-ar', str(TASA), '-ac', '2', salida]
        r = correr(args, timeout=3600)
        if r.returncode != 0 or not salida.exists():
            raise RuntimeError(f'No se pudo preparar el clip {n}: ' + (r.stderr.strip().splitlines() or ['?'])[-1])
        listos.append(salida)
    aviso(len(clips) / (len(clips) + 1), 'Uniendo en un solo MP4…')
    lista = carpeta / 'lista.txt'
    lista.write_text(''.join(f"file '{p.as_posix()}'\n" for p in listos), encoding='utf-8')
    destino.parent.mkdir(parents=True, exist_ok=True)
    parcial = destino.with_suffix('.parcial.mp4')
    r = correr([ff, '-hide_banner', '-loglevel', 'error', '-y', '-f', 'concat', '-safe', '0', '-i', lista,
                '-c', 'copy', '-movflags', '+faststart', parcial], timeout=3600)
    if r.returncode != 0 or not parcial.exists():
        raise RuntimeError('No se pudo unir el video: ' + (r.stderr.strip().splitlines() or ['?'])[-1])
    os.replace(parcial, destino)  # aparece completo de una vez
    aviso(1, 'Listo')
    return destino


def borrar_sesion(carpeta=SESION):
    shutil.rmtree(carpeta, ignore_errors=True)


def nombre_nuevo(carpeta=CARPETA):
    base = Path(carpeta) / f'Grabación {datetime.datetime.now():%Y-%m-%d %H.%M.%S}.mp4'
    return base
