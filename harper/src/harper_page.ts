// Page-world bootstrap for the qutebrowser Harper extension.
//
// Reuses Harper's host-agnostic lint-framework (DOM extraction, highlights,
// suggestion popup, applying edits) and borrows the target scanning rules from
// packages/chrome-plugin/src/contentScript/index.ts. Chrome's background /
// runtime messaging is replaced by a QWebChannel bridge to the Python
// extension, which talks to a Node worker running harper.js + WASM off-page so
// strict page CSP (no wasm-unsafe-eval) does not block WebAssembly.

import LintFramework from 'lint-framework/lint/LintFramework';
import {
  getClosestBlockAncestor,
  isVisible,
  leafNodes,
} from 'lint-framework/lint/domUtils';
import type { UnpackedLintGroups } from 'lint-framework/lint/unpackLint';

type LintProvider = (
  text: string,
  domain: string,
  options?: Record<string, unknown>,
) => Promise<UnpackedLintGroups>;

type Bridge = {
  requestLint: (id: string, text: string, optionsJson: string) => void;
};

type PendingLint = {
  resolve: (value: UnpackedLintGroups) => void;
};

const pending = new Map<string, PendingLint>();
const clientId = Math.random().toString(36).slice(2, 10);
let nextRequestId = 1;
let framework: LintFramework | null = null;

function deliver(raw: string): void {
  let message: {
    id?: string;
    ok?: boolean;
    lints?: UnpackedLintGroups;
    error?: string;
  };
  try {
    message = JSON.parse(raw);
  } catch (error) {
    console.error('[harper] invalid worker response', error);
    return;
  }

  if (!message.id) return;
  const request = pending.get(message.id);
  if (!request) return;
  pending.delete(message.id);

  if (message.ok) {
    request.resolve(message.lints ?? {});
  } else {
    console.error('[harper] lint failed:', message.error ?? 'unknown error');
    // Resolve empty rather than rejecting so one bad request cannot produce an
    // unhandled rejection inside lint-framework.
    request.resolve({});
  }
}

(globalThis as any).__harperDeliver = deliver;

function createLintProvider(bridge: Bridge): LintProvider {
  return (text, _domain, options) =>
    new Promise<UnpackedLintGroups>((resolve) => {
      const id = `${clientId}:${nextRequestId++}`;
      pending.set(id, { resolve });
      try {
        bridge.requestLint(id, text, JSON.stringify(options ?? {}));
      } catch (error) {
        pending.delete(id);
        console.error('[harper] bridge request failed:', error);
        resolve({});
      }
    });
}

function getTextareaReasons(
  element: HTMLTextAreaElement,
  requireVisible: boolean,
): string[] {
  const reasons: string[] = [];
  if (requireVisible && !isVisible(element)) reasons.push('not-visible');
  if (element.getAttribute('data-enable-grammarly') === 'false') {
    reasons.push('grammarly-disabled');
  }
  if (element.disabled) reasons.push('disabled');
  if (element.readOnly) reasons.push('readonly');
  return reasons;
}

function maybeAddTextareaTarget(
  fw: LintFramework,
  element: HTMLTextAreaElement,
  requireVisible: boolean,
): void {
  if (getTextareaReasons(element, requireVisible).length > 0) return;
  void fw.addTarget(element);
}

function scan(fw: LintFramework): void {
  document.querySelectorAll<HTMLTextAreaElement>('textarea').forEach((element) => {
    maybeAddTextareaTarget(fw, element, true);
  });

  document
    .querySelectorAll<HTMLInputElement>('input[type="text"][spellcheck="true"]')
    .forEach((element) => {
      if (element.disabled || element.readOnly) return;
      void fw.addTarget(element);
    });

  document
    .querySelectorAll('[data-testid="gutenberg-editor"], .block-editor-iframe__body')
    .forEach((element) => {
      const leafs = leafNodes(element);
      const seenBlockContainers = new Set<Element>();
      for (const leaf of leafs) {
        const blockContainer = getClosestBlockAncestor(leaf, element);
        if (!blockContainer || seenBlockContainers.has(blockContainer)) continue;
        seenBlockContainers.add(blockContainer);
        if (!isVisible(blockContainer)) continue;
        void fw.addTarget(blockContainer);
      }
    });

  document
    .querySelectorAll<HTMLElement>('.cm-editor .cm-content[contenteditable="true"]')
    .forEach((element) => {
      const isTypstPlayground = window.location.hostname === 'typst.app';
      const explicitlyTypst = element.getAttribute('data-language') === 'typst';
      if (!isTypstPlayground && !explicitlyTypst) return;
      if (element.closest('[contenteditable="false"],[disabled],[readonly]') != null) return;
      if (!isVisible(element)) return;
      element.setAttribute('data-language', 'typst');
      void fw.addTarget(element);
    });

  document
    .querySelectorAll<HTMLElement>('[contenteditable="true"],[contenteditable]')
    .forEach((element) => {
      if (
        element.classList.contains('cm-content') &&
        element.closest('.cm-editor') != null
      ) {
        return;
      }

      const isLexicalEditor = element.getAttribute('data-lexical-editor') === 'true';
      const isQuillEditor = element.classList.contains('ql-editor');
      const isWebmail =
        window.location.hostname === 'mail.google.com' ||
        window.location.hostname === 'outlook.live.com';

      if (
        element.matches('[role="combobox"]') ||
        element.getAttribute('data-enable-grammarly') === 'false' ||
        (element.getAttribute('spellcheck') === 'false' &&
          !isWebmail &&
          !isLexicalEditor &&
          !isQuillEditor &&
          element.getAttribute('data-language') !== 'markdown')
      ) {
        return;
      }

      if (element.classList.contains('ck-editor__editable')) {
        element.querySelectorAll('p').forEach((paragraph) => {
          if (paragraph.closest('[contenteditable="false"],[disabled],[readonly]') != null) {
            return;
          }
          if (!isVisible(paragraph)) return;
          void fw.addTarget(paragraph);
        });
        return;
      }

      const leafs = leafNodes(element);
      const seenBlockContainers = new Set<Element>();
      for (const leaf of leafs) {
        if (
          leaf.parentElement?.closest(
            '[contenteditable="false"],[disabled],[readonly]',
          ) != null
        ) {
          continue;
        }
        const blockContainer = getClosestBlockAncestor(leaf, element);
        if (!blockContainer || seenBlockContainers.has(blockContainer)) continue;
        seenBlockContainers.add(blockContainer);
        if (!isVisible(blockContainer)) continue;
        void fw.addTarget(blockContainer);
      }

      if (
        !element.matches('textarea, input') &&
        !seenBlockContainers.has(element) &&
        fw.hasTarget(element)
      ) {
        void fw.removeTarget(element);
      }
    });
}

function scheduleScan(fw: LintFramework): () => void {
  let timer: ReturnType<typeof setTimeout> | null = null;
  return () => {
    if (timer != null) return;
    timer = setTimeout(() => {
      timer = null;
      scan(fw);
    }, 200);
  };
}

function installScanner(fw: LintFramework): void {
  scan(fw);
  const debouncedScan = scheduleScan(fw);

  const observer = new MutationObserver(() => debouncedScan());
  const observeBody = () => {
    if (document.body) {
      observer.observe(document.body, { childList: true, subtree: true });
    }
  };
  if (document.body) observeBody();
  else document.addEventListener('DOMContentLoaded', observeBody, { once: true });

  document.addEventListener(
    'focusin',
    (event) => {
      const target = event.target;
      if (target instanceof HTMLTextAreaElement) {
        maybeAddTextareaTarget(fw, target, false);
      } else if (
        target instanceof HTMLInputElement &&
        target.type === 'text' &&
        target.spellcheck &&
        !target.disabled &&
        !target.readOnly
      ) {
        void fw.addTarget(target);
      }
    },
    { capture: true },
  );

  setTimeout(() => scan(fw), 500);
  setTimeout(() => scan(fw), 1500);
}

function startFramework(lintProvider: LintProvider): void {
  const begin = () => {
    if (framework != null) return;
    if (!document.body) {
      setTimeout(begin, 50);
      return;
    }
    framework = new LintFramework(lintProvider, {
      getActivationKey: async () => 'off',
      getDelay: async () => 200,
    });
    (globalThis as any).__harperFramework = framework;
    installScanner(framework);
  };

  if (document.readyState === 'loading' || !document.body) {
    document.addEventListener('DOMContentLoaded', begin, { once: true });
    // In case DOMContentLoaded raced with channel setup.
    if (document.readyState !== 'loading' && document.body) begin();
  } else {
    begin();
  }
}

function boot(): void {
  // The QWebChannel transport is only provided in the top-level frame.
  if (window.top !== window) return;

  const transport = (globalThis as any).qt?.webChannelTransport;
  if (!transport) {
    console.error('[harper] Qt WebChannel transport is unavailable');
    return;
  }
  const QWebChannelCtor = (globalThis as any).QWebChannel;
  if (typeof QWebChannelCtor !== 'function') {
    console.error('[harper] QWebChannel script was not injected');
    return;
  }

  try {
    new QWebChannelCtor(transport, (channel: any) => {
      const bridge: Bridge | undefined = channel?.objects?.harperBridge;
      if (!bridge) {
        console.error('[harper] harperBridge object is missing');
        return;
      }
      startFramework(createLintProvider(bridge));
    });
  } catch (error) {
    console.error('[harper] QWebChannel setup failed:', error);
  }
}

boot();
