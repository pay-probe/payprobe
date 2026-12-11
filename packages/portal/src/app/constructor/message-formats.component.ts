import {
  Component,
  ElementRef,
  OnInit,
  ViewChild,
  computed,
  inject,
  signal,
  ChangeDetectionStrategy,
} from "@angular/core";
import { FormsModule } from "@angular/forms";

import { ThemeService } from "../shared/theme.service";
import { UiService } from "../shared/ui.service";
import { ScenarioApiService } from "./scenario-api.service";
import {
  Iso8583Field,
  MessageFormat,
  MessageFormatDraft,
  Protocol,
} from "./scenario.models";
import { PageHeaderComponent } from "../shared/ui/page-header.component";
import { IsoMappingEditorComponent } from "./iso-mapping-editor.component";
import {
  PresenceRule,
  buildPresence,
  parseMtis,
  parsePresence,
} from "./iso-mapping.model";
import {
  FormatExportFile,
  ImportConflictMode,
  TransferNotice,
  exportFilename,
  exportNotice,
  importNotice,
  isConflictDetail,
  newCount,
  replaceQuestion,
  skipQuestion,
} from "./message-format-transfer.model";

interface Iso8583Row extends Iso8583Field {
  de: string;
  /** Field-spec keys the table does not edit (a per-field `encoding`
   *  override, ADR-0011), carried through a save untouched. */
  extra: Record<string, unknown>;
}

interface EditFormat {
  id: string;
  protocol: Protocol;
  name: string;
  version: string;
  group: string;
  description: string;
  builtin: boolean;
  isNew: boolean;
  // iso8583
  encoding: string;
  /** An `encoding` stored as an axis dict ({bitmap, numeric, ...}); the form
   *  shows it read-only and saves it back unchanged. */
  encodingAxes: Record<string, unknown> | null;
  /** definition.bitmap_encoding: "" (follow the encoding profile) | hex | binary | ebcdic. */
  bitmapEncoding: string;
  rows: Iso8583Row[];
  /** definition.mti: the MTI menu of a step bound to this format. */
  mtis: string[];
  /** definition.presence: mandatory / conditional DEs per MTI. */
  rules: PresenceRule[];
  /** Definition keys the form does not edit (mac, …), carried
   *  through a save untouched instead of being dropped. */
  extras: Record<string, unknown>;
  // iso20022
  messageType: string;
  namespace: string;
  root: string;
}

const LEN_TYPES = ["fixed", "llvar", "lllvar", "llllvar", "lllllvar"];
const BITMAP_ENCODINGS = ["hex", "binary", "ebcdic"];
/** Definition keys the form edits itself; everything else is an extra. */
const EDITED_KEYS = new Set([
  "encoding",
  "bitmap_encoding",
  "fields",
  "mti",
  "presence",
  "message_type",
  "namespace",
  "root",
]);
const FIELD_TYPES = ["n", "an", "ans", "b", "z"];

/**
 * Message Formats manager — maintain versioned ISO8583 / ISO20022 specs per
 * integration. Clone a built-in to make an editable version, tweak the field
 * table (ISO8583) or message type (ISO20022), and reuse it across flows.
 * Export writes custom formats to a JSON file; Import creates them from one,
 * keeping their ids, so a dialect moves between installations.
 */
@Component({
  selector: "app-message-formats",
  standalone: true,
  imports: [PageHeaderComponent, FormsModule, IsoMappingEditorComponent],
  templateUrl: "./message-formats.component.html",
  changeDetection: ChangeDetectionStrategy.Eager,
  styleUrl: "./message-formats.component.scss",
})
export class MessageFormatsComponent implements OnInit {
  readonly theme = inject(ThemeService);
  private readonly api = inject(ScenarioApiService);
  private readonly ui = inject(UiService);

  readonly lenTypes = LEN_TYPES;
  readonly bitmapEncodings = BITMAP_ENCODINGS;
  readonly fieldTypes = FIELD_TYPES;

  readonly formats = signal<MessageFormat[]>([]);
  readonly draft = signal<EditFormat | null>(null);
  readonly loading = signal(true);
  readonly saving = signal(false);
  readonly dirty = signal(false);
  readonly error = signal<string | null>(null);

  @ViewChild("importInput")
  importInput?: ElementRef<HTMLInputElement>;
  readonly importing = signal(false);
  /** Result of the last export or import, shown until dismissed. */
  readonly notice = signal<TransferNotice | null>(null);
  /** Formats an operator created: what "Export all" writes. */
  readonly customCount = computed(
    () => this.formats().filter((f) => !f.builtin).length,
  );

  /** Per-protocol sections, each split into named sub-groups. */
  readonly groups = computed(() => {
    const protos: { protocol: Protocol; label: string }[] = [
      { protocol: "iso8583", label: "ISO 8583" },
      { protocol: "iso20022", label: "ISO 20022" },
    ];
    return protos.map((p) => {
      const items = this.formats().filter((f) => f.protocol === p.protocol);
      const byGroup = new Map<string, MessageFormat[]>();
      for (const f of items) {
        const key =
          (f.group ?? "").trim() || (f.builtin ? "Standard" : "Ungrouped");
        byGroup.set(key, [...(byGroup.get(key) ?? []), f]);
      }
      const rank = (n: string) =>
        n === "Standard" ? 0 : n === "Ungrouped" ? 2 : 1;
      const subgroups = [...byGroup.entries()]
        .map(([name, list]) => ({ name, items: list }))
        .sort(
          (a, b) => rank(a.name) - rank(b.name) || a.name.localeCompare(b.name),
        );
      return { ...p, count: items.length, subgroups };
    });
  });

  /** Existing custom group names, for the editor's datalist. */
  readonly groupNames = computed(() => {
    const names = new Set<string>();
    for (const f of this.formats()) {
      const g = (f.group ?? "").trim();
      if (g && g !== "Standard") names.add(g);
    }
    return [...names].sort();
  });

  ngOnInit(): void {
    this.reload();
  }

  reload(selectId?: string, then?: () => void): void {
    this.loading.set(true);
    this.api.formats().subscribe({
      next: (list) => {
        this.formats.set(list);
        this.loading.set(false);
        then?.();
        if (selectId) {
          const f = list.find((x) => x.id === selectId);
          if (f) this.draft.set(this.toEdit(f));
        }
      },
      error: () => {
        this.loading.set(false);
        this.error.set(
          "Could not load formats — is the scenario service on :8000?",
        );
      },
    });
  }

  // -- selection -----------------------------------------------------------

  isActive(f: MessageFormat): boolean {
    const d = this.draft();
    return !!d && !d.isNew && d.id === f.id;
  }

  async edit(f: MessageFormat): Promise<void> {
    if (!(await this.confirmDiscard())) return;
    this.draft.set(this.toEdit(f));
    this.dirty.set(false);
  }

  async newFormat(protocol: Protocol): Promise<void> {
    if (!(await this.confirmDiscard())) return;
    this.draft.set({
      id: "",
      protocol,
      name: "",
      version: "1",
      group: "",
      description: "",
      builtin: false,
      isNew: true,
      encoding: "ascii",
      encodingAxes: null,
      bitmapEncoding: "",
      extras: {},
      mtis: [],
      rules: [],
      rows:
        protocol === "iso8583"
          ? [
              {
                de: "2",
                name: "PAN",
                len_type: "llvar",
                length: 19,
                type: "n",
                extra: {},
              },
            ]
          : [],
      messageType: protocol === "iso20022" ? "pacs.008.001.08" : "",
      namespace:
        protocol === "iso20022"
          ? "urn:iso:std:iso:20022:tech:xsd:pacs.008.001.08"
          : "",
      root: "Document",
    });
    this.dirty.set(false);
  }

  async cancel(): Promise<void> {
    if (!(await this.confirmDiscard())) return;
    this.draft.set(null);
    this.dirty.set(false);
  }

  private async confirmDiscard(): Promise<boolean> {
    if (!this.dirty()) return true;
    return this.ui.confirm("Discard unsaved changes to this format?", {
      title: "Discard changes",
      confirmLabel: "Discard",
    });
  }

  json(v: unknown): string {
    return JSON.stringify(v);
  }

  hasExtra(r: Iso8583Row): boolean {
    return Object.keys(r.extra ?? {}).length > 0;
  }

  markDirty(): void {
    this.dirty.set(true);
  }

  addRow(): void {
    const d = this.draft();
    if (d) {
      d.rows.push({
        de: "",
        name: "",
        len_type: "fixed",
        length: 0,
        type: "n",
        extra: {},
      });
      this.markDirty();
    }
  }

  removeRow(i: number): void {
    const d = this.draft();
    if (d) {
      d.rows.splice(i, 1);
      this.markDirty();
    }
  }

  // -- conversion ----------------------------------------------------------

  private toEdit(f: MessageFormat): EditFormat {
    const def = (f.definition ?? {}) as Record<string, any>;
    const fields = (def["fields"] ?? {}) as Record<string, Iso8583Field>;
    const rows: Iso8583Row[] = Object.entries(fields)
      .map(([de, v]) => {
        const { name, len_type, length, type, ...extra } = v;
        return { de, name, len_type, length, type, extra };
      })
      .sort((a, b) => Number(a.de) - Number(b.de));
    return {
      id: f.id,
      protocol: f.protocol,
      name: f.name,
      version: f.version,
      group: f.group ?? "",
      description: f.description,
      builtin: f.builtin,
      isNew: false,
      encoding: typeof def["encoding"] === "string" ? def["encoding"] : "ascii",
      encodingAxes:
        def["encoding"] && typeof def["encoding"] === "object"
          ? (def["encoding"] as Record<string, unknown>)
          : null,
      bitmapEncoding: def["bitmap_encoding"] ?? "",
      extras: Object.fromEntries(
        Object.entries(def).filter(([k]) => !EDITED_KEYS.has(k)),
      ),
      rows,
      mtis: parseMtis(def["mti"]),
      rules: parsePresence(def["presence"]),
      messageType: def["message_type"] ?? "",
      namespace: def["namespace"] ?? "",
      root: def["root"] ?? "Document",
    };
  }

  private toDraft(d: EditFormat): MessageFormatDraft {
    let definition: Record<string, unknown>;
    if (d.protocol === "iso8583") {
      const fields: Record<string, Iso8583Field> = {};
      for (const r of d.rows) {
        if (!r.de.toString().trim()) continue;
        fields[r.de.toString().trim()] = {
          ...r.extra,
          name: r.name,
          len_type: r.len_type,
          length: Number(r.length) || 0,
          type: r.type,
        };
      }
      definition = {
        ...d.extras,
        encoding: d.encodingAxes ?? (d.encoding || "ascii"),
        fields,
      };
      if (d.bitmapEncoding) definition["bitmap_encoding"] = d.bitmapEncoding;
      if (d.mtis.length) definition["mti"] = [...d.mtis];
      const presence = buildPresence(d.rules);
      if (presence) definition["presence"] = presence;
    } else {
      definition = {
        ...d.extras,
        message_type: d.messageType,
        namespace: d.namespace,
        root: d.root || "Document",
      };
    }
    return {
      protocol: d.protocol,
      name: d.name.trim(),
      version: d.version.trim() || "1",
      group: d.group.trim(),
      description: d.description,
      definition,
    };
  }

  // -- persistence ---------------------------------------------------------

  save(): void {
    const d = this.draft();
    if (!d) return;
    if (!d.name.trim()) {
      this.ui.toast("error", "Give the format a name.");
      return;
    }
    if (d.builtin) {
      this.ui.toast(
        "error",
        "Built-in formats are read-only — use Clone to edit.",
      );
      return;
    }
    this.saving.set(true);
    const draft = this.toDraft(d);
    const req = d.isNew
      ? this.api.createFormat(draft)
      : this.api.updateFormat(d.id, draft);
    req.subscribe({
      next: (saved) => {
        this.saving.set(false);
        this.dirty.set(false);
        this.ui.toast("success", `Saved “${saved.name}” v${saved.version}`);
        this.reload(saved.id);
      },
      error: (err) => {
        this.saving.set(false);
        this.ui.toast("error", err?.error?.detail || "Save failed.");
      },
    });
  }

  clone(f: MessageFormat | EditFormat): void {
    this.api
      .cloneFormat(f.id, { name: `${f.name} (copy)`, version: "1" })
      .subscribe({
        next: (created) => {
          this.ui.toast("success", `Cloned to “${created.name}”`);
          this.dirty.set(false);
          this.reload(created.id);
        },
        error: () => this.ui.toast("error", "Clone failed."),
      });
  }

  async remove(d: EditFormat): Promise<void> {
    if (d.builtin) {
      this.ui.toast(
        "error",
        "Built-in formats cannot be deleted — clone instead.",
      );
      return;
    }
    const ok = await this.ui.confirm(
      `Delete format “${d.name}”? This cannot be undone.`,
      {
        title: "Delete format",
        confirmLabel: "Delete",
      },
    );
    if (!ok) return;
    this.api.deleteFormat(d.id).subscribe({
      next: () => {
        this.ui.toast("success", `Deleted “${d.name}”`);
        this.draft.set(null);
        this.dirty.set(false);
        this.reload();
      },
      error: () => this.ui.toast("error", "Delete failed."),
    });
  }

  // -- export / import -----------------------------------------------------

  /** Download the saved version of one custom format. */
  exportOne(d: EditFormat): void {
    this.api.exportFormat(d.id).subscribe({
      next: (file) =>
        this.download(file, exportFilename(d.name, d.version, d.id)),
      error: (err) =>
        this.ui.toast("error", this.detailText(err, "Export failed.")),
    });
  }

  /** Download every custom format as one file. */
  exportAll(): void {
    this.api.exportFormats().subscribe({
      next: (file) => this.download(file, "message-formats.json"),
      error: (err) =>
        this.ui.toast("error", this.detailText(err, "Export failed.")),
    });
  }

  private download(file: FormatExportFile, filename: string): void {
    const blob = new Blob([JSON.stringify(file, null, 2) + "\n"], {
      type: "application/json",
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
    const notice = exportNotice(filename, file);
    // "Export all" stays enabled with an edited format open; say what it wrote.
    this.notice.set(
      this.dirty()
        ? {
            kind: "warn",
            text: `${notice.text} The file holds saved versions: the unsaved edits in the open format are not in it.`,
          }
        : notice,
    );
  }

  async pickImportFile(): Promise<void> {
    // An import can replace the open format, so unsaved edits go first.
    if (!(await this.confirmDiscard())) return;
    this.importInput?.nativeElement.click();
  }

  async onImportFile(event: Event): Promise<void> {
    const input = event.target as HTMLInputElement;
    const file = input.files?.[0];
    input.value = ""; // allow re-selecting the same file
    if (!file) return;
    this.runImport(file.name, await file.text(), "fail");
  }

  private runImport(
    file: string,
    content: string,
    mode: ImportConflictMode,
  ): void {
    this.importing.set(true);
    this.api.importFormats(content, mode).subscribe({
      next: (result) => {
        this.importing.set(false);
        const written = [...result.created, ...result.replaced];
        // Open the first imported format. With nothing written the editor
        // keeps what it shows.
        if (written.length) this.dirty.set(false);
        this.reload(written[0], () =>
          this.notice.set(
            importNotice(
              file,
              result,
              (id) => this.formats().find((f) => f.id === id)?.name ?? id,
            ),
          ),
        );
        if (written.length)
          this.ui.toast(
            "success",
            `Imported ${written.length} format${written.length === 1 ? "" : "s"}`,
          );
      },
      error: async (err) => {
        this.importing.set(false);
        const detail = err?.error?.detail;
        if (err?.status !== 409 || !isConflictDetail(detail)) {
          this.notice.set(null);
          this.ui.toast(
            "error",
            `Import rejected: ${this.detailText(err, "is the scenario service running?")}`,
          );
          return;
        }
        // Nothing was written. Ask what to do with the formats that exist.
        const question = replaceQuestion(detail);
        if (
          question &&
          (await this.ui.confirm(question, {
            title: "Replace existing formats",
            confirmLabel: "Replace",
            danger: true,
          }))
        ) {
          this.runImport(file, content, "replace");
        } else if (
          newCount(detail) > 0 &&
          (await this.ui.confirm(skipQuestion(detail), {
            title: "Import the new formats only",
            confirmLabel: "Import new",
          }))
        ) {
          this.runImport(file, content, "skip");
        } else {
          this.ui.toast("error", "Nothing was imported.");
        }
      },
    });
  }

  private detailText(err: unknown, fallback: string): string {
    const detail = (err as { error?: { detail?: unknown } })?.error?.detail;
    return typeof detail === "string" ? detail : fallback;
  }
}
