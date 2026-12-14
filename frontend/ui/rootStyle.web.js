// Theme tokens are CSS custom properties on <html>. Reading one through
// getComputedStyle makes the browser recompute styles for the whole page if the
// DOM changed since the last read. Islands mount one after another during load,
// each inserting nodes and then reading the palette, so every island would pay
// a full-page style recalculation without a shared cache.
//
// rootStyle() returns the same values as getComputedStyle(document.documentElement)
// for the properties the theme adapters read, remembered until the theme can
// actually have changed: any attribute change on <html> (theme class, inline
// style, font size), a non-RNW stylesheet change in <head>, a colour-scheme
// change, or an HTMX swap settling. React Native Web's runtime
// #react-native-stylesheet mutations never alter theme custom properties and
// must NOT bust this cache between islands.

let cached = null;
let watching = false;
let colorCanvasCtx;
const resolvedColors = new Map();

function forget() {
  cached = null;
}

function isRnwStylesheetNode(node) {
  if (!node) return false;
  if (node.id === 'react-native-stylesheet') return true;
  const parent = node.parentElement;
  return Boolean(parent && parent.id === 'react-native-stylesheet');
}

function isHeadThemeMutation(records) {
  if (!records || !records.length) return true;
  for (const record of records) {
    if (isRnwStylesheetNode(record.target)) continue;
    if (record.type === 'childList') {
      const relevant = [...(record.addedNodes || []), ...(record.removedNodes || [])].some(node => !isRnwStylesheetNode(node));
      if (!relevant) continue;
    }
    return true;
  }
  return false;
}

function watch() {
  if (watching) return;
  watching = true;
  if (typeof MutationObserver === 'function') {
    new MutationObserver(forget).observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['class', 'style'],
    });
    if (document.head) {
      new MutationObserver(records => {
        if (isHeadThemeMutation(records)) forget();
      }).observe(document.head, {
        childList: true,
        subtree: true,
        characterData: true,
        attributes: true,
      });
    }
  }
  window.matchMedia?.('(prefers-color-scheme: dark)')?.addEventListener?.('change', forget);
  document.addEventListener?.('htmx:afterSettle', forget);
}

export function resolveColor(value, fallback) {
  if (!value) return fallback;
  const trimmed = value.trim();
  if (!trimmed) return fallback;
  if (/^(?:#|rgba?\()/i.test(trimmed)) return trimmed;
  const key = `${trimmed}|${fallback}`;
  const hit = resolvedColors.get(key);
  if (hit !== undefined) return hit;
  if (colorCanvasCtx === undefined) {
    const canvas = typeof document !== 'undefined' ? document.createElement('canvas') : null;
    if (canvas) {
      canvas.width = canvas.height = 1;
      colorCanvasCtx = canvas.getContext('2d', { willReadFrequently: true });
    } else {
      colorCanvasCtx = null;
    }
  }
  if (!colorCanvasCtx) return fallback;
  colorCanvasCtx.clearRect(0, 0, 1, 1);
  colorCanvasCtx.fillStyle = fallback;
  colorCanvasCtx.fillStyle = trimmed;
  colorCanvasCtx.fillRect(0, 0, 1, 1);
  const [red, green, blue, alpha] = colorCanvasCtx.getImageData(0, 0, 1, 1).data;
  const resolved = `rgba(${red}, ${green}, ${blue}, ${alpha / 255})`;
  resolvedColors.set(key, resolved);
  return resolved;
}

export function rootStyle() {
  watch();
  if (cached) return cached;
  const live = getComputedStyle(document.documentElement);
  const values = new Map();
  const read = (name, get) => {
    if (!values.has(name)) values.set(name, get());
    return values.get(name);
  };
  cached = {
    getPropertyValue: name => read(name, () => live.getPropertyValue(name)),
    get fontSize() { return read(' fontSize', () => live.fontSize); },
    get fontFamily() { return read(' fontFamily', () => live.fontFamily); },
  };
  // Whatever happens after this task (a theme toggle, a late stylesheet) is
  // read fresh; all islands mounting within one burst share a single snapshot.
  const snapshot = cached;
  setTimeout(() => {
    if (cached === snapshot) cached = null;
  }, 0);
  return cached;
}
