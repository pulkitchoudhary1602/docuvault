// Uploads a small document now and then, and measures how long until it can be searched.

import { nextUser, uploadAndWait } from './lib/client.js';
import {
  MAX_P95_MS,
  MAX_READY_P95_SECONDS,
  MAX_UPLOAD_P95_MS,
  UPLOADS_PER_MINUTE,
} from './lib/config.js';
import { seed } from './lib/seed.js';
import { makeRateOptions, makeSummary } from './lib/test.js';

const endpoints = { upload: MAX_UPLOAD_P95_MS, get_document: MAX_P95_MS };

export const options = makeRateOptions({
  perMinute: UPLOADS_PER_MINUTE,
  endpoints,
  thresholds: {
    time_to_ready_seconds: [`p(95)<${MAX_READY_P95_SECONDS}`],
    became_ready: ['rate>0.99'],
  },
});

export const setup = seed;

export default function (data) {
  uploadAndWait(nextUser(data));
}

export function handleSummary(data) {
  return makeSummary('upload_and_process', endpoints, data);
}
