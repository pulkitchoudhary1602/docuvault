// Different searches, so that nearly all have to ask the database.

import { nextUser, search, think } from './lib/client.js';
import { MAX_P95_MS } from './lib/config.js';
import { seed } from './lib/seed.js';
import { makeOptions, makeSummary } from './lib/test.js';
import { variedQuery } from './lib/words.js';

const endpoints = { search: MAX_P95_MS };

export const options = makeOptions({
  endpoints,
});

export const setup = seed;

export default function (data) {
  search(nextUser(data), variedQuery());
  think();
}

export function handleSummary(data) {
  return makeSummary('search_uncached', endpoints, data);
}
