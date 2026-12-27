import { ChangeDetectionStrategy, Component, Input } from "@angular/core";
import { RouterLink } from "@angular/router";

import { AgChipComponent } from "../agents/chip.component";
import { IconComponent } from "../shared/ui/icon.component";
import {
  ChipMeta,
  Overview,
  OverviewEnvironment,
  ago,
  classMeta,
  readiness,
  runMeta,
  tabLink,
  when,
} from "./security.model";
import { SECURITY_STYLES } from "./security.styles";

/**
 * Overview: every environment of the registry with its class, its records
 * and its last security run. It shows what the module holds and makes no
 * call of its own.
 */
@Component({
  selector: "app-security-overview",
  standalone: true,
  imports: [RouterLink, IconComponent, AgChipComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (overview; as o) {
      @if (o.registry_error) {
        <p class="note note--bad" role="status">
          <pp-icon name="alert-circle" [size]="14" />
          <span
            >The environments cannot be listed: {{ o.registry_error }}. Records
            and the audit are still shown on their tabs.</span
          >
        </p>
      }
      @if (o.environments.length) {
        <div class="grid">
          <table>
            <thead>
              <tr>
                <th>Environment</th>
                <th>Class</th>
                <th>Authorisations</th>
                <th>Findings</th>
                <th>Last security run</th>
                <th>Can a run start?</th>
              </tr>
            </thead>
            <tbody>
              @for (e of o.environments; track e.name) {
                <tr>
                  <td>
                    <span class="name">{{ e.label }}</span>
                    @if (e.label !== e.name) {
                      <span class="sub mono">{{ e.name }}</span>
                    }
                    @if (e.description) {
                      <span class="sub">{{ e.description }}</span>
                    }
                  </td>
                  <td>
                    <app-ag-chip
                      [tone]="cls(e).tone"
                      [icon]="cls(e).icon"
                      [hint]="cls(e).hint"
                      >{{ cls(e).label }}</app-ag-chip
                    >
                    @if (e.stale) {
                      <span class="sub"
                        >Classified before by {{ e.by }}. The environment was
                        made again since, so that no longer counts.</span
                      >
                    } @else if (e.by) {
                      <span class="sub" [title]="date(e.at)"
                        >by {{ e.by }}, {{ rel(e.at) }}</span
                      >
                    }
                  </td>
                  <td>
                    <a
                      [routerLink]="recordsLink"
                      [queryParams]="{ env: e.name }"
                      >{{ e.records.valid }} valid</a
                    >
                    @if (e.records.draft) {
                      <span class="sub"
                        >{{ e.records.draft }}
                        {{
                          e.records.draft === 1 ? "draft waits" : "drafts wait"
                        }}
                        for approval</span
                      >
                    }
                  </td>
                  <td>
                    @if (
                      e.findings &&
                      (e.findings.open ||
                        e.findings.fixed ||
                        e.findings.accepted)
                    ) {
                      @if (e.findings.open) {
                        <a
                          [routerLink]="findingsLink"
                          [queryParams]="{ env: e.name }"
                        >
                          <app-ag-chip tone="danger" icon="alert-circle"
                            >{{ e.findings.open }} open</app-ag-chip
                          >
                        </a>
                      } @else {
                        <app-ag-chip tone="success" icon="check"
                          >clear</app-ag-chip
                        >
                      }
                      <span class="sub"
                        >{{ e.findings.fixed }} fixed,
                        {{ e.findings.accepted }} accepted</span
                      >
                    } @else {
                      <span class="muted">—</span>
                    }
                  </td>
                  <td>
                    @if (e.last_run; as r) {
                      <app-ag-chip
                        [tone]="run(r.status).tone"
                        [icon]="run(r.status).icon"
                        [hint]="run(r.status).hint"
                        [pulse]="r.status === 'running'"
                        >{{ run(r.status).label }}</app-ag-chip
                      >
                      <span class="sub" [title]="date(r.started_at)"
                        >{{ r.started_by }}, {{ rel(r.started_at) }}</span
                      >
                      @if (r.stop_reason) {
                        <span class="sub">Reason: {{ r.stop_reason }}</span>
                      }
                    } @else {
                      <span class="muted">None yet</span>
                    }
                  </td>
                  <td>
                    <app-ag-chip
                      [tone]="ready(e).tone"
                      [icon]="ready(e).icon"
                      [hint]="ready(e).hint"
                      >{{ ready(e).label }}</app-ag-chip
                    >
                    <span class="sub">{{ ready(e).hint }}</span>
                  </td>
                </tr>
              }
            </tbody>
          </table>
        </div>
        <p class="note">
          <pp-icon name="info" [size]="14" />
          <span
            >The class of an environment is set by an admin on the
            <a routerLink="/environments">Environments</a> page. This page lists
            the registry and probes no host.</span
          >
        </p>
      } @else if (!o.registry_error) {
        <div class="empty">
          <strong>No environments yet.</strong>
          Create one on the
          <a routerLink="/environments">Environments</a> page. An admin then
          says that it is a test environment. Until then nothing can be
          attacked.
        </div>
      }
    }
  `,
  styles: [
    SECURITY_STYLES,
    `
      :host {
        display: flex;
        flex-direction: column;
        gap: 12px;
      }
      td:last-child {
        max-width: 320px;
      }
    `,
  ],
})
export class SecurityOverviewComponent {
  @Input() overview: Overview | null = null;
  /** The page clock, so "3 min ago" moves with the poll. */
  @Input() now = Date.now();

  readonly recordsLink = tabLink("authorisations");
  readonly findingsLink = tabLink("findings");

  cls(e: OverviewEnvironment): ChipMeta {
    return classMeta(e.classification);
  }
  run(status: string): ChipMeta {
    return runMeta(status);
  }
  ready(e: OverviewEnvironment): ChipMeta {
    return readiness(e, this.overview?.stopped ?? null);
  }
  rel(iso: string | null | undefined): string {
    return ago(iso, this.now);
  }
  date(iso: string | null | undefined): string {
    return when(iso);
  }
}
