// The settings. They come from environment variables, see loadtest/README.md.

function get(name, fallback) {
  const value = __ENV[name];
  return value === undefined || value === '' ? fallback : value;
}

function getNumber(name, fallback) {
  const value = Number(get(name, fallback));
  if (!Number.isFinite(value) || value < 0) throw new Error(`${name} must be a number`);
  return value;
}

function getCount(name, fallback) {
  const value = getNumber(name, fallback);
  if (!Number.isInteger(value) || value < 1) throw new Error(`${name} must be 1, 2, 3...`);
  return value;
}

// "90s", "3m" or "1m30s" in seconds
function getSeconds(name, fallback) {
  const value = get(name, fallback);
  const match = /^(?:(\d+)m)?(?:(\d+)s)?$/.exec(value);
  if (!value || !match) throw new Error(`${name} must look like 90s, 3m or 1m30s`);
  const seconds = Number(match[1] || 0) * 60 + Number(match[2] || 0);
  if (seconds < 1) throw new Error(`${name} must be at least 1s`);
  return seconds;
}

export const BASE_URL = get('BASE_URL', 'http://web:8080').replace(/\/+$/, '');
export const API = `${BASE_URL}/api`;
// Where this container reaches storage. Download links have the address for browsers instead.
export const STORAGE_URL = get('STORAGE_URL', 'http://rustfs:9000').replace(/\/+$/, '');
export const RESULTS = get('RESULTS', '/results');

export const VUS = getCount('VUS', 20);
export const WARMUP = getSeconds('WARMUP', '30s');
export const RAMP = getSeconds('RAMP', '30s');
export const DURATION = getSeconds('DURATION', '3m');
export const THINK_SECONDS = getNumber('THINK_SECONDS', 1);

export const USERS = getCount('USERS', 40);
export const DOCS_PER_USER = getCount('DOCS_PER_USER', 15);
export const DOC_WORDS = getCount('DOC_WORDS', 800);
export const SEED_WAIT = getSeconds('SEED_WAIT', '10m');

export const UPLOADS_PER_MINUTE = getCount('UPLOADS_PER_MINUTE', 12);
export const READY_TIMEOUT = getSeconds('READY_TIMEOUT', '2m');

// The test fails if these are exceeded.
export const MAX_ERROR_RATE = getNumber('MAX_ERROR_RATE', 0.01);
export const MAX_P95_MS = getNumber('MAX_P95_MS', 500);
export const MAX_UPLOAD_P95_MS = getNumber('MAX_UPLOAD_P95_MS', 2000);
export const MAX_READY_P95_SECONDS = getNumber('MAX_READY_P95_SECONDS', 30);
export const MIN_HIT_RATIO = getNumber('MIN_HIT_RATIO', 0.8);

// A login is valid for 30 minutes (ACCESS_TOKEN_EXPIRE_MINUTES).
if (WARMUP + 2 * RAMP + DURATION > 20 * 60) {
  throw new Error('WARMUP, twice RAMP and DURATION must be at most 20 minutes together');
}
