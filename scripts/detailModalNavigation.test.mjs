import { strict as assert } from 'node:assert';
import { test } from 'node:test';
import {
  cleanDetailTitle,
  isDetailModalPath,
  popDetailEntry,
  pushDetailEntry,
  replaceTopEntry,
  stripBasePath,
} from '../frontend/ui/detailModalNavigation.js';

test('stripBasePath removes configured prefix cleanly', () => {
  assert.equal(stripBasePath('/track/details/tmdb/movie/123/dune', '/track'), '/details/tmdb/movie/123/dune');
  assert.equal(stripBasePath('/track/details/tmdb/movie/123/dune?foo=1#top', '/track/'), '/details/tmdb/movie/123/dune');
  assert.equal(stripBasePath('/track', '/track'), '/');
  assert.equal(stripBasePath('/tracker/details/tmdb/movie/1/x', '/track'), '/tracker/details/tmdb/movie/1/x');
  assert.equal(stripBasePath('/details/tmdb/movie/123/dune', ''), '/details/tmdb/movie/123/dune');
});

test('isDetailModalPath matches navigable entry, season, episode, music, podcast, and people detail pages', () => {
  const allowed = [
    '/details/tmdb/movie/550/fight-club',
    '/details/igdb/game/1942/the-witcher-3',
    '/details/tmdb/tv/1399/game-of-thrones',
    '/details/tmdb/tv/1399/game-of-thrones/season/1',
    '/details/tmdb/tv/1399/game-of-thrones/season/1/episode/1',
    '/details/tmdb/anime/1429/attack-on-titan/season/1',
    '/details/tmdb/anime/1429/attack-on-titan/season/1/episode/2',
    '/details/mal/anime/16498/shingeki-no-kyojin/next-episode',
    '/details/mal/manga/2/berserk',
    '/details/openlibrary/book/works/OL123W/dune',
    '/details/comicvine/comicissue/4000-123/issue-1',
    '/details/music/artist/42/daft-punk/',
    '/details/music/artist/42/daft-punk/album/7/discovery/',
    '/details/music/artist/42/daft-punk/album/7/discovery/track/9/one-more-time/',
    '/podcast/show/15/',
    '/person/tmdb/287/brad-pitt',
    '/studio/tmdb/420/marvel-studios',
  ];
  for (const path of allowed) {
    assert.equal(isDetailModalPath(path), true, `expected ${path} to open in detail modal`);
    assert.equal(isDetailModalPath(`/floppy${path}`, '/floppy'), true, `expected prefixed ${path} to open in detail modal`);
  }
});

test('isDetailModalPath excludes non-detail pages and /details action endpoints', () => {
  const excluded = [
    '/',
    '/discover',
    '/medialist/game',
    '/search?q=witcher',
    '/lists',
    '/settings/account',
    '/details/sync/tmdb/movie/550',
    '/details/sync/tmdb/tv/1399/1',
    '/details/provider/tmdb/tv/1399',
    '/details/language/tmdb/tv/1399',
    '/details/remap-search/tmdb/tv/1399',
    '/details/remap/tmdb/tv/1399',
    '/details/hardcover-editions/123',
    '/details/hardcover-edition/45',
    '/details/image/45',
    '/details/cover/45',
    '/details/cover/45/candidates',
    '/details/metadata/45',
    '/details/migrate/mal/anime/1',
    '/details/library-move-search/45',
    '/details/tv-provider-switch/45',
    '/details/library-move/45',
    '/details/music/album/7/releases',
    '/details/music/album/7/release',
    '/podcast/show/15/track_modal/',
    '/podcast/show/15/episodes/',
    '/track_modal/tmdb/movie/550',
  ];
  for (const path of excluded) {
    assert.equal(isDetailModalPath(path), false, `expected ${path} NOT to open in detail modal`);
  }
  assert.equal(isDetailModalPath('/person/tmdb/287/brad-pitt', '', { includePeople: false }), false);
  assert.equal(isDetailModalPath('/studio/tmdb/420/marvel-studios', '', { includePeople: false }), false);
});

test('cleanDetailTitle strips whitespace and trailing site suffix', () => {
  assert.equal(cleanDetailTitle('\n  The Witcher 3  - Floppy \n'), 'The Witcher 3');
  assert.equal(cleanDetailTitle('Game of Thrones S1 - Floppy'), 'Game of Thrones S1');
  assert.equal(cleanDetailTitle('  Dune  '), 'Dune');
});

test('detail stack helpers push, deduplicate, replace, and pop cleanly', () => {
  let stack = [];
  stack = pushDetailEntry(stack, '/details/tmdb/tv/1399/got', 'Game of Thrones');
  assert.equal(stack.length, 1);

  // Pushing the same URL updates metadata in place rather than duplicating.
  stack = pushDetailEntry(stack, '/details/tmdb/tv/1399/got', 'Game of Thrones (2011)');
  assert.equal(stack.length, 1);
  assert.equal(stack[0].title, 'Game of Thrones (2011)');

  stack = pushDetailEntry(stack, '/details/tmdb/tv/1399/got/season/1');
  assert.equal(stack.length, 2);

  stack = replaceTopEntry(stack, { title: 'Season 1', url: '/details/tmdb/tv/1399/game-of-thrones/season/1' });
  assert.equal(stack[1].title, 'Season 1');
  assert.equal(stack[1].url, '/details/tmdb/tv/1399/game-of-thrones/season/1');

  stack = popDetailEntry(stack);
  assert.equal(stack.length, 1);
  assert.equal(stack[0].url, '/details/tmdb/tv/1399/got');

  stack = popDetailEntry(stack);
  assert.deepEqual(stack, []);
});
