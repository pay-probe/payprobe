import {
  ChangeDetectionStrategy,
  Component,
  EventEmitter,
  Input,
  Output,
  computed,
  inject,
  signal,
} from "@angular/core";
import { FormsModule } from "@angular/forms";
import { RouterLink } from "@angular/router";

import { AgChipComponent } from "../agents/chip.component";
import { AuthService } from "../auth/auth.service";
import { UiService } from "../shared/ui.service";
import { IconComponent } from "../shared/ui/icon.component";
import { SecurityApiService } from "./security-api.service";
import { EnvClass, classMeta, refusalText } from "./security.model";

type Choice = "" | "test" | "production";

const CONSEQUENCE: Record<Choice, string> = {
  "": "Unclassified: every security run against it is refused.",
  test: "Test: a security run may start against the hosts an approved authorisation record names. Nothing else changes for ordinary runs.",
  production:
    "Production: never attacked. No record and no setting changes that.",
};

/**
 * The security class of one environment, on the Environments page (ADR-0021
 * Decision 4). Shown only when the security module is on. An admin sets it;
 * the change is its own call with its own audit row, not part of saving the
 * environment.
 */
@Component({
  selector: "app-environment-class",
  standalone: true,
  imports: [FormsModule, RouterLink, IconComponent, AgChipComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="cls" aria-label="Security class">
      <div class="cls__head">
        <pp-icon name="shield" [size]="15" />
        <strong>Security class</strong>
        <app-ag-chip
          [tone]="meta().tone"
          [icon]="meta().icon"
          [hint]="meta().hint"
          >{{ meta().label }}</app-ag-chip
        >
        <span class="spacer"></span>
        <a routerLink="/security">Open Security</a>
      </div>
      <div class="cls__row">
        <label class="cls__f">
          <span>Class</span>
          <select
            [ngModel]="choice()"
            (ngModelChange)="choice.set($event)"
            [disabled]="!isAdmin() || busy()"
          >
            <option value="">Unclassified</option>
            <option value="test">Test</option>
            <option value="production">Production</option>
          </select>
        </label>
        <label class="cls__f cls__f--wide">
          <span>Reason (kept in the audit)</span>
          <input
            [ngModel]="reason()"
            (ngModelChange)="reason.set($event)"
            maxlength="500"
            placeholder="Who confirmed what this environment is"
            [disabled]="!isAdmin() || busy()"
          />
        </label>
        <button
          class="btn btn--primary"
          [disabled]="!isAdmin() || busy() || !changed()"
          (click)="apply()"
        >
          Set class
        </button>
      </div>
      <p class="cls__note" [class.cls__note--changed]="changed()">
        {{ consequence() }}
      </p>
      @if (!isAdmin()) {
        <p class="cls__note">Only an admin sets the class.</p>
      }
      @if (error()) {
        <p class="cls__note cls__note--bad" role="alert">
          Refused: {{ error() }}
        </p>
      }
    </section>
  `,
  styles: [
    `
      .cls {
        display: flex;
        flex-direction: column;
        gap: 8px;
        margin: 12px 0;
        padding: 12px 14px;
        border: 1px solid var(--border);
        border-radius: var(--radius-md, 8px);
        background: var(--bg-surface);
      }
      .cls__head {
        display: flex;
        align-items: center;
        gap: 8px;
        font-size: 13px;
      }
      .cls__head a {
        font-size: 12.5px;
      }
      .spacer {
        flex: 1;
      }
      .cls__row {
        display: grid;
        grid-template-columns: 180px minmax(0, 1fr) max-content;
        gap: 10px;
        align-items: end;
      }
      .cls__f {
        display: flex;
        flex-direction: column;
        gap: 4px;
        font-size: 12.5px;
        min-width: 0;
      }
      input,
      select {
        font: inherit;
        padding: 7px 9px;
        border: 1px solid var(--border);
        border-radius: 6px;
        background: var(--bg-surface);
        color: inherit;
        min-width: 0;
      }
      .cls__note {
        margin: 0;
        font-size: 12.5px;
        line-height: 1.45;
        color: var(--text-secondary);
      }
      .cls__note--changed {
        padding-left: 8px;
        border-left: 3px solid var(--brand);
      }
      .cls__note--bad {
        color: var(--color-danger);
      }
      @media (max-width: 800px) {
        .cls__row {
          grid-template-columns: 1fr;
        }
      }
    `,
  ],
})
export class EnvironmentClassComponent {
  private readonly api = inject(SecurityApiService);
  private readonly auth = inject(AuthService);
  private readonly ui = inject(UiService);

  private readonly name = signal("");
  private readonly saved = signal<EnvClass>(null);

  /** The registry key of the environment. */
  @Input({ required: true }) set environment(value: string) {
    this.name.set(value);
    this.error.set("");
    this.reason.set("");
  }
  /** The class the list answered with. */
  @Input() set current(value: EnvClass | undefined) {
    this.saved.set(value ?? null);
    this.choice.set((value ?? "") as Choice);
  }
  /** The class was changed: the list reads again. */
  @Output() readonly classChanged = new EventEmitter<void>();

  readonly choice = signal<Choice>("");
  readonly reason = signal("");
  readonly busy = signal(false);
  readonly error = signal("");

  readonly isAdmin = computed(() =>
    (this.auth.user()?.roles ?? []).includes("admin"),
  );
  readonly meta = computed(() => classMeta(this.saved()));
  readonly changed = computed(() => this.choice() !== (this.saved() ?? ""));
  readonly consequence = computed(() => CONSEQUENCE[this.choice()]);

  async apply(): Promise<void> {
    const next = (this.choice() || null) as EnvClass;
    const name = this.name();
    const ok = await this.ui.confirm(
      `Set "${name}" to ${classMeta(next).label}? ` +
        CONSEQUENCE[this.choice()] +
        (this.saved() === "test" && next !== "test"
          ? " Security runs against it are refused from now on."
          : ""),
      {
        title: "Security class of an environment",
        confirmLabel: "Set class",
        danger: next === "test",
      },
    );
    if (!ok) return;
    this.busy.set(true);
    this.error.set("");
    this.api.setClass(name, next, this.reason().trim()).subscribe({
      next: (res) => {
        this.busy.set(false);
        this.saved.set(res.classification);
        this.choice.set((res.classification ?? "") as Choice);
        this.reason.set("");
        this.ui.toast(
          "success",
          `"${name}" is now ${classMeta(res.classification).label.toLowerCase()}.`,
        );
        this.classChanged.emit();
      },
      error: (err) => {
        this.busy.set(false);
        this.error.set(refusalText(err, "The class was not changed"));
      },
    });
  }
}
