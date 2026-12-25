// Deep links from the PPC core app to sibling applications and systems of record.
//
// A link carries branch_id and cutoff_utc as a request. The target application
// binds its own context on its own server and applies its own access checks.
// Role never travels in a link. ERPNext and OpenMetadata own their records, so
// links to them carry a record name and no PPC context.

import type { AdmittedRecord, ContextBinding, DeepLink, SiblingTarget } from "./contracts";
import siblingsJson from "./fixtures/siblings.json";

const TARGETS = siblingsJson.targets as SiblingTarget[];
const CATALOG_FQN = siblingsJson.catalog_fqn_by_record_type as Record<string, string>;

export function siblingTargets(): SiblingTarget[] {
  return TARGETS;
}

function target(key: string): SiblingTarget {
  const found = TARGETS.find((t) => t.key === key);
  if (!found) throw new Error(`Unknown sibling target: ${key}`);
  return found;
}

/** ERPNext version 15 desk route: the doctype in lower case with hyphens. */
export function erpnextSlug(doctype: string): string {
  return doctype.trim().toLowerCase().replace(/\s+/g, "-");
}

export function buildDeepLink(key: string, ctx: ContextBinding, subject: string, doctype?: string): DeepLink {
  const t = target(key);
  let path = t.path_template.replace("{subject}", encodeURIComponent(subject));
  if (doctype) path = path.replace("{doctype}", erpnextSlug(doctype));
  // A path with a placeholder left in it is a template and not a link, so it is never returned.
  if (/[{}]/.test(path)) throw new Error(`The link to ${key} needs a value for every placeholder in ${t.path_template}`);
  const carried = t.carries_context
    ? [
        { name: "site_id", value: ctx.site_id },
        { name: "branch_id", value: ctx.branch.branch_id },
        { name: "cutoff_utc", value: ctx.cutoff_utc },
      ]
    : [];
  const query = carried.map((c) => `${c.name}=${encodeURIComponent(c.value)}`).join("&");
  const full = query ? `${path}?${query}` : path;
  return { target: t, href: t.base_url ? `${t.base_url}${full}` : null, path: full, carried };
}

/** The links a record offers, chosen from its type and source system. */
export function linksForRecord(record: AdmittedRecord, ctx: ContextBinding): DeepLink[] {
  const links: DeepLink[] = [];
  const type = record.record_type;
  if (record.source_system === "erpnext" && typeof record.payload.erp_doctype === "string" && typeof record.payload.native_id === "string") {
    links.push(buildDeepLink("erpnext", ctx, record.payload.native_id, record.payload.erp_doctype));
  }
  if (CATALOG_FQN[type]) links.push(buildDeepLink("openmetadata", ctx, CATALOG_FQN[type]));
  if (type === "event" || type === "cmms_confirmation" || type === "operational_permit") links.push(buildDeepLink("tar_twin", ctx, record.record_id));
  if (type === "equipment" || type === "pipeline_line") links.push(buildDeepLink("edi", ctx, record.record_id));
  if (type === "option" || type === "action_proposal" || type === "instruction" || type === "margin_at_risk") links.push(buildDeepLink("backcasting", ctx, record.record_id));
  if (type === "event" || type === "option" || type === "assay") links.push(buildDeepLink("ece", ctx, record.record_id));
  return links;
}
