// The stamp a rehearsal writes into the names it leaves behind.
//
// The REST smoke takes any name carrying its own dashed run identifier for a leftover of an earlier run
// and refuses to pass on a stack that holds one. An upgraded stack keeps what a rehearsal seeded and is
// then given to that smoke, so a rehearsal writes the same moment without the dashes.
import { RUN } from '../rest/lib.mjs';

export const STAMP = RUN.replace(/\D/g, '');
