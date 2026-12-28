import { ChangeDetectionStrategy, Component } from "@angular/core";

import { IconComponent } from "../shared/ui/icon.component";
import { SERVICES_STYLES } from "./services.styles";

/**
 * The guide that ships with the Services page (ADR-0022): what a service
 * is, how membership and coverage work, what a request is and what Send
 * does, what is not counted, who may edit. It changes with the page.
 */
@Component({
  selector: "app-service-guide",
  standalone: true,
  imports: [IconComponent],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <section class="guide">
      <h3>
        <pp-icon name="help" [size]="16" /> How the service registry works
      </h3>

      <div class="guide__diagram" aria-label="How the parts connect">
        <div class="box box--svc">
          <strong>Service</strong>
          <small>who it is: owner, tier, lifecycle, depends on</small>
        </div>
        <span class="arrow">named by</span>
        <div class="box">
          <strong>Connections</strong>
          <small>where it is: adapter, address per environment</small>
        </div>
        <span class="arrow">used by the step of</span>
        <div class="box">
          <strong>Requests</strong>
          <small>its collection: one call each, with checks</small>
        </div>
        <span class="arrow">and by steps of</span>
        <div class="box">
          <strong>Scenarios</strong>
          <small>what covers it: derived, never typed in</small>
        </div>
      </div>

      <div class="guide__cols">
        <div>
          <h4>What goes where</h4>
          <ul>
            <li>
              A <strong>service</strong> is a system your organisation owns and
              tests: a switch, an issuer host, a fraud API. Its record holds no
              host, port or credential.
            </li>
            <li>
              A <strong>connection names its service</strong>: open a connection
              and pick the service, or use <em>Assign connections</em> here. One
              connection belongs to one service at most.
            </li>
            <li>
              An <strong>outbound</strong> connection is an interface PayProbe
              calls. An <strong>inbound</strong> connection is a stand-in:
              PayProbe listens in place of the service.
            </li>
            <li>
              The <strong>name</strong> never changes after creation. The
              <strong>title</strong> is the display name and can change.
            </li>
          </ul>
        </div>
        <div>
          <h4>Requests: the collection</h4>
          <ul>
            <li>
              A <strong>request</strong> is one call to one connection: an
              action, a payload and the checks on the answer. The page lists the
              requests of a service under the connection each one reaches.
            </li>
            <li>
              It is stored as a <strong>scenario of one step</strong>. Nothing
              else marks it: add a second step in the scenario editor and it
              moves to the scenarios, remove the step and it is a request again.
            </li>
            <li>
              The <strong>action is picked</strong> from what the connection
              offers: its own named actions or queries, then the step catalog of
              its type. It is typed only for a type the catalog does not list
              (gRPC, MCP).
            </li>
            <li>
              <strong>Send</strong> sends the request as it is on the screen,
              saved or not, to the address the picked environment holds. It
              resolves variables like a run and shows each check. It keeps
              <strong>no run record</strong> and does not change the last
              result. A mock environment is answered by the mock adapter.
            </li>
            <li>
              A reference to an <strong>earlier step's answer</strong> cannot be
              sent alone: Send refuses it and names it. Put a literal in the
              field, or build a scenario.
            </li>
            <li>
              Every signed-in user can save and send a request. Card numbers,
              PINs, keys and secret variables are masked in the answer. Keep
              credentials on the connection, not in the payload.
            </li>
          </ul>
        </div>
        <div>
          <h4>Contracts: fill the collection from an API description</h4>
          <ul>
            <li>
              A <strong>contract</strong> is the OpenAPI 3 file of a REST
              connection (JSON or YAML, 2 MB at most). Upload it from the
              <em>Contract</em> control on the connection. Nothing is fetched
              from a URL, and only the operations are kept: no server host, no
              security scheme, no example under a secret-named field.
            </li>
            <li>
              Each <strong>operation</strong> shows its state:
              <span class="chip">Request</span> a request calls it,
              <span class="chip">In a scenario</span> only a step of a longer
              scenario does, <span class="chip">Not called</span> nothing does.
              The chip on the connection counts called operations of all.
            </li>
            <li>
              <strong>Add</strong> makes a request for one operation, and
              <strong>Add all</strong> for every one shown that has none. It
              writes the <strong>named action</strong> the connection lacks
              (method and path) and saves a request with a sample payload and a
              check on the documented success status. Adding twice changes
              nothing.
            </li>
            <li>
              A request made from a contract is an ordinary request. Deleting or
              replacing the contract leaves it, and its action, as they are.
            </li>
            <li>
              The connection's <strong>base URL</strong> stays the address. If
              the contract's paths start under <code>/v1</code> and the base URL
              does not end with it, the page says so.
            </li>
            <li>
              Not generated: header and cookie parameters, and a body that is
              not JSON or a form. Such an operation says so in its row.
            </li>
            <li>
              The sample payload holds the path parameters, the required query
              parameters and the body. An
              <strong>optional query parameter</strong> is not in it: add its
              key to the payload and it is sent in the URL.
            </li>
            <li>
              Adding writes on the connection. If the connection editor was open
              before and you save it afterwards, its older actions come back. A
              request then names an action the connection does not hold and
              would be sent to the base URL. The panel shows a red block with
              those requests: press
              <strong>Write the actions again</strong>. No second request is
              made.
            </li>
            <li>Every signed-in user can upload a contract and add from it.</li>
          </ul>
        </div>
        <div>
          <h4>How "covers" is worked out</h4>
          <ul>
            <li>
              A step that <strong>picks a connection</strong> covers that
              connection's service.
            </li>
            <li>
              A step that picks a <strong>participant group</strong> covers the
              service of every enabled member.
            </li>
            <li>
              A step with <strong>no pick</strong> covers the service of the
              default connection of its type.
            </li>
            <li>
              A <strong>call</strong> node adds what its sub-scenario covers,
              marked <span class="chip">via call</span>.
            </li>
          </ul>
        </div>
        <div>
          <h4>Results and running</h4>
          <ul>
            <li>
              A <strong>result chip</strong> is one environment: the verdict of
              the run that finished last there and reached the service. It opens
              that run's report.
            </li>
            <li>
              The verdict is the <strong>worst</strong> of the run's scenarios
              that reached the service: failed, then error, then blocked, then
              passed.
            </li>
            <li>
              A result is filed when a run that
              <strong>names an environment</strong> finishes. Debug runs,
              cancelled runs, security runs and runs with an inline environment
              file nothing.
            </li>
            <li>
              <strong>Run all</strong> starts one run of every request and
              scenario that covers the service, against the environment you
              pick. Every signed-in user can start it. What covers the service
              is read when the run starts.
            </li>
          </ul>
        </div>
        <div>
          <h4>Limits you should know</h4>
          <ul>
            <li>
              An <strong>HTTP node with a typed URL</strong> uses no connection.
              It covers no service.
            </li>
            <li>
              The list is a <strong>forecast</strong>. A run can differ when
              default-connection resolution is switched off, or when the
              environment defines an adapter of its own for the step.
            </li>
            <li>
              Coverage marked <span class="chip">via call</span> is a forecast
              only. A run does not wire the steps of a called sub-scenario to
              the connection they pick, so such a run can file
              <strong>no result</strong> for the service.
            </li>
            <li>
              <strong>Owner is information.</strong> It restricts nothing: every
              signed-in user can edit every service.
            </li>
            <li>
              A service is <strong>not deleted</strong> while a connection names
              it or another service depends on it. Nothing is cascaded.
            </li>
          </ul>
        </div>
      </div>
    </section>
  `,
  styles: [
    SERVICES_STYLES,
    `
      .guide {
        margin: 0 1.25rem 1rem;
        padding: 0.9rem 1.1rem;
        border: 1px solid var(--color-border);
        border-radius: 12px;
        background: var(--color-card);
        font-size: 0.82rem;
        line-height: 1.5;
      }
      h3 {
        display: flex;
        align-items: center;
        gap: 6px;
        margin: 0 0 0.7rem;
        font-size: 0.95rem;
      }
      h4 {
        margin: 0 0 0.3rem;
        font-size: 0.82rem;
      }
      ul {
        margin: 0;
        padding-left: 1.1rem;
      }
      li {
        margin-bottom: 0.3rem;
      }
      .guide__diagram {
        display: flex;
        align-items: center;
        flex-wrap: wrap;
        gap: 10px;
        padding: 0.8rem;
        margin-bottom: 0.9rem;
        border: 1px dashed var(--color-border);
        border-radius: 10px;
        background: var(--color-bg);
      }
      .box {
        display: flex;
        flex-direction: column;
        gap: 2px;
        padding: 8px 14px;
        border: 1px solid var(--color-border);
        border-radius: 10px;
        background: var(--color-card);
        max-width: 240px;
      }
      .box small {
        color: var(--color-muted);
      }
      .box--svc {
        border: 1.5px solid var(--color-brand, #4a6fa5);
      }
      .arrow {
        color: var(--color-muted);
        font-size: 0.75rem;
      }
      .arrow::before {
        content: "← ";
      }
      .guide__cols {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
        gap: 1rem;
      }
    `,
  ],
})
export class ServiceGuideComponent {}
