// Gate 6, DENY over ALLOW and hold-out data: the answer to each access probe at its instant.
// Same rule as sparql/access_decisions.rq. ALLOW needs every condition to be true, so a missing value denies.
MATCH (p:AccessProbe)-[:ofDataset]->(ds:Dataset)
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
