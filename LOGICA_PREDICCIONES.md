# Lógica de Predicción de Probabilidad de Conexión — ECR Drivers

## Qué predice el sistema

Para cada conductor ECR, para cada hora del día (0–23), para cada uno de los próximos 5 días (incluyendo hoy), el sistema calcula un número entre 0 y 1 que representa **la probabilidad de que ese conductor esté conectado en esa hora específica**.

Ejemplo: `conductor 4821 · jueves · 17:00 → 0.68` significa que históricamente ese conductor se conecta a las 5pm los jueves un 68% de las veces.

---

## Fase 1 — Base histórica

### Fuente de datos

Se consulta la tabla `driver_connection_times_totals` en Redshift, que tiene una fila por conductor por día con 24 columnas binarias (`hour_0` … `hour_23`) indicando si el conductor estuvo conectado al menos un minuto en esa hora.

El histórico abarca desde el 1 de enero del año en curso hasta 3 días antes de hoy.

### Conteos crudos

Para cada combinación de `(conductor, día_semana, contexto_del_día, hora)` se cuenta cuántos días históricos el conductor estuvo conectado. El denominador es el número total de días de ese tipo que existieron en el período, independientemente de si el conductor estuvo activo.

La probabilidad base sería simplemente:

```
P = días_conectado / días_totales_del_tipo
```

### Contextos del día (buckets)

No todos los días son iguales. El sistema clasifica cada fecha en uno de estos contextos, en orden de prioridad:

| Contexto | Descripción |
|---|---|
| `holiday` | Feriado nacional venezolano |
| `banking_holiday` | Día bancario (sin actividad financiera) |
| `post_quincena` | 5 días después del 1 o el 15 del mes (días de pago de Ridery) |
| `normal` | Cualquier otro día |

Esto significa que un miércoles normal y un miércoles post-quincena tienen probabilidades distintas para el mismo conductor, porque el comportamiento de conexión cambia con el dinero recién recibido.

Si un contexto tiene menos de 3 días históricos (por ejemplo, solo hay 2 feriados en el histórico), el sistema hace **fallback** al contexto más general para evitar estimaciones ruidosas.

---

## Fase 2 — Corrección reciente (blend bayesiano)

El histórico anual captura patrones estables, pero no detecta cambios recientes en el comportamiento de un conductor (se fue de vacaciones, cambió de horario, empezó a trabajar más). Para esto se usa una ventana de los **últimos 3 días**.

### Fórmula de blend (pseudo-conteo bayesiano)

```
conteos_finales = hist_count + 5 × recent_count
días_finales    = hist_days  + 5 × recent_days

P_base = conteos_finales / días_finales
```

Cada día reciente cuenta como si fueran **5 días históricos**. Esto da más peso a lo que pasó en los últimos 3 días sin descartar el patrón de todo el año.

Si el conductor no se conectó en los últimos 3 días, el blend suaviza hacia abajo. Si se conectó más de lo usual, sube.

---

## Fase 3 — Ajustes por comportamiento reciente

Una vez calculada la probabilidad base, se aplican tres correcciones adicionales en orden:

### 3.1 Rolling blend (momentum por hora)

Se calcula la tasa de conexión real de los últimos 14 días para cada combinación `(conductor, hora)`, ignorando el día de semana. Esto captura si el conductor está en un período de alta o baja actividad independientemente del contexto del día.

```
P = 0.75 × P_base  +  0.25 × tasa_rolling_14d
```

El 25% de peso al rolling evita que el sistema sea demasiado conservador con conductores que cambiaron de hábitos recientemente.

### 3.2 Corrección por antigüedad (tenure)

Un conductor con solo 5 días de historial genera estimaciones muy ruidosas (una sola observación puede dar P=1.0 o P=0.0). Para suavizar esto, los conductores con menos de **21 días** de historial activo se mezclan con el promedio del grupo:

```
w = min(1.0, días_historial / 21)

P = w × P_individual  +  (1 - w) × P_promedio_grupo_activo
```

Un conductor nuevo (w=0) recibe el promedio del grupo. Uno con 21+ días (w=1) usa su perfil propio con total confianza.

### 3.3 Multiplicador de estado de actividad

Se evalúa cuántos días de los últimos 14 estuvo activo el conductor y se aplica un multiplicador:

| Estado | Criterio | Multiplicador |
|---|---|---|
| **Activo** | ≥ 4 días conectado en últimos 14 | × 1.00 |
| **Derivando** | 1–3 días conectado en últimos 14 | × 0.55 |
| **Inactivo** | 0 días conectado en últimos 14 | × 0.15 |

Un conductor inactivo puede tener un perfil histórico excelente, pero si no se ha conectado en dos semanas, su probabilidad real se reduce drásticamente. El multiplicador 0.15 no lleva la probabilidad a cero — deja abierta la posibilidad de que vuelva.

---

## Probabilidad final

Aplicando los tres ajustes en orden:

```
P1 = 0.75 × P_base + 0.25 × rolling_14d           (momentum)
P2 = w × P1 + (1 - w) × promedio_activos           (antigüedad)
P_final = P2 × multiplicador_actividad             (estado)
```

El CSV y el visualizador guardan tanto `probability_base` (antes de ajustes) como `probability_connected` (final), para poder auditar el impacto de cada corrección.

---

## Clasificación de turno

Cada conductor se asigna a un bloque horario según en qué horas tiene mayor probabilidad promedio:

| Bloque | Horas |
|---|---|
| Madrugada | 0 – 5 |
| Mañana | 6 – 10 |
| Mediodía | 11 – 14 |
| Tarde | 15 – 19 |
| Nocturno | 20 – 23 |

Si la probabilidad promedio total del conductor (suma de las 24 horas / 24) es menor a 0.02, se clasifica como **Indeterminado** — conductor sin actividad real en el período.

---

## Proyección de 5 días

El sistema siempre proyecta **hoy + 4 días calendario**. Para cada fecha se aplica el contexto correcto (feriado, post-quincena, normal) y se usa la probabilidad del día de semana correspondiente. Si el pipeline se corre 3 veces al día, los días solapados se recalculan con los datos más recientes.

---

## Caché y optimización

El histórico anual (~60 segundos de consulta) se guarda en disco en formato comprimido (`gzip + pickle`). Las corridas 2ª y 3ª del mismo día lo cargan en ~1 segundo. Solo los últimos 3 días se vuelven a consultar a Redshift en cada corrida.

El caché se invalida automáticamente al día siguiente (se incluye la fecha en el nombre del archivo).

---

## Historial de predicciones

Cada corrida guarda en SQLite (`predictions_history.db`) la probabilidad predicha por `(conductor, fecha, hora)`. Cuando en el futuro se agreguen datos reales de conexión, el cruce permite:

1. **Calibración**: medir si P=0.7 efectivamente ocurre 70% de las veces.
2. **Entrenamiento de modelo ML**: LightGBM u otro modelo puede aprender qué features predicen mejor la conexión real.
3. **Medición del impacto de pushes**: cruzar `push_notifications` con `predictions` y datos reales para saber si una notificación aumentó la probabilidad de conexión en la hora objetivo.

---

## Parámetros clave (ajustables en `ecr_config.py`)

| Parámetro | Valor actual | Efecto |
|---|---|---|
| `RECENCY_WINDOW_DAYS` | 3 | Días recientes que corrigen el histórico |
| `RECENCY_WEIGHT` | 5 | Cuánto vale cada día reciente vs histórico |
| `ACTIVITY_WINDOW_DAYS` | 14 | Ventana para clasificar estado de actividad |
| `ACTIVITY_THRESHOLD_ACTIVE` | 4 | Días mínimos para ser "activo" |
| `CONFIDENCE_ACTIVE` | 1.00 | Multiplicador conductor activo |
| `CONFIDENCE_DRIFTING` | 0.55 | Multiplicador conductor derivando |
| `CONFIDENCE_INACTIVE` | 0.15 | Multiplicador conductor inactivo |
| `ROLLING_BLEND_WEIGHT` | 0.25 | Peso del rolling 14d en el blend final |
| `TENURE_MIN_DAYS` | 21 | Días mínimos para usar perfil individual |
| `MIN_BUCKET_DAYS` | 3 | Mínimo histórico en un contexto para usarlo |
| `FORECAST_DAYS` | 5 | Días a proyectar (incluye hoy) |
