// Bridge rule, a unit conversion is an explicit edge: each Observation with the value its source reported, the
// conversion edge that leaves its unit, and the converted value. Same rule as sparql/unit_conversions.rq.
// The source value and the factor are returned as the decimal texts the graph holds. Their product is a binary
// floating-point number in Cypher, which the comparison allows for.
MATCH (o:Observation)-[:inUnit]->(u:Unit), (k:UnitConversion)-[:fromUnit]->(u), (k)-[:toUnit]->(t:Unit)
WHERE o.recordId IS NOT NULL AND o.sourceValue IS NOT NULL AND u.unitCode IS NOT NULL AND k.factor IS NOT NULL
  AND t.unitCode IS NOT NULL
RETURN o.recordId AS observation, o.sourceValue AS source_value, u.unitCode AS source_unit, k.factor AS factor,
  t.unitCode AS target_unit, toFloat(o.sourceValue) * toFloat(k.factor) AS converted_value
ORDER BY observation, target_unit
