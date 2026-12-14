import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import ImportMenu from "./ImportMenu.jsx";

function setup(props = {}) {
  const handlers = { onBpmnFile: vi.fn(), onLogFile: vi.fn(), onNoiseChange: vi.fn() };
  render(<ImportMenu noise={0} {...handlers} {...props} />);
  return handlers;
}

describe("ImportMenu", () => {
  it("opens a menu with BPMN and event-log entries", async () => {
    setup();
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Import/ }));
    expect(screen.getByRole("menu")).toHaveTextContent("BPMN model");
    expect(screen.getByRole("group", { name: "Event log" })).toHaveTextContent("Noise filter");
  });

  it("changes the noise filter only inside the event-log entry", async () => {
    const { onNoiseChange } = setup();
    await userEvent.click(screen.getByRole("button", { name: /Import/ }));
    await userEvent.click(screen.getByRole("radio", { name: "0.2" }));
    expect(onNoiseChange).toHaveBeenCalledWith(0.2);
  });

  it("passes the chosen log file on and closes", async () => {
    const { onLogFile } = setup();
    await userEvent.click(screen.getByRole("button", { name: /Import/ }));
    const file = new File(["case_id,activity,timestamp\n"], "log.csv", { type: "text/csv" });
    await userEvent.upload(screen.getByLabelText("Event log file"), file);
    expect(onLogFile).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  });

  it("shows progress while a log is being mined", () => {
    setup({ importingLog: true });
    expect(screen.getByRole("button", { name: /Discovering/ })).toBeDisabled();
  });
});
