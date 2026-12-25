// Gate 6, DENY over ALLOW and hold-out data: the answer to each access probe at its instant.
// Same rule as sparql/access_decisions.rq. ALLOW needs every condition to be true, so a missing value denies.
// A probe that lacks its identifier, person, action, channel, Dataset or instant has no row, as in the SPARQL query.
MATCH (p:AccessProbe)-[:ofDataset]->(ds:Dataset)
WHERE p.recordId IS NOT NULL AND p.principalPersonId IS NOT NULL AND p.action IS NOT NULL AND p.channel IS NOT NULL
  AND p.atUtc IS NOT NULL
WITH p, ds,
  EXISTS {
    MATCH (g:AccessGrant)-[:ofDataset]->(ds)
    WHERE g.principalPersonId = p.principalPersonId AND g.action = p.action AND g.channel = p.channel
      AND g.effect = "ALLOW"
      AND g.recordedAtUtc <= p.atUtc AND g.validFromUtc <= p.atUtc
      AND (g.validUntilUtc IS NULL OR p.atUtc < g.validUntilUtc)
      AND ((g.revocationRecordedAtUtc IS NULL AND g.revocationEffectiveAtUtc IS NULL)
           OR (g.revocationRecordedAtUtc IS NOT NULL AND g.revocationEffectiveAtUtc IS NOT NULL
               AND (p.atUtc < g.revocationRecordedAtUtc OR p.atUtc < g.revocationEffectiveAtUtc)))
  } AS allowed,
  EXISTS {
    MATCH (g:AccessGrant)-[:ofDataset]->(ds)
    WHERE g.principalPersonId = p.principalPersonId AND g.action = p.action AND g.channel = p.channel
      AND g.effect <> "ALLOW"
      AND g.recordedAtUtc <= p.atUtc AND g.validFromUtc <= p.atUtc
      AND (g.validUntilUtc IS NULL OR p.atUtc < g.validUntilUtc)
      AND (g.revocationRecordedAtUtc IS NULL OR g.revocationEffectiveAtUtc IS NULL
           OR p.atUtc < g.revocationRecordedAtUtc OR p.atUtc < g.revocationEffectiveAtUtc)
  } AS denied
RETURN p.recordId AS probe,
  CASE
    WHEN allowed AND NOT denied
      AND (ds.dataSplit IN ["development", "validation"] OR (ds.dataSplit = "r25_holdout" AND p.includeHoldout = true))
      THEN "ALLOW"
    ELSE "DENY"
  END AS decision
ORDER BY probe
