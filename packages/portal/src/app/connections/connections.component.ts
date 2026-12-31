import {
  Component,
  HostListener,
  OnInit,
  computed,
  inject,
  signal,
  effect,
  ChangeDetectionStrategy,
  DestroyRef,
} from "@angular/core";
import { takeUntilDestroyed } from "@angular/core/rxjs-interop";
import { FormsModule } from "@angular/forms";
import { ActivatedRoute, RouterLink } from "@angular/router";
import { firstValueFrom } from "rxjs";

import { ThemeService } from "../shared/theme.service";
import { UiService } from "../shared/ui.service";
import { IconComponent } from "../shared/ui/icon.component";
import { BadgeComponent, BadgeTone } from "../shared/ui/badge.component";
import {
  FramingEditorComponent,
  framingSummary,
} from "../shared/framing-editor.component";

import {
  AdapterImpl,
  Connection,
  HEALTH_CHECK_MODES,
  blankConnection,
  extraKeyNames,
  healthCheckToApi,
  KAFKA_CODECS,
  kafkaAvroProblems,
  kafkaUsesSasl,
  kafkaUsesTls,
  parseJsonObject,
  toAdapterConfig,
} from "./connection.models";
import {
  ADAPTER_KINDS,
  PARAM_TYPES,
  PARAM_TYPE_LABELS,
  ParamRow,
  coerceParamValue,
  inferParamType,
} from "./parameter-types";

/** True when the connection has a usable address for its adapter type. */
function hasAddress(d: Connection): boolean {
  if (d.extends) return true;
  if (d.adapter === "grpc") return !!(d.grpc.target.trim() || d.host.trim());
  // NATS: a broker address via host or an explicit servers[] list.
  if (d.adapter === "nats") return !!(d.host.trim() || d.nats.servers.trim());
  // Kafka: one bootstrap broker via host or an explicit bootstrap_servers list.
  if (d.adapter === "kafka")
    return !!(d.host.trim() || d.kafka.bootstrapServers.trim());
  return !!d.host.trim();
}
import {
  ConnectionTestResult,
  ConnectionsService,
} from "./connections.service";
import { deleteNotice, renameNotice } from "./connection-usage.model";
import { ConnectionTypePickerComponent } from "./wizard/type-picker.component";
import { EnvironmentsService } from "../environments/environments.service";
import { ScenarioApiService } from "../constructor/scenario-api.service";
import { MessageFormat } from "../constructor/scenario.models";
import { PageHeaderComponent } from "../shared/ui/page-header.component";
import { ServicesService } from "../services/services.service";

/**
 * Adapter Connections builder — define named connections (several switches, a
 * primary/backup HSM, …), each with its own protocol and config. Persists in
 * the browser and exports the worker-shaped `adapters` JSON block to drop into
 * an environment file or an Execute request.
 */
@Component({
  selector: "app-connections",
  standalone: true,
  imports: [
    PageHeaderComponent,
    FormsModule,
    IconComponent,
    BadgeComponent,
    FramingEditorComponent,
    ConnectionTypePickerComponent,
    RouterLink,
  ],
  templateUrl: "./connections.component.html",
  changeDetection: ChangeDetectionStrategy.Eager,
  styleUrl: "./connections.component.scss",
})
export class ConnectionsComponent implements OnInit {
  readonly theme = inject(ThemeService);
  readonly store = inject(ConnectionsService);
  readonly envs = inject(EnvironmentsService);
  /** The service registry (ADR-0022): a connection names its service. */
  readonly services = inject(ServicesService);
  private readonly scenarioApi = inject(ScenarioApiService);
  private readonly ui = inject(UiService);

  /** ISO 8583 Message Formats a TCP connection can bind as its dialect. */
  readonly formats = signal<MessageFormat[]>([]);
  readonly healthModes = HEALTH_CHECK_MODES;

  /** The draft's `extra` keys as editable JSON text (see
   *  {@link Connection.extra}); parsed into the draft on every keystroke that
   *  yields valid JSON, so the environment preview follows the edit. */
  readonly extraJson = signal("");
  readonly extraJsonError = signal("");

  private readonly route = inject(ActivatedRoute);
  private readonly destroyRef = inject(DestroyRef);
  /** `?edit=<name>` (a connection wizard lands here after saving): opened once
   *  the list has loaded, and never over a draft with unsaved changes. */
  private readonly pendingEdit = signal<string | null>(null);

  constructor() {
    effect(() => {
      const name = this.pendingEdit();
      const list = this.store.connections();
      if (!name || this.store.loading()) return;
      const found = list.find((c) => c.name === name);
      if (!found) return;
      this.pendingEdit.set(null);
      if (this.dirty()) return;
      this.edit(found);
    });
  }

  ngOnInit(): void {
    this.route.queryParamMap
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe((q) => {
        this.pendingEdit.set(q.get("edit"));
        // `?service=<name|none>`: the Services page links here
        const svc = q.get("service");
        if (svc !== null) this.serviceFilter.set(svc);
        // `?new=1`: the New service wizard links here to create a connection
        if (q.get("new") !== null) this.pickerOpen.set(true);
      });
    this.store.reload();
    this.services.reload();
    this.envs.reload();
    this.scenarioApi.formats("iso8583").subscribe({
      next: (list) => this.formats.set(list),
      error: () => this.formats.set([]),
    });
  }

  /** True when the bound Message Format id is in the registry (a missing one
   *  is still shown, so an id written through the API is never lost). */
  formatKnown(id: string): boolean {
    return this.formats().some((f) => f.id === id);
  }

  private initExtraJson(conn: Connection): void {
    const extra = conn.extra ?? {};
    this.extraJson.set(
      Object.keys(extra).length ? JSON.stringify(extra, null, 2) : "",
    );
    this.extraJsonError.set("");
  }

  onExtraJsonChange(text: string, d: Connection): void {
    this.extraJson.set(text);
    this.markDirty();
    try {
      const parsed = text.trim() ? parseJsonObject(text) : {};
      if (parsed === null) {
        this.extraJsonError.set("Other keys must be a JSON object ({ … }).");
        return;
      }
      d.extra = parsed;
      this.extraJsonError.set("");
    } catch (e) {
      this.extraJsonError.set(
        `Other keys is not valid JSON: ${(e as Error).message}`,
      );
    }
  }

  /** Summary for the "Other keys" section: the keys re-emitted on save. */
  extraSummary(d: Connection): string {
    const names = extraKeyNames(d.extra ?? {});
    if (!names.length) return "none";
    const shown = names.slice(0, 4).join(", ");
    return names.length > 4 ? `${shown} +${names.length - 4}` : shown;
  }

  /** What *Test connection* / diagnostics send, in one sentence. */
  healthCheckExplain(d: Connection): string {
    const h = d.healthCheck;
    switch (h.mode) {
      case "connect":
        return `Nothing is sent: healthy when the socket is still open after ${h.settleMs || 200} ms. For a host that hangs up on an unwelcome client, or whose sign-on you do not want to fake.`;
      case "message":
        return "Sends the message below and judges the reply like a probe. Use the host's real sign-on, e.g. 0800 with DE 70 = 001.";
      default:
        return d.signOn
          ? "Sends the sign-on message (0800) and is healthy when the host answers it."
          : "Sends the protocol's default probe (0800, DE 70 = 301) and is healthy when the host answers. A host that does not echo 0800 fails after the response timeout.";
    }
  }

  /** The detail string of an API error, or the fallback. */
  private apiError(err: unknown, fallback: string): string {
    const detail = (err as { error?: { detail?: unknown } })?.error?.detail;
    if (typeof detail === "string" && detail.trim()) return detail;
    if (Array.isArray(detail) && detail.length) {
      const first = detail[0] as { msg?: string; loc?: unknown[] };
      if (first?.msg) {
        const loc = Array.isArray(first.loc)
          ? first.loc.filter((x) => x !== "body").join(".")
          : "";
        return loc ? `${loc}: ${first.msg}` : first.msg;
      }
    }
    return fallback;
  }

  /** Available environments to override params for (name + label). */
  readonly environmentOptions = this.envs.environments;

  /** Per-environment override editing rows for the open draft. Stable row
   * objects so ngModel edits don't lose focus; serialised into the draft's
   * ``environmentOverrides`` map on save. Keyed by environment name/slug. */
  overrideRows: Record<string, ParamRow[]> = {};

  readonly paramTypes = PARAM_TYPES;
  readonly paramTypeLabels = PARAM_TYPE_LABELS;
  readonly adapterKinds = ADAPTER_KINDS;

  /** Registered connection names, for the ``connection``-typed value picker. */
  connectionNames(): string[] {
    return this.connections().map((c) => c.name);
  }

  /** When the type changes, an incompatible value would be confusing — clear it
   * for the reference types so the dropdown starts empty. */
  onParamTypeChange(row: ParamRow): void {
    if (row.type === "adapter" || row.type === "connection") row.value = "";
    this.markDirty();
  }

  /** Rebuild the override editor rows from a connection's stored overrides,
   * inferring each parameter's type from its value (types aren't persisted). */
  private initOverrideRows(conn: Connection): void {
    this.overrideRows = {};
    const names = this.connectionNames();
    for (const [env, ov] of Object.entries(conn.environmentOverrides ?? {})) {
      this.overrideRows[env] = Object.entries(ov).map(([key, value]) => ({
        key,
        value: String(value),
        type: inferParamType(String(value), names),
      }));
    }
  }

  /** Environments to show in the override editor: all known environments plus
   * any the connection already overrides (even if since deleted). */
  overrideEnvList(): { name: string; label: string }[] {
    const out = this.environmentOptions().map((e) => ({
      name: e.name,
      label: e.label || e.name,
    }));
    const known = new Set(out.map((e) => e.name));
    for (const env of Object.keys(this.overrideRows)) {
      if (!known.has(env)) out.push({ name: env, label: env });
    }
    return out;
  }

  rowsFor(env: string): ParamRow[] {
    return (this.overrideRows[env] ??= []);
  }

  addOverrideRow(env: string): void {
    this.rowsFor(env).push({ key: "", value: "", type: "string" });
    this.markDirty();
  }

  removeOverrideRow(env: string, i: number): void {
    this.rowsFor(env).splice(i, 1);
    this.markDirty();
  }

  /** Serialise the editing rows into the worker-shaped per-environment override
   * map (value coerced per its type; blank keys and empty environments dropped). */
  private serializeOverrides(): Record<string, Record<string, unknown>> {
    const map: Record<string, Record<string, unknown>> = {};
    for (const [env, rows] of Object.entries(this.overrideRows)) {
      const obj: Record<string, unknown> = {};
      for (const r of rows) {
        const key = r.key.trim();
        if (key) obj[key] = coerceParamValue(r.value, r.type);
      }
      if (Object.keys(obj).length) map[env] = obj;
    }
    return map;
  }

  /** Phase 2 inheritance view (read-only): the config this connection resolves to
   * under one environment — base ⊕ override. ``base`` is the env-invariant
   * worker-shaped config; the override is what this environment's rows add or
   * replace. Mirrors the orchestrator's ``_attach_connections`` merge so the
   * preview matches what actually runs once the connection-wins flip is on. */
  effectiveRows(env: string): {
    key: string;
    base: string;
    effective: string;
    overridden: boolean;
  }[] {
    const d = this.draft();
    if (!d) return [];
    const base = toAdapterConfig(d);
    const override: Record<string, unknown> = {};
    for (const r of this.rowsFor(env)) {
      const k = r.key.trim();
      if (k) override[k] = coerceParamValue(r.value, r.type);
    }
    const keys = Array.from(
      new Set([...Object.keys(base), ...Object.keys(override)]),
    ).sort();
    return keys.map((key) => {
      const overridden = key in override;
      return {
        key,
        base: this.fmtVal(base[key]),
        effective: this.fmtVal(overridden ? override[key] : base[key]),
        overridden,
      };
    });
  }

  /** Human label for the connection list — the adapter type, not the (often
   *  irrelevant) wire protocol. payShield/DB/REST/gRPC have no ISO 8583 wire, so
   *  showing "iso8583" for them was misleading. */
  connLabel(c: Connection): string {
    switch (c.adapter as string) {
      case "grpc":
        return "gRPC";
      case "http":
        return "REST / HTTP";
      case "nats":
        return "NATS";
      case "kafka":
        return "Kafka";
      case "payshield":
      case "hsm_client":
        return "payShield (HSM)";
      case "db_probe_core":
        return "DB probe · core";
      case "db_probe_switch":
        return "DB probe · switch";
      default:
        return c.protocol === "header_echo" ? "header echo (HSM)" : "ISO 8583";
    }
  }

  /** Icon per adapter kind, so the list reads at a glance. */
  adapterIcon(c: Connection): string {
    switch (c.adapter as string) {
      case "grpc":
        return "box";
      case "http":
        return "globe";
      case "nats":
        return "message";
      case "kafka":
        return "message";
      case "payshield":
      case "hsm_client":
        return "key";
      case "db_probe_core":
      case "db_probe_switch":
        return "database";
      default:
        return c.protocol === "header_echo" ? "cpu" : "network";
    }
  }

  /** Colour family per adapter kind (a data-tone attribute the styles read). */
  adapterTone(c: Connection): BadgeTone {
    switch (c.adapter as string) {
      case "grpc":
        return "info";
      case "http":
        return "info";
      case "nats":
        return "success";
      case "kafka":
        return "success";
      case "payshield":
      case "hsm_client":
        return "warning";
      case "db_probe_core":
      case "db_probe_switch":
        return "neutral";
      default:
        return "brand";
    }
  }

  /** Adapter families the list is grouped and filtered by. */
  readonly families: {
    key: string;
    label: string;
    icon: string;
    tone: BadgeTone;
  }[] = [
    { key: "iso", label: "ISO 8583", icon: "network", tone: "brand" },
    { key: "hsm", label: "HSM", icon: "key", tone: "warning" },
    { key: "http", label: "REST", icon: "globe", tone: "info" },
    { key: "grpc", label: "gRPC", icon: "box", tone: "info" },
    { key: "nats", label: "NATS", icon: "message", tone: "success" },
    { key: "kafka", label: "Kafka", icon: "message", tone: "success" },
    { key: "db", label: "DB probe", icon: "database", tone: "neutral" },
  ];

  family(c: Connection): string {
    switch (c.adapter as string) {
      case "grpc":
        return "grpc";
      case "http":
        return "http";
      case "nats":
        return "nats";
      case "kafka":
        return "kafka";
      case "payshield":
      case "hsm_client":
        return "hsm";
      case "db_probe_core":
      case "db_probe_switch":
        return "db";
      default:
        return c.protocol === "header_echo" ? "hsm" : "iso";
    }
  }

  /** Quick filter over the list: a family chip plus free text over name,
   *  adapter label, host, URL or direction. */
  readonly filter = signal("");
  readonly familyFilter = signal<string | null>(null);
  /** Service filter (ADR-0022): "" = all, "none" = connections that name no
   *  service, otherwise one service name. */
  readonly serviceFilter = signal("");
  /** How many connections name no service: the gap the filter exposes. */
  readonly unassignedCount = computed(
    () => this.connections().filter((c) => !c.service).length,
  );
  /** True when the draft names a service the registry does not hold (it was
   *  written before the list loaded, or the list could not be read). */
  serviceUnknown(name: string | undefined): boolean {
    return !!name && !this.services.names().includes(name);
  }
  readonly familyCounts = computed(() => {
    const counts: Record<string, number> = {};
    for (const c of this.connections()) {
      const k = this.family(c);
      counts[k] = (counts[k] ?? 0) + 1;
    }
    return counts;
  });
  readonly filtered = computed(() => {
    const q = this.filter().trim().toLowerCase();
    const fam = this.familyFilter();
    const svc = this.serviceFilter();
    return this.connections().filter((c) => {
      if (fam && this.family(c) !== fam) return false;
      if (svc === "none" ? !!c.service : svc && c.service !== svc) return false;
      if (!q) return true;
      return [
        c.name,
        c.service,
        this.connLabel(c),
        c.host,
        c.rest?.baseUrl,
        c.grpc?.target,
        c.nats?.servers,
        c.kafka?.bootstrapServers,
        c.mode,
      ]
        .filter(Boolean)
        .some((v) => String(v).toLowerCase().includes(q));
    });
  });
  /** The filtered list in family groups, empty groups dropped. */
  readonly grouped = computed(() =>
    this.families
      .map((f) => ({
        ...f,
        items: this.filtered().filter((c) => this.family(c) === f.key),
      }))
      .filter((g) => g.items.length > 0),
  );
  toggleFamily(key: string): void {
    this.familyFilter.set(this.familyFilter() === key ? null : key);
  }
  clearFilters(): void {
    this.filter.set("");
    this.familyFilter.set(null);
    this.serviceFilter.set("");
  }

  /** Where the connection points, in one line, for the list and the header. */
  endpoint(c: Connection): string {
    switch (c.adapter as string) {
      case "grpc":
        return c.grpc?.target || "";
      case "http":
        return c.rest?.baseUrl || "";
      case "nats":
        return c.nats?.servers || "";
      case "kafka":
        return (
          c.kafka?.bootstrapServers || (c.host ? `${c.host}:${c.port}` : "")
        );
      case "db_probe_core":
      case "db_probe_switch":
        return c.db?.dbname
          ? `${c.db.engine} · ${c.db.dbname}`
          : c.db?.engine || "";
      default:
        return c.host ? `${c.host}:${c.port}` : "";
    }
  }

  setMode(d: Connection, mode: "outbound" | "inbound"): void {
    if (d.mode === mode) return;
    d.mode = mode;
    this.markDirty();
  }

  /** One-line state of a collapsed section, so nothing is hidden by folding. */
  framingSummary(d: Connection): string {
    return framingSummary(d.framing);
  }
  correlationSummary(d: Connection): string {
    const c = d.correlation;
    const parts = [`DE ${c.field || "?"}`];
    if (c.autoGenerate) parts.push("auto STAN");
    return parts.join(" · ");
  }
  headerEchoSummary(d: Connection): string {
    const h = d.headerEcho;
    return `${h.headerBytes}-byte header · ${h.responseCommandBytes}+${h.errorFieldBytes} reply bytes`;
  }
  sessionSummary(d: Connection): string {
    const parts = [d.signOn ? "sign-on" : "no sign-on"];
    parts.push(
      d.keepalive.enabled
        ? `keep-alive ${d.keepalive.intervalSec} s`
        : "no keep-alive",
    );
    parts.push(`timeout ${d.responseTimeoutSec} s`);
    if (d.healthCheck?.mode && d.healthCheck.mode !== "probe")
      parts.push(`health: ${d.healthCheck.mode}`);
    return parts.join(" · ");
  }
  overridesSummary(): string {
    const n = this.overrideEnvList().filter(
      (e) => this.rowsFor(e.name).length,
    ).length;
    return n ? `${n} environment${n === 1 ? "" : "s"} overridden` : "none";
  }

  @HostListener("document:keydown", ["$event"])
  onKeydown(ev: KeyboardEvent): void {
    if (
      (ev.metaKey || ev.ctrlKey) &&
      ev.key.toLowerCase() === "s" &&
      this.draft()
    ) {
      ev.preventDefault();
      if (this.dirty()) this.save();
    }
  }

  /** How a reply finds its request, in one sentence. */
  correlationExplain(d: Connection): string {
    const c = d.correlation;
    const de = c.field || "11";
    const parts = [
      `A reply is matched to the request that carries the same DE ${de}` +
        (c.autoGenerate && de === "11"
          ? " (a fresh STAN is generated when the step sets none)"
          : "") +
        ", whatever its MTI.",
      `A request waits ${d.responseTimeoutSec} s for it; a reply nothing is waiting for is logged and dropped.`,
    ];
    return parts.join(" ");
  }

  /** What happens at connect, as steps. */
  sessionSteps(d: Connection): { icon: string; text: string }[] {
    const inbound = d.mode === "inbound";
    const steps: { icon: string; text: string }[] = [];
    if (inbound) {
      steps.push({
        icon: "server",
        text: `Bind ${d.host || "0.0.0.0"}:${d.port || "a free port"} and accept clients; every client gets its own session.`,
      });
    } else {
      steps.push({
        icon: "send",
        text:
          `Dial ${d.host || "the host"}:${d.port || "?"}, giving up after ${d.connectTimeoutSec} s` +
          (d.poolSize && d.poolSize > 1
            ? `, ${d.poolSize} sockets in rotation`
            : "") +
          ".",
      });
    }
    if (d.protocol === "iso8583") {
      steps.push(
        d.signOn
          ? {
              icon: "key",
              text: inbound
                ? "Expect a sign-on (0800) from the client and answer it (0810) before traffic."
                : "Send a sign-on (0800 network management) and wait for the 0810 before any request.",
            }
          : {
              icon: "minus",
              text: "No sign-on: traffic starts on the first request.",
            },
      );
      steps.push(
        d.keepalive.enabled
          ? {
              icon: "activity",
              text: `Every ${d.keepalive.intervalSec} s of silence, ${inbound ? "answer the client's" : "send an"} echo (0800) so the link is known alive.`,
            }
          : {
              icon: "minus",
              text: "No keep-alive: an idle link is not probed.",
            },
      );
    }
    if (!inbound) {
      const h = d.healthCheck;
      steps.push({
        icon: "activity",
        text:
          h.mode === "connect"
            ? `Test connection / diagnostics send nothing and call the link healthy when the socket is still open after ${h.settleMs || 200} ms.`
            : h.mode === "message"
              ? "Test connection / diagnostics send the configured health-check message and expect the host to answer it."
              : `Test connection / diagnostics send ${d.signOn ? "the sign-on" : "a default 0800 echo"} and expect the host to answer it.`,
      });
    }
    steps.push({
      icon: "clock",
      text: inbound
        ? `Each request is answered by the participant flow; a client that goes quiet is dropped when the socket closes.`
        : `Each request waits ${d.responseTimeoutSec} s for its correlated reply, then fails the step as a timeout.`,
    });
    steps.push({
      icon: "undo",
      text: inbound
        ? "Stopping the network closes the listener and every client session."
        : "A dropped socket fails in-flight requests; the next step reconnects and signs on again.",
    });
    return steps;
  }

  /** Kafka: SASL fields apply (SASL_PLAINTEXT / SASL_SSL). */
  kafkaSasl(d: Connection): boolean {
    return kafkaUsesSasl(d.kafka.securityProtocol);
  }
  /** Kafka: the CA certificate applies (SSL / SASL_SSL). */
  kafkaTls(d: Connection): boolean {
    return kafkaUsesTls(d.kafka.securityProtocol);
  }
  /** Kafka codec choices (ADR-0016 adds Avro with a Schema Registry). */
  readonly kafkaCodecs = KAFKA_CODECS;
  /** What blocks saving a Kafka connection's Avro settings (empty = fine). */
  kafkaAvroProblems(d: Connection): string[] {
    return kafkaAvroProblems(d.kafka);
  }

  /** Error text for the Kafka static-headers JSON ("" when fine). */
  kafkaHeadersError(d: Connection): string {
    const t = (d.kafka.headersJson ?? "").trim();
    if (!t) return "";
    try {
      return parseJsonObject(t) === null
        ? 'Headers must be a JSON object, e.g. {"source": "payprobe"}.'
        : "";
    } catch (e) {
      return `Headers is not valid JSON: ${(e as Error).message}`;
    }
  }

  /** How messages move for a Kafka connection, given its direction. */
  kafkaFlow(d: Connection): string {
    const k = d.kafka;
    const list = (s: string) =>
      (s || "")
        .split(/[\n,]/)
        .map((x) => x.trim())
        .filter(Boolean);
    const servers = list(k.bootstrapServers);
    const broker = servers.length
      ? servers.length + " bootstrap brokers"
      : `${d.host || "the broker"}:${d.port || 9092}`;
    const codec =
      k.codec === "iso8583"
        ? "ISO 8583"
        : k.codec === "bytes"
          ? "raw bytes"
          : k.codec === "avro"
            ? "Avro (schema from the registry)"
            : "JSON";
    if (d.mode === "inbound") {
      const topics = list(k.topics);
      const shown = topics.length ? topics : k.topic ? [k.topic] : [];
      return (
        `Connects to ${broker} and consumes ${shown.length ? shown.join(", ") : "its topics"}` +
        ` in consumer group ${k.groupId ? `"${k.groupId}"` : "payprobe.flow.<flow id> (the default)"}` +
        `; each record is decoded as ${codec}, handled by the participant flow and answered on the request's reply-topic header` +
        (k.replyTopic ? `, else on ${k.replyTopic}.` : ".")
      );
    }
    return (
      `Connects to ${broker} and produces to "${k.topic || "the topic"}" as ${codec} (acks ${k.acks})` +
      (k.replyTopic
        ? `; a request waits ${k.requestTimeoutSec} s for the reply with the same correlation id on ${k.replyTopic}.`
        : "; set a reply topic to use request/reply.")
    );
  }

  /** How messages move for a NATS connection, given its direction. */
  natsFlow(d: Connection): string {
    const n = d.nats;
    const broker = n.servers?.trim()
      ? n.servers.trim().split(/\s+/).length + " servers"
      : `${d.host || "the broker"}:${d.port || 4222}`;
    const codec =
      n.codec === "iso8583"
        ? "ISO 8583"
        : n.codec === "bytes"
          ? "raw bytes"
          : "JSON";
    if (d.mode === "inbound") {
      const subs = (n.subjects || "")
        .split(/[\n,]/)
        .map((x) => x.trim())
        .filter(Boolean);
      return (
        `Connects to ${broker} and subscribes to ${subs.length ? subs.join(", ") : "its subjects"}` +
        (n.queueGroup
          ? ` in queue group “${n.queueGroup}” (instances share the load)`
          : "") +
        `; each message is decoded as ${codec}, handled by the participant flow and answered on the reply subject.` +
        (n.jetstreamStream
          ? ` Messages are also durable on JetStream stream ${n.jetstreamStream}.`
          : "")
      );
    }
    return (
      `Connects to ${broker} and requests on “${n.subject || "the subject"}” as ${codec}, waiting ${n.requestTimeoutSec} s for a reply on the inbox.` +
      (n.jetstreamStream
        ? ` Publishes land on JetStream stream ${n.jetstreamStream}.`
        : "")
    );
  }

  /** What a gRPC connection does in one line. */
  grpcSummary(d: Connection): string {
    const g = d.grpc;
    const schema =
      g.schemaSource === "descriptor"
        ? "schema from a descriptor set"
        : g.schemaSource === "proto"
          ? `schema from ${g.protoFiles.length || "the"} .proto file${g.protoFiles.length === 1 ? "" : "s"}`
          : "schema discovered by server reflection at connect";
    return (
      `Calls ${g.target || "the target"} over ${g.tlsEnabled ? "TLS" : "plaintext"}, ${schema}, ` +
      `${g.actions.length} named action${g.actions.length === 1 ? "" : "s"}` +
      (g.metadata.length
        ? `, ${g.metadata.length} metadata header${g.metadata.length === 1 ? "" : "s"} on every call`
        : "") +
      `, ${g.timeoutSec} s per call.`
    );
  }

  private fmtVal(v: unknown): string {
    if (v === undefined) return "—";
    if (v !== null && typeof v === "object") return JSON.stringify(v);
    return String(v);
  }

  readonly draft = signal<Connection | null>(null);
  readonly originalName = signal<string | null>(null);
  readonly dirty = signal(false);
  readonly showExport = signal(true);
  readonly testing = signal(false);
  readonly testResult = signal<ConnectionTestResult | null>(null);

  readonly connections = this.store.connections;

  /** Other connection names — candidates for the `extends` dropdown. */
  readonly extendsOptions = computed(() =>
    this.connections()
      .map((i) => i.name)
      .filter((n) => n && n !== this.originalName()),
  );

  isActive(i: Connection): boolean {
    return this.originalName() === i.name && this.draft() !== null;
  }

  /** Live-probe the connection currently in the form (no save needed). */
  /** Add/remove gRPC metadata and action rows (edited in the form). */
  addMeta(): void {
    this.draft()?.grpc.metadata.push({ key: "", value: "" });
    this.markDirty();
  }
  removeMeta(idx: number): void {
    this.draft()?.grpc.metadata.splice(idx, 1);
    this.markDirty();
  }
  addAction(): void {
    this.draft()?.grpc.actions.push({ name: "", method: "" });
    this.markDirty();
  }
  removeAction(idx: number): void {
    this.draft()?.grpc.actions.splice(idx, 1);
    this.markDirty();
  }

  /** Whether a .proto file is being dragged over the drop zone (for styling). */
  readonly protoDragOver = signal(false);

  /** Add an empty .proto file row (the user pastes source into it). */
  addProtoFile(): void {
    const g = this.draft()?.grpc;
    if (!g) return;
    const n = g.protoFiles.length;
    g.protoFiles.push({
      name: n ? `service_${n}.proto` : "service.proto",
      text: "",
    });
    this.markDirty();
  }
  removeProtoFile(idx: number): void {
    this.draft()?.grpc.protoFiles.splice(idx, 1);
    this.markDirty();
  }

  /** Add files chosen via the file picker. */
  onProtoFilesPicked(event: Event): void {
    const input = event.target as HTMLInputElement;
    if (input.files) this.ingestProtoFiles(input.files);
    input.value = ""; // allow re-picking the same file
  }

  onProtoDragOver(event: DragEvent): void {
    event.preventDefault();
    this.protoDragOver.set(true);
  }
  onProtoDragLeave(): void {
    this.protoDragOver.set(false);
  }
  onProtoDrop(event: DragEvent): void {
    event.preventDefault();
    this.protoDragOver.set(false);
    if (event.dataTransfer?.files?.length)
      this.ingestProtoFiles(event.dataTransfer.files);
  }

  /** Read dropped/picked files as text and add (or replace by name) proto rows. */
  private ingestProtoFiles(files: FileList): void {
    const g = this.draft()?.grpc;
    if (!g) return;
    let added = 0;
    for (const file of Array.from(files)) {
      if (!/\.proto$/i.test(file.name)) {
        this.ui.toast("error", `Skipped “${file.name}” — only .proto files.`);
        continue;
      }
      added++;
      file.text().then((text) => {
        const existing = g.protoFiles.find((f) => f.name === file.name);
        if (existing) existing.text = text;
        else g.protoFiles.push({ name: file.name, text });
        this.markDirty();
      });
    }
    if (added) this.markDirty();
  }

  testConnection(): void {
    const d = this.draft();
    if (!d) return;
    if (!hasAddress(d)) {
      this.ui.toast(
        "error",
        d.adapter === "grpc"
          ? "Set a target (or host/port) before testing."
          : "Set a host before testing.",
      );
      return;
    }
    this.testing.set(true);
    this.testResult.set(null);
    this.store.test(d).subscribe({
      next: (res) => {
        this.testing.set(false);
        this.testResult.set(res);
        this.ui.toast(
          res.ok ? "success" : "error",
          res.ok
            ? `Connected (${res.latency_ms} ms)` +
                (res.detail ? ` · ${res.detail}` : "")
            : `Failed: ${res.error}`,
        );
      },
      error: () => {
        this.testing.set(false);
        this.testResult.set({
          ok: false,
          latency_ms: 0,
          error: "request failed",
        });
        this.ui.toast("error", "Test failed — is the orchestrator running?");
      },
    });
  }

  /** Duplicate the current connection into a new, unsaved draft. */
  clone(): void {
    const d = this.draft();
    if (!d) return;
    const copy = structuredClone(d);
    let name = `${d.name}_copy`;
    let n = 2;
    while (this.store.nameExists(name)) name = `${d.name}_copy${n++}`;
    copy.name = name;
    this.draft.set(copy);
    this.initOverrideRows(copy);
    this.initExtraJson(copy);
    this.originalName.set(null); // unsaved -> save() will create
    this.dirty.set(true);
    this.testResult.set(null);
  }

  /** The "+ New connection" type picker (ADR-0017 decision 3). */
  readonly pickerOpen = signal(false);

  /** A blank draft in the full editor, for `adapter` (the picker's *Full
   *  editor*); the port follows the adapter's default as on a switch. */
  /** The service a connection created now starts in: the one the list is
   *  filtered by, when it is a service ("none" and "" are not). */
  readonly newService = computed(() => {
    const svc = this.serviceFilter();
    return svc && svc !== "none" ? svc : "";
  });

  newConnection(adapter: AdapterImpl = "tcp"): void {
    const blank = blankConnection();
    if (this.newService()) blank.service = this.newService();
    if (adapter !== "tcp") {
      blank.adapter = adapter;
      blank.port =
        ({ nats: 4222, kafka: 9092 } as Record<string, number>)[adapter] ??
        7000;
    }
    this.draft.set(blank);
    this.initOverrideRows(blank);
    this.initExtraJson(blank);
    this.originalName.set(null);
    this.dirty.set(false);
  }

  edit(i: Connection): void {
    const copy = structuredClone(i);
    this.draft.set(copy);
    this.initOverrideRows(copy);
    this.initExtraJson(copy);
    this.originalName.set(i.name);
    this.dirty.set(false);
  }

  cancel(): void {
    this.draft.set(null);
    this.originalName.set(null);
    this.dirty.set(false);
  }

  markDirty(): void {
    this.dirty.set(true);
  }

  /** On an unsaved draft only: switching the adapter while the port still
   *  holds one of the defaults (the blank form's 7000, NATS 4222, Kafka 9092)
   *  moves it to the new adapter's default. Any other port is kept, and a
   *  saved connection's port is never changed by switching its adapter. */
  onAdapterChange(d: Connection): void {
    const defaults: Record<string, number> = { nats: 4222, kafka: 9092 };
    const known = new Set([7000, ...Object.values(defaults)]);
    const unsaved = this.originalName() === null;
    if (unsaved && (d.port == null || known.has(Number(d.port)))) {
      d.port = defaults[d.adapter] ?? 7000;
    }
    this.markDirty();
  }

  save(): void {
    const d = this.draft();
    if (!d) return;
    const name = d.name.trim();
    if (!name) {
      this.ui.toast("error", "Give the connection a name.");
      return;
    }
    if (this.store.nameExists(name, this.originalName() ?? undefined)) {
      this.ui.toast("error", `A connection named “${name}” already exists.`);
      return;
    }
    if (!hasAddress(d)) {
      this.ui.toast(
        "error",
        d.adapter === "grpc"
          ? "A target (or host/port) is required — or inherit one via Extends."
          : "Host is required (or inherit one via Extends).",
      );
      return;
    }
    if (d.adapter === "grpc" && !d.extends) {
      const g = d.grpc;
      if (
        g.schemaSource === "descriptor" &&
        !g.descriptorSetPath.trim() &&
        !g.descriptorSetB64.trim()
      ) {
        this.ui.toast("error", "Descriptor set source needs a path or base64.");
        return;
      }
      const hasProtoFile = g.protoFiles.some(
        (f) => f.name.trim() && f.text.trim(),
      );
      if (g.schemaSource === "proto" && !hasProtoFile && !g.protoPaths.trim()) {
        this.ui.toast(
          "error",
          "Add a .proto file (paste/drop) or list worker-host paths.",
        );
        return;
      }
    }
    if (this.extraJsonError()) {
      this.ui.toast("error", this.extraJsonError());
      return;
    }
    if (d.adapter === "kafka" && this.kafkaHeadersError(d)) {
      this.ui.toast("error", this.kafkaHeadersError(d));
      return;
    }
    if (d.adapter === "kafka" && this.kafkaAvroProblems(d).length) {
      this.ui.toast("error", this.kafkaAvroProblems(d)[0]);
      return;
    }
    if (d.adapter === "tcp") {
      // The same checks the worker makes at connect (worker/adapters/tcp), so
      // the error shows here, not as "health check failed" on Test connection.
      let hc: Record<string, unknown>;
      try {
        hc = healthCheckToApi(d.healthCheck);
      } catch (e) {
        this.ui.toast(
          "error",
          `health_check.payload is not valid JSON: ${(e as Error).message}`,
        );
        return;
      }
      if (
        d.healthCheck.payloadJson.trim() &&
        parseJsonObject(d.healthCheck.payloadJson) === null
      ) {
        this.ui.toast("error", "health_check.payload must be a JSON object.");
        return;
      }
      if (d.healthCheck.mode === "message" && !hc["payload"] && !hc["action"]) {
        this.ui.toast(
          "error",
          "health_check.mode 'message' needs the message to send: health_check.payload (and/or action).",
        );
        return;
      }
    }
    d.name = name;
    d.environmentOverrides = this.serializeOverrides();
    const original = this.originalName();
    const write = () =>
      this.store.save(d, original ?? undefined).subscribe({
        next: () => {
          this.originalName.set(name);
          this.dirty.set(false);
          this.ui.toast("success", `Saved connection “${name}”`);
        },
        error: (err) =>
          this.ui.toast(
            "error",
            this.apiError(err, "Save failed — is the service running?"),
          ),
      });
    if (original && original !== name) {
      // A rename writes the new name and deletes the old one: the second
      // way this page deletes a connection (ADR-0022 item 24).
      void this.confirmRename(original, name).then((ok) => {
        if (ok) write();
      });
      return;
    }
    write();
  }

  /** A rename does not repoint the steps and groups that name the old name.
   *  Ask only when a scenario names it, or when that could not be read. */
  private async confirmRename(
    original: string,
    name: string,
  ): Promise<boolean> {
    const notice = renameNotice(
      original,
      name,
      await firstValueFrom(this.store.usage(original)),
    );
    if (!notice) return true;
    return this.ui.confirm(notice.message, {
      title: "Rename connection",
      confirmLabel: notice.confirmLabel,
      details: notice.details,
      danger: true,
    });
  }

  /** Delete after the person saw who uses the connection. The registry's
   *  delete route asks nothing (ADR-0022 item 24: the assistant's journal
   *  revert deletes through it), so the question is asked here. The name is
   *  the stored one: a name typed into the form and not saved is no record. */
  async remove(i: Connection): Promise<void> {
    const name = this.originalName() ?? i.name;
    const notice = deleteNotice(
      name,
      await firstValueFrom(this.store.usage(name)),
    );
    const ok = await this.ui.confirm(notice.message, {
      title: "Delete connection",
      confirmLabel: notice.confirmLabel,
      details: notice.details,
      danger: true,
    });
    if (!ok) return;
    this.store.remove(name).subscribe({
      next: () => {
        if (this.originalName() === name) this.cancel();
        this.ui.toast("success", `Deleted “${name}”`);
      },
      error: () => this.ui.toast("error", "Delete failed."),
    });
  }

  async copyExport(): Promise<void> {
    try {
      await navigator.clipboard.writeText(this.store.adaptersJson());
      this.ui.toast("success", "Copied adapters JSON to clipboard.");
    } catch {
      this.ui.toast(
        "error",
        "Clipboard unavailable — select and copy manually.",
      );
    }
  }

  downloadExport(): void {
    const blob = new Blob([this.store.adaptersJson()], {
      type: "application/json",
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "adapters.json";
    a.click();
    URL.revokeObjectURL(url);
  }
}
