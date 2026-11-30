// Shared identifiers let the catalog describe the same checkpoints the behavioral journey emits.
export const RECOVERY_KINDS = {designer:['template','element'],'field-designer':['field'],'metadata-editor':['metadata']};
export const RECOVERY_FAILURES = ['outage','lost reply','expired-sso'];
export const RECOVERY_STAGES = ['blocked','offered','restored','rechecked','clean-reopen'];
export const PERMISSION_STAGES = ['read-only','granted','saved','destination-denied','destination-granted','destination-saved',
  'signin-required','draft-offered','draft-read-only','draft-granted','draft-saved'];
export const ACCOUNT_STAGES = ['owner-edited','other-clean','owner-restored','other-read-only','other-granted','other-reopened'];
export function recoveryConditions(app) {
  return (RECOVERY_KINDS[app]??[]).flatMap(kind=>RECOVERY_FAILURES.flatMap(failure=>
    [...RECOVERY_STAGES,...(failure==='expired-sso'?['credentials']:[])].map(stage=>`recovery-${kind}-${failure.replaceAll(' ','-')}-${stage}`)))
    .concat(['designer','metadata-editor'].includes(app)?ACCOUNT_STAGES.map(stage=>`account-${app==='designer'?'template':'metadata'}-${stage}`):[])
    .concat(app==='designer'?['recovery-template-expired-sso-credentials-refused']:[])
    .concat(['designer','metadata-editor'].includes(app)?PERMISSION_STAGES.map(stage=>`permission-${app==='designer'?'template':'metadata'}-${stage}`):[]);
}
const stages={'credentials-refused':'The real sign-in form rejects one deliberately incorrect password before a correct login restores the draft.',blocked:'The attempted save failed or its reply was lost; the existing recovery controls are visible and Save is disabled.',
 offered:'After reload or sign-in the host offers the retained draft before restoration.',
 restored:'The draft has been restored with its edited value intact; Save remains blocked until the outcome or access is checked.',
 rechecked:'An explicit outcome/access check has completed without replaying the write, allowing the retained work to continue.',
 'clean-reopen':'An explicit subsequent save succeeded; reopening shows the stored value with no stale draft offer.',
 credentials:'Expired Keycloak SSO cookies require the real credential form while the application draft remains retained.'};
const permissions={
 'read-only':'A real viewer grant opens the artifact read-only; rechecking unchanged access keeps Save unavailable.',
 granted:'The owner grants editor access; an explicit recheck loads the latest saved content before editing.',
 saved:'The newly authorized editor has explicitly saved the updated artifact.',
 'destination-denied':'A folder allows viewing but denies creation; the existing access-recheck control is visible and Save unavailable.',
 'destination-granted':'An explicit recheck after the owner grants folder editing allows creation.',
 'destination-saved':'The newly authorized editor explicitly created one artifact in the destination.',
 'signin-required':'A refused save requires sign-in again with the unsaved edits retained.',
 'draft-offered':'Sign-in returns under reduced permissions and offers the retained draft.',
 'draft-read-only':'Restoration preserves the edited value under a real viewer grant; rechecking denies update and no write is replayed.',
 'draft-granted':'An explicit recheck after an editor grant preserves the draft and permits Save without replaying it.',
 'draft-saved':'An explicit save stores the retained draft after access is restored.'};
const accounts={
 'owner-edited':'The owner has retained unsaved edits before signing out.',
 'other-clean':'A real logout and second-account login opens the stored content with no offer to restore the owner’s draft.',
 'owner-restored':'Signing back in as the owner restores only that account’s retained edits.',
 'other-read-only':'Signing back in as the collaborator restores its own draft, but reduced permissions keep saving blocked; no write has been replayed.',
 'other-granted':'Rechecking a fresh editor grant preserves the collaborator’s own draft and enables an explicit save.',
 'other-reopened':'The collaborator explicitly saved its draft and reopening reads the same stored value.'};
export function recoveryDescription(id) {
  const account=/^account-(template|metadata)-(.*)$/.exec(id);
  if(account)return accounts[account[2]];
  const match=/^recovery-(template|element|field|metadata)-(outage|lost-reply|expired-sso)-(.*)$/.exec(id);
  if(match)return `${match[1]} / ${match[2]}: ${stages[match[3]]}`;
  const permission=/^permission-(template|metadata)-(.*)$/.exec(id);
  return permission?permissions[permission[2]]:undefined;
}
