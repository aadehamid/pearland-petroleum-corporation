// Values that a hidden record holds and that a reader may still meet, each with its reason.
// The leak tests remove nothing else from the forbidden set. leak.test.tsx fails when an entry
// here is never needed, has no reason, or is listed twice.

import type { SharedValue } from "./oracle";

const CONTEXT_NAME = "Context name. The binding returns every branch id and label to every reader, and these names describe no record (ADR-0101 context rule).";
const CUTOFF_CHOICE = "Cutoff choice. The binding lists this instant for every reader, labelled only World checkpoint, Branch head or nothing.";
const SIGN_IN = "Prototype sign-in list. The binding returns every persona (actor id, role, assignment id, note) so the reader can switch role.";
const STATIC_TEXT = "Contract vocabulary printed in static screen text or in the fixed stage descriptions. The same bytes reach every reader, whatever they may see.";

const PROVENANCE_NAME = "Name of a provenance class. The legend on every screen prints all five names. A proposal or an Option also stores the name to say what kind of estimate or ranking it holds.";

export const SHARED_VALUES: SharedValue[] = [
  { value: "live-tar5a-early-8h", reason: CONTEXT_NAME },
  { value: "whatif-draft-01", reason: CONTEXT_NAME },
  { value: "wm2-baseline", reason: CONTEXT_NAME },
  { value: "scn-c-harvey-2017", reason: CONTEXT_NAME },
  { value: "Live forward 1", reason: CONTEXT_NAME },
  { value: "What-if draft 1", reason: CONTEXT_NAME },
  { value: "World Model v2 baseline", reason: CONTEXT_NAME },
  { value: "Scenario C: Hurricane Harvey 2017", reason: CONTEXT_NAME },

  { value: "2028-04-01T05:00:00.000000Z", reason: CUTOFF_CHOICE },
  { value: "2028-04-01 05:00:00Z", reason: CUTOFF_CHOICE },
  { value: "2028-04-02T15:00:00.000000Z", reason: CUTOFF_CHOICE },
  { value: "2028-04-02 15:00:00Z", reason: CUTOFF_CHOICE },
  { value: "2017-08-26T12:00:00.000000Z", reason: CUTOFF_CHOICE },
  { value: "2017-08-26 12:00:00Z", reason: CUTOFF_CHOICE },

  { value: "PER-001", reason: SIGN_IN },
  { value: "PER-014", reason: SIGN_IN },
  { value: "PER-021", reason: SIGN_IN },
  { value: "PER-009", reason: SIGN_IN },
  { value: "ASG-009", reason: SIGN_IN },
  { value: "ASG-014", reason: SIGN_IN },
  { value: "Commercial Manager", reason: SIGN_IN },
  { value: "Laboratory Supervisor", reason: SIGN_IN },
  { value: "Shift Supervisor", reason: SIGN_IN },
  { value: "TAR Manager", reason: SIGN_IN },
  { value: "ADR-0056", reason: "The sign-in note of the IDENTITY_STEWARD persona cites this ADR, and so do the expiry rules of proposals. It is a public document number." },

  { value: "0.0.0-mock.1", reason: "Semantic release of the bundle. The binding returns it to every reader and the SYNTHETIC ribbon prints it." },

  { value: "NOT_ESTABLISHED", reason: STATIC_TEXT },
  { value: "SCENARIO_ASSUMPTION", reason: PROVENANCE_NAME },
  { value: "DERIVED", reason: PROVENANCE_NAME },
  { value: "POTENTIAL_EXPOSURE", reason: STATIC_TEXT },
  { value: "ACTIVE", reason: STATIC_TEXT },
  { value: "PRESENT", reason: STATIC_TEXT },
  { value: "LOTO", reason: STATIC_TEXT },
  { value: "Site", reason: STATIC_TEXT },
  { value: "Enterprise", reason: STATIC_TEXT },
  { value: "Equipment", reason: STATIC_TEXT },
  { value: "Margin-at-Risk", reason: STATIC_TEXT },
  { value: "Available-to-Promise", reason: STATIC_TEXT },
  { value: "OR-Tools CP-SAT", reason: STATIC_TEXT },
  { value: "OR-Tools", reason: STATIC_TEXT },
  { value: "CP-SAT", reason: STATIC_TEXT },
  { value: "ERPNext", reason: "Sibling application name. The sibling registry screen lists it for every reader." },
  { value: "OpenMetadata", reason: "Sibling application name. The sibling registry screen lists it for every reader." },
  { value: "erpnext", reason: "Sibling application key and system name. Hand-off paths and the sibling registry print it for every reader." },
];
