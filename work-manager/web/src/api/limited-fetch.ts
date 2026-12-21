/**
 * The server handles a small number of requests at once, shared by everyone using it (8 by
 * default), and answers 429 before doing any work when it is full. So this app sends a few at a
 * time, and tries a refused request again. Retrying is safe for writes too: none of it ran.
 */
const MAX_ACTIVE = 4;
const RETRY_DELAYS = [150, 400, 1000, 2000];

let active = 0;
const waiting: (() => void)[] = [];

async function acquire(): Promise<void> {
  if (active < MAX_ACTIVE) {
    active += 1;
    return;
  }
  // The finishing request hands its place over, so `active` does not change here.
  await new Promise<void>((resolve) => waiting.push(resolve));
}

function release(): void {
  const next = waiting.shift();
  if (next) next();
  else active -= 1;
}

export async function limitedFetch(request: Request): Promise<Response> {
  await acquire();
  try {
    for (let attempt = 0; ; attempt += 1) {
      request.signal.throwIfAborted();
      const delay = RETRY_DELAYS[attempt];
      // A request body can be read once, so keep the original for another attempt.
      const response = await fetch(delay === undefined ? request : request.clone());
      if (response.status !== 429 || delay === undefined) return response;
      await new Promise((resolve) => window.setTimeout(resolve, delay * (0.75 + Math.random() / 2)));
    }
  } finally {
    release();
  }
}
