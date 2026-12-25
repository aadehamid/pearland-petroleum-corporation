// Gate 7, consumes is not produces: each process of ds-business-process/1.0 placed on a PPC data product.
// Same rule as sparql/data_product_placements.rq.
MATCH (process)-[:dsbp_produces]->(product)
RETURN product.recordId AS data_product, process.recordId AS process, "owning-process" AS placement
UNION ALL
MATCH (process)-[:dsbp_consumes]->(product)
RETURN product.recordId AS data_product, process.recordId AS process, "context" AS placement
