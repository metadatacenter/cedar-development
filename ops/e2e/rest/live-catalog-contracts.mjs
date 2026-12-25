// Explicit live BioPortal check, kept outside release smoke because catalogs may require BioPortal.
import { actors, call, check, suite, summary, TERMINOLOGY } from './lib.mjs';
import { responseContractProblem } from './response-contract.mjs';

const { user1 } = await actors();
suite('live catalog response contracts');
const response = await call(user1.auth, 'GET', '/bioportal/ontologies', undefined, { base: TERMINOLOGY });
const problem = responseContractProblem('ontologies', response);
check(problem === null, 'ontologies: the served response satisfies its schema', problem);
process.exitCode = summary().failed ? 1 : 0;
