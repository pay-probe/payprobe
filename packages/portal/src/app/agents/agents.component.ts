import { CommonModule } from "@angular/common";
import {
  ChangeDetectionStrategy,
  Component,
  DestroyRef,
  OnDestroy,
  OnInit,
  computed,
  inject,
  signal,
} from "@angular/core";
import { takeUntilDestroyed } from "@angular/core/rxjs-interop";
import { FormsModule } from "@angular/forms";
import { ActivatedRoute, Router, RouterLink } from "@angular/router";
import { combineLatest, debounceTime } from "rxjs";

import { AuthService } from "../auth/auth.service";
import {
  AgentHubApiService,
  AgentSpec,
  DefinitionDetail,
  DefinitionSummary,
  HeartbeatSummary,
  PauseState,
  RegistryCatalog,
  RegistryKind,
  RunSummary,
  VersionDetail,
  VersionSummary,
  WorkflowSpec,
  problemsOf,
} from "../shared/agent-hub-api.service";
import { PagePoll, PollHealth } from "../shared/poll-health";
import { RuntimeConfigService } from "../shared/runtime-config.service";
import { UiService } from "../shared/ui.service";
import { IconComponent } from "../shared/ui/icon.component";
import { PageHeaderComponent } from "../shared/ui/page-header.component";
import { StaleChipComponent } from "../shared/ui/stale-chip.component";
import { AgentsActivityComponent } from "./activity.component";
import { AgentsGuideComponent } from "./agents-guide.component";
import {
  AgentsTab,
  DEFINITION_STATUS_META,
  MODE_META,
  TAB_META,
  TAB_ORDER,
  VERSION_STATUS_META,
  activityByName,
  ago,
  hasWaitingDraft,
  isProblem,
  tabLink,
  tabOf,
} from "./agents.model";
import { TEMPLATES } from "./agents.templates";
import { ApprovalsInboxComponent } from "./approvals-inbox.component";
import { AgChipComponent } from "./chip.component";
import { DefinitionListComponent } from "./definition-list.component";
import { AgentHeartbeatsComponent } from "./heartbeats.component";
import { SpecGlanceComponent } from "./spec-glance.component";
import { WorkflowRunsComponent } from "./workflow-runs.component";

const POLL_MS = 15_000;
/** Rows of each kind the one page poll asks for (cards and the Activity tab). */
const ACTIVITY_LIMIT = 100;

/**
 * Agents: the agent-hub registry and what it is doing (ADR-0010, ADR-0020).
 *
 * Four tabs, each a deep link (`/agents`, `/agents/workflows`,
 * `/agents/approvals`, `/agents/activity`; the selection is `?sel=<name>`):
 * who the agents are, what the workflows do, what waits for a human, what ran.
 * Definitions are versioned: drafts are editable JSON, published versions are
 * immutable, one version is active. Validation is the server's; this page
 * shows its problems list verbatim and never re-implements a rule.
 *
 * One poll (PagePoll + PollHealth) feeds every tab, so a dead agent-hub is
 * never mistaken for an empty registry and no card makes a call of its own.
 */
@Component({
  selector: "app-agents",
  standalone: true,
  imports: [
    CommonModule,
    FormsModule,
    RouterLink,
    PageHeaderComponent,
    StaleChipComponent,
    IconComponent,
    AgChipComponent,
    DefinitionListComponent,
    SpecGlanceComponent,
    AgentsActivityComponent,
    AgentsGuideComponent,
    AgentHeartbeatsComponent,
    ApprovalsInboxComponent,
    WorkflowRunsComponent,
  ],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="ag">
      <pp-page-header>
        <div subtitle>
          <span class="muted"
            >Agents and workflows: versioned, validated, gated by a human</span
          >
          <pp-stale-chip [health]="health" />
        </div>
        @if (pause(); as p) {
          <button
            class="btn"
            [class.btn--danger]="!p.paused"
            [class.btn--primary]="p.paused"
            [disabled]="!isAdmin()"
            [title]="
              !isAdmin()
                ? 'Only an admin can pause or resume agents'
                : p.paused
                  ? 'Let agents wake and workflows continue again'
                  : 'Stop every agent before its next LLM or tool call'
            "
            (click)="togglePause()"
          >
            <pp-icon [name]="p.paused ? 'play' : 'pause'" [size]="14" />
            {{ p.paused ? "Resume agents" : "Pause agents" }}
          </button>
        }
        @if (listTab()) {
          <button
            class="btn btn--primary"
            [disabled]="!isAdmin() || unreachable()"
            [title]="isAdmin() ? '' : 'Only an admin can create a ' + kind()"
            (click)="startNew()"
          >
            <pp-icon name="plus" [size]="14" /> New {{ kind() }}
          </button>
        }
      </pp-page-header>

      <div class="ag__body">
        <!-- ------------------------------------------------ the four jobs -->
        <nav class="jobs" aria-label="Agents sections">
          @for (t of tabs(); track t.key) {
            <a
              class="job"
              [class.job--on]="tab() === t.key"
              [class.job--alert]="t.alert"
              [routerLink]="t.link"
              [attr.aria-current]="tab() === t.key ? 'page' : null"
            >
              <span class="job__ico"
                ><pp-icon [name]="t.icon" [size]="18"
              /></span>
              <span class="job__txt">
                <span class="job__top">
                  <span class="job__label">{{ t.label }}</span>
                  <span class="job__num"
                    ><strong>{{ t.value }}</strong> {{ t.unit }}</span
                  >
                </span>
                <span class="job__what">{{ t.what }}</span>
                @if (t.sub) {
                  <span class="job__sub">{{ t.sub }}</span>
                }
              </span>
            </a>
          }
        </nav>

        @if (pause(); as p) {
          @if (p.paused) {
            <div class="banner banner--warn" role="status">
              <pp-icon name="pause" [size]="16" />
              <div>
                <strong>All agents are paused.</strong>
                Paused by {{ p.by || "unknown" }}
                @if (p.at) {
                  {{ rel(p.at) }}.
                }
                Nothing is scheduled, no trigger starts a workflow, and a
                running heartbeat stops before its next LLM or tool call.
              </div>
              <button
                class="btn btn--primary"
                [disabled]="!isAdmin()"
                (click)="togglePause()"
              >
                Resume agents
              </button>
            </div>
          }
        }

        @if (pendingApprovals() && tab() !== "approvals") {
          <div class="banner banner--warn" role="status">
            <pp-icon name="inbox" [size]="16" />
            <div>
              <strong
                >{{ pendingApprovals() }} workflow
                {{ pendingApprovals() === 1 ? "run waits" : "runs wait" }} for a
                human.</strong
              >
              The run stays parked until someone with the gate's role approves
              or rejects it.
            </div>
            <a class="btn btn--primary" [routerLink]="link('approvals')"
              >Open approvals</a
            >
          </div>
        }

        @if (unreachable()) {
          <div class="banner banner--warn">
            <pp-icon name="alert-circle" [size]="16" />
            <div>
              <strong>agent-hub is not reachable</strong> at
              <code>{{ base() }}</code
              >. It is an optional service: deploy it (compose service
              <code>agent-hub</code>, port 8600) or point the portal at it under
              Settings, Endpoints.
            </div>
          </div>
        }

        <!-- ------------------------------------------------ approvals -->
        @if (tab() === "approvals" && !unreachable()) {
          <app-approvals-inbox
            [isAdmin]="isAdmin()"
            (pending)="setPending($event)"
          />
          <app-agents-guide topic="approvals" />
        }

        <!-- ------------------------------------------------ activity -->
        @if (tab() === "activity" && !unreachable()) {
          <app-agents-activity
            [heartbeats]="heartbeats()"
            [runs]="runs()"
            [known]="activityKnown()"
            [now]="now()"
            [limit]="activityLimit"
            (open)="openFromActivity($event)"
          />
        }

        <!-- ------------------------------------------------ registry -->
        @if (listTab() && !unreachable()) {
          <div class="cols">
            <app-definition-list
              class="list"
              [kind]="kind()"
              [items]="items()"
              [selected]="selectedName()"
              [loading]="loading()"
              [activity]="activity()"
              [activityKnown]="activityKnown()"
              [catalog]="catalog()"
              [now]="now()"
              (pick)="select($event)"
            />

            <section class="detail">
              @if (creating()) {
                <div class="head">
                  <span class="head__tile"
                    ><pp-icon
                      [name]="kind() === 'agent' ? 'bot' : 'branch'"
                      [size]="20"
                  /></span>
                  <div class="head__txt">
                    <h2>New {{ kind() }}</h2>
                    <div class="muted">
                      It is created as draft v1. A draft cannot run: validate
                      it, then publish it.
                    </div>
                  </div>
                </div>
                <ol class="flowline" aria-label="How a definition goes live">
                  <li class="on">1. Create the draft</li>
                  <li>2. Validate</li>
                  <li>3. Publish: it becomes the active version</li>
                </ol>
                <div class="grid">
                  <label class="f"
                    ><span>Name (lowercase letters, digits, dashes)</span
                    ><input
                      [(ngModel)]="newName"
                      [placeholder]="
                        kind() === 'agent' ? 'failure-triage' : 'nightly-check'
                      "
                  /></label>
                  <label class="f"
                    ><span>Owner (team or person)</span
                    ><input [(ngModel)]="newOwner" placeholder="qa"
                  /></label>
                  <label class="f f--wide">
                    <span>Start from</span>
                    <select
                      [ngModel]="templateKey()"
                      (ngModelChange)="pickTemplate($event)"
                    >
                      @for (t of templates(); track t.key) {
                        <option [value]="t.key">{{ t.label }}</option>
                      }
                    </select>
                    <span class="muted">{{ templateWhat() }}</span>
                  </label>
                </div>
                <label class="f f--wide">
                  <span>Spec (JSON)</span>
                  <textarea
                    class="mono"
                    rows="18"
                    [(ngModel)]="editorText"
                    spellcheck="false"
                  ></textarea>
                </label>
                <div class="actions">
                  <button class="btn btn--primary" (click)="create()">
                    Create draft
                  </button>
                  <button class="btn" (click)="creating.set(false)">
                    Cancel
                  </button>
                </div>
                <ng-container *ngTemplateOutlet="problemsTpl" />
              } @else if (detail(); as d) {
                <!-- headline facts -->
                <div class="head">
                  <span
                    class="head__tile"
                    [class]="
                      'head__tile tile--' + (headMode()?.tone ?? 'brand')
                    "
                    ><pp-icon
                      [name]="
                        headMode()?.icon ??
                        (kind() === 'agent' ? 'bot' : 'branch')
                      "
                      [size]="20"
                  /></span>
                  <div class="head__txt">
                    <div class="head__row">
                      <h2 class="mono">{{ d.name }}</h2>
                      <app-ag-chip
                        [tone]="defStatus(d).tone"
                        [icon]="defStatus(d).icon"
                        [hint]="defStatus(d).hint"
                        >{{ defStatus(d).label }}</app-ag-chip
                      >
                      @if (headMode(); as m) {
                        <app-ag-chip
                          [tone]="m.tone"
                          [icon]="m.icon"
                          [hint]="m.hint"
                          >{{ m.label }}</app-ag-chip
                        >
                      }
                      @if (d.builtin) {
                        <app-ag-chip
                          tone="neutral"
                          icon="lock"
                          hint="Seeded with the platform. It cannot be retired; publish a new version to change it."
                          >builtin</app-ag-chip
                        >
                      }
                    </div>
                    <div class="muted">{{ headline(d) }}</div>
                  </div>
                  <div class="actions">
                    <button
                      class="btn"
                      [disabled]="!isAdmin() || d.status === 'retired'"
                      (click)="newDraft(d)"
                      title="Copy the active (or latest) spec into a new draft version"
                    >
                      <pp-icon name="copy" [size]="14" /> New draft
                    </button>
                    <button
                      class="btn btn--danger"
                      [disabled]="
                        !isAdmin() || d.builtin || d.status === 'retired'
                      "
                      [title]="
                        d.builtin
                          ? 'A builtin cannot be retired'
                          : 'No new run resolves it and no version can be added'
                      "
                      (click)="retire(d)"
                    >
                      Retire
                    </button>
                  </div>
                </div>

                @if (waitingDraft(d); as w) {
                  <div class="banner banner--warn">
                    <pp-icon name="pencil" [size]="16" />
                    <div>
                      <strong>Draft v{{ w.version }} is not published.</strong>
                      @if (d.active_version) {
                        v{{ d.active_version }} is what runs today.
                      } @else {
                        Nothing is published, so this {{ kind() }} cannot run.
                      }
                    </div>
                    @if (selectedVersion() !== w.version) {
                      <button class="btn" (click)="openVersion(w, true)">
                        Open draft v{{ w.version }}
                      </button>
                    }
                  </div>
                }

                <!-- at a glance -->
                <details class="fold" open>
                  <summary>
                    <pp-icon name="eye" [size]="14" /> At a glance
                    @if (version(); as v) {
                      <span class="fold__sum"
                        >v{{ v.version }} · {{ v.status }}</span
                      >
                    }
                  </summary>
                  <app-spec-glance
                    [kind]="kind()"
                    [spec]="version()?.spec ?? d.spec"
                    [catalog]="catalog()"
                  />
                </details>

                <!-- versions -->
                <details class="fold" [open]="d.versions.length > 1">
                  <summary>
                    <pp-icon name="layers" [size]="14" /> Versions
                    <span class="fold__sum">{{ versionsLine(d) }}</span>
                  </summary>
                  <table class="versions">
                    <thead>
                      <tr>
                        <th>version</th>
                        <th>status</th>
                        <th>hash</th>
                        <th>created</th>
                        <th>published</th>
                        <th></th>
                      </tr>
                    </thead>
                    <tbody>
                      @for (v of d.versions; track v.version) {
                        <tr [class.selected]="v.version === selectedVersion()">
                          <td class="mono">v{{ v.version }}</td>
                          <td>
                            <app-ag-chip
                              [tone]="verStatus(v).tone"
                              [icon]="verStatus(v).icon"
                              [hint]="verStatus(v).hint"
                              >{{ verStatus(v).label }}</app-ag-chip
                            >
                          </td>
                          <td
                            class="mono muted"
                            [attr.title]="'sha256 ' + v.spec_sha256"
                          >
                            {{ v.spec_sha256 | slice: 0 : 12 }}
                          </td>
                          <td class="muted" [attr.title]="v.created_at">
                            {{ v.created_by }} · {{ rel(v.created_at) }}
                          </td>
                          <td class="muted" [attr.title]="v.published_at">
                            @if (v.published_at) {
                              {{ v.published_by }} · {{ rel(v.published_at) }}
                            } @else {
                              not published
                            }
                          </td>
                          <td class="row-actions">
                            <button class="link" (click)="openVersion(v, true)">
                              {{ v.status === "draft" ? "edit" : "view" }}
                            </button>
                            @if (v.status === "draft") {
                              <button class="link" (click)="validate(v)">
                                validate
                              </button>
                              <button
                                class="link link--strong"
                                [disabled]="!isAdmin()"
                                (click)="publish(v)"
                              >
                                publish
                              </button>
                            }
                          </td>
                        </tr>
                      }
                    </tbody>
                  </table>
                </details>

                <!-- spec JSON -->
                @if (version(); as v) {
                  <details
                    class="fold"
                    [open]="specOpen()"
                    (toggle)="specOpen.set($any($event.target).open)"
                  >
                    <summary>
                      <pp-icon name="terminal" [size]="14" /> Spec JSON
                      <span class="fold__sum"
                        >v{{ v.version }} ·
                        {{
                          v.status === "draft"
                            ? isAdmin()
                              ? "draft, editable"
                              : "draft, read only for your role"
                            : "published, read only"
                        }}</span
                      >
                    </summary>
                    <div class="editor">
                      @if (v.status === "draft") {
                        <ol
                          class="flowline"
                          aria-label="How this draft goes live"
                        >
                          <li class="done">1. Draft saved</li>
                          <li
                            [class.done]="validatedOk()"
                            [class.on]="!validatedOk()"
                          >
                            2. Validate
                          </li>
                          <li [class.on]="validatedOk()">
                            3. Publish: v{{ v.version }} becomes the active
                            version
                          </li>
                        </ol>
                      } @else {
                        <div class="muted">
                          A published version never changes. To change it, press
                          New draft: the copy is edited, validated and published
                          as the next version.
                        </div>
                      }
                      <textarea
                        class="mono"
                        rows="22"
                        [(ngModel)]="editorText"
                        [readOnly]="v.status !== 'draft' || !isAdmin()"
                        spellcheck="false"
                        [attr.aria-label]="'Spec JSON of version ' + v.version"
                      ></textarea>
                      @if (v.status === "draft") {
                        <div class="actions">
                          <button
                            class="btn"
                            [disabled]="!isAdmin()"
                            (click)="saveDraft(v)"
                          >
                            Save draft
                          </button>
                          <button class="btn" (click)="validate(v)">
                            <pp-icon name="check" [size]="14" /> Validate
                          </button>
                          <button
                            class="btn btn--primary"
                            [disabled]="!isAdmin()"
                            (click)="publish(v)"
                          >
                            Publish v{{ v.version }}
                          </button>
                        </div>
                      }
                      <ng-container *ngTemplateOutlet="problemsTpl" />
                    </div>
                  </details>
                }

                @if (kind() === "agent") {
                  <app-agent-heartbeats
                    [agent]="d.name"
                    [canInvoke]="canInvoke(d)"
                    [isAdmin]="isAdmin()"
                  />
                } @else {
                  <app-workflow-runs
                    [workflow]="d.name"
                    [spec]="specWorkflow(d)"
                    [isAdmin]="isAdmin()"
                  />
                }
              } @else {
                <div class="pickme">
                  <pp-icon
                    [name]="kind() === 'agent' ? 'bot' : 'branch'"
                    [size]="26"
                  />
                  <strong
                    >Pick
                    {{ kind() === "agent" ? "an agent" : "a workflow" }} on the
                    left.</strong
                  >
                  @if (kind() === "agent") {
                    <span
                      >You will see what it may do, what starts it, its versions
                      and every heartbeat with its result. Wake it from
                      there.</span
                    >
                  } @else {
                    <span
                      >You will see its steps in order, its gates and triggers,
                      its versions and every run. Start a run from there.</span
                    >
                  }
                </div>
              }

              <!-- guides: they ship with the screen -->
              <app-agents-guide [topic]="kind()" [catalog]="catalog()" />
            </section>
          </div>
        }
      </div>
    </div>

    <ng-template #problemsTpl>
      @if (problems(); as p) {
        @if (p.length) {
          <div class="problems" role="alert">
            <strong
              ><pp-icon name="alert-circle" [size]="14" /> Not publishable:
              {{ p.length }}
              {{ p.length === 1 ? "problem" : "problems" }}</strong
            >
            <ul>
              @for (x of p; track x) {
                <li>{{ x }}</li>
              }
            </ul>
          </div>
        } @else if (validatedOk()) {
          <div class="ok">
            <pp-icon name="check-circle" [size]="14" /> Valid. It can be
            published.
          </div>
        }
      }
    </ng-template>
  `,
  styles: [
    `
      .ag {
        display: flex;
        flex-direction: column;
      }
      .ag__body {
        display: flex;
        flex-direction: column;
        gap: 12px;
        padding: var(--space-4, 16px) var(--space-6, 24px) var(--space-6, 24px);
      }
      .muted {
        color: var(--text-muted);
        font-size: 12.5px;
      }
      .mono {
        font-family: var(--font-mono, ui-monospace, monospace);
      }
      code {
        font-family: var(--font-mono, ui-monospace, monospace);
        font-size: 12px;
        padding: 1px 5px;
        border-radius: 5px;
        background: var(--bg-muted);
      }

      /* the four jobs: the page's own menu */
      .jobs {
        display: grid;
        grid-template-columns: repeat(4, minmax(0, 1fr));
        gap: 10px;
      }
      .job {
        display: grid;
        grid-template-columns: 36px minmax(0, 1fr);
        gap: 10px;
        align-items: start;
        padding: 10px 12px;
        border: 1px solid var(--border);
        border-radius: var(--radius-lg, 10px);
        background: var(--bg-surface);
        color: var(--text-primary);
        text-decoration: none;
        transition:
          border-color 0.14s ease,
          box-shadow 0.14s ease;
      }
      .job:hover {
        border-color: color-mix(in srgb, var(--brand) 45%, var(--border));
        box-shadow: var(--shadow-sm);
      }
      .job:focus-visible {
        outline: none;
        box-shadow: var(--focus-ring, 0 0 0 3px rgba(83, 51, 237, 0.3));
      }
      .job--on {
        border-color: var(--brand);
        box-shadow: 0 0 0 1px var(--brand) inset;
        background: color-mix(in srgb, var(--brand) 6%, var(--bg-surface));
      }
      .job__ico {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 36px;
        height: 36px;
        border-radius: 10px;
        background: color-mix(in srgb, var(--brand) 13%, transparent);
        color: var(--brand);
      }
      .job--alert .job__ico {
        background: color-mix(in srgb, var(--color-warning) 18%, transparent);
        color: var(--color-warning);
      }
      .job__txt {
        display: flex;
        flex-direction: column;
        gap: 2px;
        min-width: 0;
      }
      .job__top {
        display: flex;
        align-items: baseline;
        justify-content: space-between;
        gap: 8px;
      }
      .job__label {
        font-weight: 600;
        font-size: 14px;
      }
      .job__num {
        font-size: 12px;
        color: var(--text-secondary);
        white-space: nowrap;
      }
      .job__num strong {
        font-size: 20px;
        line-height: 1;
        color: var(--text-primary);
      }
      .job--alert .job__num strong {
        color: var(--color-warning);
      }
      .job__what {
        font-size: 12px;
        line-height: 1.35;
        color: var(--text-muted);
      }
      .job__sub {
        font-size: 12px;
        color: var(--text-secondary);
      }
      .job--alert .job__sub {
        color: var(--color-warning);
        font-weight: 600;
      }

      .banner {
        display: grid;
        grid-template-columns: max-content minmax(0, 1fr) max-content;
        gap: 10px;
        align-items: center;
        border-radius: var(--radius-md, 8px);
        padding: 10px 14px;
        font-size: 13px;
        line-height: 1.45;
      }
      .banner--warn {
        border: 1px solid
          color-mix(in srgb, var(--color-warning) 55%, transparent);
        background: color-mix(in srgb, var(--color-warning) 9%, transparent);
      }
      .banner--warn > pp-icon {
        color: var(--color-warning);
      }

      .cols {
        display: grid;
        grid-template-columns: minmax(280px, 360px) minmax(0, 1fr);
        gap: 16px;
        align-items: start;
      }
      .detail {
        border: 1px solid var(--border);
        border-radius: var(--radius-lg, 10px);
        background: var(--bg-surface);
        padding: 14px 16px;
        display: flex;
        flex-direction: column;
        gap: 12px;
        min-height: 320px;
        min-width: 0;
      }
      .head {
        display: grid;
        grid-template-columns: max-content minmax(0, 1fr) max-content;
        gap: 12px;
        align-items: center;
      }
      .head__tile {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        width: 42px;
        height: 42px;
        border-radius: 11px;
        background: color-mix(in srgb, var(--brand) 14%, transparent);
        color: var(--brand);
      }
      .head__tile.tile--info {
        background: color-mix(in srgb, var(--color-info) 16%, transparent);
        color: var(--color-info);
      }
      .head__tile.tile--danger {
        background: color-mix(in srgb, var(--color-danger) 16%, transparent);
        color: var(--color-danger);
      }
      .head__txt {
        min-width: 0;
        display: flex;
        flex-direction: column;
        gap: 3px;
      }
      .head__row {
        display: flex;
        flex-wrap: wrap;
        align-items: center;
        gap: 8px;
      }
      h2 {
        margin: 0;
        font-size: 18px;
      }
      .pickme {
        display: flex;
        flex-direction: column;
        align-items: flex-start;
        gap: 4px;
        padding: 18px;
        border: 1px dashed var(--border-strong, var(--border));
        border-radius: var(--radius-lg, 10px);
        color: var(--text-secondary);
        font-size: 13px;
        line-height: 1.45;
      }
      .pickme strong {
        color: var(--text-primary);
      }

      .fold {
        border: 1px solid var(--border);
        border-radius: var(--radius-md, 8px);
      }
      .fold > summary {
        display: flex;
        align-items: center;
        gap: 7px;
        padding: 9px 12px;
        cursor: pointer;
        font-weight: 600;
        font-size: 13px;
        list-style: none;
        user-select: none;
      }
      .fold > summary::-webkit-details-marker {
        display: none;
      }
      .fold > summary::after {
        content: "";
        margin-left: auto;
        width: 7px;
        height: 7px;
        border-right: 2px solid var(--text-muted);
        border-bottom: 2px solid var(--text-muted);
        transform: rotate(-45deg);
        transition: transform 0.14s ease;
      }
      .fold[open] > summary::after {
        transform: rotate(45deg);
      }
      .fold[open] > summary {
        border-bottom: 1px solid var(--border);
      }
      .fold > :not(summary) {
        margin: 12px;
      }
      .fold__sum {
        font-weight: 400;
        color: var(--text-muted);
        font-size: 12.5px;
      }

      .flowline {
        list-style: none;
        margin: 0;
        padding: 0;
        display: flex;
        flex-wrap: wrap;
        gap: 6px;
        font-size: 12px;
      }
      .flowline li {
        padding: 4px 10px;
        border-radius: var(--radius-full, 999px);
        border: 1px solid var(--border);
        color: var(--text-muted);
      }
      .flowline li.on {
        border-color: var(--brand);
        color: var(--brand);
        font-weight: 600;
      }
      .flowline li.done {
        border-color: color-mix(in srgb, var(--color-success) 55%, transparent);
        color: var(--color-success);
      }

      .grid {
        display: grid;
        grid-template-columns: 1fr 1fr;
        gap: 10px;
      }
      .f {
        display: flex;
        flex-direction: column;
        gap: 4px;
        font-size: 13px;
      }
      .f--wide {
        grid-column: 1 / -1;
      }
      input,
      select,
      textarea {
        font: inherit;
        padding: 7px 9px;
        border: 1px solid var(--border);
        border-radius: 6px;
        background: var(--bg-surface);
        color: inherit;
      }
      textarea.mono {
        font-family: var(--font-mono, ui-monospace, monospace);
        font-size: 12.5px;
        line-height: 1.45;
        width: 100%;
        box-sizing: border-box;
        resize: vertical;
      }
      textarea[readonly] {
        background: var(--bg-subtle, var(--bg-muted));
      }
      .actions {
        display: flex;
        gap: 8px;
        flex-wrap: wrap;
      }
      .versions {
        width: calc(100% - 24px);
        border-collapse: collapse;
        font-size: 13px;
      }
      .versions th {
        font-size: 11px;
        text-transform: uppercase;
        letter-spacing: 0.04em;
        color: var(--text-muted);
        font-weight: 600;
      }
      .versions th,
      .versions td {
        text-align: left;
        padding: 6px 8px;
        border-bottom: 1px solid var(--border);
      }
      .versions tr.selected td {
        background: color-mix(in srgb, var(--brand) 7%, transparent);
      }
      .row-actions {
        display: flex;
        gap: 10px;
      }
      .link {
        border: 0;
        background: none;
        color: var(--brand);
        cursor: pointer;
        padding: 0;
        font: inherit;
      }
      .link--strong {
        font-weight: 600;
      }
      .link:disabled {
        opacity: 0.4;
        cursor: not-allowed;
      }
      .editor {
        display: flex;
        flex-direction: column;
        gap: 8px;
      }
      .problems {
        border: 1px solid var(--color-danger);
        background: color-mix(in srgb, var(--color-danger) 7%, transparent);
        border-radius: 8px;
        padding: 8px 12px;
        font-size: 13px;
      }
      .problems strong {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        color: var(--color-danger);
      }
      .problems ul {
        margin: 4px 0 0;
        padding-left: 18px;
      }
      .ok {
        display: inline-flex;
        align-items: center;
        gap: 5px;
        color: var(--color-success);
        font-size: 13px;
      }
      @media (max-width: 1100px) {
        .jobs {
          grid-template-columns: repeat(2, minmax(0, 1fr));
        }
      }
      @media (max-width: 900px) {
        .cols {
          grid-template-columns: 1fr;
        }
        .head {
          grid-template-columns: max-content minmax(0, 1fr);
        }
        .head .actions {
          grid-column: 1 / -1;
        }
      }
      @media (max-width: 560px) {
        .jobs {
          grid-template-columns: 1fr;
        }
        .banner {
          grid-template-columns: max-content minmax(0, 1fr);
        }
        .banner > .btn {
          grid-column: 1 / -1;
        }
      }
    `,
  ],
})
export class AgentsComponent implements OnInit, OnDestroy {
  private readonly api = inject(AgentHubApiService);
  private readonly ui = inject(UiService);
  private readonly auth = inject(AuthService);
  private readonly cfg = inject(RuntimeConfigService);
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  private readonly destroyRef = inject(DestroyRef);

  readonly health = new PollHealth();
  readonly activityLimit = ACTIVITY_LIMIT;

  /** The tab comes from the URL (`/agents/<tab>`), never from local state. */
  readonly tab = signal<AgentsTab>("agents");
  readonly kind = computed<RegistryKind>(() =>
    this.tab() === "workflows" ? "workflow" : "agent",
  );
  /** Agents and Workflows show the registry (list + detail). */
  readonly listTab = computed(
    () => this.tab() === "agents" || this.tab() === "workflows",
  );

  readonly agents = signal<DefinitionSummary[]>([]);
  readonly workflows = signal<DefinitionSummary[]>([]);
  private readonly loaded = signal<Record<RegistryKind, boolean>>({
    agent: false,
    workflow: false,
  });
  readonly items = computed(() =>
    this.kind() === "agent" ? this.agents() : this.workflows(),
  );
  readonly loading = computed(() => !this.loaded()[this.kind()]);
  readonly heartbeats = signal<HeartbeatSummary[]>([]);
  readonly runs = signal<RunSummary[]>([]);
  readonly activityKnown = signal(false);
  /** Moves on every poll, so "4 min ago" stays true without a reload. */
  readonly now = signal(Date.now());

  readonly unreachable = signal(false);
  readonly pause = signal<PauseState | null>(null);
  readonly catalog = signal<RegistryCatalog | null>(null);
  readonly selectedName = signal<string | null>(null);
  readonly detail = signal<DefinitionDetail | null>(null);
  readonly version = signal<VersionDetail | null>(null);
  readonly selectedVersion = computed(() => this.version()?.version ?? null);
  readonly creating = signal(false);
  readonly problems = signal<string[] | null>(null);
  readonly validatedOk = signal(false);
  readonly pendingApprovals = signal(0);
  private readonly approvalsKnown = signal(false);
  /** The Spec JSON section: open for a draft, folded for a published version. */
  readonly specOpen = signal(false);
  readonly templateKey = signal("");

  readonly paused = computed(() => this.pause()?.paused === true);
  readonly isAdmin = computed(() =>
    (this.auth.user()?.roles ?? []).includes("admin"),
  );
  readonly base = computed(() => this.cfg.agentHubApiBase);

  /** Recent runs per definition of the open tab's kind (the dots on a card). */
  readonly activity = computed(() =>
    this.kind() === "agent"
      ? activityByName(
          this.heartbeats().map((h) => ({
            name: h.agent,
            status: h.status,
            started_at: h.started_at,
          })),
        )
      : activityByName(
          this.runs().map((r) => ({
            name: r.workflow,
            status: r.status,
            started_at: r.started_at,
          })),
        ),
  );

  /** The four menu tiles with their live numbers. */
  readonly tabs = computed(() => {
    const known = this.loaded();
    const count = (rows: DefinitionSummary[], s: string) =>
      rows.filter((d) => d.status === s).length;
    const join = (...bits: string[]) => bits.filter(Boolean).join(" · ");
    const beats = this.heartbeats();
    const runs = this.runs();
    const runningBeats = beats.filter((h) => h.status === "running").length;
    const runningRuns = runs.filter((r) => r.status === "running").length;
    const waitingRuns = runs.filter((r) => r.status === "waiting").length;
    const problems =
      beats.filter((h) => isProblem(h.status)).length +
      runs.filter((r) => isProblem(r.status)).length;
    const newest = [beats[0]?.started_at, runs[0]?.started_at]
      .filter(Boolean)
      .sort()
      .pop();
    const pending = this.pendingApprovals();
    const drafts = (rows: DefinitionSummary[]) =>
      rows.filter((d) => d.status === "draft" || hasWaitingDraft(d)).length;
    const numbers: Record<
      AgentsTab,
      { value: string; unit: string; sub: string; alert?: boolean }
    > = {
      agents: {
        value: known.agent ? String(count(this.agents(), "active")) : "…",
        unit: "active",
        sub: join(
          drafts(this.agents()) ? `${drafts(this.agents())} with a draft` : "",
          runningBeats ? `${runningBeats} running now` : "",
        ),
      },
      workflows: {
        value: known.workflow ? String(count(this.workflows(), "active")) : "…",
        unit: "active",
        sub: join(
          drafts(this.workflows())
            ? `${drafts(this.workflows())} with a draft`
            : "",
          runningRuns ? `${runningRuns} running now` : "",
        ),
      },
      approvals: {
        value: this.approvalsKnown() ? String(pending) : "…",
        unit: "waiting",
        sub: !this.approvalsKnown()
          ? ""
          : pending
            ? "a human must decide"
            : "nothing waits",
        alert: pending > 0,
      },
      activity: {
        value: this.activityKnown()
          ? String(runningBeats + runningRuns + waitingRuns)
          : "…",
        unit: "in progress",
        sub: join(
          problems ? `${problems} with a problem` : "",
          newest ? `last ${ago(newest, this.now())}` : "",
        ),
      },
    };
    // A hub that never answered has no numbers: say so, never show zeros.
    const down = this.unreachable();
    return TAB_ORDER.map((key) => ({
      key,
      ...TAB_META[key],
      ...(down
        ? { value: "", unit: "not reachable", sub: "", alert: false }
        : numbers[key]),
      link: tabLink(key),
    }));
  });

  readonly templates = computed(() => TEMPLATES[this.kind()]);
  readonly templateWhat = computed(
    () =>
      this.templates().find((t) => t.key === this.templateKey())?.what ?? "",
  );

  /** The mode chip of the detail header: the open version's, else the active one's. */
  readonly headMode = computed(() => {
    if (this.kind() !== "agent") return null;
    // The headline describes what is live. The open version's own mode is
    // in "At a glance", so a draft never borrows the live chip.
    const mode =
      (this.detail()?.spec as AgentSpec | null)?.mode ??
      this.detail()?.mode ??
      (this.version()?.spec as AgentSpec | undefined)?.mode;
    return mode ? (MODE_META[mode] ?? null) : null;
  });

  /** Wake/cancel need a role in the active spec's rbac.invoke, or admin. */
  canInvoke(d: DefinitionDetail): boolean {
    if (this.isAdmin()) return true;
    const mine = new Set(this.auth.user()?.roles ?? []);
    const invoke = (d.spec as AgentSpec | null)?.rbac?.invoke ?? [];
    return invoke.some((r) => mine.has(r));
  }

  specWorkflow(d: DefinitionDetail): WorkflowSpec | null {
    return (d.spec as WorkflowSpec | null) ?? null;
  }

  setPending(n: number): void {
    this.pendingApprovals.set(n);
    this.approvalsKnown.set(true);
  }

  link(tab: AgentsTab): string[] {
    return tabLink(tab);
  }
  rel(iso: string | null | undefined): string {
    return ago(iso, this.now());
  }
  defStatus(d: DefinitionSummary) {
    return DEFINITION_STATUS_META[d.status];
  }
  verStatus(v: VersionSummary) {
    return VERSION_STATUS_META[v.status];
  }

  /** "v3 is live · published by admin 2 h ago · owner qa". */
  headline(d: DefinitionDetail): string {
    const active = d.versions.find((v) => v.status === "active");
    const lead = active
      ? `v${active.version} is live · published by ${active.published_by || "unknown"} ${this.rel(active.published_at)}`
      : d.status === "retired"
        ? "retired"
        : "nothing published yet";
    return [
      lead,
      `owner ${d.owner || "not set"}`,
      `created by ${d.created_by || "unknown"}`,
    ].join(" · ");
  }

  /** The newest draft, when it is not what runs today. */
  waitingDraft(d: DefinitionDetail): VersionSummary | null {
    const draft = [...d.versions].reverse().find((v) => v.status === "draft");
    if (!draft || d.status === "retired") return null;
    return d.active_version == null || draft.version > d.active_version
      ? draft
      : null;
  }

  versionsLine(d: DefinitionDetail): string {
    const active = d.versions.find((v) => v.status === "active");
    const drafts = d.versions.filter((v) => v.status === "draft");
    return [
      `${d.versions.length} ${d.versions.length === 1 ? "version" : "versions"}`,
      active ? `v${active.version} active` : "none active",
      drafts.length
        ? `draft ${drafts.map((v) => "v" + v.version).join(", ")}`
        : "",
    ]
      .filter(Boolean)
      .join(" · ");
  }

  editorText = "";
  newName = "";
  newOwner = "";

  private readonly poll = new PagePoll(POLL_MS, () => this.tick());

  constructor() {
    // Tab and selection live in the URL so a reload, a bookmark and the
    // sidebar entries all land on the same view. One navigation can change
    // the path and the query: wait for both before acting.
    combineLatest([this.route.paramMap, this.route.queryParamMap])
      .pipe(debounceTime(0), takeUntilDestroyed(this.destroyRef))
      .subscribe(([p, q]) => this.applyUrl(tabOf(p.get("tab")), q.get("sel")));
  }

  ngOnInit(): void {
    this.api.catalog().subscribe({
      next: (c) => this.catalog.set(c),
      error: () => this.catalog.set(null),
    });
    this.poll.start();
  }

  ngOnDestroy(): void {
    this.poll.stop();
    this.health.destroy();
  }

  /**
   * One poll beat for the whole page: both registries, the pause flag, the
   * latest activity and the pending approvals. The agents list is the health
   * probe that feeds the stale chip; the others stay quiet on error.
   */
  private tick(): void {
    this.now.set(Date.now());
    this.api.list("agent").subscribe({
      next: (rows) => {
        this.agents.set(rows);
        this.loaded.update((l) => ({ ...l, agent: true }));
        this.unreachable.set(false);
        this.health.markOk();
      },
      error: () => {
        // Never leave a frozen list looking healthy (PollHealth rule). With
        // nothing loaded yet the page says "not reachable" instead of zeros;
        // with data on screen the stale chip says how old it is.
        this.unreachable.set(!this.loaded().agent);
        this.health.markError();
      },
    });
    this.api.list("workflow").subscribe({
      next: (rows) => {
        this.workflows.set(rows);
        this.loaded.update((l) => ({ ...l, workflow: true }));
      },
      error: () => {
        /* reported by the agents poll above */
      },
    });
    this.api.pause().subscribe({
      next: (p) => this.pause.set(p),
      error: () => {
        /* reported by the agents poll above */
      },
    });
    this.api.heartbeats(undefined, ACTIVITY_LIMIT).subscribe({
      next: (rows) => {
        this.heartbeats.set(rows);
        this.activityKnown.set(true);
      },
      error: () => {
        /* reported by the agents poll above */
      },
    });
    this.api.runs(undefined, undefined, ACTIVITY_LIMIT).subscribe({
      next: (rows) => this.runs.set(rows),
      error: () => {
        /* reported by the agents poll above */
      },
    });
    // the inbox polls its own list while it is on screen
    if (this.tab() !== "approvals") {
      this.api.approvals("pending").subscribe({
        next: (rows) => this.setPending(rows.length),
        error: () => {
          /* reported by the agents poll above */
        },
      });
    }
  }

  private applyUrl(tab: AgentsTab, sel: string | null): void {
    if (tab !== this.tab()) {
      this.tab.set(tab);
      this.creating.set(false);
      this.clearSelection();
    }
    if (!this.listTab()) return;
    if (sel && sel !== this.selectedName()) this.load(sel);
    else if (!sel && this.selectedName()) this.clearSelection();
  }

  private clearSelection(): void {
    this.selectedName.set(null);
    this.detail.set(null);
    this.version.set(null);
    this.clearProblems();
  }

  /** Selecting is a navigation: the URL carries `?sel=<name>`. */
  select(name: string): void {
    this.creating.set(false);
    void this.router.navigate(tabLink(this.tab()), {
      queryParams: { sel: name },
    });
  }

  openFromActivity(e: { kind: RegistryKind; name: string }): void {
    void this.router.navigate(
      tabLink(e.kind === "agent" ? "agents" : "workflows"),
      { queryParams: { sel: e.name } },
    );
  }

  private load(name: string): void {
    const kind = this.kind();
    this.selectedName.set(name);
    this.creating.set(false);
    this.detail.set(null);
    this.version.set(null);
    this.clearProblems();
    this.api.get(kind, name).subscribe({
      next: (d) => {
        if (this.selectedName() !== name || this.kind() !== kind) return;
        this.detail.set(d);
        // open the newest draft if there is one, else the active version
        const draft = [...d.versions]
          .reverse()
          .find((v) => v.status === "draft");
        const active = d.versions.find((v) => v.status === "active");
        const pick = draft ?? active ?? d.versions[d.versions.length - 1];
        if (pick) this.openVersion(pick);
      },
      error: () => {
        this.ui.toast("error", `Could not load ${name}.`);
        if (this.selectedName() === name) {
          this.selectedName.set(null);
          void this.router.navigate(tabLink(this.tab()));
        }
      },
    });
  }

  /** `reveal` unfolds the Spec JSON section (the user asked to see it). */
  openVersion(v: VersionSummary, reveal = false): void {
    this.clearProblems();
    this.api.version(this.kind(), v.name, v.version).subscribe({
      next: (full) => {
        this.version.set(full);
        this.editorText = JSON.stringify(full.spec, null, 2);
        this.specOpen.set(reveal || full.status === "draft");
      },
      error: () => this.ui.toast("error", `Could not load v${v.version}.`),
    });
  }

  startNew(): void {
    this.creating.set(true);
    this.clearSelection();
    this.newName = "";
    this.newOwner = "";
    this.pickTemplate(this.templates()[0].key);
    if (this.route.snapshot.queryParamMap.has("sel"))
      void this.router.navigate(tabLink(this.tab()));
  }

  pickTemplate(key: string): void {
    const t =
      this.templates().find((x) => x.key === key) ?? this.templates()[0];
    this.templateKey.set(t.key);
    this.editorText = JSON.stringify(t.spec, null, 2);
    this.clearProblems();
  }

  create(): void {
    const spec = this.parseEditor();
    if (!spec) return;
    const name = this.newName.trim();
    if (!/^[a-z0-9][a-z0-9-]{1,63}$/.test(name)) {
      this.ui.toast(
        "error",
        "Name must be a slug: lowercase letters, digits, dashes.",
      );
      return;
    }
    this.api.create(this.kind(), name, spec, this.newOwner.trim()).subscribe({
      next: () => {
        this.ui.toast("success", `${name} created as draft v1.`);
        this.creating.set(false);
        this.tick();
        this.select(name);
      },
      error: (err) => this.fail(err, "Create failed."),
    });
  }

  saveDraft(v: VersionDetail): void {
    const spec = this.parseEditor();
    if (!spec) return;
    this.api.updateDraft(this.kind(), v.name, v.version, spec).subscribe({
      next: (saved) => {
        this.version.set(saved);
        this.ui.toast("success", `Draft v${v.version} saved.`);
        this.refreshDetail(v.name);
      },
      error: (err) => this.fail(err, "Save failed."),
    });
  }

  validate(v: VersionSummary): void {
    const run = () =>
      this.api.validate(this.kind(), v.name, v.version).subscribe({
        next: (r) => {
          this.problems.set(r.problems);
          this.validatedOk.set(r.valid);
        },
        error: (err) => this.fail(err, "Validation request failed."),
      });
    // validate what is on screen: save the draft first if it is the open one
    if (
      this.version()?.version === v.version &&
      v.status === "draft" &&
      this.isAdmin()
    ) {
      const spec = this.parseEditor();
      if (!spec) return;
      this.api.updateDraft(this.kind(), v.name, v.version, spec).subscribe({
        next: (saved) => {
          this.version.set(saved);
          run();
        },
        error: (err) => this.fail(err, "Save before validate failed."),
      });
      return;
    }
    run();
  }

  async publish(v: VersionSummary): Promise<void> {
    const ok = await this.ui.confirm(
      `Publish ${v.name} v${v.version}? It becomes the active version and can no longer be edited.`,
      { title: "Publish version", confirmLabel: "Publish" },
    );
    if (!ok) return;
    const doPublish = () =>
      this.api.publish(this.kind(), v.name, v.version).subscribe({
        next: () => {
          this.ui.toast("success", `${v.name} v${v.version} is now active.`);
          this.clearProblems();
          this.tick();
          this.refreshDetail(v.name, v.version);
        },
        error: (err) => this.fail(err, "Publish refused."),
      });
    if (this.version()?.version === v.version && v.status === "draft") {
      const spec = this.parseEditor();
      if (!spec) return;
      this.api.updateDraft(this.kind(), v.name, v.version, spec).subscribe({
        next: doPublish,
        error: (err) => this.fail(err, "Save before publish failed."),
      });
      return;
    }
    doPublish();
  }

  newDraft(d: DefinitionDetail): void {
    const src =
      d.spec ?? (this.version()?.spec as AgentSpec | WorkflowSpec | undefined);
    if (!src) {
      this.ui.toast("error", "Nothing to copy: open a version first.");
      return;
    }
    this.api.addVersion(this.kind(), d.name, src).subscribe({
      next: (v) => {
        this.ui.toast("success", `Draft v${v.version} created.`);
        this.refreshDetail(d.name, v.version);
      },
      error: (err) => this.fail(err, "Could not create a draft."),
    });
  }

  async retire(d: DefinitionDetail): Promise<void> {
    const ok = await this.ui.confirm(
      `Retire ${d.name}? No new runs will resolve it and no new versions can be added.`,
      { title: "Retire", confirmLabel: "Retire", danger: true },
    );
    if (!ok) return;
    this.api.retire(this.kind(), d.name).subscribe({
      next: () => {
        this.ui.toast("success", `${d.name} retired.`);
        this.tick();
        this.refreshDetail(d.name);
      },
      error: (err) => this.fail(err, "Retire refused."),
    });
  }

  async togglePause(): Promise<void> {
    const p = this.pause();
    if (!p) return;
    if (!p.paused) {
      const ok = await this.ui.confirm(
        "Pause every agent? Running heartbeats stop before their next LLM or tool call.",
        { title: "Pause agents", confirmLabel: "Pause", danger: true },
      );
      if (!ok) return;
    }
    this.api.setPaused(!p.paused).subscribe({
      next: (np) => this.pause.set(np),
      error: (err) => this.fail(err, "Could not change the pause flag."),
    });
  }

  // -- helpers -----------------------------------------------------------------

  private refreshDetail(name: string, openVersion?: number): void {
    this.api.get(this.kind(), name).subscribe({
      next: (d) => {
        this.detail.set(d);
        const v = openVersion
          ? d.versions.find((x) => x.version === openVersion)
          : d.versions.find((x) => x.version === this.version()?.version);
        if (v) this.openVersion(v);
      },
      error: () => this.ui.toast("error", `Could not reload ${name}.`),
    });
  }

  private parseEditor(): AgentSpec | WorkflowSpec | null {
    try {
      const parsed = JSON.parse(this.editorText);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error("spec must be a JSON object");
      }
      return parsed as AgentSpec | WorkflowSpec;
    } catch (e) {
      this.problems.set([`Spec is not valid JSON: ${(e as Error).message}`]);
      this.validatedOk.set(false);
      return null;
    }
  }

  private fail(err: unknown, fallback: string): void {
    const p = problemsOf(err);
    if (p.length) {
      this.problems.set(p);
      this.validatedOk.set(false);
    }
    const status = (err as { status?: number })?.status;
    this.ui.toast(
      "error",
      status === 403
        ? "Forbidden: this needs an admin role (or the definition's rbac.edit)."
        : p.length
          ? `${fallback} ${p.length} problem${p.length > 1 ? "s" : ""} listed.`
          : fallback,
    );
  }

  private clearProblems(): void {
    this.problems.set(null);
    this.validatedOk.set(false);
  }
}
