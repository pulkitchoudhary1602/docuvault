// What all the tests have in common: the phases, the limits and the summary.

import * as config from './config.js';

const RAMP_DOWN_START = config.WARMUP + config.RAMP + config.DURATION;

// "before" warms up and ramps up, "hold" is what counts, and "after" ramps down.
export function makeOptions({ endpoints, thresholds = {} }) {
  const { VUS, WARMUP, RAMP, DURATION } = config;
  const gracefulStop = '30s';
  return withThresholds(endpoints, thresholds, {
    before: {
      executor: 'ramping-vus',
      startVUs: 1,
      stages: [
        { duration: `${WARMUP}s`, target: Math.ceil(VUS / 4) },
        { duration: `${RAMP}s`, target: VUS },
      ],
      gracefulStop,
    },
    hold: {
      executor: 'constant-vus',
      startTime: `${WARMUP + RAMP}s`,
      vus: VUS,
      duration: `${DURATION}s`,
      gracefulStop,
    },
    after: {
      executor: 'ramping-vus',
      startTime: `${RAMP_DOWN_START}s`,
      startVUs: VUS,
      stages: [{ duration: `${RAMP}s`, target: 0 }],
      gracefulStop,
    },
  });
}

// The same with a number of iterations per minute, however long each one takes. VUS is how many
// can be running at the same time.
export function makeRateOptions({ perMinute, endpoints, thresholds = {} }) {
  const { VUS, WARMUP, RAMP, DURATION, READY_TIMEOUT } = config;
  const common = {
    timeUnit: '1m',
    preAllocatedVUs: VUS,
    maxVUs: VUS,
    gracefulStop: `${READY_TIMEOUT + 30}s`,
  };
  return withThresholds(endpoints, thresholds, {
    before: {
      ...common,
      executor: 'ramping-arrival-rate',
      startRate: 1,
      stages: [
        { duration: `${WARMUP}s`, target: Math.ceil(perMinute / 4) },
        { duration: `${RAMP}s`, target: perMinute },
      ],
    },
    hold: {
      ...common,
      executor: 'constant-arrival-rate',
      startTime: `${WARMUP + RAMP}s`,
      rate: perMinute,
      duration: `${DURATION}s`,
    },
    after: {
      ...common,
      executor: 'ramping-arrival-rate',
      startTime: `${RAMP_DOWN_START}s`,
      startRate: perMinute,
      stages: [{ duration: `${RAMP}s`, target: 0 }],
    },
  });
}

const HOLD = 'scenario:hold';

function withThresholds(endpoints, thresholds, scenarios) {
  // k6 only tells the numbers of a single phase if it has a threshold. Those with >= always pass.
  const all = {
    [`errors{${HOLD}}`]: [`rate<${config.MAX_ERROR_RATE}`],
    [`request_duration{${HOLD}}`]: ['max>=0'],
    [`successful_requests{${HOLD}}`]: ['count>=1'],
    [`rate_limited_429{${HOLD}}`]: ['count>=0'],
    [`cache_hit{${HOLD}}`]: ['count>=0'],
    [`cache_miss{${HOLD}}`]: ['count>=0'],
    [`cache_bypass{${HOLD}}`]: ['count>=0'],
    [`cache_hit_ratio{${HOLD}}`]: ['rate>=0'],
    [`time_to_ready_seconds{${HOLD}}`]: ['max>=0'],
    [`became_ready{${HOLD}}`]: ['rate>=0'],
    [`dropped_iterations{${HOLD}}`]: ['count>=0'],
  };
  for (const [endpoint, maxP95] of Object.entries(endpoints)) {
    all[`request_duration{${HOLD},endpoint:${endpoint}}`] = [`p(95)<${maxP95}`];
    all[`successful_requests{${HOLD},endpoint:${endpoint}}`] = ['count>=0'];
  }
  for (const [metric, rules] of Object.entries(thresholds)) all[`${metric}{${HOLD}}`] = rules;
  return {
    scenarios,
    thresholds: all,
    setupTimeout: '40m',
    summaryTrendStats: ['min', 'avg', 'med', 'p(95)', 'p(99)', 'max', 'count'],
    // Without "url", which can contain signatures of download links
    systemTags: ['status', 'method', 'name', 'scenario', 'error_code', 'expected_response'],
  };
}

// Only picks what it needs from "data", because data.setup_data contains the tokens.
export function makeSummary(test, endpoints, data) {
  const values = (metric) => {
    const found = data.metrics[metric];
    return found ? found.values : {};
  };
  const round = (value) => (typeof value === 'number' ? Math.round(value * 1000) / 1000 : null);
  const times = (metric) => {
    const found = values(metric);
    if (!found.count) return null;
    return {
      count: found.count,
      p50: round(found.med),
      p95: round(found['p(95)']),
      p99: round(found['p(99)']),
      max: round(found.max),
    };
  };
  const count = (metric) => values(`${metric}{${HOLD}}`).count || 0;
  const rate = (metric) => {
    const { passes = 0, fails = 0, rate: value } = values(`${metric}{${HOLD}}`);
    return passes + fails > 0 ? round(value) : null;
  };
  const hits = count('cache_hit') + count('cache_miss') + count('cache_bypass');
  const ok = count('successful_requests');
  const limited = count('rate_limited_429');
  const errorValues = values(`errors{${HOLD}}`);
  const failed = errorValues.passes || 0; // "passes" counts the true ones
  const total = ok + limited + failed;

  const byEndpoint = {};
  for (const endpoint of Object.keys(endpoints)) {
    byEndpoint[endpoint] = times(`request_duration{${HOLD},endpoint:${endpoint}}`);
  }
  const failedThresholds = [];
  for (const [metric, { thresholds = {} }] of Object.entries(data.metrics)) {
    for (const [rule, result] of Object.entries(thresholds)) {
      if (!result.ok) failedThresholds.push(`${metric}: ${rule}`);
    }
  }

  const now = new Date().toISOString();
  const summary = {
    test,
    finished_at: now,
    passed: failedThresholds.length === 0,
    failed_thresholds: failedThresholds,
    settings: {
      vus: config.VUS,
      warmup_seconds: config.WARMUP,
      ramp_seconds: config.RAMP,
      hold_seconds: config.DURATION,
      think_seconds: config.THINK_SECONDS,
      users: config.USERS,
      docs_per_user: config.DOCS_PER_USER,
      doc_words: config.DOC_WORDS,
      uploads_per_minute: config.UPLOADS_PER_MINUTE,
    },
    // Only the phase "hold"
    results: {
      successful_per_second: round(ok / config.DURATION),
      requests: total,
      errors: failed,
      error_rate_without_429: rate('errors'),
      rate_limited_429: limited,
      rate_limited_ratio: total > 0 ? round(limited / total) : null,
      duration_ms: times(`request_duration{${HOLD}}`),
      duration_ms_by_endpoint: byEndpoint,
      cache:
        hits > 0
          ? {
              hit: count('cache_hit'),
              miss: count('cache_miss'),
              bypass: count('cache_bypass'),
              hit_ratio: rate('cache_hit_ratio'),
            }
          : null,
      time_to_ready_seconds: times(`time_to_ready_seconds{${HOLD}}`),
      became_ready_ratio: rate('became_ready'),
      dropped_iterations: count('dropped_iterations'),
    },
  };
  const json = JSON.stringify(summary, null, 2) + '\n';
  const file = `${config.RESULTS}/${test}-${now.slice(0, 19).replace(/[-:]/g, '')}Z.json`;
  return { stdout: `\n${json}\n`, [file]: json };
}
