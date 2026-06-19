# Lógica de Predicción de Probabilidad de Conexión — ECR Drivers

## Qué predice el sistema

Para cada conductor ECR, para cada hora del día (0–23), para cada uno de los próximos 5 días (incluyendo hoy), el sistema calcula un número entre 0 y 1 que representa **la probabilidad de que ese conductor esté conectado en esa hora específica**.

Ejemplo: `conductor 4821 · jueves · 17:00 → 0.68` significa que históricamente ese conductor se conecta a las 5pm los jueves un 68% de las veces.

---

## Fase 1 — Base histórica

### Fuente de datos

Se consulta la tabla `driver_connection_times_totals` en Redshift, que tiene una fila por conductor por día con 24 columnas binarias (`hour_0` … `hour_23`) indicando si el conductor estuvo conectado al menos un minuto en esa hora.

El histórico abarca desde el 1 de enero del año en curso hasta **4 días antes de hoy** (sin solaparse con la ventana reciente).

### Ventanas de fecha (sin solapamiento)

```
hist_start   = 1 de enero del año en curso
hist_end     = hoy − (RECENCY_WINDOW_DAYS + 1)    # ej. hoy−4 con ventana de 3 días
recent_start = hoy − RECENCY_WINDOW_DAYS          # ej. hoy−3
recent_end   = ayer
```

Ningún día aparece en ambas ventanas. Si `hist_end < hist_start` (inicio de año), el histórico queda vacío y solo corre la ventana reciente.

### Conteos crudos y denominador por conductor

Para cada combinación de `(conductor, día_semana, contexto_del_día, hora)` se cuenta cuántos días el conductor estuvo conectado. El denominador es el número de **días elegibles de ese tipo desde la primera fecha observada del conductor**, no desde el inicio global del año.

Esto evita penalizar conductores nuevos o reactivados con meses artificiales de “no conectado”.

```
P = días_conectado / días_elegibles_del_tipo_desde_primera_observación
```

### Contextos del día (buckets)

No todos los días son iguales. El sistema clasifica cada fecha en uno de estos contextos, en orden de prioridad:

| Contexto | Descripción |
|---|---|
| `holiday` | Feriado nacional venezolano |
| `banking_holiday` | Día bancario (sin actividad financiera) |
| `post_quincena` | 5 días después del 1 o el 15 del mes (días de pago de Ridery) |
| `normal` | Cualquier otro día |

Si un contexto tiene menos de 3 días históricos, el sistema hace **fallback** al contexto más general.

---

## Fase 2 — Corrección reciente (blend bayesiano)

Ventana de los **últimos 3 días** (sin solapar con el histórico).

```
conteos_finales = hist_count + 5 × recent_count
días_finales    = hist_denom  + 5 × recent_denom

P_base = conteos_finales / días_finales
```

Cada día reciente cuenta como **5 días históricos**.

---

## Fase 3 — Ajustes por comportamiento reciente

### 3.1 Rolling blend (momentum por hora)

Tasa de conexión de los últimos 14 días por `(conductor, hora)`, ignorando día de semana.

El denominador usa **días calendario elegibles** en la ventana (desde la primera observación reciente del conductor), no solo los días con fila en Redshift. Esto evita sobreestimar conductores con pocas observaciones recientes.

```
eligible_days = min(14, hoy − max(primera_obs_reciente, hoy−14))
tasa_rolling  = conexiones_en_hora / eligible_days

P = 0.75 × P_base + 0.25 × tasa_rolling
```

### 3.2 Corrección por antigüedad (tenure)

```
w = min(1.0, días_historial / 21)
P = w × P_individual + (1 − w) × P_promedio_grupo_activo
```

### 3.3 Multiplicador de estado de actividad

| Estado | Criterio | Multiplicador |
|---|---|---|
| **Activo** | ≥ 4 días conectado en últimos 14 | × 1.00 |
| **Derivando** | 1–3 días conectado en últimos 14 | × 0.55 |
| **Inactivo** | 0 días conectado en últimos 14 | × 0.15 |

---

## Probabilidad final y campos de auditoría

```
P1 = 0.75 × P_base + 0.25 × rolling_14d           (momentum)
P2 = w × P1 + (1 − w) × promedio_activos           (antigüedad)
P_final = P2 × multiplicador_actividad             (estado)
```

El CSV y el visualizador exponen cada paso intermedio:

| Campo | Descripción |
|---|---|
| `probability_base` | Tras blend histórico + reciente |
| `rolling_rate_14d` | Tasa rolling usada en el blend |
| `probability_after_rolling` | Tras paso 3.1 |
| `group_prior_probability` | Promedio del grupo activo usado en tenure |
| `tenure_weight` | Peso del perfil individual (0–1) |
| `probability_after_tenure` | Tras paso 3.2 |
| `activity_multiplier` | Factor de confianza por estado |
| `days_since_last_connection` | Días desde la última conexión |
| `probability_connected` | Probabilidad final |

---

## Fase 4 — Ajuste por lluvia (solo Caracas)

La lluvia es una capa **post-pipeline**, aplicada después de `probability_connected`. Solo afecta conductores con `city = caracas`.

### Sensibilidad a la lluvia (`rain_sensitivity`)

Se calcula por conductor comparando su tasa de conexión en horas lluviosas vs secas (datos históricos cruzados con clima observado de Caracas):

```
rain_sensitivity = rate_connected_rainy − rate_connected_dry
```

- Negativo → conecta menos cuando llueve (aversión a la lluvia)
- Positivo → conecta más cuando llueve
- `null` → muestras insuficientes (< 20 slots lluviosos o secos)

Requiere al menos 20 horas clasificadas como lluviosas y 20 como secas.

### Probabilidad ajustada por lluvia (`probability_rain_adjusted`)

Cuando hay pronóstico de precipitación para la hora objetivo:

```
probability_rain_adjusted = clamp01(
    probability_connected + rain_sensitivity × avg_pop
)
```

`avg_pop` es la probabilidad de precipitación citywide de Caracas para esa fecha/hora (de `climate_forecast`).

Conductores sin `rain_sensitivity` o fuera de Caracas mantienen `probability_rain_adjusted = probability_connected`.

### Clasificación en UI

| Nivel | Umbral (`rain_sensitivity`) |
|---|---|
| Alta sensibilidad | ≤ −0.15 |
| Media sensibilidad | ≤ −0.05 |
| Baja sensibilidad | > −0.05 y < 0 |
| No relacionado | ≥ 0 y ≤ 0.05 |
| Lluvia lover | > 0.05 |

---

## Fase 5 — Ajuste por conexión real (cada 15 minutos, solo hoy)

Capa **post-pipeline** que usa el tracker en vivo (`driver_location_current`, `driver_connections`). Se recalcula cada **15 minutos** y solo afecta las horas de **hoy** (hora actual → 23).

### Cadena de probabilidad efectiva

```
probability_connected → probability_rain_adjusted → probability_live_adjusted
```

### Lógica

- **Momentum:** conectado ahora → sube probabilidad en hora actual y horas futuras del perfil mientras `hours_connected < preferred_daily_hours`.
- **Fatiga:** si ya cumplió su turno típico (ej. 8 h conectadas de 8 h previstas) → baja fuerte la probabilidad de seguir conectado.
- **Desconexión parcial:** conectó antes hoy pero está offline → penalización en horas futuras.
- **Arranque tardío:** hora pico, no conectado, minutos avanzando → penalización progresiva.

`preferred_daily_hours` = cantidad de horas de hoy con probabilidad base ≥ 0.20.

### Ejecución

```bash
make live-adjust   # manual
# scheduler: automático cada :00, :15, :30, :45
```

---

## Fase 6 — Puerta por carro asignado (`car_rentals`)

Capa **post-pipeline** aplicada al final de cada corrida de live-adjust (cada 15 minutos). Usa la tabla `car_rentals_status`, sincronizada en tiempo real por el tracker desde MongoDB.

### Regla de elegibilidad

Un conductor puede tener predicción distinta de cero solo si existe al menos un documento en `car_rentals` con:
- `driver.unique_id` = `provider_id` del conductor
- `status = 1` (carro asignado y activo)

Si el conductor no tiene carro asignado, perdió el carro (`status != 1`), o no aparece en `car_rentals`, su predicción efectiva se fuerza a **0**.

### Alcance

Afecta **toda la ventana de pronóstico** (hoy + 4 días): `probability_live_adjusted = 0` en todas las filas del conductor hasta que recupere un carro con `status = 1`.

### Cadena de probabilidad efectiva (actualizada)

```
probability_connected → probability_rain_adjusted → probability_live_adjusted
                                                      ↑ incluye ajuste live (Fase 5)
                                                      ↑ y puerta por carro (Fase 6)
```

### Ejecución

Misma corrida que Fase 5 — no requiere comando adicional:

```bash
make live-adjust   # manual
# scheduler: automático cada :00, :15, :30, :45
```

Desactivar con `TRACKER_CAR_GATE_ENABLED=false` (tracker deja de vigilar `car_rentals` y el backend omite la puerta).

---

## Clasificación de turno

| Bloque | Horas |
|---|---|
| Madrugada | 0 – 5 |
| Mañana | 6 – 10 |
| Mediodía | 11 – 14 |
| Tarde | 15 – 19 |
| Nocturno | 20 – 23 |

Si la probabilidad promedio total del conductor es menor a 0.02 → **Indeterminado**.

---

## Proyección de 5 días

Hoy + 4 días calendario. Cada fecha usa el contexto correcto (feriado, post-quincena, normal) y la probabilidad del día de semana correspondiente.

---

## Caché y optimización

El histórico anual se guarda en disco (`gzip + pickle`). Las corridas 2ª y 3ª del mismo día lo cargan en ~1 segundo. Solo los últimos 3 días se vuelven a consultar a Redshift.

---

## Backtesting

Script separado: `python -m application.backtest_ecr_driver_weekly_profile --today YYYY-MM-DD`

Evalúa calibración con evaluación **time-aware** (sin split aleatorio):

1. Corre la lógica de features como si `--today` fuera el presente
2. Genera predicciones para los próximos 5 días
3. Cruza con outcomes reales de `driver_connection_times_totals`
4. Produce Brier Score, calibración por buckets (0.00–0.10, …, 0.90–1.00) y comparación hora a hora de conductores esperados vs reales

Salidas en `data/backtest/`:
- `backtest_predictions_*.csv`
- `backtest_calibration_*.csv`
- `backtest_summary_*.csv`

---

## Historial de predicciones

Cada corrida guarda en SQLite (`predictions_history.db`) la probabilidad predicha por `(conductor, fecha, hora)`. Permite calibración, entrenamiento ML futuro y medición de impacto de pushes.

---

## Parámetros clave (ajustables en `ecr_config.py` / `pipeline_params.py`)

| Parámetro | Valor actual | Efecto |
|---|---|---|
| `RECENCY_WINDOW_DAYS` | 3 | Días recientes que corrigen el histórico |
| `RECENCY_WEIGHT` | 5 | Peso de cada día reciente vs histórico |
| `ACTIVITY_WINDOW_DAYS` | 14 | Ventana para clasificar estado de actividad |
| `ACTIVITY_THRESHOLD_ACTIVE` | 4 | Días mínimos para ser "activo" |
| `CONFIDENCE_ACTIVE` | 1.00 | Multiplicador conductor activo |
| `CONFIDENCE_DRIFTING` | 0.55 | Multiplicador conductor derivando |
| `CONFIDENCE_INACTIVE` | 0.15 | Multiplicador conductor inactivo |
| `ROLLING_BLEND_WEIGHT` | 0.25 | Peso del rolling 14d en el blend final |
| `TENURE_MIN_DAYS` | 21 | Días mínimos para usar perfil individual |
| `MIN_BUCKET_DAYS` | 3 | Mínimo histórico en un contexto para usarlo |
| `FORECAST_DAYS` | 5 | Días a proyectar (incluye hoy) |
| `MIN_RAIN_SAMPLES` | 20 | Mínimo slots lluviosos/secos para sensibilidad |
| `RAIN_MM_THRESHOLD` | 0.0 | Umbral mm para clasificar hora como lluviosa |
| `LIVE_CONNECTED_NOW_BLEND` | 0.82 | Peso de persistencia cuando está conectado ahora |
| `LIVE_MOMENTUM_WEIGHT` | 0.35 | Boost por momentum en horas futuras del turno |
| `LIVE_FATIGUE_PENALTY_MAX` | 0.75 | Penalización máxima por turno cumplido |
