// The same few searches again and again: most should come from the cache.

import { nextUser, search, think } from './lib/client.js';
import { MAX_P95_MS, MIN_HIT_RATIO } from './lib/config.js';
import { seed } from './lib/seed.js';
import { makeOptions, makeSummary } from './lib/test.js';
import { repeatedQuery } from './lib/words.js';

const endpoints = { search: MAX_P95_MS };

export const options = makeOptions({
  endpoints,
  thresholds: { cache_hit_ratio: [`rate>${MIN_HIT_RATIO}`] },
});

export const setup = seed;

export default function (data) {
  search(nextUser(data), repeatedQuery());
  think();
}

export function handleSummary(data) {
  return makeSummary('search_cached', endpoints, data);
}
