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
import { WizardProblemsComponent } from "./wizard/wizard-problems.component";
import { WizardShellComponent } from "./wizard/wizard-shell.component";
import { KAFKA_CODECS, kafkaUsesSasl, kafkaUsesTls } from "./connection.models";
import {
  ConnectionTestResult,
  ConnectionsService,
} from "./connections.service";
import {
  KafkaDirection,
  KafkaWizardForm,
  blankKafkaWizard,
  clusterProblems,
  directionProblems,
  slugName,
  toConnection,
  topicProblems,
  wizardTopics,
} from "./kafka-wizard.model";
import { serviceFromUrl } from "./wizard/wizard.model";

type Step = 1 | 2 | 3 | 4;

/**
 * Kafka connection wizard (/connections/new/kafka; ADR-0015 #20, moved into
 * the shared wizard shell by ADR-0017).
 *
 * Connects PayProbe to a Kafka cluster the team already runs. Steps:
 * 1 what PayProbe does + name, 2 brokers + security with a required live
 * test, 3 topics picked from the cluster (or typed) with a required check,
 * 4 review + save. Every test is read-only on the cluster (it never creates
 * a topic). Nothing is saved before the last step, so leaving the page
 * leaves nothing behind. The result is an ordinary connection, edited
 * afterwards in the full editor.
 */
@Component({
  selector: "app-kafka-wizard",
  standalone: true,
  imports: [
    FormsModule,
    IconComponent,
    BadgeComponent,
    WizardShellComponent,
    WizardProblemsComponent,
  ],
  templateUrl: "./kafka-wizard.component.html",
  styleUrl: "./wizard/wizard.scss",
  changeDetection: ChangeDetectionStrategy.Eager,
})
export class KafkaWizardComponent implements OnInit {
  private readonly store = inject(ConnectionsService);
  private readonly ui = inject(UiService);
  /** Registered services, for the Service pick list (ADR-0022). */
  readonly services = inject(ServicesService);
  private readonly router = inject(Router);

  readonly stepLabels = [
    "What PayProbe does",
    "Cluster + security",
    "Topics",
    "Review + save",
  ];
  readonly protocols = [
    {
      value: "PLAINTEXT",
      hint: "No encryption, no login. Only for a cluster on a trusted network.",
    },
    {
      value: "SSL",
      hint: "TLS-encrypted; the broker certificate is always verified.",
    },
    {
      value: "SASL_PLAINTEXT",
      hint: "Username + password over an unencrypted connection: the password crosses the network readable.",
    },
    {
      value: "SASL_SSL",
      hint: "Username + password inside TLS. The usual choice for a shared cluster.",
    },
  ] as const;
  readonly mechanisms = ["PLAIN", "SCRAM-SHA-256", "SCRAM-SHA-512"] as const;

  readonly step = signal<Step>(1);
  readonly f: KafkaWizardForm = blankKafkaWizard();

  readonly testing = signal(false);
  /** Last cluster test (step 2); cleared by any change to brokers/security. */
  readonly clusterTest = signal<ConnectionTestResult | null>(null);
  /** Last topic check (step 3); cleared by any change to topics. */
  readonly topicTest = signal<ConnectionTestResult | null>(null);
  readonly saving = signal(false);

  readonly codecs = KAFKA_CODECS;
  readonly usesSasl = kafkaUsesSasl;
  readonly usesTls = kafkaUsesTls;
  readonly slugName = slugName;

  ngOnInit(): void {
    this.services.reload();
    this.store.reload(); // for the duplicate-name check
    this.f.service = serviceFromUrl(this.router.url) || this.f.service;
  }

  // -- step gates ------------------------------------------------------------

  directionProblems(): string[] {
    return directionProblems(
      this.f,
      this.store.connections().map((c) => c.name),
    );
  }
  clusterProblems(): string[] {
    return clusterProblems(this.f);
  }
  topicProblems(): string[] {
    return topicProblems(this.f);
  }

  canNext(): boolean {
    switch (this.step()) {
      case 1:
        return this.directionProblems().length === 0;
      case 2:
        return this.clusterTest()?.ok === true;
      case 3:
        return this.topicTest()?.ok === true;
      default:
        return false;
    }
  }

  /** The shell moves back freely and forward only through `canNext`. */
  go(n: number): void {
    if (n < this.step() || (n === this.step() + 1 && this.canNext()))
      this.step.set(n as Step);
  }

  setDirection(d: KafkaDirection): void {
    if (this.f.direction === d) return;
    this.f.direction = d;
    this.topicTest.set(null);
  }

  // -- tests -----------------------------------------------------------------

  /** Brokers or security changed: the last test no longer describes them. */
  clusterChanged(): void {
    this.clusterTest.set(null);
    this.topicTest.set(null);
  }
  topicsChanged(): void {
    this.topicTest.set(null);
  }

  testCluster(): void {
    if (this.clusterProblems().length) return;
    // brokers + security only: topics are not chosen yet, and the registry
    // (codec avro) is checked with the topics on the next step
    const probe = toConnection({
      ...this.f,
      topic: "",
      topics: "",
      replyTopic: "",
      codec: "json",
    });
    this.run(probe, true, (res) => this.clusterTest.set(res));
  }

  checkTopics(): void {
    if (this.topicProblems().length) return;
    this.run(toConnection(this.f), false, (res) => this.topicTest.set(res));
  }

  private run(
    conn: ReturnType<typeof toConnection>,
    listTopics: boolean,
    done: (res: ConnectionTestResult) => void,
  ): void {
    this.testing.set(true);
    this.store.test(conn, { listTopics }).subscribe({
      next: (res) => {
        this.testing.set(false);
        done(res);
      },
      error: () => {
        this.testing.set(false);
        done({
          ok: false,
          latency_ms: 0,
          error: "the orchestrator did not answer; is it running?",
        });
      },
    });
  }

  // -- topics ----------------------------------------------------------------

  /** The cluster's topic names from the last cluster test (for the picker). */
  clusterTopics(): string[] {
    return this.clusterTest()?.kafka?.topic_names ?? [];
  }
  topicListTruncated(): boolean {
    return this.clusterTest()?.kafka?.topic_names_truncated === true;
  }
  chosenTopics(): string[] {
    return wizardTopics(this.f);
  }
  /** "exists" / "missing" from the cluster list; "unknown" when the list
   *  was truncated (an ACL can also hide a topic from the list). */
  topicState(name: string): "exists" | "missing" | "unknown" {
    if (this.clusterTopics().includes(name)) return "exists";
    return this.topicListTruncated() ? "unknown" : "missing";
  }
  missingTopics(): string[] {
    return this.chosenTopics().filter((t) => this.topicState(t) === "missing");
  }
  /** codec avro: a topic's value subject from the last topic check. */
  subjectOf(name: string) {
    return this.topicTest()?.kafka?.registry?.subjects?.[name] ?? null;
  }
  /** codec avro: the registry could not be asked at all. */
  registryError(): string {
    return this.topicTest()?.kafka?.registry?.error ?? "";
  }
  codecLabel(): string {
    return (
      this.codecs.find((c) => c.value === this.f.codec)?.label ?? this.f.codec
    );
  }

  /** Partition counts from the last topic check. */
  partitionsOf(name: string): number | null | undefined {
    return this.topicTest()?.kafka?.topics?.[name];
  }

  // -- save ------------------------------------------------------------------

  save(): void {
    const problems = [
      ...this.directionProblems(),
      ...this.clusterProblems(),
      ...this.topicProblems(),
    ];
    if (problems.length) {
      this.ui.toast("error", problems[0]);
      return;
    }
    const conn = toConnection(this.f);
    this.saving.set(true);
    this.store.save(conn).subscribe({
      next: (saved) => {
        this.saving.set(false);
        const name = (saved as { name?: string })?.name || conn.name;
        this.ui.toast("success", `Saved connection "${name}".`);
        void this.router.navigate(["/connections"], {
          queryParams: { edit: name },
        });
      },
      error: (err) => {
        this.saving.set(false);
        const detail = err?.error?.detail;
        this.ui.toast(
          "error",
          `Not saved: ${typeof detail === "string" ? detail : err?.statusText || "request failed"}`,
        );
      },
    });
  }
}
