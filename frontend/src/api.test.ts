import { describe, expect, it } from "vitest";
import { ApiError, parseError, request } from "./api";

describe("api errors", () => {
  it("maps the backend error envelope", async () => {
    const response = new Response(
      JSON.stringify({ error: { code: "validation_error", message: "Некорректные параметры", details: [{ field: "message", message: "too long" }] } }),
      { status: 422 },
    );
    const error = await parseError(response);
    expect(error).toBeInstanceOf(ApiError);
    expect(error.code).toBe("validation_error");
    expect(error.message).toBe("Некорректные параметры — message: too long");
  });

  it("survives non-JSON bodies", async () => {
    const error = await parseError(new Response("<html>", { status: 502, statusText: "Bad Gateway" }));
    expect([error.status, error.message]).toEqual([502, "Bad Gateway"]);
  });

  it("request() throws ApiError and returns undefined for 204", async () => {
    const conflict = () => Promise.resolve(new Response(JSON.stringify({ error: { code: "run_in_progress", message: "busy" } }), { status: 409 }));
    await expect(request("/x", {}, conflict as typeof fetch)).rejects.toMatchObject({ code: "run_in_progress", status: 409 });
    const empty = () => Promise.resolve(new Response(null, { status: 204 }));
    await expect(request("/x", { method: "POST" }, empty as typeof fetch)).resolves.toBeUndefined();
  });
});
