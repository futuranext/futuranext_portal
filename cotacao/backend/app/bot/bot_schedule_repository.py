"""Horário de atuação do bot (antes coleção bot_work_schedule, agora cotacao.settings)."""
from datetime import datetime, time
from zoneinfo import ZoneInfo

from app.store import current

from .defaults import DEFAULT_SCHEDULE  # noqa: F401 - reexportado para compatibilidade


def seed_bot_schedule_if_needed():
    current().setting("bot_schedule")
    return True


def get_bot_schedule():
    return {"_id": "active", **current().setting("bot_schedule")}


def save_bot_schedule(data: dict, user_email: str = None):
    current().save_setting("bot_schedule", {
        "enabled": bool(data.get("enabled", True)),
        "timezone": data.get("timezone", "America/Sao_Paulo"),
        "sendAutoMessageWhenInactive": bool(data.get("sendAutoMessageWhenInactive", False)),
        "inactiveMessage": data.get("inactiveMessage", ""),
        "slots": data.get("slots", []),
    }, user_email=user_email)
    return True


def parse_hhmm(value: str) -> time:
    hour, minute = value.split(":")
    return time(int(hour), int(minute))


def is_slot_active_now(slot: dict, now_local: datetime) -> bool:
    if not slot.get("active", True):
        return False

    start = parse_hhmm(slot["start"])
    end = parse_hhmm(slot["end"])

    today = now_local.weekday()
    previous_day = (today - 1) % 7
    current_time = now_local.time()

    days = slot.get("days", [])

    # Caso normal: 12:00 até 14:00
    if start < end:
        return today in days and start <= current_time < end

    # Caso cruza meia-noite: 18:00 até 09:00
    if start > end:
        active_today_after_start = today in days and current_time >= start
        active_previous_day_before_end = previous_day in days and current_time < end

        return active_today_after_start or active_previous_day_before_end

    # start == end: considera desativado para evitar 24h acidental
    return False


def is_bot_active_now() -> tuple[bool, dict]:
    schedule = get_bot_schedule()

    if not schedule.get("enabled", True):
        return False, {
            "reason": "schedule_disabled",
            "schedule": schedule
        }

    timezone_name = schedule.get("timezone", "America/Sao_Paulo")
    now_local = datetime.now(ZoneInfo(timezone_name))

    for slot in schedule.get("slots", []):
        if is_slot_active_now(slot, now_local):
            return True, {
                "reason": "inside_bot_working_hours",
                "slot": slot,
                "now": now_local.isoformat(),
                "schedule": schedule
            }

    return False, {
        "reason": "outside_bot_working_hours",
        "now": now_local.isoformat(),
        "schedule": schedule
    }