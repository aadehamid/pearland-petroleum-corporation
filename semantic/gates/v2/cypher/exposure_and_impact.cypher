// Gate 7, exposure is not impact: every Potential Exposure and every Quantified Impact.
// Same rule as sparql/exposure_and_impact.rq. The amount is the decimal text the source holds.
MATCH (x:PotentialExposure)
WHERE x.provenanceClass IS NOT NULL
RETURN x.recordId AS record, "POTENTIAL_EXPOSURE" AS kind, x.amount AS amount, x.amountUnit AS unit,
  x.provenanceClass AS provenance_class
UNION ALL
MATCH (x:QuantifiedImpact)
WHERE x.provenanceClass IS NOT NULL
RETURN x.recordId AS record, "QUANTIFIED_IMPACT" AS kind, x.amount AS amount, x.amountUnit AS unit,
  x.provenanceClass AS provenance_class
