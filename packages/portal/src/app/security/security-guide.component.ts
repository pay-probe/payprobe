import { ChangeDetectionStrategy, Component, Input } from "@angular/core";

import { IconComponent } from "../shared/ui/icon.component";
import { SecurityTab } from "./security.model";
import { SECURITY_STYLES } from "./security.styles";

/**
 * The guides that ship with the Security page, one per tab. Text only. The
 * numbers come from the server's ceilings, so the guide cannot drift from
 * what the routes enforce.
 */
@Component({
  selector: "app-security-guide",
  standalone: true,
  imports: [IconComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (topic === "overview") {
      <details class="fold">
        <summary>
          <pp-icon name="help" [size]="14" /> Guide: what may be attacked, and
          who decides
        </summary>
        <ol class="guide">
          <li>
            The strip <strong>"Next"</strong> at the top shows the four steps to
            a security run: mark a test environment, create a record, get it
            approved, start a run. One step is yours to do now, with its button.
            A step marked <strong>Blocked</strong> says who can do it and where.
            The line under the steps says what your roles allow. Roles are read
            when you sign in: after a role change, sign out and sign in again.
          </li>
          <li>
            This group attacks your own test systems to find what a real
            attacker would find. It opens no connection without a signed
            authorisation, and it scans nothing: it reads the environments of
            the registry.
          </li>
          <li>
            An environment starts <strong>unclassified</strong> and is refused.
            An <code>admin</code> sets the class on the Environments page.
            <strong>Production</strong> is never attacked, whatever a record
            says. Delete an environment and make it again, and it is
            unclassified again.
          </li>
          <li>
            A <strong>test</strong> environment also needs an approved
            authorisation record that names the exact hosts and ports. The
            column "Can a run start?" says what is missing.
          </li>
          <li>
            <strong>Stop all</strong> is for any signed-in person. It stops
            every security run at once and refuses new ones. Only a person with
            the <code>security</code> role resumes. Both are audit rows.
          </li>
          <li>
            A security run starts with
            <code>POST /security/runs</code> (a record id and saved scenario
            ids) from an <code>admin</code> or <code>operator</code> who is not
            the approver of the record. No agent, no MCP tool and no service
            token can start one, approve a record or resume.
          </li>
          <li>
            On a stack in dev mode (no real sign-in, a dev
            <code>PAYPROBE_ENV</code> or the placeholder JWT secret) identities
            prove nothing. Self-approval is allowed there and targets are
            limited to this machine (loopback addresses).
          </li>
        </ol>
      </details>
    } @else if (topic === "authorisations") {
      <details class="fold">
        <summary>
          <pp-icon name="help" [size]="14" /> Guide: authorisation records and
          the two-person rule
        </summary>
        <ol class="guide">
          <li>
            <strong>New record</strong> opens a form in four parts. It fills
            what the registry already knows: the only test environment, a
            suggested name, the owner of the last record, and the hosts of the
            environment's tcp and http connections as boxes to tick. A host the
            registry does not hold is added by hand. Nothing is saved until you
            press Save draft, and the line above the button says what the record
            will allow.
          </li>
          <li>
            The line under each record says what it waits for or what it allows.
            An expired or revoked record offers
            <strong>Copy as new</strong>. An approved record offers
            <strong>Show the call</strong>: the API call that starts a run under
            it. The <strong>Runs</strong> tab starts one from a form.
          </li>
          <li>
            A record says who allowed which hosts to be attacked, with which
            techniques, how fast and until when. An <code>admin</code> or
            <code>operator</code> creates a draft.
          </li>
          <li>
            A second person with the <code>security</code> role approves it. The
            creator cannot approve their own record, and the approver cannot
            start a run under it.
          </li>
          <li>
            Approval resolves every host once and freezes the addresses. A run
            connects only to those addresses: if the name points somewhere else
            later, the run stops. Hosts of the payment providers are refused,
            sandboxes included.
          </li>
          <li>
            An approved record cannot be changed. Its content hash is shown here
            and on every audit row. To change anything, revoke it and create a
            new one. Revoking stops the runs that use it.
          </li>
          <li>
            The window is at most {{ maxDays }} days. Limits are at most
            {{ maxRps }} requests per second, {{ maxRequests }} requests and
            {{ maxDuration }} seconds per run.
          </li>
          <li>
            Test card ranges are picked from the BIN ranges registered under
            Test data. A run stops before it sends a card number outside them.
          </li>
        </ol>
      </details>
    } @else if (topic === "runs") {
      <details class="fold">
        <summary>
          <pp-icon name="help" [size]="14" /> Guide: starting a run and reading
          it
        </summary>
        <ol class="guide">
          <li>
            Pick an <strong>approved</strong> record and one or more saved
            scenarios, then <strong>Start the run</strong>. The form shows the
            record's environment, its frozen targets and the techniques it
            allows, so you see what you are launching.
          </li>
          <li>
            Starting needs the <code>admin</code> or <code>operator</code> role,
            and the record's creator may start. The approver of the record may
            not start under it. No agent, MCP tool or service token starts a
            run.
          </li>
          <li>
            The run connects only to the record's frozen targets, stops before
            it sends a card number outside the record's test ranges, keeps no
            frame bytes, and has redirects off. A run that asks for an attack
            option the record does not list is refused before anything connects.
          </li>
          <li>
            <strong>Open</strong> shows the run as an ordinary platform run —
            its steps and trace, already redacted. The verdict of each check
            becomes a finding on the <strong>Findings</strong> tab.
          </li>
          <li>
            <strong>Stop</strong> ends a running run after its current step. The
            page's <strong>Stop all</strong> stops every security run at once.
          </li>
        </ol>
      </details>
    } @else if (topic === "findings") {
      <details class="fold">
        <summary>
          <pp-icon name="help" [size]="14" /> Guide: findings, the retest and
          the gate
        </summary>
        <ol class="guide">
          <li>
            A finding opens when a check's control does not hold (an
            <strong>unsafe</strong> verdict). It carries a severity, the control
            it is about, a one-line fix and the PCI DSS requirement it speaks
            to. Its detail names field paths only, never a value.
          </li>
          <li>
            Run the check again after you fix it: a
            <strong>safe</strong> verdict moves the finding to
            <strong>Fixed</strong> (a retest). A finding that comes back opens
            again on its own.
          </li>
          <li>
            The banner at the top is the <strong>Go/No-Go</strong> over the open
            set. An open finding, or an acceptance that has expired, makes it
            <strong>No-Go</strong>, and a certify of a run on this environment
            is No-Go too.
          </li>
          <li>
            A person with the <code>security</code> role may
            <strong>accept the risk</strong> of an open finding for a bounded
            window, with a reason. It stops blocking the gate until the date
            passes, then blocks again with no new row. The acceptance is
            audited.
          </li>
          <li>
            A finding's content is hashed. A row changed outside the module
            fails its hash, is marked <strong>tampered</strong> and blocks the
            gate until a run writes it again.
          </li>
        </ol>
      </details>
    } @else {
      <details class="fold">
        <summary>
          <pp-icon name="help" [size]="14" /> Guide: the audit chain
        </summary>
        <ol class="guide">
          <li>
            Every act of this group is one row: a record created, approved or
            revoked, a class changed, a run started or stopped, stop all and
            resume. Rows are never changed or deleted, also not by an admin.
          </li>
          <li>
            Each row holds the hash of the row before it.
            <strong>Verify chain</strong> recomputes every hash on the server
            and says at which row the chain breaks, if it does.
          </li>
          <li>
            The check shows a row that was changed, removed from the middle or
            inserted. It cannot show that the newest rows were cut off. Keep the
            head hash it returns somewhere else (a ticket, a release note) and
            compare it later.
          </li>
          <li>
            A row marked <code>dev</code> was written while identities were not
            trusted on this installation. It is not proof of who acted.
          </li>
          <li>
            Rows hold names, ids and hashes. A card number typed into a name or
            a reason is masked before the row is written.
          </li>
        </ol>
      </details>
    }
  `,
  styles: [
    SECURITY_STYLES,
    `
      :host {
        display: contents;
      }
    `,
  ],
})
export class SecurityGuideComponent {
  @Input({ required: true }) topic!: SecurityTab;
  @Input() maxDays = 30;
  @Input() maxRps = 50;
  @Input() maxRequests = 20000;
  @Input() maxDuration = 1800;
}
