"""Write-only PIN mode helpers.

In write-only mode keymaster writes a PIN to the lock at the moment it is
entered and never keeps a copy: not in storage, not in entity state, not in
memory beyond the write itself. Features that depend on re-writing a stored
PIN (schedules, re-enabling a slot, self-healing) degrade to clearing the
code and flagging the slot as needing a new PIN.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, MutableMapping
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util import slugify

from .const import (
    CONF_ADVANCED_DATE_RANGE,
    CONF_ADVANCED_DAY_OF_WEEK,
    CONF_SLOTS,
    CONF_START,
    CONF_WRITE_ONLY_PINS,
    DEFAULT_WRITE_ONLY_PINS,
    DOMAIN,
)

_LOGGER: logging.Logger = logging.getLogger(__name__)

MIN_PIN_LENGTH = 4


def is_write_only_data(data: Mapping[str, Any]) -> bool:
    """Return whether config entry data has write-only PIN mode on."""
    return bool(data.get(CONF_WRITE_ONLY_PINS, DEFAULT_WRITE_ONLY_PINS))


def is_write_only_entry(config_entry: ConfigEntry | None) -> bool:
    """Return whether a keymaster config entry has write-only PIN mode on."""
    return config_entry is not None and is_write_only_data(config_entry.data)


def apply_write_only_overrides[T: MutableMapping[str, Any]](data: T) -> T:
    """Force settings that write-only PIN mode cannot support off.

    Schedules need keymaster to re-write a PIN when a window opens, which it
    cannot do without keeping the PIN, so their entities are not created.
    """
    data.setdefault(CONF_WRITE_ONLY_PINS, DEFAULT_WRITE_ONLY_PINS)
    if is_write_only_data(data):
        data[CONF_ADVANCED_DATE_RANGE] = False
        data[CONF_ADVANCED_DAY_OF_WEEK] = False
    return data


def is_valid_pin(pin: object) -> bool:
    """Return whether a PIN is a string of at least four digits."""
    return isinstance(pin, str) and pin.isdigit() and len(pin) >= MIN_PIN_LENGTH


def _unsupported_slot_properties(code_slot_num: int) -> Iterator[str]:
    """Yield the entity properties write-only mode does not create for a slot."""
    # The PIN text entity would hold the PIN as its state.
    yield f"text.code_slots:{code_slot_num}.pin"
    yield f"switch.code_slots:{code_slot_num}.accesslimit_date_range_enabled"
    yield f"datetime.code_slots:{code_slot_num}.accesslimit_date_range_start"
    yield f"datetime.code_slots:{code_slot_num}.accesslimit_date_range_end"
    yield f"switch.code_slots:{code_slot_num}.accesslimit_day_of_week_enabled"
    for dow in range(7):
        prefix = f"code_slots:{code_slot_num}.accesslimit_day_of_week:{dow}"
        yield f"switch.{prefix}.dow_enabled"
        yield f"switch.{prefix}.include_exclude"
        yield f"switch.{prefix}.limit_by_time"
        yield f"time.{prefix}.time_start"
        yield f"time.{prefix}.time_end"


@callback
def async_remove_unsupported_entities(hass: HomeAssistant, config_entry: ConfigEntry) -> int:
    """Remove PIN and schedule entities left over from before write-only mode.

    Returns the number of entities removed.
    """
    if not is_write_only_entry(config_entry):
        return 0
    entity_registry = er.async_get(hass)
    removed = 0
    start: int = config_entry.data[CONF_START]
    for code_slot_num in range(start, start + config_entry.data[CONF_SLOTS]):
        for prop in _unsupported_slot_properties(code_slot_num):
            entity_id = entity_registry.async_get_entity_id(
                domain=prop.split(".", maxsplit=1)[0],
                platform=DOMAIN,
                unique_id=f"{config_entry.entry_id}_{slugify(prop)}",
            )
            if entity_id:
                entity_registry.async_remove(entity_id)
                removed += 1
    if removed:
        _LOGGER.debug(
            "[write_only] %s: Removed %s PIN and schedule entities",
            config_entry.title,
            removed,
        )
    return removed
