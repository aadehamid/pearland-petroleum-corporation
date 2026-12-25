// Gate 7, consumes is not produces: each process of ds-business-process/1.0 placed on a PPC data product.
// Same rule as sparql/data_product_placements.rq. A row needs the identifier of the process and of the product.
MATCH (process)-[placed:dsbp_produces|dsbp_consumes]->(product:DataProductBinding)
WHERE process.recordId IS NOT NULL AND product.recordId IS NOT NULL
RETURN product.recordId AS data_product, process.recordId AS process,
  CASE type(placed) WHEN "dsbp_produces" THEN "owning-process" ELSE "context" END AS placement
ORDER BY data_product, process, placement
