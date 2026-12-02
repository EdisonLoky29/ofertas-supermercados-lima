# Ofertas Supermercados Perú (Lima Metropolitana)

Scraper en Python para consultar los mejores descuentos ($\ge 10\%$) en **supermercados** (**Metro, Wong, Plaza Vea, Makro, Tottus, Vega**) y **tiendas por departamento / hogar** (**Saga Falabella, Ripley, Oechsle, Promart, Sodimac / Maestro, Cassinelli**), priorizando productos oficiales (1P) con **recojo en tienda** o **delivery gratuito** (con filtro separado para delivery pagado), análisis de **precios inflados** y publicación automática en **GitHub Pages**.

## 1. Primera prueba manual (en tu PowerShell)

```powershell
uv run --offline --project "C:\Users\edison.rosales\.gemini\antigravity\scratch\supermarket-deals-peru" python -u -m supermarket_deals.cli --min-discount 10 --postal-code 15103 --pickup "Angelica Gamarra"
```

Al terminar, revisa:
- `output\reporte_ofertas.html` (panel interactivo local)
- `docs\index.html` (copia lista para publicar en GitHub Pages)
- `output\reporte_ofertas.md` y `output\latest_deals.json`

## 2. Publicar un link global en GitHub Pages (actualizable cada hora)

1. Crea un repositorio público vacío en GitHub (por ejemplo `ofertas-supermercados-lima`, sin README inicial).
2. Conecta tu carpeta local con ese repositorio y haz el primer `push` en **PowerShell**:

```powershell
cd "C:\Users\edison.rosales\.gemini\antigravity\scratch\supermarket-deals-peru"
git remote add origin https://github.com/TU_USUARIO/ofertas-supermercados-lima.git
git push -u origin main
```

3. En GitHub, entra a **Settings -> Pages**:
   - **Source:** `Deploy from a branch`
   - **Branch:** `main` y carpeta **`/docs`** -> **Save**.
4. En ~1 minuto tendrás tu enlace fijo global:
   `https://TU_USUARIO.github.io/ofertas-supermercados-lima/`

## 3. Programar actualización + publicación automática cada hora en Windows

Ejecuta este bloque en **PowerShell** para que Windows actualice las ofertas y suba `docs/index.html` a GitHub Pages cada hora en punto:

```powershell
$uvExe = "$HOME\.local\bin\uv.exe"
$projectDir = "C:\Users\edison.rosales\.gemini\antigravity\scratch\supermarket-deals-peru"

$action = New-ScheduledTaskAction `
  -Execute $uvExe `
  -Argument "run --offline --project `"$projectDir`" python -u -m supermarket_deals.cli --min-discount 10 --postal-code 15103 --pickup `"Angelica Gamarra`" --git-push" `
  -WorkingDirectory $projectDir

$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).Date.AddHours((Get-Date).Hour + 1) -RepetitionInterval (New-TimeSpan -Hours 1)

Register-ScheduledTask `
  -TaskName "OfertasSupermercadosLima" `
  -Action $action `
  -Trigger $trigger `
  -Description "Extrae ofertas vigentes en supermercados de Lima y actualiza GitHub Pages cada hora." `
  -Force
```
