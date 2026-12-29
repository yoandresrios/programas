# Programas de Que Se Vea

Programas pequeños para Windows que hicimos con Claude para resolver cosas de todos los días. Son gratis y puedes ver y cambiar todo el código.

| Programa | Para qué sirve |
|---|---|
| <img src="programas/musica-a-apple-music/icono.png" width="28" alt=""> [Música a Apple Music](programas/musica-a-apple-music/README.md) | Sueltas una canción tuya y aparece en tu Apple Music con título, artista y portada. |
| <img src="programas/capturas-a-pdf/icono.png" width="28" alt=""> [Capturas a PDF](programas/capturas-a-pdf/README.md) | Junta tus capturas, píntalas, recórtalas y salen en un solo PDF. |
| <img src="programas/todo-a-pdf/icono.png" width="28" alt=""> [Todo a PDF](programas/todo-a-pdf/README.md) | Convierte Word, PowerPoint, Excel, imágenes y código a PDF. |
| <img src="programas/grabador-de-pantalla/icono.png" width="28" alt=""> [Grabador de Pantalla](programas/grabador-de-pantalla/README.md) | Graba, pausa y sigue con un atajo. Todo sale en un solo MP4. |
| <img src="programas/ocultador-de-apps/icono.png" width="28" alt=""> [Ocultador de Apps](programas/ocultador-de-apps/README.md) | Esconde las apps que elijas de la barra de tareas. Siguen abiertas. |
| <img src="programas/caja-negra/icono.png" width="28" alt=""> [Caja negra](programas/caja-negra/README.md) | Graba qué hace tu PC para saber por qué se trabó. Solo observa: no cierra nada. |

## Instalarlos con Claude

Abre [Claude Code](https://claude.com/claude-code) en tu computadora y pégale esto, cambiando el nombre por el que quieras:

```
Descarga https://github.com/yoandresrios/programas, lee su CLAUDE.md
e instálame «Música a Apple Music». Antes de instalar, revisa el código
y dime en palabras simples qué hace.
```

Después puedes pedirle cambios: otro color, otro atajo, una función nueva. El programa ya es tuyo.

## Instalarlos sin Claude

1. Instala [Python](https://www.python.org/downloads/) 3.12 o más nuevo.
2. Arriba, en **Code > Download ZIP**, baja todo y descomprímelo.
3. Abre `INSTALAR.cmd` y elige el programa. Queda en el menú Inicio.

No pide permisos de administrador. Cada programa va en su carpeta, dentro de `%LOCALAPPDATA%\Programas QSV`; para quitarlo, corre `INSTALAR.cmd` y elige «Quitar».

Windows puede avisar que el archivo viene de internet, porque no está firmado. Si prefieres no confiar, pídele a Claude que lea el código primero.

## Quiénes somos

[Que Se Vea](https://yoandresrios.github.io/quesevea/) hace videos y páginas web, y enseña a hacerlos. Si algo falla, cuéntalo en **Issues**.

Licencia [MIT](LICENSE). Cada librería conserva la suya; PyMuPDF, que usan los dos programas de PDF, es AGPL.
