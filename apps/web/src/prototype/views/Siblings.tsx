import { buildDeepLink, siblingTargets } from "../deepLinks";
import { Panel, StatePill, type ViewProps } from "../ui";

/** The preview shows a complete example path. A target whose path needs a doctype gets this one. */
const EXAMPLE_SUBJECT = "example";
const EXAMPLE_DOCTYPE = "Sales Order";

export function Siblings({ snapshot, handOff }: ViewProps) {
  const ctx = snapshot.context;
  return (
    <Panel
      title="One world model, separate applications"
      sub="PPC is the root world model. Each sibling application shows one capability on the same Refinery A world. This app links to them and does not rebuild them."
    >
      <table className="data-table">
        <thead><tr><th>Application</th><th>What it owns</th><th>Context that travels</th><th>Address</th><th></th></tr></thead>
        <tbody>
          <tr className="row-active">
            <td>PPC core app (this app)</td>
            <td>The operational-to-commercial chain, Branch controls, approvals, Crosswalk review, the Context Explorer and read-only OT diagnostics</td>
            <td>Bound here: site, branch, role, cutoff</td>
            <td><StatePill state="THIS APP" /></td>
            <td></td>
          </tr>
          {siblingTargets().map((t) => {
            const link = buildDeepLink(t.key, ctx, EXAMPLE_SUBJECT, t.path_template.includes("{doctype}") ? EXAMPLE_DOCTYPE : undefined);
            return (
              <tr key={t.key} data-sibling={t.key}>
                <td>{t.label}</td>
                <td>{t.owns}</td>
                <td>{t.carries_context ? "site_id, branch_id, cutoff_utc, as a request" : "Record name only"}</td>
                <td><StatePill state={t.status} /></td>
                <td><button type="button" className="chip chip-link" data-preview-path={link.path} onClick={() => handOff(link)}>Preview hand-off with an example record</button></td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </Panel>
  );
}
