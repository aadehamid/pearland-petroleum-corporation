// Gate 7, exposure is not impact: every Potential Exposure and every Quantified Impact.
// Same rule as sparql/exposure_and_impact.rq. The amount is the decimal text the source holds.
// A record of both classes has two rows. A row needs the identifier and the provenance class of its record.
MATCH (x)
WHERE (x:PotentialExposure OR x:QuantifiedImpact) AND x.recordId IS NOT NULL AND x.provenanceClass IS NOT NULL
UNWIND labels(x) AS class
WITH x, class
WHERE class IN ["PotentialExposure", "QuantifiedImpact"]
RETURN x.recordId AS record,
  CASE class WHEN "PotentialExposure" THEN "POTENTIAL_EXPOSURE" ELSE "QUANTIFIED_IMPACT" END AS kind,
  x.amount AS amount, x.amountUnit AS unit, x.provenanceClass AS provenance_class
ORDER BY record, kind
