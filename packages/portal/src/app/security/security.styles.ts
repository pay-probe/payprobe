/**
 * The styles the Security components share: tables, cards, folds and form
 * rows. One place, so the three tabs look like one page.
 */
export const SECURITY_STYLES = `
  .muted {
    color: var(--text-muted);
    font-size: 12.5px;
  }
  .mono {
    font-family: var(--font-mono, ui-monospace, monospace);
    font-size: 12px;
  }
  code {
    font-family: var(--font-mono, ui-monospace, monospace);
    font-size: 12px;
    padding: 1px 5px;
    border-radius: 5px;
    background: var(--bg-muted);
  }
  .card {
    border: 1px solid var(--border);
    border-radius: var(--radius-lg, 10px);
    background: var(--bg-surface);
    padding: 14px 16px;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .card__head {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
  }
  .card__head h3 {
    margin: 0;
    font-size: 14px;
    font-weight: 600;
  }
  .card__head .spacer {
    flex: 1;
  }
  .grid {
    border: 1px solid var(--border);
    border-radius: var(--radius-lg, 10px);
    background: var(--bg-surface);
    overflow-x: auto;
  }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 13px;
  }
  th {
    text-align: left;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    color: var(--text-muted);
    padding: 9px 12px;
    border-bottom: 1px solid var(--border);
    white-space: nowrap;
  }
  td {
    padding: 9px 12px;
    border-top: 1px solid var(--border);
    vertical-align: top;
  }
  tbody tr:first-child td {
    border-top: none;
  }
  td .sub {
    display: block;
    color: var(--text-muted);
    font-size: 12px;
    margin-top: 2px;
  }
  td.ops {
    text-align: right;
    white-space: nowrap;
  }
  .name {
    font-weight: 600;
  }
  .empty {
    border: 1px dashed var(--border);
    border-radius: var(--radius-lg, 10px);
    padding: 22px 18px;
    text-align: center;
    color: var(--text-secondary);
    font-size: 13px;
    line-height: 1.5;
  }
  .empty strong {
    display: block;
    color: var(--text-primary);
    margin-bottom: 4px;
  }
  .fold {
    border: 1px dashed var(--border);
    border-radius: var(--radius-md, 8px);
  }
  .fold > summary {
    display: flex;
    align-items: center;
    gap: 7px;
    padding: 9px 12px;
    cursor: pointer;
    font-weight: 500;
    font-size: 13px;
    color: var(--text-secondary);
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
  .guide {
    padding-left: 20px;
    display: flex;
    flex-direction: column;
    gap: 7px;
    font-size: 13px;
    line-height: 1.5;
    color: var(--text-secondary);
  }
  .note {
    display: flex;
    gap: 8px;
    align-items: flex-start;
    font-size: 12.5px;
    line-height: 1.45;
    color: var(--text-secondary);
  }
  .note pp-icon {
    flex: none;
    margin-top: 2px;
    color: var(--text-muted);
  }
  .note--bad {
    color: var(--color-danger);
  }
  .note--bad pp-icon {
    color: var(--color-danger);
  }
  .f {
    display: flex;
    flex-direction: column;
    gap: 4px;
    font-size: 13px;
    min-width: 0;
  }
  .f > span:first-child {
    font-weight: 500;
  }
  .f small {
    color: var(--text-muted);
    font-size: 12px;
    line-height: 1.4;
  }
  input,
  select {
    font: inherit;
    padding: 7px 9px;
    border: 1px solid var(--border);
    border-radius: 6px;
    background: var(--bg-surface);
    color: inherit;
    min-width: 0;
  }
  input:focus-visible,
  select:focus-visible {
    outline: none;
    border-color: var(--brand);
    box-shadow: var(--focus-ring, 0 0 0 3px rgba(83, 51, 237, 0.3));
  }
`;
