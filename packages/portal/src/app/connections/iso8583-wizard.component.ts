import {
  ChangeDetectionStrategy,
  Component,
  OnInit,
  inject,
  signal,
} from "@angular/core";
import { FormsModule } from "@angular/forms";
import { Router } from "@angular/router";

import { MessageFormat } from "../constructor/scenario.models";
import { ScenarioApiService } from "../constructor/scenario-api.service";
import {
  FramingEditorComponent,
  framingSummary,
} from "../shared/framing-editor.component";
import { ServicesService } from "../services/services.service";
import { UiService } from "../shared/ui.service";
import { BadgeComponent } from "../shared/ui/badge.component";
import { IconComponent } from "../shared/ui/icon.component";
import { FramingPreset, HealthCheckMode } from "./connection.models";
import { ConnectionTestResult } from "./connections.service";
import {
  COMMON_PRESETS,
  FrameDetection,
  FrameMatch,
  IsoDirection,
  WIZARD_PRESETS,
  activePreset,
  addressProblems,
  blankIsoWizard,
  detectFraming,
  directionProblems,
  failureHint,
  formatProblems,
  frameSegments,
  framingFromMatch,
  presetFraming,
  sessionProblems,
  toConnection,
} from "./iso8583-wizard.model";
import { WizardProblemsComponent } from "./wizard/wizard-problems.component";
import { WizardSaveService } from "./wizard/wizard-save.service";
import { WizardShellComponent } from "./wizard/wizard-shell.component";
import {
  ClaimCheckResult,
  serviceFromUrl,
  slugName,
} from "./wizard/wizard.model";

/**
 * ISO 8583 over TCP connection wizard (/connections/new/iso8583, ADR-0017).
 *
 * 1 who connects + name, 2 address, 3 message format (dialect, framing
 * presets drawn as bytes, paste-a-frame detection, correlation), 4 session +
 * health, 5 prove it (outbound: a live test with the wire journal and a hint
 * naming the step to fix; inbound: the read-only claim check), 6 review +
 * save. Nothing is saved before step 6; the result is an ordinary connection.
 */
@Component({
  selector: "app-iso8583-wizard",
  standalone: true,
  imports: [
    FormsModule,
    IconComponent,
    BadgeComponent,
    FramingEditorComponent,
    WizardShellComponent,
    WizardProblemsComponent,
  ],
  templateUrl: "./iso8583-wizard.component.html",
  styleUrl: "./wizard/wizard.scss",
  changeDetection: ChangeDetectionStrategy.Eager,
})
export class Iso8583WizardComponent implements OnInit {
  private readonly api = inject(WizardSaveService);
  private readonly scenarioApi = inject(ScenarioApiService);
  private readonly ui = inject(UiService);
  /** Registered services, for the Service pick list (ADR-0022). */
  readonly services = inject(ServicesService);
  private readonly router = inject(Router);

  readonly stepLabels = [
    "Who connects",
    "Address",
    "Message format",
    "Session + health",
    "Prove it",
    "Review + save",
  ];
  readonly healthModes: {
    value: HealthCheckMode;
    label: string;
    hint: string;
  }[] = [
    {
      value: "probe",
      label: "Echo",
      hint: "Send the sign-on (or a default 0800 echo) and expect the host to answer.",
    },
    {
      value: "connect",
      label: "Connect only",
      hint: "Send nothing; healthy when the socket stays open. For hosts that do not echo 0800.",
    },
    {
      value: "message",
      label: "Your message",
      hint: "Send a message you define and expect an answer.",
    },
  ];

  readonly step = signal(1);
  readonly f = blankIsoWizard();
  readonly formats = signal<MessageFormat[]>([]);
  readonly testing = signal(false);
  /** Last live test (outbound); cleared by any change it depends on. */
  readonly test = signal<ConnectionTestResult | null>(null);
  /** Last claim check (inbound); cleared the same way. */
  readonly claims = signal<ClaimCheckResult | null>(null);
  readonly saving = signal(false);
  pasteHex = "";
  readonly detection = signal<FrameDetection | null>(null);
  readonly allPresets = signal(false);

  readonly slugName = slugName;
  readonly framingSummary = framingSummary;

  ngOnInit(): void {
    this.services.reload();
    this.api.reload(); // for the duplicate-name check
    this.f.service = serviceFromUrl(this.router.url) || this.f.service;
    this.scenarioApi.formats("iso8583").subscribe({
      next: (list) => this.formats.set(list),
      error: () => this.formats.set([]),
    });
  }

  // -- gates -----------------------------------------------------------------

  directionProblems(): string[] {
    return directionProblems(this.f, this.api.existingNames());
  }
  addressProblems(): string[] {
    return addressProblems(this.f);
  }
  formatProblems(): string[] {
    return formatProblems(this.f);
  }
  sessionProblems(): string[] {
    return sessionProblems(this.f);
  }
  inbound(): boolean {
    return this.f.direction === "inbound";
  }
  proven(): boolean {
    const c = this.claims();
    return this.inbound()
      ? !!c && !c.error && (c.ok || this.f.saveUntested)
      : this.test()?.ok === true || this.f.saveUntested;
  }

  canNext(): boolean {
    switch (this.step()) {
      case 1:
        return this.directionProblems().length === 0;
      case 2:
        return this.addressProblems().length === 0;
      case 3:
        return this.formatProblems().length === 0;
      case 4:
        return this.sessionProblems().length === 0;
      case 5:
        return this.proven();
      default:
        return false;
    }
  }
  blockedHint(): string {
    return this.step() === 5
      ? this.inbound()
        ? "Run the port check: it must pass, or tick 'save anyway'."
        : "Run the test, or tick 'save without a passing test'."
      : "Fix what the step lists first.";
  }

  go(n: number): void {
    if (n < this.step() || (n === this.step() + 1 && this.canNext()))
      this.step.set(n);
  }

  // -- edits -----------------------------------------------------------------

  setDirection(d: IsoDirection): void {
    if (this.f.direction === d) return;
    this.f.direction = d;
    if (d === "inbound" && !this.f.host.trim()) this.f.host = "0.0.0.0";
    if (d === "outbound" && this.f.host.trim() === "0.0.0.0") this.f.host = "";
    this.changed();
  }
  /** Anything the last test or claim check depended on changed. */
  changed(): void {
    this.test.set(null);
    this.claims.set(null);
    this.f.saveUntested = false;
  }

  // -- message format ----------------------------------------------------------

  formatOf(id: string): MessageFormat | undefined {
    return this.formats().find((x) => x.id === id);
  }
  active(): FramingPreset | null {
    return activePreset(this.f.framing);
  }
  visiblePresets() {
    if (this.allPresets()) return WIZARD_PRESETS;
    const act = this.active();
    return WIZARD_PRESETS.filter(
      (p) => COMMON_PRESETS.includes(p.name) || p.name === act,
    );
  }
  morePresets(): number {
    return WIZARD_PRESETS.length - this.visiblePresets().length;
  }
  segments(name: FramingPreset) {
    return frameSegments(presetFraming(name));
  }
  currentSegments() {
    return frameSegments(this.f.framing);
  }
  pickPreset(name: FramingPreset): void {
    this.f.framing = presetFraming(name);
    this.changed();
  }

  detect(): void {
    const d = detectFraming(this.pasteHex);
    this.detection.set(d);
    if (d.matches.length === 1) this.useMatch(d.matches[0]);
  }
  useMatch(m: FrameMatch): void {
    this.f.framing = framingFromMatch(m, this.pasteHex);
    this.changed();
  }
  matchUsed(m: FrameMatch): boolean {
    return this.active() === m.preset && !!this.f.framing.tpduBytes === m.tpdu;
  }

  // -- prove it ----------------------------------------------------------------

  runTest(): void {
    this.testing.set(true);
    this.api.test(toConnection(this.f)).subscribe((res) => {
      this.testing.set(false);
      this.test.set(res);
    });
  }
  runClaims(): void {
    this.testing.set(true);
    this.api.claimCheck(toConnection(this.f)).subscribe((res) => {
      this.testing.set(false);
      this.claims.set(res);
    });
  }
  hint() {
    const t = this.test();
    return t ? failureHint(t) : null;
  }
  /** Hex as spaced pairs, for the wire journal. */
  pairs(hex: string): string {
    return (hex.toUpperCase().match(/../g) ?? []).join(" ");
  }
  wireTone(dir: string): "success" | "info" | "danger" | "neutral" {
    return dir === "rx"
      ? "success"
      : dir === "tx"
        ? "info"
        : dir === "error"
          ? "danger"
          : "neutral";
  }

  // -- save --------------------------------------------------------------------

  save(): void {
    const problems = [
      ...this.directionProblems(),
      ...this.addressProblems(),
      ...this.formatProblems(),
      ...this.sessionProblems(),
    ];
    if (problems.length) {
      this.ui.toast("error", problems[0]);
      return;
    }
    if (!this.proven()) {
      this.ui.toast("error", this.blockedHint());
      return;
    }
    const note = this.inbound()
      ? this.claims()?.ok
        ? ""
        : "It was saved over a failed port check; free the port before starting a network on it."
      : this.test()?.ok
        ? ""
        : "It was saved without a passing test; use Test in the editor once the host is reachable.";
    this.api.save(toConnection(this.f), this.saving, note);
  }
}
