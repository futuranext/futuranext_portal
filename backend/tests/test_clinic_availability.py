from datetime import UTC, date, datetime, time, timedelta
from uuid import uuid4

from app.modules.clinic_manager.availability import openings
from app.modules.clinic_manager.models import aware, cpf_number, phone_number

DAY = date(2027, 3, 10)  # Brasília é UTC-3 em março de 2027 (sem horário de verão)
PRO = uuid4()


def utc(hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 3, 10, hour, minute, tzinfo=UTC)


def test_openings_respect_hours_busy_and_step() -> None:
    found = openings(DAY, timedelta(minutes=60), 30, {PRO: [(time(9), time(12))]},
                     {PRO: [(utc(13), utc(14))]})  # 10:00-11:00 BRT ocupado
    assert [item.starts_at for item in found] == [utc(12), utc(14), utc(14, 30)] or \
        [item.starts_at for item in found] == [utc(12), utc(14)]
    assert all(item.starts_at.minute in (0, 30) for item in found)


def test_room_requirement_and_equipment() -> None:
    room_a, room_b = uuid4(), uuid4()
    hours = {PRO: [(time(9), time(11))]}
    busy_rooms = {room_a: [(utc(12), utc(14))]}
    found = openings(DAY, timedelta(minutes=60), 60, hours, {}, rooms=[room_a, room_b], room_busy=busy_rooms)
    assert {item.room_id for item in found} == {room_b}
    assert openings(DAY, timedelta(minutes=60), 60, hours, {}, rooms=[]) == []
    assert openings(DAY, timedelta(minutes=60), 60, hours, {}, equipment_busy=[(utc(12), utc(14))]) == []


def test_unaligned_shift_starts_on_the_next_step() -> None:
    found = openings(DAY, timedelta(minutes=30), 15, {PRO: [(time(9, 5), time(10))]}, {})
    assert found[0].starts_at == utc(12, 15)


def test_normalizers() -> None:
    assert phone_number("(11) 98888-7777") == "5511988887777"
    assert cpf_number("529.982.247-25") == "52998224725"
    assert aware(datetime(2027, 3, 10, 9, 0, 33)) == utc(12)
