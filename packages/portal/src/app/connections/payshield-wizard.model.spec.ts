import { toAdapterConfig } from "./connection.models";
import {
  PayShieldWizardForm,
  addressProblems,
  blankPayShieldWizard,
  nameStepProblems,
  ncFrame,
  toConnection,
} from "./payshield-wizard.model";

/** The payShield wizard (ADR-0017) saves a host-command client whose header
 *  width matches the HSM's setting. */
describe("payshield wizard model", () => {
  const form = (over: Partial<PayShieldWizardForm>): PayShieldWizardForm => ({
    ...blankPayShieldWizard(),
    ...over,
  });

  it("gates the name and the address", () => {
    expect(nameStepProblems(blankPayShieldWizard(), []).length).toBe(1);
    expect(nameStepProblems(form({ name: "HSM UAT" }), ["hsm_uat"])).toEqual([
      'A connection named "hsm_uat" already exists.',
    ]);
    expect(addressProblems(blankPayShieldWizard())).toEqual([
      "Enter the host (a name or an IP address).",
    ]);
    expect(addressProblems(form({ host: "hsm", port: 70000 }))).toEqual([
      "The port must be 1 to 65535.",
    ]);
  });

  it("draws NC under each header width", () => {
    expect(ncFrame(4)).toEqual([
      { kind: "len", text: "00 06" },
      { kind: "hdr", text: '"0001"' },
      { kind: "mti", text: '"NC"' },
    ]);
    expect(ncFrame(8)[0].text).toBe("00 0A");
  });

  it("saves the header width the adapter reads", () => {
    const c = toConnection(
      form({ name: "HSM UAT", host: " 10.0.2.10 ", headerLength: 6 }),
    );
    expect(toAdapterConfig(c)).toEqual({
      adapter: "payshield",
      host: "10.0.2.10",
      port: 1500,
      header: "000000",
    });
  });
});
