// Pure URL classification and in-popup stack logic for the web Detail Modal.
// Kept free of browser globals so it is directly unit-tested under Node.

const DETAIL_ACTION_SEGMENTS = new Set([
  'sync',
  'provider',
  'language',
  'remap-search',
  'remap',
  'hardcover-editions',
  'hardcover-edition',
  'image',
  'cover',
  'metadata',
  'migrate',
  'library-move-search',
  'tv-provider-switch',
  'library-move',
]);

export function normalizeBasePath(value) {
  const trimmed = String(value || '').trim().replace(/\/+$/, '');
  return trimmed && trimmed !== '/'
    ? (trimmed.startsWith('/') ? trimmed : `/${trimmed}`)
    : '';
}

export function stripBasePath(pathname, basePath = '') {
  const raw = String(pathname || '').split(/[?#]/, 1)[0];
  const base = normalizeBasePath(basePath);
  if (!base) return raw;
  if (raw === base) return '/';
  if (raw.startsWith(`${base}/`)) return raw.slice(base.length);
  return raw;
}

/**
 * Return true when ``pathname`` is a navigable entry detail page that should
 * open inside the web Detail Modal (and false for action/API subpaths).
 */
export function isDetailModalPath(pathname, basePath = '', { includePeople = true } = {}) {
  const path = stripBasePath(pathname, basePath);
  if (!path || !path.startsWith('/')) return false;

  if (/^\/podcast\/show\/\d+\/?$/.test(path)) return true;

  if (includePeople) {
    if (/^\/person\/[^/]+\/[^/]+(?:\/[^/]+)?\/?$/.test(path)) return true;
    if (/^\/studio\/[^/]+\/[^/]+(?:\/[^/]+)?\/?$/.test(path)) return true;
  }

  if (!path.startsWith('/details/')) return false;
  const parts = path.slice('/details/'.length).replace(/\/+$/, '').split('/').filter(Boolean);
  if (parts.length < 2) return false;

  const first = parts[0];
  if (DETAIL_ACTION_SEGMENTS.has(first)) return false;

  // Music detail hierarchy:
  // - /details/music/artist/<id>/<slug>/
  // - /details/music/artist/<id>/<slug>/album/<id>/<slug>/
  // - /details/music/artist/<id>/<slug>/album/<id>/<slug>/track/<id>/<slug>/
  // Excludes /details/music/album/<id>/release(s).
  if (first === 'music') {
    if (parts[1] !== 'artist') return false;
    return parts.length === 4 || (parts.length === 7 && parts[4] === 'album')
      || (parts.length === 10 && parts[4] === 'album' && parts[7] === 'track');
  }

  // Standard detail routes:
  // /details/<source>/<media_type>/<media_id...>/<title>
  // /details/<source>/<tv|anime>/<media_id>/<title>/season/<n>
  // /details/<source>/<tv|anime>/<media_id>/<title>/season/<n>/episode/<n>
  // /details/mal/anime/<media_id>/<title>/next-episode
  return parts.length >= 4;
}

export function cleanDetailTitle(rawTitle) {
  return String(rawTitle || '').replace(/\s+/g, ' ').trim().replace(/\s*-\s*Floppy\s*$/i, '').trim();
}

export function pushDetailEntry(stack, url, title = '') {
  const normalized = String(url || '');
  if (!normalized) return stack;
  const current = stack[stack.length - 1];
  if (current && current.url === normalized) {
    return title && title !== current.title
      ? [...stack.slice(0, -1), { ...current, title }]
      : stack;
  }
  return [...stack, { url: normalized, title }];
}

export function popDetailEntry(stack) {
  return stack.length <= 1 ? [] : stack.slice(0, -1);
}

export function replaceTopEntry(stack, patch) {
  if (!stack.length) return stack;
  return [...stack.slice(0, -1), { ...stack[stack.length - 1], ...patch }];
}
