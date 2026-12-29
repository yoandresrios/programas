# Instala o quita un programa de esta carpeta, sin administrador.
#   instalar.ps1                                     pregunta cuál
#   instalar.ps1 -Programa capturas-a-pdf            lo instala
#   instalar.ps1 -Programa capturas-a-pdf -Quitar    lo quita
param([string]$Programa, [switch]$Quitar, [switch]$NoAbrir)
$ErrorActionPreference = 'Stop'
$lista = Get-Content (Join-Path $PSScriptRoot 'programas.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if (-not $Programa) {
  for ($i = 0; $i -lt $lista.Count; $i++) { Write-Host ("  {0}. {1}`n     {2}" -f ($i + 1), $lista[$i].nombre, $lista[$i].frase) }
  $r = Read-Host "`nEscribe el número (o Q y el número para quitarlo, por ejemplo Q2)"
  if ($r -match '^\s*[qQ]') { $Quitar = $true; $r = $r -replace '[^\d]' }
  if ($r -notmatch '^\s*\d+\s*$' -or [int]$r -lt 1 -or [int]$r -gt $lista.Count) { Write-Host 'No entendí el número. No cambié nada.'; exit 1 }
  $Programa = $lista[[int]$r - 1].id
}
$p = $lista | Where-Object { $_.id -eq $Programa }
if (-not $p) { Write-Host "No conozco '$Programa'. Están: $($lista.id -join ', ')"; exit 1 }
$dest = Join-Path $env:LOCALAPPDATA "Programas QSV\$($p.id)"
$menu = Join-Path ([Environment]::GetFolderPath('Programs')) "$($p.nombre).lnk"

# lo que esté abierto desde esa carpeta impediría reemplazarla
$abiertos = Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.ExecutablePath -like "$dest\*" -or $_.CommandLine -like "*$dest\*" }
foreach ($x in $abiertos) { Stop-Process -Id $x.ProcessId -Force -ErrorAction SilentlyContinue }
if ($Quitar) {
  if (Test-Path $dest) { Start-Sleep -Milliseconds 600; Remove-Item $dest -Recurse -Force }
  if (Test-Path $menu) { Remove-Item $menu -Force }
  Write-Host "$($p.nombre) quitado. Los archivos que creaste con él siguen en su lugar."; exit 0
}

$py = $null
foreach ($c in 'py', 'python') {
  if (Get-Command $c -ErrorAction SilentlyContinue) {
    $v = & $c -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
    if ($LASTEXITCODE -eq 0 -and [version]$v -ge [version]'3.12') { $py = $c; break }
  }
}
if (-not $py) { Write-Host "Falta Python 3.12 o más nuevo. Bájalo de https://www.python.org/downloads/ y vuelve a intentar."; exit 1 }

Write-Host "Instalando $($p.nombre)..."
New-Item -ItemType Directory -Force $dest | Out-Null
Copy-Item (Join-Path $PSScriptRoot "programas\$($p.id)\*") $dest -Recurse -Force
$venv = Join-Path $dest '.venv'
if (-not (Test-Path "$venv\Scripts\pythonw.exe")) { & $py -m venv $venv; if ($LASTEXITCODE -ne 0) { throw 'No se pudo crear el entorno de Python' } }
Write-Host 'Bajando lo que necesita (uno o dos minutos la primera vez)...'
& "$venv\Scripts\python.exe" -m pip install --quiet --disable-pip-version-check -r (Join-Path $dest 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'No se pudieron bajar las librerías. Revisa tu internet y vuelve a intentar.' }

$s = (New-Object -ComObject WScript.Shell).CreateShortcut($menu)
# los .pyw traen su ventana; un .py se abre con la consola a la vista, para que se note que está corriendo
$exe = if ($p.abre -like '*.pyw') { 'pythonw.exe' } else { 'python.exe' }
$s.TargetPath = "$venv\Scripts\$exe"; $s.Arguments = "-X utf8 `"$dest\$($p.abre)`""; $s.WorkingDirectory = $dest; $s.Description = $p.frase
if (Test-Path "$dest\icono.ico") { $s.IconLocation = "$dest\icono.ico" }
$s.Save()
Write-Host "Listo. Está en el menú Inicio como «$($p.nombre)»."
if (-not $NoAbrir) { Start-Process $menu }
