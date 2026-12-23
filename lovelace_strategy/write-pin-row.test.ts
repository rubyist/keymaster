import { afterEach, describe, expect, it, vi } from "vitest";

import { HomeAssistant } from "./ha_type_stubs";
import { KeymasterWritePinRow } from "./write-pin-row";

if (!customElements.get("keymaster-write-pin-row")) {
  customElements.define("keymaster-write-pin-row", KeymasterWritePinRow);
}

const ENTITY = "sensor.front_door_code_slot_1_sync_status";
const PIN = "48151623";

function createMockHass(
  overrides: {
    state?: string;
    isAdmin?: boolean;
    includeEntity?: boolean;
    callWS?: ReturnType<typeof vi.fn>;
  } = {},
): HomeAssistant {
  const {
    state = "Disconnected",
    isAdmin = true,
    includeEntity = true,
    callWS = vi.fn().mockResolvedValue({ failed_children: [] }),
  } = overrides;

  return {
    config: {} as HomeAssistant["config"],
    connection: {} as HomeAssistant["connection"],
    resources: {},
    states: includeEntity
      ? {
          [ENTITY]: {
            entity_id: ENTITY,
            state,
            attributes: {},
            last_changed: "",
            last_updated: "",
            context: { id: "", parent_id: null, user_id: null },
          },
        }
      : {},
    user: { is_admin: isAdmin },
    callService: vi.fn().mockResolvedValue(undefined),
    callWS: callWS as unknown as HomeAssistant["callWS"],
  };
}

async function mountRow(hass: HomeAssistant): Promise<KeymasterWritePinRow> {
  const el = document.createElement(
    "keymaster-write-pin-row",
  ) as KeymasterWritePinRow;
  el.setConfig({
    entity: ENTITY,
    config_entry_id: "entry_1",
    code_slot: 1,
    name: "PIN",
  });
  el.hass = hass;
  document.body.appendChild(el);
  await el.updateComplete;
  return el;
}

function query<T extends Element>(el: KeymasterWritePinRow, selector: string) {
  return el.shadowRoot!.querySelector(selector) as T | null;
}

async function settle(el: KeymasterWritePinRow): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 0));
  await el.updateComplete;
}

describe("KeymasterWritePinRow", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("requires an entity, config entry and code slot", () => {
    const el = document.createElement(
      "keymaster-write-pin-row",
    ) as KeymasterWritePinRow;
    expect(() =>
      el.setConfig({ entity: "", config_entry_id: "e", code_slot: 1 }),
    ).toThrow("Entity is required");
    expect(() =>
      el.setConfig({ entity: ENTITY, config_entry_id: "", code_slot: 1 }),
    ).toThrow("config_entry_id and code_slot are required");
  });

  it("renders nothing without hass", async () => {
    const el = document.createElement(
      "keymaster-write-pin-row",
    ) as KeymasterWritePinRow;
    el.setConfig({ entity: ENTITY, config_entry_id: "e", code_slot: 1 });
    document.body.appendChild(el);
    await el.updateComplete;
    expect(query(el, "input")).toBeNull();
  });

  it("warns when the status entity is missing", async () => {
    const el = await mountRow(createMockHass({ includeEntity: false }));
    expect(query(el, "hui-warning")?.textContent).toContain(ENTITY);
  });

  it("shows status and an empty password field, never a PIN", async () => {
    const el = await mountRow(createMockHass({ state: "Synced" }));
    const input = query<HTMLInputElement>(el, "input.pin-input")!;

    expect(query(el, ".status")?.textContent).toBe("PIN set");
    expect(input.type).toBe("password");
    expect(input.value).toBe("");
    expect(input.getAttribute("autocomplete")).toBe("new-password");
    expect(query(el, "button.clear-btn")).not.toBeNull();
  });

  it("highlights a slot that needs its PIN entered again", async () => {
    const el = await mountRow(createMockHass({ state: "Needs PIN" }));
    expect(query(el, ".status.needs-pin")?.textContent).toBe("Needs PIN");
  });

  it("shows unknown states as-is and hides clear for an empty slot", async () => {
    const el = await mountRow(createMockHass({ state: "Mystery" }));
    expect(query(el, ".status")?.textContent).toBe("Mystery");
    expect(query(el, "button.clear-btn")).toBeNull();
  });

  it("hides the controls from non-admin users", async () => {
    const el = await mountRow(createMockHass({ isAdmin: false }));
    expect(query(el, "input")).toBeNull();
    expect(query(el, "button")).toBeNull();
    expect(query(el, ".status")?.textContent).toBe("No PIN");
  });

  it("disables the controls while the slot is unavailable", async () => {
    const el = await mountRow(createMockHass({ state: "unavailable" }));
    expect(query<HTMLInputElement>(el, "input.pin-input")!.disabled).toBe(true);
  });

  it("writes the PIN over the websocket and clears the field", async () => {
    const hass = createMockHass();
    const el = await mountRow(hass);
    const input = query<HTMLInputElement>(el, "input.pin-input")!;
    input.value = PIN;

    query<HTMLButtonElement>(el, "button.set-btn")!.click();
    expect(input.value).toBe("");
    await settle(el);

    expect(hass.callWS).toHaveBeenCalledWith({
      code_slot: 1,
      config_entry_id: "entry_1",
      pin: PIN,
      type: "keymaster/write_pin",
    });
    expect(hass.callService).not.toHaveBeenCalled();
    expect(query(el, ".message")).toBeNull();
    expect(el.shadowRoot!.innerHTML).not.toContain(PIN);
  });

  it("submits on Enter and ignores other keys", async () => {
    const hass = createMockHass();
    const el = await mountRow(hass);
    const input = query<HTMLInputElement>(el, "input.pin-input")!;
    input.value = PIN;

    input.dispatchEvent(new KeyboardEvent("keydown", { key: "a" }));
    expect(hass.callWS).not.toHaveBeenCalled();
    input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
    await settle(el);

    expect(hass.callWS).toHaveBeenCalledTimes(1);
  });

  it("does nothing for an empty field", async () => {
    const hass = createMockHass();
    const el = await mountRow(hass);
    query<HTMLButtonElement>(el, "button.set-btn")!.click();
    await settle(el);
    expect(hass.callWS).not.toHaveBeenCalled();
  });

  it("reports child locks that did not get the PIN", async () => {
    const hass = createMockHass({
      callWS: vi.fn().mockResolvedValue({ failed_children: ["Back", "Side"] }),
    });
    const el = await mountRow(hass);
    query<HTMLInputElement>(el, "input.pin-input")!.value = PIN;
    query<HTMLButtonElement>(el, "button.set-btn")!.click();
    await settle(el);

    expect(query(el, ".message")?.textContent).toBe("Not set on: Back, Side");
  });

  it("shows the server's error without the PIN", async () => {
    const hass = createMockHass({
      callWS: vi.fn().mockRejectedValue({
        message: "Enable code slot 1 before setting a PIN",
      }),
    });
    const el = await mountRow(hass);
    query<HTMLInputElement>(el, "input.pin-input")!.value = PIN;
    query<HTMLButtonElement>(el, "button.set-btn")!.click();
    await settle(el);

    const message = query(el, ".message")!;
    expect(message.textContent).toBe("Enable code slot 1 before setting a PIN");
    expect(el.shadowRoot!.innerHTML).not.toContain(PIN);
    expect(query<HTMLInputElement>(el, "input.pin-input")!.disabled).toBe(
      false,
    );
  });

  it("falls back to a generic error", async () => {
    const hass = createMockHass({ callWS: vi.fn().mockRejectedValue({}) });
    const el = await mountRow(hass);
    query<HTMLInputElement>(el, "input.pin-input")!.value = PIN;
    query<HTMLButtonElement>(el, "button.set-btn")!.click();
    await settle(el);

    expect(query(el, ".message")?.textContent).toBe("The lock did not respond");
  });

  it("ignores a second submit while one is in flight", async () => {
    let resolve: (value: unknown) => void = () => {};
    const hass = createMockHass({
      callWS: vi.fn().mockReturnValue(new Promise((r) => (resolve = r))),
    });
    const el = await mountRow(hass);
    const input = query<HTMLInputElement>(el, "input.pin-input")!;
    input.value = PIN;
    query<HTMLButtonElement>(el, "button.set-btn")!.click();
    await el.updateComplete;
    expect(input.disabled).toBe(true);

    input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter" }));
    await (el as unknown as { _clearPin(): Promise<void> })._clearPin();
    resolve({ failed_children: [] });
    await settle(el);

    expect(hass.callWS).toHaveBeenCalledTimes(1);
  });

  it("clears the slot over the websocket", async () => {
    const hass = createMockHass({
      state: "Synced",
      callWS: vi.fn().mockResolvedValue(null),
    });
    const el = await mountRow(hass);
    query<HTMLInputElement>(el, "input.pin-input")!.value = "1234";

    query<HTMLButtonElement>(el, "button.clear-btn")!.click();
    await settle(el);

    expect(hass.callWS).toHaveBeenCalledWith({
      code_slot: 1,
      config_entry_id: "entry_1",
      type: "keymaster/clear_pin",
    });
    expect(query<HTMLInputElement>(el, "input.pin-input")!.value).toBe("");
  });

  it("ignores actions before it has hass", async () => {
    const el = document.createElement(
      "keymaster-write-pin-row",
    ) as KeymasterWritePinRow;
    const actions = el as unknown as {
      _writePin(): Promise<void>;
      _clearPin(): Promise<void>;
    };
    await actions._writePin();
    await actions._clearPin();
    expect(el.shadowRoot?.querySelector(".message") ?? null).toBeNull();
  });
});

describe("KeymasterWritePinRow in hidden mode", () => {
  afterEach(() => {
    document.body.innerHTML = "";
  });

  async function mountHidden(
    hass: HomeAssistant,
  ): Promise<KeymasterWritePinRow> {
    const el = document.createElement(
      "keymaster-write-pin-row",
    ) as KeymasterWritePinRow;
    el.setConfig({
      entity: ENTITY,
      config_entry_id: "entry_1",
      code_slot: 1,
      mode: "hidden",
    });
    el.hass = hass;
    document.body.appendChild(el);
    await el.updateComplete;
    return el;
  }

  it("says a kept PIN is not on the lock and offers to clear it", async () => {
    const el = await mountHidden(createMockHass({ state: "Disconnected" }));
    expect(query(el, ".status")?.textContent).toBe("Not on lock");
    expect(query(el, "button.clear-btn")).not.toBeNull();
  });

  it("tells the user when a saved PIN will reach the lock later", async () => {
    const hass = createMockHass({
      callWS: vi
        .fn()
        .mockResolvedValue({ on_lock: false, failed_children: [] }),
    });
    const el = await mountHidden(hass);
    query<HTMLInputElement>(el, "input.pin-input")!.value = PIN;
    query<HTMLButtonElement>(el, "button.set-btn")!.click();
    await settle(el);

    expect(query(el, ".notice")?.textContent).toBe(
      "Saved. It goes on the lock when the slot is active.",
    );
    expect(query(el, ".message")).toBeNull();
    expect(el.shadowRoot!.innerHTML).not.toContain(PIN);
  });

  it("shows no notice once the PIN is on the lock", async () => {
    const hass = createMockHass({
      callWS: vi.fn().mockResolvedValue({ on_lock: true, failed_children: [] }),
    });
    const el = await mountHidden(hass);
    query<HTMLInputElement>(el, "input.pin-input")!.value = PIN;
    query<HTMLButtonElement>(el, "button.set-btn")!.click();
    await settle(el);

    expect(query(el, ".notice")).toBeNull();
  });
});
