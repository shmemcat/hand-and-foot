import type { Snapshot } from "../types";

const ROOT = "/api/hand-and-foot";
const UNREADABLE_RESPONSE_MESSAGE =
  "The game service returned an unreadable response.";
let csrf: string | undefined;
let initializing: Promise<void> | undefined;
let sessionGeneration = 0;

async function readJson(
  response: Response,
): Promise<{ ok: true; value: unknown } | { ok: false }> {
  try {
    return { ok: true, value: await response.json() };
  } catch {
    return { ok: false };
  }
}

function asRecord(value: unknown): Record<string, unknown> | undefined {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : undefined;
}

export function invalidateGameSession() {
  sessionGeneration++;
  csrf = undefined;
  initializing = undefined;
}
async function session() {
  const generation = sessionGeneration;
  if (!initializing)
    initializing = fetch(`${ROOT}/session`, { credentials: "include" })
      .then(async (response) => {
        const parsed = await readJson(response);
        const payload = parsed.ok ? asRecord(parsed.value) : undefined;
        if (!response.ok) {
          const code =
            typeof payload?.code === "string" ? payload.code : undefined;
          const message =
            typeof payload?.error === "string" && payload.error
              ? payload.error
              : "The game service is unavailable. Please try again.";
          throw new GameApiError(message, response.status, code);
        }
        if (
          !payload ||
          typeof payload.csrf !== "string" ||
          payload.csrf.length === 0
        ) {
          throw new GameApiError(
            UNREADABLE_RESPONSE_MESSAGE,
            response.status,
            "UNREADABLE_RESPONSE",
          );
        }
        if (generation === sessionGeneration) csrf = payload.csrf;
      })
      .catch((error) => {
        if (generation === sessionGeneration) {
          csrf = undefined;
          initializing = undefined;
        }
        throw error;
      });
  await initializing;
  if (generation !== sessionGeneration) await session();
}
export class GameApiError extends Error {
  constructor(
    message: string,
    public status: number,
    public code?: string,
  ) {
    super(message);
  }
}
export async function request<T>(path: string, body?: unknown): Promise<T> {
  await session();
  const response = await fetch(`${ROOT}${path}`, {
    method: body === undefined ? "GET" : "POST",
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      "X-Handandfoot-CSRF": csrf!,
      "X-Handandfoot-UTC-Offset": String(new Date().getTimezoneOffset()),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const parsed = await readJson(response);
  if (!response.ok) {
    const payload = parsed.ok ? asRecord(parsed.value) : undefined;
    const code = typeof payload?.code === "string" ? payload.code : undefined;
    const message =
      typeof payload?.error === "string" && payload.error
        ? payload.error
        : parsed.ok
          ? "Something went wrong. Please try again."
          : UNREADABLE_RESPONSE_MESSAGE;
    if (code === "CSRF_INVALID") {
      invalidateGameSession();
    }
    throw new GameApiError(message, response.status, code);
  }
  if (!parsed.ok || parsed.value === null || typeof parsed.value !== "object") {
    throw new GameApiError(
      UNREADABLE_RESPONSE_MESSAGE,
      response.status,
      "UNREADABLE_RESPONSE",
    );
  }
  return parsed.value as T;
}
export const getRoom = (code: string) =>
  request<Snapshot>(`/rooms/${encodeURIComponent(code)}`);
export const command = (
  snapshot: Snapshot,
  type: string,
  payload: Record<string, unknown> = {},
) =>
  request<Snapshot>(`/rooms/${snapshot.code}/commands`, {
    actionId: crypto.randomUUID(),
    revision: snapshot.revision,
    token: snapshot.token,
    type,
    ...payload,
  });
export async function socketCredentials(refresh = false) {
  if (refresh) invalidateGameSession();
  await session();
  return { csrf };
}
