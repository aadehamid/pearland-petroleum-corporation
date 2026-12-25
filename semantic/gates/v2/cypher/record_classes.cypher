// Gate 4, an Option is not an Instruction or a Decision: every record of the three classes with each label it has.
// Same rule as sparql/record_classes.rq. The property graph enforces no disjointness, so the labels are listed.
MATCH (x)
WHERE (x:Decision OR x:Instruction OR x:Option) AND x.recordId IS NOT NULL
UNWIND labels(x) AS class
WITH x, class
WHERE class IN ["Decision", "Instruction", "Option"]
RETURN x.recordId AS record, class
ORDER BY record, class
