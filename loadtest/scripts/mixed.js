// Like real users: 70% searches, 20% lists, 5% downloads and 5% uploads.

import { download, list, nextUser, search, think, upload } from './lib/client.js';
import { MAX_P95_MS, MAX_UPLOAD_P95_MS } from './lib/config.js';
import { seed } from './lib/seed.js';
import { makeOptions, makeSummary } from './lib/test.js';
import { repeatedQuery, variedQuery } from './lib/words.js';

const endpoints = {
  search: MAX_P95_MS,
  list: MAX_P95_MS,
  download_link: MAX_P95_MS,
  download_file: MAX_P95_MS,
  upload: MAX_UPLOAD_P95_MS,
};

export const options = makeOptions({ endpoints });

export const setup = seed;

export default function (data) {
  const user = nextUser(data);
  const choice = Math.random();
  if (choice < 0.7) {
    search(user, Math.random() < 0.5 ? repeatedQuery() : variedQuery());
  } else if (choice < 0.9) {
    list(user);
  } else if (choice < 0.95) {
    download(user);
  } else {
    upload(user);
  }
  think();
}

export function handleSummary(data) {
  return makeSummary('mixed', endpoints, data);
}
