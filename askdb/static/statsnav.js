// Keep a jump local to the current project. A note's path never becomes an activity API parameter.
let jump = null;
export function activity(app, area, value) {
  jump = { project: app.state.id, area, value };
  app.go("stats");
}

export function takeJump(project) {
  const pending = jump;
  jump = null;
  return pending?.project === project ? pending : null;
}
