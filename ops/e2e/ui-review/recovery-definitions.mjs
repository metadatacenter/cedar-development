// Shared identifiers let the catalog describe the same checkpoints the behavioral journey emits.
export const PERMISSION_STAGES = ['read-only','granted','saved','destination-denied','destination-granted','destination-saved'];
export function recoveryConditions(app) {
  return ['designer','metadata-editor'].includes(app)
    ? PERMISSION_STAGES.map(stage=>`permission-${app==='designer'?'template':'metadata'}-${stage}`)
    : [];
}
const permissions={
 'read-only':'A real viewer grant opens the artifact read-only; rechecking unchanged access keeps Save unavailable.',
 granted:'The owner grants editor access; an explicit recheck loads the latest saved content before editing.',
 saved:'The newly authorized editor has explicitly saved the updated artifact.',
 'destination-denied':'A folder allows viewing but denies creation; the existing access-recheck control is visible and Save unavailable.',
 'destination-granted':'An explicit recheck after the owner grants folder editing allows creation.',
 'destination-saved':'The newly authorized editor explicitly created one artifact in the destination.'};
export function recoveryDescription(id) {
  const permission=/^permission-(template|metadata)-(.*)$/.exec(id);
  return permission?permissions[permission[2]]:undefined;
}
