# Para Claude

Este repositorio trae programas de escritorio para Windows, en Python. Quien te lo pasa quiere instalar uno, entenderlo o cambiarlo. Suele no programar: explícale con palabras simples y en su idioma.

## Instalar uno

1. La lista está en `programas.json`: `id`, `nombre`, `abre` (archivo que se ejecuta) y `prueba`.
2. Lee el código de `programas/<id>/` y dile en dos o tres frases qué hace y qué toca en su PC. Espera su visto bueno.
3. Comprueba Python 3.12 o más nuevo con `python --version`. Si falta: `winget install --id Python.Python.3.12 -e`.
4. Instala:

   ```
   powershell -ExecutionPolicy Bypass -File instalar.ps1 -Programa <id>
   ```

   Crea `%LOCALAPPDATA%\Programas QSV\<id>` con su propio entorno de Python y un acceso en el menú Inicio. No necesita administrador.
5. Si `prueba` no está vacío, córrelo con ese argumento desde la carpeta instalada: `.venv\Scripts\python.exe -X utf8 <abre> <prueba>`. Debe devolver 0.
6. Ábrelo y dile cómo se usa; está en `programas/<id>/README.md`.

Para quitarlo: `instalar.ps1 -Programa <id> -Quitar`. Los archivos que creó la persona no se borran.

## Cambiar uno

- Trabaja sobre una copia y prueba antes de reemplazar la instalada.
- Las versiones de `requirements.txt` son las probadas. Súbelas solo si hace falta.
- La ventana usa PySide6. `caja_negra.py` no tiene ventana: se consulta con órdenes.

## Límites

- «Música a Apple Music» trabaja con archivos que la persona ya tiene y puede usar.
- «Caja negra» solo observa. Consúltala para explicar por qué se trabó la PC: `ahora`, `incidentes`, `momento HH:MM`, `crash`.
- Nada de aquí manda datos a internet. La única descarga es ffmpeg, la primera vez, si el programa lo usa.
