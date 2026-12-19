import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Brief, sentences } from "./Brief";

describe("Brief", () => {
  it("keeps times and decimals inside a sentence", () => {
    expect(sentences("Pool full at 13:48:00 with 4.5 s waits. Requests fail. Then 500s.")).toEqual([
      "Pool full at 13:48:00 with 4.5 s waits.", "Requests fail.", "Then 500s."]);
  });

  it("shows the first sentences and expands on request", () => {
    render(<Brief text="One. Two. Three is hidden." />);
    expect(screen.queryByText(/Three/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Show more" }));
    expect(screen.getByText(/Three is hidden/)).toBeTruthy();
  });

  it("shows short text as is", () => {
    render(<Brief text="Short. Done." />);
    expect(screen.queryByRole("button")).toBeNull();
  });
});
