// Creates the users and documents, before the test starts.

import http from 'k6/http';
import k6crypto from 'k6/crypto';
import { fail, sleep } from 'k6';
import { API, DOCS_PER_USER, DOC_WORDS, SEED_WAIT, USERS } from './config.js';
import { makeDocument } from './words.js';

function randomHex(bytes) {
  return Array.from(new Uint8Array(k6crypto.randomBytes(bytes)))
    .map((byte) => byte.toString(16).padStart(2, '0'))
    .join('');
}

// Sends all requests, a few at a time. Those that are over a rate limit wait for its end.
function sendAll(what, requests, expectedStatus) {
  const results = [];
  let waiting = requests.map((_, index) => index);
  for (let attempt = 0; waiting.length > 0; attempt++) {
    if (attempt === 60) fail(`${what}: still over the rate limit`);
    const limited = [];
    let seconds = 0;
    for (let i = 0; i < waiting.length; i += 10) {
      const indexes = waiting.slice(i, i + 10);
      http.batch(indexes.map((index) => requests[index])).forEach((response, n) => {
        if (response.status === expectedStatus) {
          results[indexes[n]] = response.json();
        } else if (response.status === 429) {
          limited.push(indexes[n]);
          seconds = Math.max(seconds, Number(response.headers['Retry-After'] || 5));
        } else {
          // Not the body: it's not needed, and could contain anything.
          fail(`${what}: status ${response.status} instead of ${expectedStatus}`);
        }
      });
    }
    waiting = limited;
    if (waiting.length > 0) {
      console.log(`${what}: ${waiting.length} left, rate limit, waiting ${seconds + 1} s`);
      sleep(seconds + 1);
    }
  }
  return results;
}

function logIn(accounts) {
  const requests = accounts.map(({ email, password }) => ({
    method: 'POST',
    url: `${API}/auth/login`,
    body: { username: email, password },
  }));
  return sendAll('Logging in', requests, 200).map((body) => body.access_token);
}

const withToken = (token) => ({ headers: { Authorization: `Bearer ${token}` } });

function waitUntilReady(tokens) {
  const end = Date.now() + SEED_WAIT * 1000;
  let waiting = tokens.slice();
  while (waiting.length > 0) {
    const requests = [];
    waiting.forEach((token) => {
      for (let offset = 0; offset < DOCS_PER_USER; offset += 100) {
        requests.push({
          method: 'GET',
          url: `${API}/documents?limit=100&offset=${offset}`,
          params: withToken(token),
        });
      }
    });
    const pages = sendAll('Checking the documents', requests, 200);
    const pagesPerUser = Math.ceil(DOCS_PER_USER / 100);
    waiting = waiting.filter((_, index) => {
      const documents = pages
        .slice(index * pagesPerUser, (index + 1) * pagesPerUser)
        .flatMap((page) => page.items);
      if (documents.some((document) => document.status === 'failed')) {
        fail('A document could not be processed. See the logs of the worker.');
      }
      return documents.some((document) => document.status !== 'ready');
    });
    if (waiting.length === 0) return;
    if (Date.now() > end) fail(`The documents of ${waiting.length} users are not ready yet`);
    sleep(3);
  }
}

// The result is only in the memory of k6. The summary must not contain it.
export function seed() {
  const start = Date.now();
  if (http.get(`${API}/health/ready`).status !== 200) fail('The app is not ready');

  const run = randomHex(4);
  const accounts = [];
  for (let i = 0; i < USERS; i++) {
    accounts.push({
      email: `loadtest-${run}-${i}@example.com`,
      password: randomHex(16),
    });
  }
  console.log(`Creating ${USERS} users`);
  const registrations = accounts.map((account) => ({
    method: 'POST',
    url: `${API}/auth/register`,
    body: JSON.stringify(account),
    params: { headers: { 'Content-Type': 'application/json' } },
  }));
  sendAll('Registering', registrations, 201);
  let tokens = logIn(accounts);

  console.log(`Uploading ${DOCS_PER_USER} documents for each`);
  const documents = tokens.map(() => []);
  for (let d = 0; d < DOCS_PER_USER; d++) {
    const uploads = tokens.map((token, u) => {
      const { name, text } = makeDocument(u * 10000 + d, DOC_WORDS);
      return {
        method: 'POST',
        url: `${API}/documents`,
        body: { file: http.file(text, name, 'text/plain') },
        params: withToken(token),
      };
    });
    sendAll('Uploading', uploads, 201).forEach((body, u) => documents[u].push(body.id));
  }

  console.log('Waiting for the worker');
  waitUntilReady(tokens);

  // So that the logins last until the end of the test
  if (Date.now() - start > 5 * 60 * 1000) tokens = logIn(accounts);
  console.log(`Ready after ${Math.round((Date.now() - start) / 1000)} s`);
  return { users: tokens.map((token, u) => ({ token, documents: documents[u] })) };
}
