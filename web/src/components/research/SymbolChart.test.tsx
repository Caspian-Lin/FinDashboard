import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { SymbolChart } from "./SymbolChart";

it("平价零成交量日线可键盘导航，移动光标不回源", () => {
  const bars = ["2024-01-02", "2024-01-03"].map((date) => ({
    date, available_at: date + "T15:30:00+08:00", open: 12, close: 12, low: 12, high: 12,
    volume: 0, amount: 0, change: 0, dif: 0, dea: 0, macd: 0,
  }));
  const onSelect = vi.fn();
  render(<SymbolChart bars={bars} onSelect={onSelect} volumeUnit="股" />);
  const chart = screen.getByRole("slider");
  fireEvent.keyDown(chart, { key: "ArrowLeft" });
  expect(chart).toHaveAttribute("aria-valuenow", "1");
  expect(onSelect).not.toHaveBeenCalled();
  fireEvent.keyDown(chart, { key: "Enter" });
  expect(onSelect).toHaveBeenCalledWith("2024-01-02");
});
