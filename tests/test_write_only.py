"""Tests for write-only PIN mode."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Iterable
from datetime import timedelta
import inspect
import json
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.keymaster import websocket
from custom_components.keymaster.const import (
    CONF_ADVANCED_DATE_RANGE,
    CONF_ADVANCED_DAY_OF_WEEK,
    CONF_HIDE_PINS,
    CONF_LOCK_ENTITY_ID,
    CONF_LOCK_NAME,
    CONF_SKIP_PIN_READS,
    CONF_SLOTS,
    CONF_START,
    CONF_WRITE_ONLY_PINS,
    COORDINATOR,
    DOMAIN,
    PIN_SET_GRACE_SECONDS,
    Synced,
)
from custom_components.keymaster.coordinator import KeymasterCoordinator, _log_pin
from custom_components.keymaster.exceptions import WritePinError
from custom_components.keymaster.lock import (
    KeymasterCodeSlot,
    KeymasterCodeSlotDayOfWeek,
    KeymasterLock,
    slot_is_write_only,
)
from custom_components.keymaster.lovelace import generate_section_config
from custom_components.keymaster.providers import BaseLockProvider, CodeSlot
from custom_components.keymaster.text import async_setup_entry as text_async_setup_entry
from custom_components.keymaster.write_only import (
    apply_write_only_overrides,
    async_remove_unsupported_entities,
    is_valid_pin,
    is_write_only_data,
    is_write_only_entry,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.entity import Entity
from homeassistant.util import slugify
from homeassistant.util.dt import utcnow

PIN = "48151623"
ENTRY_ID = "wo_entry"


class MaskingLockProvider(BaseLockProvider):
    """A lock that keeps its codes but, like a Schlage BE469, only reports them masked."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Start with no codes."""
        super().__init__(*args, **kwargs)
        self.codes: dict[int, str] = {}
        self.set_calls: list[int] = []
        self.clear_calls: list[int] = []
        self.accept_writes = True
        self.slots: tuple[int, ...] = (1, 2)

    @property
    def domain(self) -> str:
        """Return the provider domain."""
        return "masking"

    async def async_connect(self) -> bool:
        """Connect successfully."""
        self._connected = True
        return True

    async def async_is_connected(self) -> bool:
        """Return whether connected."""
        return self._connected

    async def async_get_usercodes(self) -> list[CodeSlot]:
        """Report occupancy with masked codes."""
        return [
            CodeSlot(
                slot_num=num,
                code="*" * 10 if num in self.codes else "0" * 10,
                in_use=num in self.codes,
            )
            for num in self.slots
        ]

    async def async_set_usercode(self, slot_num: int, code: str, name: str | None = None) -> bool:
        """Store the code on the lock."""
        self.set_calls.append(slot_num)
        if not self.accept_writes:
            return False
        self.codes[slot_num] = code
        return True

    async def async_clear_usercode(self, slot_num: int) -> bool:
        """Remove the code from the lock."""
        self.clear_calls.append(slot_num)
        if not self.accept_writes:
            return False
        self.codes.pop(slot_num, None)
        return True


def _entry(
    hass: HomeAssistant, entry_id: str = ENTRY_ID, extra: dict[str, Any] | None = None
) -> MockConfigEntry:
    """Add a write-only keymaster config entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        entry_id=entry_id,
        title=entry_id,
        data={
            CONF_LOCK_NAME: entry_id,
            CONF_LOCK_ENTITY_ID: f"lock.{entry_id}",
            CONF_START: 1,
            CONF_SLOTS: 2,
            CONF_ADVANCED_DATE_RANGE: False,
            CONF_ADVANCED_DAY_OF_WEEK: False,
            CONF_WRITE_ONLY_PINS: True,
            **(extra or {}),
        },
    )
    entry.add_to_hass(hass)
    return entry


def _provider(hass: HomeAssistant, entry: MockConfigEntry) -> MaskingLockProvider:
    """Build a masking provider for an entry."""
    return MaskingLockProvider(
        hass=hass,
        lock_entity_id=entry.data[CONF_LOCK_ENTITY_ID],
        keymaster_config_entry=entry,
        device_registry=dr.async_get(hass),
        entity_registry=er.async_get(hass),
    )


def _lock(
    entry_id: str = ENTRY_ID,
    *,
    write_only: bool = True,
    provider: MaskingLockProvider | None = None,
    parent: KeymasterLock | None = None,
) -> KeymasterLock:
    """Build a connected lock with two slots."""
    lock = KeymasterLock(
        lock_name=entry_id,
        lock_entity_id=f"lock.{entry_id}",
        keymaster_config_entry_id=entry_id,
        number_of_code_slots=2,
        starting_code_slot=1,
        code_slots={1: KeymasterCodeSlot(number=1), 2: KeymasterCodeSlot(number=2)},
        write_only_pins=write_only,
    )
    lock.provider = provider
    lock.connected = True
    if parent is not None:
        lock.parent_name = parent.lock_name
        lock.parent_config_entry_id = parent.keymaster_config_entry_id
        parent.child_config_entry_ids.append(entry_id)
    return lock


def _fake(lock: KeymasterLock) -> MaskingLockProvider:
    """Return a lock's masking provider."""
    assert isinstance(lock.provider, MaskingLockProvider)
    return lock.provider


def _state(slot: KeymasterCodeSlot) -> tuple[str | None, bool]:
    """Return a slot's kept PIN and whether a PIN was written."""
    return slot.pin, slot.pin_written


def _slot(lock: KeymasterLock, num: int = 1) -> KeymasterCodeSlot:
    """Return a slot of a lock."""
    assert lock.code_slots is not None
    return lock.code_slots[num]


def _coordinator(hass: HomeAssistant, *locks: KeymasterLock) -> KeymasterCoordinator:
    """Return a coordinator holding *locks* that never touches storage."""
    coordinator = KeymasterCoordinator(hass)
    coordinator._initial_setup_done_event.set()
    coordinator._async_save_data = AsyncMock()
    coordinator._schedule_quick_refresh_if_needed = AsyncMock()
    coordinator._update_door_and_lock_state = AsyncMock()
    coordinator.async_request_debounced_refresh = AsyncMock()

    async def stay_connected(kmlock: KeymasterLock) -> bool:
        return True

    coordinator._connect_and_update_lock = stay_connected
    coordinator.kmlocks = {lock.keymaster_config_entry_id: lock for lock in locks}
    hass.data.setdefault(DOMAIN, {})[COORDINATOR] = coordinator
    return coordinator


@pytest.fixture(autouse=True)
def _drop_coordinator(hass: HomeAssistant):
    """Remove the test coordinator so the shared teardown does not shut it down."""
    yield
    hass.data.get(DOMAIN, {}).pop(COORDINATOR, None)


# --------------------------------------------------------------------------
# write_only helpers
# --------------------------------------------------------------------------


def test_write_only_defaults_on() -> None:
    """Test write-only mode is on unless an entry turns it off."""
    assert is_write_only_data({}) is True
    assert is_write_only_data({CONF_WRITE_ONLY_PINS: False}) is False
    assert is_write_only_entry(None) is False


def test_apply_write_only_overrides_turns_schedules_off() -> None:
    """Test write-only mode forces the schedule features off."""
    data: dict[str, Any] = {CONF_ADVANCED_DATE_RANGE: True, CONF_ADVANCED_DAY_OF_WEEK: True}
    assert apply_write_only_overrides(data) is data
    assert data == {
        CONF_ADVANCED_DATE_RANGE: False,
        CONF_ADVANCED_DAY_OF_WEEK: False,
        CONF_WRITE_ONLY_PINS: True,
    }

    stored = {
        CONF_ADVANCED_DATE_RANGE: True,
        CONF_ADVANCED_DAY_OF_WEEK: True,
        CONF_WRITE_ONLY_PINS: False,
    }
    assert apply_write_only_overrides(dict(stored)) == stored


@pytest.mark.parametrize(
    ("pin", "valid"),
    [("1234", True), (PIN, True), ("123", False), ("12a4", False), ("", False), (1234, False)],
)
def test_is_valid_pin(pin: object, valid: bool) -> None:
    """Test PIN validation."""
    assert is_valid_pin(pin) is valid


async def test_remove_unsupported_entities(hass: HomeAssistant) -> None:
    """Test leftover PIN and schedule entities are removed for write-only entries."""
    entry = _entry(hass)
    registry = er.async_get(hass)
    props = [
        "text.code_slots:1.pin",
        "text.code_slots:1.name",
        "datetime.code_slots:2.accesslimit_date_range_start",
        "time.code_slots:2.accesslimit_day_of_week:3.time_end",
    ]
    for prop in props:
        registry.async_get_or_create(
            prop.split(".", maxsplit=1)[0],
            DOMAIN,
            f"{entry.entry_id}_{slugify(prop)}",
            config_entry=entry,
        )

    assert async_remove_unsupported_entities(hass, entry) == 3
    remaining = {e.unique_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
    assert remaining == {f"{entry.entry_id}_{slugify('text.code_slots:1.name')}"}
    assert async_remove_unsupported_entities(hass, entry) == 0


async def test_remove_unsupported_entities_keeps_stored_pin_mode(hass: HomeAssistant) -> None:
    """Test entries with write-only mode off keep their PIN entities."""
    entry = _entry(hass, extra={CONF_WRITE_ONLY_PINS: False})
    registry = er.async_get(hass)
    unique_id = f"{entry.entry_id}_{slugify('text.code_slots:1.pin')}"
    registry.async_get_or_create("text", DOMAIN, unique_id, config_entry=entry)

    assert async_remove_unsupported_entities(hass, entry) == 0
    assert registry.async_get_entity_id("text", DOMAIN, unique_id)


# --------------------------------------------------------------------------
# Lock model
# --------------------------------------------------------------------------


def test_scrub_drops_pins_and_schedules() -> None:
    """Test scrubbing keeps only whether a PIN was written."""
    lock = _lock()
    enabled, disabled = _slot(lock, 1), _slot(lock, 2)
    enabled.pin = "1234"
    enabled.accesslimit_day_of_week_enabled = True
    disabled.pin = "5678"
    disabled.enabled = False
    disabled.accesslimit_date_range_enabled = True

    assert lock.scrub_pins_if_write_only() is True
    assert _state(enabled) == (None, True)
    assert _state(disabled) == (None, False)
    assert not enabled.accesslimit_day_of_week_enabled
    assert not disabled.accesslimit_date_range_enabled
    assert lock.scrub_pins_if_write_only() is False


def test_scrub_ignores_stored_pin_mode() -> None:
    """Test locks with write-only mode off keep their PINs."""
    lock = _lock(write_only=False)
    _slot(lock).pin = "1234"
    assert lock.scrub_pins_if_write_only() is False
    assert _slot(lock).pin == "1234"
    no_slots = KeymasterLock(
        lock_name="x", lock_entity_id="lock.x", keymaster_config_entry_id="x", write_only_pins=True
    )
    assert no_slots.scrub_pins_if_write_only() is False


def test_reload_scrubs_inherited_pins() -> None:
    """Test a reloaded write-only lock does not inherit PINs."""
    old = _lock(write_only=False)
    _slot(old).pin = "1234"
    _slot(old, 2).pin_written = True
    new = _lock()
    new.inherit_state_from(old)
    assert (_slot(new).pin, _slot(new).pin_written) == (None, True)
    assert _slot(new, 2).pin_written is True


def test_slot_without_lock_is_not_write_only() -> None:
    """Test a detached slot is not treated as write-only."""
    assert slot_is_write_only(KeymasterCodeSlot(number=1)) is False
    assert slot_is_write_only(_slot(_lock())) is True


async def test_write_only_slot_activity_ignores_pin_and_schedules() -> None:
    """Test a write-only slot is active without a PIN and despite schedules."""
    lock = _lock()
    slot = _slot(lock)
    slot.accesslimit_date_range_enabled = True
    slot.accesslimit_date_range_start = utcnow() + timedelta(days=1)
    slot.accesslimit_date_range_end = utcnow() + timedelta(days=2)
    assert await KeymasterCoordinator._is_slot_active(slot) is True

    slot.accesslimit_count_enabled = True
    slot.accesslimit_count = 0
    assert await KeymasterCoordinator._is_slot_active(slot) is False

    slot.accesslimit_count_enabled = False
    slot.enabled = False
    assert await KeymasterCoordinator._is_slot_active(slot) is False

    stored = _slot(_lock(write_only=False))
    assert await KeymasterCoordinator._is_slot_active(stored) is False


def test_log_pin_always_redacts_write_only() -> None:
    """Test write-only locks never log a PIN, whatever the redaction option says."""
    lock = _lock()
    lock.redact_pin_codes = False
    assert _log_pin(lock, PIN) == "[REDACTED]"
    stored = _lock(write_only=False)
    stored.redact_pin_codes = False
    assert _log_pin(stored, PIN) == PIN
    assert _log_pin(lock, None) is None


# --------------------------------------------------------------------------
# Writing and clearing
# --------------------------------------------------------------------------


async def test_write_pin_keeps_no_copy(hass: HomeAssistant) -> None:
    """Test writing a PIN puts it on the lock and nowhere else."""
    entry = _entry(hass)
    provider = _provider(hass, entry)
    lock = _lock(provider=provider)
    coordinator = _coordinator(hass, lock)

    assert await coordinator.async_write_pin(ENTRY_ID, 1, PIN) == []

    assert provider.codes == {1: PIN}
    slot = _slot(lock)
    assert (slot.pin, slot.pin_written, slot.synced) == (None, True, Synced.SYNCED)
    assert PIN not in repr(lock)
    cast(AsyncMock, coordinator.async_request_debounced_refresh).assert_awaited_once_with(ENTRY_ID)


async def test_saved_data_never_holds_a_pin(hass: HomeAssistant) -> None:
    """Test storage gets no PIN for a write-only lock, even one left in memory."""
    lock = _lock()
    _slot(lock).pin = PIN
    _slot(lock).pin_written = True
    coordinator = KeymasterCoordinator(hass)
    coordinator.kmlocks = {ENTRY_ID: lock}
    coordinator._store = MagicMock(async_save=AsyncMock())

    await coordinator._async_save_data_locked()

    saved = coordinator._store.async_save.await_args.args[0]
    dumped = json.dumps(saved)
    encoded = base64.b64encode((ENTRY_ID + PIN).encode()).decode()
    assert PIN not in dumped
    assert encoded not in dumped
    assert saved[ENTRY_ID]["code_slots"][1]["pin"] is None
    assert saved[ENTRY_ID]["code_slots"][1]["pin_written"] is True


def _use_up(slot: KeymasterCodeSlot) -> None:
    """Exhaust a slot's use count."""
    slot.accesslimit_count_enabled = True
    slot.accesslimit_count = 0


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda c, lock: c.kmlocks.clear(), "not found"),
        (lambda c, lock: setattr(lock, "write_only_pins", False), "not in write-only"),
        (lambda c, lock: lock.code_slots.pop(1), "no code slot 1"),
        (lambda c, lock: setattr(lock, "parent_name", "parent"), "follows parent lock"),
        (lambda c, lock: setattr(_slot(lock), "enabled", False), "Enable code slot 1"),
        (lambda c, lock: _use_up(_slot(lock)), "no uses remaining"),
        (lambda c, lock: setattr(lock, "connected", False), "not connected"),
        (lambda c, lock: setattr(lock.provider, "accept_writes", False), "did not accept"),
    ],
)
async def test_write_pin_errors_never_echo_the_pin(
    hass: HomeAssistant, change: Any, message: str
) -> None:
    """Test each refusal explains itself without the PIN."""
    entry = _entry(hass)
    lock = _lock(provider=_provider(hass, entry))
    coordinator = _coordinator(hass, lock)
    change(coordinator, lock)

    with pytest.raises(WritePinError, match=message) as err:
        await coordinator.async_write_pin(ENTRY_ID, 1, PIN)
    assert PIN not in str(err.value)


async def test_write_pin_rejects_invalid_pin(hass: HomeAssistant) -> None:
    """Test a malformed PIN is refused without being echoed."""
    entry = _entry(hass)
    coordinator = _coordinator(hass, _lock(provider=_provider(hass, entry)))
    with pytest.raises(WritePinError, match="at least 4 digits") as err:
        await coordinator.async_write_pin(ENTRY_ID, 1, "12x")
    assert "12x" not in str(err.value)


async def test_write_pin_fans_out_to_children(hass: HomeAssistant) -> None:
    """Test a write reaches write-only children that follow the parent slot."""
    parent_entry = _entry(hass, "parent")
    parent = _lock("parent", provider=_provider(hass, parent_entry))

    def child(name: str, *, write_only: bool = True) -> KeymasterLock:
        provider = _provider(hass, _entry(hass, name))
        return _lock(name, write_only=write_only, provider=provider, parent=parent)

    following = child("following")
    overriding = child("overriding")
    _slot(overriding).override_parent = True
    stored = child("stored", write_only=False)
    offline = child("offline")
    offline.connected = False
    parent.child_config_entry_ids.append("missing")
    coordinator = _coordinator(hass, parent, following, overriding, stored, offline)

    failed = await coordinator.async_write_pin("parent", 1, PIN)

    assert failed == ["offline"]
    assert _fake(following).codes == {1: PIN}
    assert _fake(overriding).codes == {}
    assert _fake(stored).codes == {}
    assert (_slot(following).pin, _slot(following).pin_written) == (None, True)
    assert _slot(stored).pin is None


async def test_clear_pin(hass: HomeAssistant) -> None:
    """Test clearing a write-only slot clears the lock and its children."""
    parent = _lock("parent", provider=_provider(hass, _entry(hass, "parent")))
    child = _lock("child", provider=_provider(hass, _entry(hass, "child")), parent=parent)
    coordinator = _coordinator(hass, parent, child)
    await coordinator.async_write_pin("parent", 1, PIN)

    await coordinator.async_clear_write_only_pin("parent", 1)

    assert _fake(parent).codes == {}
    assert _fake(child).codes == {}
    for lock in (parent, child):
        assert (_slot(lock).pin, _slot(lock).pin_written) == (None, False)
        assert _slot(lock).synced == Synced.DISCONNECTED

    _fake(parent).accept_writes = False
    with pytest.raises(WritePinError, match="did not clear"):
        await coordinator.async_clear_write_only_pin("parent", 1)


async def test_set_pin_on_lock_does_not_store_for_write_only(hass: HomeAssistant) -> None:
    """Test the generic set path does not keep a PIN for a write-only lock."""
    lock = _lock(provider=_provider(hass, _entry(hass)))
    coordinator = _coordinator(hass, lock)
    assert await coordinator.set_pin_on_lock(ENTRY_ID, 1, PIN, set_in_kmlock=True)
    assert _slot(lock).pin is None

    assert await coordinator.clear_pin_from_lock(ENTRY_ID, 1, clear_from_kmlock=True)
    assert _slot(lock).pin is None


# --------------------------------------------------------------------------
# Reconciling with what the lock reports
# --------------------------------------------------------------------------


async def _refresh(coordinator: KeymasterCoordinator) -> None:
    """Run a full coordinator refresh."""
    await coordinator._async_refresh()
    await asyncio.sleep(0)


async def test_refresh_adopts_codes_without_reading_them(hass: HomeAssistant) -> None:
    """Test an occupied slot counts as written, and any reported code is dropped."""
    entry = _entry(hass)
    provider = _provider(hass, entry)
    provider.codes = {1: "9999"}

    async def readable_usercodes() -> list[CodeSlot]:
        return [CodeSlot(slot_num=1, code="9999", in_use=True, name="Guest")]

    provider.async_get_usercodes = readable_usercodes
    lock = _lock(provider=provider)
    coordinator = _coordinator(hass, lock)

    await _refresh(coordinator)

    slot = _slot(lock)
    assert (slot.pin, slot.pin_written, slot.synced) == (None, True, Synced.SYNCED)
    assert slot.name == "Guest"
    assert slot.lock_in_use is True
    assert slot.observed_occupied is True
    assert slot.pin_unreadable is False


async def test_refresh_flags_lost_code_once(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Test a code that vanished from the lock asks for a new PIN."""
    provider = _provider(hass, _entry(hass))
    lock = _lock(provider=provider)
    coordinator = _coordinator(hass, lock)
    await coordinator.async_write_pin(ENTRY_ID, 1, PIN)
    _slot(lock).last_code_set_at = utcnow() - timedelta(seconds=PIN_SET_GRACE_SECONDS + 1)
    provider.codes.clear()

    await _refresh(coordinator)
    await _refresh(coordinator)

    assert _slot(lock).synced == Synced.NEEDS_PIN
    assert _slot(lock).pin_written is True
    assert provider.set_calls == [1]
    assert caplog.text.count("Enter the PIN again") == 1


async def test_refresh_waits_for_a_fresh_write(hass: HomeAssistant) -> None:
    """Test a just-written code is not flagged before the lock reports it."""
    provider = _provider(hass, _entry(hass))
    lock = _lock(provider=provider)
    coordinator = _coordinator(hass, lock)
    await coordinator.async_write_pin(ENTRY_ID, 1, PIN)
    provider.codes.clear()

    await _refresh(coordinator)

    assert _slot(lock).synced == Synced.SYNCED


async def test_refresh_never_rewrites_or_imports(hass: HomeAssistant) -> None:
    """Test an enabled slot without a written code stays empty."""
    provider = _provider(hass, _entry(hass))
    lock = _lock(provider=provider)
    coordinator = _coordinator(hass, lock)

    await _refresh(coordinator)

    assert _slot(lock).synced == Synced.DISCONNECTED
    assert provider.set_calls == []
    assert provider.clear_calls == []


async def test_refresh_clears_disallowed_codes(hass: HomeAssistant) -> None:
    """Test a code on a disabled slot is cleared, once."""
    provider = _provider(hass, _entry(hass))
    provider.codes = {2: "1111"}
    lock = _lock(provider=provider)
    _slot(lock, 2).enabled = False
    coordinator = _coordinator(hass, lock)

    await _refresh(coordinator)
    assert provider.clear_calls == [2]
    assert _slot(lock, 2).synced == Synced.DISCONNECTED

    # A lock that is slow to drop the code is not cleared again during the grace period.
    provider.codes = {2: "1111"}
    await _refresh(coordinator)
    assert provider.clear_calls == [2]


async def test_refresh_retries_failed_clear_for_unreported_slot(hass: HomeAssistant) -> None:
    """Test an unreported slot only ever gets a retried clear."""
    provider = _provider(hass, _entry(hass))
    provider.slots = (1,)
    lock = _lock(provider=provider)
    _slot(lock, 2).enabled = False
    _slot(lock, 2).synced = Synced.OUT_OF_SYNC
    coordinator = _coordinator(hass, lock)

    await _refresh(coordinator)
    assert provider.clear_calls == [2]

    _slot(lock, 2).enabled = True
    _slot(lock, 2).synced = Synced.OUT_OF_SYNC
    await _refresh(coordinator)
    assert provider.clear_calls == [2]
    assert provider.set_calls == []


async def test_refresh_skips_slot_with_operation_in_flight(hass: HomeAssistant) -> None:
    """Test a slot mid-write is left alone."""
    provider = _provider(hass, _entry(hass))
    lock = _lock(provider=provider)
    _slot(lock).synced = Synced.ADDING
    _slot(lock).sync_op_started_at = utcnow()
    coordinator = _coordinator(hass, lock)

    await _refresh(coordinator)

    assert _slot(lock).synced == Synced.ADDING


async def test_skip_pin_reads_uses_written_flag(hass: HomeAssistant) -> None:
    """Test skipped reads trust that written codes are still on the lock."""
    provider = _provider(hass, _entry(hass, extra={CONF_SKIP_PIN_READS: True}))
    lock = _lock(provider=provider)
    _slot(lock).pin_written = True
    _slot(lock).synced = Synced.NEEDS_PIN
    coordinator = _coordinator(hass, lock)

    await _refresh(coordinator)

    assert _slot(lock).synced == Synced.SYNCED
    assert _slot(lock, 2).synced == Synced.DISCONNECTED


async def test_deactivating_slot_clears_but_activating_never_writes(hass: HomeAssistant) -> None:
    """Test activity changes can only clear a write-only slot."""
    provider = _provider(hass, _entry(hass))
    lock = _lock(provider=provider)
    coordinator = _coordinator(hass, lock)
    await coordinator.async_write_pin(ENTRY_ID, 1, PIN)
    slot = _slot(lock)

    slot.accesslimit_count_enabled = True
    slot.accesslimit_count = 0
    await coordinator._update_slot(lock, slot, 1)
    assert (slot.active, provider.codes, slot.pin_written) == (False, {}, False)

    slot.accesslimit_count = 3
    await coordinator._update_slot(lock, slot, 1)
    assert slot.active is True
    assert provider.set_calls == [1]

    _slot(lock, 2).enabled = False
    await coordinator._update_slot(lock, _slot(lock, 2), 2)
    assert provider.clear_calls == [1]


async def test_child_sync_only_clears(hass: HomeAssistant) -> None:
    """Test a write-only parent never pushes a PIN to its children."""
    parent = _lock("parent")
    child = _lock("child", provider=_provider(hass, _entry(hass, "child")), parent=parent)
    _fake(child).codes = {1: PIN}
    coordinator = _coordinator(hass, parent, child)

    _slot(parent).name = "Renamed"
    await coordinator._update_child_code_slots(parent, child)
    assert _fake(child).codes == {1: PIN}
    assert _fake(child).set_calls == []
    assert _slot(child).name == "Renamed"

    _slot(parent).enabled = False
    await coordinator._update_child_code_slots(parent, child)
    assert _fake(child).clear_calls == [1]

    _slot(child).synced = Synced.OUT_OF_SYNC
    await coordinator._update_child_code_slots(parent, child)
    assert _fake(child).clear_calls == [1, 1]

    _slot(child).synced = Synced.DISCONNECTED
    await coordinator._update_child_code_slots(parent, child)
    assert _fake(child).clear_calls == [1, 1]
    assert _fake(child).set_calls == []


async def test_stored_pins_are_scrubbed_on_load(hass: HomeAssistant) -> None:
    """Test loading storage erases write-only PINs and saves straight away."""
    _entry(hass)
    _entry(hass, "stored", extra={CONF_WRITE_ONLY_PINS: False})
    write_only = _lock(write_only=False)
    _slot(write_only).pin = PIN
    stored = _lock("stored", write_only=False)
    _slot(stored).pin = "1234"
    coordinator = _coordinator(hass, write_only, stored)

    await coordinator._async_scrub_write_only_pins()

    assert write_only.write_only_pins is True
    assert (_slot(write_only).pin, _slot(write_only).pin_written) == (None, True)
    assert _slot(stored).pin == "1234"
    save = cast(AsyncMock, coordinator._async_save_data)
    save.assert_awaited_once()

    save.reset_mock()
    await coordinator._async_scrub_write_only_pins()
    save.assert_not_awaited()


# --------------------------------------------------------------------------
# Websocket commands
# --------------------------------------------------------------------------


def _connection(*, admin: bool = True) -> MagicMock:
    """Return a mock websocket connection."""
    connection = MagicMock()
    connection.user.is_admin = admin
    return connection


def _write_msg(pin: object = PIN) -> dict[str, Any]:
    """Return a write_pin message."""
    return {
        "id": 7,
        "type": "keymaster/write_pin",
        "config_entry_id": ENTRY_ID,
        "code_slot": 1,
        "pin": pin,
    }


async def test_ws_write_pin(hass: HomeAssistant) -> None:
    """Test the websocket command writes a PIN."""
    provider = _provider(hass, _entry(hass))
    _coordinator(hass, _lock(provider=provider))
    connection = _connection()

    await inspect.unwrap(websocket.ws_write_pin)(hass, connection, _write_msg())

    connection.send_result.assert_called_once_with(7, {"failed_children": []})
    assert provider.codes == {1: PIN}


@pytest.mark.parametrize("pin", [{"pin": PIN}, int(PIN), "12"])
async def test_ws_write_pin_rejects_bad_pin_without_echo(hass: HomeAssistant, pin: object) -> None:
    """Test a bad PIN of any type passes the schema and is refused without being echoed."""
    provider = _provider(hass, _entry(hass))
    _coordinator(hass, _lock(provider=provider))
    connection = _connection()
    msg = _write_msg(pin)

    schema = websocket.ws_write_pin._ws_schema  # type: ignore[attr-defined]
    assert schema(msg)["pin"] == pin
    await inspect.unwrap(websocket.ws_write_pin)(hass, connection, msg)

    code, message = connection.send_error.call_args.args[1:]
    assert code == "write_pin_failed"
    assert str(pin) not in message
    assert provider.set_calls == []


async def test_ws_commands_need_admin(hass: HomeAssistant) -> None:
    """Test non-admin users cannot write or clear PINs."""
    for command, msg in (
        (websocket.ws_write_pin, _write_msg()),
        (websocket.ws_clear_pin, {"id": 1, "config_entry_id": ENTRY_ID, "code_slot": 1}),
    ):
        with pytest.raises(Unauthorized):
            command(hass, _connection(admin=False), msg)


async def test_ws_commands_need_keymaster_loaded(hass: HomeAssistant) -> None:
    """Test the commands report when keymaster is not loaded."""
    for command, msg in (
        (websocket.ws_write_pin, _write_msg()),
        (websocket.ws_clear_pin, {"id": 7, "config_entry_id": ENTRY_ID, "code_slot": 1}),
    ):
        connection = _connection()
        await inspect.unwrap(command)(hass, connection, msg)
        connection.send_error.assert_called_once_with(7, "not_loaded", "Keymaster is not loaded")


async def test_ws_clear_pin(hass: HomeAssistant) -> None:
    """Test the websocket command clears a slot and reports failures."""
    provider = _provider(hass, _entry(hass))
    provider.codes = {1: PIN}
    _coordinator(hass, _lock(provider=provider))
    msg = {"id": 7, "type": "keymaster/clear_pin", "config_entry_id": ENTRY_ID, "code_slot": 1}

    connection = _connection()
    await inspect.unwrap(websocket.ws_clear_pin)(hass, connection, msg)
    connection.send_result.assert_called_once_with(7, None)
    assert provider.codes == {}

    provider.accept_writes = False
    connection = _connection()
    await inspect.unwrap(websocket.ws_clear_pin)(hass, connection, msg)
    assert connection.send_error.call_args.args[1] == "clear_pin_failed"


# --------------------------------------------------------------------------
# Entities and dashboard
# --------------------------------------------------------------------------


async def test_write_only_lock_has_no_pin_entity(hass: HomeAssistant) -> None:
    """Test a write-only lock gets name entities but no PIN entities."""
    entry = _entry(hass, extra={CONF_HIDE_PINS: True})
    manager = MagicMock()
    hass.data.setdefault(DOMAIN, {})[COORDINATOR] = manager
    added: list[Any] = []

    def add_entities(new_entities: Iterable[Entity], update_before_add: bool = False) -> None:
        added.extend(new_entities)

    await text_async_setup_entry(hass, entry, add_entities)

    assert [e.entity_description.key for e in added] == [
        "text.code_slots:1.name",
        "text.code_slots:2.name",
    ]


def _rows(section: Any) -> list[dict[str, Any]]:
    """Return every entity row in a generated section."""
    found: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if "entity" in node:
                found.append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(section)
    return found


async def test_dashboard_uses_write_pin_row(hass: HomeAssistant) -> None:
    """Test a write-only slot's PIN row writes through the websocket command."""
    section = generate_section_config(
        hass,
        ENTRY_ID,
        2,
        advanced_date_range=False,
        advanced_day_of_week=False,
        hide_pins=True,
        write_only=True,
    )

    pin_rows = [row for row in _rows(section) if row.get("name") == "PIN"]
    assert len(pin_rows) == 1
    assert pin_rows[0]["type"] == "custom:keymaster-write-pin-row"
    assert pin_rows[0]["config_entry_id"] == ENTRY_ID
    assert pin_rows[0]["code_slot"] == 2
    assert pin_rows[0]["entity"].startswith("sensor.")
    assert not [row for row in _rows(section) if row["entity"].endswith(".pin")]


async def test_child_dashboard_has_no_parent_pin(hass: HomeAssistant) -> None:
    """Test a write-only child's parent view shows no PIN."""
    section = generate_section_config(
        hass,
        "child",
        1,
        advanced_date_range=False,
        advanced_day_of_week=False,
        parent_config_entry_id="parent",
        hide_pins=True,
        write_only=True,
    )

    names = [row.get("name") for row in _rows(section)]
    assert names.count("PIN") == 1
    assert all(row.get("type") != "markdown" for row in _rows(section))


def test_day_of_week_slot_defaults_are_untouched() -> None:
    """Test scrubbing leaves the stored day-of-week settings in place."""
    lock = _lock()
    _slot(lock).accesslimit_day_of_week = {
        0: KeymasterCodeSlotDayOfWeek(day_of_week_num=0, day_of_week_name="Monday")
    }
    _slot(lock).accesslimit_day_of_week_enabled = True
    lock.scrub_pins_if_write_only()
    days = _slot(lock).accesslimit_day_of_week
    assert days is not None
    assert days[0].dow_enabled is True


async def test_refresh_settles_empty_disabled_and_unmanaged_slots(hass: HomeAssistant) -> None:
    """Test an empty disabled slot reads as empty and unmanaged lock slots are ignored."""
    provider = _provider(hass, _entry(hass))
    provider.slots = (1, 2, 3)
    provider.codes = {3: "7777"}
    lock = _lock(provider=provider)
    _slot(lock, 2).enabled = False
    _slot(lock, 2).active = False
    _slot(lock, 2).pin_written = True
    _slot(lock, 2).synced = Synced.NEEDS_PIN
    coordinator = _coordinator(hass, lock)

    await _refresh(coordinator)

    assert (_slot(lock, 2).synced, _slot(lock, 2).pin_written) == (Synced.DISCONNECTED, False)
    assert provider.clear_calls == []
    assert provider.codes == {3: "7777"}
