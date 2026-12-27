/** Styles shared by the components of the Services page (one vocabulary for
 *  fields, chips, rows and section heads; colors come from the theme tokens). */
export const SERVICES_STYLES = `
  :host {
    display: block;
    color: var(--color-text);
  }
  .muted {
    color: var(--color-muted);
  }
  .spacer {
    flex: 1;
  }
  code {
    font-size: 0.8em;
    padding: 1px 5px;
    border-radius: 5px;
    background: var(--color-node);
  }
  .iconbtn {
    background: none;
    border: none;
    color: var(--color-muted);
    cursor: pointer;
    padding: 4px;
    border-radius: 6px;
    display: inline-flex;
  }
  .iconbtn:hover:not(:disabled) {
    background: var(--color-node);
    color: var(--color-text);
  }
  .linkbtn {
    background: none;
    border: none;
    padding: 0;
    color: var(--color-brand, #4a6fa5);
    cursor: pointer;
    font: inherit;
    text-decoration: underline;
  }
  a.link {
    color: var(--color-brand, #4a6fa5);
    text-decoration: none;
  }
  a.link:hover {
    text-decoration: underline;
  }
  .fld {
    display: flex;
    flex-direction: column;
    gap: 4px;
    font-size: 0.8rem;
    padding-left: 8px;
    border-left: 2px solid transparent;
  }
  .fld > span {
    color: var(--color-muted);
  }
  .fld input,
  .fld select,
  .fld textarea,
  .inline-input {
    padding: 0.45rem 0.6rem;
    border: 1px solid var(--color-border);
    border-radius: 8px;
    background: var(--color-bg);
    color: var(--color-text);
    font: inherit;
    font-size: 0.85rem;
  }
  .fld textarea {
    min-height: 84px;
    resize: vertical;
  }
  .fld small {
    color: var(--color-muted);
    font-size: 0.72rem;
  }
  /* a field whose value differs from the saved record */
  .fld--changed {
    border-left-color: var(--color-warning, #c78a2d);
  }
  .grid2 {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 0.7rem;
    margin-bottom: 0.8rem;
  }
  .chip {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 2px 9px;
    border: 1px solid var(--color-border);
    border-radius: 999px;
    background: var(--color-card);
    font-size: 0.75rem;
    color: inherit;
  }
  button.chip {
    cursor: pointer;
    font-family: inherit;
  }
  button.chip:hover {
    border-color: var(--color-brand, #4a6fa5);
  }
  .chip--warn {
    border-color: var(--color-warning, #c78a2d);
    color: var(--color-warning, #c78a2d);
  }
  .chip--off {
    border-style: dashed;
    color: var(--color-muted);
  }
  .sec {
    margin-top: 1.1rem;
  }
  .sec__head {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-bottom: 0.5rem;
    font-weight: 600;
  }
  .sec__n {
    font-weight: 400;
    font-size: 0.75rem;
    color: var(--color-muted);
    border: 1px solid var(--color-border);
    border-radius: 999px;
    padding: 0 7px;
  }
  .empty {
    padding: 0.8rem 0.9rem;
    border: 1px dashed var(--color-border);
    border-radius: 10px;
    color: var(--color-muted);
    font-size: 0.82rem;
    line-height: 1.5;
  }
  .problems {
    margin: 0 0 0.8rem;
    padding: 0.6rem 0.8rem 0.6rem 1.6rem;
    border: 1px solid var(--color-danger, #c0504d);
    border-radius: 10px;
    color: var(--color-danger, #c0504d);
    font-size: 0.8rem;
  }
  .actions {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-top: 1rem;
  }
  .unsaved {
    font-size: 0.7rem;
    color: var(--color-warning, #c78a2d);
    border: 1px solid currentColor;
    border-radius: 999px;
    padding: 2px 8px;
  }
`;
