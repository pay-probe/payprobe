import { CONNECTION_FAMILIES, CONNECTION_TYPES } from "./connection-types";
import {
  badServerUrls,
  hostProblem,
  nameProblems,
  portProblem,
  serviceFromUrl,
  slugName,
} from "./wizard.model";

/** What every connection wizard shares (ADR-0017). */
describe("wizard shell model", () => {
  it("slugs names like scenario-service", () => {
    expect(slugName("Acq Host-UAT")).toBe("acq_host_uat");
    expect(slugName("!!!")).toBe("connection");
  });

  it("reads the service a wizard was opened for from the address", () => {
    expect(serviceFromUrl("/connections/new/kafka?service=card-switch")).toBe(
      "card-switch",
    );
    expect(serviceFromUrl("/connections/new/nats?a=1&service=hsm#top")).toBe(
      "hsm",
    );
    expect(serviceFromUrl("/connections/new/kafka")).toBe("");
    // only a name the registry could hold is taken from an address
    expect(serviceFromUrl("/connections/new/kafka?service=Card%20Switch")).toBe(
      "",
    );
    expect(serviceFromUrl("/connections/new/kafka?service=x")).toBe("");
  });

  it("checks names, hosts, ports and server lists", () => {
    expect(nameProblems(" ", [])).toEqual(["Give the connection a name."]);
    expect(nameProblems("X", ["x"])).toEqual([
      'A connection named "x" already exists.',
    ]);
    expect(hostProblem("tcp://h")).toContain("without a scheme");
    expect(hostProblem("10.0.0.1")).toBeNull();
    expect(portProblem(0)).not.toBeNull();
    expect(portProblem(0, true)).toBeNull();
    expect(badServerUrls("a:1, tls://b:2, c")).toEqual(["c"]);
  });

  it("offers every type, a wizard where one exists, each in a family", () => {
    const keys = CONNECTION_TYPES.map((t) => t.key);
    expect(keys).toEqual([
      "iso8583",
      "payshield",
      "db",
      "http",
      "grpc",
      "nats",
      "kafka",
    ]);
    expect(CONNECTION_TYPES.filter((t) => t.wizard).map((t) => t.key)).toEqual([
      "iso8583",
      "payshield",
      "nats",
      "kafka",
    ]);
    const fams = CONNECTION_FAMILIES.map((f) => f.key);
    expect(CONNECTION_TYPES.every((t) => fams.includes(t.family))).toBe(true);
  });
});
