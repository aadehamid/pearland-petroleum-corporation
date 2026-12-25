// Gate 5, no owl:sameAs: every owl:sameAs statement in the property graph. The expected answer has no rows.
// The projection would make the statement a relationship between two nodes, or a property when its object is no node.
// Two such statements of one subject make the property a list, so the property is unwound to one row for each.
MATCH (s)-[:owl_sameAs]->(o)
RETURN s.iri AS subject, o.iri AS object
UNION ALL
MATCH (s)
WHERE s.owl_sameAs IS NOT NULL
UNWIND s.owl_sameAs AS object
RETURN s.iri AS subject, object
