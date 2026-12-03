/**
 * A `json` step parameter edited as text (Message body, Headers, Match, ...).
 *
 * The payload stores the parsed value, so `${...}` references inside string
 * values stay addressable by later steps (`${step.request.payload.body.x}`).
 * Text that is not valid JSON (an unquoted `${vars.amount}`, a half-typed
 * object) is stored as the text itself, as before.
 */

/** Text -> the value the payload stores: parsed JSON, else the text. */
export function jsonParamValue(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

/** Stored value -> the text the editor shows: indented JSON, a stored text as
 *  is, an absent value as "". */
export function jsonParamText(stored: unknown): string {
  if (stored === undefined || stored === null) return "";
  if (typeof stored === "string") return stored;
  return JSON.stringify(stored, null, 2);
}

/** True when `draft` (what the user typed) still describes `stored`. The editor
 *  then keeps showing the draft instead of re-indenting it under the cursor;
 *  any other change (Raw JSON, undo, another step) shows `stored` formatted. */
export function draftMatches(draft: string, stored: unknown): boolean {
  if (draft.trim() === "")
    return stored === undefined || stored === null || stored === "";
  const parsed = jsonParamValue(draft);
  if (typeof parsed === "string" && parsed === draft) return stored === draft;
  return JSON.stringify(parsed) === JSON.stringify(stored);
}
