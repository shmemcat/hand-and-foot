import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  GameApiError,
  invalidateGameSession,
  request,
  socketCredentials,
} from "./api";

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function textResponse(body: string, status = 200) {
  return new Response(body, {
    status,
    headers: { "Content-Type": "text/html" },
  });
}

describe("api client", () => {
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    invalidateGameSession();
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    invalidateGameSession();
  });

  it("throws GameApiError with UNREADABLE_RESPONSE on 2xx non-JSON or non-object bodies", async () => {
    fetchMock
      .mockResolvedValueOnce(jsonResponse({ csrf: "token-1" }))
      .mockResolvedValueOnce(textResponse("<html>gateway page</html>", 200));

    await expect(request("/active")).rejects.toMatchObject({
      name: "Error",
      message: "The game service returned an unreadable response.",
      status: 200,
      code: "UNREADABLE_RESPONSE",
    });

    for (const primitive of [null, "ok", 42, true]) {
      fetchMock.mockResolvedValueOnce(jsonResponse(primitive, 200));
      const error = await request("/active").catch((err) => err);
      expect(error).toBeInstanceOf(GameApiError);
      expect(error).toMatchObject({
        message: "The game service returned an unreadable response.",
        status: 200,
        code: "UNREADABLE_RESPONSE",
      });
    }
  });

  it("handles non-2xx responses with null, primitive, or non-JSON bodies without crashing", async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ csrf: "token-2" }));

    for (const badBody of [null, "oops", 500, []]) {
      fetchMock.mockResolvedValueOnce(jsonResponse(badBody, 500));
      const error = await request("/active").catch((err) => err);
      expect(error).toBeInstanceOf(GameApiError);
      expect(error).toMatchObject({
        message: "Something went wrong. Please try again.",
        status: 500,
        code: undefined,
      });
    }

    fetchMock.mockResolvedValueOnce(textResponse("<html>Bad Gateway</html>", 502));
    const htmlError = await request("/active").catch((err) => err);
    expect(htmlError).toBeInstanceOf(GameApiError);
    expect(htmlError).toMatchObject({
      message: "The game service returned an unreadable response.",
      status: 502,
      code: undefined,
    });
  });

  it("invalidates cached session on CSRF_INVALID and retries session fetch", async () => {
    fetchMock
      .mockResolvedValueOnce(jsonResponse({ csrf: "old-token" }))
      .mockResolvedValueOnce(
        jsonResponse(
          { error: "Refresh the page to reconnect securely.", code: "CSRF_INVALID" },
          403,
        ),
      )
      .mockResolvedValueOnce(jsonResponse({ csrf: "fresh-token" }))
      .mockResolvedValueOnce(jsonResponse({ rooms: [] }));

    await expect(request("/active")).rejects.toMatchObject({
      status: 403,
      code: "CSRF_INVALID",
    });

    await expect(request<{ rooms: unknown[] }>("/active")).resolves.toEqual({
      rooms: [],
    });
    expect(fetchMock).toHaveBeenCalledTimes(4);
    expect(fetchMock.mock.calls[3]?.[1]?.headers).toMatchObject({
      "X-Handandfoot-CSRF": "fresh-token",
    });
  });

  it("guards session() against non-JSON and invalid csrf payloads and retries cleanly", async () => {
    const badSessions = [
      textResponse("<html>proxy error</html>", 200),
      jsonResponse(null, 200),
      jsonResponse({}, 200),
      jsonResponse({ csrf: "" }, 200),
      jsonResponse({ csrf: 123 }, 200),
    ];

    for (const bad of badSessions) {
      fetchMock.mockResolvedValueOnce(bad);
      const error = await socketCredentials().catch((err) => err);
      expect(error).toBeInstanceOf(GameApiError);
      expect(error).toMatchObject({
        message: "The game service returned an unreadable response.",
        status: 200,
        code: "UNREADABLE_RESPONSE",
      });
    }

    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        { error: "Accounts offline", code: "ACCOUNTS_UNAVAILABLE" },
        503,
      ),
    );
    await expect(socketCredentials()).rejects.toMatchObject({
      message: "Accounts offline",
      status: 503,
      code: "ACCOUNTS_UNAVAILABLE",
    });

    // Subsequent call must retry cleanly because initializing was cleared on failure.
    fetchMock.mockResolvedValueOnce(jsonResponse({ csrf: "recovered-csrf" }));
    await expect(socketCredentials()).resolves.toEqual({
      csrf: "recovered-csrf",
    });
  });
});
