// Gate 1, point-in-time decision reconstruction: the Instructions that were valid at the cutoff of a Decision.
// Same rule as sparql/valid_instructions.rq. Instants are UTC texts of one fixed form, so they compare as texts.
MATCH (d:Decision), (i:Instruction)
WHERE d.recordId IS NOT NULL AND i.recordId IS NOT NULL
  AND i.status = "ISSUED" AND i.issuedAtUtc <= d.cutoffUtc AND i.validFromUtc <= d.cutoffUtc
  AND (i.validUntilUtc IS NULL OR d.cutoffUtc < i.validUntilUtc)
RETURN d.recordId AS decision, i.recordId AS instruction
ORDER BY decision, instruction
