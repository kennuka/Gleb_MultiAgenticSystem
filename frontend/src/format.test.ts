import { describe, expect, it } from "vitest";
import { duration, millions, rub } from "./format";

describe("format", () => {
  it("formats rubles and durations", () => {
    expect(rub(6450000).replace(/\s/g, " ")).toBe("6 450 000 ₽");
    expect(millions(7450000)).toBe("7,45 млн ₽");
    expect(duration(850)).toBe("850 мс");
    expect(duration(12345)).toBe("12.3 с");
    expect(duration(null)).toBe("…");
  });
});
