// Gate 8, Branch isolation: every Ledger Entry a Period Close includes, with the Branch of the entry.
// Same rule as sparql/close_entries.rq.
MATCH (c:PeriodClose)-[:includesEntry]->(e)-[:onBranch]->(eb:Branch), (c)-[:onBranch]->(cb:Branch)
RETURN c.recordId AS period_close, e.recordId AS entry, eb.branchId AS entry_branch,
  CASE
    WHEN eb.iri = cb.iri THEN "OWN"
    WHEN EXISTS { MATCH (cb)-[:parentBranch*1..]->(eb) } THEN "ANCESTOR"
    ELSE "LEAK"
  END AS relation
ORDER BY period_close, entry
