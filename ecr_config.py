"""
ecr_config.py — Configuración centralizada del pipeline ECR Driver Weekly Profile.

Contiene:
- Parámetros de ajuste del pipeline (pesos, ventanas)
- Regla de post-quincena basada en los días de pago de Ridery
- Calendario de feriados nacionales y bancarios de Venezuela (2025-2027)
- DayContext: clasifica cualquier fecha en su bucket de contexto
- classify_date(): función principal de clasificación
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

# ─────────────────────────────────────────────────────────────
#  Parámetros del pipeline
# ─────────────────────────────────────────────────────────────

FORECAST_DAYS: int = 5
"""Días a proyectar hacia adelante, empezando por hoy (inclusive)."""

RECENCY_WINDOW_DAYS: int = 3
"""Cuántos días recientes se usan para corregir las probabilidades base."""

RECENCY_WEIGHT: int = 5
"""Cada observación reciente vale este número de observaciones históricas.
Aumentar → más peso a los datos de los últimos 3 días.
Disminuir → más conservador, confía más en el histórico largo."""

MIN_BUCKET_DAYS: int = 3
"""Mínimo de días históricos en un bucket de contexto para usar su probabilidad.
Si hay menos, se hace fallback al bucket más general."""

# ─────────────────────────────────────────────────────────────
#  Estado de actividad
# ─────────────────────────────────────────────────────────────

ACTIVITY_WINDOW_DAYS: int = 14
"""Días hacia atrás para evaluar si el conductor sigue activo."""

ACTIVITY_THRESHOLD_ACTIVE: int = 4
"""Días conectados (de los últimos 14) para clasificar como 'activo'."""

CONFIDENCE_ACTIVE: float   = 1.00
"""Multiplicador de probabilidad para conductores activos — sin cambio."""

CONFIDENCE_DRIFTING: float = 0.55
"""Multiplicador para conductores que están derivando (1-3 días activos en 14)."""

CONFIDENCE_INACTIVE: float = 0.15
"""Multiplicador para conductores inactivos (0 días activos en 14). Descuento fuerte."""

# ─────────────────────────────────────────────────────────────
#  Rolling rates
# ─────────────────────────────────────────────────────────────

ROLLING_WINDOW_DAYS: int  = 14
"""Ventana en días para calcular tasa de conexión reciente por hora."""

ROLLING_BLEND_WEIGHT: float = 0.25
"""Peso de la tasa rolling en el blend final.
0.25 = 25% rolling últimos 14 días + 75% histórico anual."""

# ─────────────────────────────────────────────────────────────
#  Antigüedad mínima
# ─────────────────────────────────────────────────────────────

TENURE_MIN_DAYS: int = 21
"""Días de historial mínimos para usar el perfil individual con plena confianza.
Conductores con menos días se mezclan con el promedio del grupo para suavizar."""

# ─────────────────────────────────────────────────────────────
#  Bloques horarios para clasificación de turno
#
#  Lógica: asignar al bloque con mayor probabilidad promedio.
#  "Indeterminado" solo si el avg total < SCHEDULE_INDET_THRESHOLD
#  (conductor prácticamente inactivo en todos los bloques).
#  Con este sistema los Indeterminados caen de ~70% a <1%.
# ─────────────────────────────────────────────────────────────

SCHEDULE_BLOCKS: dict[str, list[int]] = {
    "Madrugada": list(range(0, 6)),     # 00-05
    "Mañana":    list(range(6, 11)),    # 06-10
    "Mediodía":  list(range(11, 15)),   # 11-14
    "Tarde":     list(range(15, 20)),   # 15-19  ← pico principal
    "Nocturno":  list(range(20, 24)),   # 20-23
}
"""Bloques horarios para clasificar el turno de cada conductor.
Cada conductor se asigna al bloque donde tiene mayor probabilidad promedio."""

SCHEDULE_INDET_THRESHOLD: float = 0.02
"""Si el avg total del conductor (todas las horas / 24) es menor a esto,
se clasifica como Indeterminado (conductor sin actividad real)."""

WEEKDAY_NAMES: list[str] = [
    "Domingo", "Lunes", "Martes", "Miercoles",
    "Jueves", "Viernes", "Sabado",
]
"""Nombres de días de semana en convención venezolana (0=Domingo … 6=Sábado)."""


# ─────────────────────────────────────────────────────────────
#  Calendario de pagos — post-quincena
# ─────────────────────────────────────────────────────────────

PAY_DAYS_OF_MONTH: list[int] = [1, 15]
"""Días del mes en que Ridery paga a los conductores."""

POST_QUINCENA_WINDOW: int = 5
"""Días después de cada fecha de pago que se consideran 'alta demanda'.
  Después del 1:  días 2–6 del mes
  Después del 15: días 16–20 del mes
"""


def is_post_quincena(d: dt.date) -> bool:
    """True si `d` cae dentro de la ventana de alta demanda post-pago.

    Maneja el caso cross-mes: e.g. si el pago es el 15 y el mes tiene 30 días,
    los días 16-20 siguen siendo del mismo mes, pero si el pago es el 1 enero,
    los días 2-6 de enero también están cubiertos correctamente.
    """
    for pay_day in PAY_DAYS_OF_MONTH:
        for offset in range(1, POST_QUINCENA_WINDOW + 1):
            # Caso mismo mes
            try:
                pay_date = dt.date(d.year, d.month, pay_day)
                if d == pay_date + dt.timedelta(days=offset):
                    return True
            except ValueError:
                pass
            # Caso mes anterior (cross-mes: pago cerca de fin de mes)
            try:
                if d.month == 1:
                    prev_pay = dt.date(d.year - 1, 12, pay_day)
                else:
                    import calendar as _cal
                    last_day = _cal.monthrange(d.year, d.month - 1)[1]
                    actual_pay = min(pay_day, last_day)
                    prev_pay = dt.date(d.year, d.month - 1, actual_pay)
                if d == prev_pay + dt.timedelta(days=offset):
                    return True
            except ValueError:
                pass
    return False


# ─────────────────────────────────────────────────────────────
#  Feriados Venezuela
# ─────────────────────────────────────────────────────────────
#
#  Fuente: Gaceta Oficial + SUDEBAN (feriados bancarios)
#  Actualizar anualmente. Los feriados variables (Carnaval, Semana Santa)
#  están fijados para 2025-2027; agregar años siguientes cuando se publiquen.

_NATIONAL_HOLIDAYS: frozenset[dt.date] = frozenset({
    # ── 2025 ──────────────────────────────────────────────────
    dt.date(2025, 1, 1),    # Año Nuevo
    dt.date(2025, 3, 3),    # Lunes de Carnaval
    dt.date(2025, 3, 4),    # Martes de Carnaval
    dt.date(2025, 4, 17),   # Jueves Santo
    dt.date(2025, 4, 18),   # Viernes Santo
    dt.date(2025, 4, 19),   # Declaración de Independencia (1810)
    dt.date(2025, 5, 1),    # Día del Trabajador
    dt.date(2025, 6, 24),   # Batalla de Carabobo
    dt.date(2025, 7, 5),    # Día de la Independencia
    dt.date(2025, 7, 24),   # Natalicio de Simón Bolívar
    dt.date(2025, 10, 12),  # Día de la Resistencia Indígena
    dt.date(2025, 12, 24),  # Nochebuena
    dt.date(2025, 12, 25),  # Navidad
    dt.date(2025, 12, 31),  # Nochevieja
    # ── 2026 ──────────────────────────────────────────────────
    dt.date(2026, 1, 1),
    dt.date(2026, 2, 16),   # Lunes de Carnaval
    dt.date(2026, 2, 17),   # Martes de Carnaval
    dt.date(2026, 4, 2),    # Jueves Santo
    dt.date(2026, 4, 3),    # Viernes Santo
    dt.date(2026, 4, 19),
    dt.date(2026, 5, 1),
    dt.date(2026, 6, 24),
    dt.date(2026, 7, 5),
    dt.date(2026, 7, 24),
    dt.date(2026, 10, 12),
    dt.date(2026, 12, 24),
    dt.date(2026, 12, 25),
    dt.date(2026, 12, 31),
    # ── 2027 ──────────────────────────────────────────────────
    dt.date(2027, 1, 1),
    dt.date(2027, 3, 1),    # Lunes de Carnaval
    dt.date(2027, 3, 2),    # Martes de Carnaval
    dt.date(2027, 4, 22),   # Jueves Santo
    dt.date(2027, 4, 23),   # Viernes Santo
    dt.date(2027, 4, 19),
    dt.date(2027, 5, 1),
    dt.date(2027, 6, 24),
    dt.date(2027, 7, 5),
    dt.date(2027, 7, 24),
    dt.date(2027, 10, 12),
    dt.date(2027, 12, 24),
    dt.date(2027, 12, 25),
    dt.date(2027, 12, 31),
})

# Feriados bancarios adicionales (días que cierran bancos pero NO son
# feriados nacionales). Incluye puentes y días SUDEBAN específicos.
_BANKING_ONLY_HOLIDAYS: frozenset[dt.date] = frozenset({
    # ── 2025 ──────────────────────────────────────────────────
    dt.date(2025, 3, 1),    # Sábado pre-Carnaval (algunos bancos)
    dt.date(2025, 4, 14),   # Lunes Santo (bancario)
    dt.date(2025, 4, 15),   # Martes Santo (bancario)
    dt.date(2025, 4, 16),   # Miércoles Santo (bancario)
    dt.date(2025, 11, 1),   # Día de Todos los Santos (bancario)
    # ── 2026 ──────────────────────────────────────────────────
    dt.date(2026, 2, 14),   # Sábado pre-Carnaval
    dt.date(2026, 3, 30),   # Lunes Santo
    dt.date(2026, 3, 31),   # Martes Santo
    dt.date(2026, 4, 1),    # Miércoles Santo
    dt.date(2026, 11, 1),
    # ── 2027 ──────────────────────────────────────────────────
    dt.date(2027, 4, 19),   # Lunes Santo
    dt.date(2027, 4, 20),   # Martes Santo
    dt.date(2027, 4, 21),   # Miércoles Santo
    dt.date(2027, 11, 1),
})


def is_national_holiday(d: dt.date) -> bool:
    """True si `d` es feriado nacional venezolano."""
    return d in _NATIONAL_HOLIDAYS


def is_banking_holiday(d: dt.date) -> bool:
    """True si `d` es feriado bancario pero NO feriado nacional.
    Los feriados nacionales son un superset de los bancarios a efectos de demanda.
    """
    return d in _BANKING_ONLY_HOLIDAYS


# ─────────────────────────────────────────────────────────────
#  DayContext — clasificación completa de una fecha
# ─────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DayContext:
    """Clasificación completa de un día para el cálculo de probabilidades.

    Atributos
    ---------
    weekday : int
        Día de semana en convención venezolana (0=Domingo … 6=Sábado).
    is_post_quincena : bool
        True si el día está dentro de la ventana de alta demanda post-pago.
    is_holiday : bool
        True si es feriado nacional.
    is_banking_holiday : bool
        True si es feriado bancario (no nacional). Afecta menos la demanda.

    Propiedades clave
    -----------------
    bucket : str
        Bucket de contexto principal para búsqueda de probabilidades.
        Prioridad: holiday > banking_holiday > post_quincena > normal
    fallback_bucket : str | None
        Bucket al que recurrir si el primario tiene pocos datos históricos.
    """

    weekday: int
    is_post_quincena: bool
    is_holiday: bool
    is_banking_holiday: bool

    @property
    def bucket(self) -> str:
        """Bucket de contexto principal (orden de prioridad)."""
        if self.is_holiday:
            return "holiday"
        if self.is_banking_holiday:
            return "banking_holiday"
        if self.is_post_quincena:
            return "post_quincena"
        return "normal"

    @property
    def fallback_bucket(self) -> str | None:
        """Siguiente bucket más general si el primario tiene datos insuficientes."""
        b = self.bucket
        if b == "holiday":
            return "post_quincena" if self.is_post_quincena else "normal"
        if b == "banking_holiday":
            return "post_quincena" if self.is_post_quincena else "normal"
        if b == "post_quincena":
            return "normal"
        return None  # "normal" no tiene fallback

    def as_dict(self) -> dict[str, str | int | bool]:
        """Serialización para incluir en la fila de salida."""
        return {
            "is_post_quincena": str(self.is_post_quincena).lower(),
            "is_holiday": str(self.is_holiday).lower(),
            "is_banking_holiday": str(self.is_banking_holiday).lower(),
            "context_bucket": self.bucket,
        }


def classify_date(d: dt.date) -> DayContext:
    """Devuelve el contexto completo de una fecha.

    Ejemplo
    -------
    >>> classify_date(dt.date(2026, 2, 17))
    DayContext(weekday=2, is_post_quincena=False, is_holiday=True, is_banking_holiday=False)
    >>> classify_date(dt.date(2026, 2, 17)).bucket
    'holiday'
    """
    return DayContext(
        weekday=(d.weekday() + 1) % 7,          # Python lunes=0 → venezolano domingo=0
        is_post_quincena=is_post_quincena(d),
        is_holiday=is_national_holiday(d),
        is_banking_holiday=is_banking_holiday(d),
    )
