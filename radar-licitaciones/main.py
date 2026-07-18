#!/usr/bin/env python3
"""Radar de licitaciones SECOP II — FASE 1.

Busca procesos abiertos en SECOP II (dataset p6dx-8zbt de datos.gov.co),
los evalúa contra el perfil de la empresa (empresa.yaml) y genera un
informe en markdown dentro de informes/.

Uso:
    python3 main.py                  # últimos 7 días
    python3 main.py --dias 14
    python3 main.py --inspeccionar   # imprime los nombres reales de campos de la API
"""

import argparse
import datetime as dt
import html
import json
import re
import sys
import time
from pathlib import Path

import requests
import yaml

API_URL = "https://www.datos.gov.co/resource/p6dx-8zbt.json"
TIMEOUT = 30
REINTENTOS = 3

# El esquema no pudo verificarse en desarrollo, así que cada campo lógico
# tiene una lista de nombres candidatos; se usa el primero que exista en
# la respuesta real. Si la API cambia, basta ajustar esta tabla
# (ver los nombres reales con: python3 main.py --inspeccionar).
CAMPOS = {
    "entidad": ["entidad", "nombre_entidad", "nombre_de_la_entidad"],
    "departamento": ["departamento_entidad", "departamento", "departamento_de_la_entidad"],
    "id_proceso": ["id_del_proceso", "id_proceso", "referencia_del_proceso"],
    "nombre": ["nombre_del_procedimiento", "nombre_del_proceso", "objeto_a_contratar"],
    "descripcion": ["descripci_n_del_procedimiento", "descripcion_del_procedimiento",
                    "detalle_del_objeto_a_contratar", "objeto_a_contratar"],
    "modalidad": ["modalidad_de_contratacion", "modalidad_de_contrataci_n", "tipo_de_proceso"],
    "cuantia": ["precio_base", "valor_estimado", "cuantia_proceso", "valor_del_contrato"],
    "fecha_publicacion": ["fecha_de_publicacion_del", "fecha_de_publicacion",
                          "fecha_de_publicaci_n_del", "fecha_de_ultima_publicaci"],
    "fecha_cierre": ["fecha_de_recepcion_de", "fecha_de_recepcion_de_respuestas",
                     "fecha_limite_de_recepcion", "fecha_de_cierre"],
    "estado": ["estado_del_procedimiento", "estado_de_apertura_del_proceso", "estado_del_proceso"],
    "unspsc": ["codigo_principal_de_categoria", "codigo_de_categoria_principal",
               "cod_categoria_principal", "unspsc"],
    "url": ["urlproceso", "url_del_proceso", "url"],
}

ESTADOS_ABIERTOS = ("publicado", "convocatoria", "abierto", "presentación de oferta",
                    "presentacion de oferta", "recepción de ofertas", "recepcion de ofertas")


def valor(registro, campo_logico):
    """Primer valor no vacío entre los nombres candidatos del campo. None si no hay."""
    for nombre in CAMPOS[campo_logico]:
        v = registro.get(nombre)
        if v not in (None, "", "No definido", "no definido"):
            return v
    return None


def consultar_api(params):
    """GET con reintentos. Devuelve la lista de registros o lanza RuntimeError."""
    ultimo_error = None
    for intento in range(REINTENTOS):
        try:
            resp = requests.get(API_URL, params=params, timeout=TIMEOUT)
            if resp.status_code == 400:
                # Nombre de columna inválido en $where: que lo maneje el caller.
                raise ValueError(resp.text[:300])
            resp.raise_for_status()
            return resp.json()
        except ValueError:
            raise
        except (requests.RequestException, json.JSONDecodeError) as e:
            ultimo_error = e
            time.sleep(2 * (intento + 1))
    raise RuntimeError(f"No se pudo consultar la API tras {REINTENTOS} intentos: {ultimo_error}")


def descargar_procesos(dias, limite=5000):
    """Trae procesos publicados en los últimos `dias` días.

    Prueba los candidatos de fecha de publicación en $where; si ninguno
    existe en el dataset, trae los más recientes y filtra en Python.
    """
    desde = (dt.date.today() - dt.timedelta(days=dias)).isoformat()
    for campo_fecha in CAMPOS["fecha_publicacion"]:
        try:
            datos = consultar_api({
                "$where": f"{campo_fecha} >= '{desde}T00:00:00'",
                "$order": f"{campo_fecha} DESC",
                "$limit": limite,
            })
            print(f"  Filtro de fecha en el servidor con el campo '{campo_fecha}': {len(datos)} procesos")
            return datos
        except ValueError:
            continue
    print("  Aviso: ningún campo de fecha candidato existe en la API; "
          "descargando los últimos registros y filtrando localmente.")
    datos = consultar_api({"$limit": limite})
    filtrados = []
    for r in datos:
        f = parsear_fecha(valor(r, "fecha_publicacion"))
        if f is None or f.date() >= dt.date.fromisoformat(desde):
            filtrados.append(r)
    return filtrados


def parsear_fecha(texto):
    if not texto:
        return None
    try:
        return dt.datetime.fromisoformat(str(texto).replace("Z", "").split(".")[0])
    except ValueError:
        return None


def parsear_numero(texto):
    if texto in (None, ""):
        return None
    try:
        return float(str(texto).replace(",", ""))
    except ValueError:
        return None


def digitos_unspsc(texto):
    """Extrae el código numérico UNSPSC de textos como 'V1.80111600'."""
    if not texto:
        return ""
    m = re.search(r"(\d{4,})", str(texto))
    return m.group(1) if m else ""


def url_proceso(registro):
    v = valor(registro, "url")
    if isinstance(v, dict):
        return v.get("url") or ""
    return str(v) if v else ""


def esta_abierto(registro):
    estado = str(valor(registro, "estado") or "").lower()
    if not estado:
        return True  # sin dato: no descartar, que lo decida el puntaje
    return any(p in estado for p in ESTADOS_ABIERTOS)


def coincidencia_unspsc(codigo_proceso, codigos_empresa):
    """Longitud del mejor prefijo común (jerarquía UNSPSC: 4=familia, 6=clase, 8=producto)."""
    mejor = 0
    for c in codigos_empresa:
        c = re.sub(r"\D", "", str(c))
        n = 0
        for a, b in zip(codigo_proceso, c):
            if a != b:
                break
            n += 1
        mejor = max(mejor, n)
    return mejor


def evaluar(registro, empresa):
    """Puntaje 0-100 con lista de razones."""
    razones = []
    puntos = 0

    # UNSPSC (hasta 35)
    codigo = digitos_unspsc(valor(registro, "unspsc"))
    prefijo = coincidencia_unspsc(codigo, empresa["unspsc"])
    if prefijo >= 8:
        puntos += 35
        razones.append(f"UNSPSC coincide exactamente ({codigo}): +35")
    elif prefijo >= 6:
        puntos += 25
        razones.append(f"UNSPSC coincide a nivel de clase ({codigo}): +25")
    elif prefijo >= 4:
        puntos += 15
        razones.append(f"UNSPSC coincide a nivel de familia ({codigo}): +15")
    else:
        razones.append(f"UNSPSC sin coincidencia ({codigo or 'sin dato'}): +0")

    # Cuantía (hasta 25)
    cuantia = parsear_numero(valor(registro, "cuantia"))
    cmin, cmax = empresa["cuantia_minima"], empresa["cuantia_maxima"]
    if cuantia is None:
        puntos += 8
        razones.append("Cuantía sin dato en la API: +8 (verificar en pliegos)")
    elif cmin <= cuantia <= cmax:
        puntos += 25
        razones.append(f"Cuantía ${cuantia:,.0f} dentro del rango de la empresa: +25")
    elif cuantia < cmin:
        puntos += 5
        razones.append(f"Cuantía ${cuantia:,.0f} por debajo del mínimo de interés: +5")
    else:
        razones.append(f"Cuantía ${cuantia:,.0f} supera la capacidad máxima: +0")

    # Departamento (hasta 15)
    depto = str(valor(registro, "departamento") or "").strip()
    deptos_empresa = [d.lower() for d in empresa.get("departamentos", [])]
    if not deptos_empresa:
        puntos += 15
        razones.append("La empresa opera a nivel nacional: +15")
    elif not depto:
        puntos += 7
        razones.append("Departamento sin dato: +7")
    elif depto.lower() in deptos_empresa:
        puntos += 15
        razones.append(f"Ubicación en zona de operación ({depto}): +15")
    else:
        razones.append(f"Fuera de la zona de operación ({depto}): +0")

    # Modalidad (hasta 10)
    modalidad = str(valor(registro, "modalidad") or "").lower()
    if not modalidad:
        puntos += 5
        razones.append("Modalidad sin dato: +5")
    elif "directa" in modalidad or "régimen especial" in modalidad or "regimen especial" in modalidad:
        puntos += 3
        razones.append(f"Modalidad poco competida por terceros ({modalidad}): +3")
    else:
        puntos += 10
        razones.append(f"Modalidad abierta a competencia ({modalidad}): +10")

    # Días restantes para ofertar (hasta 15)
    cierre = parsear_fecha(valor(registro, "fecha_cierre"))
    if cierre is None:
        puntos += 7
        razones.append("Fecha de cierre sin dato: +7")
    else:
        restantes = (cierre.date() - dt.date.today()).days
        if restantes >= 7:
            puntos += 15
            razones.append(f"Quedan {restantes} días para ofertar: +15")
        elif restantes >= 3:
            puntos += 10
            razones.append(f"Quedan {restantes} días para ofertar: +10")
        elif restantes >= 1:
            puntos += 4
            razones.append(f"Quedan solo {restantes} día(s): +4")
        else:
            razones.append("El plazo para ofertar ya venció: +0")

    if puntos >= 70:
        clasificacion = "OFERTAR"
    elif puntos >= 45:
        clasificacion = "REVISAR PLIEGOS"
    else:
        clasificacion = "DESCARTAR"
    return puntos, clasificacion, razones


def checklist_pliegos(empresa):
    ind = empresa.get("indicadores_financieros", {})
    rup = "vigente" if empresa.get("rup_vigente") else "NO VIGENTE — renovar antes de ofertar"
    lineas = [
        "**Habilitantes jurídicos:**",
        f"- RUP: verificar que el pliego lo exija y esté inscrito el código UNSPSC del proceso (RUP de la empresa: {rup}).",
        "- Certificado de existencia y representación legal con vigencia exigida.",
        "- Que el representante legal no tenga inhabilidades ni incompatibilidades; verificar antecedentes (Contraloría, Procuraduría, Policía, RNMC).",
        "- Paz y salvo de seguridad social y parafiscales.",
        "**Habilitantes técnicos:**",
        f"- Experiencia exigida en contratos similares vs. los {empresa.get('anos_experiencia', '?')} años de experiencia de la empresa (revisar número de contratos, códigos UNSPSC y valor en SMMLV exigidos).",
        "- Personal mínimo requerido (perfiles, certificaciones, dedicación).",
        "- Visita técnica obligatoria o audiencia de aclaraciones: fechas y si son presenciales.",
        "**Habilitantes financieros:**",
    ]
    if ind:
        for nombre, v in ind.items():
            lineas.append(f"- {nombre.replace('_', ' ').capitalize()} exigido en el pliego vs. valor de la empresa: {v}.")
    else:
        lineas.append("- Comparar índices de liquidez, endeudamiento y cobertura exigidos con los estados financieros de la empresa.")
    lineas.append("- Capital de trabajo y capacidad residual de contratación si aplica.")
    lineas.append("**Otros:** garantía de seriedad de la oferta (valor y vigencia), cronograma completo del proceso y forma de presentación en SECOP II.")
    return lineas


def texto_resumen(evaluados, dias):
    """Resumen ejecutivo en texto plano, compartido por el informe .md y el .html."""
    ofertar = [e for e in evaluados if e["clasificacion"] == "OFERTAR"]
    revisar = [e for e in evaluados if e["clasificacion"] == "REVISAR PLIEGOS"]
    texto = (f"Se revisaron {len(evaluados)} procesos publicados en los últimos {dias} días "
             "relacionados con la actividad de la empresa. De ellos, "
             + (f"{len(ofertar)} se recomienda(n) para presentar oferta"
                if ofertar else "ninguno alcanza puntaje para oferta directa")
             + f", {len(revisar)} amerita(n) revisar los pliegos antes de decidir, "
             "y el resto se pueden descartar. ")
    if ofertar:
        mejor = ofertar[0]
        texto += (f"La oportunidad más atractiva es «{mejor['nombre']}» de {mejor['entidad']} "
                  f"(puntaje {mejor['puntos']}/100, cierra el {mejor['cierre']}). "
                  "Se recomienda revisar los pliegos esta misma semana: los plazos en SECOP II son cortos.")
    elif revisar:
        texto += ("Ninguna oportunidad alcanzó puntaje para recomendación directa, pero hay "
                  "procesos que vale la pena mirar en detalle (tabla abajo).")
    else:
        texto += ("No se encontraron oportunidades relevantes en este período. "
                  "Se sugiere ampliar el rango de días o revisar los códigos UNSPSC configurados.")
    return texto


def generar_informe(evaluados, empresa, dias, ruta_informes):
    hoy = dt.date.today().isoformat()
    ruta = ruta_informes / f"informe_{hoy}.md"
    ofertar = [e for e in evaluados if e["clasificacion"] == "OFERTAR"]

    lineas = [
        f"# Radar de licitaciones SECOP II — {hoy}",
        "",
        f"**Empresa:** {empresa['nombre']}",
        "",
        "## Resumen ejecutivo",
        "",
        texto_resumen(evaluados, dias),
    ]
    lineas += [
        "",
        "## Oportunidades encontradas (ordenadas por puntaje)",
        "",
        "| Puntaje | Recomendación | Proceso | Entidad | Cuantía (COP) | Cierre | Enlace |",
        "|---|---|---|---|---|---|---|",
    ]
    for e in evaluados:
        enlace = f"[Ver en SECOP II]({e['url']})" if e["url"] else "no disponible"
        lineas.append(f"| {e['puntos']} | {e['clasificacion']} | {e['nombre']} | {e['entidad']} "
                      f"| {e['cuantia']} | {e['cierre']} | {enlace} |")

    if ofertar:
        lineas += ["", "## Detalle de las oportunidades recomendadas (OFERTAR)", ""]
        for e in ofertar:
            lineas += [f"### {e['nombre']} — {e['puntos']}/100", "",
                       f"- **Entidad:** {e['entidad']}",
                       f"- **Cuantía:** {e['cuantia']} | **Cierre:** {e['cierre']} | **Modalidad:** {e['modalidad']}",
                       f"- **Enlace:** {e['url'] or 'no disponible'}",
                       "", "**Por qué se recomienda:**", ""]
            lineas += [f"- {r}" for r in e["razones"]]
            lineas += ["", "**Qué verificar manualmente en los pliegos:**", ""]
            lineas += checklist_pliegos(empresa)
            lineas.append("")

    lineas += ["", "---", "*Informe generado automáticamente a partir de datos abiertos de "
               "datos.gov.co (dataset p6dx-8zbt). Los datos pueden tener rezago frente al SECOP II; "
               "confirme siempre fechas y valores en la plataforma oficial.*", ""]
    ruta.write_text("\n".join(lineas), encoding="utf-8")
    return ruta


ESTILO_HTML = """
:root {
  color-scheme: light;
  --plane: #f9f9f7; --surface: #fcfcfb;
  --ink: #0b0b0b; --ink-2: #52514e; --muted: #898781;
  --hairline: #e1e0d9; --border: rgba(11,11,11,0.10);
  --meter: #2a78d6; --meter-track: #e1e0d9;
  --good: #0ca30c; --good-bg: #e6f4e6; --good-ink: #006300;
  --warn: #fab219; --warn-bg: #fdf3d9; --warn-ink: #6b4a00;
  --off-bg: #f0efec; --off-ink: #52514e;
}
@media (prefers-color-scheme: dark) {
  :root {
    color-scheme: dark;
    --plane: #0d0d0d; --surface: #1a1a19;
    --ink: #ffffff; --ink-2: #c3c2b7; --muted: #898781;
    --hairline: #2c2c2a; --border: rgba(255,255,255,0.10);
    --meter: #3987e5; --meter-track: #383835;
    --good-bg: #10310f; --good-ink: #7ed67e;
    --warn-bg: #3a2d08; --warn-ink: #f5c95c;
    --off-bg: #262624; --off-ink: #c3c2b7;
  }
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--plane); color: var(--ink);
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif; line-height: 1.5; }
main { max-width: 980px; margin: 0 auto; padding: 24px 16px 48px; }
h1 { font-size: 1.4rem; margin: 0 0 4px; }
.sub { color: var(--ink-2); margin: 0 0 20px; }
.resumen { background: var(--surface); border: 1px solid var(--border);
  border-radius: 10px; padding: 16px 20px; margin-bottom: 20px; }
.kpis { display: flex; flex-wrap: wrap; gap: 12px; margin: 20px 0; }
.kpi { flex: 1 1 150px; background: var(--surface); border: 1px solid var(--border);
  border-radius: 10px; padding: 14px 16px; }
.kpi .v { font-size: 2rem; font-weight: 650; }
.kpi .l { color: var(--ink-2); font-size: 0.85rem; }
.filtros { display: flex; gap: 8px; flex-wrap: wrap; margin: 0 0 12px; }
.filtros button { border: 1px solid var(--border); background: var(--surface);
  color: var(--ink-2); border-radius: 999px; padding: 5px 14px; cursor: pointer; font-size: 0.85rem; }
.filtros button.activo { border-color: var(--ink); color: var(--ink); font-weight: 600; }
.tabla-wrap { overflow-x: auto; background: var(--surface);
  border: 1px solid var(--border); border-radius: 10px; }
table { border-collapse: collapse; width: 100%; font-size: 0.9rem; }
th { text-align: left; color: var(--muted); font-weight: 600; font-size: 0.78rem;
  text-transform: uppercase; letter-spacing: 0.03em; }
th, td { padding: 10px 12px; border-bottom: 1px solid var(--hairline); vertical-align: top; }
tr:last-child td { border-bottom: none; }
td.num { font-variant-numeric: tabular-nums; white-space: nowrap; }
.meter { display: inline-block; width: 64px; height: 6px; border-radius: 4px;
  background: var(--meter-track); vertical-align: middle; margin-left: 8px; overflow: hidden; }
.meter i { display: block; height: 100%; background: var(--meter); border-radius: 4px; }
.badge { display: inline-flex; align-items: center; gap: 5px; padding: 2px 10px;
  border-radius: 999px; font-size: 0.78rem; font-weight: 600; white-space: nowrap; }
.b-ofertar  { background: var(--good-bg); color: var(--good-ink); }
.b-revisar  { background: var(--warn-bg); color: var(--warn-ink); }
.b-descartar{ background: var(--off-bg);  color: var(--off-ink); }
a { color: var(--meter); }
.card { background: var(--surface); border: 1px solid var(--border);
  border-radius: 10px; padding: 16px 20px; margin: 14px 0; }
.card h3 { margin: 0 0 6px; font-size: 1.05rem; }
.card .meta { color: var(--ink-2); font-size: 0.88rem; margin-bottom: 10px; }
.card h4 { margin: 14px 0 4px; font-size: 0.85rem; text-transform: uppercase;
  letter-spacing: 0.03em; color: var(--muted); }
.card ul { margin: 4px 0; padding-left: 20px; }
.card li { margin: 3px 0; }
.pie { color: var(--muted); font-size: 0.8rem; margin-top: 28px; }
"""

BADGES = {
    "OFERTAR": ("b-ofertar", "&#10003;"),          # ✓
    "REVISAR PLIEGOS": ("b-revisar", "&#9888;"),   # ⚠
    "DESCARTAR": ("b-descartar", "&#10005;"),      # ✕
}


def badge_html(clasificacion):
    clase, icono = BADGES[clasificacion]
    return f'<span class="badge {clase}">{icono} {clasificacion}</span>'


def checklist_a_html(lineas):
    """Convierte las líneas del checklist (subtítulos **...** e ítems '- ') a HTML."""
    partes, abierta = [], False
    for linea in lineas:
        if linea.startswith("**") and linea.endswith("**"):
            if abierta:
                partes.append("</ul>")
                abierta = False
            texto = linea.replace("**", "")
            partes.append(f"<h4>{html.escape(texto)}</h4>")
        else:
            if not abierta:
                partes.append("<ul>")
                abierta = True
            partes.append(f"<li>{html.escape(linea.lstrip('- ').replace('**', ''))}</li>")
    if abierta:
        partes.append("</ul>")
    return "\n".join(partes)


def generar_informe_html(evaluados, empresa, dias, ruta_informes, resumen_texto):
    hoy = dt.date.today().isoformat()
    ruta = ruta_informes / f"informe_{hoy}.html"
    ofertar = [e for e in evaluados if e["clasificacion"] == "OFERTAR"]
    revisar = [e for e in evaluados if e["clasificacion"] == "REVISAR PLIEGOS"]
    descartar = [e for e in evaluados if e["clasificacion"] == "DESCARTAR"]

    filas = []
    for e in evaluados:
        enlace = (f'<a href="{html.escape(e["url"], quote=True)}" target="_blank" '
                  'rel="noopener">Ver proceso</a>') if e["url"] else "no disponible"
        filas.append(
            f'<tr data-c="{html.escape(e["clasificacion"])}">'
            f'<td class="num">{e["puntos"]}<span class="meter">'
            f'<i style="width:{e["puntos"]}%"></i></span></td>'
            f"<td>{badge_html(e['clasificacion'])}</td>"
            f"<td>{html.escape(e['nombre'])}</td>"
            f"<td>{html.escape(e['entidad'])}</td>"
            f'<td class="num">{html.escape(e["cuantia"])}</td>'
            f'<td class="num">{html.escape(e["cierre"])}</td>'
            f"<td>{enlace}</td></tr>"
        )

    tarjetas = []
    for e in ofertar:
        razones = "\n".join(f"<li>{html.escape(r)}</li>" for r in e["razones"])
        enlace = (f'<a href="{html.escape(e["url"], quote=True)}" target="_blank" '
                  'rel="noopener">Abrir en SECOP II</a>') if e["url"] else "enlace no disponible"
        tarjetas.append(f"""
<div class="card">
  <h3>{badge_html('OFERTAR')} {html.escape(e['nombre'])} &mdash; {e['puntos']}/100</h3>
  <div class="meta">{html.escape(e['entidad'])} &middot; {html.escape(e['cuantia'])}
    &middot; cierra {html.escape(e['cierre'])} &middot; {html.escape(e['modalidad'])}
    &middot; {enlace}</div>
  <h4>Por qu&eacute; se recomienda</h4>
  <ul>{razones}</ul>
  <h4>Qu&eacute; verificar manualmente en los pliegos</h4>
  {checklist_a_html(checklist_pliegos(empresa))}
</div>""")
    seccion_detalle = ("<h2>Detalle de las oportunidades recomendadas</h2>" + "".join(tarjetas)
                       if tarjetas else "")

    pagina = f"""<!doctype html>
<html lang="es">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Radar de licitaciones — {hoy}</title>
<style>{ESTILO_HTML}</style>
</head>
<body>
<main>
  <h1>Radar de licitaciones SECOP II</h1>
  <p class="sub">{html.escape(empresa['nombre'])} &middot; {hoy} &middot; últimos {dias} días</p>
  <div class="resumen">{html.escape(resumen_texto)}</div>
  <div class="kpis">
    <div class="kpi"><div class="v">{len(evaluados)}</div><div class="l">procesos revisados</div></div>
    <div class="kpi"><div class="v">{len(ofertar)}</div><div class="l">para ofertar</div></div>
    <div class="kpi"><div class="v">{len(revisar)}</div><div class="l">revisar pliegos</div></div>
    <div class="kpi"><div class="v">{len(descartar)}</div><div class="l">descartados</div></div>
  </div>
  <div class="filtros">
    <button class="activo" data-f="">Todos</button>
    <button data-f="OFERTAR">Ofertar</button>
    <button data-f="REVISAR PLIEGOS">Revisar pliegos</button>
    <button data-f="DESCARTAR">Descartar</button>
  </div>
  <div class="tabla-wrap">
    <table>
      <thead><tr><th>Puntaje</th><th>Recomendación</th><th>Proceso</th>
        <th>Entidad</th><th>Cuantía (COP)</th><th>Cierre</th><th>Enlace</th></tr></thead>
      <tbody>{''.join(filas) or '<tr><td colspan="7">Sin oportunidades en este período.</td></tr>'}</tbody>
    </table>
  </div>
  {seccion_detalle}
  <p class="pie">Informe generado autom&aacute;ticamente a partir de datos abiertos de
  datos.gov.co (dataset p6dx-8zbt). Los datos pueden tener rezago frente al SECOP II;
  confirme siempre fechas y valores en la plataforma oficial.</p>
</main>
<script>
document.querySelectorAll(".filtros button").forEach(function (b) {{
  b.addEventListener("click", function () {{
    document.querySelectorAll(".filtros button").forEach(function (x) {{ x.classList.remove("activo"); }});
    b.classList.add("activo");
    var f = b.dataset.f;
    document.querySelectorAll("tbody tr[data-c]").forEach(function (tr) {{
      tr.style.display = (!f || tr.dataset.c === f) ? "" : "none";
    }});
  }});
}});
</script>
</body>
</html>"""
    ruta.write_text(pagina, encoding="utf-8")
    return ruta


def inspeccionar():
    print("Consultando 5 registros de muestra...")
    datos = consultar_api({"$limit": 5})
    campos = sorted({k for r in datos for k in r})
    print(f"\nCampos reales del dataset ({len(campos)}):")
    for c in campos:
        print(f"  {c}")
    print("\nPrimer registro de muestra:")
    print(json.dumps(datos[0], indent=2, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description="Radar de licitaciones SECOP II")
    parser.add_argument("--dias", type=int, default=7, help="Días hacia atrás a consultar (default 7)")
    parser.add_argument("--config", default="empresa.yaml", help="Ruta al perfil de la empresa")
    parser.add_argument("--inspeccionar", action="store_true",
                        help="Solo imprime los nombres reales de campos de la API y sale")
    args = parser.parse_args()

    if args.inspeccionar:
        inspeccionar()
        return

    ruta_config = Path(args.config)
    if not ruta_config.exists():
        sys.exit(f"No existe {ruta_config}. Copie empresa.ejemplo.yaml a empresa.yaml y llénelo.")
    empresa = yaml.safe_load(ruta_config.read_text(encoding="utf-8"))
    for clave in ("nombre", "unspsc", "cuantia_minima", "cuantia_maxima"):
        if not empresa.get(clave):
            sys.exit(f"Falta la clave obligatoria '{clave}' en {ruta_config}.")

    print(f"Radar de licitaciones para {empresa['nombre']} — últimos {args.dias} días")
    procesos = descargar_procesos(args.dias)

    evaluados = []
    for r in procesos:
        if not esta_abierto(r):
            continue
        codigo = digitos_unspsc(valor(r, "unspsc"))
        if coincidencia_unspsc(codigo, empresa["unspsc"]) < 4:
            continue  # ni siquiera es la misma familia UNSPSC
        puntos, clasificacion, razones = evaluar(r, empresa)
        cuantia = parsear_numero(valor(r, "cuantia"))
        cierre = parsear_fecha(valor(r, "fecha_cierre"))
        evaluados.append({
            "puntos": puntos,
            "clasificacion": clasificacion,
            "razones": razones,
            "nombre": str(valor(r, "nombre") or valor(r, "descripcion") or "(sin nombre)")[:120],
            "entidad": valor(r, "entidad") or "sin dato",
            "cuantia": f"${cuantia:,.0f}" if cuantia is not None else "sin dato",
            "cierre": cierre.date().isoformat() if cierre else "sin dato",
            "modalidad": valor(r, "modalidad") or "sin dato",
            "url": url_proceso(r),
        })
    evaluados.sort(key=lambda e: e["puntos"], reverse=True)

    ruta_informes = Path(__file__).parent / "informes"
    ruta_informes.mkdir(exist_ok=True)
    ruta_md = generar_informe(evaluados, empresa, args.dias, ruta_informes)
    ruta_html = generar_informe_html(evaluados, empresa, args.dias, ruta_informes,
                                     texto_resumen(evaluados, args.dias))
    print(f"  {len(evaluados)} procesos evaluados "
          f"({sum(1 for e in evaluados if e['clasificacion'] == 'OFERTAR')} para OFERTAR).")
    print(f"Informes generados:\n  {ruta_md}\n  {ruta_html}  (abrir con doble clic en el navegador)")


if __name__ == "__main__":
    main()
