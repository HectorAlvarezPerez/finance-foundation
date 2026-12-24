export const IMPORT_PREVIEW_STORAGE_KEY = "transactions-import-preview-v1";
export const IMPORT_DIALOG_STORAGE_KEY = "transactions-import-dialog-v1";

export function clearImportDrafts() {
  try {
    window.sessionStorage.removeItem(IMPORT_PREVIEW_STORAGE_KEY);
    window.sessionStorage.removeItem(IMPORT_DIALOG_STORAGE_KEY);
  } catch {
    // The browser may have disabled storage for this origin.
  }
}
