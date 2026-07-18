# Radar de licitaciones SECOP II (FASE 1)

Busca procesos de contratación abiertos en SECOP II (datos abiertos de
datos.gov.co), los califica de 0 a 100 según el perfil de la empresa y genera
un informe en `informes/` con recomendaciones: **OFERTAR / REVISAR PLIEGOS /
DESCARTAR**.

## Instalación

```bash
pip install requests pyyaml
```

## Configuración

```bash
cp empresa.ejemplo.yaml empresa.yaml
```

Edite `empresa.yaml` con los datos reales: códigos UNSPSC del RUP,
departamentos de operación, rango de cuantía, experiencia e indicadores
financieros. Los comentarios del archivo explican cada campo.

## Uso

```bash
python3 main.py              # procesos de los últimos 7 días
python3 main.py --dias 14    # ampliar el rango
```

Cada corrida genera dos versiones del informe en `informes/`:

- `informe_AAAA-MM-DD.md` — texto plano, útil para correo o control de versiones.
- `informe_AAAA-MM-DD.html` — versión visual para el gerente: se abre con doble
  clic en cualquier navegador (no necesita servidor ni internet), con
  indicadores, filtros por recomendación y tabla ordenada por puntaje.

## Si la API cambia de esquema

El código no asume nombres fijos de columnas: cada campo tiene una lista de
nombres candidatos (tabla `CAMPOS` en `main.py`). Para ver los nombres reales
que devuelve la API hoy:

```bash
python3 main.py --inspeccionar
```

Si algún campo aparece como "sin dato" en los informes, compare la salida de
ese comando con la tabla `CAMPOS` y agregue el nombre real a la lista.
