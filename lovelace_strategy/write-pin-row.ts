import { LitElement, css, html, nothing } from "lit";

import { HomeAssistant } from "./ha_type_stubs";

export interface KeymasterWritePinRowConfig {
  type?: string;
  /** The code slot's sync status sensor. */
  entity: string;
  config_entry_id: string;
  code_slot: number;
  /** "hidden" keeps the PIN in keymaster; "write_only" (the default) keeps none. */
  mode?: "hidden" | "write_only";
  name?: string;
  icon?: string;
  tap_action?: { action: string };
  hold_action?: { action: string };
  double_tap_action?: { action: string };
}

interface WritePinResult {
  on_lock?: boolean;
  failed_children: string[];
}

/** Status shown for each sync state of a write-only slot. */
const STATUS_LABELS: Record<string, string> = {
  Adding: "Saving…",
  Deleting: "Clearing…",
  Disconnected: "No PIN",
  "Needs PIN": "Needs PIN",
  "Out of Sync": "Error",
  Synced: "PIN set",
};

/** A hidden slot may hold a PIN that is not on the lock while it is inactive. */
const HIDDEN_STATUS_LABELS: Record<string, string> = {
  ...STATUS_LABELS,
  Disconnected: "Not on lock",
};

const PENDING_NOTICE = "Saved. It goes on the lock when the slot is active.";

/**
 * Custom Lovelace entity row for hidden and write-only Keymaster code slots.
 *
 * The PIN is read from the input when it is submitted, cleared from the
 * input at once, and sent with the keymaster/write_pin websocket command,
 * never through a service call or entity state. The row never shows a PIN:
 * it shows the slot's sync status instead.
 */
export class KeymasterWritePinRow extends LitElement {
  static properties = {
    hass: { attribute: false },
    _config: { state: true },
    _busy: { state: true },
    _message: { state: true },
    _notice: { state: true },
  };

  static styles = css`
    .container {
      display: flex;
      flex-direction: column;
      align-items: flex-end;
      gap: 4px;
    }
    .controls {
      display: flex;
      align-items: center;
      justify-content: flex-end;
      gap: 4px;
    }
    .status {
      color: var(--secondary-text-color);
      white-space: nowrap;
    }
    .status.needs-pin {
      color: var(--warning-color, #ffa600);
    }
    .pin-input {
      box-sizing: border-box;
      width: 110px;
      height: 36px;
      padding: 0 10px;
      font-family: inherit;
      font-size: var(--ha-font-size-m, 14px);
      color: var(--primary-text-color);
      background-color: var(
        --mdc-text-field-fill-color,
        var(--secondary-background-color, rgba(0, 0, 0, 0.05))
      );
      border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.12));
      border-radius: var(--ha-border-radius-sm, 4px);
      outline: none;
    }
    .pin-input:focus {
      border-color: var(--primary-color);
    }
    button {
      height: 36px;
      padding: 0 10px;
      font-family: inherit;
      color: var(--primary-color);
      background: none;
      border: 1px solid var(--divider-color, rgba(0, 0, 0, 0.12));
      border-radius: var(--ha-border-radius-sm, 4px);
      cursor: pointer;
    }
    button:disabled,
    .pin-input:disabled {
      opacity: 0.5;
      cursor: default;
    }
    .message,
    .notice {
      font-size: var(--ha-font-size-s, 12px);
      color: var(--error-color, #db4437);
    }
    .notice {
      color: var(--secondary-text-color);
    }
  `;

  hass?: HomeAssistant;
  private _config?: KeymasterWritePinRowConfig;
  private _busy = false;
  private _message = "";
  private _notice = "";

  public setConfig(config: KeymasterWritePinRowConfig): void {
    if (!config || !config.entity) {
      throw new Error("Entity is required");
    }
    if (!config.config_entry_id || !Number.isInteger(config.code_slot)) {
      throw new Error("config_entry_id and code_slot are required");
    }
    this._config = { ...config };
  }

  private get _hidden(): boolean {
    return this._config?.mode === "hidden";
  }

  private get _isAdmin(): boolean {
    return Boolean(this.hass?.user?.is_admin);
  }

  private get _input(): HTMLInputElement | null {
    return this.shadowRoot?.querySelector("input.pin-input") ?? null;
  }

  private _takePin(): string {
    const input = this._input;
    const pin = input?.value ?? "";
    if (input) {
      input.value = "";
    }
    return pin;
  }

  private async _run(action: () => Promise<string>): Promise<void> {
    this._busy = true;
    this._message = "";
    this._notice = "";
    try {
      this._message = await action();
    } catch (err) {
      this._message =
        (err as { message?: string })?.message || "The lock did not respond";
    } finally {
      this._busy = false;
    }
  }

  private async _writePin(): Promise<void> {
    if (!this.hass || !this._config || this._busy) {
      return;
    }
    const pin = this._takePin();
    if (!pin) {
      return;
    }
    const { config_entry_id, code_slot } = this._config;
    const hass = this.hass;
    await this._run(async () => {
      const result = await hass.callWS<WritePinResult>({
        code_slot,
        config_entry_id,
        pin,
        type: "keymaster/write_pin",
      });
      if (result.on_lock === false) {
        this._notice = PENDING_NOTICE;
      }
      return result.failed_children.length
        ? `Not set on: ${result.failed_children.join(", ")}`
        : "";
    });
  }

  private async _clearPin(): Promise<void> {
    if (!this.hass || !this._config || this._busy) {
      return;
    }
    this._takePin();
    const { config_entry_id, code_slot } = this._config;
    const hass = this.hass;
    await this._run(async () => {
      await hass.callWS({
        code_slot,
        config_entry_id,
        type: "keymaster/clear_pin",
      });
      return "";
    });
  }

  private _handleKeyDown(ev: KeyboardEvent): void {
    if (ev.key === "Enter") {
      ev.preventDefault();
      void this._writePin();
    }
  }

  protected render() {
    if (!this.hass || !this._config) {
      return nothing;
    }

    const stateObj = this.hass.states[this._config.entity];
    if (!stateObj) {
      return html`
        <hui-warning>Entity not found: ${this._config.entity}</hui-warning>
      `;
    }

    const unavailable =
      stateObj.state === "unavailable" || stateObj.state === "unknown";
    const labels = this._hidden ? HIDDEN_STATUS_LABELS : STATUS_LABELS;
    const status = labels[stateObj.state] ?? stateObj.state;
    // Keymaster may keep a hidden slot's PIN while it is off the lock.
    const hasCode =
      this._hidden ||
      stateObj.state === "Synced" ||
      stateObj.state === "Needs PIN";
    const disabled = unavailable || this._busy || !this._isAdmin;

    return html`
      <hui-generic-entity-row .hass=${this.hass} .config=${this._config}>
        <div class="container">
          <div class="controls">
            <span
              class="status ${stateObj.state === "Needs PIN" ? "needs-pin" : ""}"
              >${status}</span
            >
            ${
              this._isAdmin
                ? html`
                    <input
                      class="pin-input"
                      type="password"
                      inputmode="numeric"
                      autocomplete="new-password"
                      aria-label="New PIN"
                      placeholder="New PIN"
                      ?disabled=${disabled}
                      @keydown=${this._handleKeyDown}
                    />
                    <button
                      type="button"
                      class="set-btn"
                      ?disabled=${disabled}
                      @click=${this._writePin}
                    >
                      Set
                    </button>
                    ${
                      hasCode
                        ? html`
                            <button
                              type="button"
                              class="clear-btn"
                              ?disabled=${disabled}
                              @click=${this._clearPin}
                            >
                              Clear
                            </button>
                          `
                        : nothing
                    }
                  `
                : nothing
            }
          </div>
          ${
            this._message
              ? html`<div class="message" role="alert">${this._message}</div>`
              : nothing
          }
          ${
            this._notice
              ? html`<div class="notice" role="status">${this._notice}</div>`
              : nothing
          }
        </div>
      </hui-generic-entity-row>
    `;
  }
}
