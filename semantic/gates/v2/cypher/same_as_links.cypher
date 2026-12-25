// Gate 5, no owl:sameAs: every owl:sameAs statement in the property graph. The expected answer has no rows.
// The projection would make the statement a relationship between two nodes, or a property when its object is no node.
MATCH (s)-[:owl_sameAs]->(o)
RETURN s.iri AS subject, o.iri AS object
UNION ALL
MATCH (s)
WHERE s.owl_sameAs IS NOT NULL
RETURN s.iri AS subject, s.owl_sameAs AS object
