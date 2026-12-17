import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { MasterDetailLayout, MasterList } from "./master-list";

describe("MasterList", () => {
  it("does not reopen a detail when its URL arrives after returning to the list", () => {
    const pane = (linkedDetail: string | null) => <MasterDetailLayout storageKey="delayed-link"
      heading={{ title: "Runs" }} detailKey={linkedDetail ?? "RR-1"} linkedDetail={linkedDetail}
      initialDetail sidebar={<div>List</div>}>Detail</MasterDetailLayout>;
    const { rerender } = render(pane(null));
    fireEvent.click(screen.getByRole("button", { name: /返回列表|Back to list/ }));
    rerender(pane("RR-1"));
    expect(screen.getByRole("button", { name: /查看详情|View details/ })).toBeVisible();
    rerender(pane("RR-2"));
    expect(screen.getByRole("button", { name: /返回列表|Back to list/ })).toBeVisible();
  });

  it("allows a long action group to wrap below the title instead of overflowing", () => {
    render(
      <MasterList
        listKey="experiment-list-test"
        title="Experiment list"
        count={11}
        actions={<button type="button">Create validation experiment</button>}
      >
        <div>Experiment</div>
      </MasterList>,
    );

    const action = screen.getByRole("button", {
      name: "Create validation experiment",
    });
    const actionGroup = action.parentElement;
    const headerRow = actionGroup?.parentElement;

    expect(headerRow).toHaveClass("flex-wrap");
    expect(actionGroup).toHaveClass("max-w-full", "flex-wrap");
  });
});
