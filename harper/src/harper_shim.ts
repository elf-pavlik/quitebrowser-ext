// Minimal runtime subset of harper.js needed by lint-framework in the page
// world. Type-only imports from 'harper.js' are erased by the bundler; this
// shim keeps the real WASM-backed harper.js out of the per-page bundle.

export enum SuggestionKind {
  Replace = 0,
  Remove = 1,
  InsertAfter = 2,
}
