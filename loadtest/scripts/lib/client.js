// The requests, and what is measured about them.

import exec from 'k6/execution';
import http from 'k6/http';
import { sleep } from 'k6';
import { Counter, Rate, Trend } from 'k6/metrics';
import { API, DOC_WORDS, READY_TIMEOUT, STORAGE_URL, THINK_SECONDS } from './config.js';
import { makeDocument } from './words.js';

// Too many requests (429) is what the app should answer, so k6 must not call it a failure.
http.setResponseCallback(http.expectedStatuses({ min: 200, max: 399 }, 429));

// Only successful requests: a quick 429 would make the app look faster than it is.
const duration = new Trend('request_duration', true);
const succeeded = new Counter('successful_requests');
const rateLimited = new Counter('rate_limited_429');
const errors = new Rate('errors'); // without 429
const cache = {
  HIT: new Counter('cache_hit'),
  MISS: new Counter('cache_miss'),
  BYPASS: new Counter('cache_bypass'),
};
const hitRatio = new Rate('cache_hit_ratio');
const timeToReady = new Trend('time_to_ready_seconds');
const becameReady = new Rate('became_ready');

function measure(endpoint, response, expectedStatus) {
  const tags = { endpoint };
  if (response.status === 429) {
    rateLimited.add(1, tags);
    return false;
  }
  const ok = response.status === expectedStatus;
  errors.add(!ok, tags);
  if (ok) {
    duration.add(response.timings.duration, tags);
    succeeded.add(1, tags);
  }
  return ok;
}

// "name": the same for all requests to an endpoint, whatever the id or query in the URL
const params = (user, name) => ({
  headers: { Authorization: `Bearer ${user.token}` },
  tags: { name },
  timeout: '30s',
});

// Takes turns, so that the requests (and rate limits) are spread evenly over the users.
export function nextUser(data) {
  const { users } = data;
  return users[exec.scenario.iterationInTest % users.length];
}

export function think() {
  // Not always the same, or all the virtual users would keep in step
  sleep(THINK_SECONDS * (0.75 + Math.random() / 2));
}

export function search(user, query) {
  const url = `${API}/search?q=${encodeURIComponent(query)}`;
  const response = http.get(url, params(user, 'search'));
  if (!measure('search', response, 200)) return;
  const result = response.headers['X-Cache'];
  if (cache[result]) cache[result].add(1);
  hitRatio.add(result === 'HIT');
}

export function list(user) {
  measure('list', http.get(`${API}/documents?limit=20`, params(user, 'list')), 200);
}

export function download(user) {
  const id = user.documents[Math.floor(Math.random() * user.documents.length)];
  const response = http.get(`${API}/documents/${id}/download`, params(user, 'download_link'));
  if (!measure('download_link', response, 200)) return;
  // The link is meant for browsers on this computer. From this container, storage has another
  // address. But the signature only fits the Host of the link.
  const [, host, path] = /^https?:\/\/([^/]+)(.*)$/.exec(response.json('url'));
  const file = http.get(`${STORAGE_URL}${path}`, {
    headers: { Host: host },
    tags: { name: 'download_file' },
    timeout: '30s',
  });
  measure('download_file', file, 200);
}

// Returns the id of the document, or null
export function upload(user) {
  const seed = 1000000 + Math.floor(Math.random() * 1000000000);
  const { name, text } = makeDocument(seed, DOC_WORDS);
  const body = { file: http.file(text, name, 'text/plain') };
  const response = http.post(`${API}/documents`, body, params(user, 'upload'));
  return measure('upload', response, 201) ? response.json('id') : null;
}

export function uploadAndWait(user) {
  const id = upload(user);
  if (id === null) return;
  const start = Date.now(); // the upload has ended
  let status = 'processing';
  while (status === 'processing' && Date.now() - start < READY_TIMEOUT * 1000) {
    sleep(0.5);
    const response = http.get(`${API}/documents/${id}`, params(user, 'get_document'));
    if (measure('get_document', response, 200)) status = response.json('status');
  }
  becameReady.add(status === 'ready');
  if (status === 'ready') timeToReady.add((Date.now() - start) / 1000);
}
