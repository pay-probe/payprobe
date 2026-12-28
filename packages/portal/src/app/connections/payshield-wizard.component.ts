import {
  ChangeDetectionStrategy,
  Component,
  OnInit,
  inject,
  signal,
} from "@angular/core";
import { FormsModule } from "@angular/forms";
import { Router } from "@angular/router";

import { ServicesService } from "../services/services.service";
import { UiService } from "../shared/ui.service";
import { BadgeComponent } from "../shared/ui/badge.component";
import { IconComponent } from "../shared/ui/icon.component";
import { ConnectionTestResult } from "./connections.service";
import {
  HEADER_LENGTHS,
  addressProblems,
  blankPayShieldWizard,
  nameStepProblems,
  ncFrame,
  toConnection,
} from "./payshield-wizard.model";
import { WizardProblemsComponent } from "./wizard/wizard-problems.component";
import { WizardSaveService } from "./wizard/wizard-save.service";
import { WizardShellComponent } from "./wizard/wizard-shell.component";
import { serviceFromUrl, slugName } from "./wizard/wizard.model";

/**
 * payShield HSM connection wizard (/connections/new/payshield, ADR-0017).
 * 1 name, 2 address + message header, 3 prove it (NC: the LMK check value
 * and firmware show which HSM answered), 4 review + save.
 */
@Component({
  selector: "app-payshield-wizard",
  standalone: true,
  imports: [
    FormsModule,
    IconComponent,
    BadgeComponent,
    WizardShellComponent,
    WizardProblemsComponent,
  ],
  styleUrl: "./wizard/wizard.scss",
  changeDetection: ChangeDetectionStrategy.Eager,
  template: `
    <pp-wizard-shell
      icon="key"
      subtitle="Connect PayProbe to a payShield HSM (or the payShield simulator) for host commands: keys, PINs, CVVs, MACs, ARQCs."
      [steps]="stepLabels"
      [step]="step()"
      [canNext]="canNext()"
      [nextBlockedHint]="
        step() === 3
          ? 'Run the test, or tick save without a passing test.'
          : 'Fix what the step lists first.'
      "
      (stepChange)="go($event)"
    >
      @if (step() === 1) {
        <section class="card">
          <h3>Name the HSM connection</h3>
          <div class="grid2">
            <label class="field">
              <span>Name</span>
              <input
                type="text"
                [(ngModel)]="f.name"
                placeholder="e.g. hsm_uat"
                autocomplete="off"
              />
              @if (f.name.trim()) {
                <small class="muted"
                  >Saved as <code>{{ slugName(f.name) }}</code
                  >; HSM steps name it as their connection.</small
                >
              }
            </label>
            <label class="field">
              <span>Description <small class="muted">(optional)</small></span>
              <input
                type="text"
                [(ngModel)]="f.description"
                placeholder="Which HSM, which LMK"
              />
            </label>
            <label class="field">
              <span>Service <small class="muted">(optional)</small></span>
              <select [(ngModel)]="f.service">
                <option value="">No service</option>
                @for (s of services.names(); track s) {
                  <option [value]="s">{{ s }}</option>
                }
              </select>
              <small class="muted"
                >The system this connection reaches. Systems are registered on
                the Services page.</small
              >
            </label>
          </div>
          <pp-wizard-problems [problems]="nameProblems()" />
        </section>
      }

      @if (step() === 2) {
        <section class="card">
          <h3>Where the HSM is</h3>
          <div class="grid3">
            <label class="field" [class.field--set]="!!f.host.trim()">
              <span>Host</span>
              <input
                type="text"
                [(ngModel)]="f.host"
                (ngModelChange)="changed()"
                placeholder="host name or IP"
              />
            </label>
            <label class="field">
              <span
                >Port
                <small class="muted">(host commands; often 1500)</small></span
              >
              <input
                type="number"
                min="1"
                max="65535"
                [(ngModel)]="f.port"
                (ngModelChange)="changed()"
              />
            </label>
            <label class="field">
              <span>Response timeout (s)</span>
              <input
                type="number"
                min="1"
                [(ngModel)]="f.responseTimeoutSec"
                (ngModelChange)="changed()"
              />
            </label>
          </div>
          <h3>Message header length</h3>
          <p class="muted">
            Must equal the header length configured on the HSM. PayProbe numbers
            each command in the header and the HSM echoes it back, so replies
            find their caller. A wrong length makes every command fail or time
            out.
          </p>
          <div class="choices choices--4">
            @for (n of headerLengths; track n) {
              <button
                type="button"
                class="choice choice--small"
                [class.choice--on]="f.headerLength === n"
                (click)="f.headerLength = n; changed()"
              >
                <span class="choice__head">{{ n }} characters</span>
                <span class="bytes">
                  @for (s of frame(n); track $index) {
                    <span [class]="'b-' + s.kind">{{ s.text }}</span>
                  }
                </span>
              </button>
            }
          </div>
          <div class="legend">
            <span class="bytes"><span class="b-len">&nbsp;</span></span>
            2-byte length
            <span class="bytes"><span class="b-hdr">&nbsp;</span></span>
            header
            <span class="bytes"><span class="b-mti">&nbsp;</span></span>
            command
          </div>
          <pp-wizard-problems [problems]="addressProblems()" />
        </section>
      }

      @if (step() === 3) {
        <section class="card">
          <div class="row">
            <button
              class="btn btn--primary"
              [disabled]="testing()"
              (click)="runTest()"
            >
              <pp-icon name="plug" [size]="14" />
              {{ testing() ? "Testing…" : "Send NC" }}
            </button>
            <span class="muted"
              >NC (diagnostics) changes nothing on the HSM: it returns the LMK
              check value and the firmware version.</span
            >
          </div>
          @if (test(); as t) {
            <div
              class="result"
              [class.result--ok]="t.ok"
              [class.result--bad]="!t.ok"
            >
              <pp-badge [tone]="t.ok ? 'success' : 'danger'">{{
                t.ok ? "answered · " + t.latency_ms + " ms" : "failed"
              }}</pp-badge>
              <span>{{ t.ok ? "" : t.error }}</span>
            </div>
            @if (t.ok && t.health) {
              <dl class="review">
                <dt>LMK check value</dt>
                <dd>
                  <code>{{ t.health.lmk_check }}</code>
                  <small class="muted">
                    compare it with the one your key custodians hold</small
                  >
                </dd>
                <dt>Firmware</dt>
                <dd>
                  <code>{{ t.health.firmware }}</code>
                </dd>
              </dl>
            }
            @if (!t.ok) {
              <ul class="hints">
                <li>
                  Refused or no answer: host, port, or a firewall between the
                  orchestrator and the HSM.
                </li>
                <li>
                  Connected but timed out: most often the header length does not
                  match the HSM's setting (step 2).
                </li>
                <li>
                  An HSM error code: the HSM answered; the code names why (for
                  example 68, command disabled).
                </li>
              </ul>
              <label class="pick">
                <input type="checkbox" [(ngModel)]="f.saveUntested" />
                Save without a passing test
                <small class="muted"
                  >(the HSM is not reachable from this server yet)</small
                >
              </label>
            }
          }
        </section>
      }

      @if (step() === 4) {
        <section class="card">
          <h3>Review</h3>
          <dl class="review">
            <dt>Name</dt>
            <dd>
              <code>{{ slugName(f.name) }}</code>
              @if (f.description.trim()) {
                <span class="muted"> · {{ f.description }}</span>
              }
            </dd>
            <dt>HSM</dt>
            <dd>{{ f.host }}:{{ f.port }}</dd>
            <dt>Header</dt>
            <dd>{{ f.headerLength }} characters</dd>
            <dt>Response timeout</dt>
            <dd>{{ f.responseTimeoutSec }} s</dd>
            <dt>Proven</dt>
            <dd>
              @if (test()?.ok) {
                <pp-badge tone="success">{{ test()?.detail }}</pp-badge>
              } @else {
                <pp-badge tone="warning">not tested</pp-badge>
                <span class="muted"> saved anyway, as you chose</span>
              }
            </dd>
          </dl>
        </section>
        <section class="card">
          <div class="row">
            <button
              class="btn btn--primary"
              [disabled]="saving()"
              (click)="save()"
            >
              <pp-icon name="check" [size]="14" />
              {{ saving() ? "Saving…" : "Save connection" }}
            </button>
            <span class="muted"
              >You land in the full editor for pool size and environment
              overrides.</span
            >
          </div>
        </section>
      }
    </pp-wizard-shell>
  `,
})
export class PayShieldWizardComponent implements OnInit {
  private readonly api = inject(WizardSaveService);
  private readonly ui = inject(UiService);
  /** Registered services, for the Service pick list (ADR-0022). */
  readonly services = inject(ServicesService);
  private readonly router = inject(Router);

  readonly stepLabels = [
    "Name",
    "Address + header",
    "Prove it",
    "Review + save",
  ];
  readonly headerLengths = HEADER_LENGTHS;
  readonly step = signal(1);
  readonly f = blankPayShieldWizard();
  readonly testing = signal(false);
  readonly test = signal<ConnectionTestResult | null>(null);
  readonly saving = signal(false);
  readonly slugName = slugName;
  readonly frame = ncFrame;

  ngOnInit(): void {
    this.services.reload();
    this.api.reload();
    this.f.service = serviceFromUrl(this.router.url) || this.f.service;
  }

  nameProblems(): string[] {
    return nameStepProblems(this.f, this.api.existingNames());
  }
  addressProblems(): string[] {
    return addressProblems(this.f);
  }
  canNext(): boolean {
    switch (this.step()) {
      case 1:
        return this.nameProblems().length === 0;
      case 2:
        return this.addressProblems().length === 0;
      case 3:
        return this.test()?.ok === true || this.f.saveUntested;
      default:
        return false;
    }
  }
  go(n: number): void {
    if (n < this.step() || (n === this.step() + 1 && this.canNext()))
      this.step.set(n);
  }
  changed(): void {
    this.test.set(null);
    this.f.saveUntested = false;
  }

  runTest(): void {
    this.testing.set(true);
    this.api.test(toConnection(this.f)).subscribe((res) => {
      this.testing.set(false);
      this.test.set(res);
    });
  }

  save(): void {
    const problems = [...this.nameProblems(), ...this.addressProblems()];
    if (problems.length) {
      this.ui.toast("error", problems[0]);
      return;
    }
    const tested = this.test()?.ok === true;
    if (!tested && !this.f.saveUntested) {
      this.ui.toast("error", "Send NC first, or choose to save untested.");
      return;
    }
    this.api.save(
      toConnection(this.f),
      this.saving,
      tested
        ? ""
        : "It was saved without a passing test; use Test in the editor once the HSM is reachable.",
    );
  }
}
