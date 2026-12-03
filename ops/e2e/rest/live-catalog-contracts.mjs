// Explicit live BioPortal check, kept outside release smoke because catalogs may require BioPortal.
import { actors, call, check, suite, summary, TERMINOLOGY } from './lib.mjs';
import { responseContractProblem } from './response-contract.mjs';

const { user1 } = await actors();
suite('live catalog response contracts');
for (const [contract, path] of [['ontologies', '/bioportal/ontologies'],
  ['valueSets', '/bioportal/value-sets'], ['valueSetCollections', '/bioportal/vs-collections']]) {
  const response = await call(user1.auth, 'GET', path, undefined, { base: TERMINOLOGY });
  const problem = responseContractProblem(contract, response);
  check(problem === null, `${contract}: the served response satisfies its schema`, problem);
}
process.exitCode = summary().failed ? 1 : 0;
