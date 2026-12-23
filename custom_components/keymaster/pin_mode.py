"""PIN mode helpers.

In hidden mode keymaster keeps each PIN in its storage but exposes none: no
PIN entity, so no PIN in entity state, history or anything that exports
states. PINs are entered over the websocket, never through a service call.

In write-only mode keymaster also keeps no copy: it writes a PIN to the lock
at the moment it is entered. Features that depend on re-writing a stored PIN
(schedules, re-enabling a slot, self-healing) degrade to clearing the code
and flagging the slot as needing a new PIN.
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
    CONF_PIN_MODE,
    CONF_SLOTS,
    CONF_START,
    CONF_WRITE_ONLY_PINS,
    DEFAULT_PIN_MODE,
    DOMAIN,
    PinMode,
)

_LOGGER: logging.Logger = logging.getLogger(__name__)

MIN_PIN_LENGTH = 4


def pin_mode_of(data: Mapping[str, Any]) -> PinMode:
    """Return the PIN mode of config entry data.

    Entries from before PIN modes only have the write-only switch.
    """
    if CONF_PIN_MODE in data:
        try:
            return PinMode(data[CONF_PIN_MODE])
        except ValueError:
            return DEFAULT_PIN_MODE
    if CONF_WRITE_ONLY_PINS in data:
        return PinMode.WRITE_ONLY if data[CONF_WRITE_ONLY_PINS] else PinMode.ENTITY
    return DEFAULT_PIN_MODE


def entry_pin_mode(config_entry: ConfigEntry | None) -> PinMode:
    """Return the PIN mode of a keymaster config entry."""
    return PinMode.ENTITY if config_entry is None else pin_mode_of(config_entry.data)


def is_write_only_data(data: Mapping[str, Any]) -> bool:
    """Return whether config entry data has write-only PIN mode."""
    return pin_mode_of(data) == PinMode.WRITE_ONLY


def is_write_only_entry(config_entry: ConfigEntry | None) -> bool:
    """Return whether a keymaster config entry has write-only PIN mode."""
    return entry_pin_mode(config_entry) == PinMode.WRITE_ONLY


def is_hidden_entry(config_entry: ConfigEntry | None) -> bool:
    """Return whether a keymaster config entry exposes no PIN (hidden or write-only)."""
    return entry_pin_mode(config_entry) != PinMode.ENTITY


def apply_pin_mode_overrides[T: MutableMapping[str, Any]](data: T) -> T:
    """Settle the PIN mode and force off settings write-only mode cannot support.

    Schedules need keymaster to re-write a PIN when a window opens, which it
    cannot do without keeping the PIN, so their entities are not created.
    """
    mode = pin_mode_of(data)
    data[CONF_PIN_MODE] = str(mode)
    data.pop(CONF_WRITE_ONLY_PINS, None)
    if mode == PinMode.WRITE_ONLY:
        data[CONF_ADVANCED_DATE_RANGE] = False
        data[CONF_ADVANCED_DAY_OF_WEEK] = False
    return data


def is_valid_pin(pin: object) -> bool:
    """Return whether a PIN is a string of at least four digits."""
    return isinstance(pin, str) and pin.isdigit() and len(pin) >= MIN_PIN_LENGTH


def _unsupported_slot_properties(code_slot_num: int, mode: PinMode) -> Iterator[str]:
    """Yield the entity properties a hidden or write-only lock does not create for a slot."""
    # The PIN text entity would hold the PIN as its state.
    yield f"text.code_slots:{code_slot_num}.pin"
    if mode != PinMode.WRITE_ONLY:
        return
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
    """Remove entities the entry's PIN mode does not create.

    Hidden mode drops the PIN entities; write-only mode also drops the
    schedule entities. Returns the number of entities removed.
    """
    mode = entry_pin_mode(config_entry)
    if mode == PinMode.ENTITY:
        return 0
    entity_registry = er.async_get(hass)
    removed = 0
    start: int = config_entry.data[CONF_START]
    for code_slot_num in range(start, start + config_entry.data[CONF_SLOTS]):
        for prop in _unsupported_slot_properties(code_slot_num, mode):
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
            "[pin_mode] %s: Removed %s entities unsupported in %s PIN mode",
            config_entry.title,
            removed,
            mode,
        )
    return removed
