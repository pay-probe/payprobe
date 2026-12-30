import {
  ChangeDetectionStrategy,
  Component,
  computed,
  effect,
  inject,
  input,
  output,
  signal,
  untracked,
} from "@angular/core";
import { RouterLink } from "@angular/router";

import { IconComponent } from "../shared/ui/icon.component";
import { ServiceRunComponent } from "./service-run.component";
import {
  ImpactService,
  ServiceImpact,
  dependents,
  impactSentence,
  uncoveredDependents,
} from "./service.models";
import { ServicesService } from "./services.service";
import { SERVICES_STYLES } from "./services.styles";

/**
 * "This service changed, what do I run" (ADR-0022 Decisions 46, 47): the
 * services that depend on the open one, directly or through others, the
 * scenarios that cover any of them, and one control that runs them all.
 *
 * The page mounts it for a service that something depends on. The set is
 * read from the registry; the orchestrator reads it again when the run
 * starts.
 */
@Component({
  selector: "app-service-impact",
  standalone: true,
  imports: [RouterLink, IconComponent, ServiceRunComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="impact">
      <div class="impact__head">
        <pp-icon name="zap" [size]="15" />
        <strong>If this service changes</strong>
        <span class="spacer"></span>
        @if (impact(); as i) {
          <app-service-run
            [service]="service()"
            [label]="label()"
            [scenarios]="i.scenarios.length"
            [requests]="requestCount()"
            [unsupported]="unsupported()"
            [withDependents]="true"
            [dependents]="deps().length"
          />
        }
      </div>
      @if (impact(); as i) {
        <p class="impact__sum">{{ sentence() }}</p>
        <ol class="tree" aria-label="Services that depend on this one">
          @for (s of deps(); track s.name) {
            <li [style.padding-left.px]="(s.depth - 1) * 18">
              <pp-icon name="chevron-right" [size]="12" />
              <button
                class="chip"
                (click)="open.emit(s.name)"
                [title]="'Open ' + (s.title || s.name)"
              >
                {{ s.title || s.name }}
                @if (s.lifecycle !== "active") {
                  <em>{{ s.lifecycle }}</em>
                }
              </button>
              <small class="muted">
                {{ how(s) }}
              </small>
              <span class="spacer"></span>
              @if (s.scenarios) {
                <small
                  class="muted"
                  title="Requests and scenarios that cover this service"
                  >{{ s.scenarios }}
                  {{ s.scenarios === 1 ? "covers it" : "cover it" }}</small
                >
              } @else {
                <small
                  class="gap"
                  title="A change of the open service reaches this one, and no request or scenario covers it"
                  >nothing covers it</small
                >
              }
            </li>
          }
        </ol>
        @if (i.truncated) {
          <p class="muted note">
            More services depend on these, beyond {{ i.depth }} hops. They are
            not listed and not run.
          </p>
        }
        @if (uncovered().length) {
          <p class="note warn">
            <pp-icon name="alert-circle" [size]="13" />
            {{ uncovered().length }} of them
            {{ uncovered().length === 1 ? "has" : "have" }} no request and no
            scenario: a run with dependents says nothing about
            {{ uncoveredNames() }}.
          </p>
        }
        @if (viaCall(); as n) {
          <p class="muted note">
            {{ n }} of the scenarios reach these services only through a call
            node. Their result counts for these services only when the
            orchestrator wires sub-scenarios (off by default; see Settings,
            System).
          </p>
        }
        <details class="list">
          <summary>
            The {{ i.scenarios.length }} scenarios and requests of the run
          </summary>
          @for (s of i.scenarios; track s.id) {
            <div class="srow">
              <a
                class="link"
                [routerLink]="['/constructor', s.id]"
                title="Open the scenario"
                >{{ s.name }}</a
              >
              @if (s.request) {
                <span class="chip">request</span>
              }
              @if (s.via === "call") {
                <span class="chip chip--off">via call</span>
              }
              <span class="spacer"></span>
              <small class="muted">{{ s.services.join(", ") }}</small>
            </div>
          }
        </details>
      } @else if (error(); as e) {
        <p class="muted note">
          {{ e }}
          @if (!missing()) {
            <button class="linkbtn" (click)="load()">Try again</button>
          }
        </p>
      } @else {
        <p class="muted note">Loading…</p>
      }
    </div>
  `,
  styles: [
    SERVICES_STYLES,
    `
      .impact {
        margin-top: 0.7rem;
        padding: 0.75rem 0.9rem;
        border: 1px solid var(--color-border);
        border-radius: 10px;
        background: var(--color-bg-soft, transparent);
      }
      .impact__head {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 8px;
      }
      .impact__sum {
        margin: 0.45rem 0 0.5rem;
        font-size: 0.84rem;
      }
      .tree {
        list-style: none;
        margin: 0;
        padding: 0;
        display: flex;
        flex-direction: column;
        gap: 4px;
      }
      .tree li {
        display: flex;
        align-items: center;
        gap: 6px;
        font-size: 0.8rem;
      }
      .chip em {
        font-style: normal;
        color: var(--color-muted);
        font-size: 0.7rem;
      }
      .gap {
        color: var(--color-warning, #c78a2d);
        font-size: 0.74rem;
      }
      .note {
        margin: 0.5rem 0 0;
        font-size: 0.78rem;
        line-height: 1.45;
      }
      .warn {
        display: flex;
        gap: 6px;
        align-items: flex-start;
        color: var(--color-warning, #c78a2d);
      }
      .list {
        margin-top: 0.55rem;
        font-size: 0.8rem;
      }
      .list summary {
        cursor: pointer;
        color: var(--color-muted);
      }
      .srow {
        display: flex;
        align-items: center;
        gap: 6px;
        padding: 3px 0 3px 14px;
      }
    `,
  ],
})
export class ServiceImpactComponent {
  private readonly svc = inject(ServicesService);

  /** The service's name, as the registry stores it. */
  readonly service = input.required<string>();
  /** What the user calls it. */
  readonly label = input("");
  /** True when the orchestrator is older than run by service. */
  readonly unsupported = input(false);
  /** Changes when the page reloaded the service: read the impact again. */
  readonly revision = input<unknown>(null);
  /** A dependent was clicked: open that service. */
  readonly open = output<string>();

  readonly impact = signal<ServiceImpact | null>(null);
  readonly error = signal("");
  /** The registry has no impact route (it is older than the page). */
  readonly missing = signal(false);

  readonly deps = computed(() => {
    const i = this.impact();
    return i ? dependents(i) : [];
  });
  readonly sentence = computed(() => {
    const i = this.impact();
    return i ? impactSentence(i) : "";
  });
  readonly uncovered = computed(() => {
    const i = this.impact();
    return i ? uncoveredDependents(i) : [];
  });
  readonly uncoveredNames = computed(() =>
    this.uncovered()
      .map((s) => s.title || s.name)
      .join(", "),
  );
  readonly requestCount = computed(
    () => (this.impact()?.scenarios ?? []).filter((s) => s.request).length,
  );
  readonly viaCall = computed(
    () =>
      (this.impact()?.scenarios ?? []).filter((s) => s.via === "call").length,
  );

  constructor() {
    effect(() => {
      this.service();
      this.revision();
      untracked(() => this.load());
    });
  }

  how(s: ImpactService): string {
    return s.depth === 1 ? "calls it" : `through ${s.through}`;
  }

  load(): void {
    const name = this.service();
    this.error.set("");
    this.svc.impact(name).subscribe({
      next: (i) => {
        if (this.service() !== name) return;
        this.impact.set(i);
        this.missing.set(false);
      },
      error: (e) => {
        if (this.service() !== name) return;
        this.impact.set(null);
        this.missing.set(e?.status === 404);
        this.error.set(
          e?.status === 404
            ? "This registry is older than the page: it cannot list what a change reaches. Upgrade scenario-service."
            : e?.status === 0
              ? "The scenario service did not answer, so what a change reaches is not listed."
              : `What a change reaches could not be read (HTTP ${e?.status ?? "?"}).`,
        );
      },
    });
  }
}
