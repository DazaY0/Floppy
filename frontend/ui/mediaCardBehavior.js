// Touch presses open cards directly in one tap rather than staging a quick-action
// overlay first. Native platforms already expose quick actions via press-and-hold
// context menus, and desktop hover reveals actions via pointer enter/leave.
export function shouldRevealMediaCardActions() {
  return false;
}

// Dormant lines are visible at rest; hover lines wait for card reveal.
export function shouldShowMediaCardLine(model, line, revealed) {
  return !model.hoverMetadata || revealed || Boolean(line?.dormant);
}

export function shouldShowMediaCardCorner(model, chip, revealed) {
  return !model.hoverMetadata || revealed || chip.kind !== 'runtime';
}
