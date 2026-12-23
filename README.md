# keymaster

Home Assistant keymaster integration for Z-Wave enabled locks. This integration
allows you to control one (or more) Z-Wave enabled locks that have been added
to your Z-Wave network.  Besides being able to control your lock with
lock/unlock commands, you can also control who may lock/unlock the device using
the lock's front facing keypad.  With the integration you may create multiple
users or slots and each slot (the number depends upon the lock model) has its
own PIN code.

Setting up a lock for the entire family can be accomplished in a matter of
seconds.  Did you just leave town and forgot to turn the stove off?  through
the Home Assistant interface you can create a new PIN instantly and give it to
a neighbor and delete it later.  Do you have house cleaners that come at
specific times?  With the advanced PIN settings you can create a slot that only
unlocks on specific date and time ranges. You may also create slots that allow
a number of entries, after which the lock won't respond to the PIN.

For more information, please see the topic for this package at the [Home
Assistant Community
Forum](https://community.home-assistant.io/t/simplified-zwave-keymaster/126765).

## Lovelace Dashboard

Keymaster includes Lovelace strategies that automatically generate dashboards
for managing your locks. You can create a complete Keymaster dashboard with a
single line of YAML, or add individual lock views to existing dashboards. See
the [Lovelace Configuration](https://github.com/FutureTense/keymaster/wiki/Lovelace-Configuration-Automatic)
wiki page for setup instructions and configuration options.

## Supported Lock Providers

Keymaster supports multiple lock integrations and communication protocols via a
provider abstraction model. Below is the support matrix of features for each
provider:

<!-- markdownlint-disable MD013 -->
| Integration / Platform | Domain | Protocol | Push Updates | Connection Status | Description / Notes |
| :--- | :--- | :--- | :---: | :---: | :--- |
| **[Z-Wave JS](https://www.home-assistant.io/integrations/zwave_js/)** | `zwave_js` | Z-Wave | ✅ | ✅ | Direct node-based lock control with full pin/metadata querying. |
| **[Zigbee2MQTT](https://www.zigbee2mqtt.io/)** | `mqtt` | Zigbee | ✅ | ✅ | MQTT-based control (requires `expose_pin: true` in Z2M config). |
| **[ZHA](https://www.home-assistant.io/integrations/zha/)** | `zha` | Zigbee | ✅ | ✅ | Native HA Zigbee Home Automation integration. |
| **[Schlage WiFi](https://www.home-assistant.io/integrations/schlage/)** | `schlage` | Wi-Fi | ❌ | ✅ | Virtual slot mapping by prefixing tags to code names. |
| **[Local Akuvox](https://github.com/firstof9/ha-local-akuvox)** | `local_akuvox` | LAN | ✅ | ✅ | Virtual slot mapping by tagging door controller user names. |
| **[Matter](https://www.home-assistant.io/integrations/matter/)** | `matter` | Matter | ⏳ | ⏳ | Standardized Matter Lock Cluster PIN credential management. |
| **[Nuki](https://www.home-assistant.io/integrations/nuki/)** | `nuki` | Local API | 🚫 | 🚫 | Nuki Keypad PIN management (Not planned due to lack of hardware for testing). |
| **[Tedee](https://www.home-assistant.io/integrations/tedee/)** | `tedee` | Cloud/Local | 🚫 | 🚫 | Tedee Keypad PIN management (Not planned due to lack of hardware for testing). |
<!-- markdownlint-enable MD013 -->

**Key:**

- ✅ Fully Supported
- ❌ Not Supported
- ⏳ Planned / Work in Progress
- 🚫 Not Planned (due to lack of hardware for testing)

## Installation

Please visit this project's
[Wiki](https://github.com/FutureTense/keymaster/wiki) for the latest
installation and update procedure.

## Zigbee2MQTT Support

Keymaster supports Zigbee locks integrated via Zigbee2MQTT. Because Keymaster
needs to read and write PIN codes directly from the lock, you **must** enable
PIN code exposure in Zigbee2MQTT.

To do this, ensure `expose_pin` is set to `true` in your Zigbee2MQTT settings
for the lock. For example, in your `configuration.yaml` for Zigbee2MQTT:

```yaml
devices:
  '0x000d6f000d6f000d':
    friendly_name: front_door_lock
    expose_pin: true
```

Without this setting, Keymaster will not be able to retrieve or set user codes
on the lock.

## Local Akuvox User Lists

The **Akuvox user list is not paginated** setting defaults to on, including
for existing configurations. It assumes the first response contains every user;
Keymaster does not verify that assumption. Turn it off when the device returns
users in pages. This setting has no effect on other providers. Failed or invalid
reads still fail closed rather than treating slots as vacant.

## PIN modes

> This fork adds PIN modes. They are not part of upstream keymaster.

Each lock has a **PIN handling** setting in its **Reconfigure** form:

| Mode | Keymaster keeps the PIN | PIN entities | Schedules and re-enabling |
| --- | --- | --- | --- |
| **Hidden** (default) | Yes, in its storage only | No | Work as usual |
| **Write-only** | No | No | Not available |
| **Entity** | Yes | Yes, like upstream | Work as usual |

A PIN entity's state is the PIN, so in entity mode every Home Assistant user
can read it, and anything that reads states, such as history, the recorder,
voice assistants, agents and state exporters, gets it too. Hidden and
write-only modes remove those entities.

Choose **hidden** unless the lock only ever reports PINs masked. If the lock
reports its PINs in plain text, as a Schlage BE469 does, the lock integration
caches them on the Home Assistant host anyway. Keymaster's own copy then sits
alongside it and adds no new exposure. **Write-only** is worth its limits
only for a lock that never reports PINs.

### Entering PINs

In hidden and write-only modes you enter PINs in the dashboard. The PIN row
shows the slot's status, such as `PIN set`, with a field to set a new PIN and
a Clear button. Only admin users see these controls.

The PIN is sent with the `keymaster/write_pin` websocket command, not a
service call, because Home Assistant records every service call, PIN
included, in its database. PINs never appear in keymaster's logs in these
modes, whatever the redaction option says.

In hidden mode you can set a PIN for a slot that is off or outside its
schedule. Keymaster keeps it and writes it to the lock once the slot is
active, and the row says so.

### Parent and child locks

A hidden parent shares its PINs only with children that are also hidden. A
child in another mode doesn't follow a hidden parent, and keymaster logs a
warning: an entity-mode child would show the PINs, and a write-only child
can't keep them. A write-only parent sends a PIN to its write-only children
only at the moment you enter it.

### Write-only mode

Write-only mode keeps no copy of any PIN. No PIN is stored in
`.storage/keymaster.locks`: each slot only records whether keymaster wrote a
PIN to it. Stored PINs are erased, and the file is rewritten, the first time
keymaster loads in this mode.

You give up anything that needs keymaster to write a PIN again without you:

- **Schedules.** The date range and day-of-week features are turned off, and
  their entities are removed.
- **Re-enabling a slot.** Turning a slot off clears its code from the lock.
  Turning it back on leaves it empty until you enter a PIN again. The same
  applies when a slot runs out of uses and you add more.
- **Self-healing.** If a code disappears from the lock, keymaster can't put it
  back. The slot's sync status becomes `Needs PIN`.

Usage limits, notifications, unlock events and autolock work as before.
Codes already on the lock when you switch to write-only are kept, for
enabled slots.

### Leaving write-only mode

Keymaster has no stored PINs to fall back on, so what happens depends on the
lock:

- **A lock that reports its PINs** gives them back to keymaster, which
  imports and keeps them.
- **A lock that only reports masked PINs** gives keymaster nothing to compare
  against, so keymaster clears every code from the lock. Enter your PINs again
  afterwards.

Schedules stay off until you turn them on again in **Reconfigure**.

### Where a PIN can still end up

- **Recorder history from before.** History recorded for old PIN entities
  stays in the database until it is purged. Run `recorder.purge_entities`
  for `text.*_code_slot_*_pin` with `keep_days: 0`, or wait for the normal
  purge.
- **Debug logging.** With debug logging on for
  `homeassistant.components.websocket_api`, Home Assistant logs every
  websocket message, including the PIN. Debug logging for your lock
  integration, for example `zwave_js_server`, can log the command that writes
  the PIN.
- **The lock integration.** Z-Wave JS keeps the last value it wrote or the
  lock reported for each slot in its cache files, which are part of its
  add-on data and its backups. Some locks report PINs in plain text when
  asked; a Schlage BE469 has been seen to. Then the cache holds the current
  PIN for every occupied slot, and keymaster can't change that. Any Home
  Assistant admin can also read it with the `zwave_js.get_lock_usercode`
  action. Connect agents and other tools as a non-admin user.
- **Keymaster's storage.** In hidden mode, `.storage/keymaster.locks` holds
  the PINs with light encoding, not encryption. It sits on the host and in
  backups, like the Z-Wave JS cache. Keep backups encrypted.
- **Lock errors.** When a write fails, keymaster logs the error text from the
  lock integration. Keymaster never adds the PIN, but it can't rule out that
  text including it.
- **Backups** taken before you changed the mode.

## Diagnostics

In Home Assistant, open **Settings → Devices & services → Keymaster**, select
the lock's integration entry, and choose **Download diagnostics** from its
menu. The device page can also link to the entry's diagnostics.

Keymaster's snapshot contains the selected lock's status, slot numbers,
occupancy and PIN-presence booleans, schedule flags, and anonymized links to
related locks. It omits PINs, names, credentials, precise access schedules,
remaining-use counts, and raw provider responses. It includes up to 50 recent
failure records with timestamps and controlled reasons. This history starts
when the integration loads, is lost on reload, removal or restart, and is not
an audit log.

Each failure may identify a `step`: `read_codes` (including a user-list
preflight or verification), `delete`, `add`, `update`, or `restore`. A Schlage
add or restore may also have a `detail` of `duplicate_name` or `duplicate_pin`.
Unknown steps and details are `null`. A restore failure still has phase
`rollback` and reason `rollback_failed`. Consecutive failures with different
steps or details are recorded separately.

The slot field `last_code_set_at` is the time the provider last accepted a
command, and `last_accepted_operation` says whether it was `set` or `clear`.
Acceptance is not proof of a physical write. `occupancy_observed_at` marks
the start of the read that last provided trustworthy occupancy for the slot.
`observed_occupied` is `true` for occupied, `false` for vacant, and `null` if
no such read has been observed. `post_write_occupied` uses the same values
but is `null` until a read started after the last accepted command provides
occupancy. An earlier vacancy remains historical; reusing a cache or filling
in an unknown slot during a partial read does not give it a new timestamp.
Zigbee2MQTT state messages and legacy Z-Wave JS ValueDB reads don't reliably
establish freshness, so they don't supply occupancy evidence.
`observed_pin_readable` is `true` or `false` for an occupied slot with a
readable or masked/unavailable PIN, respectively; it is `null` otherwise.
Neither occupancy nor readability means the PIN matches the configured PIN.
The legacy `occupied`, `pin_unreadable`, and `masked` fields still reflect
reconciliation state, which can use cached or inferred values.

These fields are additive to diagnostics schema version `1`. They are
runtime-only and downloads read cached data without refreshing the lock.

Lock states are limited to `locked`, `unlocked`, `locking`, `unlocking`, `open`,
`opening`, `jammed`, `unknown`, and `unavailable`; door states are limited to
`open`, `closed`, `on`, `off`, `unknown`, and `unavailable`. A missing entity or
unrecognized state is reported as `null`, never as a raw vendor value.

Home Assistant adds its own metadata to the download, including an opaque
config-entry identifier in the filename, Keymaster repair-issue metadata for
other entries, timezone, and installed custom-component versions. Review the
download before sharing it.

## Development

See the [fan-out guard architecture](docs/keymaster-fanout-architecture.md) for
coordinator fan-out and Home Assistant event-queue guard details.
