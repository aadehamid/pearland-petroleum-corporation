// Gate 8, Branch isolation: every Ledger Entry a Period Close includes, with the Branch and the period of each.
// Same rule as sparql/close_entries.rq. A row needs the identifier and the period of the close and of the entry.
MATCH (c:PeriodClose)-[:includesEntry]->(e)-[:onBranch]->(eb:Branch), (c)-[:onBranch]->(cb:Branch)
WHERE c.recordId IS NOT NULL AND c.period IS NOT NULL AND e.recordId IS NOT NULL AND e.period IS NOT NULL
  AND eb.branchId IS NOT NULL
RETURN c.recordId AS period_close, c.period AS close_period, e.recordId AS entry, e.period AS entry_period,
  eb.branchId AS entry_branch,
  CASE
    WHEN eb.iri = cb.iri THEN "OWN"
    WHEN EXISTS { MATCH (cb)-[:parentBranch*1..]->(eb) } THEN "ANCESTOR"
    ELSE "LEAK"
  END AS relation
ORDER BY period_close, entry
