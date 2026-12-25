// Gate 1, point-in-time decision reconstruction: the state of every Artifact Revision at the cutoff of a Decision.
// Same rule as sparql/revision_states.rq. The accessible branch needs each of its three conditions to be true, so a
// missing value closes access instead of opening it.
// A Decision records no channel, so a READ grant on any channel counts here.
MATCH (d:Decision), (r:ArtifactRevision)-[:ofDataset]->(ds:Dataset)
WHERE r.recordId IS NOT NULL AND r.deliveredAtUtc IS NOT NULL AND r.ingestedAtUtc IS NOT NULL
  AND d.recordId IS NOT NULL AND d.cutoffUtc IS NOT NULL AND d.decidedBy IS NOT NULL
WITH d, r, ds,
  EXISTS {
    MATCH (g:AccessGrant)-[:ofDataset]->(ds)
    WHERE g.principalPersonId = d.decidedBy AND g.action = "READ" AND g.effect = "ALLOW"
      AND g.recordedAtUtc <= d.cutoffUtc AND g.validFromUtc <= d.cutoffUtc
      AND (g.validUntilUtc IS NULL OR d.cutoffUtc < g.validUntilUtc)
      AND ((g.revocationRecordedAtUtc IS NULL AND g.revocationEffectiveAtUtc IS NULL)
           OR (g.revocationRecordedAtUtc IS NOT NULL AND g.revocationEffectiveAtUtc IS NOT NULL
               AND (d.cutoffUtc < g.revocationRecordedAtUtc OR d.cutoffUtc < g.revocationEffectiveAtUtc)))
  } AS allowed,
  EXISTS {
    MATCH (g:AccessGrant)-[:ofDataset]->(ds)
    WHERE g.principalPersonId = d.decidedBy AND g.action = "READ" AND g.effect <> "ALLOW"
      AND g.recordedAtUtc <= d.cutoffUtc AND g.validFromUtc <= d.cutoffUtc
      AND (g.validUntilUtc IS NULL OR d.cutoffUtc < g.validUntilUtc)
      AND (g.revocationRecordedAtUtc IS NULL OR g.revocationEffectiveAtUtc IS NULL
           OR d.cutoffUtc < g.revocationRecordedAtUtc OR d.cutoffUtc < g.revocationEffectiveAtUtc)
  } AS denied,
  EXISTS {
    MATCH (l:RelianceLink)-[:relianceOfDecision]->(d), (l)-[:reliedOnRevision]->(r)
    WHERE l.recordedAtUtc <= d.cutoffUtc
  } AS relied
RETURN d.recordId AS decision, r.recordId AS revision,
  CASE
    WHEN r.deliveredAtUtc > d.cutoffUtc THEN "EXCLUDED_DELIVERED_AFTER_CUTOFF"
    WHEN r.ingestedAtUtc > d.cutoffUtc THEN "EXCLUDED_INGESTED_AFTER_CUTOFF"
    WHEN allowed AND NOT denied AND ds.dataSplit IN ["development", "validation"]
      THEN CASE WHEN relied THEN "RELIED_ON" ELSE "ACCESSIBLE_NOT_RELIED_ON" END
    ELSE "EXCLUDED_NO_ACCESS"
  END AS state
ORDER BY decision, revision
