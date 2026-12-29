import {
  ChangeDetectionStrategy,
  Component,
  computed,
  inject,
  signal,
} from "@angular/core";
import { FormsModule } from "@angular/forms";
import { RouterLink } from "@angular/router";

import { WizardShellComponent } from "../connections/wizard/wizard-shell.component";
import { BadgeComponent } from "../shared/ui/badge.component";
import { IconComponent } from "../shared/ui/icon.component";
import { SERVICES_FILE_NAME, saveBlob } from "./save-file";
import {
  ACTIONS,
  IMPORT_MAX_ENTRIES,
  IMPORT_STEPS,
  ImportAction,
  ImportResult,
  OnConflict,
  POLICIES,
  SAMPLE_FILE,
  actionInfo,
  checkFile,
  doneSentence,
  drift,
  driftLine,
  entryDetail,
  entryLabel,
  importError,
  planBlocker,
  planOfError,
  planSentence,
  shownEntries,
  sizeLabel,
  writeCount,
  writeSentence,
  written,
} from "./service-import.model";
import { ServicesService } from "./services.service";

/**
 * Import services from a file (/services/new/import, ADR-0022 Decision 58).
 * 1 choose the file and what happens to a name that is registered, 2 review
 * what the registry would do with every entry (a dry run), 3 import. Nothing
 * is written before Import, and Import writes all of the file or none of it.
 */
@Component({
  selector: "app-service-import",
  standalone: true,
  imports: [
    FormsModule,
    RouterLink,
    IconComponent,
    BadgeComponent,
    WizardShellComponent,
  ],
  styleUrls: [
    "../connections/wizard/wizard.scss",
    "./service-import.component.scss",
  ],
  changeDetection: ChangeDetectionStrategy.Eager,
  template: `
    <pp-wizard-shell
      icon="upload"
      subtitle="Register many systems at once from a file. The registry shows what it would do with every entry before anything is written."
      backLink="/services"
      backLabel="Services"
      [steps]="stepLabels"
      [step]="step()"
      [canNext]="canNext()"
      [nextBlockedHint]="blockedHint()"
      [locked]="phase() !== 'editing'"
      (stepChange)="go($event)"
    >
      <!-- 1: the file and the rule for registered names -->
      @if (step() === 1) {
        <section class="card">
          <h3>The services file</h3>
          <p class="muted">
            One JSON file with up to {{ maxEntries }} services: for each its
            name and the fields of the service form. It holds no address, no
            secret, no build and no connection; those stay where they are.
          </p>
          <input
            #file
            type="file"
            hidden
            accept=".json,application/json"
            aria-label="Services file"
            (change)="picked(file)"
          />
          <div
            class="drop"
            [class.drop--over]="dragging()"
            [class.drop--set]="!!text() && !check().problem"
            [class.drop--bad]="!!text() && !!check().problem"
            (dragover)="$event.preventDefault(); dragging.set(true)"
            (dragleave)="dragging.set(false)"
            (drop)="dropped($event)"
          >
            <span class="drop__icon"
              ><pp-icon name="upload" [size]="22"
            /></span>
            <span class="drop__main">
              @if (text()) {
                <strong>{{ fileName() }}</strong>
                @if (check().problem; as problem) {
                  <span class="bad" role="alert">{{ problem }}</span>
                } @else {
                  <span class="muted"
                    >{{ check().count }}
                    {{ check().count === 1 ? "service" : "services" }},
                    {{ size() }}. Next shows what the registry would do with
                    each.</span
                  >
                }
              } @else {
                <strong>Drop the file here</strong>
                <span class="muted"
                  >or choose it. It is read in this browser and sent to the
                  registry only when you press Next.</span
                >
              }
              @if (readError(); as err) {
                <span class="bad" role="alert">{{ err }}</span>
              }
            </span>
            <button type="button" class="btn" (click)="file.click()">
              {{ text() ? "Choose another file" : "Choose a file" }}
            </button>
          </div>
          <details>
            <summary class="muted">Or paste the file's text</summary>
            <label class="field">
              <textarea
                rows="8"
                class="mono"
                spellcheck="false"
                aria-label="The text of a services file"
                placeholder='{"kind": "payprobe.services", "version": 1, "services": [...]}'
                [ngModel]="pasted()"
                (ngModelChange)="paste($event)"
              ></textarea>
            </label>
          </details>
        </section>

        <section class="card">
          <h3>When a name is already registered</h3>
          <p class="muted">
            A registered service with the same fields as the file is left alone
            under every choice. The choice is for one that differs. You can
            change it on the next step, after you saw which ones differ.
          </p>
          <div class="choices choices--3" role="radiogroup">
            @for (p of policies; track p.key) {
              <button
                type="button"
                class="choice"
                role="radio"
                [class.choice--on]="policy() === p.key"
                [attr.aria-checked]="policy() === p.key"
                (click)="choose(p.key)"
              >
                <span class="choice__head">{{ p.title }}</span>
                <span class="muted">{{ p.consequence }}</span>
              </button>
            }
          </div>
          <p class="muted">
            An import never deletes a service: one the file leaves out stays
            registered.
          </p>
        </section>

        <details class="card">
          <summary>
            What the file looks like
            <small class="muted">and how to get one</small>
          </summary>
          <p class="muted">
            The quickest way to a correct file is to export the registry, edit
            the file, and import it here.
          </p>
          <div class="row">
            <button
              type="button"
              class="btn"
              [disabled]="exporting()"
              (click)="exportFile()"
            >
              <pp-icon name="download" [size]="14" /> Export the registry
            </button>
            @if (exportNote(); as note) {
              <span class="muted" role="status">{{ note }}</span>
            }
          </div>
          <pre class="sample"><code>{{ sample }}</code></pre>
          <ul class="rules muted">
            <li>
              <code>name</code> is the key: lower-case letters, digits and
              <code>-</code>, 2 to 63 characters. It never changes.
            </li>
            <li>
              Every other field is optional and has the meaning it has in the
              service form: <code>title</code>, <code>description</code>,
              <code>owner</code>, <code>contact</code>, <code>tier</code>,
              <code>lifecycle</code>, <code>tags</code>, <code>links</code>,
              <code>depends_on</code>.
            </li>
            <li>
              <code>depends_on</code> may name a service of the same file, in
              any order, or one that is registered.
            </li>
            <li>
              Any other key refuses the entry. A build is declared on the
              service page or by a pipeline; a connection is put into a service
              with Assign connections.
            </li>
          </ul>
        </details>
      }

      <!-- 2: the dry run -->
      @if (step() === 2) {
        <section class="card">
          <h3>What the registry would do</h3>
          @if (planning()) {
            <p class="muted" role="status">Reading {{ fileName() }}…</p>
          } @else if (planError()) {
            <div class="result result--bad" role="alert">
              <span>{{ planError() }}</span>
              <span class="spacer"></span>
              <button type="button" class="btn btn--sm" (click)="runPlan()">
                Try again
              </button>
            </div>
          } @else {
            @if (plan(); as p) {
              <p>
                {{ sentence() }}
                <span class="muted">Nothing is written yet.</span>
              </p>
              @if (staleNote(); as note) {
                <div class="result result--warn" role="status">
                  <pp-icon name="info" [size]="14" />
                  <span>{{ note }}</span>
                </div>
              }
              @if (blocker(); as why) {
                <div
                  class="result"
                  [class.result--bad]="p.blocked > 0"
                  [class.result--warn]="p.blocked === 0"
                  role="alert"
                >
                  <pp-icon name="alert-circle" [size]="14" />
                  <span>{{ why }}</span>
                  @if (!p.counts.invalid && p.counts.conflict) {
                    <span class="spacer"></span>
                    <button
                      type="button"
                      class="btn btn--sm"
                      (click)="choose('skip')"
                    >
                      Keep the registered
                    </button>
                    <button
                      type="button"
                      class="btn btn--sm"
                      (click)="choose('replace')"
                    >
                      Replace with the file
                    </button>
                  }
                </div>
              } @else {
                <div class="result result--ok" role="status">
                  <pp-icon name="check-circle" [size]="14" />
                  <span>Nothing stops this import.</span>
                </div>
              }

              <div class="row">
                <div class="chips" role="group" aria-label="Show entries">
                  <button
                    type="button"
                    class="chip"
                    [class.chip--on]="!shown()"
                    (click)="shown.set('')"
                  >
                    All <b>{{ p.total }}</b>
                  </button>
                  @for (a of actions; track a.key) {
                    <button
                      type="button"
                      class="chip"
                      [attr.data-tone]="a.tone"
                      [class.chip--on]="shown() === a.key"
                      [disabled]="!p.counts[a.key]"
                      [title]="a.hint"
                      (click)="shown.set(shown() === a.key ? '' : a.key)"
                    >
                      <pp-icon [name]="a.icon" [size]="12" /> {{ a.label }}
                      <b>{{ p.counts[a.key] }}</b>
                    </button>
                  }
                </div>
                <span class="spacer"></span>
                <input
                  type="search"
                  class="search"
                  placeholder="Filter by name or reason…"
                  aria-label="Filter the entries"
                  [ngModel]="query()"
                  (ngModelChange)="query.set($event)"
                />
              </div>

              <ul class="entries">
                @for (e of rows(); track e.index) {
                  <li class="entry" [attr.data-action]="e.action">
                    <span class="entry__badge">
                      <pp-badge
                        [tone]="info(e.action).tone"
                        [title]="info(e.action).hint"
                        >{{ info(e.action).label }}</pp-badge
                      >
                    </span>
                    <span class="entry__main">
                      <span class="entry__name">{{ labelOf(e) }}</span>
                      @for (line of detailOf(e); track line) {
                        <small
                          [class.bad]="e.action === 'invalid'"
                          [class.muted]="e.action !== 'invalid'"
                          >{{ line }}</small
                        >
                      }
                    </span>
                  </li>
                } @empty {
                  <li class="empty">No entry matches the filter.</li>
                }
              </ul>

              <div class="row">
                <span class="muted"
                  >For a registered name that differs:
                  <strong>{{ policyTitle() }}</strong
                  >.</span
                >
                @for (p2 of policies; track p2.key) {
                  @if (p2.key !== policy()) {
                    <button
                      type="button"
                      class="linkbtn"
                      (click)="choose(p2.key)"
                    >
                      {{ p2.title }}
                    </button>
                  }
                }
              </div>
            }
          }
        </section>
      }

      <!-- 3: import and result -->
      @if (step() === 3) {
        @if (phase() !== "done") {
          <section class="card">
            <h3>{{ phase() === "writing" ? "Importing…" : "Import" }}</h3>
            @if (plan(); as p) {
              <p>{{ writes() }}</p>
              <p class="muted">
                All of it is written or none of it. No build and no connection
                is touched. The registry reads the file again when you press
                Import. When a change since the review makes an entry a conflict
                or refuses it, the import stops and shows the new plan. Any
                other change gets your rule applied as the registry is then, and
                the result names what was handled differently.
              </p>
              <div class="row">
                <button
                  type="button"
                  class="btn btn--primary"
                  [disabled]="phase() === 'writing'"
                  (click)="apply()"
                >
                  <pp-icon name="upload" [size]="14" /> Import {{ count() }}
                  {{ count() === 1 ? "service" : "services" }}
                </button>
                <span class="muted">From {{ fileName() }}.</span>
              </div>
            }
            @if (applyError(); as err) {
              <div class="result result--bad" role="alert">
                <span>Nothing was written. {{ err }}</span>
              </div>
            }
          </section>
        } @else {
          @if (done(); as r) {
            <section class="card">
              <h3>Imported</h3>
              <div class="result result--ok" role="status">
                <pp-icon name="check-circle" [size]="16" />
                <span>{{ doneSentence() }}</span>
              </div>
              @if (drifted().length) {
                <div class="result result--warn" role="status">
                  <pp-icon name="info" [size]="14" />
                  <span>
                    The registry changed between the review and the import.
                    {{ drifted().length }}
                    {{ drifted().length === 1 ? "entry was" : "entries were" }}
                    handled differently than the review showed:
                  </span>
                </div>
                <ul class="rules muted">
                  @for (line of drifted(); track line) {
                    <li>{{ line }}</li>
                  }
                </ul>
              }
              @if (wrote().created.length) {
                <h4>Created</h4>
                <div class="names">
                  @for (n of wrote().created; track n) {
                    <a [routerLink]="['/services', n]">{{ n }}</a>
                  }
                </div>
              }
              @if (wrote().replaced.length) {
                <h4>Replaced</h4>
                <div class="names">
                  @for (n of wrote().replaced; track n) {
                    <a [routerLink]="['/services', n]">{{ n }}</a>
                  }
                </div>
              }
            </section>
            <section class="card">
              <h3>What next</h3>
              <div class="choices choices--3">
                <a
                  class="choice"
                  routerLink="/services"
                  [queryParams]="{ assign: 1 }"
                >
                  <span class="choice__head"
                    ><pp-icon name="plug" [size]="16" /> Assign
                    connections</span
                  >
                  <span class="muted"
                    >An imported service has no interface yet. Put each
                    connection into its service.</span
                  >
                </a>
                <a class="choice" routerLink="/services">
                  <span class="choice__head"
                    ><pp-icon name="layers" [size]="16" /> Open Services</span
                  >
                  <span class="muted"
                    >The list, with what covers every system and which one
                    nothing covers.</span
                  >
                </a>
                <button type="button" class="choice" (click)="again()">
                  <span class="choice__head"
                    ><pp-icon name="upload" [size]="16" /> Import another
                    file</span
                  >
                  <span class="muted"
                    >A registry larger than one file is imported in parts,
                    dependencies first.</span
                  >
                </button>
              </div>
            </section>
          }
        }
      }
    </pp-wizard-shell>
  `,
})
export class ServiceImportComponent {
  readonly svc = inject(ServicesService);

  readonly stepLabels = [...IMPORT_STEPS];
  readonly policies = POLICIES;
  readonly actions = ACTIONS;
  readonly maxEntries = IMPORT_MAX_ENTRIES;
  readonly sample = SAMPLE_FILE;
  readonly info = actionInfo;
  readonly labelOf = entryLabel;
  readonly detailOf = entryDetail;

  readonly step = signal(1);
  /** `editing` until Import is pressed; `done` once the registry wrote. */
  readonly phase = signal<"editing" | "writing" | "done">("editing");

  /** The file as text: what is sent, byte for byte. */
  readonly text = signal("");
  readonly fileName = signal("");
  private readonly bytes = signal(0);
  readonly pasted = signal("");
  readonly dragging = signal(false);
  readonly readError = signal("");
  readonly check = computed(() => checkFile(this.text(), this.bytes()));
  readonly size = computed(() => sizeLabel(this.bytes()));

  readonly policy = signal<OnConflict>("fail");
  readonly policyTitle = computed(
    () => POLICIES.find((p) => p.key === this.policy())?.title ?? "",
  );

  /** The registry's last dry run of this file under this policy. */
  readonly plan = signal<ImportResult | null>(null);
  readonly planning = signal(false);
  readonly planError = signal("");
  /** Set when Import was stopped because the registry changed. */
  readonly staleNote = signal("");
  readonly shown = signal<ImportAction | "">("");
  readonly query = signal("");

  readonly applyError = signal("");
  readonly done = signal<ImportResult | null>(null);

  readonly exporting = signal(false);
  readonly exportNote = signal("");

  readonly sentence = computed(() => {
    const p = this.plan();
    return p ? planSentence(p) : "";
  });
  readonly blocker = computed(() => planBlocker(this.plan()));
  readonly rows = computed(() => {
    const p = this.plan();
    return p ? shownEntries(p, this.shown(), this.query()) : [];
  });
  readonly count = computed(() => {
    const p = this.plan();
    return p ? writeCount(p) : 0;
  });
  readonly writes = computed(() => {
    const p = this.plan();
    return p ? writeSentence(p) : "";
  });
  readonly wrote = computed(() => {
    const r = this.done();
    return r ? written(r) : { created: [], replaced: [] };
  });
  readonly doneSentence = computed(() => {
    const r = this.done();
    return r ? doneSentence(r) : "";
  });
  /** What the write handled differently than the review showed. */
  readonly drifted = computed(() => {
    const r = this.done();
    return r ? drift(this.plan(), r).map(driftLine) : [];
  });

  readonly canNext = computed(() => {
    if (this.step() === 1) return !!this.text() && !this.check().problem;
    if (this.step() === 2)
      return !this.planning() && !this.planError() && !this.blocker();
    return false;
  });
  readonly blockedHint = computed(() => {
    if (this.step() === 1)
      return this.check().problem || "Choose a services file first.";
    if (this.planning()) return "The registry is reading the file.";
    return this.planError() || this.blocker();
  });

  // -- step 1 ----------------------------------------------------------------

  async picked(el: HTMLInputElement): Promise<void> {
    const file = el.files?.[0];
    el.value = ""; // the same file can be picked again
    if (file) await this.read(file);
  }

  async dropped(event: DragEvent): Promise<void> {
    event.preventDefault();
    this.dragging.set(false);
    const file = event.dataTransfer?.files?.[0];
    if (file) await this.read(file);
  }

  private async read(file: File): Promise<void> {
    this.readError.set("");
    try {
      this.take(await file.text(), file.name, file.size);
      this.pasted.set("");
    } catch {
      this.readError.set(`${file.name} could not be read.`);
    }
  }

  paste(value: string): void {
    this.pasted.set(value);
    this.readError.set("");
    this.take(value, "the pasted text", new Blob([value]).size);
  }

  /** A new text: whatever the registry said about the old one is gone. */
  private take(text: string, name: string, bytes: number): void {
    this.text.set(text);
    this.fileName.set(name);
    this.bytes.set(bytes);
    this.plan.set(null);
    this.planError.set("");
    this.staleNote.set("");
    this.applyError.set("");
    this.shown.set("");
    this.query.set("");
  }

  /** Another rule for registered names. On the review it is planned again. */
  choose(policy: OnConflict): void {
    if (this.policy() === policy) return;
    this.policy.set(policy);
    this.plan.set(null);
    this.staleNote.set("");
    if (this.step() === 2) this.runPlan();
  }

  exportFile(): void {
    this.exporting.set(true);
    this.exportNote.set("");
    this.svc.exportFile().subscribe({
      next: (blob) => {
        this.exporting.set(false);
        saveBlob(blob, SERVICES_FILE_NAME);
        this.exportNote.set(`Saved as ${SERVICES_FILE_NAME}.`);
      },
      error: (e) => {
        this.exporting.set(false);
        this.exportNote.set(
          e?.status === 404
            ? "This registry is older than the export (ADR-0022 phase 6)."
            : `The registry was not exported (HTTP ${e?.status ?? "?"}).`,
        );
      },
    });
  }

  // -- steps -----------------------------------------------------------------

  go(n: number): void {
    if (this.phase() !== "editing") return;
    this.step.set(n);
    this.applyError.set("");
    // the review always shows the registry as it is now
    if (n === 2) this.runPlan();
  }

  // -- step 2 ----------------------------------------------------------------

  /** Ask the registry what it would do (a dry run: nothing is written). */
  runPlan(): void {
    const text = this.text();
    const policy = this.policy();
    this.planning.set(true);
    this.planError.set("");
    this.svc.importFile(text, policy, false).subscribe({
      next: (r) => {
        if (this.text() !== text || this.policy() !== policy) return;
        this.planning.set(false);
        this.plan.set(r);
        const stillThere =
          this.shown() && r.counts[this.shown() as ImportAction];
        if (!stillThere) this.shown.set(r.blocked ? firstBlocked(r) : "");
      },
      error: (e) => {
        if (this.text() !== text || this.policy() !== policy) return;
        this.planning.set(false);
        this.plan.set(null);
        this.planError.set(importError(e));
      },
    });
  }

  // -- step 3 ----------------------------------------------------------------

  apply(): void {
    const text = this.text();
    this.phase.set("writing");
    this.applyError.set("");
    this.svc.importFile(text, this.policy(), true).subscribe({
      next: (r) => {
        if (!r.applied) {
          this.backToReview(r);
          return;
        }
        this.done.set(r);
        this.phase.set("done");
      },
      error: (e) => {
        const fresh = planOfError(e);
        if (fresh) {
          this.backToReview(fresh);
          return;
        }
        this.phase.set("editing");
        this.applyError.set(importError(e));
      },
    });
  }

  /** The registry changed between the review and Import: show its new plan. */
  private backToReview(fresh: ImportResult): void {
    this.phase.set("editing");
    this.plan.set({ ...fresh, dry_run: true });
    this.shown.set(fresh.blocked ? firstBlocked(fresh) : "");
    this.staleNote.set(
      "The registry changed since the review, so the import stopped and wrote nothing. This is the plan as it is now.",
    );
    this.step.set(2);
  }

  /** Start over with another file; the rule for registered names stays. */
  again(): void {
    this.take("", "", 0);
    this.pasted.set("");
    this.done.set(null);
    this.phase.set("editing");
    this.step.set(1);
  }
}

/** The action to show first when something stops the import. */
function firstBlocked(r: ImportResult): ImportAction {
  return r.counts.invalid ? "invalid" : "conflict";
}
