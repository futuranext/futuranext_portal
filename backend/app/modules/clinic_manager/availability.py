"""Horários livres da clínica: expediente do profissional menos agenda, salas e equipamento.

Funções puras (sem banco), usadas pela agenda manual e, nas próximas fases, pelo atendente.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID

from .models import CLINIC_TZ

Interval = tuple[datetime, datetime]


@dataclass(frozen=True)
class Opening:
    starts_at: datetime
    professional_id: UUID
    room_id: UUID | None


def shifts(day: date, hours: Iterable[tuple[time, time]]) -> list[Interval]:
    """Expedientes do dia (horário civil de Brasília) em UTC."""
    return [
        (datetime.combine(day, opens, CLINIC_TZ).astimezone(UTC), datetime.combine(day, closes, CLINIC_TZ).astimezone(UTC))
        for opens, closes in hours
    ]


def free(start: datetime, end: datetime, busy: Iterable[Interval]) -> bool:
    return all(end <= other_start or start >= other_end for other_start, other_end in busy)


def inside(start: datetime, end: datetime, windows: Iterable[Interval]) -> bool:
    return any(open_at <= start and end <= close_at for open_at, close_at in windows)


def first_free_room(start: datetime, end: datetime, rooms: Sequence[UUID],
                    room_busy: Mapping[UUID, Sequence[Interval]]) -> UUID | None:
    return next((room for room in rooms if free(start, end, room_busy.get(room, ()))), None)


def openings(
    day: date,
    duration: timedelta,
    step_minutes: int,
    hours: Mapping[UUID, Sequence[tuple[time, time]]],
    busy: Mapping[UUID, Sequence[Interval]],
    *,
    rooms: Sequence[UUID] | None = None,
    room_busy: Mapping[UUID, Sequence[Interval]] | None = None,
    equipment_busy: Sequence[Interval] | None = None,
    earliest: datetime | None = None,
    latest: datetime | None = None,
    limit: int = 200,
) -> list[Opening]:
    """Inícios possíveis no dia, por profissional, em passos de `step_minutes`.

    `rooms` = None: o procedimento não usa sala. Lista vazia: precisa de sala, mas não há nenhuma.
    """
    found: list[Opening] = []
    step = timedelta(minutes=step_minutes)
    for professional, windows in hours.items():
        for open_at, close_at in sorted(shifts(day, windows)):
            # Alinha o primeiro início ao passo, contado da meia-noite local.
            local_open = open_at.astimezone(CLINIC_TZ)
            midnight = local_open.replace(hour=0, minute=0)
            offset = (local_open - midnight) % step
            start = open_at if not offset else open_at + (step - offset)
            while start + duration <= close_at:
                end = start + duration
                if (earliest is None or start >= earliest) and (latest is None or start <= latest) \
                        and free(start, end, busy.get(professional, ())) \
                        and (equipment_busy is None or free(start, end, equipment_busy)):
                    room = None
                    if rooms is not None:
                        room = first_free_room(start, end, rooms, room_busy or {})
                    if rooms is None or room is not None:
                        found.append(Opening(start, professional, room))
                start += step
    found.sort(key=lambda item: (item.starts_at, str(item.professional_id)))
    return found[:limit]
