// Gate 2, access is not reliance: every prov:used statement of a Decision, with the Reliance Link that records it.
// Same rule as sparql/used_revisions.rq.
MATCH (d)-[:prov_used]->(r)
WHERE d.recordId IS NOT NULL AND r.recordId IS NOT NULL
OPTIONAL MATCH (l:RelianceLink)-[:relianceOfDecision]->(d), (l)-[:reliedOnRevision]->(r)
  WHERE l.recordId IS NOT NULL
RETURN d.recordId AS decision, r.recordId AS revision, l.recordId AS reliance_link
ORDER BY decision, revision, reliance_link
