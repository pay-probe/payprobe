import { toAdapterConfig } from "./connection.models";
import {
  NatsWizardForm,
  badPublishSubject,
  badSubscribeSubject,
  blankNatsWizard,
  directionProblems,
  serverProblems,
  subjectProblems,
  toConnection,
} from "./nats-wizard.model";

/** The NATS wizard (ADR-0017) saves what the editor would, never sends a
 *  JetStream block, and checks subjects the way NATS reads them. */
describe("nats wizard model", () => {
  const form = (over: Partial<NatsWizardForm>): NatsWizardForm => ({
    ...blankNatsWizard(),
    ...over,
  });

  it("gates direction, name and servers", () => {
    expect(directionProblems(blankNatsWizard(), []).length).toBe(2);
    expect(
      serverProblems(form({ servers: "n1:4222, nats://n2:4222" })),
    ).toEqual([]);
    expect(serverProblems(form({ servers: "n1, http://x" }))).toEqual([
      "Not host:port or nats://host:port: n1, http://x",
    ]);
    expect(
      serverProblems(form({ servers: "n1:4222", authKind: "token" })),
    ).toEqual(["Enter the token."]);
  });

  it("reads subjects the way NATS does", () => {
    expect(badPublishSubject("auth.request")).toBe(false);
    expect(badPublishSubject("auth.*")).toBe(true);
    expect(badPublishSubject("auth..x")).toBe(true);
    expect(badSubscribeSubject("auth.*.req")).toBe(false);
    expect(badSubscribeSubject("auth.>")).toBe(false);
    expect(badSubscribeSubject("auth.>.x")).toBe(true);
    expect(badSubscribeSubject("au*th")).toBe(true);
  });

  it("inbound needs subjects; outbound may leave the default subject empty", () => {
    expect(subjectProblems(form({ direction: "inbound" }))).toEqual([
      "Enter the subject(s) PayProbe answers on.",
    ]);
    expect(subjectProblems(form({ direction: "outbound" }))).toEqual([]);
  });

  it("probes the servers without subjects, saves them with", () => {
    const f = form({
      direction: "inbound",
      name: "NATS Issuer",
      servers: "n1:4222\nnats://n2:4222",
      authKind: "nkey",
      authValue: "SUAEXAMPLESEED",
      subjects: "auth.req, auth.rev",
      queueGroup: "issuers",
    });
    const probe = toAdapterConfig(toConnection(f, false));
    expect(probe["subjects"]).toBeUndefined();
    expect(probe["queue_group"]).toBeUndefined();
    const cfg = toAdapterConfig(toConnection(f));
    expect(cfg).toEqual({
      adapter: "nats",
      servers: ["nats://n1:4222", "nats://n2:4222"],
      subjects: ["auth.req", "auth.rev"],
      queue_group: "issuers",
      auth: { nkey_seed: "SUAEXAMPLESEED" },
    });
    expect(toConnection(f).mode).toBe("inbound");
    expect(cfg["jetstream"]).toBeUndefined();
  });

  it("carries the picked service on the connection, not in the adapter config (ADR-0022)", () => {
    const f = form({ name: "auth bus", servers: "n1:4222" });
    expect(toConnection(f).service).toBeFalsy();
    const picked = toConnection({ ...f, service: "card-switch" });
    expect(picked.service).toBe("card-switch");
    expect("service" in toAdapterConfig(picked)).toBeFalse();
  });
});
