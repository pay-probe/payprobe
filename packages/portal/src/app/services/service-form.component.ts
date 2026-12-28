import {
  ChangeDetectionStrategy,
  Component,
  EventEmitter,
  Input,
  OnChanges,
  Output,
  inject,
  signal,
} from "@angular/core";
import { FormsModule } from "@angular/forms";

import { UiService } from "../shared/ui.service";
import { ButtonComponent } from "../shared/ui/button.component";
import { IconComponent } from "../shared/ui/icon.component";
import {
  DraftField,
  LIFECYCLES,
  LIMITS,
  ServiceDraft,
  ServiceRecord,
  TIERS,
  blankDraft,
  bodyOf,
  changedFields,
  draftOf,
  draftProblems,
  linkProblem,
  snapshot,
} from "./service.models";
import { ServicesService } from "./services.service";
import { SERVICES_STYLES } from "./services.styles";

/**
 * Edit one service record. The form knows the saved record and marks every
 * field that differs from it. A service is created in the wizard
 * (`service-wizard.component.ts`, ADR-0022 Decision 50), so the name here is
 * always the stored key and never changes.
 */
@Component({
  selector: "app-service-form",
  standalone: true,
  imports: [FormsModule, ButtonComponent, IconComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (draft(); as d) {
      <div class="form">
        <div class="grid2">
          <label class="fld" [class.fld--changed]="changed('title')">
            <span>Title</span>
            <input
              type="text"
              [(ngModel)]="d.title"
              placeholder="Card switch"
              [attr.maxlength]="limits.title"
            />
            <small>The display name. It can change later.</small>
          </label>
          <label class="fld" [class.fld--changed]="changed('name')">
            <span>Name</span>
            <input type="text" [ngModel]="d.name" disabled />
            <small>The key connections refer to. It never changes.</small>
          </label>
        </div>

        <div class="grid2">
          <label class="fld" [class.fld--changed]="changed('owner')">
            <span>Owner <small>(team)</small></span>
            <input
              type="text"
              [(ngModel)]="d.owner"
              list="svc-owners"
              placeholder="Acquiring"
              [attr.maxlength]="limits.owner"
            />
            <datalist id="svc-owners">
              @for (o of owners; track o) {
                <option [value]="o"></option>
              }
            </datalist>
            <small>Information only. It restricts nothing.</small>
          </label>
          <label class="fld" [class.fld--changed]="changed('contact')">
            <span>Contact <small>(optional)</small></span>
            <input
              type="text"
              [(ngModel)]="d.contact"
              placeholder="A channel, a queue, a rota name"
              [attr.maxlength]="limits.contact"
            />
          </label>
        </div>

        <div class="grid2">
          <label class="fld" [class.fld--changed]="changed('tier')">
            <span>Tier</span>
            <select [(ngModel)]="d.tier">
              @for (t of tiers; track t.value) {
                <option [value]="t.value">{{ t.label }}</option>
              }
            </select>
            <small>{{ hint(tiers, d.tier) }}</small>
          </label>
          <label class="fld" [class.fld--changed]="changed('lifecycle')">
            <span>Lifecycle</span>
            <select [(ngModel)]="d.lifecycle">
              @for (l of lifecycles; track l.value) {
                <option [value]="l.value">{{ l.label }}</option>
              }
            </select>
            <small>{{ hint(lifecycles, d.lifecycle) }}</small>
          </label>
        </div>

        <label class="fld block" [class.fld--changed]="changed('description')">
          <span
            >Description
            <small
              >{{ d.description.length }} / {{ limits.description }}</small
            ></span
          >
          <textarea
            [(ngModel)]="d.description"
            placeholder="What the system does and what breaks when it is down"
            [attr.maxlength]="limits.description"
          ></textarea>
        </label>

        <label class="fld block" [class.fld--changed]="changed('tags')">
          <span
            >Tags
            <small>(comma separated, {{ limits.tags }} at most)</small></span
          >
          <input type="text" [(ngModel)]="d.tags" placeholder="iso8583, core" />
        </label>

        <div class="fld block" [class.fld--changed]="changed('dependsOn')">
          <span>Depends on <small>the services this one calls</small></span>
          <div class="deps">
            @for (name of d.dependsOn; track name) {
              <span class="chip">
                {{ name }}
                <button
                  type="button"
                  class="iconbtn"
                  title="Remove"
                  (click)="removeDependency(d, name)"
                >
                  <pp-icon name="x" [size]="12" />
                </button>
              </span>
            } @empty {
              <span class="muted">None.</span>
            }
          </div>
          @if (candidates(d).length) {
            <select
              class="inline-input"
              [ngModel]="''"
              (ngModelChange)="addDependency(d, $event)"
              aria-label="Add a dependency"
            >
              <option value="">+ Add a registered service…</option>
              @for (name of candidates(d); track name) {
                <option [value]="name">{{ name }}</option>
              }
            </select>
          } @else if (!d.dependsOn.length) {
            <small>No other service is registered yet.</small>
          }
        </div>

        <div class="fld block" [class.fld--changed]="changed('links')">
          <span>Links <small>repository, runbook, dashboard</small></span>
          @for (l of d.links; track $index) {
            <div class="linkrow">
              <input
                type="text"
                [(ngModel)]="l.label"
                placeholder="Runbook"
                maxlength="80"
                aria-label="Link label"
              />
              <input
                type="text"
                [(ngModel)]="l.url"
                placeholder="https://wiki.example/runbooks/switch"
                maxlength="500"
                aria-label="Link URL"
              />
              <button
                type="button"
                class="iconbtn"
                title="Remove link"
                (click)="d.links.splice($index, 1)"
              >
                <pp-icon name="x" [size]="14" />
              </button>
            </div>
            @if (linkProblem(l); as p) {
              <small class="bad">{{ p }}</small>
            }
          }
          @if (d.links.length < limits.links) {
            <button type="button" class="linkbtn" (click)="addLink(d)">
              + Add a link
            </button>
          }
          <small
            >http and https only, without a user or password in the URL.</small
          >
        </div>

        @if (showProblems() && problems(d).length) {
          <ul class="problems">
            @for (p of problems(d); track p) {
              <li>{{ p }}</li>
            }
          </ul>
        }

        <div class="actions">
          <pp-button
            variant="primary"
            icon="check"
            [disabled]="saving()"
            (click)="save(d)"
            >Save</pp-button
          >
          <pp-button variant="ghost" (click)="cancelled.emit()"
            >Cancel</pp-button
          >
          @if (isDirty()) {
            <span class="unsaved" title="Unsaved changes">unsaved</span>
          }
          @if (changedCount()) {
            <span class="muted"
              >{{ changedCount() }} field(s) differ from the saved record.</span
            >
          }
        </div>
      </div>
    }
  `,
  styles: [
    SERVICES_STYLES,
    `
      .block {
        margin-bottom: 0.8rem;
      }
      .deps {
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        align-items: center;
      }
      .deps .iconbtn {
        padding: 0;
      }
      .linkrow {
        display: grid;
        grid-template-columns: minmax(120px, 1fr) 2fr auto;
        gap: 6px;
        align-items: center;
      }
      .bad {
        color: var(--color-danger, #c0504d) !important;
      }
    `,
  ],
})
export class ServiceFormComponent implements OnChanges {
  private readonly svc = inject(ServicesService);
  private readonly ui = inject(UiService);

  /** The record being edited. */
  @Input({ required: true }) record!: ServiceRecord;
  /** Owners already in the registry, offered while typing. */
  @Input() owners: string[] = [];
  /** Names of every registered service (the dependency picker). */
  @Input() serviceNames: string[] = [];
  @Output() readonly saved = new EventEmitter<string>();
  @Output() readonly cancelled = new EventEmitter<void>();

  readonly tiers = TIERS;
  readonly lifecycles = LIFECYCLES;
  readonly limits = LIMITS;
  readonly linkProblem = linkProblem;

  readonly draft = signal<ServiceDraft | null>(null);
  readonly saving = signal(false);
  readonly showProblems = signal(false);
  private baseline: ServiceDraft = blankDraft();

  ngOnChanges(): void {
    // a different record resets the form; owners and names may change under
    // an open form without touching what the user typed
    const key = this.record.name;
    if (this.draft() !== null && key === this.loadedKey) return;
    this.loadedKey = key;
    this.baseline = draftOf(this.record);
    this.draft.set(draftOf(this.record));
    this.showProblems.set(false);
  }
  private loadedKey = "";

  hint(
    list: readonly { value: string; hint: string }[],
    value: string,
  ): string {
    return list.find((x) => x.value === value)?.hint ?? "";
  }

  problems(d: ServiceDraft): string[] {
    return draftProblems(d, false, this.serviceNames);
  }

  isDirty(): boolean {
    return snapshot(this.draft()) !== snapshot(this.baseline);
  }

  changed(field: DraftField): boolean {
    const d = this.draft();
    return !!d && changedFields(d, this.baseline).has(field);
  }

  changedCount(): number {
    const d = this.draft();
    return d ? changedFields(d, this.baseline).size : 0;
  }

  /** Services that can still be added as a dependency. */
  candidates(d: ServiceDraft): string[] {
    return this.serviceNames.filter(
      (n) => n !== d.name && !d.dependsOn.includes(n),
    );
  }
  addDependency(d: ServiceDraft, name: string): void {
    if (name && !d.dependsOn.includes(name)) d.dependsOn.push(name);
  }
  removeDependency(d: ServiceDraft, name: string): void {
    d.dependsOn = d.dependsOn.filter((n) => n !== name);
  }
  addLink(d: ServiceDraft): void {
    d.links.push({ label: "", url: "" });
  }

  save(d: ServiceDraft): void {
    if (this.problems(d).length) {
      this.showProblems.set(true);
      return;
    }
    const name = d.name.trim();
    const body = bodyOf(d);
    this.saving.set(true);
    this.svc.save(name, body).subscribe({
      next: () => {
        this.saving.set(false);
        this.baseline = { ...d, links: d.links.map((l) => ({ ...l })) };
        this.ui.toast("success", `Saved "${name}".`);
        this.saved.emit(name);
      },
      error: (e) => {
        this.saving.set(false);
        this.ui.toast("error", describeError(e, "The service was not saved."));
      },
    });
  }
}

/** One sentence out of a FastAPI error body (a string, or a 422 list). */
export function describeError(e: unknown, fallback: string): string {
  const detail = (e as { error?: { detail?: unknown } })?.error?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && detail.length) {
    const first = detail[0] as { msg?: string; loc?: unknown[] };
    const where = Array.isArray(first.loc) ? first.loc.slice(1).join(".") : "";
    return [where, first.msg].filter(Boolean).join(": ") || fallback;
  }
  if (detail && typeof detail === "object") {
    const msg = (detail as { message?: string }).message;
    if (msg) return msg;
  }
  return fallback;
}
