// Lists the documents of a user.

import { list, nextUser, think } from './lib/client.js';
import { MAX_P95_MS } from './lib/config.js';
import { seed } from './lib/seed.js';
import { makeOptions, makeSummary } from './lib/test.js';

const endpoints = { list: MAX_P95_MS };

export const options = makeOptions({ endpoints });

export const setup = seed;

export default function (data) {
  list(nextUser(data));
  think();
}

export function handleSummary(data) {
  return makeSummary('list_documents', endpoints, data);
}
