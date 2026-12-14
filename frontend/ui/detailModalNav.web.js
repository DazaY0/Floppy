// Browser navigation adapter for opening entry details in the global Detail Modal.
// Web-only: Expo already runs an in-memory SPA stack with zero page reloads.
import { readBasePath } from './basePath.web';
import { isDetailModalPath } from './detailModalNavigation';

export function resolveSameOriginUrl(href) {
  if (!href) return null;
  try {
    const parsed = new URL(String(href), window.location.href);
    if (parsed.origin !== window.location.origin) return null;
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
    return parsed;
  } catch {
    return null;
  }
}

export function isDetailModalOpen() {
  return Boolean(document.querySelector('[data-detail-modal-surface]'));
}

export function isDetailModalUrl(href) {
  const parsed = resolveSameOriginUrl(href);
  if (!parsed) return false;
  return isDetailModalPath(parsed.pathname, readBasePath());
}

/**
 * Return true when ``href`` should open inside the Detail Modal rather than as
 * a full-page navigation. A standalone full detail page (no modal open) stays
 * full-page so two detail DOM trees with singleton `#detail-*` IDs never coexist.
 */
export function canOpenDetailModal(href) {
  if (!isDetailModalUrl(href)) return false;
  if (isDetailModalOpen()) return true;
  return !isDetailModalPath(window.location.pathname, readBasePath());
}

export function openDetailModal(href, { trigger = null } = {}) {
  const parsed = resolveSameOriginUrl(href);
  if (!parsed) return false;
  const url = `${parsed.pathname}${parsed.search}${parsed.hash}`;
  window.dispatchEvent(new CustomEvent('floppy-open-detail', {
    detail: { url, trigger },
  }));
  return true;
}

export function openDetailOrNavigate(href, event) {
  if (!href) return;
  if (event && (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button > 0)) {
    return;
  }
  if (canOpenDetailModal(href)) {
    event?.preventDefault?.();
    openDetailModal(href, { trigger: event?.currentTarget || document.activeElement });
    return;
  }
  window.location.assign(href);
}

function isModifiedClick(event) {
  return event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey;
}

export function installDetailModalInterceptor() {
  if (typeof window === 'undefined' || window.__floppyDetailModalInterceptorBound) return;
  window.__floppyDetailModalInterceptorBound = true;

  // Bubble-phase listener so bulk selection and component onClick handlers that
  // call preventDefault() keep priority.
  document.addEventListener('click', (event) => {
    if (event.defaultPrevented || isModifiedClick(event)) return;
    const anchor = event.target?.closest?.('a[href]');
    if (!anchor) return;
    if (anchor.hasAttribute('download')) return;
    if (anchor.target && anchor.target !== '_self') return;
    if (anchor.dataset.detailModal === 'false' || anchor.closest('[data-detail-modal-ignore]')) return;
    if (!canOpenDetailModal(anchor.href)) return;
    event.preventDefault();
    openDetailModal(anchor.href, { trigger: anchor });
  });

  // Intercept hx-boost links that point at detail pages before HTMX swaps <body>.
  document.addEventListener('htmx:beforeRequest', (event) => {
    const detail = event.detail || {};
    const boosted = Boolean(detail.boosted || detail.requestConfig?.boosted);
    if (!boosted) return;
    const elt = detail.elt;
    if (elt?.dataset?.detailModal === 'false' || elt?.closest?.('[data-detail-modal-ignore]')) return;
    const path = detail.pathInfo?.requestPath || detail.requestConfig?.path || elt?.getAttribute?.('href') || '';
    if (!canOpenDetailModal(path)) return;
    event.preventDefault();
    openDetailModal(path, { trigger: elt || document.activeElement });
  });
}
