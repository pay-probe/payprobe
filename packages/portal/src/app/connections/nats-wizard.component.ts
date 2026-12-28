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
import { splitList } from "./connection.models";
import { ConnectionTestResult } from "./connections.service";
import {
  NatsAuthKind,
  NatsDirection,
  blankNatsWizard,
  directionProblems,
  serverProblems,
  serverUrls,
  subjectProblems,
  toConnection,
} from "./nats-wizard.model";
import { WizardProblemsComponent } from "./wizard/wizard-problems.component";
import { WizardSaveService } from "./wizard/wizard-save.service";
import { WizardShellComponent } from "./wizard/wizard-shell.component";
import {
  ClaimCheckResult,
  serviceFromUrl,
  slugName,
} from "./wizard/wizard.model";

/**
 * NATS connection wizard (/connections/new/nats, ADR-0017).
 * 1 what PayProbe does + name, 2 servers + auth with a required live test,
 * 3 subjects + queue group + message body (inbound: the read-only claim
 * check against the running responders), 4 review + save. JetStream is set
 * in the full editor afterwards: declaring it creates a stream.
 */
@Component({
  selector: "app-nats-wizard",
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
      icon="message"
      subtitle="Connect PayProbe to a NATS broker you run: publish and request from scenarios, or answer requests as a responder."
      [steps]="stepLabels"
      [step]="step()"
      [canNext]="canNext()"
      [nextBlockedHint]="blockedHint()"
      (stepChange)="go($event)"
    >
      @if (step() === 1) {
        <section class="card">
          <h3>What will PayProbe do on this broker?</h3>
          <div class="choices">
            <button
              type="button"
              class="choice"
              [class.choice--on]="f.direction === 'outbound'"
              (click)="setDirection('outbound')"
            >
              <span class="choice__head"
                ><pp-icon name="send" [size]="16" /> PayProbe sends</span
              >
              <span class="muted"
                >Scenario steps publish messages or send a request and wait for
                the reply. Load runs use the same connection.</span
              >
            </button>
            <button
              type="button"
              class="choice"
              [class.choice--on]="f.direction === 'inbound'"
              (click)="setDirection('inbound')"
            >
              <span class="choice__head"
                ><pp-icon name="server" [size]="16" /> PayProbe answers</span
              >
              <span class="muted"
                >A NATS responder simulator or a participant flow subscribes to
                your service's subjects and replies to each request.</span
              >
            </button>
          </div>
          <div class="grid2">
            <label class="field">
              <span>Name</span>
              <input
                type="text"
                [(ngModel)]="f.name"
                placeholder="e.g. nats_auth"
                autocomplete="off"
              />
              @if (f.name.trim()) {
                <small class="muted"
                  >Saved as <code>{{ slugName(f.name) }}</code
                  >.</small
                >
              }
            </label>
            <label class="field">
              <span>Description <small class="muted">(optional)</small></span>
              <input type="text" [(ngModel)]="f.description" />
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
          <pp-wizard-problems [problems]="directionProblems()" />
        </section>
      }

      @if (step() === 2) {
        <section class="card">
          <h3>Servers</h3>
          <label class="field">
            <span
              >Servers
              <small class="muted">(host:port or nats://host:port)</small></span
            >
            <textarea
              rows="2"
              [(ngModel)]="f.servers"
              (ngModelChange)="serversChanged()"
              placeholder="nats-1:4222, nats-2:4222"
            ></textarea>
            <small class="muted"
              >One reachable server is enough; the client learns the rest of the
              cluster from it.</small
            >
          </label>
          <h3>Authentication</h3>
          <div class="choices choices--4">
            @for (a of authKinds; track a.value) {
              <button
                type="button"
                class="choice choice--small"
                [class.choice--on]="f.authKind === a.value"
                (click)="f.authKind = a.value; serversChanged()"
              >
                <span class="choice__head">{{ a.label }}</span>
                <span class="muted">{{ a.hint }}</span>
              </button>
            }
          </div>
          @if (f.authKind !== "none") {
            <label class="field">
              <span>{{ authLabel() }}</span>
              <input
                [type]="f.authKind === 'creds' ? 'text' : 'password'"
                [(ngModel)]="f.authValue"
                (ngModelChange)="serversChanged()"
                autocomplete="new-password"
                [placeholder]="
                  f.authKind === 'creds' ? '/etc/nats/app.creds' : ''
                "
              />
              <small class="muted">{{
                f.authKind === "creds"
                  ? "A path on the orchestrator and worker hosts; the file itself is not uploaded."
                  : "Stored in the connection, encrypted at rest, listed masked in the Secrets Vault."
              }}</small>
            </label>
          }
          <div class="row">
            <button
              class="btn btn--primary"
              [disabled]="serverProblems().length > 0 || testing()"
              (click)="testServers()"
            >
              <pp-icon name="plug" [size]="14" />
              {{ testing() ? "Testing…" : "Test servers" }}
            </button>
            <span class="muted"
              >Connects and authenticates; subscribes to nothing, creates
              nothing.</span
            >
          </div>
          @if (serverTest(); as t) {
            <div
              class="result"
              [class.result--ok]="t.ok"
              [class.result--bad]="!t.ok"
            >
              <pp-badge [tone]="t.ok ? 'success' : 'danger'">{{
                t.ok ? "connected · " + t.latency_ms + " ms" : "not connected"
              }}</pp-badge>
              <span>{{ t.ok ? "" : t.error }}</span>
            </div>
            @if (!t.ok) {
              <ul class="hints">
                <li>
                  Refused or timed out: the address, the port (4222 by default)
                  or a firewall.
                </li>
                <li>
                  Authorization violation: the token, seed or creds file is
                  wrong, or not the method the server expects.
                </li>
              </ul>
            }
          }
          <pp-wizard-problems [problems]="serverProblems()" />
        </section>
      }

      @if (step() === 3) {
        <section class="card">
          <h3>Subjects</h3>
          @if (f.direction === "inbound") {
            <div class="grid2">
              <label class="field">
                <span>Subjects answered</span>
                <input
                  type="text"
                  [(ngModel)]="f.subjects"
                  (ngModelChange)="subjectsChanged()"
                  placeholder="auth.request, auth.reversal"
                />
                <small class="muted"
                  >Comma separated. <code>*</code> matches one token,
                  <code>&gt;</code> the rest.</small
                >
              </label>
              <label class="field">
                <span>Queue group <small class="muted">(optional)</small></span>
                <input
                  type="text"
                  [(ngModel)]="f.queueGroup"
                  (ngModelChange)="subjectsChanged()"
                  placeholder="issuers"
                />
                <small class="muted"
                  >Instances in one queue group share the messages. Without one,
                  every subscriber gets every message.</small
                >
              </label>
            </div>
          } @else {
            <label class="field">
              <span
                >Default subject <small class="muted">(optional)</small></span
              >
              <input
                type="text"
                [(ngModel)]="f.subject"
                (ngModelChange)="subjectsChanged()"
                placeholder="auth.request"
              />
              <small class="muted"
                >Where publish and request steps send when they name no subject.
                Leave empty to name the subject on every step.</small
              >
            </label>
          }
          <div class="grid2">
            <label class="field">
              <span>Message body</span>
              <select [(ngModel)]="f.codec" (ngModelChange)="subjectsChanged()">
                <option value="json">JSON</option>
                <option value="iso8583">ISO 8583</option>
                <option value="bytes">Raw bytes</option>
              </select>
            </label>
            <label class="field">
              <span>Request timeout (s)</span>
              <input
                type="number"
                min="0.1"
                step="0.5"
                [(ngModel)]="f.requestTimeoutSec"
              />
              <small class="muted"
                >How long a request waits for its reply.</small
              >
            </label>
          </div>

          @if (f.direction === "inbound") {
            <div class="row">
              <button
                class="btn btn--primary"
                [disabled]="subjectProblems().length > 0 || testing()"
                (click)="checkSubjects()"
              >
                <pp-icon name="shield" [size]="14" />
                {{ testing() ? "Checking…" : "Check the subjects" }}
              </button>
              <span class="muted"
                >Read-only: compares them with the NATS responders running now.
                Nothing subscribes.</span
              >
            </div>
            @if (claims(); as c) {
              @if (c.error) {
                <div class="result result--bad">{{ c.error }}</div>
              } @else {
                <table class="wire">
                  <tbody>
                    @for (r of c.checks; track r.check) {
                      <tr [class]="'claim--' + r.level">
                        <td>{{ r.check }}</td>
                        <td>
                          <pp-badge
                            [tone]="
                              r.level === 'ok'
                                ? 'success'
                                : r.level === 'warn'
                                  ? 'warning'
                                  : 'danger'
                            "
                            >{{ r.level }}</pp-badge
                          >
                          {{ r.detail }}
                        </td>
                      </tr>
                    }
                  </tbody>
                </table>
                @if (!c.ok) {
                  <label class="pick">
                    <input type="checkbox" [(ngModel)]="saveAnyway" />
                    Save anyway
                    <small class="muted"
                      >(you will stop the clashing responder first; a network
                      start that still clashes answers 409)</small
                    >
                  </label>
                }
              }
            }
          }
          <pp-wizard-problems [problems]="subjectProblems()" />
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
            <dt>PayProbe</dt>
            <dd>
              {{
                f.direction === "inbound"
                  ? "answers (responder simulator or participant flow)"
                  : "sends (scenario steps and load runs)"
              }}
            </dd>
            <dt>Servers</dt>
            <dd>
              @for (s of urls(); track s; let last = $last) {
                <code>{{ s }}</code
                >{{ last ? "" : ", " }}
              }
            </dd>
            <dt>Auth</dt>
            <dd>
              {{ f.authKind === "none" ? "none" : f.authKind + " (set)" }}
            </dd>
            @if (f.direction === "inbound") {
              <dt>Subjects</dt>
              <dd>
                {{ subjectList().join(", ") }}
                <span class="muted">
                  ·
                  {{
                    f.queueGroup.trim()
                      ? "queue group " + f.queueGroup.trim()
                      : "no queue group"
                  }}</span
                >
              </dd>
            } @else {
              <dt>Default subject</dt>
              <dd>{{ f.subject.trim() || "none: each step names one" }}</dd>
            }
            <dt>Message body</dt>
            <dd>{{ f.codec }} · request timeout {{ f.requestTimeoutSec }} s</dd>
          </dl>
          <p class="muted">
            JetStream (a stream and a durable consumer) is set in the full
            editor after saving: declaring it creates the stream on the broker.
          </p>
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
            <span class="muted">You land in the full editor.</span>
          </div>
        </section>
      }
    </pp-wizard-shell>
  `,
})
export class NatsWizardComponent implements OnInit {
  private readonly api = inject(WizardSaveService);
  private readonly ui = inject(UiService);
  /** Registered services, for the Service pick list (ADR-0022). */
  readonly services = inject(ServicesService);
  private readonly router = inject(Router);

  readonly stepLabels = [
    "What PayProbe does",
    "Servers + auth",
    "Subjects",
    "Review + save",
  ];
  readonly authKinds: { value: NatsAuthKind; label: string; hint: string }[] = [
    {
      value: "none",
      label: "None",
      hint: "An open broker on a trusted network.",
    },
    { value: "token", label: "Token", hint: "One shared secret string." },
    { value: "nkey", label: "NKey", hint: "An NKey seed (SU…)." },
    {
      value: "creds",
      label: "Creds file",
      hint: "A JWT + NKey .creds file on the hosts.",
    },
  ];
  readonly step = signal(1);
  readonly f = blankNatsWizard();
  readonly testing = signal(false);
  readonly serverTest = signal<ConnectionTestResult | null>(null);
  readonly claims = signal<ClaimCheckResult | null>(null);
  /** Save although the subject check found a clash (ticked on purpose). */
  saveAnyway = false;
  readonly saving = signal(false);
  readonly slugName = slugName;

  ngOnInit(): void {
    this.services.reload();
    this.api.reload();
    this.f.service = serviceFromUrl(this.router.url) || this.f.service;
  }

  directionProblems(): string[] {
    return directionProblems(this.f, this.api.existingNames());
  }
  serverProblems(): string[] {
    return serverProblems(this.f);
  }
  subjectProblems(): string[] {
    return subjectProblems(this.f);
  }

  canNext(): boolean {
    switch (this.step()) {
      case 1:
        return this.directionProblems().length === 0;
      case 2:
        return (
          this.serverProblems().length === 0 && this.serverTest()?.ok === true
        );
      case 3:
        return (
          this.subjectProblems().length === 0 &&
          (this.f.direction !== "inbound" || this.claimPassed())
        );
      default:
        return false;
    }
  }
  blockedHint(): string {
    if (this.step() === 2) return "Test the servers first.";
    if (this.step() === 3 && this.f.direction === "inbound")
      return "Run the subject check: it must pass, or tick 'save anyway'.";
    return "Fix what the step lists first.";
  }
  /** The subject check ran, and passed or was overridden on purpose. */
  claimPassed(): boolean {
    const c = this.claims();
    return !!c && !c.error && (c.ok || this.saveAnyway);
  }
  go(n: number): void {
    if (n < this.step() || (n === this.step() + 1 && this.canNext()))
      this.step.set(n);
  }

  setDirection(d: NatsDirection): void {
    if (this.f.direction === d) return;
    this.f.direction = d;
    this.claims.set(null);
    this.saveAnyway = false;
  }
  serversChanged(): void {
    this.serverTest.set(null);
    this.claims.set(null);
    this.saveAnyway = false;
  }
  subjectsChanged(): void {
    this.claims.set(null);
    this.saveAnyway = false;
  }
  authLabel(): string {
    return this.f.authKind === "token"
      ? "Token"
      : this.f.authKind === "nkey"
        ? "NKey seed"
        : ".creds file path";
  }
  urls(): string[] {
    return serverUrls(this.f.servers);
  }
  subjectList(): string[] {
    return splitList(this.f.subjects);
  }

  testServers(): void {
    this.testing.set(true);
    this.api.test(toConnection(this.f, false)).subscribe((res) => {
      this.testing.set(false);
      this.serverTest.set(res);
    });
  }
  checkSubjects(): void {
    this.testing.set(true);
    this.api.claimCheck(toConnection(this.f)).subscribe((res) => {
      this.testing.set(false);
      this.claims.set(res);
    });
  }

  save(): void {
    const problems = [
      ...this.directionProblems(),
      ...this.serverProblems(),
      ...this.subjectProblems(),
    ];
    if (problems.length) {
      this.ui.toast("error", problems[0]);
      return;
    }
    const overridden =
      this.f.direction === "inbound" && this.claims()?.ok !== true;
    this.api.save(
      toConnection(this.f),
      this.saving,
      overridden
        ? "It was saved over a failed subject check; stop the clashing responder before starting a network on it."
        : "",
    );
  }
}
