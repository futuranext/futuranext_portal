"""Cálculo de horários livres a partir do expediente e dos horários ocupados (sem banco)."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from ..agenda_models import AGENDA_TZ

STEP = timedelta(minutes=15)


@dataclass(frozen=True)
class Window:
    professional_id: str
    weekday: int
    opens_at: time
    closes_at: time


@dataclass(frozen=True)
class Busy:
    professional_id: str
    starts_at: datetime
    ends_at: datetime


def local(day: date, moment: time) -> datetime | None:
    """Horário local de São Paulo em UTC; None para horários inexistentes."""
    value = datetime.combine(day, moment).replace(tzinfo=AGENDA_TZ)
    converted = value.astimezone(UTC)
    if converted.astimezone(AGENDA_TZ).replace(tzinfo=None) != value.replace(tzinfo=None):
        return None
    return converted


def free_starts(
    day: date,
    duration: timedelta,
    windows: Iterable[Window],
    busy: Iterable[Busy],
    *,
    earliest: datetime,
    latest: datetime,
    after: time | None = None,
    before: time | None = None,
) -> dict[str, list[datetime]]:
    """Inícios possíveis por profissional, de 15 em 15 minutos, com o atendimento inteiro livre.

    `earliest`/`latest`: antecedência mínima e horizonte de reserva (UTC).
    `after`/`before`: preferência do cliente (início a partir de / até), em horário local.
    """
    taken: dict[str, list[tuple[datetime, datetime]]] = {}
    for item in busy:
        taken.setdefault(item.professional_id, []).append((item.starts_at, item.ends_at))
    result: dict[str, list[datetime]] = {}
    for window in windows:
        if window.weekday != day.weekday():
            continue
        opens, closes = local(day, window.opens_at), local(day, window.closes_at)
        if opens is None or closes is None:
            continue
        start = opens
        while start + duration <= closes:
            finish = start + duration
            moment = start.astimezone(AGENDA_TZ).time()
            if (
                earliest <= start <= latest
                and (after is None or moment >= after)
                and (before is None or moment <= before)
                and not any(begin < finish and start < end
                            for begin, end in taken.get(window.professional_id, ()))
            ):
                result.setdefault(window.professional_id, []).append(start)
            start += STEP
    return {key: sorted(set(values)) for key, values in result.items()}


def spread(starts: list[datetime], limit: int) -> list[datetime]:
    """Escolhe até `limit` opções distribuídas ao longo do dia (não só as primeiras)."""
    if len(starts) <= limit:
        return starts
    if limit == 1:
        return starts[:1]
    gap = (len(starts) - 1) / (limit - 1)
    return [starts[round(index * gap)] for index in range(limit)]
