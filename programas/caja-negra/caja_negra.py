"""caja_negra.py - Graba lo que pasa en la PC, como la caja negra de un avion. SOLO OBSERVA: no cierra ni cambia nada.

Graba:  CPU, RAM, disco, uso del disco como RAM, latencia de drivers (DPC), ventanas colgadas,
        que programa lanzo a cual y cuando se cierra una app importante.
Guarda: %LOCALAPPDATA%\\Caja negra\\AAAA-MM-DD.jsonl (7 dias, maximo 100 MB). Cada escritura va directo al disco
        para que sobreviva a un reinicio de golpe.

Consultas:
  python -X utf8 caja_negra.py ahora                  foto de este momento
  python -X utf8 caja_negra.py incidentes [horas]     problemas detectados (24 h por defecto)
  python -X utf8 caja_negra.py quien <app> [horas]    quien abrio una app y cuando se cerro
  python -X utf8 caja_negra.py momento HH:MM [min]    que paso alrededor de esa hora (hoy)
  python -X utf8 caja_negra.py crash                  los ultimos segundos antes de cada reinicio de golpe

Decisiones (con los datos reales del ultimo minuto):
  python -X utf8 caja_negra.py decide [ligero|medio|pesado]   AHORA (0), CON CUIDADO (1) o MAS TARDE (2)
  python -X utf8 caja_negra.py espera <tipo> [minutos]        espera a que se pueda; sale con 2 si no se pudo
  python -X utf8 caja_negra.py luego "que hacer" <tipo>       lo apunta para cuando la PC este libre
  python -X utf8 caja_negra.py pendientes                     lo apuntado y si ya se puede hacer
  python -X utf8 caja_negra.py hecho <numero>                 lo quita de la lista
"""
import ctypes
import json
import os
import re
import statistics
import subprocess
import sys
import time
from collections import Counter, defaultdict
from ctypes import wintypes
from datetime import datetime, timedelta

import psutil

BASE = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Caja negra")
DIAS = 7
TOPE_MB = 100
VUELTA_S = 2
VOLCADO_S = 30          # lo normal se escribe en bloque cada 30 s; un incidente, al momento
MUESTRA_TENSION_S = 4

# Apps cuyo cierre se anota, para responder "se cerro solo".
APPS = {"code.exe", "firefox.exe", "chrome.exe", "explorer.exe", "fl64.exe", "afterfx.exe", "adobe premiere pro.exe",
        "blender.exe", "robloxstudiobeta.exe", "devenv.exe", "cod24-cod.exe"}
# Procesos del sistema que nacen a cada rato y no dicen nada.
RUIDO = {"conhost.exe", "wmiprvse.exe", "dllhost.exe", "runtimebroker.exe", "backgroundtaskhost.exe", "smartscreen.exe",
         "searchprotocolhost.exe", "searchfilterhost.exe", "audiodg.exe", "taskhostw.exe", "sppsvc.exe", "wermgr.exe"}
SECRETO = re.compile(r"(?i)(api[_-]?key|token|secret|password|passwd|pwd|bearer|authorization)([\"'=:\s]+)\S+")


# ---------- Contadores de Windows (nombres en ingles: funcionan en un Windows en espanol) ----------
class _Valor(ctypes.Structure):
    _fields_ = [("estado", wintypes.DWORD), ("valor", ctypes.c_double)]


PAG_LIBRE_PCT = 13      # por encima de esto (unos 2 GB de 16) leer del disco no es falta de RAM


class Contadores:
    RUTAS = {"idle": r"\PhysicalDisk(_Total)\% Idle Time", "pag": r"\Memory\Pages Input/sec",
             "dpc": r"\Processor(_Total)\% DPC Time"}

    def __init__(self):
        h = wintypes.HANDLE
        self.pdh = ctypes.WinDLL("pdh")
        self.pdh.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(h)]
        self.pdh.PdhAddEnglishCounterW.argtypes = [h, wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(h)]
        self.pdh.PdhCollectQueryData.argtypes = [h]
        self.pdh.PdhGetFormattedCounterValue.argtypes = [h, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(_Valor)]
        self.q = h()
        self.pdh.PdhOpenQueryW(None, 0, ctypes.byref(self.q))
        self.c = {}
        for nombre, ruta in self.RUTAS.items():
            c = h()
            if self.pdh.PdhAddEnglishCounterW(self.q, ruta, 0, ctypes.byref(c)) == 0:
                self.c[nombre] = c
        self.pdh.PdhCollectQueryData(self.q)

    def leer(self):
        self.pdh.PdhCollectQueryData(self.q)
        res = {}
        for nombre, c in self.c.items():
            v = _Valor()
            if self.pdh.PdhGetFormattedCounterValue(c, 0x200, None, ctypes.byref(v)) == 0:
                res[nombre] = v.valor
        return {"dsk": round(max(0, min(100, 100 - res.get("idle", 100)))), "pag": round(res.get("pag", 0)),
                "dpc": round(res.get("dpc", 0), 1)}


# ---------- Ventanas colgadas (sin mandarles mensajes: preguntarle a una ventana colgada tambien te cuelga) ----------
_user32 = ctypes.WinDLL("user32")
_ENUM = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = [_ENUM, wintypes.LPARAM]
_user32.IsHungAppWindow.argtypes = [wintypes.HWND]
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.InternalGetWindowText.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
WS_CAPTION = 0x00C00000


def colgadas():
    res = {}

    def revisa(h, _):
        if _user32.GetWindowLongPtrW(h, -16) & WS_CAPTION == WS_CAPTION and _user32.IsHungAppWindow(h):
            texto = ctypes.create_unicode_buffer(2)
            if _user32.InternalGetWindowText(h, texto, 2):
                pid = wintypes.DWORD()
                _user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                try:
                    res[pid.value] = psutil.Process(pid.value).name()
                except psutil.Error:
                    res[pid.value] = "?"
        return True

    _user32.EnumWindows(_ENUM(revisa), 0)
    return res


# ---------- Procesos ----------
def es_principal(nombre, cmd):
    if (nombre or "").lower() not in APPS:
        return False
    args = cmd or []
    return not any(a.startswith("--type=") or a in ("-contentproc", "--node-ipc") or a.endswith("cli.js") for a in args)


def procesos(previo):
    """Devuelve (top por RAM, top por CPU), sumando por programa. previo guarda los tiempos para calcular el % de CPU."""
    ahora, grupos, tiempos = time.monotonic(), defaultdict(lambda: [0.0, 0.0]), {}
    dt = max(0.5, ahora - previo.get("t", ahora - 1))
    for p in psutil.process_iter(["name", "memory_info", "cpu_times"]):
        if p.pid == 0 or not p.info["name"]:
            continue
        g = grupos[p.info["name"].removesuffix(".exe")]
        if p.info["memory_info"]:
            g[0] += p.info["memory_info"].private / 1048576
        if p.info["cpu_times"]:
            total = p.info["cpu_times"].user + p.info["cpu_times"].system
            tiempos[p.pid] = total
            if p.pid in previo.get("cpu", {}):
                g[1] += max(0, total - previo["cpu"][p.pid])
    previo.update(t=ahora, cpu=tiempos)
    n = psutil.cpu_count() or 1
    filas = [(k, round(v[0]), round(v[1] / dt / n * 100, 1)) for k, v in grupos.items()]
    ram = [[k, mb] for k, mb, _ in sorted(filas, key=lambda f: -f[1])[:12]]
    cpu = [[k, c] for k, _, c in sorted(filas, key=lambda f: -f[2])[:6] if c >= 0.5]
    return ram, cpu


def lanzamiento(pid):
    try:
        p = psutil.Process(pid)
        nombre = p.name()
        if nombre.lower() in RUIDO:
            return None, False
        try:
            cmd = p.cmdline()
        except psutil.Error:
            cmd = []
        if any(a.startswith("--type=") or a == "-contentproc" for a in cmd):
            return None, False
        try:
            cadena = [x.name() for x in p.parents()[:3]]
        except psutil.Error:
            cadena = []
        texto = SECRETO.sub(r"\1=***", " ".join(cmd))[:220]
        return {"k": "p", "app": nombre, "pid": pid, "pp": p.ppid(), "de": cadena, "cmd": texto}, es_principal(nombre, cmd)
    except psutil.Error:
        return None, False


# ---------- Grabacion ----------
def volcar(cola, seguro=False):
    if not cola:
        return
    por_dia = defaultdict(list)
    for d in cola:
        por_dia[d["t"][:10]].append(json.dumps(d, ensure_ascii=False, separators=(",", ":")))
    for dia, lineas in por_dia.items():
        with open(os.path.join(BASE, dia + ".jsonl"), "a", encoding="utf-8") as f:
            f.write("\n".join(lineas) + "\n")
            if seguro:          # solo ante un incidente: obligar al disco cada 2 s lo empeoraba justo cuando iba al 100 % (2026-12-01)
                f.flush()
                os.fsync(f.fileno())
    cola.clear()


def recortar():
    archivos = sorted(f for f in os.listdir(BASE) if f.endswith(".jsonl"))
    limite = (datetime.now() - timedelta(days=DIAS)).strftime("%Y-%m-%d")
    for f in [x for x in archivos if x[:10] < limite]:
        os.remove(os.path.join(BASE, f))
        archivos.remove(f)
    while len(archivos) > 1 and sum(os.path.getsize(os.path.join(BASE, f)) for f in archivos) > TOPE_MB * 1048576:
        os.remove(os.path.join(BASE, archivos.pop(0)))


class Vigia:
    def __init__(self):
        self.pids = set(psutil.pids())
        self.principales = {}
        for p in psutil.process_iter(["name", "cmdline"]):
            if es_principal(p.info["name"], p.info["cmdline"]):
                self.principales[p.pid] = p.info["name"]
        self.c, self.cola, self.previo = Contadores(), [], {}
        self.racha, self.ultimo, self.colg = defaultdict(int), {}, {}
        self.t_muestra = self.t_top = self.t_recorte = self.t_volcado = 0.0
        self.urge = False
        self.n = 0
        self.ultima, self.colg_nombres, self.graba = {}, {}, True   # lo que lee el cerebro de Guardian
        psutil.cpu_percent(None)
        procesos(self.previo)
        self.anota({"k": "inicio", "arranque": datetime.fromtimestamp(psutil.boot_time()).isoformat(timespec="seconds")})

    def anota(self, d):
        d["t"] = datetime.now().isoformat(timespec="seconds")
        self.cola.append(d)

    def incidente(self, por, detalle):
        ahora = time.monotonic()
        if ahora - self.ultimo.get(por, -1e9) < 180:   # el mismo problema se anota una vez cada 3 minutos
            return
        self.ultimo[por] = ahora
        ram, cpu = procesos(self.previo)
        self.anota({"k": "inc", "por": por, "det": detalle, "top": ram, "topcpu": cpu})
        self.urge = True        # si la PC se apaga de golpe justo despues, esto ya esta en disco

    def seguido(self, clave, condicion, vueltas):
        self.racha[clave] = self.racha[clave] + 1 if condicion else 0
        return self.racha[clave] >= vueltas

    def vuelta(self):
        ahora = time.monotonic()
        self.n += 1
        ids = set(psutil.pids())
        for pid in ids - self.pids:
            d, principal = lanzamiento(pid)
            if d:
                self.anota(d)
            if principal:
                self.principales[pid] = d["app"]
        for pid in self.pids - ids:
            if pid in self.principales:
                self.anota({"k": "fin", "app": self.principales.pop(pid), "pid": pid})
        self.pids = ids

        vm, cpu, v = psutil.virtual_memory(), psutil.cpu_percent(None), self.c.leer()
        libre_gb, libre_pct = round(vm.available / 1073741824, 2), vm.available / vm.total * 100
        self.ultima = {"cpu": cpu, "lib": libre_gb, "pct": libre_pct, **v}
        if libre_pct <= 8:
            self.incidente("ram", f"RAM libre {libre_gb} GB")
        # 2026-11-23: abrir un programa tambien lee del disco. Solo es problema si ademas falta RAM (36 de 47 alarmas eran falsas).
        # 2026-11-29: con 25 %, 190 de 326 alarmas de la semana salieron con mas de 2 GB libres (leer archivos grandes tambien cuenta).
        presion_pag = v["pag"] >= 1000 and libre_pct <= PAG_LIBRE_PCT
        if self.seguido("pag", presion_pag, 3):
            self.incidente("paginacion", f"usando el disco como RAM: {v['pag']} paginas/s")
        if self.seguido("dsk", v["dsk"] >= 95, 10):
            self.incidente("disco", f"disco al {v['dsk']} % por 20 s")
        if self.seguido("cpu", cpu >= 95, 10):
            self.incidente("cpu", f"CPU al {cpu:.0f} % por 20 s")
        if self.seguido("dpc", v["dpc"] >= 10, 3):
            self.incidente("drivers", f"latencia de drivers (DPC) {v['dpc']} %")
        if self.n % 2 == 0:
            ahora_colg = colgadas()
            self.colg = {p: self.colg.get(p, 0) + 1 for p in ahora_colg}
            self.colg_nombres = ahora_colg
            duras = sorted({ahora_colg[p] for p, n in self.colg.items() if n >= 2})
            if duras:
                self.incidente("colgada", "ventana sin responder: " + ", ".join(duras))

        tension = libre_pct <= 10 or v["dsk"] >= 90 or cpu >= 90 or presion_pag or bool(self.colg)
        if ahora - self.t_muestra >= (MUESTRA_TENSION_S if tension else 10):
            self.t_muestra = ahora
            m = {"k": "m", "cpu": round(cpu), "lib": libre_gb, **v}
            if ahora - self.t_top >= (12 if tension else 30):
                self.t_top = ahora
                m["top"], m["topcpu"] = procesos(self.previo)
            self.anota(m)
        if ahora - self.t_recorte >= 3600:
            self.t_recorte = ahora
            recortar()
        if not self.graba:
            self.cola.clear()
        elif self.cola and (self.urge or ahora - self.t_volcado >= VOLCADO_S or len(self.cola) > 200):
            volcar(self.cola, self.urge)
            self.t_volcado, self.urge = ahora, False


def vigilar():
    os.makedirs(BASE, exist_ok=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = wintypes.HANDLE
    candado = k32.CreateMutexW(None, False, "Global\\QueSeVeaCajaNegra")
    if ctypes.get_last_error() == 183:   # ya hay una grabando
        return
    vigia = Vigia()
    print("Caja negra está grabando cómo se porta tu PC. Todo se queda aquí, en", BASE, "\nPara detenerla, cierra esta ventana.", flush=True)
    while candado:
        inicio = time.monotonic()
        try:
            vigia.vuelta()
        except Exception as e:   # un error nunca detiene la grabacion
            try:
                with open(os.path.join(BASE, "errores.log"), "a", encoding="utf-8") as f:
                    f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {type(e).__name__}: {e}\n")
            except OSError:
                pass
        time.sleep(max(0.2, VUELTA_S - (time.monotonic() - inicio)))


# ---------- Consultas ----------
def registros(desde, hasta=None):
    hasta = hasta or datetime.now()
    if not os.path.isdir(BASE):
        return
    for f in sorted(x for x in os.listdir(BASE) if x.endswith(".jsonl")):
        if not desde.strftime("%Y-%m-%d") <= f[:10] <= hasta.strftime("%Y-%m-%d"):
            continue
        with open(os.path.join(BASE, f), encoding="utf-8", errors="replace") as a:
            for linea in a:
                try:
                    d = json.loads(linea)
                    if desde <= datetime.fromisoformat(d["t"]) <= hasta:
                        yield d
                except (ValueError, KeyError):
                    pass     # una linea cortada por un apagon no estorba


def lista(pares, sufijo):
    return ", ".join(f"{k} {v}{sufijo}" for k, v in pares)


def imprime(d):
    h = d["t"][11:]
    if d["k"] == "m":
        print(f"{h}  CPU {d['cpu']:>3}%  RAM libre {d['lib']:>5} GB  disco {d['dsk']:>3}%  disco-como-RAM {d['pag']:>5}/s  drivers {d['dpc']}%")
        if d.get("top"):
            print("          RAM: " + lista(d["top"][:5], " MB"))
    elif d["k"] == "inc":
        print(f"{h}  !! {d['por'].upper()}: {d['det']}")
        print("          RAM: " + lista(d["top"][:6], " MB"))
        if d.get("topcpu"):
            print("          CPU: " + lista(d["topcpu"][:4], "%"))
    elif d["k"] == "p":
        print(f"{h}  + {d['app']} (PID {d['pid']}) lanzado por {' < '.join(d['de']) or 'proceso ya cerrado, PID ' + str(d['pp'])}")
        if d.get("cmd"):
            print(f"          {d['cmd'][:150]}")
    elif d["k"] == "fin":
        print(f"{h}  - se cerro {d['app']} (PID {d['pid']})")
    elif d["k"] == "inicio":
        print(f"{h}  == la caja negra empezo a grabar (Windows arranco {d['arranque'][11:]})")


def ahora():
    previo = {}
    procesos(previo)
    psutil.cpu_percent(None)
    c = Contadores()
    time.sleep(1.5)
    vm, cpu, v = psutil.virtual_memory(), psutil.cpu_percent(None), c.leer()
    ram, top = procesos(previo)
    disco = psutil.disk_usage("C:\\")
    print(f"CPU {cpu:.0f}% | RAM libre {vm.available / 1073741824:.2f} de {vm.total / 1073741824:.1f} GB | disco ocupado {v['dsk']}% | "
          f"disco como RAM {v['pag']}/s | drivers {v['dpc']}% | C: {disco.free / 1073741824:.0f} GB libres")
    print("RAM: " + lista(ram[:10], " MB"))
    print("CPU: " + (lista(top, "%") or "nada relevante"))
    colg = colgadas()
    print("Ventanas colgadas: " + (", ".join(sorted(set(colg.values()))) or "ninguna"))
    ultimos = list(registros(datetime.now() - timedelta(minutes=2)))
    print("Caja negra: " + (f"grabando (ultimo registro {ultimos[-1]['t'][11:]})" if ultimos else "NO esta grabando"))


def incidentes(horas=24):
    filas = [d for d in registros(datetime.now() - timedelta(hours=horas)) if d["k"] == "inc"]
    print(f"{len(filas)} incidentes en {horas} h")
    for d in filas[-25:]:
        print(d["t"][:10], end=" ")
        imprime(d)


def quien(nombre, horas=24):
    n = nombre.lower()
    filas = [d for d in registros(datetime.now() - timedelta(hours=horas)) if d["k"] in ("p", "fin") and n in d["app"].lower()]
    print(f"{len(filas)} aperturas y cierres de '{nombre}' en {horas} h")
    for d in filas[-40:]:
        imprime(d)


def momento(hora, minutos=3):
    base = datetime.strptime(datetime.now().strftime("%Y-%m-%d ") + hora, "%Y-%m-%d %H:%M")
    if base > datetime.now():
        base -= timedelta(days=1)      # "las 12:00" a las 00:30 son las de ayer
    hubo = False
    for d in registros(base - timedelta(minutes=minutos), base + timedelta(minutes=minutos)):
        imprime(d)
        hubo = True
    if not hubo:
        print(f"No hay registros cerca de las {hora} del {base:%d/%m} (la Caja negra guarda los últimos días).")


def crash():
    xml = subprocess.run(["wevtutil", "qe", "System", "/q:*[System[(EventID=41)]]", "/c:3", "/rd:true", "/f:xml"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=0x08000000).stdout
    fechas = re.findall(r"SystemTime=['\"]([^'\"]+)", xml)
    if not fechas:      # 2026-11-27: en una PC sin reinicios de golpe (la laptop) se quedaba callada
        print("Ningún reinicio de golpe registrado en Windows (evento 41): esta PC no se ha apagado sin cerrar bien.")
    for x in fechas:
        cuando = datetime.fromisoformat(x[:19] + "+00:00").astimezone().replace(tzinfo=None)
        antes = [d for d in registros(cuando - timedelta(minutes=5), cuando) if d["k"] != "inicio"]
        print(f"\n=== Reinicio de golpe: {cuando:%Y-%m-%d %H:%M:%S}")
        if not antes:
            print("Sin grabacion de esos minutos (la caja negra aun no existia o no corria).")
        for d in antes[-14:]:
            imprime(d)


# ---------- Decisiones: que hacer, que no y que dejar para despues ----------
# ligero = leer, editar, un comando corto · medio = compilar, un agente, una prueba · pesado = render, varios agentes, DISM, escaneos.
NECESITA_GB = {"ligero": 0.3, "medio": 1.5, "pesado": 4.0}
RESERVA_GB = {"ligero": 0.2, "medio": 1.0, "pesado": 1.5}   # lo que debe sobrar para que tus apps no se traben
JUEGOS = {"cod24-cod.exe", "cod.exe", "blackops6.exe", "left4dead2.exe", "fortniteclient-win64-shipping.exe",
          "robloxplayerbeta.exe", "gta5.exe", "cs2.exe", "valorant-win64-shipping.exe"}
TRABAJOS = {"ffmpeg.exe", "aerender.exe", "adobe media encoder.exe", "dism.exe", "tiworker.exe", "winget.exe"}
NOMBRES = ("AHORA", "CON CUIDADO", "MAS TARDE")


def veredicto(m, tipo, juego=None, trabajo=None, colgada=None, quieto_s=9999, incidentes_recientes=()):
    """Regla pura (sin tocar la PC) para poder probarla. Devuelve (0, 1 o 2, razones)."""
    no, cuidado = [], []
    falta = NECESITA_GB[tipo] + RESERVA_GB[tipo]
    if m["lib"] < falta:
        no.append(f"hay {m['lib']:.1f} GB de RAM libres y este trabajo necesita {falta:.1f}")
    elif m["lib"] < falta + 1:
        cuidado.append(f"la RAM queda justa ({m['lib']:.1f} GB libres)")
    if colgada:
        no.append(f"hay una ventana colgada: {colgada}")
    if tipo != "ligero":
        pesado = tipo == "pesado"
        if juego:
            no.append(f"estas jugando ({juego})")
        if m["pag"] >= 1000 and m["lib"] <= psutil.virtual_memory().total * PAG_LIBRE_PCT / 100 / 1073741824:
            no.append("Windows ya esta usando el disco como RAM")
        for condicion, texto in ((trabajo, f"ya corre un trabajo pesado ({trabajo})"), (m["dsk"] >= 80, f"disco ocupado al {m['dsk']} %"),
                                 (m["cpu"] >= 85, f"CPU al {m['cpu']} %"),
                                 (bool(incidentes_recientes), "hubo problemas hace menos de 5 min: " + ", ".join(sorted(set(incidentes_recientes))))):
            if condicion:
                (no if pesado else cuidado).append(texto)
        if pesado and quieto_s < 120:
            cuidado.append("estas usando la PC; mejor cuando la dejes libre")
    if no:
        return 2, no
    return (1, cuidado) if cuidado else (0, ["hay recursos de sobra"])


def medir():
    recientes = [d for d in registros(datetime.now() - timedelta(seconds=90)) if d["k"] == "m"]
    if len(recientes) >= 3:   # mediana del ultimo minuto y medio: un pico suelto no cambia la decision
        return {k: statistics.median(d[k] for d in recientes) for k in ("cpu", "lib", "dsk", "pag")}
    c = Contadores()
    psutil.cpu_percent(None)
    time.sleep(2)
    v = c.leer()
    return {"cpu": psutil.cpu_percent(None), "lib": psutil.virtual_memory().available / 1073741824, "dsk": v["dsk"], "pag": v["pag"]}


def segundos_quieto():
    class Entrada(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]
    e = Entrada(cbSize=ctypes.sizeof(Entrada))
    if not _user32.GetLastInputInfo(ctypes.byref(e)):
        return 9999
    return ((ctypes.WinDLL("kernel32").GetTickCount() - e.dwTime) & 0xFFFFFFFF) / 1000


def evaluar(tipo):
    if tipo not in NECESITA_GB:
        print("Tipo: ligero, medio o pesado")
        raise SystemExit(3)
    m = medir()
    corriendo = {(p.info["name"] or "").lower() for p in psutil.process_iter(["name"])}
    juego = next(iter(sorted(corriendo & JUEGOS)), None)
    trabajo = next(iter(sorted(corriendo & TRABAJOS)), None)
    colg = ", ".join(sorted(set(colgadas().values()))) or None
    recientes = [d["por"] for d in registros(datetime.now() - timedelta(minutes=5)) if d["k"] == "inc" and d["por"] in ("ram", "paginacion", "colgada", "drivers")]
    codigo, razones = veredicto(m, tipo, juego, trabajo, colg, segundos_quieto(), recientes)
    return codigo, razones, m


def decide(tipo="medio"):
    codigo, razones, m = evaluar(tipo)
    print(f"{NOMBRES[codigo]} ({tipo}) | RAM libre {m['lib']:.1f} GB, CPU {m['cpu']:.0f} %, disco {m['dsk']:.0f} %, disco como RAM {m['pag']:.0f}/s")
    for r in razones:
        print(f"  - {r}")
    if codigo == 2:
        ram, _ = procesos({})
        print("  Lo que mas RAM usa: " + lista(ram[:4], " MB"))
    return codigo


def resumen():
    """Lo que estado.ps1 muestra al entrar, en un solo arranque de Python (antes eran tres)."""
    decide("medio")
    hay = sum(d["k"] == "inc" for d in registros(datetime.now() - timedelta(hours=24)))
    print(f"{hay} incidentes en 24 h")
    pendientes()


def espera(tipo="medio", minutos=30):
    limite = time.monotonic() + minutos * 60
    while True:
        codigo, razones, _ = evaluar(tipo)
        if codigo < 2:
            print(f"{NOMBRES[codigo]}: ya se puede")
            return codigo
        if time.monotonic() >= limite:
            print("Sigue sin poder: " + "; ".join(razones))
            return 2
        time.sleep(30)


def _archivo_pendientes():
    os.makedirs(BASE, exist_ok=True)
    return os.path.join(BASE, "pendientes.json")


def _lee_pendientes():
    try:
        with open(_archivo_pendientes(), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def _guarda_pendientes(filas):
    ruta = _archivo_pendientes()
    with open(ruta + ".tmp", "w", encoding="utf-8") as f:
        json.dump(filas, f, ensure_ascii=False, indent=1)
    os.replace(ruta + ".tmp", ruta)


def luego(texto, tipo="pesado"):
    if tipo not in NECESITA_GB:
        print("Tipo: ligero, medio o pesado")
        return 3
    filas = _lee_pendientes()
    filas.append({"que": str(texto), "tipo": tipo, "desde": datetime.now().isoformat(timespec="minutes")})
    _guarda_pendientes(filas)
    print(f"Apuntado #{len(filas)}: {texto} ({tipo})")


def pendientes():
    filas = _lee_pendientes()
    if not filas:
        print("Sin pendientes")
        return
    estados = {t: evaluar(t)[0] for t in {f["tipo"] for f in filas}}
    for i, f in enumerate(filas, 1):
        print(f"#{i} [{NOMBRES[estados[f['tipo']]]}] {f['que']} ({f['tipo']}, desde {f['desde'].replace('T', ' ')})")


def hecho(numero):
    filas = _lee_pendientes()
    if not isinstance(numero, int) or not 1 <= numero <= len(filas):
        print("Ese numero no esta en la lista")
        return 3
    quitado = filas.pop(numero - 1)
    _guarda_pendientes(filas)
    print(f"Quitado: {quitado['que']}")


# ---------- Informe: con que datos se mejora el Guardian en cada chequeo semanal ----------
def informe(dias=7):
    desde = datetime.now() - timedelta(days=dias)
    regs = list(registros(desde))
    muestras = [d["lib"] for d in regs if d["k"] == "m"]
    incs = [d for d in regs if d["k"] == "inc"]
    print(f"=== Informe del Guardian ({dias} dias) ===")
    if muestras:
        print(f"RAM libre: minima {min(muestras):.1f} GB, mediana {statistics.median(muestras):.1f} GB ({len(muestras)} mediciones)")
    tipos = Counter(d["por"] for d in incs)
    print("Incidentes: " + (", ".join(f"{k} {v}" for k, v in tipos.most_common()) or "ninguno"))
    culpables = Counter(d["top"][0][0] for d in incs if d.get("top") and d["por"] in ("ram", "paginacion", "disco"))
    colgadas_ = Counter(d["det"].split(": ", 1)[-1] for d in incs if d["por"] == "colgada")

    cierres, reparar = Counter(), 0
    try:
        with open(os.path.join(os.path.dirname(BASE), "guardian-ram.log"), encoding="utf-8", errors="replace") as f:
            for linea in f:
                if linea[:10] < desde.strftime("%Y-%m-%d"):
                    continue
                m = re.search(r"-> cerrado (.+?) \(", linea)
                if m:
                    cierres[m.group(1)] += 1
                reparar += "Auto-reparar" in linea
    except OSError:
        pass
    print("Cerro por estar sin uso: " + (", ".join(f"{k} {v}" for k, v in cierres.most_common()) or "nada"))
    print(f"Reparaciones automaticas: {reparar}")

    try:
        with open(os.path.join(os.path.dirname(BASE), "guardian-aprendizaje.json"), encoding="utf-8-sig") as f:
            aprendido = json.load(f)
    except (OSError, ValueError):
        aprendido = {}
    protegidas = {k: v for k, v in aprendido.items() if v.get("Protegida")}
    print("Aprendido: " + ("; ".join(f"no cerrar {k} ({v.get('Motivo')})" for k, v in protegidas.items()) or "nada todavia"))

    ideas = []
    for app, n in culpables.most_common(2):
        if n >= 3:
            ideas.append(f"{app} era lo que mas RAM usaba en {n} incidentes: revisar si conviene cerrarlo antes de jugar o trabajar")
    for app, n in colgadas_.most_common(2):
        if n >= 3:
            ideas.append(f"{app} se colgo {n} veces")
    if tipos["drivers"] >= 2:
        ideas.append("latencia de drivers repetida: revisar el driver de red, audio o GPU (esto traba el teclado)")
    if muestras and statistics.median(muestras) < 3:
        ideas.append("la RAM vive casi llena: se queda corta para esta forma de trabajar")
    if tipos["paginacion"] >= dias * 5:
        ideas.append("Windows usa seguido el disco como RAM: cerrar algo o liberar espacio en C:")
    print("Que mejorar: " + ("\n  - " + "\n  - ".join(ideas) if ideas else "nada urgente"))


if __name__ == "__main__":
    args = sys.argv[1:] or ["vigilar"]
    if args[0] == "vigilar":
        vigilar()
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        ordenes = {"ahora": (ahora, 0), "incidentes": (incidentes, 1), "quien": (quien, 2), "momento": (momento, 2), "crash": (crash, 0),
                   "decide": (decide, 1), "espera": (espera, 2), "luego": (luego, 2), "pendientes": (pendientes, 0), "resumen": (resumen, 0), "hecho": (hecho, 1), "informe": (informe, 1)}
        if args[0] not in ordenes:
            print(__doc__)
            sys.exit(3)
        f, maximo = ordenes[args[0]]
        extra = [int(a) if a.isdigit() else a for a in args[1:1 + maximo]]
        sys.exit(f(*extra) or 0)
