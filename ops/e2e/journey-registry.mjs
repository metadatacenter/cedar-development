import { folderUiJourney } from "./folder-ui-journey.mjs";
import { designerAuthoringJourney, designerConflictJourney } from "./designer-authoring-journey.mjs";
import { reusableSourceFailureJourney } from "./reusable-source-failure-journey.mjs";
import { pullVersionJourney, reusablePublicationJourney } from "./pull-version-journey.mjs";
import { sourceAccessJourney, sourceDeletionJourney, reusableChangedDraftJourney } from "./pull-version-gates-journey.mjs";
import { templateSharingJourney, ownershipTransferJourney } from "./template-sharing-journey.mjs";
import { ceePermissionsJourney } from "./cee-permissions-journey.mjs";
import { accessRecheckJourney } from "./access-recheck-journey.mjs";
import { initialLoadJourney } from "./initial-load-journey.mjs";
import { validationRejectionJourney } from "./validation-rejection-journey.mjs";
import { currentTemplateConstraintJourney } from "./current-template-constraint-journey.mjs";
import { pinnedBranchJourney } from "./pinned-branch-journey.mjs";
import { scalarRoundtripJourney } from "./scalar-roundtrip-journey.mjs";
import { repeatedSchemaJourney } from "./repeated-schema-journey.mjs";
import { combinedDeleteJourney } from "./combined-delete-journey.mjs";
import { openingPermissionJourney } from "./opening-permission-journey.mjs";
import { numericConstraintJourney } from "./numeric-constraint-journey.mjs";
import { partialMoveJourney, mixedMoveJourney } from "./partial-move-journey.mjs";
import { workspaceDraftSharingJourney, designerDraftSharingJourney } from "./draft-sharing-journey.mjs";
import { uncertainCreateJourney, uncertainWorkspaceCreateJourney, uncertainVersionJourney } from "./uncertain-create-journey.mjs";
import { partialVersionDefinitionJourney, partialVersionDraftJourney } from "./partial-version-journey.mjs";
import { olderArtifactJourney } from "./older-artifact-journey.mjs";
import { olderKeyRenameJourney } from "./older-key-rename-journey.mjs";
import { designerPendingSaveJourney } from "./designer-pending-save-journey.mjs";
import { saveStatusJourney, confirmedSaveRecoveryJourney } from "./save-status-journey.mjs";
import { recoveryElementEditsJourney } from "./recovery-element-edits-journey.mjs";
import { unresolvedVersionJourney } from "./recovery-validation-journey.mjs";
import { metadataConflictJourney } from "./metadata-conflict-journey.mjs";
import { contentDeletionJourney } from "./content-deletion-journey.mjs";
import { incompleteMetadataJourney } from "./incomplete-metadata-journey.mjs";
import { uncertainMoveJourney } from "./uncertain-move-journey.mjs";
import { duplicationJourney } from "./duplication-journey.mjs";
import { copyOpenViewJourney } from "./copy-openview-journey.mjs";
import { templateEvolutionJourney } from "./template-evolution-journey.mjs";
import { publicationJourney } from "./publication-journey.mjs";
import { renumberDraftJourney } from "./renumber-draft-journey.mjs";
import { selectionDeleteJourney, partialSelectionDeleteJourney } from "./selection-delete-journey.mjs";
import { largeMetadataJourney, mixedMetadataJourney, keyboardMetadataJourney, keyboardRepeatedMetadataJourney,
  metadataNavigationJourney, metadataRecordSwitchJourney, designerReturnContextJourney, metadataReturnContextJourney } from "./ordinary-editing-journey.mjs";

import { nestedMetadataJourney, clonedElementJourney, boundedRepeatedJourney, duplicateNestedLabelsJourney,
  clearOptionalMetadataJourney, attributeEditingJourney } from "./structured-editing-journey.mjs";

import { designerOrderJourney, largeDesignerJourney, designerKeyboardJourney, designerDefaultJourney,
  nestedDesignerJourney, designerNavigationJourney } from "./designer-editing-journey.mjs";

import { workspaceKeyboardFoldersJourney, workspaceKeyboardSelectionJourney, workspaceTypeFilterJourney,
  workspaceListingPreferencesJourney, workspacePaginationJourney, workspaceSearchReturnJourney,
  workspaceRenamedBreadcrumbJourney } from "./workspace-navigation-journey.mjs";
import {
  workspaceAnswerFiltersJourney, workspaceFilterLinkJourney, workspaceResourceFiltersJourney,
} from "./workspace-filter-listings-journey.mjs";
import { workspaceMoreFiltersJourney } from "./workspace-filters-journey.mjs";

import { booleanJourney } from "./boolean-journey.mjs";
import { durationJourney } from "./duration-journey.mjs";
import { codedValueConstraintJourney } from "./coded-value-constraint-journey.mjs";
import { valueConstraintJourney } from "./value-constraint-journey.mjs";
import { categoryKindsJourney, categoryTaggingJourney } from "./category-journey.mjs";
import { dataciteDoiJourney } from "./datacite-doi-journey.mjs";
import { OPT_IN_VARIABLE as VALUE_CONSTRAINT_VARIABLE } from "./value-constraint-fixtures.mjs";

// JOURNEYS lists every self-contained journey under the key the runners know it by. Each journey
// makes its fixtures in a folder of its own under the folder it is given and reads nothing another
// journey made, so any set of them can run in any process. modern-workspace-smoke.mjs runs all of
// them in this order after its inline chain, and focused-journey-smoke.mjs runs the keys it is given.
//
// `authentication` gives the reason a journey signs in, reauthenticates, or logs out, same-user SSO
// redirects included. Such a journey's sign-ins take a machine-wide lock, shared with worker setup
// and the core chain, so no two run at once; the rest of the journey runs beside any other. The
// runners enforce this declaration when a journey invokes a browser authentication helper.
//
// `shares` names state a journey changes that is not its own: something kept per account rather than
// in the journey's folder, which every lane signs in as. No two journeys that share the same state run
// at once, because one putting it back as it found it undoes what the other is checking.
//
// journey-registry.test.mjs fails when a journey file exports a journey that is listed neither here
// nor in OPT_IN, nor named in BOUND.
/** The signed-in user's saved Workspace listing preferences, which `keepingListingPreferences` puts back. */
export const LISTING_PREFERENCES = "the signed-in user's saved Workspace listing preferences";

/** The journeys every run executes. JOURNEYS adds the opt-in journeys the environment enables. */
export const ORDINARY = [
  { key: "folder-ui", run: folderUiJourney },
  { key: "designer-authoring", run: designerAuthoringJourney },
  { key: "reusable-source-failure", run: reusableSourceFailureJourney },
  { key: "pull-versions", run: pullVersionJourney },
  { key: "reusable-publication", run: reusablePublicationJourney },
  { key: "version-source-access", run: sourceAccessJourney },
  { key: "version-source-deletion", run: sourceDeletionJourney },
  { key: "reusable-changed-draft", run: reusableChangedDraftJourney },
  { key: "designer-conflict", run: designerConflictJourney },
  { key: "template-sharing", run: templateSharingJourney, authentication: "signs in as another user" },
  { key: "ownership-transfer", run: ownershipTransferJourney, authentication: "signs in as another user" },
  { key: "cee-permissions", run: ceePermissionsJourney, authentication: "signs in as another user" },
  { key: "access-recheck", run: accessRecheckJourney, authentication: "signs in as another user" },
  { key: "initial-load", run: initialLoadJourney },
  { key: "validation-rejection", run: validationRejectionJourney },
  { key: "current-template-constraint", run: currentTemplateConstraintJourney },
  { key: "pinned-branch", run: pinnedBranchJourney },
  { key: "scalar-roundtrip", run: scalarRoundtripJourney },
  { key: "repeated-schema", run: repeatedSchemaJourney },
  { key: "combined-delete", run: combinedDeleteJourney },
  { key: "opening-permissions", run: openingPermissionJourney, authentication: "signs in as another user" },
  { key: "numeric-constraint", run: numericConstraintJourney },
  { key: "mixed-move", run: mixedMoveJourney },
  { key: "draft-sharing-workspace", run: workspaceDraftSharingJourney, authentication: "signs in as another user" },
  { key: "draft-sharing-designer", run: designerDraftSharingJourney, authentication: "signs in as another user" },
  { key: "uncertain-create", run: uncertainCreateJourney },
  { key: "uncertain-workspace-create", run: uncertainWorkspaceCreateJourney },
  { key: "uncertain-version", run: uncertainVersionJourney },
  { key: "partial-version-definition", run: partialVersionDefinitionJourney },
  { key: "partial-version-draft", run: partialVersionDraftJourney },
  { key: "older-artifacts", run: olderArtifactJourney },
  { key: "older-key-rename", run: olderKeyRenameJourney },
  { key: "designer-pending-save", run: designerPendingSaveJourney },
  { key: "save-status", run: saveStatusJourney },
  { key: "confirmed-save-recovery", run: confirmedSaveRecoveryJourney },
  { key: "recovery-element-edits", run: recoveryElementEditsJourney },
  { key: "unresolved-version", run: unresolvedVersionJourney },
  { key: "metadata-conflict", run: metadataConflictJourney },
  { key: "content-deletion", run: contentDeletionJourney },
  { key: "incomplete-metadata", run: incompleteMetadataJourney },
  { key: "uncertain-move", run: uncertainMoveJourney },
  { key: "partial-move", run: partialMoveJourney },
  { key: "duplication", run: duplicationJourney },
  { key: "copy-openview", run: copyOpenViewJourney },
  { key: "template-evolution", run: templateEvolutionJourney },
  { key: "publication", run: publicationJourney },
  { key: "renumber-draft", run: renumberDraftJourney },
  { key: "selection-delete", run: selectionDeleteJourney },
  { key: "partial-selection-delete", run: partialSelectionDeleteJourney },
  { key: "large-metadata", run: largeMetadataJourney },
  { key: "mixed-metadata", run: mixedMetadataJourney },
  { key: "keyboard-metadata", run: keyboardMetadataJourney },
  { key: "keyboard-repeated-metadata", run: keyboardRepeatedMetadataJourney },
  { key: "metadata-navigation", run: metadataNavigationJourney },
  { key: "metadata-record-switch", run: metadataRecordSwitchJourney },
  { key: "designer-return-context", run: designerReturnContextJourney },
  { key: "metadata-return-context", run: metadataReturnContextJourney, shares: LISTING_PREFERENCES },
  { key: "nested-metadata", run: nestedMetadataJourney },
  { key: "cloned-element", run: clonedElementJourney },
  { key: "bounded-repeated", run: boundedRepeatedJourney },
  { key: "duplicate-nested-labels", run: duplicateNestedLabelsJourney },
  { key: "clear-optional-metadata", run: clearOptionalMetadataJourney },
  { key: "attribute-editing", run: attributeEditingJourney },
  { key: "designer-order", run: designerOrderJourney },
  { key: "large-designer", run: largeDesignerJourney },
  { key: "designer-keyboard", run: designerKeyboardJourney },
  { key: "designer-default", run: designerDefaultJourney },
  { key: "nested-designer", run: nestedDesignerJourney },
  { key: "designer-navigation", run: designerNavigationJourney },
  { key: "workspace-keyboard-folders", run: workspaceKeyboardFoldersJourney, shares: LISTING_PREFERENCES },
  { key: "workspace-keyboard-selection", run: workspaceKeyboardSelectionJourney },
  { key: "workspace-type-filter", run: workspaceTypeFilterJourney, shares: LISTING_PREFERENCES },
  { key: "workspace-listing-preferences", run: workspaceListingPreferencesJourney, shares: LISTING_PREFERENCES },
  { key: "workspace-more-filters", run: workspaceMoreFiltersJourney, shares: LISTING_PREFERENCES },
  { key: "workspace-resource-filters", run: workspaceResourceFiltersJourney, shares: LISTING_PREFERENCES },
  { key: "workspace-answer-filters", run: workspaceAnswerFiltersJourney, shares: LISTING_PREFERENCES },
  { key: "workspace-filter-link", run: workspaceFilterLinkJourney, shares: LISTING_PREFERENCES, authentication: "signs in as another user" },
  { key: "workspace-pagination", run: workspacePaginationJourney },
  { key: "workspace-search-return", run: workspaceSearchReturnJourney },
  { key: "workspace-renamed-breadcrumb", run: workspaceRenamedBreadcrumbJourney },
  { key: "value-constraint", run: valueConstraintJourney },
  { key: "coded-value-constraint", run: codedValueConstraintJourney },
  { key: "category-tagging", run: categoryTaggingJourney, authentication: "signs in as another user" },
  { key: "category-kinds", run: categoryKindsJourney },
  { key: "datacite-doi", run: dataciteDoiJourney },
].map(entry => Object.freeze({ authentication: null, ...entry }));

// OPT_IN lists the journeys that need a stack configured beyond the ordinary one. Each runs only when
// the variable its `enabledBy` names is "1". It then joins JOURNEYS, so the full smoke, the split
// tier's plan and `--all` run it, and its scenario inventory is enforced like any other. Left unset,
// or "0", the journey is absent from every run, and a runner asked for it by key refuses rather than
// skips it. Any other value is refused, so a misspelled switch cannot pass a run that never ran it.
export const OPT_IN = [
  { key: "boolean", run: booleanJourney, enabledBy: VALUE_CONSTRAINT_VARIABLE },
  { key: "duration", run: durationJourney, enabledBy: VALUE_CONSTRAINT_VARIABLE },
].map(entry => Object.freeze({ authentication: null, ...entry }));

/** Every journey, enabled or not. The scenario inventory covers all of them. */
export const CATALOG = Object.freeze([...ORDINARY, ...OPT_IN]);

/** Whether an opt-in journey's switch is on in `environment`. A value other than unset, "", "0" or "1" is an error. */
export function enabled(entry, environment = process.env) {
  if (!entry.enabledBy) return true;
  const value = environment[entry.enabledBy];
  if (![undefined, "", "0", "1"].includes(value))
    throw new Error(`${entry.enabledBy} must be 1 to run ${entry.key}, or unset or 0 to leave it out; received ${JSON.stringify(value)}`);
  return value === "1";
}

/** The journeys a run in `environment` executes: every ordinary journey and each enabled opt-in one. */
export const enabledJourneys = (environment = process.env) =>
  Object.freeze([...ORDINARY, ...OPT_IN.filter(entry => enabled(entry, environment))]);

export const JOURNEYS = enabledJourneys();

/** Why a key names no runnable journey in `environment` although it is registered, or undefined. */
export function optInRefusal(key, environment = process.env) {
  const entry = OPT_IN.find(candidate => candidate.key === key);
  return entry && !enabled(entry, environment)
    ? `${key} is an opt-in journey; set ${entry.enabledBy}=1 to run it` : undefined;
}

// BOUND names the journeys that have no key, because they work on fixtures another runner hands them.
// The inline chain of modern-workspace-smoke.mjs calls the shared-template journey on its own template and record,
// and access-recheck calls the group-access journey on the fixtures it provisions.
export const BOUND = Object.freeze([
  "sharedTemplateJourney",
  "groupAccessJourney",
]);

const byKey = new Map(JOURNEYS.map(entry => [entry.key, entry]));

/** The registry entry for a key, or undefined when no journey has that key. */
export const journey = key => byKey.get(key);
