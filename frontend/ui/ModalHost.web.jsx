import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ListsForm } from './ListsForm';
import {
  cleanDetailTitle,
  pushDetailEntry,
  replaceTopEntry,
} from './detailModalNavigation';

// One host per page for the track and add-to-list popups that cards open, plus
// the global Entry Detail Modal. The add-to-lists form is React-owned
// (ListsForm). The track popup's server form still closes itself by finding the
// nearest element with x-show="trackOpen" (or listsOpen) and setting that
// Alpine value, so the wrapper below keeps that contract and tells React when
// Alpine hid it.

export function openModal(spec) {
  window.dispatchEvent(new CustomEvent('floppy-open-modal', { detail: spec }));
}

const shells = {
  track: {
    key: 'trackOpen',
    outer: 'fixed inset-0 bg-black/50 flex items-center justify-center z-50',
    inner: 'modal-max-height overflow-y-auto px-4 md:px-0 relative z-60 w-full',
    style: { width: 'min(96vw, 72rem)' },
  },
  // A list's settings form brings its own overlay and closes itself through `showModal`.
  list: {
    key: 'showModal',
    outer: '',
    inner: '',
    style: undefined,
  },
  lists: {
    key: 'listsOpen',
    outer: 'fixed inset-0 bg-black/50 flex items-center justify-center z-50',
    inner: 'w-96 max-h-[90dvh] px-4 md:px-0 relative z-60',
    style: undefined,
  },
};

function isElementVisible(element) {
  if (!element || !element.isConnected) return false;
  if (element.hasAttribute('x-cloak')) return false;
  const style = window.getComputedStyle(element);
  return style.display !== 'none' && style.visibility !== 'hidden';
}

function hasNestedOverlayOpen(surfaceEl) {
  if (document.querySelector('[data-floppy-modal]')) return true;
  for (const dialog of document.querySelectorAll('[role="dialog"][aria-modal="true"]')) {
    if (dialog === surfaceEl) continue;
    if (isElementVisible(dialog)) return true;
  }
  for (const child of document.body.children) {
    if (child.hasAttribute('data-detail-modal-backdrop')) continue;
    if (child.classList.contains('fixed') && child.classList.contains('inset-0') && isElementVisible(child)) {
      return true;
    }
  }
  return false;
}

function disposeDetailContent(node) {
  if (!node) return;
  document.dispatchEvent(new CustomEvent('htmx:beforeCleanupElement', { detail: { elt: node } }));
  node.replaceChildren();
}

function activateExecutableScripts(root) {
  for (const script of [...root.querySelectorAll('script')]) {
    const type = (script.getAttribute('type') || '').trim().toLowerCase();
    if (type && type !== 'text/javascript' && type !== 'application/javascript' && type !== 'module') {
      continue;
    }
    const fresh = document.createElement('script');
    for (const attr of script.attributes) fresh.setAttribute(attr.name, attr.value);
    fresh.textContent = script.textContent;
    script.replaceWith(fresh);
  }
}

function DetailModal({ hasNestedModals }) {
  const [stack, setStack] = useState([]);
  const [loading, setLoading] = useState(false);
  const [hasContent, setHasContent] = useState(false);
  const [error, setError] = useState('');
  const [reloadTick, setReloadTick] = useState(0);

  const stackRef = useRef(stack);
  stackRef.current = stack;
  const nestedRef = useRef(hasNestedModals);
  nestedRef.current = hasNestedModals;

  const surfaceRef = useRef(null);
  const bodyRef = useRef(null);
  const contentRef = useRef(null);
  const abortRef = useRef(null);
  const originRef = useRef(null);
  const triggerRef = useRef(null);
  const preserveScrollRef = useRef(null);
  const overflowBeforeRef = useRef('');

  const isOpen = stack.length > 0;
  const current = isOpen ? stack[stack.length - 1] : null;
  const currentUrl = current?.url || '';

  const teardownDom = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    disposeDetailContent(contentRef.current);
  }, []);

  const restorePageState = useCallback(() => {
    document.documentElement.style.overflow = overflowBeforeRef.current;
    if (originRef.current?.title) {
      document.title = originRef.current.title;
    }
    const trigger = triggerRef.current;
    triggerRef.current = null;
    if (trigger?.isConnected && typeof trigger.focus === 'function') {
      queueMicrotask(() => {
        if (trigger.isConnected) trigger.focus();
      });
    }
  }, []);

  const closeImmediately = useCallback((restoreHtmxFlag = true) => {
    teardownDom();
    const origin = originRef.current;
    setStack([]);
    setLoading(false);
    setHasContent(false);
    setError('');
    restorePageState();
    if (restoreHtmxFlag && origin?.hadHtmx) {
      queueMicrotask(() => {
        const state = window.history.state;
        if (state && !state.floppyDetailModal) {
          window.history.replaceState({ ...state, htmx: true }, '');
        }
      });
    }
  }, [restorePageState, teardownDom]);

  const closeAll = useCallback(() => {
    const depth = stackRef.current.length;
    if (!depth) return;
    if (window.history.state?.floppyDetailModal) {
      window.history.go(-depth);
    } else {
      closeImmediately(true);
    }
  }, [closeImmediately]);

  const goBack = useCallback(() => {
    const depth = stackRef.current.length;
    if (!depth) return;
    if (window.history.state?.floppyDetailModal) {
      window.history.back();
    } else if (depth > 1) {
      setStack((prev) => prev.slice(0, -1));
    } else {
      closeImmediately(true);
    }
  }, [closeImmediately]);

  // Open detail modal from any intercepted link or React adapter.
  useEffect(() => {
    const onOpenDetail = (event) => {
      const url = event.detail?.url;
      if (!url) return;
      const prev = stackRef.current;
      if (prev.length === 0) {
        triggerRef.current = event.detail?.trigger || document.activeElement;
        overflowBeforeRef.current = document.documentElement.style.overflow;
        const currentHistoryState = window.history.state;
        const hadHtmx = Boolean(currentHistoryState?.htmx);
        originRef.current = {
          url: window.location.href,
          title: document.title,
          hadHtmx,
        };
        // Mask HTMX's history marker on the origin entry while the popup is
        // open so closing via history.back()/go(-depth) never triggers HTMX's
        // refreshOnHistoryMiss full page reload.
        if (hadHtmx || !currentHistoryState?.floppyDetailOrigin) {
          window.history.replaceState(
            { ...(currentHistoryState || {}), htmx: false, floppyDetailOrigin: true },
            '',
          );
        }
        const nextStack = pushDetailEntry([], url);
        window.history.pushState(
          { floppyDetailModal: true, depth: nextStack.length, url },
          '',
          url,
        );
        window.dispatchEvent(new CustomEvent('floppy:mobile-menu', { detail: { open: false } }));
        setStack(nextStack);
      } else {
        const nextStack = pushDetailEntry(prev, url);
        if (nextStack.length > prev.length) {
          window.history.pushState(
            { floppyDetailModal: true, depth: nextStack.length, url },
            '',
            url,
          );
        }
        setStack(nextStack);
      }
    };
    window.addEventListener('floppy-open-detail', onOpenDetail);
    return () => window.removeEventListener('floppy-open-detail', onOpenDetail);
  }, []);

  // Keep browser Back/Forward synchronized with the popup stack.
  useEffect(() => {
    const onPopState = (event) => {
      const state = event.state;
      if (state?.floppyDetailModal && state.url) {
        const depth = Math.max(1, Number(state.depth) || 1);
        setStack((prev) => {
          if (prev.length === 0) {
            overflowBeforeRef.current = document.documentElement.style.overflow;
            if (!originRef.current) {
              originRef.current = { url: document.referrer || '/', title: document.title, hadHtmx: false };
            }
            return [{ url: state.url, title: '' }];
          }
          if (depth <= prev.length) {
            const trimmed = prev.slice(0, depth);
            trimmed[trimmed.length - 1] = { ...trimmed[trimmed.length - 1], url: state.url };
            return trimmed;
          }
          return pushDetailEntry(prev, state.url);
        });
        return;
      }
      if (stackRef.current.length > 0) {
        closeImmediately(true);
      }
    };
    window.addEventListener('popstate', onPopState);
    return () => window.removeEventListener('popstate', onPopState);
  }, [closeImmediately]);

  // Reload the active popup in place after modal-aware mutations (delete/sync/rewatch).
  useEffect(() => {
    const onReload = () => {
      if (!stackRef.current.length) return;
      preserveScrollRef.current = bodyRef.current ? bodyRef.current.scrollTop : 0;
      setReloadTick((value) => value + 1);
    };
    document.body.addEventListener('floppyDetailModalReload', onReload);
    return () => document.body.removeEventListener('floppyDetailModalReload', onReload);
  }, []);

  // If a boosted navigation swaps the whole body (e.g. clicking a genre link
  // inside the popup), release scroll lock and clean up cleanly.
  useEffect(() => {
    const onBodySwap = (event) => {
      if (event.detail?.target === document.body && stackRef.current.length > 0) {
        closeImmediately(false);
      }
    };
    document.body.addEventListener('htmx:beforeSwap', onBodySwap);
    return () => document.body.removeEventListener('htmx:beforeSwap', onBodySwap);
  }, [closeImmediately]);

  // Lock page scroll and handle layered Escape while open.
  useEffect(() => {
    if (!isOpen) return undefined;
    document.documentElement.style.overflow = 'hidden';
    const onKeyDown = (event) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      if (nestedRef.current || hasNestedOverlayOpen(surfaceRef.current)) return;
      event.preventDefault();
      closeAll();
    };
    // Capture phase ensures nested-overlay detection runs before Alpine closes
    // a teleported dialog or lightbox on the same keypress.
    document.addEventListener('keydown', onKeyDown, true);
    queueMicrotask(() => surfaceRef.current?.focus?.());
    return () => {
      document.removeEventListener('keydown', onKeyDown, true);
    };
  }, [isOpen, closeAll]);

  // Ensure unmount cleans up DOM and scroll lock.
  useEffect(() => () => {
    if (stackRef.current.length > 0) {
      teardownDom();
      document.documentElement.style.overflow = overflowBeforeRef.current;
    }
  }, [teardownDom]);

  // Fetch and mount the active detail URL.
  useEffect(() => {
    if (!currentUrl) return undefined;
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    const savedScroll = preserveScrollRef.current;
    preserveScrollRef.current = null;
    if (savedScroll == null) {
      disposeDetailContent(contentRef.current);
      setHasContent(false);
      if (bodyRef.current) bodyRef.current.scrollTop = 0;
    }
    setLoading(true);
    setError('');

    fetch(currentUrl, {
      credentials: 'same-origin',
      headers: {
        'X-Floppy-Detail-Modal': '1',
        'X-Requested-With': 'XMLHttpRequest',
      },
      signal: controller.signal,
    }).then(async (response) => {
      const html = await response.text();
      if (controller.signal.aborted) return;

      const parsed = new DOMParser().parseFromString(html, 'text/html');
      if (parsed.querySelector('meta[name="floppy-page"][content="entrance"]')) {
        window.location.assign(response.url || currentUrl);
        return;
      }

      if (!response.ok) {
        setError(`Could not load this entry (HTTP ${response.status}).`);
        setLoading(false);
        return;
      }

      const modalDoc = parsed.querySelector('[data-detail-modal-document]');
      if (!modalDoc) {
        // Fallback: if a redirect landed on a non-detail page, navigate cleanly.
        window.location.assign(response.url || currentUrl);
        return;
      }

      const rawTitle = modalDoc.getAttribute('data-detail-title') || '';
      const shortTitle = cleanDetailTitle(rawTitle);
      if (rawTitle.trim()) document.title = rawTitle.replace(/\s+/g, ' ').trim();

      let resolvedUrl = currentUrl;
      if (response.url) {
        try {
          const finalParsed = new URL(response.url, window.location.origin);
          if (finalParsed.origin === window.location.origin) {
            resolvedUrl = `${finalParsed.pathname}${finalParsed.search}${finalParsed.hash}`;
          }
        } catch {
          // Keep currentUrl when response.url cannot be parsed.
        }
      }

      setStack((prev) => replaceTopEntry(prev, {
        title: shortTitle,
        url: resolvedUrl,
      }));
      if (resolvedUrl !== currentUrl && window.history.state?.floppyDetailModal) {
        window.history.replaceState(
          { ...window.history.state, url: resolvedUrl },
          '',
          resolvedUrl,
        );
      }

      const target = contentRef.current;
      if (!target) return;
      disposeDetailContent(target);
      const adopted = document.adoptNode(modalDoc);
      target.appendChild(adopted);
      activateExecutableScripts(adopted);
      window.htmx?.process?.(adopted);
      document.dispatchEvent(new CustomEvent('htmx:load', { detail: { elt: adopted } }));
      if (savedScroll != null && bodyRef.current) {
        bodyRef.current.scrollTop = savedScroll;
      }
      setHasContent(true);
      setLoading(false);
    }).catch((cause) => {
      if (controller.signal.aborted) return;
      console.error('Detail modal load failed', cause);
      setError('Could not load this entry. Check your connection and try again.');
      setLoading(false);
    });

    return () => controller.abort();
  }, [currentUrl, reloadTick]);

  if (!isOpen) return null;

  const canGoBack = stack.length > 1;
  const headerTitle = current?.title || (loading ? 'Loading…' : '');

  return createPortal(
    <div className="floppy-detail-modal-backdrop"
      data-detail-modal-backdrop=""
      onMouseDown={(event) => { if (event.target === event.currentTarget) closeAll(); }}>
      <div ref={surfaceRef}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-label={headerTitle || 'Entry details'}
        data-detail-modal-surface=""
        className="floppy-detail-modal-surface">
        <div className="floppy-detail-modal-header">
          <button type="button"
            className={canGoBack ? 'floppy-detail-modal-btn' : 'floppy-detail-modal-btn floppy-detail-modal-btn--root-back'}
            onClick={canGoBack ? goBack : closeAll}
            aria-label={canGoBack ? 'Back' : 'Close'}
            title={canGoBack ? 'Back' : 'Close'}>
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="m15 18-6-6 6-6" />
            </svg>
            {canGoBack && <span>Back</span>}
          </button>
          <p className="floppy-detail-modal-title">{headerTitle}</p>
          <div className="floppy-detail-modal-actions">
            <a href={currentUrl}
              data-detail-modal="false"
              className="floppy-detail-modal-btn"
              title="Open full page"
              aria-label="Open full page">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M15 3h6v6" />
                <path d="M10 14 21 3" />
                <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" />
              </svg>
            </a>
            <button type="button"
              className="floppy-detail-modal-btn"
              onClick={closeAll}
              title="Close"
              aria-label="Close">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M18 6 6 18" />
                <path d="m6 6 12 12" />
              </svg>
            </button>
          </div>
        </div>

        <div ref={bodyRef} className="floppy-detail-modal-body">
          {loading && !hasContent && (
            <div className="floppy-detail-modal-loading" role="status" aria-label="Loading entry">
              <div className="floppy-detail-modal-loading-top">
                <div className="floppy-detail-modal-skeleton floppy-detail-modal-skeleton--poster" />
                <div className="floppy-detail-modal-skeleton--meta">
                  <div className="floppy-detail-modal-skeleton floppy-detail-modal-skeleton--title" />
                  <div className="floppy-detail-modal-skeleton floppy-detail-modal-skeleton--line-short" />
                  <div className="floppy-detail-modal-skeleton floppy-detail-modal-skeleton--line" />
                  <div className="floppy-detail-modal-skeleton floppy-detail-modal-skeleton--line" />
                </div>
              </div>
              <div className="floppy-detail-modal-skeleton floppy-detail-modal-skeleton--block" />
            </div>
          )}
          {error && (
            <div className="floppy-detail-modal-error" role="alert">
              <p>{error}</p>
              <div className="floppy-detail-modal-error-actions">
                <button type="button" className="floppy-detail-modal-error-btn"
                  onClick={() => setReloadTick((value) => value + 1)}>Retry</button>
                <a href={currentUrl} data-detail-modal="false" className="floppy-detail-modal-error-btn">
                  Open full page
                </a>
              </div>
            </div>
          )}
          <div ref={contentRef} className="floppy-detail-modal-content"
            style={error ? { display: 'none' } : undefined} />
        </div>
      </div>
    </div>,
    document.body,
  );
}

// React-owned popup: the overlay, Escape, focus return and scroll are handled
// here and the body is a React form that closes itself through onClose.
function ReactModal({ spec, onClose }) {
  const shell = shells[spec.modal];
  useEffect(() => {
    const trigger = document.activeElement;
    const key = (event) => { if (event.key === 'Escape') onClose(spec.target); };
    window.addEventListener('keydown', key);
    return () => { window.removeEventListener('keydown', key); if (trigger?.isConnected) trigger.focus(); };
  }, []);
  return <div className={shell.outer} role="dialog" aria-modal="true" aria-labelledby="ui-modal-title" data-floppy-modal=""
    onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(spec.target); }}>
    <div className={shell.inner} style={shell.style}>
      <ListsForm url={spec.url} vals={spec.vals} labels={spec.labels || {}} targetId={spec.target.slice(1)} onClose={() => onClose(spec.target)} />
    </div>
  </div>;
}

function Modal({ spec, onClose }) {
  const host = useRef(null);
  const shell = shells[spec.modal];
  useEffect(() => {
    // The container exists once this renders; htmx fills it with the server form.
    window.htmx?.ajax('GET', spec.url, { target: spec.target, swap: 'innerHTML', values: spec.vals });
    const node = host.current;
    let timer;
    // Alpine hides the popup the moment its form submits. Keep the form in the
    // document until htmx has its response, or the response events (card
    // refresh, toast, closeModal) fire from a detached element and are lost.
    const closed = () => {
      clearTimeout(timer);
      const started = Date.now();
      const settle = () => {
        if (node.querySelector('.htmx-request') && Date.now() - started < 15000) timer = setTimeout(settle, 100);
        else onClose(spec.target);
      };
      timer = setTimeout(settle, 50);
    };
    node.addEventListener('floppy-modal-closed', closed);
    const key = (event) => { if (event.key === 'Escape') closed(); };
    window.addEventListener('keydown', key);
    return () => {
      clearTimeout(timer);
      node.removeEventListener('floppy-modal-closed', closed);
      window.removeEventListener('keydown', key);
      // React removes this host without htmx, so the React islands inside it (the
      // Track form's dialog is portaled to document.body) would never be disposed
      // and stay on screen. Ask the island mounter to dispose them, after this commit.
      queueMicrotask(() => document.dispatchEvent(new CustomEvent('htmx:beforeCleanupElement', { detail: { elt: node } })));
    };
  }, []);
  const scope = `{ ${shell.key}: true }`;
  return <div ref={host} data-floppy-modal="" x-data={scope} {...{ 'x-effect': `if (!${shell.key}) $el.dispatchEvent(new CustomEvent('floppy-modal-closed'))` }}>
    <div className={shell.outer} {...{ 'x-show': shell.key }}
      onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(spec.target); }}>
      <div className={shell.inner} style={shell.style}><div id={spec.target.slice(1)} /></div>
    </div>
  </div>;
}

export function ModalHost() {
  const [open, setOpen] = useState([]);
  useEffect(() => {
    // Reopening a popup whose form is still finishing a save mounts a fresh one.
    const onOpen = (event) => setOpen((current) => [...current.filter((spec) => spec.target !== event.detail.target), event.detail]);
    window.addEventListener('floppy-open-modal', onOpen);
    return () => window.removeEventListener('floppy-open-modal', onOpen);
  }, []);
  const close = (target) => setOpen((current) => current.filter((spec) => spec.target !== target));
  return <>
    <DetailModal hasNestedModals={open.length > 0} />
    {open.map((spec) => createPortal(spec.modal === 'lists'
      ? <ReactModal key={spec.target} spec={spec} onClose={close} />
      : <Modal key={spec.target} spec={spec} onClose={close} />, document.body))}
  </>;
}
