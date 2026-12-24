import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, beforeEach, expect, vi } from "vitest";
import { unexpected } from "./server";

beforeEach(() => {
  // What jsdom doesn't have.
  window.scrollTo = vi.fn() as unknown as typeof window.scrollTo;
  Element.prototype.scrollIntoView = vi.fn();
  localStorage.clear();
});
afterEach(() => {
  cleanup();
  expect(unexpected.splice(0), "the website asked the server for something that the test gave no answer for").toEqual([]);
});
