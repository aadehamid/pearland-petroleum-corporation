// Gate 3, a passing assay is not a release: each lot with its stored hold state, its passing Assay Results and
// whether a Release Authorization for the lot and the asked disposition is in force. Same rule as sparql/lot_states.rq.
MATCH (l:Lot)
WHERE l.recordId IS NOT NULL AND l.atUtc IS NOT NULL AND l.disposition IS NOT NULL AND l.holdState IS NOT NULL
OPTIONAL MATCH (a:AssayResult)-[:forLot]->(l)
  WHERE a.assayOutcome = "PASS" AND a.recordedAtUtc <= l.atUtc
WITH l, count(a) AS passing_assays
RETURN l.recordId AS lot, l.holdState AS hold_state, passing_assays,
  EXISTS {
    MATCH (g:ReleaseAuthorization)-[:forLot]->(l), (policy:AuthorityPolicy)
    WHERE g.disposition = l.disposition
      AND policy.authority = "ISSUE_RELEASE_AUTHORIZATION" AND policy.roleName = g.issuerRole
      AND g.issuedBy <> g.requestedBy
      AND g.recordedAtUtc <= l.atUtc AND g.validFromUtc <= l.atUtc
      AND (g.validUntilUtc IS NULL OR l.atUtc < g.validUntilUtc)
      AND ((g.revocationRecordedAtUtc IS NULL AND g.revocationEffectiveAtUtc IS NULL)
           OR (g.revocationRecordedAtUtc IS NOT NULL AND g.revocationEffectiveAtUtc IS NOT NULL
               AND (l.atUtc < g.revocationRecordedAtUtc OR l.atUtc < g.revocationEffectiveAtUtc)))
  } AS release_in_force
ORDER BY lot
