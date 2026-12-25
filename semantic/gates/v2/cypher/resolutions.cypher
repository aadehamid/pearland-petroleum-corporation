// Gate 5, identity fails closed: what each probed native identifier stands for at the instant of its probe.
// Same rule as sparql/resolutions.rq. A probe that lacks its identifier, one of its three names or its instant has no row.
MATCH (p:ResolutionProbe)
WHERE p.recordId IS NOT NULL AND p.sourceSystem IS NOT NULL AND p.sourceNamespace IS NOT NULL AND p.nativeId IS NOT NULL
  AND p.atUtc IS NOT NULL
OPTIONAL MATCH (a:CrosswalkAssertion)
  WHERE a.sourceSystem = p.sourceSystem AND a.sourceNamespace = p.sourceNamespace AND a.nativeId = p.nativeId
    AND a.status = "ACCEPTED" AND a.mappingRelation IN ["ppcb:identifies", "skos:exactMatch"]
    AND a.validFromUtc <= p.atUtc AND (a.validUntilUtc IS NULL OR p.atUtc < a.validUntilUtc)
WITH p, collect(DISTINCT a.canonicalRef) AS refs
RETURN p.recordId AS probe,
  CASE
    WHEN size(refs) = 1 AND NOT EXISTS {
      MATCH (c:CrosswalkAssertion)
      WHERE c.sourceSystem = p.sourceSystem AND c.sourceNamespace = p.sourceNamespace AND c.nativeId = p.nativeId
        AND c.status = "CONFLICT"
        AND c.validFromUtc <= p.atUtc AND (c.validUntilUtc IS NULL OR p.atUtc < c.validUntilUtc)
    } THEN refs[0]
    ELSE "UNRESOLVED"
  END AS resolved
ORDER BY probe
