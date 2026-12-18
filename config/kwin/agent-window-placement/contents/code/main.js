const MONITORS = readConfig("Monitors", "").split(",").filter(Boolean);
const browser = new RegExp(readConfig("Browser", " .*chrom.*$"), "i");

workspace.windowAdded.connect(window => {
  if (!window.normalWindow || !browser.test(window.resourceName + " " + window.resourceClass)) return;
  // The matching KWin rule starts these windows minimized. Reveal them
  // after placement without activating them, even if the monitor is gone.
  try {
    place(window);
  } finally {
    window.minimized = false;
  }
});

function place(window) {
  const output = MONITORS.map(model => workspace.screens.find(screen => screen.model.includes(model))).find(Boolean);
  if (!output || window.output.name === output.name) return;
  workspace.sendClientToScreen(window, output);
  const area = workspace.clientArea(KWin.MaximizeArea, output, workspace.currentDesktop);
  const width = Math.min(window.frameGeometry.width, area.width);
  const height = Math.min(window.frameGeometry.height, area.height);
  window.frameGeometry = {x: Math.round(area.x + (area.width - width) / 2), y: Math.round(area.y + (area.height - height) / 2), width, height};
}
