import React, { useEffect, useRef, useState } from "react";

export const LOG_NOISE_OPTIONS = [0, 0.1, 0.2, 0.3];

function noiseLabel(value) {
  return value === 0 ? "Off" : String(value);
}

/**
 * One "Import" button that opens a small menu: a BPMN model is loaded as is,
 * an event log is mined into a model (IMd / IMfD). The noise filter belongs
 * to log discovery only, so it lives inside the event-log entry.
 */
export default function ImportMenu({
  onBpmnFile,
  onLogFile,
  noise,
  onNoiseChange,
  importingLog = false,
  icon = null,
}) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    const onPointer = (event) => {
      if (!rootRef.current?.contains(event.target)) setOpen(false);
    };
    const onKey = (event) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onPointer);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onPointer);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const pick = (handler) => (event) => {
    setOpen(false);
    handler?.(event);
  };

  return (
    <div className="import-menu" ref={rootRef}>
      <button
        type="button"
        className={`diagram-action diagram-action--primary${importingLog ? " diagram-action--busy" : ""}`}
        aria-haspopup="true"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
        disabled={importingLog}
      >
        {icon} {importingLog ? "Discovering..." : "Import"}
        <span className="import-menu-caret" aria-hidden="true">
          ▾
        </span>
      </button>

      {open && (
        <div className="import-menu-popover" role="menu" aria-label="Import">
          <label className="import-menu-item" role="menuitem">
            <span className="import-menu-item-title">BPMN model</span>
            <span className="import-menu-item-hint">.bpmn: opens the model as it is</span>
            <input
              type="file"
              accept=".bpmn"
              onChange={pick(onBpmnFile)}
              style={{ display: "none" }}
            />
          </label>

          <div className="import-menu-section" role="group" aria-label="Event log">
            <div className="import-menu-item-title">Event log</div>
            <div className="import-menu-item-hint">
              .xes, .xes.gz, .csv: discovers a BPMN model and its subprocess hierarchy (Inductive
              Miner, IMd)
            </div>
            <div className="import-menu-noise" role="radiogroup" aria-label="Noise filter">
              <span className="import-menu-noise-label">Noise filter</span>
              {LOG_NOISE_OPTIONS.map((value) => (
                <button
                  key={value}
                  type="button"
                  role="radio"
                  aria-checked={noise === value}
                  className={`import-menu-noise-option${noise === value ? " import-menu-noise-option--active" : ""}`}
                  onClick={() => onNoiseChange(value)}
                >
                  {noiseLabel(value)}
                </button>
              ))}
            </div>
            <div className="import-menu-item-hint">
              {noise === 0
                ? "Off: every observed behaviour is kept. Best for clean logs."
                : `IMfD: drops directly-follows edges rarer than ${Math.round(noise * 100)}% of the most frequent successor, but only where no structure is found. Use it for noisy logs.`}
            </div>
            <label className="diagram-action diagram-action--secondary import-menu-log-button">
              Choose log file…
              <input
                type="file"
                accept=".xes,.gz,.csv"
                aria-label="Event log file"
                onChange={pick(onLogFile)}
                style={{ display: "none" }}
              />
            </label>
          </div>
        </div>
      )}
    </div>
  );
}
