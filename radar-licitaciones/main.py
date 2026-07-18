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


def generar_informe(evaluados, empresa, dias, ruta_informes):
    hoy = dt.date.today().isoformat()
    ruta = ruta_informes / f"informe_{hoy}.md"
    ofertar = [e for e in evaluados if e["clasificacion"] == "OFERTAR"]
    revisar = [e for e in evaluados if e["clasificacion"] == "REVISAR PLIEGOS"]

    lineas = [
        f"# Radar de licitaciones SECOP II — {hoy}",
        "",
        f"**Empresa:** {empresa['nombre']}",
        "",
        "## Resumen ejecutivo",
        "",
        f"Se revisaron **{len(evaluados)} procesos** publicados en los últimos {dias} días "
        f"relacionados con la actividad de la empresa. De ellos, "
        + (f"**{len(ofertar)} se recomienda(n) para presentar oferta**" if ofertar
           else "**ninguno alcanza puntaje para oferta directa**")
        + f", {len(revisar)} amerita(n) revisar los pliegos antes de decidir, "
        "y el resto se pueden descartar.",
        "",
    ]
    if ofertar:
        mejor = ofertar[0]
        lineas.append(f"La oportunidad más atractiva es **{mejor['nombre']}** de "
                      f"*{mejor['entidad']}* (puntaje {mejor['puntos']}/100, cierra el {mejor['cierre']}). "
                      "Se recomienda revisar los pliegos esta misma semana: los plazos en SECOP II son cortos.")
    elif revisar:
        lineas.append("Ninguna oportunidad alcanzó puntaje para recomendación directa, pero hay "
                      "procesos que vale la pena mirar en detalle (tabla abajo).")
    else:
        lineas.append("No se encontraron oportunidades relevantes en este período. "
                      "Se sugiere ampliar el rango de días o revisar los códigos UNSPSC configurados.")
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
    ruta = generar_informe(evaluados, empresa, args.dias, ruta_informes)
    print(f"  {len(evaluados)} procesos evaluados "
          f"({sum(1 for e in evaluados if e['clasificacion'] == 'OFERTAR')} para OFERTAR).")
    print(f"Informe generado: {ruta}")


if __name__ == "__main__":
    main()
