import {
  draftMatches,
  jsonParamText,
  jsonParamValue,
} from "./json-param.model";

describe("json param model", () => {
  it("stores a body with ${...} inside string values as an object", () => {
    const v = jsonParamValue('{"ASMS": {"ver": 1, "msgId": "${uuid}"}}');
    expect(v).toEqual({ ASMS: { ver: 1, msgId: "${uuid}" } });
  });

  it("keeps text that is not JSON as text", () => {
    expect(jsonParamValue('{"amount": ${vars.amount}}')).toBe(
      '{"amount": ${vars.amount}}',
    );
    expect(jsonParamValue("${step_1.response}")).toBe("${step_1.response}");
  });

  it("shows a stored object indented, a stored text as is", () => {
    expect(jsonParamText({ a: 1 })).toBe('{\n  "a": 1\n}');
    expect(jsonParamText("${x}")).toBe("${x}");
    expect(jsonParamText(undefined)).toBe("");
  });

  it("keeps a compact draft that parses to the stored value", () => {
    expect(draftMatches('{"a":1}', { a: 1 })).toBeTrue();
  });

  it("drops the draft when the stored value changed elsewhere", () => {
    expect(draftMatches('{"a":1}', { a: 2 })).toBeFalse();
    expect(draftMatches('{"a":', { a: 1 })).toBeFalse();
  });

  it("keeps a half-typed draft stored as text", () => {
    expect(draftMatches('{"a":', '{"a":')).toBeTrue();
  });

  it("treats an empty draft as an absent value", () => {
    expect(draftMatches("", undefined)).toBeTrue();
    expect(draftMatches("  ", { a: 1 })).toBeFalse();
  });
});
